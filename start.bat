@echo off
rem HawkerHub on Windows: double-click.
rem   With Docker Desktop running: builds and starts everything in containers (nothing else to install).
rem   Without Docker: local databases instead (needs Python 3.11+ and Node.js 20+).
rem   "start.bat local" forces the local setup, "start.bat dev" runs it with hot reload.
setlocal
cd /d "%~dp0"
if "%HH_PORT%"=="" set HH_PORT=8000

if not "%~1"=="" goto :local
call docker info >nul 2>nul || (
    echo Docker is not installed or not running, so HawkerHub will use local databases instead.
    echo To use Docker, start Docker Desktop and run this file again.
    echo.
    goto :local
)

rem ---- Docker: build, start, wait until the site answers, open the browser ----
echo Starting HawkerHub in Docker. The first start builds the images and loads the data (a few minutes).
call docker compose up --build -d || goto :fail
echo Waiting for the site on http://localhost:%HH_PORT% ...
:wait
curl -fs -o nul http://localhost:%HH_PORT%/api/meta && goto :ready
call docker compose ps --status exited --services | findstr /x app >nul && (
    echo The app container stopped. Its log:
    call docker compose logs --tail 40 app
    goto :fail
)
timeout /t 3 /nobreak >nul
goto :wait
:ready
start "" http://localhost:%HH_PORT%
echo.
echo HawkerHub is running at http://localhost:%HH_PORT%
echo Press any key to stop it (the data is kept for next time).
pause >nul
call docker compose stop
exit /b 0

rem ---- Local databases (no Docker) ----
:local
if "%~1"=="local" shift
python -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>nul || (
    echo Python 3.11 or newer is needed: https://www.python.org/downloads/
    echo Or install Docker Desktop: https://www.docker.com/products/docker-desktop/
    goto :fail
)
where npm >nul 2>nul || (
    echo Node.js 20 or newer is needed: https://nodejs.org
    goto :fail
)
python -m pip install --quiet --disable-pip-version-check -r requirements.txt || goto :fail
rem First run only: local databases, frontend build and data.
if not exist ".localdb\mariadb" (
    python run.py setup || goto :fail
)
rem Start the site (pass "dev" for the Vite dev server). Ctrl+C stops it.
python run.py %1 || goto :fail
exit /b 0

:fail
echo.
echo HawkerHub did not start. See the message above.
pause
exit /b 1
