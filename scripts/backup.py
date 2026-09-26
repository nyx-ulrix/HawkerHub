"""Backup and restore drill for both HawkerHub databases.

    python scripts/backup.py backup            # -> backups/<timestamp>/hawkerhub.sql.gz + mongo.archive.gz
    python scripts/backup.py verify [DIR]      # restore DIR (default: newest) into scratch databases and compare
    python scripts/backup.py restore DIR --yes # restore DIR over the live databases

backup   MariaDB: mariadb-dump --single-transaction --routines --triggers --events (consistent InnoDB
         snapshot without locking writers, procedures and views included). MongoDB: mongodump --archive
         --gzip. Empty-dump guard: a dump without the `stall` table or with no collections is refused
         and nothing is kept, so a broken backup never replaces a good one silently.
verify   Restores into `<db>_restore` on both servers, then checks row/document counts per table and
         collection, the number of procedures and views, and that every MongoDB index came back.
         The scratch databases are dropped afterwards. Exit code 1 on any mismatch.
restore  Replaces the live databases' contents with the backup (asks for --yes).

The client programs come from `.localdb/` (installed by scripts/localdb.py) or from PATH. They connect
as the MariaDB root user (HH_SQL_ROOT_PASSWORD, passed as MYSQL_PWD, never on the command line) and to
MongoDB through HH_MONGO_URI.

What it proves: a backup only counts if it can be restored. `verify` restores into separate scratch
databases (the live data is never touched) and compares them with the live ones, so the drill in
`python run.py test` shows that the newest backup really contains everything.
"""

from __future__ import annotations

import gzip
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hawkerhub.db import MONGO_DATABASE, MONGO_URI, SQL, mongo_db  # noqa: E402  (also loads .env)
from scripts.localdb import binary  # noqa: E402

BACKUPS = ROOT / "backups"
SQL_DB = SQL["database"]
ROOT_PASSWORD = os.environ.get("HH_SQL_ROOT_PASSWORD", "hawkerhub-root")
MARIADB_CONN = ["-h", SQL["host"], "-P", str(SQL["port"]), "-uroot"]


def run(name: str, args: list[str], stdin: bytes | None = None) -> bytes:
    """Run a database client program and return its output; stop with its error message if it fails.

    The root password goes in the MYSQL_PWD environment variable, not the command line, where
    other users of the machine could see it in the process list.
    """
    env = dict(os.environ, MYSQL_PWD=ROOT_PASSWORD)
    done = subprocess.run([str(binary(name))] + args, input=stdin, capture_output=True, env=env)
    if done.returncode != 0:
        sys.exit(f"{name} failed: {done.stderr.decode(errors='replace').strip()[-500:]}")
    return done.stdout


def sql(query: str, db: str | None = None) -> list[list[str]]:
    """Run SQL through the mariadb client as root and return the result as rows of strings.

    -N drops the header line and -B prints plain tab-separated rows, which are easy to split.
    """
    out = run("mariadb", MARIADB_CONN + ["-N", "-B"] + ([db] if db else []) + ["-e", query]).decode()
    return [line.split("\t") for line in out.splitlines() if line]


def backup() -> Path:
    """Dump both databases into a new backups/<timestamp>/ folder and return that folder."""
    dump = run("mariadb-dump", MARIADB_CONN + ["--single-transaction", "--routines", "--triggers", "--events", SQL_DB])
    archive = run("mongodump", ["--quiet", f"--uri={MONGO_URI}", f"--db={MONGO_DATABASE}", "--archive", "--gzip"])
    # Empty-dump guard: a dump of an empty or wrong database still "succeeds", so check the content.
    # No `stall` table, or a Mongo archive under 1 KB (headers only), means nothing is saved at all.
    if b"CREATE TABLE `stall`" not in dump or len(archive) < 1024:
        sys.exit("refusing to keep an empty backup: the dump has no `stall` table or no MongoDB data")
    target = BACKUPS / datetime.now().strftime("%Y%m%d-%H%M%S")
    target.mkdir(parents=True)
    packed = gzip.compress(dump)
    (target / f"{SQL_DB}.sql.gz").write_bytes(packed)
    (target / "mongo.archive.gz").write_bytes(archive)
    print(f"backup {target.name}: MariaDB {len(dump) / 1e6:.1f} MB (gzip {len(packed) / 1e6:.1f} MB), "
          f"MongoDB archive {len(archive) / 1e6:.1f} MB")
    return target


def newest() -> Path:
    """The most recent backup folder (folder names are timestamps, so they sort by date)."""
    dirs = sorted(p for p in BACKUPS.glob("*") if p.is_dir())
    if not dirs:
        sys.exit("no backups yet: run `python scripts/backup.py backup`")
    return dirs[-1]


