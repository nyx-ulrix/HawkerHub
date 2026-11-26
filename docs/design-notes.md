# Design notes — from the brief to the implementation

The project brief (`HawkerHub_Brief.md`) was written for PostgreSQL 16 + PostGIS and MongoDB 8.
The implementation targets **MariaDB 11.8 LTS** and **MongoDB 8.0**, which `scripts/localdb.py` installs
as local instances (and CI runs from the official images). This page
records every place the implementation departs from the brief and why, so the report can present
the decisions rather than rediscover them.

## 1. Relational store: MariaDB 11 instead of PostgreSQL + PostGIS

| Brief (PostgreSQL) | Implementation (MariaDB) | Where |
|---|---|---|
| `daterange` / `tstzrange` columns | `starts_on`/`ends_on` (half-open `[a, b)`) and `opens_at`/`closes_at` | `centre_closure`, `collection_slot` |
| `EXCLUDE USING gist (... WITH &&)` (no overlapping windows) | `sp_add_closure` / `sp_add_slot`: `SELECT ... FOR UPDATE` on the parent row, overlap check, insert, all in one transaction. Serialises concurrent inserts for the same centre/stall exactly like the GiST exclusion would | `sql/01_schema.sql` §3.1, §3.2 |
| `geography(Point)` + `ST_DWithin` | native `POINT` column + `SPATIAL INDEX` + `ST_Distance_Sphere` | `hawker_centre.geom`, `sp_stalls_near` |
| `jsonb` + GIN | `JSON` (`mv_stall_scores.histogram`, `CHECK (JSON_VALID(...))`), `JSON_VALUE` in `sp_book_preorder` | §2.16, §3.3 |
| `citext` | `VARCHAR ... COLLATE utf8mb4_general_ci` | `app_user.email` |
| `uuid` | `CHAR(36) DEFAULT (UUID())` | `app_user.user_id` |
| triggers (`fn_preorder_recalc_total`) and SQL functions | **procedures only** — the database user has no `SUPER` and the server has binary logging on (as on managed MariaDB hosting, and in the local instance `scripts/localdb.py` configures), so `CREATE TRIGGER`/`CREATE FUNCTION` are refused (error 1419). Totals are set inside `sp_book_preorder`; `sp_recalc_preorder_total` covers ad-hoc edits; `sp_record_grade` writes the stall and its history atomically | §3 |
| `MATERIALIZED VIEW ... REFRESH CONCURRENTLY` | table `mv_stall_scores` + `sp_refresh_stall_scores` (delete + insert in one transaction) | §2.16, §3.8 |
| `tsvector` + GIN | `FULLTEXT INDEX` on `stall.name` and `dish(name, romanised_name)`, `MATCH ... AGAINST (... IN BOOLEAN MODE)` | §2.4, §2.6 |
| partial indexes (`WHERE is_active`) | full composite indexes leading with the same columns | §2 |
| `percentile_cont` | `MEDIAN() OVER (PARTITION BY ...)` window function | `v_hygiene_vs_sentiment` |
| `CHECK (parent_cuisine_id <> cuisine_id)` | dropped: MariaDB forbids `AUTO_INCREMENT` columns in `CHECK`; cuisines are only written by the ETL, which never sets a self-parent | `cuisine` |

Everything else survived unchanged: 15 tables (16 with the materialised table), all three relationship
kinds, the recursive cuisine hierarchy, the two composite foreign keys that encode business rules
(`preorder_item(stall_id, dish_id) → stall_dish`, `preorder(slot_id, stall_id) → collection_slot`),
the bcrypt-only `CHECK` on `password_hash`, the Singapore bounding-box `CHECK`, the Bayesian view,
window functions (`RANK`, `DENSE_RANK`, `PERCENT_RANK`, centred `AVG`), the recursive CTE view and
the guarded booking procedure with `SELECT ... FOR UPDATE`.

## 2. Document store: MongoDB 8.0

MongoDB 8.0 is the version the brief named: time-series collections, change
streams (the local instance is a one-node replica set `rs0`), `$setWindowFields` (used for the
global mean inside the Bayesian pipeline), `2dsphere`, weighted text indexes, JSON-schema
validators and partial unique indexes.

| Collection | Why it is not a table |
|---|---|
| `reviews` | shape varies per document (optional title/photos/edit history), `replies[]` nests to any depth (a recursive CTE plus a round trip per level in SQL; one document read here), GeoJSON `location` and a weighted text index in the same document |
| `stall_profiles` | deliberately denormalised, pre-aggregated read model keyed by `stall_id`. It is the NoSQL arm of the performance comparison against `mv_stall_scores`. Rebuilt by a change stream; `source_version` makes rebuilds idempotent and order-safe |
| `weather_readings` | a true time-series collection (`timeField: ts`, `metaField: station`, bucketed storage), 76k readings/day from NEA, rolled up with `$dateTrunc` |
| `centre_geo` | the NEA GeoJSON features kept whole, `2dsphere`-indexed, without reshaping government data |

Redis (live queue reports, API cache) from the brief was **not** built: it held no source-of-truth
data, and it was the item the brief listed as safe to trim first.

## 3. Cross-store consistency

Documented in `docs/consistency.md`: the write-order protocol (constrained SQL row first on create,
document first on delete), the two failure predicates, the reconciliation sweeper in
`worker/profile_rebuilder.py --once`, and the change-stream rebuild with the version guard.

## 4. Data

| Dataset | Real / generated | Rows |
|---|---|---|
| NEA "Dates of Hawker Centres Closure" (data.gov.sg) | real | 123 centres, 513 closure windows for 2026 |
| NEA "Hawker Centres (GEOJSON)" | real | 129 features (123 matched to centres) |
| NEA real-time rainfall / air temperature / humidity, 21 Sep 2026 | real | 76,740 readings, 89 + 18 + 18 stations |
| NEA "Licensed Eating Establishments with grades" | consulted only | its 36,687 rows are shops/restaurants, not hawker stalls (18 rows share a hawker-centre postal code), so it was used to set the grade mix (A 55 % / B 43 % / C 1.7 % / D 0.3 %) and demerit-point ranges of the generated stalls |
| stalls, cuisines, dishes, users, ratings, reviews, favourites, tags, slots, pre-orders | generated, deterministic (`random.Random(42)`) | one stall per NEA food-stall count (≈ 6,600 at `--scale 1`), ≈ 40k ratings each with a review document |

Rating scores are drawn from `3.6 + 0.6·quality + grade_effect + N(0, 0.9)` with
`grade_effect = {A: +0.35, B: 0, C: −0.6, D: −1.2}`, so the analysis question
("does community sentiment track hygiene performance?") has a real, recoverable signal.
