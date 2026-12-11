# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Docker files (spec 2026-11-30-flowyard-database-choice-and-docker-design.md; plan 27, Task 4). Docker does not
run in the development container: these read the files; the owner builds the image."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_compose_file_builds_flowyard_alone_with_no_database():
    text = (ROOT / "docker-compose.yml").read_text()
    services = text.split("\nservices:\n", 1)[1]
    names = re.findall(r"^  ([a-z][a-z0-9_-]*):\s*$", services, re.MULTILINE)
    assert names == ["flowyard"]  # no database: the admin chooses one at the first start
    assert re.search(r"^\s+build:", services, re.MULTILINE) and "postgres:" not in text.lower().replace("postgresql", "")
    assert '"${BIND:-127.0.0.1}:${FLOWYARD_PORT:-8460}:8460"' in text
    assert '"${DATA_DIR:-./data}:/data"' in text
    assert 'FLOWYARD_DATABASE_URL: "${FLOWYARD_DATABASE_URL:-}"' in text
    assert "no-new-privileges:true" in text and "restart: unless-stopped" in text


def test_the_dockerfile_runs_flowyard_as_its_own_user_with_no_database():
    text = (ROOT / "Dockerfile").read_text()
    assert re.search(r"^FROM node:24-bookworm-slim AS editor$", text, re.MULTILINE)
    assert re.search(r"^FROM python:3\.13-slim$", text, re.MULTILINE)
    assert "--uid 10001 flowyard" in text and "FLOWYARD_DOCKER=1" in text and "FLOWYARD_DATA_DIR=/data" in text
    assert "FLOWYARD_HOST=0.0.0.0" in text and "EXPOSE 8460" in text and "/healthz" in text
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "FLOWYARD_DATABASE_URL" not in code  # chosen at the first start (a comment may say so)
    for line in re.findall(r"^COPY (?!--from)(.+)$", text, re.MULTILINE):
        for source in line.split()[:-1]:
            assert (ROOT / source).exists(), source


def test_the_build_context_leaves_out_what_it_must():
    kept_out = {line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
                if line.strip() and not line.startswith("#")}
    assert {".git", ".venv", "**/node_modules", "flowyard/static/editor", "tests", "spike", "data"} <= kept_out


def test_the_entrypoint_is_valid_sh_and_drops_root():
    path = ROOT / "deploy" / "docker-entrypoint.sh"
    assert subprocess.run(["sh", "-n", str(path)], capture_output=True, check=False).returncode == 0
    text = path.read_text()
    assert "setpriv --reuid=" in text and "10001" in text and 'exec "$@"' in text


def test_the_env_example_names_every_setting_the_compose_file_reads():
    compose = (ROOT / "docker-compose.yml").read_text()
    example = (ROOT / ".env.example").read_text()
    for name in sorted(set(re.findall(r"\$\{([A-Z_]+)", compose))):
        assert re.search(rf"^#?\s*{name}=", example, re.MULTILINE), name


def test_the_editor_builds_on_any_platform_and_the_image_holds_only_what_runs():
    """Review of plan 27, I2 and M16: vendor/ only on x86_64 (npm skips the missing native parts silently
    elsewhere), the registry otherwise; the runtime gets the application, not the build context."""
    text = (ROOT / "Dockerfile").read_text()
    assert '"$(uname -m)" = "x86_64"' in text and "npm ci --ignore-scripts" in text
    assert "COPY . ." not in text
    copied = " ".join(re.findall(r"^COPY (?!--from)(.+)$", text, re.MULTILINE))
    for needed in ("flowyard/", "run.py", "manage.py", "python-minimum", "deploy/docker-entrypoint.sh"):
        assert needed in copied, needed
    assert "frontend/" not in copied.replace("COPY frontend/", "") or copied.count("frontend/") == 1


def test_flowyard_s_home_is_its_own_so_the_postgresql_client_can_look_in_it():
    """The owner, 2. 12.: PostgreSQL said 'could not open certificate file "/root/.postgresql/postgresql.crt":
    Permission denied': the entrypoint drops root but HOME stayed /root, where libpq looks for a client
    certificate (sslmode prefer) and UID 10001 may not look."""
    text = (ROOT / "Dockerfile").read_text()
    assert "useradd --create-home --uid 10001 flowyard" in text
    assert re.search(r"^\s+HOME=/home/flowyard(\s|\\|$)", text, re.MULTILINE), "HOME of the image"


def test_the_docker_hub_compose_file_takes_the_image_and_is_the_same_service_otherwise():
    """1.0.0 (as Jellyscope): Flowyard from the ready-made image on Docker Hub, nothing built; the same service as
    docker-compose.yml otherwise (its ports, settings and ./data)."""
    hub = (ROOT / "docker-compose.hub.yml").read_text()
    built = (ROOT / "docker-compose.yml").read_text()
    assert "image: speedfirecze/flowyard:latest" in hub and "build:" not in hub
    service = lambda text: text[text.index("    container_name:"):]  # noqa: E731 - what follows the image
    assert service(hub) == service(built)
    readme = (ROOT / "README.md").read_text()
    assert "SpeeDFireCZE/Flowyard/main/docker-compose.hub.yml" in readme and "linux/arm64" in readme


def test_the_image_holds_a_pg_dump_for_postgresql_17_and_18():
    """The owner, 11. 12. 2026: a backup of a PostgreSQL 18 server said "pg_dump of PostgreSQL 18 or newer is not
    installed": Debian's client is 17, and pg_dump must be at least the server's major version (backup_engines.pg_tool
    takes the oldest that is). PostgreSQL's own apt repository gives the newer ones, its key checked by its sha256
    (its fingerprint B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8, checked when it was written down)."""
    text = (ROOT / "Dockerfile").read_text()
    assert re.search(r'^ARG PG_CLIENTS="17 18"$', text, re.MULTILINE)
    assert "https://apt.postgresql.org/pub/repos/apt" in text and "-pgdg main" in text
    assert "0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76" in text and "sha256sum -c" in text
    assert "signed-by=" in text and "postgresql-client-%s" in text
