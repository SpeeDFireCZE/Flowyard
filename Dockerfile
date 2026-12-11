# SPDX-License-Identifier: AGPL-3.0-or-later
# Adapted from Jellyscope's Dockerfile (same author).
# ---------------------------------------------------------------------------
# Flowyard in a container (spec 2026-11-30-flowyard-database-choice-and-docker-design.md).
#
#     docker compose up -d --build
#     http://127.0.0.1:8460        → Choose the database → the first account
#
# Worth knowing up front:
#
#   * The image brings no database and chooses none: at the first visit the admin
#     chooses SQLite (a file in the data folder) or a PostgreSQL of their own.
#     FLOWYARD_DATABASE_URL, when set, chooses instead and nothing is asked.
#   * Everything Flowyard keeps (the choice, its keys, the SQLite database, the
#     files of runs, the log) lives in /data. Mount it, or `docker compose down`
#     loses it; back it up as a folder.
#   * Flowyard runs as its own user (UID 10001), never as root.
# ---------------------------------------------------------------------------

# The editor (Vue): built from frontend/vendor/ alone, without the npm registry (install.sh). vendor/ holds the
# native parts of the build tools for Linux x64 with glibc only, and npm skips missing ones without a word, so on
# another platform (arm64: a Raspberry Pi, Apple Silicon) they come from the registry.
FROM node:24-bookworm-slim AS editor
WORKDIR /build/frontend
COPY frontend/ ./
RUN if [ "$(uname -m)" = "x86_64" ]; then bash install.sh; else npm ci --ignore-scripts --no-audit --no-fund; fi \
 && npm run build

FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# setpriv drops root in the entrypoint (below). The Debian base usually has it; not relied on: a missing tool would
# show only on somebody else's server, as Flowyard running as root.
RUN command -v setpriv >/dev/null 2>&1 \
    || (apt-get update \
        && apt-get install --no-install-recommends -y util-linux \
        && rm -rf /var/lib/apt/lists/*)

# pg_dump and pg_restore for Settings → Tasks and backups on PostgreSQL (plan 30). They must be at least the server's
# major version (backup_engines.pg_tool takes the oldest that is); Debian's client is 17, so PostgreSQL's own apt
# repository gives the newer ones (the owner, 11. 12. 2026: a PostgreSQL 18 server could not be backed up). Its key is
# checked by its sha256 (fingerprint B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8); a newer server needs its major here.
ARG PG_CLIENTS="17 18"
RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates curl \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
        https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76  /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc" \
        | sha256sum -c - \
    && . /etc/os-release \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt ${VERSION_CODENAME}-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install --no-install-recommends -y $(for major in $PG_CLIENTS; do printf 'postgresql-client-%s ' "$major"; done) \
    && apt-get purge -y curl \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# The dependencies on their own, as the first layer: until requirements.txt or constraints.txt changes, a build does
# not install them again. pip itself first: the base image's pip has security fixes of its own.
COPY requirements.txt constraints.txt ./
RUN python -m pip install --no-cache-dir --upgrade pip \
 && python -m pip install --no-cache-dir -r requirements.txt

# What runs, nothing of the build (the editor's sources and their packages, the tests, the tools).
COPY flowyard/ flowyard/
COPY run.py manage.py python-minimum LICENSE NOTICE ./
COPY deploy/docker-entrypoint.sh deploy/
COPY --from=editor /build/flowyard/static/editor flowyard/static/editor

# Flowyard's user gets /data and nothing else: the code (the entrypoint among it, which runs as root at every start)
# stays root's and nobody else may write it, or code running as Flowyard could rewrite it and be root next time.
RUN useradd --create-home --uid 10001 flowyard \
    && chmod -R go-w /app \
    && mkdir -p /data \
    && chown flowyard:flowyard /data

# FLOWYARD_DOCKER: Settings → Updates says a new image, not a git pull. Inside the container Flowyard listens on
# every address; only the compose file's `ports` lets it out.
# HOME: Flowyard's own (the entrypoint drops root but would leave /root): the PostgreSQL client looks there for a
# client certificate, and UID 10001 may not look into /root (the owner, 2. 12.: "Permission denied").
ENV FLOWYARD_DOCKER=1 \
    HOME=/home/flowyard \
    FLOWYARD_HOST=0.0.0.0 \
    FLOWYARD_PORT=8460 \
    FLOWYARD_DATA_DIR=/data

EXPOSE 8460

# A container that runs but does not answer looks healthy from outside. /healthz answers while the database is being
# chosen too (200), and 503 while Flowyard cannot start (the page that says why).
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('FLOWYARD_PORT', '8460'), timeout=4)"

# The container starts as root for one thing only: to give an empty /data (Docker made it a moment ago, root's) to
# Flowyard's user; then the entrypoint drops root. Through `sh`: a lost executable bit must not stop the container.
ENTRYPOINT ["/bin/sh", "/app/deploy/docker-entrypoint.sh"]
CMD ["python", "run.py"]
