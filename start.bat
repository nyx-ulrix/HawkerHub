@echo off
rem HawkerHub on Windows: double-click, or run "start.bat dev" for hot reload.
rem Needs Python 3.11+ and Node.js 20+ on PATH. First run downloads the databases and loads the data.
setlocal
cd /d "%~dp0"

rem Check the two prerequisites.
python -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>nul || (
    echo Python 3.11 or newer is needed: https://www.python.org/downloads/
    goto :fail
)
where npm >nul 2>nul || (
    echo Node.js 20 or newer is needed: https://nodejs.org
    goto :fail
)

rem Install the Python packages (quick when they are already installed).
python -m pip install --quiet --disable-pip-version-check -r requirements.txt || goto :fail

rem First run only: local databases, frontend build and data.
if not exist ".localdb\mariadb" (
    python run.py setup || goto :fail
)

rem Start the site (pass "dev" for the Vite dev server). Ctrl+C stops it.
python run.py %* || goto :fail
exit /b 0

:fail
echo.
echo HawkerHub did not start. See the message above.
pause
exit /b 1
