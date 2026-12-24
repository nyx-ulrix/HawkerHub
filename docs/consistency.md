# Cross-store consistency: MariaDB `rating` and MongoDB `reviews`

One user review is two records in two databases: a `rating` row in MariaDB (the vote, constrained by
`uq_rating_user_stall`, `ck_rating_score` and two foreign keys) and a `reviews` document in MongoDB (the
prose, photos, replies). They point at each other: `rating.review_doc_id` holds the document's ObjectId
(hex), `reviews.rating_ref` holds the row's `rating_id`. There is no transaction that spans both stores.

## Why not two-phase commit

MariaDB and MongoDB each have transactions, but nothing coordinates them. A process can crash after
the first commit and before the second, and neither store will know. Rather than build a coordinator
(XA on MariaDB, a Mongo transaction held open across an SQL round trip, a saga log), HawkerHub accepts
that the two writes are separate and makes the *order* of the writes plus a *periodic sweeper* enough to
converge. This is the pattern the app, the worker and the tests all follow.

## Write-order protocol

**Create: constrained SQL row first, then the document.**

1. `CALL sp_upsert_rating(user_id, stall_id, score, review_doc_id)` with a freshly generated ObjectId.
   Every rule that can reject the review lives here: one vote per (user, stall), score 1..5, the user and
   stall must exist. If this fails nothing else has happened.
2. `reviews.insert_one({_id: <that ObjectId>, rating_ref: <rating_id>, ...})`.

If step 2 fails, the row exists with a `review_doc_id` that points nowhere; the vote still counts and the
sweeper clears the pointer.

**Delete: document first, then the SQL row.**

1. `reviews.delete_one({_id})`
2. `DELETE FROM rating WHERE review_doc_id = ...` (the `rating_delete_by_doc` query)

If step 2 fails, the row survives without a document, exactly the same state as a failed create, and
the same repair applies. Doing it the other way round (SQL first) would leave a document whose vote has
gone, which could be re-counted if it were ever re-linked.

Both orders reduce every partial failure to one of two shapes.

## The two failure predicates

| orphan | predicate | repair |
|---|---|---|
| SQL orphan | a `rating` row whose `review_doc_id` is not NULL and no `reviews._id` matches it | `UPDATE rating SET review_doc_id = NULL` (the vote is kept; only the dangling pointer goes) |
| Mongo orphan | a `reviews` document whose `rating_ref` matches no `rating_id` **and** whose `(user_id, stall_id)` matches no row | `delete_one` (no vote ever committed, so the prose has no anchor) |

Both are implemented once, in `hawkerhub/consistency.py` (`find_orphans()` and `repair()`), and used
by the admin page and by the worker. `ix_rating_doc` on `rating.review_doc_id` and the `ix_rating_ref`
sparse index on `reviews` keep the scan cheap.

## The hourly sweeper

`worker/profile_rebuilder.py` runs `find_orphans()` / `repair()` every hour by default
(`--sweep-interval <seconds>`, `0` disables) and logs the counts. `--once` runs a single sweep and
exits, which is what `tests/test_change_stream.py` uses: it plants one orphan of each kind and asserts
both are gone afterwards. The sweep is idempotent, so running it more often is safe.

## `source_version` on `stall_profiles`

`stall_profiles` is a denormalised read model (SQL facts + Mongo aggregates), rebuilt by
`hawkerhub.profiles.rebuild(stall_ids, version)`. Each document carries `source_version`, and the
rebuild is written as `updateOne({_id, source_version < version or missing}, {$set: ...}, upsert)`. A rebuild
with an older version than the one already stored is a no-op. The ETL and the API stamp the wall clock in
milliseconds; the worker stamps the change event's cluster time (`ts.time * 1000 + ts.inc`), which is
monotonic within a change stream and comparable with those stamps as long as the clocks roughly agree. So if two rebuilds for the same
stall race, or a resumed stream replays an event that was already applied, the newer profile always
wins and a stale one can never overwrite it.

## The change stream

The worker opens `db.reviews.watch(full_document="updateLookup")`. Every insert / update / replace /
delete marks the affected stall dirty; dirty stalls are rebuilt together after a 0.5 s debounce with the
batch's highest cluster time as the version. Delete events carry only the `_id`, so the worker remembers
`_id -> stall_id` for every document it has seen and falls back to `rating.review_doc_id` (still present
if the SQL delete has not happened yet); if neither resolves it, it rebuilds all profiles at that version,
which is correct, just slower.

The resume token is written to `worker/.resume_token.json` after each flush. On restart the worker
resumes from it and replays whatever it missed; if the token has aged out of the oplog (error 286) or the
collection was invalidated (280), it logs that and starts fresh from "now". Because rebuilds are
idempotent and versioned, replaying events is harmless, and the hourly sweeper covers anything a fresh
start skipped.
