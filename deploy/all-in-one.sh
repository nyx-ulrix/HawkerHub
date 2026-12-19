#!/usr/bin/env bash
# Starts MariaDB and MongoDB (small caches, 127.0.0.1 only), creates the app's database user on the first
# start, then runs run.py (which loads the demo data when the database is empty). HH_SQL_PASSWORD and
# HH_SECRET_KEY come from the app's variables; the MariaDB root password is random and never stored.
set -euo pipefail
D=/data
mkdir -p "$D/mysql" "$D/mongo"
fresh=0
if [ ! -d "$D/mysql/mysql" ]; then
  mariadb-install-db --datadir="$D/mysql" --auth-root-authentication-method=normal --skip-test-db >/dev/null
  fresh=1
fi
mariadbd --datadir="$D/mysql" --socket="$D/my.sock" --pid-file="$D/my.pid" --bind-address=127.0.0.1 --port=3306 \
  --innodb-buffer-pool-size=${HH_SQL_POOL:-16M} --innodb-log-buffer-size=1M --performance-schema=OFF \
  --max-connections=20 --thread-cache-size=4 --table-open-cache=256 --table-definition-cache=256 \
  --key-buffer-size=1M --tmp-table-size=8M --max-heap-table-size=8M --skip-name-resolve \
  --log-bin=mysql-bin --binlog-format=ROW --server-id=1 --binlog-expire-logs-seconds=86400 \
  --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci --log-error="$D/mariadb.log" &
mongod --dbpath "$D/mongo" --replSet rs0 --bind_ip 127.0.0.1 --port 27017 \
  --wiredTigerEngineConfigString "cache_size=${HH_MONGO_CACHE:-64M}" --setParameter diagnosticDataCollectionEnabled=false \
  --quiet --logpath "$D/mongod.log" --logappend &

for _ in $(seq 60); do mariadb-admin --socket="$D/my.sock" -uroot ping >/dev/null 2>&1 && break; sleep 1; done
python - <<'PY'
import time
from pymongo import MongoClient
from pymongo.errors import OperationFailure
c = MongoClient("mongodb://127.0.0.1:27017/?directConnection=true", serverSelectionTimeoutMS=60000)
try:
    c.admin.command("replSetInitiate", {"_id": "rs0", "members": [{"_id": 0, "host": "127.0.0.1:27017"}]})
except OperationFailure:
    pass  # already initiated
for _ in range(60):
    if c.admin.command("hello").get("isWritablePrimary"):
        break
    time.sleep(1)
PY

if [ "$fresh" = 1 ]; then
  : "${HH_SQL_PASSWORD:?set HH_SQL_PASSWORD (deployer env set <app> HH_SQL_PASSWORD --generate)}"
  root_pw=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  mariadb --socket="$D/my.sock" -uroot <<SQL
CREATE DATABASE IF NOT EXISTS hawkerhub CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'hawkerhub'@'127.0.0.1' IDENTIFIED BY '${HH_SQL_PASSWORD}';
CREATE USER IF NOT EXISTS 'hawkerhub'@'localhost' IDENTIFIED BY '${HH_SQL_PASSWORD}';
GRANT ALL PRIVILEGES ON hawkerhub.* TO 'hawkerhub'@'127.0.0.1', 'hawkerhub'@'localhost';
ALTER USER 'root'@'localhost' IDENTIFIED BY '${root_pw}';
FLUSH PRIVILEGES;
SQL
fi

# First start: load the demo data (about 90 s) while a small page answers on the port, so the platform
# sees the app listening. run.py then skips the load because the tables already have rows.
if [ "$fresh" = 1 ]; then
  python -m http.server "${PORT:-5000}" --bind 0.0.0.0 --directory deploy/loading >/dev/null 2>&1 &
  loading=$!
  python etl/load.py || true
  kill "$loading" 2>/dev/null || true
  wait "$loading" 2>/dev/null || true
fi

python run.py &
app=$!
# docker stop: the app first, then a clean shutdown of both databases (they restart without recovery).
stop() {
  kill -TERM "$app" 2>/dev/null || true
  wait "$app" 2>/dev/null || true
  python -c "from pymongo import MongoClient; MongoClient('mongodb://127.0.0.1:27017/?directConnection=true').admin.command('shutdown')" 2>/dev/null || true
  kill -TERM "$(cat "$D/my.pid")" 2>/dev/null || true
  wait
  exit 0
}
trap stop TERM INT
wait "$app"
