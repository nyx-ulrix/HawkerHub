# HawkerHub

Stall-level discovery, review and pre-order platform for Singapore's hawker centres, built for
INF2003 Database Systems. It combines authoritative NEA data (centres, closure schedules,
GeoJSON, weather) with community data (ratings, reviews, favourites, pre-orders) and answers one
analytical question: **does community sentiment track objective hygiene performance?**

Two databases, split by workload:

| Store | Holds | Why this store |
|---|---|---|
| **MariaDB 11** | centres, closures, cuisines, stalls, dishes, users, ratings, favourites, tags, collection slots, pre-orders | fixed structure, FK / CHECK / composite-key integrity, multi-statement transactions with row locks |
| **MongoDB 5.0** (replica set) | reviews (nested replies, photos, edit history, GeoJSON), pre-aggregated stall profiles, NEA weather time series, centre GeoJSON | variable shape, geospatial + text indexes, time-series collection, change streams |

The application layer is Flask + Jinja (server-rendered HTML), PyMySQL and PyMongo with
parameterised queries only. `docs/design-notes.md` records where and why the implementation
departs from the original PostgreSQL brief.

## Repository layout

```
docker-compose.yml          MariaDB 11 (binlog on) + MongoDB 5.0 replica set, for local use and CI
sql/01_schema.sql           16 tables, constraints, 10 stored procedures, 7 views, every object documented
sql/02_verification.sql     post-build checks, analysis queries and commented-out negative tests
mongo/01_collections.js     4 collections with validators, indexes, time-series (mongosh script)
mongo/02_pipelines.js       the aggregation pipelines as runnable mongosh (twins of the SQL views)
mongo/schema.py             the collection definitions, applied through PyMongo by the loader
hawkerhub/                  db.py connections, pipelines.py, profiles.py, consistency.py, images.py
etl/fetch_data.py           downloads the NEA datasets and a day of weather readings (data/raw)
etl/load.py                 builds both databases: schema, real NEA data, generated community data
app/                        Flask application (routes listed in app/__init__.py)
worker/profile_rebuilder.py change-stream rebuilder + hourly reconciliation sweeper
tests/                      constraints, concurrency race, change stream, web app smoke test
bench/bench.py              SQL-vs-NoSQL benchmark harness -> bench/results/latest.md
scripts/backup.py           backup both stores, verify by restoring into scratch databases
docs/                       design notes, consistency protocol, testing, backup/restore drill
data/raw/                   NEA source files (Singapore Open Data Licence)
.github/workflows/ci.yml    builds everything and runs every test on each push
```

## Setup (user manual)

### 1. Prerequisites

- **Docker** with Compose v2 (Docker Desktop, or Docker Engine on Linux / inside WSL).
- **Python 3.11+**.

```bash
git clone https://github.com/nyx-ulrix/HawkerHub.git
cd HawkerHub
pip install -r requirements.txt
```

### 2. Start the databases

```bash
docker compose up -d --wait
```

MariaDB listens on `127.0.0.1:3307` and MongoDB on `127.0.0.1:27018` (loopback only), so they do
not clash with a locally installed MySQL or MongoDB. The MariaDB user `hawkerhub` has rights on its
own database only and the server runs with the binary log on, like a managed MariaDB service; MongoDB
is a single-node replica set so change streams work. No `.env` is needed: the defaults in
`hawkerhub/db.py` match the compose file. Copy `.env.example` to `.env` only to change ports,
passwords or the Docker command (for Docker Engine inside WSL: `DOCKER=wsl -d Ubuntu --exec docker`).

### 3. Build the databases

```bash
python etl/load.py              # ~40 s: schema, 123 NEA centres, ~6,700 stalls, ~51k ratings + reviews
python etl/load.py --scale 0.3  # smaller build for laptops (this is what CI uses)
```

The loader drops and recreates every table and collection, runs `sql/01_schema.sql`, applies the
collection definitions, loads the NEA files from `data/raw` (refresh them with
`python etl/fetch_data.py`), generates the community data deterministically (seed 42), builds
`stall_profiles`, pictures every stall and refreshes `mv_stall_scores`.

Seed accounts (password for all of them: `hawker123`): `demo@hawkerhub.sg` (member),
`moderator@hawkerhub.sg`, `admin@hawkerhub.sg`.

### 4. Run

```bash
python -m flask --app app run --port 5000        # http://127.0.0.1:5000
python worker/profile_rebuilder.py               # second terminal: change stream + hourly sweeper
```

On Windows, `start.bat` does steps 2 to 4 in one go (it builds the databases on the first run).

### 5. Test, benchmark, back up

```bash
python tests/test_constraints.py    # every integrity rule must reject its bad row
python tests/test_concurrency.py    # 8 threads race sp_book_preorder on a 1-seat slot
python tests/test_change_stream.py  # review insert -> profile rebuilt; sweeper repairs orphans
python tests/test_app.py            # every page renders; a review round-trips through both stores
python scripts/backup.py backup     # dump both stores to backups/<timestamp>/
python scripts/backup.py verify     # restore into scratch databases and compare with the live ones
python bench/bench.py               # writes bench/results/latest.md
```

GitHub Actions (`.github/workflows/ci.yml`) runs the build, the reference SQL and mongosh files,
all four test scripts and the backup drill on every push. `docs/testing.md` shows the expected
output.

### 6. Running the reference queries by hand

```bash
docker compose exec -T mariadb mariadb -uhawkerhub -phawkerhub hawkerhub < sql/02_verification.sql
docker compose exec -T mongodb mongosh --quiet hawkerhub < mongo/02_pipelines.js
docker compose exec mariadb mariadb -uhawkerhub -phawkerhub hawkerhub     # interactive SQL shell
docker compose exec mongodb mongosh hawkerhub                            # interactive mongosh
```

### 7. Pictures (optional)

Stalls and centres are pictured with the NEA photo of their hawker centre. For Google Maps photos
instead, put a `GOOGLE_MAPS_API_KEY` (Places API (New)) in `.env`, then run
`python -m hawkerhub.images fetch` and `python -m hawkerhub.images apply`.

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
  `$geoNear`, `$text`, `$dateTrunc` roll-up of 76k weather readings (`mongo/02_pipelines.js`).
- Change stream -> `stall_profiles` rebuild with a monotonic `source_version` guard.

**Cross-store** — `docs/consistency.md`: write-order protocol, failure predicates, hourly sweeper.

**Performance** — `bench/results/latest.md`: live view vs materialised table vs live aggregation
vs pre-aggregated document; geo, text, analytics and write throughput, with `EXPLAIN` output.

**Reliability** — `docs/backup-restore-drill.md`: `scripts/backup.py` with an empty-dump guard, a
verified restore drill (run in CI on every push), binlog-based point-in-time recovery.

## Data sources

- NEA, *Dates of Hawker Centres Closure* and *Hawker Centres (GEOJSON)*, data.gov.sg.
- NEA real-time weather APIs (rainfall, air temperature, relative humidity), data.gov.sg.
- All under the Singapore Open Data Licence. Stalls, users, reviews and orders are generated
  (see `docs/design-notes.md` §4).
