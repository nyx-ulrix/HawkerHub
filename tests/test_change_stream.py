"""End-to-end test of worker/profile_rebuilder.py: change-stream rebuilds and the orphan sweeper.

    python tests/test_change_stream.py

1. With the worker running, a new review must show up in stall_profiles within 10 s, and go again on delete.
2. One orphan of each kind, then `--once`: both must be repaired. All test data is removed at the end.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bson import ObjectId

from hawkerhub.db import mongo_db, sql_conn

WORKER = ROOT / "worker" / "profile_rebuilder.py"
# Why this test matters: the API rebuilds a stall profile straight after a
# review write, but the worker is the backstop that catches any write the
# API missed (a crash between steps, a manual edit in mongosh, a bulk
# load). This test writes to `reviews` directly, bypassing the API, so the
# only thing that can update stall_profiles is the worker's change stream.
# Ten seconds is generous: the worker debounces for well under a second.
TIMEOUT_S = 10


def wait_for(pred, what: str, timeout: float = TIMEOUT_S):
    """Poll pred() until truthy; return (value, seconds waited) or fail after timeout."""
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        v = pred()
        if v:
            return v, time.perf_counter() - t0
        time.sleep(0.1)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def rating_call(cur, sql: str, args: tuple):
    """CALL sp_upsert_rating and return its @rid."""
    cur.execute(sql, args)
    while cur.nextset():
        pass
    cur.execute("SELECT @rid AS v")
    return cur.fetchone()["v"]


def review_doc(oid, stall_id, user_id, rating_id, body):
    # The `reviews` collection has a $jsonSchema validator, so a test document
    # must be complete or insert_one is rejected before the worker sees it.
    """A review document with every field the validator requires."""
    return {"_id": oid, "stall_id": stall_id, "user_id": user_id, "rating_ref": rating_id, "score": 5,
            "title": "Change stream test", "body": body, "language": "en", "dish_tags": [], "photos": [],
            "replies": [], "edit_history": [], "helpful_votes": 0, "source": "user",
            "created_at": datetime.now(timezone.utc), "updated_at": None}


def main() -> None:
    """Insert and delete a review, and check the worker updates the stall profile each time."""
    db = mongo_db()
    conn = sql_conn(autocommit=True)
    cur = conn.cursor()
    cur.execute("SELECT stall_id FROM stall WHERE is_active = 1 ORDER BY stall_id LIMIT 1")
    stall_id = cur.fetchone()["stall_id"]
    # Two users with no rating at this stall yet. rating has a UNIQUE
    # (user_id, stall_id) key (one review per user per stall), so picking fresh
    # users keeps sp_upsert_rating from overwriting a real seed rating.
    cur.execute("SELECT user_id FROM app_user u WHERE NOT EXISTS (SELECT 1 FROM rating r WHERE r.user_id = u.user_id AND r.stall_id = %s) "
                "ORDER BY user_id LIMIT 2", (stall_id,))
    user_a, user_b = [r["user_id"] for r in cur.fetchall()]
    db["reviews"].delete_many({"stall_id": stall_id, "user_id": {"$in": [user_a, user_b]}})  # stale leftovers, if any

    log = tempfile.NamedTemporaryFile("w+", suffix=".log", prefix="profile_rebuilder_", delete=False)
    # The worker runs as a real separate process, exactly as it would in
    # deployment. --sweep-interval 0 turns the timed orphan sweep off so the
    # first half only exercises the change stream. Its output goes to a temp
    # file, which is how the test knows when the stream is open.
    proc = subprocess.Popen([sys.executable, str(WORKER), "--sweep-interval", "0"], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    oid = ObjectId()
    try:
        try:
            wait_for(lambda: "change stream open" in Path(log.name).read_text(), "worker to open its change stream")
            # Wait for "change stream open" before writing: a change stream only sees
            # events after it opens (there is no saved token on a first run), so a
            # write made earlier would be missed and the test would time out.
            before = db["reviews"].count_documents({"stall_id": stall_id})   # live truth; the profile may lag it
            stale = db["stall_profiles"].find_one({"_id": stall_id})["scores"]["review_count"]

            # This follows the same write order as the API: the SQL rating row is the
            # source of truth for the score, so it is written first, and the document
            # carries rating_ref pointing back at it.
            # create: SQL row first, then the document
            rating_id = rating_call(cur, "CALL sp_upsert_rating(%s, %s, 5, %s, @rid)", (user_a, stall_id, str(oid)))
            db["reviews"].insert_one(review_doc(oid, stall_id, user_a, rating_id, "Change-stream test review: the laksa was excellent."))

            # Both the count and the embedded recent_reviews list must change. The count
            # alone could be satisfied by some other write; seeing this exact ObjectId in
            # recent_reviews proves the rebuild used the new document.
            def grown():
                """The profile once it counts the new review, else None."""
                p = db["stall_profiles"].find_one({"_id": stall_id})
                return p if p["scores"]["review_count"] == before + 1 and any(r["review_id"] == oid for r in p["recent_reviews"]) else None

            profile, dt = wait_for(grown, "review_count to increase and recent_reviews to contain the new review")
            print(f"PASS insert: stall {stall_id} profile review_count {stale} -> {profile['scores']['review_count']} "
                  f"(= {before} live reviews + 1), review {oid} in recent_reviews after {dt:.2f}s (source_version {profile['source_version']})")

            # Delete in the API's order: the document goes first, then the row. A delete
            # event carries only the document's _id, so the worker has to recover the
            # stall id. It saw this document's insert a moment ago and remembers it;
            # otherwise it would look the stall up in SQL via rating.review_doc_id.
            # delete: document first, then the SQL row
            db["reviews"].delete_one({"_id": oid})
            cur.execute("DELETE FROM rating WHERE rating_id = %s", (rating_id,))

            def shrunk():
                """The profile once the deleted review is gone, else None."""
                p = db["stall_profiles"].find_one({"_id": stall_id})
                return p if p["scores"]["review_count"] == before and not any(r["review_id"] == oid for r in p["recent_reviews"]) else None

            profile, dt = wait_for(shrunk, "review_count to decrease after the delete")
            print(f"PASS delete: review_count back to {profile['scores']['review_count']} and review gone from recent_reviews after {dt:.2f}s")
            # The resume token is what lets a restarted worker carry on from the last
            # event it processed instead of missing writes made while it was down.
            assert (ROOT / "worker" / ".resume_token.json").exists(), "resume token not persisted"
            print("PASS resume token persisted to worker/.resume_token.json")
        finally:        # always stop the worker and show its log
            proc.terminate()
            proc.wait(timeout=10)
            log.close()
            print("--- worker log ---")
            print(Path(log.name).read_text().rstrip())
            print("------------------")
            Path(log.name).unlink(missing_ok=True)

        # Second half: the reconciliation sweep. Build one orphan of each shape on
        # purpose, then run the worker once with --once (sweep and exit):
        #   (a) a rating row whose review_doc_id names a document that never existed
        #       (as if the Mongo insert failed after the SQL write). Repair keeps the
        #       rating, since the score is still valid, and sets review_doc_id NULL.
        #   (b) a review document with rating_ref None and a user with no rating row
        #       at this stall (as if the SQL write never happened). Repair deletes it,
        #       because a review without its rating would show a score SQL never saw.
        # orphans + --once sweep
        dangling = ObjectId()                                   # SQL row -> no document
        rating_id = rating_call(cur, "CALL sp_upsert_rating(%s, %s, 4, %s, @rid)", (user_a, stall_id, str(dangling)))
        orphan_doc = db["reviews"].insert_one(review_doc(ObjectId(), stall_id, user_b, None, "Orphan document with no rating row.")).inserted_id

        out = subprocess.run([sys.executable, str(WORKER), "--once"], cwd=ROOT, capture_output=True, text=True, timeout=60)
        print(out.stdout.rstrip())
        assert out.returncode == 0, out.stderr
        cur.execute("SELECT review_doc_id FROM rating WHERE rating_id = %s", (rating_id,))
        assert cur.fetchone()["review_doc_id"] is None, "SQL orphan not unlinked"
        assert db["reviews"].find_one({"_id": orphan_doc}) is None, "Mongo orphan not deleted"
        assert "SQL row(s) unlinked" in out.stdout and "Mongo doc(s) deleted" in out.stdout
        print(f"PASS --once sweep: rating {rating_id} review_doc_id set to NULL; orphan document {orphan_doc} deleted")
        print("ALL CHANGE STREAM CHECKS PASSED")
    # Cleanup runs even after a failure so a broken run cannot leave test
    # reviews that would skew the seed data's stall scores.
    finally:            # remove every test rating and document, even after a failure
        cur.execute("DELETE FROM rating WHERE stall_id = %s AND user_id IN (%s, %s)", (stall_id, user_a, user_b))
        db["reviews"].delete_many({"stall_id": stall_id, "user_id": {"$in": [user_a, user_b]}})
        conn.close()


if __name__ == "__main__":
    main()
