# Backup, snapshot and restore drill

Both HawkerHub databases are **managed** databases in Deployer, so backups are not a
script we wrote but a platform feature we rely on and verify (Deployer `docs/BACKUPS.md`):

| Protection | MariaDB (`hawkerhub` SQL source) | MongoDB (`hawkerhub` NoSQL source) |
|---|---|---|
| Snapshot ("version") | `mariadb-dump --single-transaction --routines --triggers --events`, binlog GTID recorded | `mongodump --archive --gzip`, oplog timestamp recorded |
| Point-in-time recovery | row-based binary log archived every 5 min, 7-day window | oplog tailed every minute into segments |
| Schedule | hourly, GFS retention 24h / 7d / 4w / 12m | same |
| Safety snapshot | automatic before restore-in-place, drop, delete, move | same |
| Encryption | AES-256-GCM per artifact, key derived from the instance `MASTER_KEY` | same |
| Verification | weekly restore into a temp database, row counts + checksums compared with the manifest | same |

## Milestone snapshot (done at the end of every build)

1. Dashboard → project → database → **Versions** → *Create version now*, label `hawkerhub-<milestone>`, **Pin**.
   API equivalent: `POST /v1/projects/{pid}/data-sources/{sid}/backups {"label": "..."}` then
   `PATCH .../backups/{id} {"pinned": true}` (user session; API keys are refused on these routes).
2. Wait for the job (`GET /v1/projects/{pid}/jobs/{job_id}`) to reach `succeeded`.
3. Record `row_counts` from the backup object next to the milestone in the report appendix.

Pinned versions are never pruned by the retention policy, so a milestone survives independent of
the hourly schedule.

## Restore drill (run once per milestone, ~5 minutes)

1. Versions → the pinned snapshot → **Restore** → mode `new_source` (nothing live is touched).
   Deployer creates `hawkerhub-restored-<time>` in the same project as a job.
2. Point a shell at the restored copy (Connection tab) and run the post-restore checks:

   ```sql
   -- MariaDB: everything came back, including routines and views
   SELECT COUNT(*) FROM information_schema.tables  WHERE table_schema = DATABASE();   -- 23 (16 tables + 7 views)
   SELECT COUNT(*) FROM information_schema.routines WHERE routine_schema = DATABASE(); -- 10 procedures
   SELECT table_name, index_name FROM information_schema.statistics
    WHERE table_schema = DATABASE() AND index_type IN ('FULLTEXT', 'SPATIAL');        -- 3 rows
   SELECT COUNT(*) FROM rating; SELECT COUNT(*) FROM stall;                          -- = snapshot row_counts
   CALL sp_stalls_near(1.28036, 103.84479, 1500, 3);                                  -- spatial index usable
   ```

   ```javascript
   // MongoDB: indexes survived (mongodump restores index definitions)
   db.reviews.getIndexes().map(i => i.name)         // ix_stall_recent, uq_user_stall_user_source, ix_text, ix_geo, ix_rating_ref
   db.stall_profiles.getIndexes().map(i => i.name)  // ix_geo, ix_bayesian, ix_centre_rank, ix_grade, ix_text
   db.weather_readings.stats().timeseries            // still a time-series collection
   db.reviews.countDocuments()                       // = snapshot row_counts.reviews
   ```

3. Versions → **Compare** the snapshot with the restored source: the schema diff must be empty.
4. Delete the restored source (it gets its own final snapshot for 30 days; that is fine).

## Cross-store restore

A restore is per database. After restoring both to the same version, run
`python worker/profile_rebuilder.py --once` so the reconciliation sweeper reports and repairs
any rating/review pair that straddles the two snapshots (see `docs/consistency.md`).
