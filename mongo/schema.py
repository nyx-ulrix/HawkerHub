"""MongoDB collections, $jsonSchema validators and indexes, applied through PyMongo.

`mongo/01_collections.js` is the same definition for mongosh; keep the two in step.
"""

from __future__ import annotations

from pymongo import ASCENDING, DESCENDING, GEOSPHERE, TEXT
from pymongo.database import Database

# MongoDB is schemaless by default; a $jsonSchema validator gives back the type and range checks that MariaDB
# gets from column types and CHECKs, so a buggy writer is refused at the database and not only in Python.
# Why each rule:
#   required        the fields every reader relies on; optional ones (title, photos, replies) may be absent.
#   stall_id int    must match MariaDB stall.stall_id exactly; a string "12" would silently never join.
#   user_id pattern a CHAR(36) UUID like app_user.user_id, so the cross-store (user, stall) pair can be matched.
#   rating_ref      long/int/null: null only for the short moment before the SQL id is known (bulk loads).
#   score 1..5      the same range as ck_rating_score, so both stores agree on what a valid vote is.
#   body minLength  an empty review is refused here as well as in the API.
#   location        a GeoJSON Point with exactly two numbers, the shape a 2dsphere index needs.
#   replies         left as a plain array: replies nest to any depth, which $jsonSchema cannot describe neatly.
# The text half of a rating; rating_ref = rating.rating_id; source is "user" (the seed data uses it too) or "import" (reserved for bulk imports).
REVIEW_SCHEMA = {
    "bsonType": "object",
    "required": ["stall_id", "user_id", "score", "body", "source", "created_at"],
    "properties": {
        "stall_id": {"bsonType": "int"},
        "user_id": {"bsonType": "string", "pattern": "^[0-9a-f-]{36}$"},
        "rating_ref": {"bsonType": ["long", "int", "null"]},
        "score": {"bsonType": "int", "minimum": 1, "maximum": 5},
        "title": {"bsonType": ["string", "null"]},
        "body": {"bsonType": "string", "minLength": 1},
        "language": {"bsonType": "string"},
        "dish_tags": {"bsonType": "array", "items": {"bsonType": "string"}},
        "location": {
            "bsonType": "object",
            "required": ["type", "coordinates"],
            "properties": {
                "type": {"enum": ["Point"]},
                "coordinates": {"bsonType": "array", "minItems": 2, "maxItems": 2},
            },
        },
        "photos": {"bsonType": "array", "items": {"bsonType": "object", "required": ["url"]}},
        "replies": {"bsonType": "array"},
        "edit_history": {"bsonType": "array"},
        "helpful_votes": {"bsonType": "int", "minimum": 0},
        "source": {"enum": ["user", "import"]},
        "created_at": {"bsonType": "date"},
        "updated_at": {"bsonType": ["date", "null"]},
    },
}

# This is a read model: every field is derived from MariaDB plus the reviews collection, so the validator
# mainly guards the rebuild code. recent_reviews maxItems 5 caps the document size, and source_version is
# required because the version guard in hawkerhub/profiles.py compares it on every write.
# One denormalised page per stall, _id = stall_id; built by hawkerhub/profiles.py.
PROFILE_SCHEMA = {
    "bsonType": "object",
    "required": ["_id", "name", "centre", "location", "scores", "refreshed_at", "source_version"],
    "properties": {
        "_id": {"bsonType": "int"},
        "name": {"bsonType": "string"},
        "centre": {"bsonType": "object", "required": ["centre_id", "name"]},
        "cuisine": {"bsonType": ["object", "null"]},
        "hygiene": {"bsonType": ["object", "null"]},
        "opening_hours": {"bsonType": ["object", "null"]},
        "location": {"bsonType": "object", "required": ["type", "coordinates"]},
        "scores": {"bsonType": "object", "required": ["raw_mean", "bayesian", "review_count", "histogram"]},
        "top_dishes": {"bsonType": "array"},
        "recent_reviews": {"bsonType": "array", "maxItems": 5},
        "refreshed_at": {"bsonType": "date"},
        "source_version": {"bsonType": ["long", "int"]},
    },
}

