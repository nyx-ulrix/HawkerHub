@echo off
rem HawkerHub — start everything on Windows:
rem   1. the loopback bridge to Deployer's databases (scripts\db-bridge.ps1)
rem   2. the change-stream worker + reconciliation sweeper (its own window)
rem   3. the Flask web app on http://127.0.0.1:5000 (this window)
rem Prerequisites: Deployer running, .env filled in (see README "Setup"), pip install -r requirements.txt
setlocal
cd /d "%~dp0"

if not exist .env (
    echo .env is missing. Copy .env.example to .env and fill in the Deployer connection details.
    exit /b 1
)

echo [1/3] database bridge
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\db-bridge.ps1 start || exit /b 1

echo [2/3] worker (separate window)
start "HawkerHub worker" cmd /k python worker\profile_rebuilder.py

echo [3/3] web app on http://127.0.0.1:5000  (Ctrl+C to stop)
python -m flask --app app run --port 5000
