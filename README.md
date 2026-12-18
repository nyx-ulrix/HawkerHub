# HawkerHub

Stall-level discovery, reviews and pre-orders for Singapore's hawker centres. Real NEA data
(centres, closure schedules, GeoJSON, weather) meets community data (ratings, threaded reviews,
favourites, pre-orders) across **two databases kept in step**: MariaDB for the rules that must
never break, MongoDB for the documents that are read whole. Built for INF2003 Database Systems.

![HawkerHub demo](docs/media/hawkerhub-demo.gif)

> **Skills demonstrated:** Python (Flask), TypeScript (React 19, Vite), SQL (MariaDB 11: stored
> procedures, window functions, recursive CTEs, spatial and full-text indexes, row-locking
> transactions), MongoDB 8 (JSON-schema validators, aggregation pipelines, `$geoNear`, time-series
> collections, change streams), polyglot persistence with a cross-store consistency protocol,
> concurrency testing, ETL from open government data, benchmarking, backup/restore drills,
> Docker Compose and GitHub Actions CI.

It answers one analytical question: **does community sentiment track objective hygiene
performance?** The stalls, their hygiene grades and the ratings are generated (seeded,
reproducible) with a grade effect built in, so the analysis shows the queries recovering a known
effect, not a real-world finding.

## Contents

