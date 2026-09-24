# HawkerHub benchmark — MariaDB vs MongoDB

Run at 2026-09-24T13:14:00+00:00 on MariaDB 11.8.9-MariaDB-ubu2404-log and MongoDB 5.0.33 (single-node replica set), Python 3.11.9.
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
| SQL live view v_stall_scores | 35.346 | 40.107 | 36.255 | 20 |
| SQL materialised mv_stall_scores | 0.543 | 0.682 | 0.556 | 20 |
| Mongo live aggregation (bayesian_scores + sort in Python) | 102.544 | 109.767 | 103.323 | 20 |
| Mongo pre-aggregated stall_profiles | 0.627 | 0.784 | 0.659 | 20 |

**SQL materialised mv_stall_scores** is the fastest at p50 0.543 ms; **Mongo live aggregation (bayesian_scores + sort in Python)** is 188.8x slower at 102.544 ms.
Reading from a precomputed table is the win on both stores: `mv_stall_scores` at 0.543 ms and `stall_profiles` at
0.627 ms simply walk an index on the score (`ix_mv_bayesian`, `ix_bayesian`) and stop after 20 rows, whereas the
live `v_stall_scores` view (35.346 ms) has to aggregate all 51,408 ratings, join 6,681
stalls and sort before it can take the first 20, and the live Mongo pipeline (102.544 ms) does the same group over
51,408 review docs plus a `$setWindowFields` pass for the global mean and then sorts in Python. The live view
is 65.1x the materialised table and the live pipeline is
163.5x the pre-aggregated document, which is the cost the change-stream worker
pays once per write so that every read does not.

EXPLAIN of the live view query:

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | Extra |
|---|---|---|---|---|---|---|---|---|---|
| 1 | PRIMARY | s | ALL |  |  |  |  | 6630 | Using where; Using temporary; Using filesort |
| 1 | PRIMARY | <derived3> | ref | key0 | key0 | 5 | hawkerhub.s.stall_id | 1 |  |
| 1 | PRIMARY | <derived2> | ALL |  |  |  |  | 51261 | Using join buffer (flat, BNL join) |
| 2 | DERIVED | rating | index |  | ix_rating_stall | 5 |  | 51261 | Using index |
| 3 | LATERAL DERIVED | r | ref | ix_rating_stall | ix_rating_stall | 4 | hawkerhub.s.stall_id | 1 | Using index |

## (b) Stall page read (stall 94, the stall with the most reviews)

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL: v_stall_directory + menu + grade history + 5 latest ratings (4 queries) | 23.233 | 27.436 | 24.004 | 10 |
| Mongo: one stall_profiles document | 0.599 | 0.85 | 0.666 | 1 |

**Mongo: one stall_profiles document** is the fastest at p50 0.599 ms; **SQL: v_stall_directory + menu + grade history + 5 latest ratings (4 queries)** is 38.8x slower at 23.233 ms.
The relational page needs four round trips (`v_stall_directory`, the menu join, the grade history, the five latest ratings
joined to `app_user`) and `v_stall_directory` itself pulls the Bayesian view and three correlated sub-queries per row. The
document read is one `_id` lookup that returns the same facts already embedded (menu, hygiene, scores, five recent reviews),
so it costs 0.599 ms against 23.233 ms — the textbook case for a denormalised read model, paid for by
the rebuild on every review event and by the `source_version` guard that keeps stale rebuilds out.

## (c) Proximity: stalls within 1500 m of (1.28036, 103.84479), limit 20

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL sp_stalls_near (ST_Distance_Sphere on hawker_centre.geom) | 1.704 | 2.445 | 1.793 | 20 |
| Mongo $geoNear on stall_profiles.location (2dsphere) | 3.5 | 4.894 | 3.672 | 20 |

**SQL sp_stalls_near (ST_Distance_Sphere on hawker_centre.geom)** is the fastest at p50 1.704 ms; **Mongo $geoNear on stall_profiles.location (2dsphere)** is 2.1x slower at 3.5 ms.
`sp_stalls_near` filters with `ST_Distance_Sphere(h.geom, POINT(...)) <= radius`, which MariaDB cannot serve from the SPATIAL
index (a function of the column is not a bounding-box predicate), so it evaluates the distance for every active stall's
centre and sorts; with only 123 distinct centre points feeding 6,681 stalls that costs
1.704 ms. `$geoNear` walks the 2dsphere index `ix_geo` (totalKeysExamined = 946,
totalDocsExamined = 895, executionTimeMillis = 2 on the server) but must
compute and distance-sort every hit inside the radius (nReturned = 865) before the `$limit` 20 applies, and
returns the fuller document; it costs 3.5 ms. At this data size the SQL procedure is
ahead by 1.80 ms; the SQL cost grows with the number of stalls (every row is
scanned), the Mongo cost with the number of hits inside the radius, so the index-backed `$geoNear` is the one that keeps its
latency as the directory grows.

