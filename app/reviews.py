"""Review writes across MariaDB (rating row) and MongoDB (review document), plus the Review JSON shape.

No transaction spans both stores: write SQL first then Mongo; delete Mongo first then SQL.
A crash in between leaves predicate (a) in hawkerhub/consistency.py, which the sweeper repairs.
"""

from __future__ import annotations

from datetime import datetime, timezone

from bson import ObjectId
from pymongo import WriteConcern

from app import queries
from hawkerhub import profiles
from hawkerhub.db import mongo_db, sql_conn


def reviews_col():
    """The `reviews` collection with majority write concern (a write cannot be rolled back on failover)."""
    return mongo_db()["reviews"].with_options(write_concern=WriteConcern("majority"))


def upsert_review(user_id: str, stall: dict, score: int, title: str | None, body: str, dish_tags: list[str]):
    """Create or edit the user's review of the stall. Returns (oid, rating_id)."""
    col = reviews_col()
    stall_id = stall["stall_id"]
    existing = col.find_one({"user_id": user_id, "stall_id": stall_id, "source": "user"})
    # step 1: make the id first so the SQL row can point at the document before it exists
    oid = existing["_id"] if existing else ObjectId()

    with sql_conn() as conn, conn.cursor() as cur:  # step 2: SQL first; a bad score fails here, before Mongo
        cur.callproc("sp_upsert_rating", (user_id, stall_id, score, str(oid), 0))
        cur.execute(queries.out_rating_id)
        rating_id = cur.fetchone()["rating_id"]
        conn.commit()

    now = datetime.now(timezone.utc)  # step 3: Mongo second
    if existing:
        # edit in place, keeping _id and pushing the old version onto edit_history
        col.update_one(
            {"_id": oid},
            {"$set": {"score": score, "title": title, "body": body, "dish_tags": dish_tags,
                      "rating_ref": rating_id, "updated_at": now},
             "$push": {"edit_history": {"edited_at": now, "previous_body": existing["body"],
                                        "previous_score": existing["score"]}}},
        )
    else:
        col.insert_one({
            "_id": oid, "stall_id": stall_id, "user_id": user_id, "rating_ref": rating_id,
            "score": score, "title": title, "body": body, "language": "en", "dish_tags": dish_tags,
            # GeoJSON order is [longitude, latitude]
            "location": {"type": "Point", "coordinates": [float(stall["longitude"]), float(stall["latitude"])]},
            "photos": [], "replies": [], "edit_history": [], "helpful_votes": 0,
            "source": "user", "created_at": now, "updated_at": None,
        })
    profiles.rebuild([stall_id])  # step 4
    return oid, rating_id


def delete_review(oid: ObjectId) -> dict | None:
    """Mongo first, then SQL. Returns the deleted document, or None if it did not exist."""
    doc = reviews_col().find_one_and_delete({"_id": oid})  # step 1; also gives us its stall_id
    if doc is None:
        return None
    with sql_conn() as conn, conn.cursor() as cur:  # step 2
        cur.execute(queries.rating_delete_by_doc, (str(oid),))
        conn.commit()
    profiles.rebuild([doc["stall_id"]])
    return doc


def _path_to_reply(replies: list, target: ObjectId, prefix: str = "replies") -> str | None:
    """Dot path of reply `target`'s own `replies` array, e.g. "replies.0.replies.2.replies"."""
    for i, r in enumerate(replies):
        here = f"{prefix}.{i}.replies"
        if r.get("reply_id") == target:
            return here
        found = _path_to_reply(r.get("replies") or [], target, here)
        if found:
            return found
    return None


def add_reply(oid: ObjectId, parent_reply_id: str | None, user_id: str, body: str) -> bool:
    """$push a reply onto the review or a nested reply; False if either is missing."""
    col = reviews_col()
    reply = {"reply_id": ObjectId(), "user_id": user_id, "body": body,
             "created_at": datetime.now(timezone.utc), "replies": []}
    path = "replies"
    if parent_reply_id:
        doc = col.find_one({"_id": oid}, {"replies": 1})
        if not doc:
            return False
        path = _path_to_reply(doc.get("replies") or [], ObjectId(parent_reply_id))
        if not path:
            return False
    return col.update_one({"_id": oid}, {"$push": {path: reply}}).matched_count == 1


def utc(dt: datetime | None) -> datetime | None:
    """Mark PyMongo's naive UTC datetimes as UTC."""
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def to_json(doc: dict, names: dict[str, str], user: dict | None) -> dict:
    """A review document as the API's Review shape; `user` is the viewer (for can_delete)."""
    def author(uid: str) -> str:
        """Display name for a user id."""
        return names.get(uid, uid[:8])  # start of the id if the user row is gone

    def reply(r: dict) -> dict:
        """Shape one reply (and its nested replies) for the API."""
        return {"reply_id": r["reply_id"], "author": author(r["user_id"]), "body": r["body"],
                "created_at": utc(r.get("created_at")), "replies": [reply(x) for x in r.get("replies") or []]}

    return {
        "review_id": doc["_id"], "user_id": doc["user_id"], "author": author(doc["user_id"]),
        "score": doc["score"], "title": doc.get("title"), "body": doc["body"],
        "dish_tags": doc.get("dish_tags") or [], "photos": doc.get("photos") or [],
        "helpful_votes": doc.get("helpful_votes", 0),
        "created_at": utc(doc.get("created_at")), "updated_at": utc(doc.get("updated_at")),
        "edit_history": [{"edited_at": utc(e.get("edited_at")), "previous_body": e.get("previous_body")}
                         for e in doc.get("edit_history") or []],
        "replies": [reply(r) for r in doc.get("replies") or []],
        "can_delete": bool(user and (user["user_id"] == doc["user_id"] or user["role"] in ("moderator", "admin"))),
    }


def user_ids_in(docs: list[dict]) -> set[str]:
    """Every user_id in the reviews and their nested replies."""
    ids: set[str] = set()

    def walk(items):
        """Collect every user id in a reply thread, however deep."""
        for r in items:
            ids.add(r["user_id"])
            walk(r.get("replies") or [])

    walk(docs)
    return ids


if __name__ == "__main__":  # self-check: python -m app.reviews
    a, b, c = ObjectId(), ObjectId(), ObjectId()
    tree = [{"reply_id": a, "replies": [{"reply_id": b, "replies": [{"reply_id": c, "replies": []}]}]}, {"reply_id": ObjectId(), "replies": []}]
    assert _path_to_reply(tree, a) == "replies.0.replies"
    assert _path_to_reply(tree, c) == "replies.0.replies.0.replies.0.replies"
    assert _path_to_reply(tree, ObjectId()) is None
    assert user_ids_in([{"user_id": "u1", "replies": [{"user_id": "u2", "replies": [{"user_id": "u3"}]}]}]) == {"u1", "u2", "u3"}
    print("ok")
