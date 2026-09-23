"""Rebuild the denormalised `stall_profiles` documents.

One profile = SQL facts (stall, centre, cuisine, hygiene, menu) + MongoDB aggregates
(Bayesian score, histogram, five most recent reviews). Used by the ETL for the initial
build and by `worker/profile_rebuilder.py` on every change-stream event.

`source_version` is a monotonic counter (the cluster time of the triggering event, or
the wall clock for full rebuilds). A rebuild only replaces the document if its version
is newer — an out-of-order event can never resurrect a stale profile.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from pymongo import UpdateOne
from pymongo.database import Database

from hawkerhub.db import mongo_db, sql_conn
from hawkerhub.pipelines import bayesian_scores

STALL_SQL = """
SELECT s.stall_id, s.name, s.unit_number, s.is_active,
       h.centre_id, h.name AS centre_name, h.is_sheltered, h.latitude, h.longitude,
       c.cuisine_id, c.name AS cuisine_name,
       s.hygiene_grade, s.demerit_points, s.grade_awarded_on
  FROM stall s
  JOIN hawker_centre h ON h.centre_id = s.centre_id
  LEFT JOIN cuisine c ON c.cuisine_id = s.cuisine_id
"""

DISH_SQL = """
SELECT sd.stall_id, d.dish_id, d.name, sd.price, sd.is_signature
  FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id
 WHERE sd.is_available = 1
