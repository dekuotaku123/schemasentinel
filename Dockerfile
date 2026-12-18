# SchemaSentinel: API + built UI + PostgreSQL 16 server binaries for the disposable sandbox, in one image.
# The application database is external (DATABASE_URL). The LLM is external and optional (OLLAMA_BASE_URL, admin switch).

# ---------- UI ----------
FROM node:22-bookworm-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- runtime ----------
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# PostgreSQL 16 server binaries (initdb/pg_ctl) for the sandbox, from the official PGDG repository. No cluster or service is created:
# the sandbox makes its own throw-away clusters at run time.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git \
 && install -d /usr/share/postgresql-common/pgdg /etc/postgresql-common \
 && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && echo "create_main_cluster = false" > /etc/postgresql-common/createcluster.conf \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16 \
 && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

# initdb refuses to run as root, and the app should not run as root anyway
RUN useradd --create-home --uid 10001 app
WORKDIR /app

COPY backend/pyproject.toml backend/
COPY backend/app backend/app
RUN pip install -e backend

COPY backend/alembic.ini backend/
COPY backend/migrations backend/migrations
COPY demo-repository demo-repository
COPY --from=ui /ui/dist frontend/dist
COPY deploy/start.sh deploy/start.sh
RUN chmod +x deploy/start.sh && chown -R app:app /app

USER app
ENV SS_PG_BIN_DIR=/usr/lib/postgresql/16/bin \
    SS_SANDBOX_BACKEND=local \
    SS_SANDBOX_TMP=/tmp \
    AGENT_MODE=deterministic \
    SS_LLM_ENABLED=0 \
    SS_EXPOSE_LLM_URL=0 \
    OLLAMA_TIMEOUT_SECONDS=180 \
    PORT=8000
EXPOSE 8000
CMD ["/app/deploy/start.sh"]
