#!/bin/sh
# HawkerHub on macOS or Linux: ./start.sh (on macOS you can also double-click start.command).
# Needs Docker (Docker Desktop on macOS). Builds and starts everything in containers, waits until the
# site answers, opens the browser, and stops the containers when you press Enter.
cd "$(dirname "$0")" || exit 1
PORT="${HH_PORT:-8000}"
export HH_PORT="$PORT"

fail() { echo; echo "HawkerHub did not start. $1"; exit 1; }

command -v docker >/dev/null 2>&1 || fail "Install Docker first: https://docs.docker.com/get-docker/"
docker info >/dev/null 2>&1 || fail "Docker is installed but not running. Start Docker (Docker Desktop on macOS) and try again."

echo "Starting HawkerHub in Docker. The first start builds the images and loads the data (a few minutes)."
docker compose up --build -d || fail "See the Docker message above."

echo "Waiting for the site on http://localhost:$PORT ..."
until curl -fs -o /dev/null "http://localhost:$PORT/api/meta"; do
    if docker compose ps --status exited --services | grep -qx app; then
        echo "The app container stopped. Its log:"
        docker compose logs --tail 40 app
        fail "See the log above."
    fi
    sleep 3
done

# Open the browser: macOS has `open`, most Linux desktops have `xdg-open`.
if command -v open >/dev/null 2>&1; then open "http://localhost:$PORT"
elif command -v xdg-open >/dev/null 2>&1; then xdg-open "http://localhost:$PORT" >/dev/null 2>&1 &
fi

echo
echo "HawkerHub is running at http://localhost:$PORT"
printf "Press Enter to stop it (the data is kept for next time). "
read -r _
docker compose stop
