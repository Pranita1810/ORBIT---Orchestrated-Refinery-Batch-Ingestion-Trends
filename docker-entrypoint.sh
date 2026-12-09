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

MODE="${EDETH_MODE:-desktop}"

if [ "$MODE" = "api" ]; then
  exec uvicorn services.api.main:app --host 0.0.0.0 --port "${EDETH_API_PORT:-8000}"
fi

# Desktop mode: if host X11 DISPLAY is passed, use it directly; else launch Xvfb + Fluxbox + noVNC
if [ -n "${HOST_X11_DISPLAY:-}" ]; then
  export DISPLAY="${HOST_X11_DISPLAY}"
  exec python /app/frontend/main.py
fi

export DISPLAY=":99"
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"
export QT_X11_NO_MITSHM=1

rm -f /tmp/.X99-lock
Xvfb :99 -screen 0 "${EDETH_SCREEN:-1440x900x24}" -ac +extension GLX +render -noreset >/tmp/xvfb.log 2>&1 &
sleep 1
fluxbox >/tmp/fluxbox.log 2>&1 &
x11vnc -display :99 -forever -shared -nopw -rfbport 5900 >/tmp/x11vnc.log 2>&1 &
websockify --web=/usr/share/novnc/ 6080 localhost:5900 >/tmp/novnc.log 2>&1 &

echo "EDETH Studio UI available in browser at http://localhost:6080/vnc.html?autoconnect=true&resize=scale"
exec python /app/frontend/main.py
