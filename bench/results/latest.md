# HawkerHub benchmark — MariaDB vs MongoDB

Run at 2026-09-26T10:55:07+00:00 on MariaDB 11.8.9-MariaDB-log and MongoDB 8.0.32 (single-node replica set), Python 3.11.9.
Each variant: 3 warm-up runs, then N = 30 timed runs with `time.perf_counter`; p50 / p95 / mean in milliseconds.
One connection per database is opened before timing starts, so the figures are query latency only.

## Data size

| store | table / collection | rows / docs |
|---|---|---|
| MariaDB | `hawker_centre` | 123 |
| MariaDB | `stall` | 6,681 |
| MariaDB | `stall_dish` | 20,367 |
| MariaDB | `app_user` | 800 |
| MariaDB | `rating` | 51,408 |
| MariaDB | `stall_grade_history` | 16,677 |
| MariaDB | `mv_stall_scores` | 6,493 |
| MongoDB | `reviews` | 51,408 |
| MongoDB | `stall_profiles` | 6,681 |
| MongoDB | `centre_geo` | 123 |
| MongoDB | `weather_readings` | 76,740 |

## (a) Bayesian leaderboard, top 20

Same formula on both sides: `(n * mean + 5 * C) / (n + 5)` with C = global mean score.

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL live view v_stall_scores | 41.491 | 43.306 | 41.708 | 20 |
| SQL materialised mv_stall_scores | 0.179 | 0.265 | 0.196 | 20 |
| Mongo live aggregation (bayesian_scores + sort in Python) | 123.098 | 134.885 | 124.744 | 20 |
| Mongo pre-aggregated stall_profiles | 0.311 | 0.407 | 0.326 | 20 |

**SQL materialised mv_stall_scores** is the fastest at p50 0.179 ms; **Mongo live aggregation (bayesian_scores + sort in Python)** is 687.7x slower at 123.098 ms.
Reading from a precomputed table is the win on both stores: `mv_stall_scores` at 0.179 ms and `stall_profiles` at
0.311 ms simply walk an index on the score (`ix_mv_bayesian`, `ix_bayesian`) and stop after 20 rows, whereas the
live `v_stall_scores` view (41.491 ms) has to aggregate all 51,408 ratings, join 6,681
stalls and sort before it can take the first 20, and the live Mongo pipeline (123.098 ms) does the same group over
51,408 review docs plus a `$setWindowFields` pass for the global mean and then sorts in Python. The live view
is 231.8x the materialised table and the live pipeline is
395.8x the pre-aggregated document, which is the cost the change-stream worker
pays once per write so that every read does not.

EXPLAIN of the live view query:

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | Extra |
|---|---|---|---|---|---|---|---|---|---|
| 1 | PRIMARY | s | ALL |  |  |  |  | 6663 | Using where; Using temporary; Using filesort |
| 1 | PRIMARY | <derived3> | ref | key0 | key0 | 5 | hawkerhub.s.stall_id | 10 |  |
| 1 | PRIMARY | <derived2> | ALL |  |  |  |  | 51111 | Using join buffer (flat, BNL join) |
| 2 | DERIVED | rating | index |  | ix_rating_stall | 5 |  | 51111 | Using index |
| 3 | DERIVED | r | index | ix_rating_stall | ix_rating_stall | 5 |  | 51111 | Using index; Using temporary; Using filesort |

## (b) Stall page read (stall 94, the stall with the most reviews)

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL: v_stall_directory + menu + grade history + 5 latest ratings (4 queries) | 23.985 | 24.55 | 23.853 | 10 |
| Mongo: one stall_profiles document | 0.224 | 0.312 | 0.247 | 1 |

**Mongo: one stall_profiles document** is the fastest at p50 0.224 ms; **SQL: v_stall_directory + menu + grade history + 5 latest ratings (4 queries)** is 107.1x slower at 23.985 ms.
The relational page needs four round trips (`v_stall_directory`, the menu join, the grade history, the five latest ratings
joined to `app_user`) and `v_stall_directory` itself pulls the Bayesian view and three correlated sub-queries per row. The
document read is one `_id` lookup that returns the same facts already embedded (menu, hygiene, scores, five recent reviews),
so it costs 0.224 ms against 23.985 ms — the textbook case for a denormalised read model, paid for by
the rebuild on every review event and by the `source_version` guard that keeps stale rebuilds out.

## (c) Proximity: stalls within 1500 m of (1.28036, 103.84479), limit 20

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL sp_stalls_near (ST_Distance_Sphere on hawker_centre.geom) | 1.294 | 1.693 | 1.345 | 20 |
| Mongo $geoNear on stall_profiles.location (2dsphere) | 0.918 | 1.134 | 0.963 | 20 |