- [Features](#features) · [Architecture](#architecture) · [Stack](#stack) · [Screens](#screens)
- [Setup (user manual)](#setup-user-manual) · [Deploying](#deploying)
- [Docs](#docs): [API reference](docs/api.md), [guides and tutorials](docs/guides.md),
  [troubleshooting / FAQ](docs/troubleshooting.md), [design notes](docs/design-notes.md),
  [consistency protocol](docs/consistency.md), [testing](docs/testing.md),
  [backup drill](docs/backup-restore-drill.md)

## Features

- **Find a stall**: filter ~6,700 stalls across 123 real hawker centres by name, dish, cuisine,
  NEA hygiene grade and "centre open today"; sortable, paged results.
- **Near me**: type an address, MRT station or postal code (or use the browser location) and get
  stalls within a radius, ranked by distance (`POINT` + `ST_Distance_Sphere`, `$geoNear` twin).
- **Centre pages** with live open/closed status from NEA's quarterly cleaning and works closures.
- **Stall pages**: menu with prices, opening hours with "open now", hygiene history, Bayesian
  rating, most-talked-about dishes and reviews with replies nested to any depth.
- **Full-text search** over stall names, dishes and review text (MariaDB `FULLTEXT` + a weighted MongoDB text index).
- **Reviews and ratings**: one rating per member per stall, written to MariaDB and MongoDB in a
  fixed order; a change-stream worker rebuilds the stall's pre-aggregated profile.
- **Pre-orders**: book a collection slot with dishes from the menu; `sp_book_preorder` locks the
  slot row so a seat is never oversold (proven by an 8-thread race test); cancel to release it.
- **Insights**: hygiene vs taste, top stalls (Bayesian), best stall per centre (window functions),
  hourly rainfall rolled up from 76,740 NEA weather readings.
- **Try the demo**: one click signs in as a read-only member, moderator or admin. Changes are kept
  in the browser tab (layered over the server's answers) and the shared data is never touched.
- **Staff pages** (admin; stall owners manage their own slots): stalls, hygiene grades, menus,
  collection slots, dishes, centre closures and a cross-store consistency report that can repair
  orphans; moderators can delete any review.

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        UI["React 19 + TypeScript SPA<br/>(web/, built to web/dist)"]
    end
    subgraph App["Python app (run.py)"]
        API["Flask JSON API /api<br/>app/routes.py, admin.py, reviews.py"]
        W["Change-stream worker<br/>worker/profile_rebuilder.py<br/>+ hourly sweeper"]
    end
    subgraph Data
        SQL[("MariaDB 11.8<br/>16 tables, 10 procedures, 7 views<br/>mv_stall_scores")]
        MDB[("MongoDB 8.0 replica set<br/>reviews, stall_profiles,<br/>weather (time series), centre_geo")]
    end
    ETL["etl/load.py<br/>NEA open data + generated community data"]
    UI -- "fetch /api (session cookie)" --> API
    API -- "PyMySQL, parameterised" --> SQL
    API -- "PyMongo" --> MDB
    MDB -- "change stream on reviews" --> W
    W -- "rebuild stall_profiles" --> MDB
    W -- "reconcile orphans" --> SQL
    ETL --> SQL
    ETL --> MDB
```

A review write goes MariaDB first (the rating row, inside a transaction), then MongoDB (the review
document), then links the two; the worker watches the `reviews` change stream and rebuilds the
stall's profile with a monotonic `source_version` guard, and the hourly sweeper repairs anything a
crash left half-written. [docs/consistency.md](docs/consistency.md) has the full protocol.

## Stack

| Layer | Technology |
|---|---|
| Frontend | React 19 + TypeScript (TSX), Vite, React Router, plain CSS (`web/`) |
| Backend | Python 3.11 + Flask: a JSON API under `/api` that also serves the built React app (`app/`) |
| Relational database | MariaDB 11.8 LTS — centres, stalls, menus, users, ratings, pre-orders |
| Document database | MongoDB 8.0 (single-node replica set) — reviews with nested replies, stall profiles, weather time series, centre GeoJSON |
| Drivers | PyMySQL and PyMongo, parameterised queries only |
| Background worker | change stream that rebuilds stall profiles + hourly consistency sweeper (`worker/`) |
| Tooling | `run.py` launcher, `scripts/localdb.py` local database instances, `scripts/backup.py`, GitHub Actions CI |

Why two databases: MariaDB holds the data with a fixed shape and hard integrity rules (foreign keys,
CHECK constraints, row-locking transactions); MongoDB holds the data whose shape varies or that is
read as one piece (a review with its whole reply thread, a pre-aggregated stall profile, time-series
readings). `docs/design-notes.md` explains every design decision and where it departs from the
original brief.

## Screens

| | |
|---|---|
| ![Home](docs/media/01-home.png) Home: search and near-me | ![Search](docs/media/02-search.png) Full-text search over stalls and reviews |
| ![Centre](docs/media/03-centre.png) Centre with closures and stalls | ![Stall](docs/media/04-stall.png) Stall: grade, rating, menu, hours, hygiene history |
| ![Insights](docs/media/05-insights.png) Insights index | ![Hygiene vs taste](docs/media/06-insights-hygiene.png) Hygiene grade vs rating |
| ![Weather](docs/media/07-insights-weather.png) Hourly rainfall roll-up | ![Slots](docs/media/09-slots.png) Collection slots with seats left |
| ![Pre-order](docs/media/10-preorder.png) Pre-order form | ![My pre-orders](docs/media/11-my-preorders.png) My pre-orders |
| ![Admin](docs/media/12-admin.png) Staff index | ![Admin stalls](docs/media/13-admin-stalls.png) Stall management |
| ![Consistency](docs/media/14-admin-consistency.png) Cross-store consistency report | ![Log in](docs/media/08-login.png) Log in, with the *try the demo* buttons |

Full walkthrough video, signed in with *try the demo*: [docs/media/hawkerhub-demo.mp4](docs/media/hawkerhub-demo.mp4).

NEA has moved its hawker-centre photos, so the photo URLs in its own dataset (and in `data/raw/`)
now return 404; the site hides a photo that fails to load. Google Maps photos still work with a key
(see "Pictures" below).

## Repository layout

```
start.bat, start.sh, start.command  double-click launchers (Windows / Linux / macOS)
Dockerfile, docker-compose.yml       the whole system in containers, on any OS
run.py                      one launcher: setup, start, dev, build, load, test, backup
app/                        Flask JSON API (routes.py public + member, admin.py, reviews.py cross-store writes)
web/                        React + TypeScript frontend (src/pages/*, src/api.ts typed API client)
sql/01_schema.sql           16 tables, constraints, 10 stored procedures, 7 views, every object documented
sql/02_verification.sql     post-build checks, analysis queries and commented-out negative tests
sql/03_app_queries.sql      every SQL statement the API runs, as documented named blocks
mongo/01_collections.js     4 collections with validators, indexes and the time-series collection
mongo/02_pipelines.js       the aggregation pipelines as runnable mongosh (twins of the SQL views)
mongo/schema.py             the collection definitions, applied through PyMongo by the loader
hawkerhub/                  db.py connections, pipelines.py, profiles.py, consistency.py, images.py
etl/fetch_data.py           downloads the NEA datasets and a day of weather readings (data/raw)
etl/load.py                 builds both databases: schema, real NEA data, generated community data
worker/profile_rebuilder.py change-stream rebuilder + hourly reconciliation sweeper
tests/                      constraints, concurrency race, change stream, full API test
bench/bench.py              SQL-vs-NoSQL benchmark harness -> bench/results/latest.md
scripts/localdb.py          downloads, starts and stops the local MariaDB and MongoDB instances
scripts/backup.py           backs up both databases and proves the backup restores
docs/                       API, guides, troubleshooting, design notes, consistency, testing, backup drill; media/ screenshots + video
deploy/deployer.json        hosting manifest (build, start, port, health, env vars)
data/raw/                   NEA source files (Singapore Open Data Licence)
.github/workflows/ci.yml    builds everything and runs every test on each push
```

## Setup (user manual)

### Quick start on any computer (Docker)

The only thing to install is Docker: [Docker Desktop](https://www.docker.com/products/docker-desktop/)
on Windows or macOS (Intel or Apple Silicon), or Docker Engine with the Compose plugin on Linux.
Start Docker, then:

| System | How to start |
|---|---|
| Windows | double-click `start.bat` |
| macOS | double-click `start.command` (or run `./start.sh` in Terminal) |
| Linux | run `./start.sh` |

Each launcher builds the images, starts MariaDB 11.8, MongoDB 8.0 (a one-node replica set) and the
site, waits until the site answers, opens **http://localhost:8000** in the browser, and stops the
containers when you press a key. The first start takes a few minutes (image downloads, the React
build and loading the data, which happens once); later starts take seconds.

**Try the demo:** the log-in page has *try the demo as member / moderator / admin* buttons that sign in
without typing anything. The demo accounts are read-only on the server (every write answers 403
`DEMO_READ_ONLY`), and the app keeps a demo visitor's changes (reviews, favourites, pre-orders, admin
edits) in that browser tab only, so the shared data never changes. A reload, closing the tab or
logging out clears them. To write for real, register an account.

Seed accounts (password for all of them: `hawker123`, also read-only): `demo@hawkerhub.sg` (member),
`moderator@hawkerhub.sg`, `admin@hawkerhub.sg` (staff pages). They work the same with or without Docker.

The same thing by hand, from the project folder:

```bash
docker compose up --build
```

```bash
docker compose down
```

`docker compose down -v` also deletes the data, so the next start loads it fresh. Do this if
pre-ordering shows no slots: about 250 stalls get generated collection slots, dated around the day
the data was loaded, and only the next 3 days are bookable, so reload just before a demo. Use another port with `HH_PORT=9000` (for example `HH_PORT=9000 ./start.sh`). Run every
test and the backup drill inside the containers with `docker compose exec app python run.py test`.

### Without Docker (Windows only)

`start.bat` falls back to this when Docker is not running; `start.bat local` forces it.

#### 1. Prerequisites

- Windows 10/11, **Python 3.11+** and **Node.js 20+** (for building the React frontend).
- Ports 3307, 27018 and 5000 free, and internet for the first setup (database downloads, `npm install`).

`start.bat` checks Python and Node, installs the Python packages, runs the first-time setup if
needed, then starts the site. The steps below are what it does, for running them by hand.

```bash
cd HawkerHub                      # the unzipped source folder (or a clone of the GitHub repo)
pip install -r requirements.txt
```

#### 2. First-time setup

```bash
python run.py setup
```

This does three things:

1. `scripts/localdb.py setup` downloads the official Windows builds of MariaDB 11.8 and MongoDB 8.0
   (plus the MongoDB database tools and mongosh), checks each download against its published
   SHA-256, unpacks them into `.localdb/` and starts both servers on `127.0.0.1` only:
   MariaDB on port 3307 (user `hawkerhub` / `hawkerhub`, binary log on) and MongoDB on port 27018
   (replica set `rs0`). Nothing is installed system-wide and no administrator rights are needed.
2. Builds the React frontend (`npm install` + `npm run build` in `web/`).
3. Builds both databases with `etl/load.py` (about 40 seconds): the schema, 123 real NEA centres
   with their 2026 closures, about 6,700 generated stalls, 51,000 ratings each with a review
   document, and a day of real NEA weather readings.

No `.env` is needed: the defaults in `hawkerhub/db.py` match the local instances. Copy
`.env.example` to `.env` only to change ports or passwords, or to point at other servers (on
Linux or macOS, use any MariaDB 11 server and MongoDB replica set).

Log in with the seed accounts listed in the Docker quick start above.

#### 3. Run

```bash
python run.py          # databases + worker + site on http://127.0.0.1:5000
python run.py dev      # same, plus the Vite dev server with hot reload on http://127.0.0.1:5173
python run.py stop     # stop the local databases
```

The databases run as background programs, not Windows services, so after a restart `python run.py`
starts them again.

### Test, benchmark, back up

```bash
python run.py test                  # all five test scripts + the backup/restore drill
python tests/test_constraints.py    # every integrity rule must reject its bad row
python tests/test_concurrency.py    # 8 threads race sp_book_preorder on a 1-seat slot
python tests/test_change_stream.py  # review insert -> profile rebuilt; sweeper repairs orphans
python tests/test_app.py            # the whole JSON API: pages, reviews, pre-orders, admin
python tests/test_demo.py           # demo accounts: reads work, writes refused with DEMO_READ_ONLY
python run.py backup                # dump both databases to backups/<timestamp>/
python run.py verify                # restore into scratch databases and compare with the live ones
python bench/bench.py               # writes bench/results/latest.md
```

GitHub Actions (`.github/workflows/ci.yml`) runs the frontend build, the database build, the
reference SQL and mongosh files, all five test scripts and the backup drill on every push, using
the official MariaDB 11.8 and MongoDB 8.0 images on the same ports.

With Docker (any system), run the same things inside the containers:

```bash
docker compose exec app python run.py test        # all tests + the backup drill
docker compose exec app python bench/bench.py     # benchmark -> bench/results/latest.md (inside the container)
```

If `./start.sh` says "permission denied" (for example after unzipping on macOS), run `sh start.sh`.

### Running the saved queries by hand

With Docker (any system):

```bash
docker compose exec mariadb mariadb -uhawkerhub -phawkerhub hawkerhub                       # SQL shell
docker compose exec -T mariadb mariadb -uhawkerhub -phawkerhub hawkerhub < sql/02_verification.sql
docker compose exec mongo mongosh hawkerhub                                                  # mongosh
docker compose exec -T mongo mongosh --quiet hawkerhub < mongo/02_pipelines.js
```

Without Docker (Windows, local databases):

```powershell
.localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub -phawkerhub hawkerhub          # SQL shell
Get-Content sql\02_verification.sql | .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub -phawkerhub hawkerhub
.localdb\mongosh\bin\mongosh "mongodb://127.0.0.1:27018/hawkerhub?directConnection=true"   # mongosh
.localdb\mongosh\bin\mongosh "mongodb://127.0.0.1:27018/hawkerhub?directConnection=true" mongo\02_pipelines.js
```

### Pictures (optional)

Stalls and centres are pictured with the NEA photo of their hawker centre. For Google Maps photos
instead, put a `GOOGLE_MAPS_API_KEY` (Places API (New)) in `.env`, then run
`python -m hawkerhub.images fetch` and `python -m hawkerhub.images apply`.

## Deploying

`deploy/deployer.json` describes the app for a host: type `python`, build
`pip install -r requirements.txt && cd web && npm ci && npm run build`, start `python run.py`, port
from `PORT` (default 5000), health check `GET /api/meta`. It needs a **MariaDB 11** server
(`HH_SQL_HOST`, `HH_SQL_PORT`, `HH_SQL_USER`, `HH_SQL_PASSWORD`) and a **MongoDB replica set**
(`HH_MONGO_URI`, e.g. an Atlas `mongodb+srv://` URI; change streams need a replica set), plus a
long random `HH_SECRET_KEY`. On first start against empty databases `run.py` loads the demo data
by itself (about 90 s), then starts the worker and the site. No AI or paid API keys are involved.

## Docs

| Document | What is in it |
|---|---|
| [docs/api.md](docs/api.md) | Every JSON endpoint: method, path, body, response, errors |
| [docs/guides.md](docs/guides.md) | Tutorials and how-to guides: first run, booking flow, adding a query, reloading data, staff tasks |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Troubleshooting and FAQ |
| [docs/design-notes.md](docs/design-notes.md) | Every design decision and where it departs from the brief |
| [docs/consistency.md](docs/consistency.md) | Cross-store write order, failure cases, sweeper |
| [docs/testing.md](docs/testing.md) | What each test proves and how to run it |
| [docs/backup-restore-drill.md](docs/backup-restore-drill.md) | Backup, verified restore, point-in-time recovery |
| `sql/03_app_queries.sql`, `mongo/02_pipelines.js` | Every query the app runs, runnable by hand |

## What to look at (rubric map)

**Relational (MariaDB)** — `sql/01_schema.sql`, `sql/03_app_queries.sql`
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
- Spatial (`POINT` + `SPATIAL INDEX` + `ST_Distance_Sphere`; the distance function itself can't use the index,
  see the benchmark), `FULLTEXT`, `JSON`.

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

**Security** — bcrypt-only password `CHECK`, parameterised queries only, React escaping of all
user text, HttpOnly SameSite session cookie, databases bound to `127.0.0.1`, a database user with
rights on its own database only.

## Data sources

- NEA, *Dates of Hawker Centres Closure*, data.gov.sg,
  https://data.gov.sg/datasets/d_bda4baa634dd1cc7a6c7cad5f19e2d68/view (downloaded Sep 2026).
- NEA, *Hawker Centres (GEOJSON)*, data.gov.sg,
  https://data.gov.sg/datasets/d_4a086da0a5553be1d89383cd90d07ecd/view (downloaded Sep 2026).
- NEA real-time weather APIs (rainfall, air temperature, relative humidity), data.gov.sg,
  https://api-open.data.gov.sg/v2/real-time/api (readings for 21 Sep 2026).
- `etl/fetch_data.py` downloads all of them again.
- All under the Singapore Open Data Licence. Stalls, users, reviews and orders are generated
  (see `docs/design-notes.md` §4).