def load(target: Path, sql_db: str, mongo_db_name: str) -> None:
    """Restore a backup folder into the named MariaDB database and MongoDB database.

    The MariaDB database is dropped and recreated first; mongorestore --drop replaces each
    collection. --nsFrom/--nsTo rename the Mongo database on the way in, so the same backup can be
    restored into a scratch copy (verify) or over the live database (restore).
    """
    sql(f"DROP DATABASE IF EXISTS `{sql_db}`; CREATE DATABASE `{sql_db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    if sql_db != SQL_DB:
        # views and procedures in the dump run as DEFINER=<app user>, who must be able to read the scratch copy
        sql(f"GRANT ALL PRIVILEGES ON `{sql_db}`.* TO '{SQL['user']}'@'%'")
    run("mariadb", MARIADB_CONN + [sql_db], stdin=gzip.decompress((target / f"{SQL_DB}.sql.gz").read_bytes()))
    run("mongorestore", ["--quiet", f"--uri={MONGO_URI}", "--archive", "--gzip", "--drop",
                         f"--nsFrom={MONGO_DATABASE}.*", f"--nsTo={mongo_db_name}.*"],
        stdin=(target / "mongo.archive.gz").read_bytes())


def sql_facts(db: str) -> dict:
    """Row count of every table, plus the number of stored procedures/functions and views, in one database."""
    tables = [t for (t,) in sql(f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{db}' "
                                "AND table_type = 'BASE TABLE' ORDER BY table_name")]
    counts = dict(sql(" UNION ALL ".join(f"SELECT '{t}', COUNT(*) FROM `{db}`.`{t}`" for t in tables))) if tables else {}
    routines = sql(f"SELECT COUNT(*) FROM information_schema.routines WHERE routine_schema = '{db}'")[0][0]
    views = sql(f"SELECT COUNT(*) FROM information_schema.views WHERE table_schema = '{db}'")[0][0]
    return {"rows": counts, "procedures": routines, "views": views}


def mongo_facts(name: str) -> dict:
    """Document count and index names of every collection in one MongoDB database."""
    db = mongo_db().client[name]
    names = sorted(n for n in db.list_collection_names() if not n.startswith("system."))
    return {"docs": {n: db[n].count_documents({}) for n in names},
            "indexes": {n: sorted(i["name"] for i in db[n].list_indexes()) for n in names}}


def verify(target: Path) -> bool:
    """Restore `target` into scratch databases, compare with the live ones and report PASS/FAIL.

    Compared: rows per table, documents per collection, index names per collection, and the
    number of procedures and views. Returns True only if everything matches.
    """
    scratch_sql, scratch_mongo = f"{SQL_DB}_restore", f"{MONGO_DATABASE}_restore"
    print(f"verifying {target.name}: restoring into {scratch_sql} / {scratch_mongo}")
    load(target, scratch_sql, scratch_mongo)
    try:
        live_s, back_s = sql_facts(SQL_DB), sql_facts(scratch_sql)
        live_m, back_m = mongo_facts(MONGO_DATABASE), mongo_facts(scratch_mongo)
    finally:            # drop the scratch copies even if reading them failed, so no leftovers remain
        sql(f"DROP DATABASE IF EXISTS `{scratch_sql}`; REVOKE ALL PRIVILEGES ON `{scratch_sql}`.* FROM '{SQL['user']}'@'%'")
        mongo_db().client.drop_database(scratch_mongo)
    ok = True
    for label, live, back in (("MariaDB rows", live_s["rows"], back_s["rows"]),
                              ("MongoDB documents", live_m["docs"], back_m["docs"]),
                              ("MongoDB indexes", live_m["indexes"], back_m["indexes"])):
        # every name that is missing on one side or has a different value: (live value, restored value)
        diff = {k: (live.get(k), back.get(k)) for k in set(live) | set(back) if live.get(k) != back.get(k)}
        print(f"{'PASS' if not diff else 'FAIL'} {label}: {len(back)} restored" + (f", differences {diff}" if diff else ""))
        ok &= not diff
    for key in ("procedures", "views"):
        same = live_s[key] == back_s[key]
        print(f"{'PASS' if same else 'FAIL'} MariaDB {key}: live {live_s[key]}, restored {back_s[key]}")
        ok &= same
    print("backup verified" if ok else "BACKUP DOES NOT MATCH THE LIVE DATABASES")
    return ok


def main() -> int:
    """Run backup, verify or restore as named on the command line; exit code 1 if verify finds a mismatch."""
    args = sys.argv[1:]
    cmd = args[0] if args else "backup"
    target = Path(args[1]) if len(args) > 1 and not args[1].startswith("--") else None
    if cmd == "backup":
        backup()
    elif cmd == "verify":
        return 0 if verify(target or newest()) else 1
    elif cmd == "restore":
        if "--yes" not in args:
            sys.exit("restore replaces the live databases' contents; re-run with --yes")
        target = target or newest()
        load(target, SQL_DB, MONGO_DATABASE)
        print(f"restored {target.name} over {SQL_DB} / {MONGO_DATABASE}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
