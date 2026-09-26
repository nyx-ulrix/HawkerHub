"""Local MariaDB and MongoDB instances for HawkerHub, installed and run from this repository (Windows).

    python scripts/localdb.py setup    # download (SHA-256 checked), initialise and start both; safe to re-run
    python scripts/localdb.py start    # start both in the background
    python scripts/localdb.py stop     # clean shutdown
    python scripts/localdb.py status
    python scripts/localdb.py replset  # initiate the MongoDB replica set on any running server (used by CI)

Everything lives in `.localdb/` (gitignored): the unpacked binaries, the data directories, logs and pid
files. Nothing is installed system-wide, no Windows service is registered and no administrator rights
are needed. Both servers listen on 127.0.0.1 only.

  MariaDB 11.8 LTS   127.0.0.1:3307   binary log on (ROW), user hawkerhub with rights on `hawkerhub` only
  MongoDB 8.0        127.0.0.1:27018  single-node replica set rs0 (change streams need one)

Ports and passwords come from hawkerhub/db.py (defaults, or HH_* in .env). The MongoDB database tools
(mongodump / mongorestore) and mongosh are installed next to the servers for scripts/backup.py and for
running mongo/*.js by hand.

Why a replica set on one machine: MongoDB change streams (used by worker/profile_rebuilder.py) and
majority write concern only work on a replica set. A "set" of one member is enough; this script
creates it the first time and waits until that member is the primary (the one that accepts writes).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hawkerhub.db import MONGO_URI, SQL  # noqa: E402  (also loads .env)

HOME = ROOT / ".localdb"
DATA, LOGS, DOWNLOADS = HOME / "data", HOME / "logs", HOME / "downloads"
ROOT_PASSWORD = os.environ.get("HH_SQL_ROOT_PASSWORD", "hawkerhub-root")
MONGO_PORT = int(os.environ.get("HH_MONGO_PORT", "27018"))

# Official packages, pinned, with the vendors' published SHA-256 checksums. After a download the
# file's SHA-256 fingerprint must match the value here; a corrupted or tampered file is deleted.
PACKAGES = {
    "mariadb": ("https://archive.mariadb.org/mariadb-11.8.9/winx64-packages/mariadb-11.8.9-winx64.zip",
                "830c46727d9278eae212ae3eca44eeb9e71b2a68704e95f344a64fba7b1963f5"),
    "mongodb": ("https://fastdl.mongodb.org/windows/mongodb-windows-x86_64-8.0.32.zip",
                "5a0675fdec49b544cd5d374ad50a9a594cf5b3278b5ace658aa51cbb4df17177"),
    "tools": ("https://fastdl.mongodb.org/tools/db/mongodb-database-tools-windows-x86_64-100.19.0.zip",
              "e3b9f3077374fc2bc4318f86ebf56268bac0f97f52383dc622b229bad5ba084a"),
    "mongosh": ("https://github.com/mongodb-js/mongosh/releases/download/v2.12.0/mongosh-2.12.0-win32-x64.zip",
                "d9dfc366a8a6b6771fcb05fe582d4b1bfe567f7a1ed7a72194dcf5b8202e9db3"),
}
# Only these parts of each archive are unpacked (the MongoDB zip is mostly debug symbols).
KEEP = {"mariadb": None, "mongodb": ("bin/mongod.exe",), "tools": ("bin/",), "mongosh": ("bin/",)}


def binary(name: str) -> Path:
    """Path of an installed executable, e.g. binary('mariadb-dump')."""
    for folder in (HOME / "mariadb" / "bin", HOME / "mongodb" / "bin", HOME / "tools" / "bin", HOME / "mongosh" / "bin"):
        exe = folder / f"{name}.exe"
        if exe.exists():
            return exe
    found = shutil.which(name)
    if found:
        return Path(found)
    sys.exit(f"{name} not found: run `python scripts/localdb.py setup` first")


# ---- install ------------------------------------------------------------------------------------

def download(name: str) -> Path:
    """Download one package zip into .localdb/downloads/ and check its SHA-256 before using it.

    A file that is already there and passes the check is reused. The download is written to a
    .part file first and renamed only after the check passes, so a half-finished or wrong file
    is never mistaken for a good one.
    """
    url, sha256 = PACKAGES[name]
    target = DOWNLOADS / url.rsplit("/", 1)[1]
    if target.exists() and _sha256(target) == sha256:
        return target
    import requests

    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    print(f"  downloading {target.name} ...", flush=True)
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(partial, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    if _sha256(partial) != sha256:
        partial.unlink()
        sys.exit(f"{target.name}: SHA-256 mismatch, download discarded")
    partial.replace(target)
    return target


def _sha256(path: Path) -> str:
    """SHA-256 of a file, read 1 MB at a time so large zips do not have to fit in memory."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def unpack(name: str, archive: Path) -> None:
    """Extract the useful part of a package zip into .localdb/<name>/ (skipped if already there).

    Files go to a temporary folder that is renamed at the end, so an interrupted unpack never
    leaves a half-filled folder that looks installed.
    """
    dest = HOME / name
    if dest.exists():
        return
    keep = KEEP[name]
    tmp = HOME / f"{name}.unpacking"
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            rel = info.filename.split("/", 1)[1] if "/" in info.filename else ""   # drop the top-level folder
            if not rel or info.is_dir() or (keep and not any(rel.startswith(k) for k in keep)):
                continue
            out = tmp / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
    tmp.replace(dest)


