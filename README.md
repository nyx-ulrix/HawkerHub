# HawkerHub

Stall-level discovery, review and pre-order platform for Singapore's hawker centres, built for
INF2003 Database Systems. It combines authoritative NEA data (centres, closure schedules,
GeoJSON, weather) with community data (ratings, reviews, favourites, pre-orders) and answers one
analytical question: **does community sentiment track objective hygiene performance?**

Two databases, split by workload:

| Store | Holds | Why this store |
|---|---|---|
| **MariaDB 11** (managed by Deployer) | centres, closures, cuisines, stalls, dishes, users, ratings, favourites, tags, collection slots, pre-orders | fixed structure, FK / CHECK / composite-key integrity, multi-statement transactions with row locks |
| **MongoDB 5.0** (managed by Deployer, replica set) | reviews (nested replies, photos, edit history, GeoJSON), pre-aggregated stall profiles, NEA weather time series, centre GeoJSON | variable shape, geospatial + text indexes, time-series collection, change streams |

The application layer is Flask + Jinja (server-rendered HTML), PyMySQL and PyMongo with
parameterised queries only. `docs/design-notes.md` records where and why the implementation
departs from the original PostgreSQL brief.

## Repository layout

```
sql/01_schema.sql          16 tables, constraints, 10 stored procedures, 7 views (MariaDB)
mongo/01_collections.js    4 collections with validators, indexes, time-series (mongosh script)
mongo/schema.py            the same definitions, applied through PyMongo by the loader
hawkerhub/db.py            connections (.env), hawkerhub/pipelines.py aggregation pipelines,
hawkerhub/profiles.py      stall_profiles rebuild, hawkerhub/consistency.py orphan detection/repair
etl/fetch_data.py          downloads the NEA datasets and a day of weather readings (data/raw)
etl/load.py                builds both databases: schema, real NEA data, generated community data
app/                       Flask application (routes listed in app/__init__.py)
worker/profile_rebuilder.py change-stream rebuilder + hourly reconciliation sweeper
tests/                     negative constraint tests, concurrency race, change-stream test
bench/bench.py             SQL-vs-NoSQL benchmark harness -> bench/results/latest.md
scripts/db-bridge.ps1      loopback port bridge to Deployer's database containers
docs/                      design notes, consistency protocol, testing, backup/restore drill
data/raw/                  NEA source files (Singapore Open Data Licence)
```

## Setup (user manual)

### 1. Prerequisites

- Windows 10/11 with **Deployer** installed and running (`http://localhost:8080`), a project with
  one managed **SQL (MariaDB)** and one managed **NoSQL (MongoDB)** data source. Any other
  MariaDB 10.6+ and MongoDB 5.0+ replica set also work: just point `.env` at them.
- Python 3.11+.

```bash
pip install -r requirements.txt
```

### 2. Reaching the databases

Deployer publishes no database ports. The bridge script starts two small `socat` containers on
Deployer's Docker network that forward `127.0.0.1:13306 -> MariaDB` and
`127.0.0.1:27018 -> MongoDB` (loopback only; nothing in Deployer is changed; `stop` removes them):

```powershell
.\scripts\db-bridge.ps1 start
```

### 3. Configure

Copy `.env.example` to `.env` and fill in the user, password and database name shown in the
Deployer dashboard under *project -> Databases -> (database) -> Connection*, for both sources.
`HH_MONGO_URI` must keep `directConnection=true`.

### 4. Build the databases

```bash
python etl/load.py              # ~2 min: schema, 123 NEA centres, ~6,600 stalls, ~40k ratings + reviews
python etl/load.py --scale 0.3  # smaller build for laptops
```

The loader drops and recreates every table and collection, loads the NEA files from `data/raw`
(refresh them with `python etl/fetch_data.py`), generates the community data deterministically
(seed 42), builds `stall_profiles` and refreshes `mv_stall_scores`.

Seed accounts (password for all of them: `hawker123`): `demo@hawkerhub.sg` (member),
`moderator@hawkerhub.sg`, `admin@hawkerhub.sg`.

