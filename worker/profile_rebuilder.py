"""Keep MongoDB `stall_profiles` in step with `reviews`, and sweep for cross-store orphans.

    python worker/profile_rebuilder.py                       # run forever (Ctrl-C to stop)
    python worker/profile_rebuilder.py --sweep-interval 600  # sweep every 10 min (0 = never)
    python worker/profile_rebuilder.py --once                # one reconciliation sweep, then exit

Role: the API already rebuilds a stall's profile right after its own review and admin writes. This worker
is the backstop. It catches every change to `reviews`, including ones the API's rebuild missed (MongoDB
briefly unreachable during that rebuild, a crash between the write and the rebuild, or a document written
straight into MongoDB by a script or a test), and it runs the orphan sweep from hawkerhub/consistency.py.

How it works:
- Change stream: MongoDB's watch() on `reviews` delivers each insert, update, replace and delete in commit
  order, read from the oplog. Change streams need a replica set, which is why the local MongoDB runs as a
  one-node replica set.
- Resume token: every event has a token marking its place in the stream. The token of the last batch that
  was fully rebuilt is saved to a file, so after a restart the stream resumes right after it and no change
  is lost while the worker was down (as long as the oplog still holds that point).
- Debounce: events are collected for up to DEBOUNCE_S and the touched stalls are rebuilt in one go, so a
  burst of writes (the ETL, a busy stall) costs one rebuild per stall instead of one per event.
- Version: each batch is rebuilt at the newest cluster time it saw, and profiles.rebuild() only replaces an
  older profile (the version guard), so the worker and the API can both rebuild without undoing each other.
- Sweep: on a timer, find and repair cross-store orphans.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pymongo.errors import OperationFailure, PyMongoError  # noqa: E402

from hawkerhub import consistency, profiles  # noqa: E402
from hawkerhub.db import mongo_db, sql_conn  # noqa: E402

# The token is a small JSON object ({"_data": "<hex>"}), so it is stored as JSON text next to this file.
TOKEN_FILE = Path(__file__).with_name(".resume_token.json")   # resume token kept between runs
DEBOUNCE_S = 0.5                                               # how long to collect events before rebuilding
log = logging.getLogger("profile_rebuilder")

stop = False     # set by Ctrl+C / terminate; the watch loop exits cleanly


def _request_stop(signum, frame):
    """Signal handler: finish the current event, then stop."""
    global stop
    stop = True


def load_token() -> dict | None:
    """The saved resume token, or None if missing or unreadable."""
    try:
        return json.loads(TOKEN_FILE.read_text())
    except (OSError, ValueError):
        return None


def save_token(token: dict | None) -> None:
    """Save the change-stream resume token so a restart carries on where it stopped."""
    if token:
        TOKEN_FILE.write_text(json.dumps(token))


def sweep() -> dict:
    """Find and repair cross-store orphans, logging both steps."""
    found = consistency.find_orphans()
    log.info("sweep: found %d SQL orphan(s), %d Mongo orphan(s)",
             len(found["sql_orphans"]), len(found["mongo_orphans"]))
    counts = consistency.repair()
    log.info("sweep: repaired -> %d SQL row(s) unlinked, %d Mongo doc(s) deleted",
             counts["sql_cleared"], counts["mongo_deleted"])
    return counts


def stall_of_deleted(doc_id, seen: dict) -> int | None:
    """A delete event carries only _id; recover its stall from what we saw or from SQL.

    A delete has no fullDocument (the document is gone), so the stall to rebuild must come from elsewhere:
    1. `seen`, filled from earlier insert/update events in this process;
    2. the rating row that still points at the document (ix_rating_doc makes it an index lookup).
    The API deletes the rating row right after the document, so step 2 often finds nothing; the caller then
    falls back to rebuilding every profile, which is slower but always correct.
    """
    if doc_id in seen:
        return seen.pop(doc_id)
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT stall_id FROM rating WHERE review_doc_id = %s", (str(doc_id),))
        row = cur.fetchone()
    return row["stall_id"] if row else None


def flush(dirty: set, version: int, rebuild_all: bool) -> None:
    """Rebuild the changed stalls (or all) at `version`, the newest event time in the batch.

    Errors are not caught here on purpose: if the rebuild fails, the exception leaves the batch loop before
    the token is saved. A MongoDB error reopens the stream at the old token; any other error (MariaDB down)
    stops the worker, and the next start resumes from the saved token. Either way the batch is replayed.
    """
    ids = None if rebuild_all else sorted(dirty)
    n = profiles.rebuild(ids, version=version)
    log.info("rebuilt %s profile(s) at version %d (%d written)", "ALL" if rebuild_all else len(ids), version, n)


def watch_forever(sweep_interval: float) -> None:
    """Follow the `reviews` change stream until stopped, reopening it on errors; sweep on a timer."""
    db = mongo_db()
    # Start where the previous run stopped; None means "from now on" (earlier changes are not replayed,
    # which is fine because the ETL builds every profile and the API rebuilds after its own writes).
    token = load_token()
    seen: dict = {}  # review _id -> stall_id, so deletes can be attributed (grows for the process lifetime)
    next_sweep = time.monotonic() + sweep_interval if sweep_interval > 0 else None

    # Outer loop: (re)open the stream. Any MongoDB error drops out to the handlers below, which either
    # forget a dead token or wait briefly, and then the stream is reopened from the last saved token.
    while not stop:
        try:
            # updateLookup: updates carry the full document; try_next() returns None after 0.2 s of quiet
            with db["reviews"].watch(full_document="updateLookup", resume_after=token,
                                     max_await_time_ms=200) as stream:
                log.info("change stream open on reviews (%s)", "resumed" if token else "fresh")
                # Batch state: the stalls to rebuild, whether to rebuild all, the newest version seen,
                # and when the debounce window ends (None = no events waiting).
                dirty, rebuild_all, version, deadline = set(), False, 0, None
                # Inner loop: try_next() instead of a blocking iterator, so the loop wakes up at least
                # every 0.2 s to flush a batch, run a due sweep or notice a stop request.
                while not stop:
                    ev = stream.try_next()
                    if ev is not None:
                        op = ev["operationType"]
                        # invalidate: the collection was dropped or renamed (e.g. a schema reload);
                        # this stream can't continue, so treat it as fatal and start a fresh one below.
                        if op == "invalidate":
                            raise OperationFailure("change stream invalidated", code=280)
                        # cluster time only grows along the stream, so it serves as the version
                        ts = ev["clusterTime"]
                        version = max(version, ts.time * 1000 + ts.inc)
                        doc = ev.get("fullDocument")
                        if op in ("insert", "update", "replace") and doc:
                            seen[doc["_id"]] = doc["stall_id"]
                            dirty.add(doc["stall_id"])
                        elif op == "delete":
                            sid = stall_of_deleted(ev["documentKey"]["_id"], seen)
                            if sid is None:
                                log.warning("delete of %s: stall unknown, rebuilding all", ev["documentKey"]["_id"])
                                rebuild_all = True
                            else:
                                dirty.add(sid)
                        # updateLookup fetches the document when the event is read, not when it happened,
                        # so an update followed quickly by a delete arrives with fullDocument None.
                        # Nothing to do here: the delete event that follows rebuilds that stall.
                        elif op in ("update", "replace"):
                            log.debug("%s of %s: document already gone, waiting for its delete", op, ev["documentKey"]["_id"])
                        # debounce: the first event of a batch starts the timer
                        deadline = deadline or time.monotonic() + DEBOUNCE_S
                    # flush when the timer runs out or the stream goes quiet
                    if deadline and (ev is None or time.monotonic() >= deadline):
                        flush(dirty, version, rebuild_all)
                        # save the token only after a successful rebuild, so a crash replays the batch
                        token = stream.resume_token
                        save_token(token)
                        dirty, rebuild_all, version, deadline = set(), False, 0, None
                    if next_sweep and time.monotonic() >= next_sweep:
                        sweep()
                        next_sweep = time.monotonic() + sweep_interval
        except OperationFailure as exc:
            # A token that the oplog no longer holds can never work again, so it is deleted and the stream
            # starts fresh; changes in the gap are covered by the API's own rebuilds and the next full rebuild.
            # 286 = ChangeStreamHistoryLost (token aged out of the oplog), 280 = fatal/invalidate
            if exc.code in (280, 286) or "resume" in str(exc).lower():
                log.warning("resume token unusable (%s); starting fresh", exc)
                token = None
                TOKEN_FILE.unlink(missing_ok=True)
            else:
                log.exception("change stream failed; retrying in 2 s")
                time.sleep(2)
        except PyMongoError:
            log.exception("MongoDB error; retrying in 2 s")
            time.sleep(2)
    log.info("stopped")


def main() -> int:
    """Watch the reviews change stream and rebuild stall profiles; sweep orphans on a timer."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sweep-interval", type=float, default=3600, help="seconds between orphan sweeps (0 = never)")
    ap.add_argument("--once", action="store_true", help="run one orphan sweep and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    logging.getLogger("pymongo").setLevel(logging.WARNING)

    # --once is for scripts and tests: run the repair now without starting the watch loop.
    if args.once:
        sweep()
        return 0
    # Ctrl+C and SIGTERM set the stop flag; the loops check it, so the current batch finishes first.
    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
    try:
        watch_forever(args.sweep_interval)
    except KeyboardInterrupt:
        log.info("interrupted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
