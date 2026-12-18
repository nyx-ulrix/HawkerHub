"""HawkerHub launcher.

    python run.py setup            first time: local MariaDB + MongoDB, frontend build, load the data
    python run.py                  start: databases, change-stream worker, site on http://127.0.0.1:5000
    python run.py dev              same, plus the Vite dev server on http://127.0.0.1:5173
    python run.py build            build the React frontend (web/ -> web/dist)
    python run.py load [--scale N] rebuild both databases from sql/, mongo/ and data/raw (drops everything)
    python run.py test             every test script plus the backup/restore drill
    python run.py backup | verify  back up both databases / prove the newest backup restores
    python run.py stop             stop the local databases

Needs Python 3.11+ and Node.js 20+. Off Windows, point HH_* in .env at MariaDB 11 and a MongoDB replica set.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
PY = sys.executable          # same Python for child scripts, so they see the same packages


def sh(*argv: str | Path, cwd: Path = ROOT) -> None:
    """Run a command, exit if it fails."""
    done = subprocess.run([str(a) for a in argv], cwd=cwd)
    if done.returncode != 0:
        sys.exit(done.returncode)


def npm(*args: str) -> None:
    """Run npm inside web/."""
    exe = shutil.which("npm")
    if not exe:
        sys.exit("npm not found: install Node.js 20+ from https://nodejs.org to build the frontend")
    sh(exe, *args, cwd=WEB)


def databases_up() -> None:
    """Start the local databases if localdb.py installed them; otherwise use the servers in .env."""
    if os.name == "nt" and (ROOT / ".localdb" / "mariadb").exists():
        sh(PY, "scripts/localdb.py", "start")


def data_loaded() -> bool:
    """True if the stall table has rows, so start does not reload (and wipe) the data."""
    sys.path.insert(0, str(ROOT))
    from hawkerhub.db import sql_conn

    try:
        with sql_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM stall")
            return cur.fetchone()["n"] > 0
    except Exception:           # no tables or no server yet
        return False


def build() -> None:
    """Install the frontend packages if needed and build web/dist."""
    if not (WEB / "node_modules").exists():
        npm("install")
    npm("run", "build")


# Start order matters: the databases must be up before the data check, the
# data must exist before the worker opens its change stream, and the worker
# runs beside Flask so stall profiles stay in step even with writes that
# did not come through the API.
def serve(dev: bool) -> None:
    """Databases, data, frontend, worker, then Flask in the foreground; helpers stop on exit."""
    databases_up()
    if not data_loaded():
        sh(PY, "etl/load.py")
    if not dev and not (WEB / "dist" / "index.html").exists():
        build()
    children = [subprocess.Popen([PY, "worker/profile_rebuilder.py"], cwd=ROOT)]
    if dev:
        if not (WEB / "node_modules").exists():
            npm("install")
        children.append(subprocess.Popen([shutil.which("npm"), "run", "dev"], cwd=WEB))
        print("frontend with hot reload: http://127.0.0.1:5173  (API on :5000)")
    else:
        print(f"HawkerHub: {os.environ.get('HH_URL', 'http://127.0.0.1:5000')}  (Ctrl+C to stop)")
    host = os.environ.get("HH_HOST", "127.0.0.1")  # 0.0.0.0 inside Docker, so the host can reach it
    try:
        subprocess.run([PY, "-m", "flask", "--app", "app", "run", "--host", host, "--port", os.environ.get("PORT", "5000")]
                       + (["--debug"] if dev else []), cwd=ROOT)
    except KeyboardInterrupt:
        pass
    finally:                    # always stop the worker (and Vite)
        for child in children:
            child.terminate()


# The order goes from the database outwards: raw constraints, then the
# locking race, then the worker, then the whole API, and last the backup
# drill. A failure in a lower layer stops the run before it confuses the
# higher-level tests.
def test() -> None:
    """Every test script, then a backup and restore check; stops at the first failure."""
    for script in ("tests/test_constraints.py", "tests/test_concurrency.py", "tests/test_change_stream.py",
                   "tests/test_app.py", "tests/test_demo.py"):
        print(f"--- {script}")
        sh(PY, script)
    print("--- backup and restore drill")
    sh(PY, "scripts/backup.py", "backup")
    sh(PY, "scripts/backup.py", "verify")


def main() -> int:
    """Dispatch the command (setup, start, dev, load, test, ...)."""
    cmd, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("start", [])
    if cmd == "setup":
        if os.name == "nt":
            sh(PY, "scripts/localdb.py", "setup")
        build()
        if not data_loaded():
            sh(PY, "etl/load.py", *rest)
        print("setup done: start with `python run.py`")
    elif cmd in ("start", "dev"):
        serve(dev=cmd == "dev")
    elif cmd == "build":
        build()
    elif cmd == "load":
        databases_up()
        sh(PY, "etl/load.py", *rest)
    elif cmd == "test":
        databases_up()
        test()
    elif cmd in ("backup", "verify"):
        sh(PY, "scripts/backup.py", cmd, *rest)
    elif cmd == "stop":
        sh(PY, "scripts/localdb.py", "stop")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
