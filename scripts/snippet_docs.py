"""Explanatory notes for the Deployer notebooks (scripts/deployer_snippets.py).

Keyed by object name. Each note is prepended to the object's cell as a comment block so the
snippets in the Query tab read like a walkthrough, not just raw DDL.
"""

INTRO = {
    "SQL 1. Teardown": """HawkerHub relational schema, part 1 of 5 — TEARDOWN
====================================================
Run this first when rebuilding from scratch. It drops every view, procedure and table in
dependency order (views before tables, child tables before parents) so the build script can be
re-run at any time. Nothing here is needed for a fresh, empty database — every statement uses
IF EXISTS. The full build in the right order is: 1 Teardown -> 2 Tables -> 3 Procedures -> 4 Views,
then `python etl/load.py` to load the NEA data and the generated community data.

Why views and procedures are dropped first: MariaDB lets you drop a table that a view depends
on, leaving a broken view behind; dropping in reverse dependency order keeps the database clean.""",
    "SQL 2. Tables, Keys And Constraints": """HawkerHub relational schema, part 2 of 5 — TABLES, KEYS AND CONSTRAINTS
=========================================================================
16 tables, in parent-before-child order (foreign keys need their target to exist).

Relationship types demonstrated:
  1:M   hawker_centre -> stall, hawker_centre -> centre_closure, stall -> stall_grade_history
  M:1   stall -> cuisine (nullable)
  recursive 1:M   cuisine -> cuisine (Hainanese under Chinese)
  M:M   stall <-> dish via stall_dish (carries price / is_signature),
        stall <-> tag via stall_tag (carries who tagged it and when),
        app_user <-> stall via rating and favourite
  identifying 1:M   preorder -> preorder_item (ON DELETE CASCADE)
  composite FKs     preorder_item(stall_id, dish_id) -> stall_dish  (you cannot order a dish the stall doesn't sell)
                    preorder(slot_id, stall_id) -> collection_slot  (a booking cannot point at another stall's slot)

Integrity rules live in three places:
  * CHECK / UNIQUE / FOREIGN KEY constraints in this part (always on, enforced by InnoDB)
  * stored procedures in part 3 (rules that need a transaction or a row lock, e.g. no overlapping windows)
  * views in part 4 (derived data such as the Bayesian score)

Why there are no triggers or functions: the managed database user has no SUPER privilege and the
server runs with binary logging on, so CREATE TRIGGER / CREATE FUNCTION are refused (error 1419).
Everything the original PostgreSQL design did with triggers is done in procedures instead.

Column type notes: money is DECIMAL (never FLOAT), user ids are CHAR(36) UUIDs, dates are DATE and
timestamps DATETIME in Singapore time (+08:00, set per session), geography is a native POINT with a
SPATIAL INDEX, JSON columns are validated with CHECK (JSON_VALID(...)).""",
    "SQL 3. Stored Procedures": """HawkerHub relational schema, part 3 of 5 — STORED PROCEDURES
===============================================================
10 procedures. Each one owns its own transaction (START TRANSACTION ... COMMIT) and has an EXIT
HANDLER that rolls back and re-raises on any error, so a caller never sees a half-applied change.
Business-rule violations are raised with SIGNAL SQLSTATE '45000' and a readable MESSAGE_TEXT;
the application shows that text to the user (PyMySQL errno 1644).

Call pattern from the console:
  CALL sp_add_closure(1, '2026-12-07', '2026-12-09', 'cleaning', NULL, @id);  SELECT @id;
  CALL sp_book_preorder('<user uuid>', <slot id>, '[{"dish_id": 1, "quantity": 2}]', @preorder);  SELECT @preorder;

Concurrency: sp_book_preorder takes SELECT ... FOR UPDATE on the slot row, so concurrent bookings
queue behind one another and only one wins the last seat; ck_slot_booked is the backstop if anything
slips past. tests/test_concurrency.py races 8 clients on a 1-seat slot to prove it.""",
    "SQL 4. Views": """HawkerHub relational schema, part 4 of 5 — VIEWS
==================================================
7 views, created in dependency order (v_stall_scores before v_stall_directory before
v_stall_rank_in_centre). They are the read models the web app queries; the app never joins the raw
tables for a page that a view already answers.

Highlights:
  v_cuisine_tree          WITH RECURSIVE common table expression inside a view
  v_stall_scores          Bayesian average: (n*mean + m*C) / (n + m), the same formula as the MongoDB pipeline
  v_stall_rank_in_centre  window functions RANK(), DENSE_RANK(), PERCENT_RANK(), AVG() OVER (PARTITION BY ...)
  v_hygiene_vs_sentiment  the project's analysis question, with MEDIAN() OVER as the percentile function

mv_stall_scores (a table in part 2) is the materialised copy of v_stall_scores; refresh it with
CALL sp_refresh_stall_scores(). The benchmark compares the live view, the materialised table, the
live MongoDB aggregation and the pre-aggregated stall_profiles document.""",
    "SQL 5. Verification Queries": """HawkerHub relational schema, part 5 of 5 — VERIFICATION QUERIES
==================================================================
Read-only checks to run after a build, a restore or a schema change. Nothing here writes data
except the commented-out negative tests at the end, which are meant to FAIL — uncomment one at a
time to watch the constraint or procedure reject it.""",
    "MongoDB 1. Collections, Validators & Indexes": """HawkerHub document store, part 1 of 2 — COLLECTIONS, VALIDATORS AND INDEXES
==============================================================================
Four collections, each with a reason for not being a table:

  reviews           variable shape (optional title / photos / edit history), replies nested to ANY
                    depth inside one document, GeoJSON location, weighted text index. In SQL this
                    would be a recursive CTE plus one round trip per level to render a thread.
  stall_profiles    deliberately denormalised read model, _id = stall_id. One document = everything
                    the stall page needs. Rebuilt by a change stream on reviews; source_version is a
                    monotonic counter so an out-of-order event can never resurrect a stale copy.
  weather_readings  a real time-series collection (timeField ts, metaField station): NEA readings
                    stored in compressed buckets, rolled up with $dateTrunc.
  centre_geo        the NEA GeoJSON features kept whole, 2dsphere-indexed.

Validators use $jsonSchema so a bad document (score 6, missing body) is refused by the server, the
NoSQL equivalent of a CHECK constraint. The partial unique index on reviews (user_id, stall_id) for
source="user" is the NoSQL twin of uq_rating_user_stall.

Cross-store links: reviews.rating_ref <-> rating.review_doc_id (two-way), stall_profiles._id =
stall.stall_id, centre_geo.centre_id = hawker_centre.centre_id. See docs/consistency.md for the
write-order protocol that keeps the two stores reconcilable without a distributed transaction.

Run this notebook against the MongoDB source; it drops nothing, so on a rebuild drop the collections
first (db.reviews.drop() etc.) or run `python etl/load.py`.""",
    "MongoDB 2. Aggregation Pipelines": """HawkerHub document store, part 2 of 2 — AGGREGATION PIPELINES
================================================================
The NoSQL twins of the SQL views and procedures, for the SQL-vs-NoSQL comparison in the report.
Each cell is a complete mongosh statement; the same pipelines are generated by hawkerhub/pipelines.py
for the web app and the benchmark, so the numbers here match the app.""",
}

