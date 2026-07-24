# syntax=docker/dockerfile:1
#
# Multi-stage production image for the Weather Forecast Trading Bot.
# Design authority: ADR-005 (docs/adrs/adr-005-postgres-deployment.md).
#
# Why the runtime runs the package from /app/src instead of site-packages:
#   db/postgres_backend.py loads the schema as
#       Path(__file__).parent / "schema.sql"
#   That path only resolves when weather_forecast lives at <root>/src/weather_forecast.
#   So we keep src/ at /app/src and make the package importable via PYTHONPATH=/app/src.
#   (A pure site-packages install would break the postgres backend at first connect —
#   verified: __file__ → /app/src/weather_forecast/db/schema.sql.) The schema file
#   itself is shipped inside src/ — no separate migrations/ directory exists; it was
#   retired in T-060a when the runs/forecasts/markets tables were dropped.
#
# Image size: realized ~590 MB, NOT the <300 MB the T-031 AC originally assumed. The
# dependency floor is load-bearing: scipy (scipy.stats.norm in engine/probabilities.py,
# ~149 MB), numpy (~66 MB), and the Ethereum stack py-clob-client drags in. AC amended
# to <650 MB with justification in docs/TRACKER.md (T-031) + ADR-005 Notes.
#
# Layer-cache notes (why pip used to reinstall on every rebuild):
#   * Pin the base to a patch tag (3.12.13-slim), not the floating 3.12-slim tag.
#     A new digest on 3.12-slim busts FROM and rebuilds apt + pip from scratch.
#   * Install deps BEFORE copying application source, and trim the venv BEFORE
#     COPY src/ — so code-only edits never touch the venv layer.
#   * Use a BuildKit cache mount for pip downloads so even a rare full layer
#     rebuild does not re-download wheels from PyPI.

######## builder ########
# Patch-pinned (not python:3.12-slim) so FROM stays cacheable across rebuilds.
FROM python:3.12.13-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Some wheels (psycopg, numpy, scipy) ship binary builds for slim; keep build-essential
# in the BUILDER only in case a source build is needed. It never reaches the runtime.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

# Isolated venv -> copied wholesale into the runtime layer (clean deps, no gcc).
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install external dependencies — only pyproject.toml is needed for resolution,
# so this layer stays cached across source edits.  A stub package is created so
# `pip install .` (which reads pyproject.toml's [project].dependencies) succeeds;
# the stub and the package itself are removed immediately — the runtime ships
# the real source from /app/src (see header).
COPY pyproject.toml README.md ./
RUN mkdir -p src/weather_forecast && touch src/weather_forecast/__init__.py
# Cache mount keeps downloaded wheels across layer rebuilds (e.g. after a base
# image bump). Do NOT set PIP_NO_CACHE_DIR / --no-cache-dir here or the mount
# is useless.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install . \
 && pip uninstall -y weather-forecast \
 && rm -rf src/

# Trim the venv IN THE BUILDER *before* copying application source so code-only
# changes do not invalidate this layer (and do not force runtime to re-COPY the
# ~500 MB venv). Doing `rm` in a later runtime layer would NOT reclaim space —
# Docker layers are additive.
# NOTE: pytest is pulled transitively by Polymarket's own poly_eip712_structs /
# py_order_utils packages (they mis-declare it as a runtime dep) — left in place.
RUN /opt/venv/bin/pip uninstall -y pip \
 && find /opt/venv -type d -name '__pycache__' -prune -exec rm -rf {} + \
 && find /opt/venv -depth -type d \( -name tests -o -name test \) -exec rm -rf {} + \
 && rm -rf /opt/venv/cache /root/.cache

# Application source last — invalidates only these COPY layers on code edits.
COPY src/        ./src/
COPY config/     ./config/
COPY scripts/    ./scripts/

######## runtime ########
FROM python:3.12.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PATH="/opt/venv/bin:$PATH"

# Non-root user, uid 1000 (ADR-005 §Decision 6).
RUN groupadd --system --gid 1000 app \
 && useradd  --system --uid 1000 --gid app --create-home --home-dir /home/app app

WORKDIR /app

# Runtime dependencies only — no dev tooling (pytest/ruff/mypy), no build-essential.
# Venv already pruned in the builder stage.
COPY --from=builder /opt/venv /opt/venv

# Application source + runtime assets, owned by the non-root user.
# scripts/health.py and config.* load relative to CWD, so WORKDIR=/app is required.
COPY --chown=app:app src/        ./src/
COPY --chown=app:app config/     ./config/
COPY --chown=app:app scripts/    ./scripts/

USER app

# scripts/health.py exits 0 on ready/degraded, 1 on unhealthy (per design.md §6.3).
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "scripts/health.py"]

ENTRYPOINT ["python", "-m", "weather_forecast"]
