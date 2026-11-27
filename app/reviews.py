"""Review writes across MariaDB (rating row) and MongoDB (review document), plus the Review JSON shape.

No transaction spans both stores: write SQL first then Mongo; delete Mongo first then SQL.
A crash in between leaves predicate (a) in hawkerhub/consistency.py, which the sweeper repairs.

Why two stores for one review:
- The score is a fact that other facts depend on (one vote per user per stall, the CHECK on 1..5,
  the SQL views and mv_stall_scores that rank stalls). It lives in MariaDB as a `rating` row.
- The text is a flexible, nested document (title, body, dish tags, photos, a reply tree of any depth,
  an edit history). It lives in MongoDB as a `reviews` document.
- The two point at each other: rating.review_doc_id holds the document's ObjectId as 24 hex
  characters, and the document's rating_ref holds rating.rating_id.

Why the write order is not the same for create and delete:
MariaDB and MongoDB cannot share one transaction, so a crash (or an error) can stop us half way.
Both orders are chosen so that the half-done state is always the same, harmless shape: a rating row
whose review_doc_id names a document that does not exist (shape (a)). The opposite shape, a visible
review text with no vote behind it, is never produced by this module. Shape (a) is easy to repair:
consistency.repair() sets the pointer to NULL, which leaves a plain score-only vote.

Steps on create or edit, and what a failure at each step leaves behind:
1. Pick the ObjectId in Python. Nothing is written yet.
2. sp_upsert_rating, then COMMIT. If this fails (a score outside 1..5 trips ck_rating_score, an
   unknown stall trips the foreign key), nothing is written in either store and the API answers 400.
3. Insert or update the MongoDB document. If this fails after step 2 committed (MongoDB down, the
   validator refusing the document), a new review leaves shape (a); an edit leaves the new score in
   MariaDB next to the old text in MongoDB until the user saves again.
4. Rebuild the stall's profile. If this fails, the review itself is saved; the change-stream worker
   (worker/profile_rebuilder.py) sees the MongoDB write and rebuilds the profile as a backstop.

Steps on delete:
1. find_one_and_delete the document (atomic: two deletes at once cannot both get it). The review
   disappears from every page at this moment.
2. Delete the rating row. If this fails, the row is left pointing at the deleted document, shape (a);
   repair clears the pointer, so the score stays as a score-only vote until someone removes it.
3. Rebuild the stall's profile (with the same worker backstop as above).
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
    """Create or edit the user's review of the stall. Returns (oid, rating_id).

    `stall` is the v_stall_directory row the route already loaded, so the stall is known to exist and
    its coordinates can be copied onto the document (reviews carry a GeoJSON point for the 2dsphere index).
    """
    col = reviews_col()
    stall_id = stall["stall_id"]
    # Is this an edit? Only "user" reviews count: the partial unique index uq_user_stall_user_source
    # allows one per (user, stall) among them, so this finds at most one document.
    # Race: two first-time submits at the same moment can both see None here. Both upserts hit the same
    # rating row (uq_rating_user_stall), the second one's ObjectId wins in SQL, and the second insert_one
    # is refused by the unique index (DuplicateKeyError, a 400). That leaves the row pointing at the
    # refused id, which is shape (a) and is repaired by the sweep.
    existing = col.find_one({"user_id": user_id, "stall_id": stall_id, "source": "user"})
    # step 1: make the id first so the SQL row can point at the document before it exists
    oid = existing["_id"] if existing else ObjectId()

    # The procedure is one INSERT ... ON DUPLICATE KEY UPDATE, so the row is created or updated in a
    # single atomic statement. Its OUT parameter (the rating id) is read back from the session variable
    # PyMySQL assigns to it, on the same connection, before the commit. The trailing 0 is only the
    # placeholder for that OUT parameter.
    # If anything raises inside the `with`, the connection closes without commit, so MariaDB rolls back.
    with sql_conn() as conn, conn.cursor() as cur:  # step 2: SQL first; a bad score fails here, before Mongo
        cur.callproc("sp_upsert_rating", (user_id, stall_id, score, str(oid), 0))
        cur.execute(queries.out_rating_id)
        rating_id = cur.fetchone()["rating_id"]
        conn.commit()

    # From here on the SQL row is durable. Any failure below leaves the protocol half done (see the
    # module docstring); the write concern "majority" means a document we did write survives a failover.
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
        # A new document gets every field the reviews validator and the read code expect, with empty
        # arrays rather than missing keys, so later $push updates and readers never meet a missing field.
        col.insert_one({
            "_id": oid, "stall_id": stall_id, "user_id": user_id, "rating_ref": rating_id,
            "score": score, "title": title, "body": body, "language": "en", "dish_tags": dish_tags,
            # GeoJSON order is [longitude, latitude]
            "location": {"type": "Point", "coordinates": [float(stall["longitude"]), float(stall["latitude"])]},
            "photos": [], "replies": [], "edit_history": [], "helpful_votes": 0,
            "source": "user", "created_at": now, "updated_at": None,
        })
    # Step 4: refresh the stall's read model now, so the user sees the new score straight away.
    # The worker would get there too from the change stream; doing it here removes the wait.
    profiles.rebuild([stall_id])  # step 4
    return oid, rating_id


def delete_review(oid: ObjectId) -> dict | None:
    """Mongo first, then SQL. Returns the deleted document, or None if it did not exist.

    The caller (routes.review_delete) has already checked that the viewer may delete it.
    """
    doc = reviews_col().find_one_and_delete({"_id": oid})  # step 1; also gives us its stall_id
    if doc is None:
        # someone else deleted it between the route's check and here; nothing left to do
        return None
    # The row is found by the document id (ix_rating_doc), not by (user, stall): a moderator's delete
    # must remove the author's vote, and the pointer is the link that names exactly that row.
    with sql_conn() as conn, conn.cursor() as cur:  # step 2
        cur.execute(queries.rating_delete_by_doc, (str(oid),))
        conn.commit()
    profiles.rebuild([doc["stall_id"]])
    return doc


def _path_to_reply(replies: list, target: ObjectId, prefix: str = "replies") -> str | None:
    """Dot path of reply `target`'s own `replies` array, e.g. "replies.0.replies.2.replies".

    Replies nest to any depth inside the review document (an embedded tree, read in one fetch with the
    review). MongoDB's $push needs a concrete dot path to the array, so this walks the tree depth first
    and builds the path from the array positions on the way down.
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
    """$push a reply onto the review or a nested reply; False if either is missing."""
    col = reviews_col()
    reply = {"reply_id": ObjectId(), "user_id": user_id, "body": body,
             "created_at": datetime.now(timezone.utc), "replies": []}
    path = "replies"
    # A nested reply needs two round trips: read the tree to find the path, then $push to it.
    # Positions only grow (replies are appended and never removed), so a path found here still points
    # at the same reply when the update runs, even if someone else replied in between.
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
    """A review document as the API's Review shape; `user` is the viewer (for can_delete).

    `names` comes from one SQL query for every user id in the page (see user_ids_in), so a page of
    reviews costs one MariaDB round trip for display names instead of one per review or reply.
    Display names are not copied into the documents, so a renamed user shows the new name everywhere.
    can_delete mirrors the check in routes.review_delete; the server still enforces it there.
    """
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
