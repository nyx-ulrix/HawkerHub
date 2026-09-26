"""End-to-end test of worker/profile_rebuilder.py: change-stream rebuilds and the orphan sweeper.

    python tests/test_change_stream.py

1. Starts the worker as a subprocess and writes one review the way the app does
   (SQL rating row first, then the Mongo document that points back at it).
   stall_profiles[stall].scores.review_count must rise and recent_reviews must list the doc
   within 10 s; after deleting both (Mongo doc first) the count must fall again.
2. Creates one orphan of each kind and runs `--once`; both must be repaired.

What it proves: the MongoDB read model follows writes on its own (no code in the app has to
remember to refresh it), deletes are handled as well as inserts, the resume token is saved, and
the sweeper repairs both kinds of broken link between MariaDB and MongoDB. All test rows and
documents are removed at the end.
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
TIMEOUT_S = 10


def wait_for(pred, what: str, timeout: float = TIMEOUT_S):
    """Poll pred() every 0.1 s until it returns something truthy; return (value, seconds waited).

    The worker updates the profile in the background, so the test has to wait for it; it fails
    if nothing happens within the timeout.
    """
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        v = pred()
        if v:
            return v, time.perf_counter() - t0
        time.sleep(0.1)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def review_doc(oid, stall_id, user_id, rating_id, body):
    """A review document with every field the collection's validator requires."""
    return {"_id": oid, "stall_id": stall_id, "user_id": user_id, "rating_ref": rating_id, "score": 5,
            "title": "Change stream test", "body": body, "language": "en", "dish_tags": [], "photos": [],
            "replies": [], "edit_history": [], "helpful_votes": 0, "source": "user",
            "created_at": datetime.now(timezone.utc), "updated_at": None}


def main() -> None:
    """Run the worker against a real stall, check insert and delete, then check the orphan sweep."""
    db = mongo_db()
    conn = sql_conn(autocommit=True)
    cur = conn.cursor()
    cur.execute("SELECT stall_id FROM stall WHERE is_active = 1 ORDER BY stall_id LIMIT 1")
    stall_id = cur.fetchone()["stall_id"]
    cur.execute("SELECT user_id FROM app_user u WHERE NOT EXISTS (SELECT 1 FROM rating r WHERE r.user_id = u.user_id AND r.stall_id = %s) "
                "ORDER BY user_id LIMIT 2", (stall_id,))
    user_a, user_b = [r["user_id"] for r in cur.fetchall()]
    db["reviews"].delete_many({"stall_id": stall_id, "user_id": {"$in": [user_a, user_b]}})  # stale leftovers, if any

    log = tempfile.NamedTemporaryFile("w+", suffix=".log", prefix="profile_rebuilder_", delete=False)
    proc = subprocess.Popen([sys.executable, str(WORKER), "--sweep-interval", "0"], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    oid = ObjectId()
    try:
        try:
            wait_for(lambda: "change stream open" in Path(log.name).read_text(), "worker to open its change stream")
            before = db["reviews"].count_documents({"stall_id": stall_id})   # live truth; the profile may lag it
            stale = db["stall_profiles"].find_one({"_id": stall_id})["scores"]["review_count"]

            # -------------------------------------------------- create: SQL row first, then the document
            cur.execute("CALL sp_upsert_rating(%s, %s, 5, %s, @rid)", (user_a, stall_id, str(oid)))
            while cur.nextset():
                pass
            cur.execute("SELECT @rid AS v")
            rating_id = cur.fetchone()["v"]
            db["reviews"].insert_one(review_doc(oid, stall_id, user_a, rating_id, "Change-stream test review: the laksa was excellent."))

            def grown():
                p = db["stall_profiles"].find_one({"_id": stall_id})
                return p if p["scores"]["review_count"] == before + 1 and any(r["review_id"] == oid for r in p["recent_reviews"]) else None

            # The count is compared with the live number of reviews, not the old profile, because the
            # profile may have been stale before the test started.
            profile, dt = wait_for(grown, "review_count to increase and recent_reviews to contain the new review")
            print(f"PASS insert: stall {stall_id} profile review_count {stale} -> {profile['scores']['review_count']} "
                  f"(= {before} live reviews + 1), review {oid} in recent_reviews after {dt:.2f}s (source_version {profile['source_version']})")

            # -------------------------------------------------- delete: document first, then the SQL row
            db["reviews"].delete_one({"_id": oid})
            cur.execute("DELETE FROM rating WHERE rating_id = %s", (rating_id,))

            def shrunk():
                p = db["stall_profiles"].find_one({"_id": stall_id})
                return p if p["scores"]["review_count"] == before and not any(r["review_id"] == oid for r in p["recent_reviews"]) else None

            profile, dt = wait_for(shrunk, "review_count to decrease after the delete")
            print(f"PASS delete: review_count back to {profile['scores']['review_count']} and review gone from recent_reviews after {dt:.2f}s")
            assert (ROOT / "worker" / ".resume_token.json").exists(), "resume token not persisted"
            print("PASS resume token persisted to worker/.resume_token.json")
        finally:        # always stop the worker and show its log, even if a check failed
            proc.terminate()
            proc.wait(timeout=10)
            log.close()
            print("--- worker log ---")
            print(Path(log.name).read_text().rstrip())
            print("------------------")
            Path(log.name).unlink(missing_ok=True)

        # -------------------------------------------------- orphans + --once sweep
        dangling = ObjectId()                                   # SQL row -> no document
        cur.execute("CALL sp_upsert_rating(%s, %s, 4, %s, @rid)", (user_a, stall_id, str(dangling)))
        while cur.nextset():
            pass
        cur.execute("SELECT @rid AS v")
        rating_id = cur.fetchone()["v"]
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
    finally:            # remove every test rating and document, even after a failure, so the data is unchanged
        cur.execute("DELETE FROM rating WHERE stall_id = %s AND user_id IN (%s, %s)", (stall_id, user_a, user_b))
        db["reviews"].delete_many({"stall_id": stall_id, "user_id": {"$in": [user_a, user_b]}})
        conn.close()


if __name__ == "__main__":
    main()
