# Development

Running from source, working on the code and hosting it. For the quickest start, use [Docker](../README.md#quickstart).

## Run without Docker (Windows)

You need Windows 10 or 11, **Python 3.11 or newer** and **Node.js 20 or newer**. Ports 3307, 27018 and 5000 must be free.

```powershell
pip install -r requirements.txt
python run.py setup
python run.py
```

Then open http://127.0.0.1:5000. `start.bat local` does all of this for you.

`setup` does three things:

1. Downloads the official Windows builds of MariaDB 11.8, MongoDB 8.0 and their tools, checks each file's SHA-256, and unpacks them into `.localdb/`. Both servers listen only on `127.0.0.1`. Nothing is installed system-wide.
2. Builds the front end.
3. Creates both databases and loads the data.

On macOS or Linux, use Docker, or point `.env` at your own MariaDB 11 server and MongoDB replica set and run the same commands.

## Everyday commands

| Task | Command |
| --- | --- |
| Start the databases, worker and site | `python run.py` |
| Start with hot reload on port 5173 | `python run.py dev` |
| Rebuild the front end | `python run.py build` |
| Check front-end types | `npm --prefix web run typecheck` |
| Reload the data (deletes everything) | `python run.py load` |
| Load a smaller data set | `python run.py load --scale 0.25` |
| Run every test and the backup drill | `python run.py test` |
| Run the benchmark | `python bench/bench.py` |
| Back up, then prove the backup | `python run.py backup`, `python run.py verify` |
| Stop the local databases | `python run.py stop` |

The local databases keep running after the site stops. After restarting the PC, `python run.py` starts them again.

With Docker, put `docker compose exec app` in front, for example `docker compose exec app python run.py test`.

## Accounts

The log-in page has **try the demo** buttons for a member, a moderator and an admin. These accounts are read-only. They share a public demo password, set as `DEMO_PASSWORD` in [etl/load.py](../etl/load.py).

To test real writes, register an account. To make it an admin:

```sql
UPDATE app_user SET role = 'admin' WHERE email = 'you@example.com';
```

## Run the saved queries by hand

With Docker:

```bash
# SQL shell
docker compose exec mariadb sh -c 'mariadb -u"$MARIADB_USER" -p"$MARIADB_PASSWORD" "$MARIADB_DATABASE"'
# checks and analysis queries
docker compose exec -T mariadb sh -c 'mariadb -u"$MARIADB_USER" -p"$MARIADB_PASSWORD" "$MARIADB_DATABASE"' < sql/02_verification.sql
# MongoDB shell, then the pipelines
docker compose exec mongo mongosh hawkerhub
docker compose exec -T mongo mongosh --quiet hawkerhub < mongo/02_pipelines.js
```

With the local Windows databases:

```powershell
$env:MYSQL_PWD = "<HH_SQL_PASSWORD from .env.example>"
.localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub hawkerhub
Get-Content sql\02_verification.sql | .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub hawkerhub
.localdb\mongosh\bin\mongosh "mongodb://127.0.0.1:27018/hawkerhub?directConnection=true" mongo\02_pipelines.js
```

## Where to make a change

| Change | Files |
| --- | --- |
| Table, constraint, procedure or view | `sql/01_schema.sql`, then reload |
| Query used by the API | `sql/03_app_queries.sql` ([how to add one](guides.md#how-to-add-a-query-the-app-runs)) |
| MongoDB collection | `mongo/schema.py` **and** `mongo/01_collections.js` |
| Pipeline | `hawkerhub/pipelines.py` **and** `mongo/02_pipelines.js` |
| Endpoint | `app/routes.py` or `app/admin.py`, `web/src/api.ts`, `web/src/types.ts`, [api.md](api.md) |
| Any new write | `web/src/demo.ts` as well, so demo visitors can use it |
| New constraint | `RULES` in `app/__init__.py`, so people see a readable message |

There are no migrations. A schema change means reloading, which drops the data.

## Deploy

### On your own database servers

[deploy/deployer.json](../deploy/deployer.json) lists the build and start commands, the health check and the variables:

- **Build:** `pip install -r requirements.txt && cd web && npm ci && npm run build`
- **Start:** `python run.py`. It listens on `PORT`, default 5000.
- **Health check:** `GET /api/meta`
- **Needs:** a MariaDB 11 server and a MongoDB replica set. A single MongoDB server without a replica set won't work, because change streams need one.

### In one container

[deploy/all-in-one.Dockerfile](../deploy/all-in-one.Dockerfile) holds MariaDB, MongoDB, the worker and the site. The databases listen only inside the container and use small caches. Set `HH_SQL_PASSWORD` and `HH_SECRET_KEY`, and mount storage at `/data` if the data should survive a new container.

### Before going public

- Set your own database passwords and a long random `HH_SECRET_KEY`.
- Put HTTPS and rate limiting in front of the site.
- Replace `flask run`, which is a development server, with a production one.

On its first start with empty databases, the app loads the demo data by itself. In the single container, a holding page answers until that finishes.

## Continuous integration

[ci.yml](../.github/workflows/ci.yml) runs two jobs on every push and pull request:

1. **build:** front-end build, database build, reference SQL and MongoDB scripts, all five test scripts and the backup drill.
2. **docker:** builds the Compose stack, waits for the site, and runs the same tests inside it.
