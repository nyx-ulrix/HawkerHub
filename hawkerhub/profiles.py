"""Rebuild the denormalised `stall_profiles` documents.

Where this file sits: between the two databases. It reads MariaDB and the MongoDB `reviews`
collection and writes one MongoDB `stall_profiles` document per stall. The API reads those
documents for photos, opening hours and top dishes (app/routes.py).

"Denormalised" means the profile copies data that already lives elsewhere, so a page can be
served from one document without joins. The price is that the copy must be refreshed when the
originals change, which is what rebuild() does.

One profile = SQL facts (stall, centre, cuisine, hygiene, menu) + MongoDB aggregates
(Bayesian score, histogram, five most recent reviews). Used by the ETL for the initial
build, by app/reviews.py right after a review is written, and by `worker/profile_rebuilder.py`
on every change-stream event.

`source_version` is a monotonic counter (the cluster time of the triggering event, or
the wall clock for full rebuilds). A rebuild only replaces the document if its version
is newer — an out-of-order event can never resurrect a stale profile.
("Monotonic" = it only ever goes up, so a larger number always means a later change.)
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

from pymongo import UpdateOne
from pymongo.database import Database

from hawkerhub.db import mongo_db, sql_conn
from hawkerhub.pipelines import bayesian_scores

# The SQL half of a profile. build_documents() appends a WHERE ... IN (...) when only some stalls
# are rebuilt. These two queries serve the worker, not the website, so they live here rather than
# in sql/03_app_queries.sql.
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
    """A Python date as a midnight datetime: BSON has no date-only type, so PyMongo needs a datetime."""
    return datetime(d.year, d.month, d.day) if d else None


def build_documents(stall_ids: list[int] | None, version: int, db: Database | None = None) -> list[dict]:
    """Assemble profile documents for the given stalls (all stalls when None).

    Builds the documents in memory and returns them; it writes nothing (rebuild() does that).
    Reads: stall, hawker_centre, cuisine, stall_dish, dish (MariaDB) and reviews (MongoDB).
    """
    db = mongo_db() if db is None else db
    where, params = "", ()
    if stall_ids:
        # One %s per id; the ids themselves are still bind parameters.
        where = " WHERE s.stall_id IN (" + ",".join(["%s"] * len(stall_ids)) + ")"
        params = tuple(stall_ids)
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(STALL_SQL + where, params)
        stalls = cur.fetchall()
        # DISH_SQL already has a WHERE, so the same filter is added with AND on the sd alias.
        cur.execute(DISH_SQL + (where.replace(" WHERE s.stall_id", " AND sd.stall_id") if where else ""), params)
        dishes: dict[int, list] = {}
        for row in cur.fetchall():
            dishes.setdefault(row["stall_id"], []).append(row)

    scores = {doc["_id"]: doc for doc in db["reviews"].aggregate(bayesian_scores(stall_ids))}

    # Dish mentions and the five most recent reviews, per stall, in one pass each.
    # The pipeline sorts newest first, gathers each stall's reviews into an array ($push keeps the
    # sorted order) and keeps the first five. all_tags is the dish_tags list of every review, used
    # below to count how often each dish is mentioned.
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
        # Top six dishes: signature dishes first, then the most mentioned in reviews, then the cheapest.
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
    """Rebuild profiles; keeps operator-edited fields (`preserve`) and refuses to go backwards in version.

    Returns how many profile documents were inserted or changed. `version` defaults to the current
    time in milliseconds; the change-stream worker passes the event's cluster time instead.
    """
    db = mongo_db() if db is None else db
    version = version or int(time.time() * 1000)
    docs = build_documents(stall_ids, version, db)
    if not docs:
        return 0
    ops = []
    for d in docs:
        set_fields = {k: v for k, v in d.items() if k != "_id"}
        # Version guard: the filter only matches a profile whose stored version is OLDER than ours
        # (or that has none yet). If a newer rebuild has already landed, nothing matches and this
        # stale update does nothing.
        # $set replaces only the computed fields, so opening_hours, description and photos (edited
        # by hand or by hawkerhub/images.py) survive. $setOnInsert gives them a null value only
        # when the profile is created for the first time.
        ops.append(UpdateOne(
            {"_id": d["_id"], "$or": [{"source_version": {"$lt": version}}, {"source_version": {"$exists": False}}]},
            {"$set": set_fields, "$setOnInsert": {k: None for k in preserve}},
            upsert=True,
        ))
    try:
        # ordered=False: one failed operation does not stop the others.
        result = db["stall_profiles"].bulk_write(ops, ordered=False)
    except Exception as exc:  # duplicate-key on upsert race = a newer version already landed; that's fine
        # Why a duplicate key: when the version filter does not match an existing profile, upsert
        # tries to INSERT a new document with the same _id, and MongoDB refuses it (error E11000).
        # That refusal is exactly the version guard doing its job, so it is not an error here.
        if "E11000" not in str(exc):
            raise
        return 0
    return result.upserted_count + result.modified_count


# ---- opening hours ------------------------------------------------------------------------------
# Opening hours are stored in the profile as {"mon": [["06:30", "14:00"]], ..., "sun": []}: a list
# of open windows per day, empty on a rest day. The source data has no hours, so they are
# generated from a few typical hawker patterns.
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # same order as datetime.weekday() 0..6
_PATTERNS = [[("06:30", "14:00")], [("10:30", "15:00")], [("16:00", "22:30")], [("08:00", "20:00")],
             [("07:00", "11:00"), ("17:00", "21:00")], [("11:00", "14:30"), ("17:30", "21:30")]]


def seed_opening_hours(db: Database | None = None, only_missing: bool = True) -> int:
    """Deterministic weekly hours per stall (stall_id decides the pattern and the rest day).

    Seeding the random generator with the stall_id means a reload gives every stall the same
    hours as before. only_missing=True leaves hours that were already set (or edited) alone.
    Returns how many profiles were updated.
    """
    import random

    from pymongo import UpdateOne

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
    """True/False from the weekly table, None when hours are unknown.

    `now` should be Singapore time (the API passes datetime.now(SGT)).
    """
    if not hours:
        return None
    # "HH:MM" strings with leading zeros sort the same way as the times they stand for,
    # so plain string comparison is enough. The closing time itself counts as closed.
    hhmm = now.strftime("%H:%M")
    return any(a <= hhmm < b for a, b in hours.get(DAYS[now.weekday()], []))
