"""Rebuild the denormalised MongoDB `stall_profiles` (one per stall) from MariaDB and `reviews`.

Each profile carries `source_version`; a rebuild only replaces a profile with an older version,
so an out-of-order event can never bring back a stale one.

Why a read model: a stall page needs facts from MariaDB (stall, centre, cuisine, grade, menu) and
aggregates over MongoDB reviews (scores, histogram, newest reviews, dish mentions). Joining all of that
on every page view would cost several queries across two stores. A profile is that join done ahead of
time and stored as one document per stall (_id = stall_id), so a read is a single lookup by primary key.
The price is that it is a copy, and copies go stale; the rest of this module is about keeping it fresh.

Who rebuilds a profile:
- the API, straight after its own writes (a review in app/reviews.py, a stall, menu or grade edit in
  app/admin.py), so the person who made the change sees it at once;
- worker/profile_rebuilder.py, which follows the `reviews` change stream, as the backstop for any write
  the API's rebuild missed (MongoDB briefly down, a write made outside the API);
- the ETL, which builds every profile once after loading (rebuild(None)).

The version guard: those writers can race. A slow rebuild that read the data early may finish after a
fast one that read it later. Every rebuild therefore stamps the profile with a source_version and only
replaces a profile whose version is lower, so the newest data wins no matter which write lands last.
The API uses the wall clock in milliseconds; the worker uses the change event's cluster time
(seconds * 1000 + increment). Both grow with time, so they compare sensibly; the guard assumes the API
host's clock and the MongoDB server's clock are roughly in step.

Preserved fields: opening_hours, description and photos are not derived from SQL or reviews. Hours and
photos are filled in separately (seed_opening_hours below, `python -m hawkerhub.images apply`) and
description is room for hand-written text, so a rebuild must never overwrite them. See rebuild().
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
# No is_active filter: an inactive (soft-deleted) stall keeps its profile, flagged is_active false.
# LEFT JOIN cuisine because cuisine_id is optional; the centre JOIN is inner because every stall has one.
STALL_SQL = """
SELECT s.stall_id, s.name, s.unit_number, s.is_active,
       h.centre_id, h.name AS centre_name, h.is_sheltered, h.latitude, h.longitude,
       c.cuisine_id, c.name AS cuisine_name,
       s.hygiene_grade, s.demerit_points, s.grade_awarded_on
  FROM stall s
  JOIN hawker_centre h ON h.centre_id = s.centre_id
  LEFT JOIN cuisine c ON c.cuisine_id = s.cuisine_id
"""

# Only dishes the stall sells today; stall_dish is the many-to-many link that carries the price.
DISH_SQL = """
SELECT sd.stall_id, d.dish_id, d.name, sd.price, sd.is_signature
  FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id
 WHERE sd.is_available = 1
