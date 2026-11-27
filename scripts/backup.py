"""Backup and restore drill for both HawkerHub databases.

    python scripts/backup.py backup            # -> backups/<timestamp>/hawkerhub.sql.gz + mongo.archive.gz
    python scripts/backup.py verify [DIR]      # restore DIR (default: newest) into scratch databases and compare
    python scripts/backup.py restore DIR --yes # restore DIR over the live databases

An empty dump is refused. verify exits 1 on any mismatch and drops the scratch databases afterwards.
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
from scripts.localdb import ROOT_PASSWORD, binary  # noqa: E402

# The drill: a backup is only worth something if it restores, so `verify`
# restores the newest backup into scratch databases (hawkerhub_restore) next
# to the live ones and compares them, without touching live data. The two
# stores are dumped one after the other, not at one shared instant, so a
# review written between the two dumps could appear in only one of them;
# the orphan sweep (worker/profile_rebuilder.py) repairs that after a restore.
BACKUPS = ROOT / "backups"
SQL_DB = SQL["database"]
MARIADB_CONN = ["-h", SQL["host"], "-P", str(SQL["port"]), "-uroot"]


def run(name: str, args: list[str], stdin: bytes | None = None) -> bytes:
    """Run a client program and return its stdout; exit with its error if it fails."""
    env = dict(os.environ, MYSQL_PWD=ROOT_PASSWORD)          # password in env, not visible in the process list
    done = subprocess.run([str(binary(name))] + args, input=stdin, capture_output=True, env=env)
    if done.returncode != 0:
        sys.exit(f"{name} failed: {done.stderr.decode(errors='replace').strip()[-500:]}")
    return done.stdout


def sql(query: str, db: str | None = None) -> list[list[str]]:
    """Run SQL as root; return rows of strings (-N no header, -B tab-separated)."""
    out = run("mariadb", MARIADB_CONN + ["-N", "-B"] + ([db] if db else []) + ["-e", query]).decode()
    return [line.split("\t") for line in out.splitlines() if line]


def backup() -> Path:
    """Dump MariaDB and MongoDB into a new timestamped folder."""
    # --single-transaction dumps InnoDB tables from one consistent snapshot
    # without locking them, so the site keeps serving during a backup.
    # --routines, --triggers and --events include the stored procedures and
    # other server-side code, which are part of the schema here.
    dump = run("mariadb-dump", MARIADB_CONN + ["--single-transaction", "--routines", "--triggers", "--events", SQL_DB])
    # mongodump --archive --gzip writes one compressed stream to stdout, which
    # also carries the collection options (validators) and index definitions.
    archive = run("mongodump", ["--quiet", f"--uri={MONGO_URI}", f"--db={MONGO_DATABASE}", "--archive", "--gzip"])
    # empty-dump guard: no `stall` table, or a Mongo archive of headers only (< 1 KB)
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
    """The most recent backup folder."""
    dirs = sorted(p for p in BACKUPS.glob("*") if p.is_dir())      # names are timestamps
    if not dirs:
        sys.exit("no backups yet: run `python scripts/backup.py backup`")
    return dirs[-1]


def load(target: Path, sql_db: str, mongo_db_name: str) -> None:
    """Restore a backup folder into the named databases (recreated / replaced)."""
    sql(f"DROP DATABASE IF EXISTS `{sql_db}`; CREATE DATABASE `{sql_db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    if sql_db != SQL_DB:
        # views and procedures run as DEFINER=<app user>, who must be able to read the scratch copy
        sql(f"GRANT ALL PRIVILEGES ON `{sql_db}`.* TO '{SQL['user']}'@'%'")
    run("mariadb", MARIADB_CONN + [sql_db], stdin=gzip.decompress((target / f"{SQL_DB}.sql.gz").read_bytes()))
    run("mongorestore", ["--quiet", f"--uri={MONGO_URI}", "--archive", "--gzip", "--drop",
                         f"--nsFrom={MONGO_DATABASE}.*", f"--nsTo={mongo_db_name}.*"],
        stdin=(target / "mongo.archive.gz").read_bytes())


# What "the same" means for verify: identical row counts per table and the
# same number of procedures and views in MariaDB; identical document counts
# and index names per collection in MongoDB. Counts are a cheap check that
# catches a truncated or partial dump.
def sql_facts(db: str) -> dict:
    """Rows per table, plus counts of routines and views."""
    tables = [t for (t,) in sql(f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{db}' "
                                "AND table_type = 'BASE TABLE' ORDER BY table_name")]
    counts = dict(sql(" UNION ALL ".join(f"SELECT '{t}', COUNT(*) FROM `{db}`.`{t}`" for t in tables))) if tables else {}
    routines = sql(f"SELECT COUNT(*) FROM information_schema.routines WHERE routine_schema = '{db}'")[0][0]
    views = sql(f"SELECT COUNT(*) FROM information_schema.views WHERE table_schema = '{db}'")[0][0]
    return {"rows": counts, "procedures": routines, "views": views}


def mongo_facts(name: str) -> dict:
    """Documents and index names per collection."""
    db = mongo_db().client[name]
    names = sorted(n for n in db.list_collection_names() if not n.startswith("system."))
    return {"docs": {n: db[n].count_documents({}) for n in names},
            "indexes": {n: sorted(i["name"] for i in db[n].list_indexes()) for n in names}}


def verify(target: Path) -> bool:
    """Restore into scratch databases, compare with live, print PASS/FAIL; True if all match."""
    scratch_sql, scratch_mongo = f"{SQL_DB}_restore", f"{MONGO_DATABASE}_restore"
    print(f"verifying {target.name}: restoring into {scratch_sql} / {scratch_mongo}")
    load(target, scratch_sql, scratch_mongo)
    try:
        live_s, back_s = sql_facts(SQL_DB), sql_facts(scratch_sql)
        live_m, back_m = mongo_facts(MONGO_DATABASE), mongo_facts(scratch_mongo)
    finally:            # always drop the scratch copies
        sql(f"DROP DATABASE IF EXISTS `{scratch_sql}`; REVOKE ALL PRIVILEGES ON `{scratch_sql}`.* FROM '{SQL['user']}'@'%'")
        mongo_db().client.drop_database(scratch_mongo)
    ok = True
    for label, live, back in (("MariaDB rows", live_s["rows"], back_s["rows"]),
                              ("MongoDB documents", live_m["docs"], back_m["docs"]),
                              ("MongoDB indexes", live_m["indexes"], back_m["indexes"])):
        # names that differ or are missing on one side: (live, restored)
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
    """Dispatch backup, restore or verify."""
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
