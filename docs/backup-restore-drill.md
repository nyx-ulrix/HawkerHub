# Backup, snapshot and restore drill

`scripts/backup.py` backs up both databases (the ones named in the settings, local by default), refuses empty
dumps, and proves every backup restorable by restoring it into scratch databases and comparing it
with the live ones. CI runs `backup` and `verify` on every push.

| Store | Backup | Consistency | Restored and checked |
|---|---|---|---|
| MariaDB | `mariadb-dump --single-transaction --routines --triggers --events`, gzip | one InnoDB snapshot, writers never blocked; procedures and views included | row count of every table, number of procedures, number of views |
| MongoDB | `mongodump --archive --gzip` | per collection | document count of every collection (the time-series collection included), every index name |

Point-in-time recovery: the MariaDB service runs with the binary log on (`--log-bin`, ROW format), so
the dump plus the binlog from its position can roll forward to any moment. MongoDB's oplog (the
container is a replica set) plays the same role for `mongodump --oplog` on a full-instance dump.

## Taking a backup

```bash
python scripts/backup.py backup
```

Writes `backups/<YYYYmmdd-HHMMSS>/hawkerhub.sql.gz` and `mongo.archive.gz` (the folder is
gitignored). **Empty-dump guard:** if the dump has no `stall` table or the MongoDB archive is empty,
the script exits with an error and keeps nothing, so a broken backup never replaces a good one.

To take one every night on Windows, schedule it with Task Scheduler (action:
`python C:\path\to\HawkerHub\scripts\backup.py backup`, start in the repository folder); on Linux,
a cron line such as `15 3 * * * cd /path/to/HawkerHub && python scripts/backup.py backup`.

## Restore drill (after every milestone, ~1 minute)

```bash
python scripts/backup.py verify                 # newest backup
python scripts/backup.py verify backups/20260924-031500
```

1. Restores the SQL dump into `hawkerhub_restore` and the archive into the MongoDB database
   `hawkerhub_restore` (`mongorestore --nsFrom 'hawkerhub.*' --nsTo 'hawkerhub_restore.*'`).
   Nothing live is touched.
2. Compares, live against restored: row counts per table, document counts per collection, every
   MongoDB index, and the number of procedures and views.
3. Drops both scratch databases. Prints one `PASS`/`FAIL` line per check and exits 1 on a mismatch.

Run it against a quiet database (no one posting reviews at that moment) so the live counts do not
move between the backup and the comparison.

## Restoring for real

```bash
python scripts/backup.py restore backups/20260924-031500 --yes
```

Replaces the live databases' contents. Afterwards run `python worker/profile_rebuilder.py --once`:
a restore of both stores taken seconds apart can straddle a review write, and the reconciliation
sweeper repairs any rating/review pair left half-linked (see `docs/consistency.md`).

## Manual equivalents

With the programs `scripts/localdb.py` installed in `.localdb\` (PowerShell, from the repository root):

```powershell
$env:MYSQL_PWD = "<HH_SQL_ROOT_PASSWORD from .env.example>"
.localdb\mariadb\bin\mariadb-dump -h127.0.0.1 -P3307 -uroot --single-transaction --routines hawkerhub > hawkerhub.sql
.localdb\tools\bin\mongodump --uri "mongodb://127.0.0.1:27018/?directConnection=true" --db hawkerhub --archive=mongo.archive.gz --gzip
Get-Content hawkerhub.sql | .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uroot hawkerhub
.localdb\tools\bin\mongorestore --uri "mongodb://127.0.0.1:27018/?directConnection=true" --archive=mongo.archive.gz --gzip --drop
```