**Mongo $geoNear on stall_profiles.location (2dsphere)** is the fastest at p50 0.918 ms; **SQL sp_stalls_near (ST_Distance_Sphere on hawker_centre.geom)** is 1.4x slower at 1.294 ms.
`sp_stalls_near` filters with `ST_Distance_Sphere(h.geom, POINT(...)) <= radius`, which MariaDB cannot serve from the SPATIAL
index (a function of the column is not a bounding-box predicate), so it evaluates the distance for every active stall's
centre and sorts; with only 123 distinct centre points feeding 6,681 stalls that costs
1.294 ms. `$geoNear` walks the 2dsphere index `ix_geo` (totalKeysExamined = 113,
totalDocsExamined = 103, executionTimeMillis = 0 on the server) but must
compute and distance-sort every hit inside the radius (nReturned = 32) before the `$limit` 20 applies, and
returns the fuller document; it costs 0.918 ms. At this data size the Mongo pipeline is
ahead by 0.38 ms; the SQL cost grows with the number of stalls (every row is
scanned), the Mongo cost with the number of hits inside the radius, so the index-backed `$geoNear` is the one that keeps its
latency as the directory grows.

Mongo explain (executionStats) for the `$geoNear` pipeline: {"totalDocsExamined": 103, "totalKeysExamined": 113, "executionTimeMillis": 0, "nReturned": 32, "index": "ix_geo"}

## (d) Text search: "chicken rice"

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) on stall | 2.888 | 3.383 | 2.952 | 20 |
| Mongo $text on reviews (title/body/dish_tags, weighted) | 83.076 | 88.222 | 82.623 | 20 |

**SQL MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) on stall** is the fastest at p50 2.888 ms; **Mongo $text on reviews (title/body/dish_tags, weighted)** is 28.8x slower at 83.076 ms.
The two queries answer different questions on purpose: MariaDB searches 6,681 stall *names* through the InnoDB
FULLTEXT index `ix_stall_name_ft` (see EXPLAIN below) and returns stalls; MongoDB searches 51,408 review
*bodies/titles/dish tags* through the weighted text index `ix_text` (totalKeysExamined = 22922,
totalDocsExamined = 18526, nReturned = 18526, executionTimeMillis = 74)
and returns reviews ranked by `textScore`. MariaDB comes back in 2.888 ms and MongoDB in 83.076 ms;
the Mongo side examines every matching review before sorting by score, so its cost scales with how common the words are in the
corpus, not with the collection size.

EXPLAIN of the MariaDB query:

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | Extra |
|---|---|---|---|---|---|---|---|---|---|
| 1 | SIMPLE | stall | fulltext | ix_stall_name_ft | ix_stall_name_ft | 0 |  | 1 | Using where; Using temporary; Using filesort |

Mongo explain (executionStats) for the `$text` pipeline: {"totalDocsExamined": 18526, "totalKeysExamined": 22922, "executionTimeMillis": 74, "nReturned": 18526, "index": "ix_text"}

## (e) Hygiene grade vs community sentiment

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL v_hygiene_vs_sentiment (stall JOIN rating, MEDIAN window) | 60.182 | 63.568 | 60.857 | 4 |
| Mongo hygiene_vs_sentiment() on stall_profiles | 14.136 | 15.068 | 14.278 | 4 |

**Mongo hygiene_vs_sentiment() on stall_profiles** is the fastest at p50 14.136 ms; **SQL v_hygiene_vs_sentiment (stall JOIN rating, MEDIAN window)** is 4.3x slower at 60.182 ms.
`v_hygiene_vs_sentiment` joins every graded stall to its ratings (51,408 rows), computes a `MEDIAN()` window
per grade and then groups, all live, in 60.182 ms. The Mongo twin never touches the reviews: it groups the
6,681 `stall_profiles` documents by `hygiene.grade` using the per-stall `raw_mean` and
`review_count` that the worker already computed, so it is a 6,681-document scan with no join
(14.136 ms). The SQL version is the more precise one (it also returns the standard deviation and the true median),
the Mongo version is the cheaper one; which is "right" depends on whether the analysis must see the latest review or may lag
by one change-stream debounce.

## (f) Write throughput: 200 single-row writes

| variant | p50_ms | p95_ms | mean_ms | total_ms | rows_per_s |
|---|---|---|---|---|---|
| SQL: 200 x CALL sp_upsert_rating (autocommit, one row each) | 0.898 | 1.319 | 0.939 | 187.9 | 1064.6 |
| Mongo: 200 x reviews.insert_one (w=majority) | 2.147 | 3.475 | 2.428 | 485.5 | 411.9 |

Per-row latency of one committed write; the rows/docs were deleted again afterwards.
**SQL: 200 x CALL sp_upsert_rating (autocommit, one row each)** is the fastest at p50 0.898 ms; **Mongo: 200 x reviews.insert_one (w=majority)** is 2.4x slower at 2.147 ms.
Each `sp_upsert_rating` call is one autocommitted InnoDB transaction that checks two foreign keys, the `(user_id, stall_id)`
unique key and the score CHECK, then fsyncs the redo log; each `insert_one` with `w: "majority"` runs the `$jsonSchema`
validator and the partial unique index and waits for the journal on the single member. At 1065 rows/s
versus 412 docs/s the two are in the same band; the app pays both on every review (SQL first, then
Mongo), so the user-visible write cost is roughly their sum (3.04 ms at p50).