def install() -> None:
    """Download and unpack every package that is not installed yet (Windows only)."""
    if os.name != "nt":
        sys.exit("localdb installs the Windows builds; on Linux/macOS point HH_* in .env at MariaDB 11 and a MongoDB replica set")
    for name in PACKAGES:
        if not (HOME / name).exists():
            archive = download(name)
            unpack(name, archive)
            archive.unlink()                      # the unpacked copy is all that is needed
    print(f"installed: {', '.join(PACKAGES)} in {HOME}")


# ---- processes ----------------------------------------------------------------------------------

def _listening(port: int) -> bool:
    """True if something accepts connections on 127.0.0.1:port (used as "is the server up?")."""
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _spawn(name: str, argv: list[str]) -> None:
    """Start a server as a detached background process that keeps running after this script exits.

    DETACHED_PROCESS / CREATE_NEW_PROCESS_GROUP cut it loose from this console, so closing the
    terminal or pressing Ctrl+C here does not kill the database; CREATE_NO_WINDOW avoids a pop-up
    console window. Output goes to .localdb/logs/<name>.log and the process id to <name>.pid.
    """
    LOGS.mkdir(parents=True, exist_ok=True)
    log = open(LOGS / f"{name}.log", "ab")
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            creationflags=flags, close_fds=True, cwd=HOME)
    (HOME / f"{name}.pid").write_text(str(proc.pid))


def _wait(port: int, what: str, seconds: int = 60) -> None:
    """Wait until the server accepts connections on `port`, or stop with a pointer to the logs."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _listening(port):
            return
        time.sleep(0.5)
    sys.exit(f"{what} did not start within {seconds} s; see {LOGS}")


def mariadb_ini() -> Path:
    """Write the MariaDB config file (data folder, port, character set, binary log) and return its path."""
    ini = HOME / "mariadb.ini"
    ini.write_text(f"""[mysqld]
