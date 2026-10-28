"""Find and repair orphans between `rating` (MariaDB) and `reviews` (MongoDB).

(a) a rating row whose review_doc_id names a missing document: the pointer is set to NULL.
(b) a review document with no rating row (by rating_ref or user/stall pair): it is deleted.
"""

from __future__ import annotations

from bson import ObjectId

from hawkerhub.db import mongo_db, sql_conn

RATINGS_WITH_DOC = "SELECT rating_id, user_id, stall_id, review_doc_id FROM rating WHERE review_doc_id IS NOT NULL"
RATINGS_ALL = "SELECT rating_id, user_id, stall_id FROM rating"
CLEAR_DOC_ID = "UPDATE rating SET review_doc_id = NULL WHERE rating_id = %s"


def find_orphans() -> dict:
    """Both kinds of orphan plus how many rows/documents were checked. Changes nothing."""
    db = mongo_db()
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(RATINGS_WITH_DOC)
        with_doc = cur.fetchall()
        cur.execute(RATINGS_ALL)
        all_rows = cur.fetchall()

    # (a) rating rows whose document is missing
    wanted = [ObjectId(r["review_doc_id"]) for r in with_doc]
    present = {d["_id"] for d in db["reviews"].find({"_id": {"$in": wanted}}, {"_id": 1})}
    sql_orphans = [r for r in with_doc if ObjectId(r["review_doc_id"]) not in present]

    # (b) documents matching no rating row by id or by (user, stall)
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
    """Delete orphan documents and clear review_doc_id on orphan rows; safe to rerun."""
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
