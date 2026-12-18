# Testing and benchmarking

All scripts are plain Python (no pytest); each one prints one `PASS` line per check, exits non-zero on
the first failure, creates every row/document it needs and deletes it again in a `finally` block. They
never truncate tables. They use the same settings as the app (`hawkerhub/db.py`: the
local-instance defaults, or `.env`), so after `python run.py setup` they run as they are
(`python run.py test` runs all of them plus the backup drill):

```bash
python tests/test_constraints.py
python tests/test_concurrency.py
python tests/test_change_stream.py
python tests/test_app.py            # the JSON API end to end, through Flask's test client
python tests/test_demo.py           # a demo session can read, but every write gets 403 DEMO_READ_ONLY
python scripts/backup.py backup && python scripts/backup.py verify
python bench/bench.py
```

GitHub Actions runs the same sequence on every push (`.github/workflows/ci.yml`). MongoDB must be a
replica set (`rs0`) for the change-stream test; `scripts/localdb.py` sets that up. The worker itself is
`python worker/profile_rebuilder.py` (`--sweep-interval N`, `--once`, `-v`); Ctrl-C stops it cleanly.

## `tests/test_constraints.py`

Every declarative rule and every stored-procedure guard, exercised negatively: the statement must fail
with the named constraint (errno 4025 CHECK, 1062 UNIQUE, 1452 composite FK) or the named SIGNAL message
(errno 1644), and the MongoDB validator (code 121) and partial unique index (E11000) likewise. Also the
positive halves: `sp_cancel_preorder` releases the seat, `sp_record_grade` writes stall and history
atomically and rolls both back when the history UNIQUE fires, `sp_upsert_rating` updates in place.

```
PASS ck_stall_grade: grade 'E' rejected (errno 4025)
PASS ck_centre_lat_sg: swapped lat/long rejected (errno 4025)
PASS ck_user_hash_not_plain: plaintext password rejected (errno 4025)
PASS uq_rating_user_stall: second rating by same user for same stall rejected (errno 1062)
PASS sp_upsert_rating: second call updated rating 4187 (score 4 -> 2) instead of duplicating
PASS sp_add_slot: overlapping slot rejected (SIGNAL 'overlaps')
PASS ck_slot_booked: booked = capacity + 1 rejected (errno 4025)
PASS sp_book_preorder: dish not on the menu rejected (SIGNAL) and no seat consumed
PASS fk_item_stall_dish: direct INSERT of a dish the stall does not sell rejected (errno 1452)
PASS sp_book_preorder: second booking on a capacity-1 slot rejected (SIGNAL 'Slot is full')
PASS sp_cancel_preorder: seat released (booked 1 -> 0) and re-bookable
PASS sp_add_closure: overlapping closure rejected (SIGNAL 'overlaps')
PASS sp_record_grade: stall + history written together; duplicate (stall_id, awarded_on) rolled both back
PASS sp_record_grade: back-dated grade rejected (SIGNAL), cached grade stays the newest
PASS reviews validator: score 6 rejected (code 121 DocumentValidationFailure)
PASS reviews validator: missing body rejected (code 121)
PASS uq_user_stall_user_source: second source='user' review for same (user, stall) rejected (E11000)
ALL CONSTRAINT CHECKS PASSED
```

## `tests/test_concurrency.py`

Eight threads, each with its own connection, released together by a `threading.Barrier`, all trying to
book the single seat of a capacity-1 slot. Part 1 goes through `sp_book_preorder` (`SELECT ... FOR
UPDATE` on the slot row); part 2 is the same race written as read-check-write in Python with no lock and
a 0.2 s pause between the read and the write, to show what the CHECK constraint `ck_slot_booked` catches
on its own and what it cannot.

```
PASS guarded booking: 8 clients raced sp_book_preorder on slot 4506 in 174 ms -> 1 confirmed (preorder 1828), 7 x 'Slot is full', booked = 1 / 1, preorder rows = 1
PASS unsafe booking: 8 clients did read-check-write without a lock on slot 4507 in 373 ms -> all 8 saw booked = 0 and inserted a preorder; 1 UPDATE succeeded, 7 raised errno 4025 ck_slot_booked; booked = 1 / 1 (never oversold) but 7 phantom preorder rows were left behind
ALL CONCURRENCY CHECKS PASSED
cleaned up slots [4506, 4507] and their preorders
```