datadir={(DATA / 'mariadb').as_posix()}
port={SQL['port']}
bind-address=127.0.0.1
character-set-server=utf8mb4
collation-server=utf8mb4_unicode_ci
# binary log on, as on managed MariaDB: point-in-time recovery, and why the schema uses procedures only
log-bin=mysql-bin
binlog-format=ROW
server-id=1
innodb_buffer_pool_size=256M
max_connections=150
""", encoding="utf-8")
    return ini


def start() -> None:
    """Start whichever server is not already running, wait for both, then make sure the replica set is ready."""
    if not _listening(SQL["port"]):
        _spawn("mariadb", [str(binary("mariadbd")), f"--defaults-file={mariadb_ini()}", "--console"])
    if not _listening(MONGO_PORT):
        (DATA / "mongodb").mkdir(parents=True, exist_ok=True)
        # --replSet rs0 starts mongod as a replica set member; replset() below initiates the set if needed
        _spawn("mongodb", [str(binary("mongod")), "--dbpath", str(DATA / "mongodb"), "--port", str(MONGO_PORT),
                           "--bind_ip", "127.0.0.1", "--replSet", "rs0", "--wiredTigerCacheSizeGB", "0.5"])
    _wait(SQL["port"], "MariaDB")
    _wait(MONGO_PORT, "MongoDB")
    replset()
    print(f"running: MariaDB 127.0.0.1:{SQL['port']}, MongoDB 127.0.0.1:{MONGO_PORT} (logs in {LOGS})")


def stop() -> None:
    """Ask both servers to shut down cleanly (so no data is lost), then wait up to 30 s for each."""
    if _listening(SQL["port"]):
        subprocess.run([str(binary("mariadb-admin")), "-uroot", f"-p{ROOT_PASSWORD}", "-h127.0.0.1",
                        f"-P{SQL['port']}", "shutdown"], check=False, capture_output=True)
    if _listening(MONGO_PORT):
        from pymongo import MongoClient
        from pymongo.errors import AutoReconnect, ConnectionFailure

        try:
            MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000).admin.command("shutdown")
        except (AutoReconnect, ConnectionFailure):
            pass                                                 # the server closes the socket as it exits
    for port, what in ((SQL["port"], "MariaDB"), (MONGO_PORT, "MongoDB")):
        deadline = time.time() + 30
        while _listening(port) and time.time() < deadline:
            time.sleep(0.5)
        print(f"{what}: {'still running' if _listening(port) else 'stopped'}")


def status() -> None:
    """Print whether each server is running."""
    for port, what in ((SQL["port"], "MariaDB"), (MONGO_PORT, "MongoDB")):
        print(f"{what:8} 127.0.0.1:{port}  {'running' if _listening(port) else 'stopped'}")


# ---- first-time initialisation ------------------------------------------------------------------

def init_mariadb() -> None:
    """Create MariaDB's system tables and root password in a new data folder (first run only)."""
    datadir = DATA / "mariadb"
    if datadir.exists():
        return
    DATA.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(binary("mariadb-install-db")), f"--datadir={datadir}", f"--password={ROOT_PASSWORD}"],
                   check=True, capture_output=True)
    print("  MariaDB data directory initialised")


def ensure_database() -> None:
    """Create the hawkerhub database and its restricted user (idempotent)."""
    import pymysql

    conn = pymysql.connect(host="127.0.0.1", port=SQL["port"], user="root", password=ROOT_PASSWORD, autocommit=True)
    with conn.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{SQL['database']}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        cur.execute("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", (SQL["user"], SQL["password"]))
        cur.execute("CREATE USER IF NOT EXISTS %s@'localhost' IDENTIFIED BY %s", (SQL["user"], SQL["password"]))
        for host in ("%", "localhost"):
            cur.execute(f"GRANT ALL PRIVILEGES ON `{SQL['database']}`.* TO %s@%s", (SQL["user"], host))
    conn.close()


def replset() -> None:
    """Initiate the single-node replica set rs0 if it is not yet, then wait until this node is primary."""
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure

    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
    try:
        client.admin.command("replSetGetStatus")      # succeeds only if the set already exists
    except OperationFailure:
        host = f"127.0.0.1:{MONGO_PORT}" if "127.0.0.1" in MONGO_URI or "localhost" in MONGO_URI else None
        client.admin.command("replSetInitiate", {"_id": "rs0", "members": [{"_id": 0, "host": host or "localhost:27017"}]})
    # A new set takes a few seconds to elect its (only) member as primary; writes fail until then.
    deadline = time.time() + 60
    while not client.admin.command("hello").get("isWritablePrimary"):
        if time.time() > deadline:
            sys.exit("MongoDB replica set did not elect a primary within 60 s")
        time.sleep(0.5)


def setup() -> None:
    """First-time setup: install, initialise, start, then create the app database and user. Safe to re-run."""
    install()
    init_mariadb()
    start()
    ensure_database()
    print(f"ready: database `{SQL['database']}` (user {SQL['user']}) and MongoDB replica set rs0")


def main() -> int:
    """Run the command named on the command line (default: status)."""
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    actions = {"setup": setup, "install": install, "start": start, "stop": stop, "status": status, "replset": replset}
    if cmd not in actions:
        print(__doc__)
        return 2
    actions[cmd]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
