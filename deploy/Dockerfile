# syntax=docker/dockerfile:1
# Agent Zaaheen's self-host image (ADR-044): the core and the dashboard page in one container.
#
# Built from the repository root by compose.yaml (or CI): docker build -f deploy/Dockerfile .
# Only the files named in deploy/Dockerfile.dockerignore reach the build: no settings, keys or docs.
# Every base image is pinned by digest; move a digest only on purpose (Rulebook §4).
# No secret is baked in: the database password arrives as a Compose secret file at start, the vault master key is
# made on the first start inside the app data volume (/data).

# ---- 1. The dashboard page: a plain Vite build, exact lockfile, no install scripts. Its output is the same
# files on every processor, so it is built on the build machine's own (no emulation for the arm64 image).
FROM --platform=$BUILDPLATFORM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS ui
WORKDIR /ui
COPY apps/dashboard/package.json apps/dashboard/package-lock.json apps/dashboard/.npmrc ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY apps/dashboard/ ./
RUN npx vite build

# ---- 2. uv, only to install the locked Python packages.
FROM ghcr.io/astral-sh/uv:0.8.17@sha256:e4644cb5bd56fdc2c5ea3ee0525d9d21eed1603bccd6a21f887a938be7e85be1 AS uv

# ---- 3. The Python packages: exactly uv.lock, no development tools.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

# ---- 4. What runs: Python, the packages, the code, the built page, and age for backups.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS app
# age seals backups with a passphrase the owner types (tools/bundle_backup.py); Debian's signed package.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends age \
    && rm -rf /var/lib/apt/lists/*
# One user that is not root; its id is fixed so the volumes keep their owner across updates.
RUN groupadd --system --gid 10001 agentzaaheen \
    && useradd --system --uid 10001 --gid 10001 --home-dir /data/home --no-create-home \
       --shell /usr/sbin/nologin agentzaaheen
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/src /app/src
COPY tools /app/tools
COPY --from=ui /ui/dist /app/apps/dashboard/dist
# A new volume takes these folders (and their owner) from the image: /data keeps the keys and logs,
# /backup-work is where a backup is put together and taken apart.
RUN mkdir -p /data/home /data/keys /data/logs /backup-work \
    && chown -R 10001:10001 /data /backup-work \
    && chmod 0700 /data /data/keys /backup-work
# The release number (1.2.3), given by the release workflow from its tag; empty in a local build. Every
# backup records it, so a restore can refuse a backup made by a newer version (tools/bundle_backup.py).
ARG AGENTZAAHEEN_VERSION=
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/data/home \
    AGENTZAAHEEN_VERSION=$AGENTZAAHEEN_VERSION
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=10s --start-period=180s --start-interval=3s --retries=3 \
    CMD ["python", "-m", "tools.bundle_start", "--health"]
CMD ["python", "-m", "tools.bundle_start"]
