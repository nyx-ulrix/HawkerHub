"""HawkerHub launcher: one Python entry point for setting up, running and testing everything.

    python run.py setup            first time: local MariaDB + MongoDB, frontend build, load the data
    python run.py                  start: databases, change-stream worker, site on http://127.0.0.1:5000
    python run.py dev              same, plus the Vite dev server with hot reload on http://127.0.0.1:5173
    python run.py build            build the React frontend (web/ -> web/dist)
    python run.py load [--scale N] rebuild both databases from sql/, mongo/ and data/raw (drops everything)
    python run.py test             every test script plus the backup/restore drill
    python run.py backup | verify  back up both databases / prove the newest backup restores
    python run.py stop             stop the local databases

Prerequisites: Python 3.11+ (`pip install -r requirements.txt`) and Node.js 20+ for the frontend build.
The databases are local instances in .localdb/ managed by scripts/localdb.py (Windows). Elsewhere, point
HH_* in .env at a MariaDB 11 server and a MongoDB replica set and the rest works the same.

Each command just runs the right helper script (scripts/localdb.py, etl/load.py, the worker, Flask,
npm) in the right order, so a new user needs to remember only this one file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
PY = sys.executable          # the same Python that runs this launcher, so child scripts see the same packages


def sh(*argv: str | Path, cwd: Path = ROOT) -> None:
    """Run a command, stop the launcher if it fails."""
    done = subprocess.run([str(a) for a in argv], cwd=cwd)
    if done.returncode != 0:
        sys.exit(done.returncode)


def npm(*args: str) -> None:
    """Run an npm command inside web/ (the React frontend), with a clear message if Node.js is missing."""
    exe = shutil.which("npm")
    if not exe:
        sys.exit("npm not found: install Node.js 20+ from https://nodejs.org to build the frontend")
    sh(exe, *args, cwd=WEB)


def local_databases() -> bool:
    """True when this is Windows and scripts/localdb.py has installed the databases into .localdb/."""
    return os.name == "nt" and (ROOT / ".localdb" / "mariadb").exists()


def databases_up() -> None:
    """Start the local databases if we manage them; otherwise assume HH_* in .env points at running servers."""
    if local_databases():
        sh(PY, "scripts/localdb.py", "start")


def data_loaded() -> bool:
    """True if the stall table already has rows, so we do not reload (and wipe) the data on every start."""
    sys.path.insert(0, str(ROOT))
    from hawkerhub.db import sql_conn

    try:
        with sql_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM stall")
            return cur.fetchone()["n"] > 0
    except Exception:           # no tables yet (or no server): treat as not loaded
        return False


def build() -> None:
    """Install the frontend packages on first use, then build the React app into web/dist."""
    if not (WEB / "node_modules").exists():
        npm("install")
    npm("run", "build")


def serve(dev: bool) -> None:
    """Start everything needed for the site and stop the helper processes again on Ctrl+C.

    Order: databases, data (loaded once if missing), frontend build, the change-stream worker
    (keeps MongoDB stall_profiles up to date), then the Flask API in the foreground.
    With dev=True the Vite dev server also runs, so frontend edits show up without a rebuild.
    """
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
        print("HawkerHub: http://127.0.0.1:5000  (Ctrl+C to stop)")
    try:
        subprocess.run([PY, "-m", "flask", "--app", "app", "run", "--port", "5000"] + (["--debug"] if dev else []), cwd=ROOT)
    except KeyboardInterrupt:
        pass
    finally:                    # always stop the worker (and Vite), even when Flask exits with an error
        for child in children:
            child.terminate()


def test() -> None:
    """Run every test script, then a real backup followed by a restore check. Stops at the first failure."""
    for script in ("tests/test_constraints.py", "tests/test_concurrency.py", "tests/test_change_stream.py",
                   "tests/test_app.py"):
        print(f"--- {script}")
        sh(PY, script)
    print("--- backup and restore drill")
    sh(PY, "scripts/backup.py", "backup")
    sh(PY, "scripts/backup.py", "verify")


def main() -> int:
    """Read the command from the command line and dispatch it. Returns the process exit code."""
    cmd, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("start", [])
    if cmd == "setup":
        if os.name == "nt":
            sh(PY, "scripts/localdb.py", "setup")
        build()
        if not data_loaded():
            sh(PY, "etl/load.py", *rest)
        print("setup done: start with `python run.py`")
    elif cmd == "start":
        serve(dev=False)
    elif cmd == "dev":
        serve(dev=True)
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
