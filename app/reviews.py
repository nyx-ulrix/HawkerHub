"""Review writes that span MariaDB (rating row) and MongoDB (review document).

Where this file sits:
    React review form -> app/routes.py (POST /api/stalls/<id>/review) -> this file
        -> MariaDB `rating` (the score: one per user per stall, with constraints)
        -> MongoDB `reviews` (the text, dish tags, nested replies, edit history)

The two halves point at each other: rating.review_doc_id holds the document's _id, and the
document's rating_ref holds the rating_id. That link is what the consistency check follows.

CROSS-STORE WRITE PROTOCOL — there is no transaction spanning both stores, so the
order of operations is what keeps the two sides reconcilable:

Create / update a review
  1. generate the ObjectId in Python (or reuse the existing document's _id on edit);
  2. CALL sp_upsert_rating(user_id, stall_id, score, oid_hex, @rating_id) inside a SQL
     transaction and COMMIT — the constrained relational row (UNIQUE user+stall,
     CHECK score) is written FIRST, so an invalid vote never reaches MongoDB;
  3. insert the MongoDB document with rating_ref = rating_id and _id = oid (on edit:
     $set body/score/title/updated_at and $push edit_history, keeping _id);
  4. profiles.rebuild([stall_id]) so the page is fresh (the change-stream worker
     rebuilds it again, idempotently).
  If step 3 fails the SQL row stays: its review_doc_id points at a document that does
  not exist, which is exactly failure predicate (a) in hawkerhub.consistency.

Delete a review
  1. delete the MongoDB document FIRST;
  2. delete the SQL rating row (by review_doc_id).
  A crash between 1 and 2 leaves a rating with a dangling review_doc_id — predicate (a)
  again — which the sweeper (sweep() in worker/profile_rebuilder.py) repairs by clearing the pointer.

MongoDB writes use write concern "majority" so a rating never points at a document
that could be rolled back on failover. ("majority" = the write is acknowledged only once most
members of the replica set have it, so losing the primary cannot undo it.)

The rest of the file turns review documents into the API's JSON shape (to_json) and handles
replies, which nest to any depth inside the review document.
"""

from __future__ import annotations

from datetime import datetime, timezone

from bson import ObjectId
from pymongo import WriteConcern

from app import queries
from hawkerhub import profiles
from hawkerhub.db import mongo_db, sql_conn


def reviews_col():
    """The MongoDB `reviews` collection, with majority write concern for every write."""
    return mongo_db()["reviews"].with_options(write_concern=WriteConcern("majority"))


def upsert_review(user_id: str, stall: dict, score: int, title: str | None, body: str, dish_tags: list[str]):
    """Create the user's review for the stall, or edit it if one exists. Returns (oid, rating_id).

    Writes `rating` (MariaDB, via sp_upsert_rating) and then `reviews` (MongoDB), then refreshes
    the stall's profile. Any database error in step 2 stops the function before MongoDB is touched.
    """
    col = reviews_col()
    stall_id = stall["stall_id"]
    existing = col.find_one({"user_id": user_id, "stall_id": stall_id, "source": "user"})
    # The ObjectId is made here, before either write, so the SQL row can store it in step 2
    # even though the MongoDB document does not exist yet.
    oid = existing["_id"] if existing else ObjectId()                        # step 1

    with sql_conn() as conn, conn.cursor() as cur:                             # step 2: SQL first
        # sp_upsert_rating is INSERT ... ON DUPLICATE KEY UPDATE on UNIQUE (user_id, stall_id):
        # a first review inserts, a second one updates the same row. ck_rating_score (1..5) is
        # checked here, so a bad score raises an error and nothing is written to MongoDB.
        cur.callproc("sp_upsert_rating", (user_id, stall_id, score, str(oid), 0))
        cur.execute(queries.out_rating_id)
        rating_id = cur.fetchone()["rating_id"]
        conn.commit()

    now = datetime.now(timezone.utc)                                            # step 3: Mongo second
    if existing:
        # Edit in place: $set the new values and $push the old ones onto edit_history,
        # so the review keeps its _id (and its link to the rating row) and its past versions.
        col.update_one(
            {"_id": oid},
            {"$set": {"score": score, "title": title, "body": body, "dish_tags": dish_tags,
                      "rating_ref": rating_id, "updated_at": now},
             "$push": {"edit_history": {"edited_at": now, "previous_body": existing["body"],
                                        "previous_score": existing["score"]}}},
        )
    else:
        # GeoJSON order is [longitude, latitude], the reverse of how people usually say it.
        col.insert_one({
            "_id": oid, "stall_id": stall_id, "user_id": user_id, "rating_ref": rating_id,
            "score": score, "title": title, "body": body, "language": "en", "dish_tags": dish_tags,
            "location": {"type": "Point", "coordinates": [float(stall["longitude"]), float(stall["latitude"])]},
            "photos": [], "replies": [], "edit_history": [], "helpful_votes": 0,
            "source": "user", "created_at": now, "updated_at": None,
        })
    profiles.rebuild([stall_id])                                               # step 4
    return oid, rating_id


