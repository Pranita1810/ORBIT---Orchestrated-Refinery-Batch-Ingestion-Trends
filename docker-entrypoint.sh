#!/usr/bin/env bash
set -euo pipefail

cd /app

# Ensure default runtime directories and core/.env exist on fresh clone
mkdir -p \
  /app/engines/transformer/extractors/raw_parquets \
  /app/engines/transformer/extractors/etl_loaded \
  /app/engines/pipeline/ariflow_services/dags \
  /app/engines/pipeline/ariflow_services/logs \
  /app/engines/pipeline/ariflow_services/plugins \
  /app/pipeline/config \
  /app/user/deliverables/reports \
  /app/user/deliverables/exports \
  /app/user/inputs/metadata \
  /app/user/inputs/staging

if [ ! -f /app/core/.env ] && [ -f /app/core/.env.example ]; then
  cp /app/core/.env.example /app/core/.env
fi

MODE="${EDETH_MODE:-api}"

if [ "$MODE" = "api" ]; then
  exec uvicorn services.api.main:app --host 0.0.0.0 --port "${EDETH_API_PORT:-8000}"
fi

# Native X11 desktop window mode (requires host X11 DISPLAY / X server)
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"
export QT_X11_NO_MITSHM=1
exec python /app/frontend/main.py
