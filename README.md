# HawkerHub

**Find, review and pre-order from stalls in Singapore's hawker centres, on two databases kept in step.**

[Live demo](https://hawkerhub.liewjiaen.com) · [Implementation](docs/implementation.md) · [Architecture](docs/architecture.md) · [Decisions](docs/decisions.md) · [API reference](docs/api.md) · [Consistency protocol](docs/consistency.md) · [Guides](docs/guides.md) · [Rubric map](#what-to-look-at-rubric-map)

[![Build and test](https://github.com/nyx-ulrix/HawkerHub/actions/workflows/ci.yml/badge.svg)](https://github.com/nyx-ulrix/HawkerHub/actions/workflows/ci.yml)
![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-JSON_API-000000?logo=flask)
![React 19](https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white)
![TypeScript](https://img.shields.io/badge/TypeScript-strict-3178C6?logo=typescript&logoColor=white)
![MariaDB 11.8](https://img.shields.io/badge/MariaDB-11.8-003545?logo=mariadb&logoColor=white)
![MongoDB 8.0](https://img.shields.io/badge/MongoDB-8.0-47A248?logo=mongodb&logoColor=white)

Official data says where hawker centres are and when they close. It doesn't say which stall to choose. HawkerHub joins open data from the National Environment Agency (NEA) with community ratings, threaded reviews and pre-orders. MariaDB holds the facts with strict rules, such as one vote per person and no oversold slots. MongoDB holds what is read whole, such as a review with its replies. A written protocol and a background worker keep the two in step.

![HawkerHub demo](docs/media/hawkerhub-demo.gif)

[Watch the full walkthrough](docs/media/hawkerhub-demo.mp4)

Built for **INF2003 Database Systems**. Centres, closures and weather are real. Stalls, grades, users, ratings and orders are generated from a fixed seed.

## Contents

[Features](#features) · [Screens](#screens) · [Skills demonstrated](#skills-demonstrated) · [System diagram](#system-diagram) · [Data flow](#data-flow) · [Results](#results) · [Engineering trade-offs](#engineering-trade-offs) · [Tech stack](#tech-stack) · [Quickstart](#quickstart) · [Configuration](#configuration) · [Testing](#testing) · [Deployment](#deployment) · [Rubric map](#what-to-look-at-rubric-map) · [Project structure](#project-structure) · [Documentation](#documentation) · [Data sources](#data-sources)

## Features

| Feature | What it does |
| --- | --- |
| **Find a stall** | Filters about 6,700 stalls in 123 centres by name, dish, cuisine, hygiene grade and "centre open today", with sorting |
| **Near me** | Takes an address, MRT station, postal code or browser location and ranks stalls by distance within 0.5 to 5 km |
| **Centre pages** | Shows whether the centre is open today, using NEA's cleaning and works closures, with its stalls ranked |
| **Stall pages** | Menu, "open now", hygiene history, a Bayesian rating, most-mentioned dishes and reviews |
| **Full-text search** | Searches stall names and dishes in MariaDB, and review text in MongoDB |
| **Reviews** | One rating per member per stall, with edit history and replies nested to any depth |
| **Pre-orders** | Books dishes into a collection slot. A row lock stops the last seat being sold twice. |
| **Insights** | Hygiene against taste, top stalls, best stall in each centre, and hourly rainfall from 76,740 readings |
| **Staff pages** | Stalls, grades, menus, slots, dishes, closures, and a report that finds and repairs mismatches between the databases |
| **Try the demo** | One click signs in as a member, moderator or admin. The server refuses every write, and changes stay in your browser tab. |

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

NEA has moved its photos since the dataset was published, so the original photo links no longer work and the site hides them. Google Maps photos are [an option](docs/guides.md#how-to-google-maps-photos-instead-of-nea-photos).

## Skills demonstrated

- **Relational design:** 16 tables, composite foreign keys that enforce business rules, and 33 `CHECK` constraints ([sql/01_schema.sql](sql/01_schema.sql)).
- **Advanced SQL:** ten stored procedures and seven views with window functions, recursive queries, medians and full-text search.
- **Concurrency control:** pessimistic row locking, proven by eight clients racing for one seat ([test_concurrency.py](tests/test_concurrency.py)).
- **Document modelling:** validators, partial unique, text and geospatial indexes, and a time-series collection ([mongo/schema.py](mongo/schema.py)).
- **Distributed consistency:** ordered writes, a repair job, and versioned rebuilds from a change stream ([reviews.py](app/reviews.py), [profile_rebuilder.py](worker/profile_rebuilder.py)).
- **Performance work:** 14 timed query variants with query plans ([bench/results/latest.md](bench/results/latest.md)).
- **Back end:** a Flask API with role checks, bcrypt passwords and readable errors made from constraint names ([app/](app)).
- **Front end:** React 19 and TypeScript, with an in-tab layer for demo changes ([web/src/demo.ts](web/src/demo.ts)).
- **Data engineering:** a repeatable loader for NEA open data and seeded generated data ([etl/](etl)).
- **Operations:** Docker Compose, CI that runs every test, and a backup that is restored and compared ([ci.yml](.github/workflows/ci.yml), [backup.py](scripts/backup.py)).

## System diagram

```mermaid
flowchart LR
    subgraph Browser
        UI["React 19 app<br/>web/"]
    end
    subgraph App["Python processes, started by run.py"]
        API["Flask JSON API<br/>app/"]
        W["Change-stream worker<br/>and hourly sweeper<br/>worker/"]
    end
    subgraph Data
        SQL[("MariaDB 11.8<br/>16 tables, 10 procedures, 7 views")]
        MDB[("MongoDB 8.0 replica set<br/>reviews, stall_profiles,<br/>weather_readings, centre_geo")]
    end
    ETL["etl/load.py<br/>NEA open data and generated data"]
    UI -- "fetch /api, session cookie" --> API
    API -- "PyMySQL" --> SQL
    API -- "PyMongo" --> MDB
    MDB -- "change stream on reviews" --> W
    SQL -- "stall facts" --> W
    W -- "rebuild stall_profiles" --> MDB
    W -- "repair mismatches" --> SQL
    ETL --> SQL
    ETL --> MDB
```

## Data flow

1. **Load.** `etl/load.py` builds both databases from the schema files, the NEA datasets and seeded random data.
2. **Read.** Lists and rankings come from SQL views. A stall page combines SQL facts with its MongoDB profile and reviews.
3. **Review.** The API picks a document ID, commits the rating in MariaDB, then writes the review in MongoDB. It then rebuilds that stall's profile.
4. **Catch up.** The worker follows the change stream and rebuilds any profile the API missed. A version number stops an old rebuild replacing a newer one.
5. **Repair.** Every hour a sweep finds ratings without a document, and documents without a rating, and fixes both.

[Architecture](docs/architecture.md) · [Consistency protocol](docs/consistency.md)

## Results

Median of 30 runs on one PC, with 6,681 stalls and 51,408 ratings:

| Question | Live query | Prepared in advance |
| --- | --- | --- |
| Top 20 stalls | 41.5 ms (SQL view) | 0.18 ms (summary table), 0.31 ms (MongoDB profiles) |
| Everything on a stall page | 24.0 ms (four SQL queries) | 0.22 ms (one document) |

Eight clients racing for one seat gave one booking and seven "Slot is full" messages. The same race without the lock left seven orders that had no seat. [All results](docs/implementation.md#measured-results)

The hygiene insight does show better-graded stalls rating higher, but the generator puts that effect in. It proves that the queries recover a known effect, and says nothing about real stalls.

## Engineering trade-offs

| Choice | Benefit | Cost |
| --- | --- | --- |
| [Two databases](docs/decisions.md#adr-1-split-the-data-between-mariadb-and-mongodb) | Strict rules where they matter, and whole-document reads where they help | No transaction covers both, so consistency needs its own design |
| [Ordered writes and a sweeper](docs/decisions.md#adr-2-use-ordered-writes-and-a-sweeper-instead-of-two-phase-commit) | A normal failure leaves one harmless, repairable state | A mismatch can last until the next sweep |
| [Lock the slot row](docs/decisions.md#adr-3-lock-the-slot-row-when-booking) | A seat can't be sold twice, and no order is left without one | Bookings for one slot wait in line |
| [Prepared stall profiles](docs/decisions.md#adr-4-keep-a-prepared-profile-for-each-stall) | One lookup instead of four queries | Every review triggers a rebuild |
| [Procedures only, no triggers](docs/decisions.md#adr-5-use-stored-procedures-and-no-triggers) | The database user needs no administrator rights | Direct table edits skip the procedures' checks |
| [Read-only demo accounts](docs/decisions.md#adr-7-make-demo-accounts-read-only-on-the-server) | Anyone can try staff pages safely | Demo changes vanish on reload |

## Tech stack

| Layer | Technology |
| --- | --- |
| Front end | React 19, TypeScript, Vite, React Router, plain CSS |
| Back end | Python 3.11, Flask, PyMySQL, PyMongo, bcrypt |
| Relational data | MariaDB 11.8 LTS |
| Documents | MongoDB 8.0, one-node replica set |
| Background work | A Python worker on a MongoDB change stream |
| Tooling | Docker Compose, GitHub Actions, `run.py`, `scripts/localdb.py` |

## Quickstart

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/), or Docker Engine with the Compose plugin.

```bash
git clone https://github.com/nyx-ulrix/HawkerHub.git
cd HawkerHub
docker compose up --build
```

Open **http://localhost:8000**. The first start downloads images, builds the site and loads the data, which takes a few minutes. Then choose **try the demo** on the log-in page.

You can also double-click `start.bat` (Windows) or `start.command` (macOS), or run `./start.sh` (Linux). To run without Docker on Windows, see [development](docs/development.md#run-without-docker-windows).

| Task | Command |
| --- | --- |
| Stop | `docker compose down` |
| Stop and delete the data | `docker compose down -v` |
| Use another port | `HH_PORT=9000 docker compose up --build` |

Slots are generated around the load date and only the next three days can be booked. If pre-ordering shows no slots, delete the data and start again.

## Configuration

Nothing is required for a local run. To change a setting, copy [.env.example](.env.example) to `.env`.

| Variable | Purpose | Default |
| --- | --- | --- |
| `HH_SQL_HOST`, `HH_SQL_PORT` | MariaDB address | `127.0.0.1`, `3307` |
| `HH_SQL_USER`, `HH_SQL_PASSWORD`, `HH_SQL_DATABASE` | MariaDB account and database | Local development values |
| `HH_MONGO_URI`, `HH_MONGO_DATABASE` | MongoDB connection. It must be a replica set. | Local instance, `hawkerhub` |
| `HH_SECRET_KEY` | Signs session cookies | Random on each start |
| `PORT`, `HH_HOST` | Address the site listens on | `5000`, `127.0.0.1` |
| `HH_PORT` | Port published by Docker Compose | `8000` |
| `GOOGLE_MAPS_API_KEY` | Optional photos | Empty |

The default database passwords are for local use only. Set your own, and a long random `HH_SECRET_KEY`, anywhere else.

## Testing

```bash
docker compose exec app python run.py test
```

This runs five test scripts and then a backup, restore and compare drill. CI does the same on every push. [What each test proves](docs/testing.md)

## Deployment

There are two ways to host it: point the app at your own MariaDB and MongoDB servers, or build [one container](deploy/all-in-one.Dockerfile) that holds the databases and the app. Steps are in [development](docs/development.md#deploy). `flask run` serves the site, so add a production web server before real use.

## What to look at (rubric map)

**Relational (MariaDB):** [sql/01_schema.sql](sql/01_schema.sql), [sql/03_app_queries.sql](sql/03_app_queries.sql)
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

**NoSQL (MongoDB):** [mongo/](mongo), [hawkerhub/pipelines.py](hawkerhub/pipelines.py), [worker/](worker)
- JSON-schema validators, partial unique index, weighted text index, `2dsphere`, time-series
  collection, replies nested to arbitrary depth.
- Aggregation pipelines: Bayesian score with `$setWindowFields` (twin of the SQL view),
  `$geoNear`, `$text`, `$dateTrunc` roll-up of 76k weather readings (`mongo/02_pipelines.js`).
- Change stream -> `stall_profiles` rebuild with a monotonic `source_version` guard.

**Cross-store:** [docs/consistency.md](docs/consistency.md): write-order protocol, failure predicates, hourly sweeper.

**Performance:** [bench/results/latest.md](bench/results/latest.md): live view vs materialised table vs live aggregation
vs pre-aggregated document; geo, text, analytics and write throughput, with `EXPLAIN` output.

**Reliability:** [docs/backup-restore-drill.md](docs/backup-restore-drill.md): `scripts/backup.py` with an empty-dump guard, a
verified restore drill (run in CI on every push), binlog-based point-in-time recovery.

**Security:** a password `CHECK` that accepts only bcrypt or argon2 hashes, parameterised queries only, React escaping of all
user text, HttpOnly SameSite session cookie, local databases bound to `127.0.0.1`, a database user with
rights on its own database only.

## Project structure

```text
run.py                 one launcher: setup, start, dev, build, load, test, backup
app/                   Flask API: routes.py, admin.py, reviews.py, queries.py
hawkerhub/             database connections, pipelines, profiles, consistency, images
worker/                change-stream worker and hourly sweeper
sql/01_schema.sql      tables, constraints, procedures and views
sql/02_verification.sql  checks and analysis queries to run by hand
sql/03_app_queries.sql   every SQL statement the API runs, as named blocks
mongo/                 collections and pipelines, for mongosh and for the loader
etl/                   download and load the data
web/                   React front end
tests/                 five test scripts
bench/                 benchmark and its latest results
scripts/               local databases for Windows, backup and restore
deploy/                hosting manifest and single-container image
data/raw/              NEA source files
docs/                  documentation, screenshots and video
```

## Documentation

| Document | Contents |
| --- | --- |
| [implementation.md](docs/implementation.md) | Database design, procedures, queries, worker, API and results in detail |
| [architecture.md](docs/architecture.md) | Processes, modules, request flows, security and failure handling |
| [decisions.md](docs/decisions.md) | The main design decisions and what each one costs |
| [design-notes.md](docs/design-notes.md) | Every departure from the original brief |
| [consistency.md](docs/consistency.md) | Write order, failure cases, sweeper and version guard |
| [api.md](docs/api.md) | Every endpoint |
| [guides.md](docs/guides.md) | Tutorials and staff how-to guides |
| [development.md](docs/development.md) | Local set-up, saved queries and deployment |
| [testing.md](docs/testing.md) | What each test and benchmark proves |
| [backup-restore-drill.md](docs/backup-restore-drill.md) | Backup, verified restore and recovery |
| [troubleshooting.md](docs/troubleshooting.md) | Common problems and FAQ |

## Data sources

- NEA, *Dates of Hawker Centres Closure*, data.gov.sg,
  https://data.gov.sg/datasets/d_bda4baa634dd1cc7a6c7cad5f19e2d68/view (downloaded Sep 2026).
- NEA, *Hawker Centres (GEOJSON)*, data.gov.sg,
  https://data.gov.sg/datasets/d_4a086da0a5553be1d89383cd90d07ecd/view (downloaded Sep 2026).
- NEA real-time weather APIs (rainfall, air temperature, relative humidity), data.gov.sg,
  https://api-open.data.gov.sg/v2/real-time/api (readings for 21 Sep 2026).
- `etl/fetch_data.py` downloads all of them again.
- All are used under the Singapore Open Data Licence. Stalls, users, reviews and orders are generated
  ([design notes, section 4](docs/design-notes.md#4-data)).