### 5. Pictures (optional)

Stalls and centres are pictured with Google Maps photos of the hawker centre (Places API (New)):
put a `GOOGLE_MAPS_API_KEY` in `.env`, then

```bash
python -m hawkerhub.images fetch   # ~123 place searches, inside Google's free monthly credit
python -m hawkerhub.images apply
```

Without a key, `apply` uses the NEA photo of each stall's hawker centre instead, so every stall and centre still has a real photo of the place. Photos live in
`stall_profiles.photos` and `centre_geo.photos` and survive profile rebuilds.

### 6. Run

```bash
python -m flask --app app run --port 5000        # http://127.0.0.1:5000
python worker/profile_rebuilder.py               # in a second terminal: change stream + hourly sweeper
```

### 7. Test and benchmark

```bash
python tests/test_constraints.py    # every integrity rule must reject its bad row
python tests/test_concurrency.py    # 8 threads race sp_book_preorder on a 1-seat slot
python tests/test_change_stream.py  # review insert -> profile rebuilt; sweeper repairs orphans
python bench/bench.py               # writes bench/results/latest.md
```

`docs/testing.md` shows the expected output.

## What to look at (rubric map)

**Relational (MariaDB)** — `sql/01_schema.sql`
- 1:M, M:1, M:M with relationship attributes (`stall_dish.price`, `stall_tag.tagged_by`),
  recursive 1:M (`cuisine`), identifying 1:M (`preorder -> preorder_item`), composite FKs that
  encode business rules (`preorder_item(stall_id, dish_id) -> stall_dish`).
- Non-standard integrity: `CHECK (password_hash REGEXP '^\$(2[aby]|argon2)')`,
  Singapore bounding box on coordinates, `CHECK (booked BETWEEN 0 AND capacity)`,
  overlap guards in `sp_add_closure` / `sp_add_slot` (row lock + check, the MariaDB answer to
  PostgreSQL `EXCLUDE`).
- Views: Bayesian scoring (`v_stall_scores`), recursive CTE (`v_cuisine_tree`), window functions
  (`v_stall_rank_in_centre`: `RANK`, `DENSE_RANK`, `PERCENT_RANK`, centred `AVG`),
  `MEDIAN() OVER` (`v_hygiene_vs_sentiment`), materialised table `mv_stall_scores`.
- Concurrency control: `sp_book_preorder` (`SELECT ... FOR UPDATE`, CHECK as backstop), proven by
  `tests/test_concurrency.py`.
- Spatial (`POINT` + `SPATIAL INDEX` + `ST_Distance_Sphere`), `FULLTEXT`, `JSON`.

**NoSQL (MongoDB)** — `mongo/`, `hawkerhub/pipelines.py`, `worker/`
- JSON-schema validators, partial unique index, weighted text index, `2dsphere`, time-series
  collection, replies nested to arbitrary depth.
- Aggregation pipelines: Bayesian score with `$setWindowFields` (twin of the SQL view),
  `$geoNear`, `$text`, `$dateTrunc` roll-up of 76k weather readings.
- Change stream -> `stall_profiles` rebuild with a monotonic `source_version` guard.

**Cross-store** — `docs/consistency.md`: write-order protocol, failure predicates, hourly sweeper.

**Performance** — `bench/results/latest.md`: live view vs materialised table vs live aggregation
vs pre-aggregated document; geo, text, analytics and write throughput, with `EXPLAIN` output.

**Reliability** — `docs/backup-restore-drill.md`: Deployer snapshots (pinned milestone versions),
point-in-time recovery, and the post-restore verification checklist.

## Data sources

- NEA, *Dates of Hawker Centres Closure* and *Hawker Centres (GEOJSON)*, data.gov.sg.
- NEA real-time weather APIs (rainfall, air temperature, relative humidity), data.gov.sg.
- All under the Singapore Open Data Licence. Stalls, users, reviews and orders are generated
  (see `docs/design-notes.md` §4).
