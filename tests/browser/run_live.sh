#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Start Flowyard with run.py on a free port with a fresh data directory, walk through it in
# headless Chromium (tests/browser/walkthrough.py) and stop it again.
#   tests/browser/run_live.sh [database-url] [screenshot-dir]
# Without a database URL nothing is chosen: the walk-through chooses SQLite on the page (plan 27).
# Screenshots and the server log go to a temporary directory unless a screenshot directory is
# given. Needs chromium (see CLAUDE.md:
# --no-sandbox in the container is set by cdp.py).
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
DBURL="${1:-}"
WORK="$(mktemp -d)"
SHOTS="${2:-$WORK/shots}"
PORT="$("$REPO/.venv/bin/python" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
# This machine's PostgreSQL server for the tests, when .test.env names one (see tests/conftest.py).
if [ -f "$REPO/.test.env" ]; then set -a; . "$REPO/.test.env"; set +a; fi
export FLOWYARD_DATA_DIR="$WORK/data" FLOWYARD_PORT="$PORT"
# Sign-in through LDAP and SSO (plan 05, Task 7): the demo directory, and the address a provider
# sends people back to (the walk-through starts a fake provider of its own).
export FLOWYARD_LDAP_DEMO_FILE="$REPO/tests/fixtures/ldap_demo.json" FLOWYARD_PUBLIC_URL="http://127.0.0.1:$PORT"
[ -n "$DBURL" ] && export FLOWYARD_DATABASE_URL="$DBURL"
cd "$REPO"
# The editor (design of the editor, E5): built for the walk-through when Node.js is there.
if command -v npm >/dev/null; then
    [ -d frontend/node_modules ] || bash frontend/install.sh >/dev/null
    npm --prefix frontend run build >/dev/null || echo "the editor could not be built" >&2
fi
setsid .venv/bin/python run.py > "$WORK/server.log" 2>&1 &
PID=$!
trap 'kill $PID 2>/dev/null; wait $PID 2>/dev/null' EXIT
for _ in $(seq 1 100); do curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null && break; sleep 0.2; done
echo "server log: $WORK/server.log   screenshots: $SHOTS"
"$REPO/.venv/bin/python" "$HERE/walkthrough.py" "http://127.0.0.1:$PORT" "$SHOTS"
