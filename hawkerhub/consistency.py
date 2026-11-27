"""Find and repair orphans between `rating` (MariaDB) and `reviews` (MongoDB).

(a) a rating row whose review_doc_id names a missing document: the pointer is set to NULL.
(b) a review document with no rating row (by rating_ref or user/stall pair): it is deleted.

Why orphans can exist at all: a review is a rating row in MariaDB plus a document in MongoDB, and no
transaction spans both stores (app/reviews.py). So the link between them is kept by protocol, and this
module is the check that the protocol held.

Where each shape comes from:
(a) A dangling pointer. app/reviews.py orders its writes so that any crash between the two steps leaves
    exactly this shape: on create the row is committed before the document is inserted, and on delete
    the document is removed before the row. The vote itself is real, only its text is missing, so the
    repair keeps the row and sets review_doc_id to NULL (a score-only vote).
(b) A text with no vote. The API never produces it, but other paths can: the rating foreign keys are
    ON DELETE CASCADE from app_user and stall, and a cascade inside MariaDB cannot reach MongoDB; a
    store restored from a backup without the other; or a document written straight into MongoDB.
    A review without its vote would show text that no score or SQL ranking backs, so it is deleted.

The repair is idempotent: it recomputes the orphans every time and only acts on what it finds, so a
second run straight after the first finds nothing and changes nothing. It is run by the worker's
timed sweep (worker/profile_rebuilder.py), by `--once`, and by the admin page (POST /api/admin/consistency).

Limit: the SQL reads and the MongoDB reads are not one snapshot of both stores. A review being written
at the very moment of a sweep can look like shape (a) (row committed, document not yet inserted), and the
repair would then clear the pointer of a review that completes a moment later. The review still shows
(pages read the text from MongoDB) and its next edit sets the pointer again through sp_upsert_rating.
The sweep runs rarely (hourly by default) to keep that window small.
"""

from __future__ import annotations

from bson import ObjectId

from hawkerhub.db import mongo_db, sql_conn

RATINGS_WITH_DOC = "SELECT rating_id, user_id, stall_id, review_doc_id FROM rating WHERE review_doc_id IS NOT NULL"
RATINGS_ALL = "SELECT rating_id, user_id, stall_id FROM rating"
CLEAR_DOC_ID = "UPDATE rating SET review_doc_id = NULL WHERE rating_id = %s"


def find_orphans() -> dict:
    """Both kinds of orphan plus how many rows/documents were checked. Changes nothing.

    Cost: one pass over `rating` in MariaDB, one $in lookup by _id and one projected scan of `reviews`
    in MongoDB. Both stores are read whole because a cross-store join has to happen in Python; at this
    project's data size that stays quick; the admin page is the only caller a person waits on.
    """
    db = mongo_db()
    # both SQL reads on one connection, then it is closed before the MongoDB work starts
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(RATINGS_WITH_DOC)
        with_doc = cur.fetchall()
        cur.execute(RATINGS_ALL)
        all_rows = cur.fetchall()

    # (a) rating rows whose document is missing
    # Ask MongoDB only for the ids SQL names ($in on _id uses the primary index), and project just _id,
    # so no review text crosses the wire. Any named id that does not come back is a dangling pointer.
    # The CHECK ck_rating_doc_id guarantees 24 hex characters, so ObjectId() cannot fail on a stored value.
    wanted = [ObjectId(r["review_doc_id"]) for r in with_doc]
    present = {d["_id"] for d in db["reviews"].find({"_id": {"$in": wanted}}, {"_id": 1})}
    sql_orphans = [r for r in with_doc if ObjectId(r["review_doc_id"]) not in present]

    # (b) documents matching no rating row by id or by (user, stall)
    # A document is kept if EITHER link still finds a row. The pair test is the safety net: it keeps a
    # review whose rating_ref is missing or out of date (for example after the SQL side was reloaded and
    # rating ids were renumbered) as long as that user still has a vote on that stall, because
    # uq_rating_user_stall makes the pair identify the row just as well as the id does.
    by_id = {r["rating_id"] for r in all_rows}
    by_pair = {(r["user_id"], r["stall_id"]) for r in all_rows}
    mongo_orphans = [
        {"_id": str(d["_id"]), "user_id": d["user_id"], "stall_id": d["stall_id"], "rating_ref": d.get("rating_ref")}
        for d in db["reviews"].find({}, {"user_id": 1, "stall_id": 1, "rating_ref": 1})
        if d.get("rating_ref") not in by_id and (d["user_id"], d["stall_id"]) not in by_pair
    ]
    return {"sql_orphans": sql_orphans, "mongo_orphans": mongo_orphans,
            "checked_sql": len(with_doc), "checked_mongo": db["reviews"].estimated_document_count()}


def repair() -> dict:
    """Delete orphan documents and clear review_doc_id on orphan rows; safe to rerun.

    The two repairs are independent (an (a) row and a (b) document are never the same review), so their
    order does not matter. Clearing the pointer is chosen over deleting the row because the vote is a
    valid fact on its own; deleting the document is chosen over inventing a vote for it because a score
    must come from the user. Each UPDATE matches by primary key, so rerunning it is harmless.
    """
    found = find_orphans()
    deleted = 0
    if found["mongo_orphans"]:
        deleted = mongo_db()["reviews"].delete_many(
            {"_id": {"$in": [ObjectId(d["_id"]) for d in found["mongo_orphans"]]}}).deleted_count
    cleared = 0
    if found["sql_orphans"]:
        with sql_conn() as conn, conn.cursor() as cur:
            cleared = cur.executemany(CLEAR_DOC_ID, [(r["rating_id"],) for r in found["sql_orphans"]])
            conn.commit()
    return {"mongo_deleted": deleted, "sql_cleared": cleared, **found}
