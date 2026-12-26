#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Run the test suite: the whole of it on SQLite, the tests that depend on the database engine (marker "database",
# tests/conftest.py DATABASE_MODULES) on a temporary PostgreSQL database too, as Jellyscope does (the owner, 7. 12.).
#   ./run_tests.sh            # SQLite whole, PostgreSQL the database tests, then the editor's vitest (with Node.js)
#   ./run_tests.sh --full     # the whole suite on both backends: before a release
#   ./run_tests.sh -k config  # extra arguments go to pytest (both runs)
#   ./run_tests.sh --quick    # only the fast guards (marker "guard"), only on SQLite, no PostgreSQL
#                             # database: the quick check after every task (more arguments go to pytest)
# PostgreSQL: the server of FLOWYARD_TEST_PG_HOST (localhost) and FLOWYARD_TEST_PG_USER (postgres), its password from
# PGPASSFILE or ~/.pgpass (never printed); the untracked file .test.env may set the three for this machine.
# The temporary database flowyard_test_<random> is dropped by the tests and, as a safety
# net, again on exit here (also on Ctrl-C).
set -u
cd "$(dirname "$0")"
PY=.venv/bin/python

if [ "${1:-}" = "--quick" ]; then
    shift
    exec "$PY" -m pytest --db=sqlite -m guard -q "$@"
fi

FULL=0
if [ "${1:-}" = "--full" ]; then
    FULL=1
    shift
fi

# What the environment already says wins over .test.env, as in tests/conftest.py.
if [ -f .test.env ]; then
    while IFS='=' read -r key value || [ -n "$key" ]; do
        if [[ $key =~ ^[A-Z_]+$ ]] && [ -z "${!key:-}" ]; then export "$key=$value"; fi
    done < .test.env
fi
export FLOWYARD_TEST_PG_HOST="${FLOWYARD_TEST_PG_HOST:-localhost}" FLOWYARD_TEST_PG_USER="${FLOWYARD_TEST_PG_USER:-postgres}"
export FLOWYARD_TEST_PG_DBNAME="flowyard_test_$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
LOGS="$(mktemp -d)"

cleanup() {
    "$PY" - <<'PYEOF' >/dev/null 2>&1 || true
import os, psycopg
name = os.environ["FLOWYARD_TEST_PG_DBNAME"]
host, user = os.environ["FLOWYARD_TEST_PG_HOST"], os.environ["FLOWYARD_TEST_PG_USER"]
with psycopg.connect(f"host={host} port=5432 user={user} dbname=postgres connect_timeout=5", autocommit=True) as conn:
    conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
PYEOF
    rm -rf "$LOGS"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

status=0
for backend in sqlite postgres; do
    only=()
    [ "$backend" = postgres ] && [ "$FULL" -eq 0 ] && only=(-m database)
    echo "=== pytest on $backend${only:+ (the database tests; --full for all)} ==="
    "$PY" -m pytest --db="$backend" "${only[@]}" "$@" 2>&1 | tee "$LOGS/$backend.log"
    rc=${PIPESTATUS[0]}
    [ "$rc" -eq 5 ] && [ $# -gt 0 ] && rc=0  # none of the tests asked for is one of the database's: no failure
    [ "$rc" -ne 0 ] && status=1
    echo "$backend: $(tail -n 1 "$LOGS/$backend.log" | sed 's/^=* *//; s/ *=*$//') (exit $rc)" >> "$LOGS/summary"
done

# The editor's own tests (vitest), when Node.js is there (design of the editor, E5).
if command -v npm >/dev/null && [ -d frontend/node_modules ]; then
    echo "=== vitest (frontend) ==="
    npm --prefix frontend test 2>&1 | tee "$LOGS/vitest.log"
    rc=${PIPESTATUS[0]}
    [ "$rc" -ne 0 ] && status=1
    echo "vitest: $(grep -E 'Tests +[0-9]' "$LOGS/vitest.log" | tail -n 1 | sed 's/^ *//') (exit $rc)" >> "$LOGS/summary"
else
    [ "$FULL" -eq 1 ] && status=1  # before a release nothing is skipped
    echo "vitest: skipped (no Node.js or no frontend/node_modules; bash frontend/install.sh)" >> "$LOGS/summary"
fi

echo
echo "=== summary ==="
cat "$LOGS/summary"
exit "$status"
