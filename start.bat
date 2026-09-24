@echo off
rem HawkerHub on Windows: starts the databases (Docker), builds them on the first run,
rem opens the change-stream worker in its own window and serves the site on http://127.0.0.1:5000
rem Prerequisites: Docker, Python 3.11+, pip install -r requirements.txt
rem If Docker Engine runs inside WSL instead of Docker Desktop, put e.g.
rem     DOCKER=wsl -d Ubuntu --exec docker
rem in .env (see .env.example).
setlocal
cd /d "%~dp0"

set "DOCKER=docker"
if exist .env for /f "usebackq eol=# tokens=1,* delims==" %%a in (".env") do if /i "%%a"=="DOCKER" set "DOCKER=%%b"

echo [1/4] starting MariaDB and MongoDB
%DOCKER% compose up -d --wait
if errorlevel 1 exit /b 1

echo [2/4] checking whether the databases are built
python -c "from hawkerhub.db import sql_conn; cur = sql_conn().cursor(); cur.execute('SELECT COUNT(*) AS n FROM stall'); print('     ', cur.fetchone()['n'], 'stalls')" 2>nul
if errorlevel 1 (
    echo       first run: building both databases, about a minute
    python etl\load.py
    if errorlevel 1 exit /b 1
)

echo [3/4] worker (separate window)
start "HawkerHub worker" cmd /k python worker\profile_rebuilder.py

echo [4/4] web app on http://127.0.0.1:5000  (Ctrl+C to stop)
python -m flask --app app run --port 5000