Reading: with the row lock, seven callers wait behind the first and then see `booked = 1` and are
refused before they insert anything. Without it, all eight read `booked = 0`, all eight insert a
`preorder` header, and only the CHECK stops the seat counter at capacity; the seven headers without a
seat are the "phantom" rows the lock exists to prevent.

## `tests/test_change_stream.py`

Starts `worker/profile_rebuilder.py --sweep-interval 0` as a subprocess, writes one review the way the
app does (SQL row first, then the document), waits for `stall_profiles` to catch up, deletes it (document
first, then the row) and waits again; then stops the worker, plants one orphan of each kind and runs
`--once`.

```
PASS insert: stall 2 profile review_count 2 -> 3 (= 2 live reviews + 1), review 6ab2a309d73fff5823435948 in recent_reviews after 0.41s (source_version 1790092041001)
PASS delete: review_count back to 2 and review gone from recent_reviews after 0.31s
PASS resume token persisted to worker/.resume_token.json
--- worker log ---
2026-09-22 23:47:21,847 INFO profile_rebuilder: change stream open on reviews (resumed)
2026-09-22 23:47:22,296 INFO profile_rebuilder: rebuilt 202 profile(s) at version 1790092041001 (201 written)
2026-09-22 23:47:22,669 INFO profile_rebuilder: rebuilt 1 profile(s) at version 1790092042202 (1 written)
------------------
2026-09-22 23:47:23,141 INFO profile_rebuilder: sweep: found 1 SQL orphan(s), 1 Mongo orphan(s)
2026-09-22 23:47:23,428 INFO profile_rebuilder: sweep: repaired -> 1 SQL row(s) unlinked, 1 Mongo doc(s) deleted
PASS --once sweep: rating 4190 review_doc_id set to NULL; orphan document 6ab2a30ad73fff582343594a deleted
ALL CHANGE STREAM CHECKS PASSED
```

The "rebuilt 202 profile(s)" line is the resume token at work: the worker was not running while
`bench/bench.py` inserted and deleted 200 review documents, so on start-up it resumed from its saved
token and replayed those 400 events in one debounced batch before handling the test's own insert.

## `bench/bench.py`

Writes `bench/results/latest.md` (tables, EXPLAIN / explain() summaries and a one-paragraph reading per
section) and `latest.json`. 3 warm-ups then N = 30 runs per variant, `time.perf_counter`, one connection
per store opened before timing. Section (f) inserts 200 rows and 200 documents and deletes them again.
Figures from the latest run (MariaDB 11.8.9, MongoDB 8.0.32, 6,681 stalls, 51,408 ratings/reviews,
6,681 profiles):

| section | variant | p50 ms | p95 ms |
|---|---|---|---|
| (a) leaderboard top 20 | SQL live view `v_stall_scores` | 41.491 | 43.306 |
| | SQL materialised `mv_stall_scores` | 0.179 | 0.265 |
| | Mongo live aggregation `bayesian_scores()` | 123.098 | 134.885 |
| | Mongo pre-aggregated `stall_profiles` | 0.311 | 0.407 |
| (b) stall page | SQL, 4 queries | 23.985 | 24.550 |
| | Mongo, 1 document | 0.224 | 0.312 |
| (c) proximity 1.5 km | SQL `sp_stalls_near` | 1.294 | 1.693 |
| | Mongo `$geoNear` | 0.918 | 1.134 |
| (d) text "chicken rice" | SQL `MATCH ... AGAINST` on stall names | 2.888 | 3.383 |
| | Mongo `$text` on reviews | 83.076 | 88.222 |
| (e) hygiene vs sentiment | SQL `v_hygiene_vs_sentiment` | 60.182 | 63.568 |
| | Mongo `hygiene_vs_sentiment()` | 14.136 | 15.068 |
| (f) 200 single-row writes | SQL `sp_upsert_rating` (1,065 rows/s) | 0.898 | 1.319 |
| | Mongo `insert_one` w=majority (412 docs/s) | 2.147 | 3.475 |

See `bench/results/latest.md` for the EXPLAIN output and the MongoDB `executionStats` for the geo and text queries, with the interpretation of each
section.

## `tests/test_demo.py`

The seed accounts (`demo@`, `moderator@`, `admin@hawkerhub.sg`) are the public demo accounts. The test
signs in with "Try the demo" (`POST /api/auth/demo`) and with the public password, checks that reads
work, and that writes (a favourite, an admin dish, a leaderboard refresh, a review) all answer
403 with `code: "DEMO_READ_ONLY"`. `test_app.py` therefore makes its own throwaway member and admin
for its write checks and deletes them at the end.