"""


def _to_date(d) -> datetime | None:
    return datetime(d.year, d.month, d.day) if d else None


def build_documents(stall_ids: list[int] | None, version: int, db: Database | None = None) -> list[dict]:
    """Assemble profile documents for the given stalls (all stalls when None)."""
    db = mongo_db() if db is None else db
    where, params = "", ()
    if stall_ids:
        where = " WHERE s.stall_id IN (" + ",".join(["%s"] * len(stall_ids)) + ")"
        params = tuple(stall_ids)
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(STALL_SQL + where, params)
        stalls = cur.fetchall()
        cur.execute(DISH_SQL + (where.replace(" WHERE s.stall_id", " AND sd.stall_id") if where else ""), params)
        dishes: dict[int, list] = {}
        for row in cur.fetchall():
            dishes.setdefault(row["stall_id"], []).append(row)

    scores = {doc["_id"]: doc for doc in db["reviews"].aggregate(bayesian_scores(stall_ids))}

    # Dish mentions and the five most recent reviews, per stall, in one pass each.
    ids = [s["stall_id"] for s in stalls]
    recent: dict[int, list] = {}
    mentions: dict[tuple[int, str], int] = {}
    recent_pipeline = [
        {"$match": {"stall_id": {"$in": ids}}},
        {"$sort": {"stall_id": 1, "created_at": -1}},
        {"$group": {"_id": "$stall_id", "docs": {"$push": {"review_id": "$_id", "score": "$score",
                                                           "excerpt": {"$substrCP": ["$body", 0, 140]},
                                                           "created_at": "$created_at", "dish_tags": "$dish_tags"}}}},
        {"$project": {"recent": {"$slice": ["$docs", 5]}, "all_tags": "$docs.dish_tags"}},
    ]
    for doc in db["reviews"].aggregate(recent_pipeline, allowDiskUse=True):
        recent[doc["_id"]] = [{k: v for k, v in r.items() if k != "dish_tags"} for r in doc["recent"]]
        for tags in doc["all_tags"]:
            for t in tags or []:
                mentions[(doc["_id"], t)] = mentions.get((doc["_id"], t), 0) + 1

    now = datetime.now(timezone.utc)
    docs = []
    for s in stalls:
        sc = scores.get(s["stall_id"])
        top = sorted(
            ({"dish_id": d["dish_id"], "name": d["name"], "price": float(d["price"]),
              "is_signature": bool(d["is_signature"]), "mentions": mentions.get((s["stall_id"], d["name"]), 0)}
             for d in dishes.get(s["stall_id"], [])),
            key=lambda d: (-d["is_signature"], -d["mentions"], d["price"]),
        )[:6]
        docs.append({
            "_id": s["stall_id"],
            "name": s["name"],
            "unit_number": s["unit_number"],
            "is_active": bool(s["is_active"]),
            "centre": {"centre_id": s["centre_id"], "name": s["centre_name"], "is_sheltered": bool(s["is_sheltered"])},
            "cuisine": {"cuisine_id": s["cuisine_id"], "name": s["cuisine_name"]} if s["cuisine_id"] else None,
            "hygiene": {"grade": s["hygiene_grade"], "demerit_points": s["demerit_points"],
                        "awarded_on": _to_date(s["grade_awarded_on"])} if s["hygiene_grade"] else None,
            "location": {"type": "Point", "coordinates": [float(s["longitude"]), float(s["latitude"])]},
            "scores": {
                "raw_mean": sc["raw_mean"] if sc else None,
                "bayesian": sc["bayesian"] if sc else None,
                "review_count": sc["review_count"] if sc else 0,
                "histogram": sc["histogram"] if sc else {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0},
            },
            "top_dishes": top,
            "recent_reviews": recent.get(s["stall_id"], []),
            "refreshed_at": now,
            "source_version": version,
        })
    return docs


def rebuild(stall_ids: list[int] | None = None, version: int | None = None, db: Database | None = None,
            preserve: tuple[str, ...] = ("opening_hours", "description", "photos")) -> int:
    """Rebuild profiles; keeps operator-edited fields (`preserve`) and refuses to go backwards in version."""
    db = mongo_db() if db is None else db
    version = version or int(time.time() * 1000)
    docs = build_documents(stall_ids, version, db)
    if not docs:
        return 0
    ops = []
    for d in docs:
        set_fields = {k: v for k, v in d.items() if k != "_id"}
        ops.append(UpdateOne(
            {"_id": d["_id"], "$or": [{"source_version": {"$lt": version}}, {"source_version": {"$exists": False}}]},
            {"$set": set_fields, "$setOnInsert": {k: None for k in preserve}},
            upsert=True,
        ))
    try:
        result = db["stall_profiles"].bulk_write(ops, ordered=False)
    except Exception as exc:  # duplicate-key on upsert race = a newer version already landed; that's fine
        if "E11000" not in str(exc):
            raise
        return 0
    return result.upserted_count + result.modified_count


# ---- opening hours ------------------------------------------------------------------------------
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_PATTERNS = [[("06:30", "14:00")], [("10:30", "15:00")], [("16:00", "22:30")], [("08:00", "20:00")],
             [("07:00", "11:00"), ("17:00", "21:00")], [("11:00", "14:30"), ("17:30", "21:30")]]


def seed_opening_hours(db: Database | None = None, only_missing: bool = True) -> int:
    """Deterministic weekly hours per stall (stall_id decides the pattern and the rest day)."""
    import random

    from pymongo import UpdateOne

    db = mongo_db() if db is None else db
    query = {"opening_hours": None} if only_missing else {}
    ops = []
    for doc in db["stall_profiles"].find(query, {"_id": 1}):
        rng = random.Random(doc["_id"] * 7919)
        pattern = rng.choice(_PATTERNS)
        rest = rng.choice(list(DAYS) + [None, None])
        hours = {d: ([] if d == rest else [list(w) for w in pattern]) for d in DAYS}
        ops.append(UpdateOne({"_id": doc["_id"]}, {"$set": {"opening_hours": hours}}))
    return db["stall_profiles"].bulk_write(ops, ordered=False).modified_count if ops else 0


def is_open_now(hours: dict | None, now: datetime) -> bool | None:
    """True/False from the weekly table, None when hours are unknown."""
    if not hours:
        return None
    hhmm = now.strftime("%H:%M")
    return any(a <= hhmm < b for a, b in hours.get(DAYS[now.weekday()], []))