"""


def _to_date(d) -> datetime | None:
    """A date as a midnight datetime (BSON has no date-only type)."""
    return datetime(d.year, d.month, d.day) if d else None


def build_documents(stall_ids: list[int] | None, version: int, db: Database | None = None) -> list[dict]:
    """Profile documents for the given stalls (all when None); writes nothing.

    Four reads, each batched over every requested stall so the cost does not grow with one query per stall:
    1. MariaDB: the stall rows with centre and cuisine.
    2. MariaDB: the available dishes of those stalls.
    3. MongoDB: Bayesian scores and histograms (hawkerhub/pipelines.bayesian_scores).
    4. MongoDB: the five newest reviews per stall and every review's dish tags.
    Then the pieces are merged in Python by stall_id.
    """
    db = mongo_db() if db is None else db
    where, params = "", ()
    # The ids become bind parameters (one %s each), never text in the SQL string.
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

    # Scores come from the MongoDB review documents, not from SQL `rating`, so the profile describes exactly
    # the reviews that a stall page lists. A stall with no reviews is absent here and gets empty scores below.
    scores = {doc["_id"]: doc for doc in db["reviews"].aggregate(bayesian_scores(stall_ids))}

    # Per stall: the five newest reviews, and every review's dish_tags to count dish mentions.
    ids = [s["stall_id"] for s in stalls]
    recent: dict[int, list] = {}
    mentions: dict[tuple[int, str], int] = {}
    # $match: only these stalls (served by the ix_stall_recent index on stall_id, created_at).
    # $sort before $group: $push keeps the incoming order, so each stall's list is newest first.
    # $substrCP cuts by code point, not byte, so a multi-byte character is never split in an excerpt.
    # $project: the first five become recent_reviews; all_tags keeps every review's tags for counting.
    # allowDiskUse lets a full rebuild (every stall) spill to disk instead of hitting the 100 MB sort limit.
    recent_pipeline = [
        {"$match": {"stall_id": {"$in": ids}}},
        {"$sort": {"stall_id": 1, "created_at": -1}},
        {"$group": {"_id": "$stall_id", "docs": {"$push": {"review_id": "$_id", "score": "$score",
                                                           "excerpt": {"$substrCP": ["$body", 0, 140]},
                                                           "created_at": "$created_at", "dish_tags": "$dish_tags"}}}},
        {"$project": {"recent": {"$slice": ["$docs", 5]}, "all_tags": "$docs.dish_tags"}},
    ]
    for doc in db["reviews"].aggregate(recent_pipeline, allowDiskUse=True):
        # dish_tags were only carried for counting, so they are dropped from the stored excerpts.
        # A mention is a tag equal to a dish name; tags that match no dish on the menu are simply unused.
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
        # The document shape must pass the stall_profiles validator (mongo/schema.py): nested objects for
        # centre, cuisine and hygiene, GeoJSON [longitude, latitude] for the 2dsphere index, and a scores
        # object that is always present (zeros and a full 5..1 histogram when there are no reviews).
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
    """Upsert profiles, keeping `preserve` fields and never going back in version; returns docs written.

    `version` is given by the worker (the change event's cluster time); the API leaves it out and gets
    the current time in milliseconds. The data is read after the version is chosen, so a profile is never
    stamped newer than the data it holds.
    """
    if stall_ids is not None and not stall_ids:  # [] = nothing to do (None = every stall)
        return 0
    db = mongo_db() if db is None else db
    version = version or int(time.time() * 1000)
    docs = build_documents(stall_ids, version, db)
    if not docs:
        return 0
    # Version guard: only a profile with an older (or no) source_version matches.
    # $set leaves the preserved fields alone; $setOnInsert nulls them on a new profile.
    # How the guard plays out per profile:
    # - no profile yet: the filter matches nothing, upsert inserts it (with the preserved fields as null,
    #   so seed_opening_hours can find it with {"opening_hours": None});
    # - an older profile: the filter matches, $set replaces every derived field and bumps the version;
    # - a newer profile: the filter does not match, so upsert tries to insert a second document with the
    #   same _id, and the _id unique index refuses it (E11000). That refusal IS the guard saying "skip".
    # ordered=False keeps going past a refused op, so one stale stall does not block the others.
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
        # The other ops in the batch still ran; the count is only used for logging, so 0 is good enough.
        return 0
    return result.upserted_count + result.modified_count


# Opening hours: {"mon": [["06:30", "14:00"]], ..., "sun": []}, empty on a rest day; generated.
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")  # same order as datetime.weekday() 0..6
_PATTERNS = [[("06:30", "14:00")], [("10:30", "15:00")], [("16:00", "22:30")], [("08:00", "20:00")],
             [("07:00", "11:00"), ("17:00", "21:00")], [("11:00", "14:30"), ("17:30", "21:30")]]


def seed_opening_hours(db: Database | None = None, only_missing: bool = True) -> int:
    """Generated weekly hours per stall, the same on every run (seeded by stall_id); returns updates.

    NEA data has no stall opening hours, so they are generated: one of six common hawker patterns and
    at most one rest day. Seeding the random generator with the stall id (times a prime, to spread the
    seeds) makes a reload give every stall the same hours as before. This is generated demo data.
    """
    db = mongo_db() if db is None else db
    # {"opening_hours": None} matches both a null field and a missing one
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
