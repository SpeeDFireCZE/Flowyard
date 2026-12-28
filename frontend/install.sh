#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Install the editor's packages from frontend/vendor/ alone, without the npm registry (design 0.1,
# U6): the tarballs go into an empty cache of their own and npm ci reads only that (--offline).
# On a platform other than Linux x64 with glibc the native parts of the build tools are not in
# vendor/: there install from the registry (npm ci --ignore-scripts).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
node=$(node --version 2>/dev/null || true)
major=${node#v}
major=${major%%.*}
if [ "${major:-0}" -lt 20 ]; then  # pages of npm's warnings, and then a build that breaks on what this one has not
    echo "The editor is built with Node.js 24; here is ${node:-none}. README.md says under 'A server without Docker' where it comes from." >&2
    exit 1
fi
export NPM_CONFIG_UPDATE_NOTIFIER=false  # nor ask it whether there is a newer npm
cache=$(mktemp -d)
trap 'rm -rf "$cache"' EXIT
npm cache add --cache "$cache" "$here"/vendor/*.tgz >/dev/null
npm ci --prefix "$here" --cache "$cache" --offline --ignore-scripts --no-audit --no-fund
