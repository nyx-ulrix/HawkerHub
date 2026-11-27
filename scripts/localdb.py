"""Local MariaDB and MongoDB for HawkerHub, installed and run from .localdb/ (Windows, no admin rights).

    python scripts/localdb.py setup    # download (SHA-256 checked), initialise and start both; safe to re-run
    python scripts/localdb.py start    # start both in the background
    python scripts/localdb.py stop     # clean shutdown
    python scripts/localdb.py status
    python scripts/localdb.py replset  # initiate the MongoDB replica set on any running server (used by CI)

MariaDB 11.8 on 127.0.0.1:3307 (binlog ROW); MongoDB 8.0 on 127.0.0.1:27018, replica set rs0 (for change streams).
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
SERVERS = ((SQL["port"], "MariaDB"), (MONGO_PORT, "MongoDB"))

# Official packages, pinned to the vendors' published SHA-256.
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
# Parts of each archive to unpack (the MongoDB zip is mostly debug symbols).
KEEP = {"mariadb": None, "mongodb": ("bin/mongod.exe",), "tools": ("bin/",), "mongosh": ("bin/",)}


def binary(name: str) -> Path:
    """Path of an installed executable, e.g. binary('mariadb-dump')."""
    for pkg in PACKAGES:
        exe = HOME / pkg / "bin" / f"{name}.exe"
        if exe.exists():
            return exe
    if found := shutil.which(name):
        return Path(found)
    sys.exit(f"{name} not found: run `python scripts/localdb.py setup` first")


def sha256(path: Path) -> str:
    """SHA-256 of a file, to check a download."""
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


# Downloads are pinned to an exact version and hash so every teammate runs
# the same database builds, and a corrupted or tampered zip is never used.
def download(name: str) -> Path:
    """Download a package zip (reused if already valid); a .part file is renamed only after the hash matches."""
    url, digest = PACKAGES[name]
    target = DOWNLOADS / url.rsplit("/", 1)[1]
    if target.exists() and sha256(target) == digest:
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
    if sha256(partial) != digest:
        partial.unlink()
        sys.exit(f"{target.name}: SHA-256 mismatch, download discarded")
    partial.replace(target)
    return target


def unpack(name: str, archive: Path) -> None:
    """Extract into .localdb/<name>/ via a temp folder, so a half unpack never looks installed."""
    dest = HOME / name
    if dest.exists():
        return
    keep = KEEP[name]
    tmp = HOME / f"{name}.unpacking"
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            rel = info.filename.split("/", 1)[1] if "/" in info.filename else ""   # drop the top-level folder
            if not rel or info.is_dir() or (keep and not rel.startswith(keep)):
                continue
            out = tmp / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
    tmp.replace(dest)


def install() -> None:
    """Download and unpack MariaDB and MongoDB for Windows into .localdb/."""
    if os.name != "nt":
        sys.exit("localdb installs the Windows builds; on Linux/macOS point HH_* in .env at MariaDB 11 and a MongoDB replica set")
    for name in PACKAGES:
        if not (HOME / name).exists():
            archive = download(name)
            unpack(name, archive)
            archive.unlink()
    print(f"installed: {', '.join(PACKAGES)} in {HOME}")


def listening(port: int) -> bool:
    """True if something accepts connections on this local port."""
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def spawn(name: str, argv: list[str]) -> None:
    """Start a server detached from this console (survives Ctrl+C), logging to .localdb/logs/<name>.log."""
    LOGS.mkdir(parents=True, exist_ok=True)
    log = open(LOGS / f"{name}.log", "ab")
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            creationflags=flags, close_fds=True, cwd=HOME)
    (HOME / f"{name}.pid").write_text(str(proc.pid))


def wait(port: int, what: str, seconds: int = 60) -> None:
    """Wait until a server listens on the port, or exit with an error."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if listening(port):
            return
        time.sleep(0.5)
    sys.exit(f"{what} did not start within {seconds} s; see {LOGS}")


