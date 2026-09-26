"""Keep MongoDB `stall_profiles` in step with `reviews`, and sweep for cross-store orphans.

    python worker/profile_rebuilder.py                       # run forever (Ctrl-C to stop)
    python worker/profile_rebuilder.py --sweep-interval 600  # sweep every 10 min (0 = never)
    python worker/profile_rebuilder.py --once                # one reconciliation sweep, then exit

Change stream: every insert/update/replace/delete on `reviews` marks its stall dirty; dirty
stalls are rebuilt together after a 0.5 s debounce. The rebuild is versioned with the
event's cluster time (seconds*1000 + inc), which is monotonic within the stream, so
`profiles.rebuild` refuses to overwrite a profile with an older version and an out-of-order
or replayed event can never resurrect a stale document.

The resume token is persisted to worker/.resume_token.json after every flush, so a restart
continues from the last processed event. If the token has aged out of the oplog (or the
collection was dropped), the worker logs it and starts fresh from "now".

Why it exists: `stall_profiles` is a read model, a ready-made copy of each stall's page (scores,
recent reviews, menu). Pages read one document instead of joining many rows, but the copy must be
refreshed whenever a review changes. This worker does that refresh in the background, and the
periodic sweep repairs rating rows and review documents that lost their partner in the other
database (for example if the app crashed between the SQL write and the Mongo write).

Terms used below:
  change stream  a MongoDB feature that pushes every change to a collection to a listener, in
                 order. It needs a replica set, because it reads the replication log (the oplog).
  resume token   a bookmark for a position in the change stream; giving it back on restart
                 continues right after the last event that was handled.
  debounce       wait a short moment after the first event so a burst of events for the same
                 stall triggers one rebuild instead of many.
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

TOKEN_FILE = Path(__file__).with_name(".resume_token.json")   # where the resume token is kept between runs
DEBOUNCE_S = 0.5                                               # how long to collect events before rebuilding
log = logging.getLogger("profile_rebuilder")

stop = False     # set by Ctrl+C / terminate; the watch loop checks it and exits cleanly


def _request_stop(signum, frame):
    """Signal handler: ask the main loop to finish its current step and stop."""
    global stop
    stop = True


def load_token() -> dict | None:
    """Read the saved resume token, or None if there is none (first run) or the file is unreadable."""
    try:
        return json.loads(TOKEN_FILE.read_text())
    except (OSError, ValueError):
        return None


def save_token(token: dict | None) -> None:
    """Save the resume token so a restart continues after the last event already handled."""
    if token:
        TOKEN_FILE.write_text(json.dumps(token))


def sweep() -> dict:
    """Find and repair cross-store orphans, and log what was found and fixed.

    SQL orphan: a rating row whose review document does not exist (its link is set to NULL).
    Mongo orphan: a review document with no rating row (the document is deleted).
    """
    found = consistency.find_orphans()
    log.info("sweep: found %d SQL orphan(s), %d Mongo orphan(s)",
             len(found["sql_orphans"]), len(found["mongo_orphans"]))
    counts = consistency.repair()
    log.info("sweep: repaired -> %d SQL row(s) unlinked, %d Mongo doc(s) deleted",
             counts["sql_cleared"], counts["mongo_deleted"])
    return counts


def stall_of_deleted(doc_id, seen: dict) -> int | None:
    """A delete event carries only _id; recover its stall from what we saw or from SQL."""
    if doc_id in seen:
        return seen.pop(doc_id)
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT stall_id FROM rating WHERE review_doc_id = %s", (str(doc_id),))
        row = cur.fetchone()
    return row["stall_id"] if row else None


def flush(dirty: set, version: int, rebuild_all: bool) -> None:
    """Rebuild the profiles of the changed stalls (or of all stalls) in one go.

    `version` is the newest event time in this batch. profiles.rebuild only overwrites a profile
    whose stored version is older, so a late or replayed batch cannot replace newer data.
    """
    ids = None if rebuild_all else sorted(dirty)
    n = profiles.rebuild(ids, version=version)
    log.info("rebuilt %s profile(s) at version %d (%d written)", "ALL" if rebuild_all else len(ids), version, n)


def watch_forever(sweep_interval: float) -> None:
    """Follow the change stream on `reviews` until asked to stop, rebuilding profiles as reviews change.

    If the stream breaks, the loop reopens it: from the saved resume token when that still works,
    otherwise from "now". Orphan sweeps run every `sweep_interval` seconds in the same loop.
    """
    db = mongo_db()
    token = load_token()
    seen: dict = {}                       # review _id -> stall_id, so deletes can be attributed
    # Note: `seen` grows by one entry per review event for the life of the process; swap for an LRU if it ever matters.
    next_sweep = time.monotonic() + sweep_interval if sweep_interval > 0 else None

    while not stop:
        try:
            # full_document="updateLookup": update events also carry the whole current document, so we
            # can read its stall_id. max_await_time_ms=200: try_next() returns None after 0.2 s of
            # quiet instead of blocking, so the loop can flush, sweep and notice a stop request.
            with db["reviews"].watch(full_document="updateLookup", resume_after=token,
                                     max_await_time_ms=200) as stream:
                log.info("change stream open on reviews (%s)", "resumed" if token else "fresh")
                dirty, rebuild_all, version, deadline = set(), False, 0, None
                while not stop:
                    ev = stream.try_next()
                    if ev is not None:
                        op = ev["operationType"]
                        if op == "invalidate":
                            raise OperationFailure("change stream invalidated", code=280)
                        # The event's cluster time (seconds + a counter within that second) always grows
                        # along the stream, so it works as a version number for the rebuilt profiles.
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
                        elif op in ("update", "replace"):
                            log.debug("%s of %s: document already gone, waiting for its delete", op, ev["documentKey"]["_id"])
                        # Debounce: the first event of a batch starts a 0.5 s timer; later events join the batch.
                        deadline = deadline or time.monotonic() + DEBOUNCE_S
                    # Flush when the timer runs out, or earlier if the stream has gone quiet.
                    if deadline and (ev is None or time.monotonic() >= deadline):
                        flush(dirty, version, rebuild_all)
                        # Save the bookmark only after the rebuild succeeded, so a crash mid-batch
                        # replays those events on restart instead of losing them.
                        token = stream.resume_token
                        save_token(token)
                        dirty, rebuild_all, version, deadline = set(), False, 0, None
                    if next_sweep and time.monotonic() >= next_sweep:
                        sweep()
                        next_sweep = time.monotonic() + sweep_interval
        except OperationFailure as exc:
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
    """Parse the options, set up logging and either run one sweep (--once) or watch until stopped."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sweep-interval", type=float, default=3600, help="seconds between orphan sweeps (0 = never)")
    ap.add_argument("--once", action="store_true", help="run one orphan sweep and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    logging.getLogger("pymongo").setLevel(logging.WARNING)

    if args.once:
        sweep()
        return 0
    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
    try:
        watch_forever(args.sweep_interval)
    except KeyboardInterrupt:
        log.info("interrupted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