# One GeoJSON Feature per hawker centre, as published by NEA, plus photos and a map link.
# properties is left open (any object) because it is NEA's own attribute set and is stored as published.
CENTRE_GEO_SCHEMA = {
    "bsonType": "object",
    "required": ["centre_id", "type", "geometry", "properties", "ingested_at"],
    "properties": {
        "centre_id": {"bsonType": "int"},
        "type": {"enum": ["Feature"]},
        "geometry": {"bsonType": "object", "required": ["type", "coordinates"]},
        "properties": {"bsonType": "object"},
        "ingested_at": {"bsonType": "date"},
    },
}

COLLECTIONS = ("reviews", "stall_profiles", "weather_readings", "centre_geo")


def apply(db: Database) -> None:
    """Drop and recreate the collections with validators and indexes (deletes all their data)."""
    for name in COLLECTIONS:
        db.drop_collection(name)

    # validationLevel strict checks every insert and update (not only documents that were valid before);
    # the default validationAction "error" rejects the write instead of only logging it.
    db.create_collection("reviews", validator={"$jsonSchema": REVIEW_SCHEMA}, validationLevel="strict")
    reviews = db["reviews"]
    # a stall's reviews, newest first
    reviews.create_index([("stall_id", ASCENDING), ("created_at", DESCENDING)], name="ix_stall_recent")
    # one site review per user per stall, like UNIQUE (user_id, stall_id) on `rating`; imports exempt
    reviews.create_index(
        [("user_id", ASCENDING), ("stall_id", ASCENDING)],
        name="uq_user_stall_user_source", unique=True, partialFilterExpression={"source": "user"},
    )
    # full-text search; a title match counts most
    reviews.create_index(
        [("title", TEXT), ("body", TEXT), ("dish_tags", TEXT)],
        name="ix_text", weights={"title": 5, "dish_tags": 3, "body": 1}, default_language="english",
        language_override="text_language",  # `language` is the UI locale (en/zh/ms), not a stemmer name
    )
    # 2dsphere on each review's point (reviews near a place); the live near-me search does not use it
    reviews.create_index([("location", GEOSPHERE)], name="ix_geo")
    # find the review that belongs to a SQL rating id (the reverse of rating.review_doc_id); sparse leaves out
    # documents that have no rating_ref field at all
    reviews.create_index([("rating_ref", ASCENDING)], name="ix_rating_ref", sparse=True)

    db.create_collection("stall_profiles", validator={"$jsonSchema": PROFILE_SCHEMA})
    profiles = db["stall_profiles"]
    # stall_profiles indexes follow the read paths: $geoNear (benchmark only, the live near-me uses MariaDB
    # sp_stalls_near), the leaderboard sort, a centre's stalls ranked by score (equality then sort key, so the
    # index returns them already in order), the grade filter, and name/dish text search
    profiles.create_index([("location", GEOSPHERE)], name="ix_geo")
    profiles.create_index([("scores.bayesian", DESCENDING)], name="ix_bayesian")
    profiles.create_index([("centre.centre_id", ASCENDING), ("scores.bayesian", DESCENDING)], name="ix_centre_rank")
    profiles.create_index([("hygiene.grade", ASCENDING)], name="ix_grade")
    profiles.create_index([("name", TEXT), ("top_dishes.name", TEXT)], name="ix_text", weights={"name": 5, "top_dishes.name": 2})

    # time-series collection; readings expire after a year
    # A time-series collection stores readings in compressed buckets per station (metaField) and time span
    # (granularity), which suits many small append-only readings; expireAfterSeconds is the built-in TTL.
    db.create_collection(
        "weather_readings",
        timeseries={"timeField": "ts", "metaField": "station", "granularity": "minutes"},
        expireAfterSeconds=60 * 60 * 24 * 365,
    )
    db["weather_readings"].create_index([("station.id", ASCENDING), ("ts", DESCENDING)], name="ix_station_ts")

    db.create_collection("centre_geo", validator={"$jsonSchema": CENTRE_GEO_SCHEMA})
    # unique centre_id: one Feature per MariaDB centre, so the join from hawker_centre is one-to-one
    db["centre_geo"].create_index([("centre_id", ASCENDING)], name="uq_centre", unique=True)
    db["centre_geo"].create_index([("geometry", GEOSPHERE)], name="ix_geo")
