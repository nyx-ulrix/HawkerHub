"""Rebuild the denormalised MongoDB `stall_profiles` (one per stall) from MariaDB and `reviews`.

Each profile carries `source_version`; a rebuild only replaces a profile with an older version,
so an out-of-order event can never bring back a stale one.
"""

from __future__ import annotations

import random
import time
from datetime import datetime, timezone

from pymongo import UpdateOne
from pymongo.database import Database

from hawkerhub.db import mongo_db, sql_conn
from hawkerhub.pipelines import bayesian_scores

# The SQL half of a profile; build_documents() adds a stall_id IN (...) filter when given ids.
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
    """A date as a midnight datetime (BSON has no date-only type)."""
    return datetime(d.year, d.month, d.day) if d else None


def build_documents(stall_ids: list[int] | None, version: int, db: Database | None = None) -> list[dict]:
    """Profile documents for the given stalls (all when None); writes nothing."""
    db = mongo_db() if db is None else db
    where, params = "", ()
    if stall_ids:
        where = " WHERE s.stall_id IN (" + ",".join(["%s"] * len(stall_ids)) + ")"
        params = tuple(stall_ids)
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(STALL_SQL + where, params)
        stalls = cur.fetchall()
        # DISH_SQL already has a WHERE, so the filter joins with AND
        cur.execute(DISH_SQL + (where.replace(" WHERE s.stall_id", " AND sd.stall_id") if where else ""), params)
        dishes: dict[int, list] = {}
        for row in cur.fetchall():
            dishes.setdefault(row["stall_id"], []).append(row)

    scores = {doc["_id"]: doc for doc in db["reviews"].aggregate(bayesian_scores(stall_ids))}

    # Per stall: the five newest reviews, and every review's dish_tags to count dish mentions.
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
        # top six: signature first, then most mentioned, then cheapest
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
            "scores": {k: sc[k] for k in ("raw_mean", "bayesian", "review_count", "histogram")} if sc else
                      {"raw_mean": None, "bayesian": None, "review_count": 0, "histogram": {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0}},
            "top_dishes": top,
            "recent_reviews": recent.get(s["stall_id"], []),
            "refreshed_at": now,
            "source_version": version,
        })
    return docs


def rebuild(stall_ids: list[int] | None = None, version: int | None = None, db: Database | None = None,
            preserve: tuple[str, ...] = ("opening_hours", "description", "photos")) -> int:
    """Upsert profiles, keeping `preserve` fields and never going back in version; returns docs written."""
    if stall_ids is not None and not stall_ids:  # [] = nothing to do (None = every stall)
        return 0
    db = mongo_db() if db is None else db
    version = version or int(time.time() * 1000)
    docs = build_documents(stall_ids, version, db)
    if not docs:
        return 0
    # Version guard: only a profile with an older (or no) source_version matches.
    # $set leaves the preserved fields alone; $setOnInsert nulls them on a new profile.
    ops = [UpdateOne(
        {"_id": d["_id"], "$or": [{"source_version": {"$lt": version}}, {"source_version": {"$exists": False}}]},
        {"$set": {k: v for k, v in d.items() if k != "_id"}, "$setOnInsert": {k: None for k in preserve}},
        upsert=True,
    ) for d in docs]
    try:
        result = db["stall_profiles"].bulk_write(ops, ordered=False)
    except Exception as exc:
        # E11000: the guard did not match a newer profile, so the upsert tried a duplicate insert
        if "E11000" not in str(exc):
            raise
        return 0
    return result.upserted_count + result.modified_count


# Opening hours: {"mon": [["06:30", "14:00"]], ..., "sun": []}, empty on a rest day; generated.
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # same order as datetime.weekday() 0..6
_PATTERNS = [[("06:30", "14:00")], [("10:30", "15:00")], [("16:00", "22:30")], [("08:00", "20:00")],
             [("07:00", "11:00"), ("17:00", "21:00")], [("11:00", "14:30"), ("17:30", "21:30")]]


def seed_opening_hours(db: Database | None = None, only_missing: bool = True) -> int:
    """Generated weekly hours per stall, the same on every run (seeded by stall_id); returns updates."""
    db = mongo_db() if db is None else db
    query = {"opening_hours": None} if only_missing else {}
    ops = []
    for doc in db["stall_profiles"].find(query, {"_id": 1}):
        rng = random.Random(doc["_id"] * 7919)
        pattern = rng.choice(_PATTERNS)
        rest = rng.choice(list(DAYS) + [None, None])  # None = no rest day (open all week)
        hours = {d: ([] if d == rest else [list(w) for w in pattern]) for d in DAYS}
        ops.append(UpdateOne({"_id": doc["_id"]}, {"$set": {"opening_hours": hours}}))
    return db["stall_profiles"].bulk_write(ops, ordered=False).modified_count if ops else 0


def is_open_now(hours: dict | None, now: datetime) -> bool | None:
    """Open at `now` (Singapore time) per the weekly table; None when hours are unknown."""
    if not hours:
        return None
    # zero-padded "HH:MM" strings compare like times; the closing minute counts as closed
    hhmm = now.strftime("%H:%M")
    return any(a <= hhmm < b for a, b in hours.get(DAYS[now.weekday()], []))
