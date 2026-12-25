# syntax=docker/dockerfile:1
# Customer Desk, the judges' demo (ADR-SEC-025). Its own image: the customers' image never holds it.
#
# Built from the repository root: docker build -f apps/customer-desk/deploy/Dockerfile .
# Base images are pinned by digest, the same ones as deploy/Dockerfile. No secret is baked in.

# The page: the real dashboard's own source with the demo's bar around it (ui/build.mjs), exact lockfile, no
# install scripts. The build stops there when it holds an inline script, a key or an open box for one.
FROM --platform=$BUILDPLATFORM node:24-bookworm-slim@sha256:f3690d9da7fcdea20facb2f14f08cbd0f6e442164d8b4bae44f11e850597b48f AS ui
WORKDIR /ui/apps/dashboard
COPY apps/dashboard/package.json apps/dashboard/package-lock.json apps/dashboard/.npmrc ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY apps/dashboard/ ./
COPY apps/customer-desk/ui/ /ui/apps/customer-desk/ui/
RUN node /ui/apps/customer-desk/ui/build.mjs

FROM ghcr.io/astral-sh/uv:0.8.17@sha256:e4644cb5bd56fdc2c5ea3ee0525d9d21eed1603bccd6a21f887a938be7e85be1 AS uv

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

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS app
RUN groupadd --system --gid 10002 desk \
    && useradd --system --uid 10002 --gid 10002 --home-dir /data --no-create-home --shell /usr/sbin/nologin desk
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/src /app/src
COPY apps/customer-desk/desk/ /app/customer-desk/desk/
COPY --from=ui /ui/apps/customer-desk/web-dist /app/customer-desk/web-dist
RUN mkdir -p /data && chown 10002:10002 /data && chmod 0700 /data
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONPATH=/app/customer-desk \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
USER 10002:10002
# The build fails here if a part the app needs did not reach the image.
RUN python -c "import desk.main; from desk.config import Settings; (Settings().web_folder / 'index.html').read_text()"
EXPOSE 8770
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=2s --retries=3 \
    CMD ["python", "-m", "desk.main", "--health"]
CMD ["python", "-m", "desk.main", "--host", "0.0.0.0"]
