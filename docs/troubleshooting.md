# Troubleshooting and FAQ

## Starting up

**`start.bat` falls back to "local" mode / says Docker is not running.**
Start Docker Desktop and wait until it says it is running, then try again. `start.bat local` forces
the non-Docker path on purpose.

**`./start.sh: permission denied` (often after unzipping on macOS).**
Run `sh start.sh`, or `chmod +x start.sh start.command` once.

**Port 8000 (Docker) or 5000 (local) is already in use.**
Docker: `HH_PORT=9000 docker compose up --build` (PowerShell: `$env:HH_PORT=9000; docker compose up --build`).
Local: stop whatever holds port 5000, or set `PORT` before `python run.py`. On macOS, port 5000 is
AirPlay Receiver, which is why Docker uses 8000.

**"error 2003: Can't connect to MySQL server" or a 503 "database is not running".**
Locally, `python run.py` starts both databases itself; if you started Flask on its own, run
`python scripts/localdb.py start` first. `python scripts/localdb.py status` shows both servers, and
their logs are in `.localdb/logs/`. With your own servers, check the `HH_SQL_*` values in `.env`.

**MongoDB: "not primary", "replica set", or the worker exits right away.**
Change streams need a replica set. The local instance and the Docker image are one-node replica
sets (`rs0`). For your own server, start `mongod --replSet rs0`, run `rs.initiate()` once, and
keep `directConnection=true` in `HH_MONGO_URI` for a single node. Atlas URIs work as they are.

**The first start takes minutes.**
Docker pulls images, builds the React app and loads the data once, which takes a minute or two.
Later starts take seconds because the data lives in the named volumes.

## Using the site

**Pre-ordering shows no slots.**
Collection slots are generated around the time the data was loaded and only the next 3 days are
bookable. Reload: `python run.py load`, or `docker compose down -v` and start again.

**There are no photos.**
NEA has moved its hawker-centre photos, so the URLs in its dataset return 404 and the site hides
them. See "Google Maps photos" in [guides.md](guides.md) to use Places photos instead.

**I was logged out after reloading the data.**
Expected: the reload recreates the accounts, so a session cookie for an old account is dropped.
Log in again, or use *try the demo*.

**My demo changes disappeared.**
Expected: demo accounts are read-only on the server, and their changes live only in that browser tab.
A reload, a new tab or logging out clears them. Register an account to keep changes.

**A write answers 403 `DEMO_READ_ONLY`.**
The session belongs to a demo account (or the seed password was used). Log out and register, or use
an account of your own.

**Everyone is logged out after a restart.**
Set `HH_SECRET_KEY` to a fixed long random string; without it a new key is made on each start.

**A stall's rating did not change after my review.**
The API rebuilds the stall's profile straight after a review, and the worker catches anything it missed.
Make sure the worker is running (`python run.py` starts it; its log says `change stream open on reviews`). The *Top stalls* leaderboard is a snapshot and changes
only when an admin refreshes it.

## Tests

**`test_app.py` fails on the pre-order check.**
The generated slots have expired; reload the data (above) and run it again.

**`test_concurrency.py` is slow or fails with a timeout.**
It opens eight connections at once; make sure nothing else holds locks on `collection_slot` (for
example an open `mariadb` shell inside a transaction).

**How do I run only one test?**
`python tests/test_constraints.py` (or any other file in `tests/`); `python run.py test` runs all five
plus the backup drill. [testing.md](testing.md) says what each one proves.

## FAQ

**Why two databases?**
MariaDB holds the data with a fixed shape and hard rules (foreign keys, CHECKs, row-locking
transactions); MongoDB holds data whose shape varies or that is read whole (a review with its reply
thread, a pre-aggregated stall profile, time-series readings). [design-notes.md](design-notes.md)
explains each choice.

**Are the ratings real?**
No. Centres, closures and weather are real NEA open data; stalls, grades, users, reviews and orders
are generated with a fixed seed and a built-in grade effect, so the hygiene-vs-taste insight shows
the queries recovering a known effect, not a finding about real stalls.

**Why no triggers or stored functions?**
With the binary log on, MariaDB refuses to create them for a user without SUPER (error 1419), and the
app's database user deliberately has rights on its own database only. Stored procedures do the job.

**Does it need any paid or AI API keys?**
No. `GOOGLE_MAPS_API_KEY` is optional and only used for photos.