def mariadb_ini() -> Path:
    """Write the MariaDB config file (port, data folder, binary log)."""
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
    """Start whichever server is down, wait for both, then make sure the replica set is ready."""
    if not listening(SQL["port"]):
        spawn("mariadb", [str(binary("mariadbd")), f"--defaults-file={mariadb_ini()}", "--console"])
    if not listening(MONGO_PORT):
        (DATA / "mongodb").mkdir(parents=True, exist_ok=True)
        # MongoDB runs as a one-node replica set (--replSet rs0) even locally,
        # because change streams read the replica set's oplog: a standalone mongod
        # has no oplog, so the profile worker could not watch `reviews` at all.
        spawn("mongodb", [str(binary("mongod")), "--dbpath", str(DATA / "mongodb"), "--port", str(MONGO_PORT),
                          "--bind_ip", "127.0.0.1", "--replSet", "rs0", "--wiredTigerCacheSizeGB", "0.5"])
    for port, what in SERVERS:
        wait(port, what)
    replset()
    print(f"running: MariaDB 127.0.0.1:{SQL['port']}, MongoDB 127.0.0.1:{MONGO_PORT} (logs in {LOGS})")


def stop() -> None:
    """Clean shutdown of both servers, waiting up to 30 s for each."""
    if listening(SQL["port"]):
        subprocess.run([str(binary("mariadb-admin")), "-uroot", f"-p{ROOT_PASSWORD}", "-h127.0.0.1",
                        f"-P{SQL['port']}", "shutdown"], check=False, capture_output=True)
    if listening(MONGO_PORT):
        from pymongo import MongoClient
        from pymongo.errors import AutoReconnect, ConnectionFailure

        try:
            MongoClient(MONGO_URI, serverSelectionTimeoutMS=3000).admin.command("shutdown")
        except (AutoReconnect, ConnectionFailure):
            pass                                                 # the server drops the socket as it exits
    for port, what in SERVERS:
        deadline = time.time() + 30
        while listening(port) and time.time() < deadline:
            time.sleep(0.5)
        print(f"{what}: {'still running' if listening(port) else 'stopped'}")


def status() -> None:
    """Print whether each local database is running."""
    for port, what in SERVERS:
        print(f"{what:8} 127.0.0.1:{port}  {'running' if listening(port) else 'stopped'}")


def init_mariadb() -> None:
    """Create MariaDB's system tables and root password (first run only)."""
    datadir = DATA / "mariadb"
    if datadir.exists():
        return
    DATA.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(binary("mariadb-install-db")), f"--datadir={datadir}", f"--password={ROOT_PASSWORD}"],
                   check=True, capture_output=True)
    print("  MariaDB data directory initialised")


# The app connects as a separate user with rights on the hawkerhub database
# only, never as root; root is kept for setup, backup and restore.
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
    """Initiate replica set rs0 if needed, then wait until this node is primary."""
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure

    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
    try:
        client.admin.command("replSetGetStatus")      # fails if the set does not exist yet
    except OperationFailure:
        host = f"127.0.0.1:{MONGO_PORT}" if "127.0.0.1" in MONGO_URI or "localhost" in MONGO_URI else "localhost:27017"
        client.admin.command("replSetInitiate", {"_id": "rs0", "members": [{"_id": 0, "host": host}]})
    # A freshly initiated set holds an election first. Until this node becomes
    # primary it refuses writes, so callers wait here instead of failing later.
    deadline = time.time() + 60                       # writes fail until the election finishes
    while not client.admin.command("hello").get("isWritablePrimary"):
        if time.time() > deadline:
            sys.exit("MongoDB replica set did not elect a primary within 60 s")
        time.sleep(0.5)


def setup() -> None:
    """First run: install, initialise and start both databases."""
    install()
    init_mariadb()
    start()
    ensure_database()
    print(f"ready: database `{SQL['database']}` (user {SQL['user']}) and MongoDB replica set rs0")


def main() -> int:
    """Dispatch the command (setup, start, stop, status, ...)."""
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    actions = {"setup": setup, "install": install, "start": start, "stop": stop, "status": status, "replset": replset}
    if cmd not in actions:
        print(__doc__)
        return 2
    actions[cmd]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
