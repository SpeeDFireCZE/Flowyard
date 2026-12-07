#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Fill frontend/vendor/ with the tarballs of every package package-lock.json installs: those that
# are not optional, and the optional ones of Linux x64 with glibc, the platform Flowyard builds on
# (design 0.1, U6: the editor builds without the npm registry, see install.sh). Run it after a
# change of the dependencies; tests/test_frontend_guards.py checks the result against the lock.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mapfile -t specs < <(node -e '
const lock = require(process.argv[1]);
for (const [path, entry] of Object.entries(lock.packages)) {
  if (!path) continue;
  const linux = String(entry.os) === "linux" && String(entry.cpu) === "x64" && String(entry.libc || "glibc") === "glibc";
  if (!entry.optional || linux) console.log(`${path.split("node_modules/").pop()}@${entry.version}`);
}' "$here/package-lock.json")
fresh=$(mktemp -d)
trap 'rm -rf "$fresh"' EXIT
(cd "$fresh" && npm pack --silent "${specs[@]}" >/dev/null)
rm -f "$here"/vendor/*.tgz
mkdir -p "$here/vendor"
mv "$fresh"/*.tgz "$here/vendor/"
echo "frontend/vendor: $(ls "$here"/vendor/*.tgz | wc -l) tarballs"
