"""MariaDB and MongoDB connections shared by the app, ETL, worker, bench and tests.

Settings come from the environment or a `.env` file in the repo root; the defaults match
`python scripts/localdb.py setup` (MariaDB on 127.0.0.1:3307, MongoDB on 127.0.0.1:27018).
"""

from __future__ import annotations

import os
from pathlib import Path

import pymysql
import pymysql.cursors
from pymongo import MongoClient
from pymongo.database import Database

ROOT = Path(__file__).resolve().parent.parent

# Copy KEY=value lines from .env into os.environ; real environment variables win.
_env = ROOT / ".env"
if _env.exists():
    for line in _env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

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
    """A new PyMySQL connection; dict_rows=True gives each row as {column: value}."""
    # Singapore time zone, and strict mode so bad values, zero dates and x/0 are errors.
    return pymysql.connect(
        **SQL,
        charset="utf8mb4",
        autocommit=autocommit,
        cursorclass=pymysql.cursors.DictCursor if dict_rows else pymysql.cursors.Cursor,
        init_command="SET time_zone='+08:00', sql_mode='STRICT_TRANS_TABLES,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO'",
    )


_mongo_client: MongoClient | None = None


def mongo_db() -> Database:
    """The project's MongoDB database; one client per process, created on first use."""
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)  # fail after 5 s, not 30 s
    return _mongo_client[MONGO_DATABASE]
