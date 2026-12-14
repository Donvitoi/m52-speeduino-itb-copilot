#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

if [ ! -x ".venv/bin/uvicorn" ]; then
  echo "[ERRO] .venv nao encontrado em $DIR/.venv"
  exit 1
fi

echo "Iniciando M52 Virtual Tuner Co-Pilot v3 em http://127.0.0.1:8080 ..."
(sleep 1.8 && open "http://127.0.0.1:8080") &
exec ".venv/bin/uvicorn" copilot.web_app:app --host 127.0.0.1 --port 8080
