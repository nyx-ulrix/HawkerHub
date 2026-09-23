"""Review writes that span MariaDB (rating row) and MongoDB (review document).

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
  again — which the sweeper (worker/reconcile.py) repairs by clearing the pointer.

MongoDB writes use write concern "majority" so a rating never points at a document
that could be rolled back on failover.
"""

from __future__ import annotations

from datetime import datetime, timezone

from bson import ObjectId
from pymongo import WriteConcern

from app import queries
from hawkerhub import profiles
from hawkerhub.db import mongo_db, sql_conn


def reviews_col():
    return mongo_db()["reviews"].with_options(write_concern=WriteConcern("majority"))


def upsert_review(user_id: str, stall: dict, score: int, title: str | None, body: str, dish_tags: list[str]):
    """Create the user's review for the stall, or edit it if one exists. Returns (oid, rating_id)."""
    col = reviews_col()
    stall_id = stall["stall_id"]
    existing = col.find_one({"user_id": user_id, "stall_id": stall_id, "source": "user"})
    oid = existing["_id"] if existing else ObjectId()                        # step 1

    with sql_conn() as conn, conn.cursor() as cur:                             # step 2: SQL first
        cur.callproc("sp_upsert_rating", (user_id, stall_id, score, str(oid), 0))
        cur.execute("SELECT @_sp_upsert_rating_4 AS rating_id")
        rating_id = cur.fetchone()["rating_id"]
        conn.commit()

    now = datetime.now(timezone.utc)                                            # step 3: Mongo second
    if existing:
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
            "location": {"type": "Point", "coordinates": [float(stall["longitude"]), float(stall["latitude"])]},
            "photos": [], "replies": [], "edit_history": [], "helpful_votes": 0,
            "source": "user", "created_at": now, "updated_at": None,
        })
    profiles.rebuild([stall_id])                                               # step 4
    return oid, rating_id


def delete_review(oid: ObjectId) -> dict | None:
    """Mongo first, then SQL. Returns the deleted document (or None if it did not exist)."""
    doc = reviews_col().find_one_and_delete({"_id": oid})                      # step 1
    if doc is None:
        return None
    with sql_conn() as conn, conn.cursor() as cur:                             # step 2
        cur.execute(queries.RATING_DELETE_BY_DOC, (str(oid),))
        conn.commit()
    profiles.rebuild([doc["stall_id"]])
    return doc


def _path_to_reply(replies: list, target: ObjectId, prefix: str = "replies") -> str | None:
    """Dot path of the `replies` array belonging to reply `target`, at any depth."""
    for i, r in enumerate(replies):
        here = f"{prefix}.{i}.replies"
        if r.get("reply_id") == target:
            return here
        found = _path_to_reply(r.get("replies") or [], target, here)
        if found:
            return found
    return None


def add_reply(oid: ObjectId, parent_reply_id: str | None, user_id: str, body: str) -> bool:
    """$push a reply onto the review itself or onto the nested reply `parent_reply_id`."""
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