DOCS = {
    # ---- tables ------------------------------------------------------------------------------
    "hawker_centre": """hawker_centre — one row per NEA hawker centre (real data: "Dates of Hawker Centres Closure").
nea_dataset_ref is the NEA serial number (UNIQUE) so re-imports update instead of duplicating.
geom is a native POINT(longitude, latitude) with a SPATIAL INDEX; sp_stalls_near uses
ST_Distance_Sphere on it. The two bounding-box CHECKs catch a swapped lat/long on import
(Singapore lies within 1.15..1.50 N, 103.55..104.10 E).""",
    "centre_closure": """centre_closure — cleaning / works closures, [starts_on, ends_on) half-open like a date range.
"A centre cannot have two overlapping closure windows" cannot be a CHECK (it spans rows), so it is
enforced by sp_add_closure, which locks the centre row and checks for overlap before inserting.
ck_closure_bounded guarantees the window is non-empty; ck_closure_reason is a constrained enum.""",
    "cuisine": """cuisine — recursive hierarchy via parent_cuisine_id -> cuisine_id (self-referencing FK, ON DELETE SET NULL).
v_cuisine_tree walks it with WITH RECURSIVE; sp_cuisine_descendants(root) lists a subtree so a search
for "Chinese" also matches Hainanese, Teochew, ... MariaDB forbids AUTO_INCREMENT columns inside a
CHECK, so "not its own parent" is guarded in the application.""",
    "stall": """stall — the core entity: one food stall in a centre (generated; NEA does not publish stall lists).
UNIQUE (centre_id, unit_number) means one stall per unit; licence_no is UNIQUE.
Hygiene fields mirror NEA's grading: hygiene_grade A-D (CHECK), demerit_points 0-24 (CHECK),
suspension window as two dates with a CHECK that the end is after the start.
ck_stall_grade_date: a grade date without a grade is meaningless, so it is refused.
Opening hours, photos and marketing text live in the MongoDB stall_profiles document.
FULLTEXT INDEX on name powers the keyword search (MATCH ... AGAINST ... IN BOOLEAN MODE).""",
    "stall_grade_history": """stall_grade_history — append-only log of NEA grades per stall.
UNIQUE (stall_id, awarded_on) means one award per day; sp_record_grade writes this row and updates
the stall row in ONE transaction, so the current grade and the history never disagree.""",
    "dish": """dish — catalogue of dishes (Hainanese Chicken Rice, Laksa, ...), independent of any stall.
romanised_name lets the FULLTEXT index match dialect spellings ("hai nan ji fan").""",
    "stall_dish": """stall_dish — the M:M between stall and dish with relationship attributes:
price (what THIS stall charges), is_signature, is_available. Composite primary key (stall_id, dish_id).
It is also the target of the composite FK from preorder_item, which is how the database itself
refuses an order for a dish the stall does not sell.""",
    "tag": """tag — community labels with a constrained category (dietary / price / queue / seating / general).""",
    "stall_tag": """stall_tag — M:M between stall and tag that records provenance: who tagged it (tagged_by, FK to app_user,
SET NULL if the user is deleted) and when. The composite primary key prevents duplicate tags.""",
    "app_user": """app_user — accounts. user_id is a CHAR(36) UUID generated by the database (DEFAULT (UUID())).
email uses a case-insensitive collation (the MariaDB equivalent of PostgreSQL citext) and a shape CHECK.
ck_user_hash_not_plain is the security constraint: password_hash must start with a bcrypt ($2a/$2b/$2y)
or argon2 prefix, so a plaintext password can never be stored, whatever the application does.
role is a constrained enum: member / stall_owner / moderator / admin.""",
    "rating": """rating — the relational fact row for one user's score of one stall (1-5, CHECK).
UNIQUE (user_id, stall_id) = one vote per user per stall (stops ballot stuffing skewing the average).
review_doc_id holds the MongoDB ObjectId (24 hex chars, CHECK) of the review text; the document holds
rating_id back (two-way link). ix_rating_doc supports the reconciliation sweeper that looks for
ratings whose document is missing.""",
    "favourite": """favourite — M:M between app_user and stall with saved_at; composite PK, cascades on either side.""",
    "collection_slot": """collection_slot — a pre-order pick-up window [opens_at, closes_at) with capacity and booked count.
ck_slot_booked (booked BETWEEN 0 AND capacity) is the oversell backstop; sp_book_preorder is the
guarded path that normally prevents it. Overlapping windows per stall are refused by sp_add_slot.
UNIQUE (slot_id, stall_id) exists only so preorder can hold a composite FK to it.""",
    "preorder": """preorder — a booking. Composite FK (slot_id, stall_id) -> collection_slot ties the booking to a slot OF
THE SAME STALL. status is a constrained enum; ck_preorder_collected ties collected_at to the
'collected' status; total_amount is denormalised and maintained by sp_book_preorder /
sp_recalc_preorder_total (controlled denormalisation, since triggers are unavailable).""",
    "preorder_item": """preorder_item — identifying 1:M under preorder (ON DELETE CASCADE) and the composite FK
(stall_id, dish_id) -> stall_dish that encodes the business rule "only dishes this stall sells".
unit_price is frozen at booking time so later menu changes do not rewrite old orders.""",
    "mv_stall_scores": """mv_stall_scores — MariaDB has no MATERIALIZED VIEW, so this table is the materialised copy of the
v_stall_scores view, refreshed atomically by sp_refresh_stall_scores (DELETE + INSERT in one
transaction). histogram is a JSON column validated with CHECK (JSON_VALID()). Benchmarked against
the MongoDB stall_profiles document (both answer "top 20 stalls" in under a millisecond).""",
    # ---- procedures --------------------------------------------------------------------------
    "sp_add_closure": """sp_add_closure — insert a closure window for a centre, refusing overlaps.
Locks the centre row (SELECT ... FOR UPDATE) so two concurrent inserts for the same centre serialise,
then checks starts_on < existing.ends_on AND ends_on > existing.starts_on (the half-open overlap test).
This replaces PostgreSQL's EXCLUDE USING gist constraint, which MariaDB lacks.""",
    "sp_add_slot": """sp_add_slot — same pattern as sp_add_closure for collection slots of a stall: row lock, overlap
check, insert, OUT parameter with the new slot id.""",
    "sp_book_preorder": """sp_book_preorder — THE concurrency-control demo.
1. SELECT ... FOR UPDATE on the slot: concurrent callers queue here.
2. Refuse if booked >= capacity ('Slot is full').
3. Insert the preorder header, then one preorder_item per element of the JSON array, pricing each
   from stall_dish (refuses dishes not on the menu or unavailable).
4. Set the denormalised total, increment booked, COMMIT. Any error -> ROLLBACK + RESIGNAL.
The JSON parameter is validated with JSON_VALID / JSON_TYPE and read with JSON_VALUE.""",
    "sp_cancel_preorder": """sp_cancel_preorder — cancel a pending/confirmed booking and release its seat in one transaction.
Only the owning user can cancel (user_id is checked); booked never goes below zero.""",
    "sp_recalc_preorder_total": """sp_recalc_preorder_total — recompute total_amount from the items after an ad-hoc edit
(the job a trigger would normally do).""",
    "sp_record_grade": """sp_record_grade — record a new NEA grade: updates the stall AND appends to stall_grade_history in
one transaction. If the history UNIQUE (stall_id, awarded_on) fires, both changes roll back.""",
    "sp_upsert_rating": """sp_upsert_rating — one vote per user per stall, as a single INSERT ... ON DUPLICATE KEY UPDATE.
Returns the rating id (new or existing) through the OUT parameter; the app stores it in the MongoDB
review document as rating_ref. Step 1 of the cross-store write protocol (SQL row first).""",
    "sp_refresh_stall_scores": """sp_refresh_stall_scores — rebuild mv_stall_scores from v_stall_scores atomically.
Readers never see an empty table because DELETE and INSERT are in the same transaction.""",
    "sp_cuisine_descendants": """sp_cuisine_descendants(root) — recursive CTE returning the root cuisine and every descendant with
its depth. Used by the search page so filtering by "Chinese" includes all Chinese sub-cuisines.""",
    "sp_stalls_near": """sp_stalls_near(lat, lon, radius_m, limit) — proximity search with ST_Distance_Sphere on the
centre's POINT (great-circle metres). Compared in the report with MongoDB $geoNear on
stall_profiles.location (2dsphere).""",
    # ---- views -------------------------------------------------------------------------------
    "v_cuisine_tree": """v_cuisine_tree — WITH RECURSIVE inside a view: every cuisine with depth, root and a breadcrumb such as
"Chinese > Hainanese > Hainanese Chicken Rice". The search page's cuisine dropdown reads it.""",
    "v_stall_scores": """v_stall_scores — Bayesian-adjusted rating per stall:
  bayesian = (n * mean + m * C) / (n + m), C = global mean score, m = 5 prior votes.
A stall with one 5-star review scores ~4.0, a stall with 100 reviews averaging 4.5 scores ~4.45.
Also returns the 1..5 histogram as JSON_OBJECT. Same formula as pipelines.bayesian_scores() in MongoDB.""",
    "v_stall_directory": """v_stall_directory — the main read model: stall + centre + cuisine + hygiene + scores + favourites +
tags + cheapest dish, plus two derived flags: is_suspended (today inside the suspension window) and
centre_open_today (NOT EXISTS a closure covering today, the inlined form of the old fn_is_centre_open).""",
    "v_stall_rank_in_centre": """v_stall_rank_in_centre — window functions over v_stall_directory:
  RANK() OVER (PARTITION BY centre_id ORDER BY bayesian_score DESC)  rank within the centre
  DENSE_RANK() OVER (ORDER BY bayesian_score DESC)                  overall rank
  PERCENT_RANK() OVER (...)                                          percentile
  AVG(bayesian_score) OVER (PARTITION BY centre_id)                  centre mean, and each stall's distance from it""",
    "v_centre_status_today": """v_centre_status_today — open/closed per centre for today, with the reason and the next scheduled
closure (correlated subquery), plus the active stall count.""",
    "v_slot_availability": """v_slot_availability — pre-order slots with seats_left, is_full and is_future derived columns.""",
    "v_hygiene_vs_sentiment": """v_hygiene_vs_sentiment — the analysis question: does community sentiment track hygiene grade?
Per grade: stalls, ratings, mean, standard deviation, MEDIAN() OVER (PARTITION BY grade) as the
percentile function MariaDB offers, and mean demerit points. Expected result: A > B > C >= D.""",
    # ---- mongo collections -------------------------------------------------------------------
    "reviews": """reviews — one document per review; the body, title, dish tags, photos, edit history and the reply
thread (replies[].replies[]... to any depth) all live here. Indexes: (stall_id, created_at) for the
stall page feed, weighted text index (title x5, dish_tags x3, body x1), 2dsphere on location, and a
UNIQUE PARTIAL index on (user_id, stall_id) for source="user". language_override points at a
non-existent field so the UI `language` field (en/zh/ms) is not mistaken for a stemmer name.""",
    "stall_profiles": """stall_profiles — pre-aggregated read model per stall (_id = stall_id): centre, cuisine, hygiene, GeoJSON
location, scores {raw_mean, bayesian, review_count, histogram}, top_dishes with mention counts, the
5 most recent reviews, opening_hours and photos. Indexes for the leaderboard (scores.bayesian),
per-centre ranking, grade filter, $geoNear and text search on names.""",
    "weather_readings": """weather_readings — time-series collection (MongoDB 5.0+): timeField ts, metaField station,
granularity minutes, documents expire after a year. NEA rainfall / temperature / humidity readings,
76,740 per day, queried with $dateTrunc roll-ups.""",
    "centre_geo": """centre_geo — the NEA "Hawker Centres (GEOJSON)" features stored whole, one per centre, with a
unique index on centre_id (the cross-store key) and a 2dsphere index on geometry.""",
}
