"""MongoDB collection definitions, applied through PyMongo.

Where this file sits: run once when the databases are set up (by the loader), before any data is
inserted. It creates the four collections, their validators and their indexes.

`mongo/01_collections.js` is the same definition as a mongosh script (for running by hand
and for the report). Keep the two in step.

MongoDB does not need a schema, but these collections have one anyway: a `$jsonSchema`
validator makes the server reject a document with a missing field or a wrong type, much like
NOT NULL and CHECK constraints in SQL. The fields that vary a lot (replies, photos, opening
hours) are left loosely typed, which is why they live in MongoDB in the first place.
"""

from __future__ import annotations

from pymongo import ASCENDING, DESCENDING, GEOSPHERE, TEXT
from pymongo.database import Database

# One review: the text half of a rating (MariaDB `rating` holds the score). user_id is the
# app_user UUID; rating_ref is the rating row's id (see app/reviews.py). "source" separates reviews
# written on the site ("user") from the bulk-loaded sample reviews ("import").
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
    """Drop and recreate the four collections with validators and indexes.

    Destructive: every existing document in these collections is deleted. Meant for a fresh load.
    """
    for name in COLLECTIONS:
        db.drop_collection(name)

    db.create_collection("reviews", validator={"$jsonSchema": REVIEW_SCHEMA}, validationLevel="strict")
    reviews = db["reviews"]
    # A stall's reviews, newest first: the paged review list on a stall page.
    reviews.create_index([("stall_id", ASCENDING), ("created_at", DESCENDING)], name="ix_stall_recent")
    # One site review per user per stall, the same rule as UNIQUE (user_id, stall_id) on `rating`.
    # "Partial": it only applies to source = "user", so imported sample reviews are not limited.
    reviews.create_index(
        [("user_id", ASCENDING), ("stall_id", ASCENDING)],
        name="uq_user_stall_user_source", unique=True, partialFilterExpression={"source": "user"},
    )
    # Full-text search over reviews; weights make a match in the title count most.
    reviews.create_index(
        [("title", TEXT), ("body", TEXT), ("dish_tags", TEXT)],
        name="ix_text", weights={"title": 5, "dish_tags": 3, "body": 1}, default_language="english",
        language_override="text_language",  # `language` is the UI locale (en/zh/ms), not a stemmer name
    )
    reviews.create_index([("location", GEOSPHERE)], name="ix_geo")
    # sparse: documents without a rating_ref are left out of the index.
    reviews.create_index([("rating_ref", ASCENDING)], name="ix_rating_ref", sparse=True)

    db.create_collection("stall_profiles", validator={"$jsonSchema": PROFILE_SCHEMA})
    profiles = db["stall_profiles"]
    profiles.create_index([("location", GEOSPHERE)], name="ix_geo")
    profiles.create_index([("scores.bayesian", DESCENDING)], name="ix_bayesian")
    profiles.create_index([("centre.centre_id", ASCENDING), ("scores.bayesian", DESCENDING)], name="ix_centre_rank")
    profiles.create_index([("hygiene.grade", ASCENDING)], name="ix_grade")
    profiles.create_index([("name", TEXT), ("top_dishes.name", TEXT)], name="ix_text", weights={"name": 5, "top_dishes.name": 2})

    # A time-series collection: MongoDB stores readings grouped by station and time, which is
    # compact and fast for "per hour" rollups. Readings older than a year expire automatically.
    db.create_collection(
        "weather_readings",
        timeseries={"timeField": "ts", "metaField": "station", "granularity": "minutes"},
        expireAfterSeconds=60 * 60 * 24 * 365,
    )
    db["weather_readings"].create_index([("station.id", ASCENDING), ("ts", DESCENDING)], name="ix_station_ts")

    db.create_collection("centre_geo", validator={"$jsonSchema": CENTRE_GEO_SCHEMA})
    db["centre_geo"].create_index([("centre_id", ASCENDING)], name="uq_centre", unique=True)
    db["centre_geo"].create_index([("geometry", GEOSPHERE)], name="ix_geo")
