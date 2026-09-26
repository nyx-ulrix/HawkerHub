"""Cross-store reconciliation between `rating` (MariaDB) and `reviews` (MongoDB).

Where this file sits: shared by the admin page (GET/POST /api/admin/consistency in app/admin.py)
and the background sweeper (sweep() in worker/profile_rebuilder.py).

Why it is needed: a review is written to two databases that cannot share one transaction
(see the protocol in app/reviews.py). If the process dies between the two writes, one side is
left without its partner. The write order makes sure only the harmless kinds of mismatch can
happen; this module finds them and tidies them up.

Failure predicates
  (a) a rating row whose review_doc_id names a document that does not exist
      (review insert failed after the SQL commit, or a delete died between stores);
  (b) a review document with no rating row: neither its rating_ref nor its
      (user_id, stall_id) pair matches a row.

Repair: for (a) the rating (the score) is kept and only its dangling pointer is set to NULL;
for (b) the document is deleted, because a review whose score MariaDB never accepted must not
be shown.
"""

from __future__ import annotations

from bson import ObjectId

from hawkerhub.db import mongo_db, sql_conn

RATINGS_WITH_DOC = "SELECT rating_id, user_id, stall_id, review_doc_id FROM rating WHERE review_doc_id IS NOT NULL"
RATINGS_ALL = "SELECT rating_id, user_id, stall_id FROM rating"
CLEAR_DOC_ID = "UPDATE rating SET review_doc_id = NULL WHERE rating_id = %s"


def find_orphans() -> dict:
    """Both kinds of orphan, plus how many rows/documents were checked. Changes nothing.

    Reads every rating row once and compares in Python using sets, so each check is one pass
    instead of one query per row.
    """
    db = mongo_db()
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(RATINGS_WITH_DOC)
        with_doc = cur.fetchall()
        cur.execute(RATINGS_ALL)
        all_rows = cur.fetchall()

    # (a) SQL -> Mongo: ask MongoDB which of the referenced _ids exist; the rest are dangling.
    wanted = [ObjectId(r["review_doc_id"]) for r in with_doc]
    present = {d["_id"] for d in db["reviews"].find({"_id": {"$in": wanted}}, {"_id": 1})}
    sql_orphans = [r for r in with_doc if ObjectId(r["review_doc_id"]) not in present]

    # (b) Mongo -> SQL: a document is fine if either its rating_ref or its (user, stall) pair
    # matches a rating row. Checking the pair too covers documents whose rating_ref was never set.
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
    """Delete orphan Mongo documents; clear review_doc_id on orphan SQL rows.

    Returns the counts plus everything find_orphans() reported. Running it twice is harmless:
    the second run finds nothing to fix.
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
