# Oxpecker — edge-deployed equipment intelligence agent.
#
# Multi-stage build: the HMI (Vue/Vite) is compiled with Node, then the
# static dist is copied into a slim Python runtime image together with the
# oxpecker package. Result: a single image, no node in the runtime layer,
# workspace data lives entirely in a mounted volume.
#
# Build (from the repository root, where this Dockerfile lives):
#   docker build -t oxpecker:latest .
#
# Multi-arch: this build is amd64+arm64 clean (all pip deps publish aarch64
# wheels; node/python base images are multi-arch). CI builds both platforms
# via buildx+QEMU — see .github/workflows/edge-image.yml. There is deliberately
# no apt package in the runtime stage, so no dpkg arch branching is needed.
#
# Run:
#   docker run -d --name oxpecker \
#     -p 8000:8000 \
#     -v /var/lib/oxpecker:/data \
#     -v ./config.json:/app/config.json:ro \
#     oxpecker:latest

# ---------------------------------------------------------------- stage 1 --
FROM node:20-alpine AS hmi-build
WORKDIR /build
COPY hmi/package*.json ./
RUN npm ci --no-audit --no-fund
COPY hmi/ ./
RUN npm run build

# ---------------------------------------------------------------- stage 2 --
FROM python:3.11-slim AS runtime

# Unbuffered logs (journalctl/docker logs), no pycache churn on edge disks.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install the package first so Docker layer caching keeps deps across code
# edits; nanobot-ai pulls the SDK, the rest are oxpecker's direct deps.
COPY pyproject.toml ./pyproject.toml
# pyproject declares `readme = "README.md"` — hatchling reads it at build time,
# so it must be present before `pip install .` or the metadata step fails.
COPY README.md ./README.md
COPY oxpecker ./oxpecker
COPY nanobot.runtime.json ./nanobot.runtime.json
RUN pip install .

# Static HMI bundle from stage 1 — served by FastAPI at "/".
COPY --from=hmi-build /build/dist ./hmi/dist
# The bundle lives outside site-packages; the resolver checks this path first.
ENV OXPECKER_HMI_DIST=/app/hmi/dist

# Built-in fallback config: a bare `docker run` (no config bind-mount — the
# CI smoke test and first-try evaluations) boots the demo press line (8 OPC UA
# assets fed by the in-container simulator, demo mode, no PIN) instead of
# dying on FileNotFoundError before the web server ever binds. Production
# deployments bind-mount their own config over this path, so the fallback
# never ships real settings.
COPY config.demo.json ./config.json

# Press-line simulator + entrypoint: the entrypoint spawns the simulator on
# loopback when the active config is the demo one, so the zero-config demo
# exercises the REAL OPC UA ingest path (same as a deployed plant connection).
COPY simulation ./simulation
COPY docker/entrypoint.py ./entrypoint.py

# Default workspace INSIDE the container; mount a volume here (or point
# --workspace elsewhere) so snapshots/reports/knowledge survive restarts.
# /app/sessions: nanobot's SessionManager creates its session tree under the
# process CWD — pre-create it owned by the runtime user or a non-root boot
# dies with PermissionError: /app/sessions.
RUN mkdir -p /data /app/sessions && useradd --system --uid 10001 --no-create-home oxpecker \
    && chown oxpecker:oxpecker /data /app/sessions
USER oxpecker
ENV OXPECKER_WORKSPACE=/data

EXPOSE 8000

# Health check: the honest /api/health endpoint (degraded while the scheduler
# warms up is still a valid HTTP response — this only checks process liveness).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; \
    sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status < 500 else 1)"

# config.json is bind-mounted (see compose / unit docs). The entrypoint
# starts the demo simulator when needed, then runs `oxpecker web` (not
# `serve`: the headless supervisor loop takes no --host/--port).
CMD ["python", "/app/entrypoint.py"]
