# syntax=docker/dockerfile:1.7
# echo-tunes: one small image with Python, yt-dlp and Deno (yt-dlp needs a JavaScript
# runtime to read YouTube). Runs as a non-root user; all state lives in /data.

# Every image is pinned to an exact digest (Dependabot updates tag and digest together).

FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv
FROM denoland/deno:bin-2.9.10@sha256:dcadea25f8b10026c9242f00d966e51563ef3adaee5d25cc9d2ae416835980c6 AS deno

# The web app (web/) is built here; only its output reaches the image, never Node or node_modules.
# Node's version matches web/.nvmrc. The output doesn't depend on the CPU, so it's built once on
# the build machine's own platform (no emulated arm64 npm build in multi-arch releases).
FROM --platform=$BUILDPLATFORM node:24.24.0-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY web ./
RUN npm run build

FROM python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY README.md LICENSE hatch_build.py ./
COPY src ./src
COPY --from=web /src/src/echo_tunes/web/dist ./src/echo_tunes/web/dist
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-editable

FROM python:3.15.3-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
ARG VERSION=dev
LABEL org.opencontainers.image.title="echo-tunes" \
      org.opencontainers.image.description="Self-hosted Alexa skill that plays YouTube Music on your Echo" \
      org.opencontainers.image.source="https://github.com/denzilrdz/echo-tunes" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

COPY --from=deno /deno /usr/local/bin/deno
COPY --from=build /app/.venv /app/.venv
RUN useradd --system --uid 10001 --home-dir /data --no-create-home echotunes \
    && mkdir -p /data && chown echotunes /data

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # Fewer malloc arenas: stops glibc from holding on to freed memory across threads.
    MALLOC_ARENA_MAX=2 \
    DENO_DIR=/data/deno \
    XDG_CACHE_HOME=/data/cache \
    ECHO_TUNES_DATA_DIR=/data \
    # The dashboard must listen on all interfaces inside the container so its port can be
    # published; the compose files publish it on localhost (or tailnet-only) only.
    ECHO_TUNES_DASHBOARD_HOST=0.0.0.0

USER echotunes
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,sys,urllib.request; port=os.environ.get('ECHO_TUNES_PORT','8080'); sys.exit(urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=4).status != 200)"]
ENTRYPOINT ["echo-tunes"]
CMD ["serve"]
