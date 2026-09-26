"""Database connections for every HawkerHub component (ETL, app, worker, bench, tests).

Where this file sits: at the bottom of the stack. Every request handler, loader script and worker
gets its MariaDB connection from sql_conn() and its MongoDB database from mongo_db().

Settings come from environment variables or a `.env` file in the repository root (see
`.env.example`). The defaults match the local instances, so a fresh clone needs no `.env`:

    python scripts/localdb.py setup   ->  MariaDB on 127.0.0.1:3307, MongoDB on 127.0.0.1:27018

Two ideas to know:
  * MariaDB: a new connection per call, used in a `with` block and closed at its end. Nothing is
    saved until the caller commits (autocommit is off by default).
  * MongoDB: one shared client per process. MongoClient keeps its own pool of connections and is
    safe to share between threads, so creating one per request would only waste time.
"""

from __future__ import annotations

import os
from pathlib import Path

import pymysql
import pymysql.cursors
from pymongo import MongoClient
from pymongo.database import Database

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Copy KEY=value lines from .env into os.environ.

    setdefault: a variable already set in the real environment wins over the file.
    """
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

SQL = {
    "host": os.environ.get("HH_SQL_HOST", "127.0.0.1"),
    "port": int(os.environ.get("HH_SQL_PORT", "3307")),
    "user": os.environ.get("HH_SQL_USER", "hawkerhub"),
    "password": os.environ.get("HH_SQL_PASSWORD", "hawkerhub"),
    "database": os.environ.get("HH_SQL_DATABASE", "hawkerhub"),
}
MONGO_URI = os.environ.get(
    "HH_MONGO_URI", f"mongodb://127.0.0.1:{os.environ.get('HH_MONGO_PORT', '27018')}/?directConnection=true"
)
MONGO_DATABASE = os.environ.get("HH_MONGO_DATABASE", "hawkerhub")


def sql_conn(*, autocommit: bool = False, dict_rows: bool = True) -> pymysql.connections.Connection:
    """A fresh PyMySQL connection. Parameterised queries only (`%s` placeholders).

    dict_rows=True returns each row as {column: value} instead of a tuple.
    """
    # init_command runs on every new connection:
    #   time_zone '+08:00'  NOW() and DATETIME values are Singapore time;
    #   STRICT_TRANS_TABLES a bad value is an error instead of being silently truncated or zeroed;
    #   NO_ZERO_DATE        '0000-00-00' is refused;
    #   ERROR_FOR_DIVISION_BY_ZERO  x/0 in an INSERT/UPDATE is an error, not NULL.
    return pymysql.connect(
        **SQL,
        charset="utf8mb4",
        autocommit=autocommit,
        cursorclass=pymysql.cursors.DictCursor if dict_rows else pymysql.cursors.Cursor,
        init_command="SET time_zone='+08:00', sql_mode='STRICT_TRANS_TABLES,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO'",
    )


_mongo_client: MongoClient | None = None


def mongo_db() -> Database:
    """The project's MongoDB database (one client per process).

    The client is created on first use, not at import, so importing this module never needs a
    running MongoDB. serverSelectionTimeoutMS makes a missing server fail after 5 s, not 30 s.
    """
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    return _mongo_client[MONGO_DATABASE]
