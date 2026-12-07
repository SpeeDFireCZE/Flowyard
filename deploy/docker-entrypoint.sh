#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Adapted from Jellyscope's deploy/docker-entrypoint.sh (same author).
#
# Runs as root for one thing: /data mounted from the host belongs to whoever made it (root, when the first
# `docker compose up` made it), and Flowyard could not write there. An EMPTY /data is given to Flowyard's user; a
# folder with something in it is never touched (somebody's files): Flowyard then starts anyway and its page says
# what to run. Then root is dropped and Flowyard runs as UID 10001; `exec` keeps it PID 1, so `docker stop` reaches it.
set -e

APP_UID=10001
APP_GID=10001
DATA=/data

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA"
    owner="$(stat -c '%u' "$DATA")"
    if [ "$owner" != "$APP_UID" ]; then
        if [ -z "$(ls -A "$DATA" 2>/dev/null)" ]; then
            echo "Flowyard: $DATA is empty and belongs to UID $owner - it is now Flowyard's ($APP_UID)."
            chown "$APP_UID:$APP_GID" "$DATA" || echo "Flowyard: the owner could not be changed." >&2
        else
            echo "Flowyard: $DATA belongs to UID $owner, Flowyard runs as $APP_UID." >&2
            echo "Flowyard: not touching a folder that has something in it. If Flowyard cannot write to it, on the host run:" >&2
            echo "Flowyard:     sudo chown -R $APP_UID:$APP_GID ./data" >&2
        fi
    fi
    exec setpriv --reuid="$APP_UID" --regid="$APP_GID" --init-groups "$@"
fi

exec "$@"