def delete_review(oid: ObjectId) -> dict | None:
    """Mongo first, then SQL. Returns the deleted document (or None if it did not exist).

    If the process dies between the two steps, a rating row is left pointing at a missing
    document. That is predicate (a) in hawkerhub/consistency.py, which the sweeper repairs.
    """
    # find_one_and_delete returns the document it removed, so we learn its stall_id in one call.
    doc = reviews_col().find_one_and_delete({"_id": oid})                      # step 1
    if doc is None:
        return None
    with sql_conn() as conn, conn.cursor() as cur:                             # step 2
        cur.execute(queries.rating_delete_by_doc, (str(oid),))
        conn.commit()
    profiles.rebuild([doc["stall_id"]])
    return doc


def _path_to_reply(replies: list, target: ObjectId, prefix: str = "replies") -> str | None:
    """Dot path of the `replies` array belonging to reply `target`, at any depth.

    MongoDB addresses nested arrays by position, e.g. "replies.0.replies.2.replies" = the replies
    of the third reply to the first reply. This walks the tree depth-first to build that path.
    """
    for i, r in enumerate(replies):
        here = f"{prefix}.{i}.replies"
        if r.get("reply_id") == target:
            return here
        found = _path_to_reply(r.get("replies") or [], target, here)
        if found:
            return found
    return None


def add_reply(oid: ObjectId, parent_reply_id: str | None, user_id: str, body: str) -> bool:
    """$push a reply onto the review itself or onto the nested reply `parent_reply_id`.

    Returns False when the review or the parent reply does not exist (the endpoint answers 404).
    Replies live only in MongoDB; they have no score, so MariaDB is not involved.
    """
    col = reviews_col()
    reply = {"reply_id": ObjectId(), "user_id": user_id, "body": body,
             "created_at": datetime.now(timezone.utc), "replies": []}
    path = "replies"
    if parent_reply_id:
        doc = col.find_one({"_id": oid}, {"replies": 1})
        if not doc:
            return False
        path = _path_to_reply(doc.get("replies") or [], ObjectId(parent_reply_id))  # walk the tree in Python
        if not path:
            return False
    return col.update_one({"_id": oid}, {"$push": {path: reply}}).matched_count == 1


def utc(dt: datetime | None) -> datetime | None:
    """PyMongo returns naive UTC datetimes; mark them UTC so the API writes the right offset."""
    return dt.replace(tzinfo=timezone.utc) if dt is not None and dt.tzinfo is None else dt


def to_json(doc: dict, names: dict[str, str], user: dict | None) -> dict:
    """A review document as the API's Review shape (docs/api.md); replies nest to any depth.

    `names` maps user_id -> display name (from MariaDB); `user` is the viewer, used only to work
    out can_delete (the author, a moderator or an admin).
    """
    def author(uid: str) -> str:
        # Fall back to the start of the id if the user row is gone (e.g. an imported review).
        return names.get(uid, uid[:8])

    def reply(r: dict) -> dict:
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
    """Every user_id mentioned in the reviews and their nested replies (for display names)."""
    ids: set[str] = set()

    def walk(items):
        for r in items:
            ids.add(r["user_id"])
            walk(r.get("replies") or [])

    for d in docs:
        ids.add(d["user_id"])
        walk(d.get("replies") or [])
    return ids


if __name__ == "__main__":  # self-check for the reply-tree walker: python -m app.reviews
    a, b, c = ObjectId(), ObjectId(), ObjectId()
    tree = [{"reply_id": a, "replies": [{"reply_id": b, "replies": [{"reply_id": c, "replies": []}]}]}, {"reply_id": ObjectId(), "replies": []}]
    assert _path_to_reply(tree, a) == "replies.0.replies"
    assert _path_to_reply(tree, c) == "replies.0.replies.0.replies.0.replies"
    assert _path_to_reply(tree, ObjectId()) is None
    print("ok")