Mongo explain (executionStats) for the `$geoNear` pipeline: {"totalDocsExamined": 895, "totalKeysExamined": 946, "executionTimeMillis": 2, "nReturned": 865, "index": "ix_geo"}

## (d) Text search: "chicken rice"

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) on stall | 3.272 | 4.176 | 3.28 | 20 |
| Mongo $text on reviews (title/body/dish_tags, weighted) | 69.616 | 103.399 | 72.853 | 20 |

**SQL MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) on stall** is the fastest at p50 3.272 ms; **Mongo $text on reviews (title/body/dish_tags, weighted)** is 21.3x slower at 69.616 ms.
The two queries answer different questions on purpose: MariaDB searches 6,681 stall *names* through the InnoDB
FULLTEXT index `ix_stall_name_ft` (see EXPLAIN below) and returns stalls; MongoDB searches 51,408 review
*bodies/titles/dish tags* through the weighted text index `ix_text` (totalKeysExamined = 22922,
totalDocsExamined = 18526, nReturned = 18526, executionTimeMillis = 66)
and returns reviews ranked by `textScore`. MariaDB comes back in 3.272 ms and MongoDB in 69.616 ms;
the Mongo side examines every matching review before sorting by score, so its cost scales with how common the words are in the
corpus, not with the collection size.

EXPLAIN of the MariaDB query:

| id | select_type | table | type | possible_keys | key | key_len | ref | rows | Extra |
|---|---|---|---|---|---|---|---|---|---|
| 1 | SIMPLE | stall | fulltext | ix_stall_name_ft | ix_stall_name_ft | 0 |  | 1 | Using where; Using temporary; Using filesort |

Mongo explain (executionStats) for the `$text` pipeline: {"totalDocsExamined": 18526, "totalKeysExamined": 22922, "executionTimeMillis": 66, "nReturned": 18526, "index": "ix_text"}

## (e) Hygiene grade vs community sentiment

| variant | p50_ms | p95_ms | mean_ms | returned |
|---|---|---|---|---|
| SQL v_hygiene_vs_sentiment (stall JOIN rating, MEDIAN window) | 53.64 | 62.943 | 55.922 | 4 |
| Mongo hygiene_vs_sentiment() on stall_profiles | 19.998 | 22.153 | 20.173 | 4 |

**Mongo hygiene_vs_sentiment() on stall_profiles** is the fastest at p50 19.998 ms; **SQL v_hygiene_vs_sentiment (stall JOIN rating, MEDIAN window)** is 2.7x slower at 53.64 ms.
`v_hygiene_vs_sentiment` joins every graded stall to its ratings (51,408 rows), computes a `MEDIAN()` window
per grade and then groups, all live, in 53.64 ms. The Mongo twin never touches the reviews: it groups the
6,681 `stall_profiles` documents by `hygiene.grade` using the per-stall `raw_mean` and
`review_count` that the worker already computed, so it is a 6,681-document scan with no join
(19.998 ms). The SQL version is the more precise one (it also returns the standard deviation and the true median),
the Mongo version is the cheaper one; which is "right" depends on whether the analysis must see the latest review or may lag
by one change-stream debounce.

## (f) Write throughput: 200 single-row writes

| variant | p50_ms | p95_ms | mean_ms | total_ms | rows_per_s |
|---|---|---|---|---|---|
| SQL: 200 x CALL sp_upsert_rating (autocommit, one row each) | 1.481 | 3.152 | 1.777 | 355.4 | 562.7 |
| Mongo: 200 x reviews.insert_one (w=majority) | 2.547 | 4.351 | 2.796 | 559.2 | 357.7 |

Per-row latency of one committed write; the rows/docs were deleted again afterwards.
**SQL: 200 x CALL sp_upsert_rating (autocommit, one row each)** is the fastest at p50 1.481 ms; **Mongo: 200 x reviews.insert_one (w=majority)** is 1.7x slower at 2.547 ms.
Each `sp_upsert_rating` call is one autocommitted InnoDB transaction that checks two foreign keys, the `(user_id, stall_id)`
unique key and the score CHECK, then fsyncs the redo log; each `insert_one` with `w: "majority"` runs the `$jsonSchema`
validator and the partial unique index and waits for the journal on the single member. At 563 rows/s
versus 358 docs/s the two are in the same band; the app pays both on every review (SQL first, then
Mongo), so the user-visible write cost is roughly their sum (4.03 ms at p50).
