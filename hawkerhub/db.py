"""Database connections for every HawkerHub component (ETL, app, worker, bench, tests).

Settings come from environment variables or a `.env` file next to this repo's root
(see `.env.example`). Both databases are managed by Deployer; the values are the
ones shown under *Databases -> Connection* in the Deployer dashboard.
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

# When the app runs as a Deployer app with database access, Deployer injects one variable set per
# managed source (DEPLOYER_DB_<SOURCE NAME>_...). The HH_* variables, if present, win.
_DEPLOYER_SQL = "DEPLOYER_DB_HAWKERHUB_SQL_"
_DEPLOYER_MONGO = "DEPLOYER_DB_HAWKERHUB_MONGO_"


def _setting(name: str, deployer_name: str, default: str) -> str:
    return os.environ.get(name) or os.environ.get(deployer_name) or default


SQL = {
    "host": _setting("HH_SQL_HOST", _DEPLOYER_SQL + "HOST", "127.0.0.1"),
    "port": int(_setting("HH_SQL_PORT", _DEPLOYER_SQL + "PORT", "3306")),
    "user": _setting("HH_SQL_USER", _DEPLOYER_SQL + "USER", "hawkerhub"),
    "password": _setting("HH_SQL_PASSWORD", _DEPLOYER_SQL + "PASSWORD", ""),
    "database": _setting("HH_SQL_DATABASE", _DEPLOYER_SQL + "DATABASE", "hawkerhub"),
}
MONGO_URI = _setting("HH_MONGO_URI", _DEPLOYER_MONGO + "URL", "mongodb://127.0.0.1:27017/?directConnection=true")
MONGO_DATABASE = _setting("HH_MONGO_DATABASE", _DEPLOYER_MONGO + "DATABASE", "hawkerhub")


def sql_conn(*, autocommit: bool = False, dict_rows: bool = True) -> pymysql.connections.Connection:
    """A fresh PyMySQL connection. Parameterised queries only (`%s` placeholders)."""
    return pymysql.connect(
        **SQL,
        charset="utf8mb4",
        autocommit=autocommit,
        cursorclass=pymysql.cursors.DictCursor if dict_rows else pymysql.cursors.Cursor,
        init_command="SET time_zone='+08:00', sql_mode='STRICT_TRANS_TABLES,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO'",
    )


_mongo_client: MongoClient | None = None


def mongo_db() -> Database:
    """The project's MongoDB database (one client per process)."""
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
    return _mongo_client[MONGO_DATABASE]
