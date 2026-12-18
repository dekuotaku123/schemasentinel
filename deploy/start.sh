#!/bin/sh
# Container entry point: migrate the application database, register the demo repository, serve API + UI on $PORT.
set -eu
cd /app/backend
python -m app.database.init
python -m app.database.seed
# Single process on purpose: the LLM switch and the job queue live in this process.
exec uvicorn app.main:app_factory --factory --host 0.0.0.0 --port "${PORT:-8000}" --workers 1 \
     --proxy-headers --forwarded-allow-ips='*' --no-server-header
