#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

open_url() {
  if command -v open >/dev/null 2>&1; then
    open "$1"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$1" >/dev/null 2>&1 || true
  fi
}

if [ ! -x ".venv/bin/uvicorn" ]; then
  echo "[SETUP] Criando ambiente virtual .venv e instalando dependencias (primeira execucao)..."
  python3 -m venv .venv
  ".venv/bin/python" -m pip install --upgrade pip
  ".venv/bin/python" -m pip install -r requirements.txt
fi

if ".venv/bin/python" -c "import socket; s=socket.socket(); s.settimeout(0.3); exit(0 if s.connect_ex(('127.0.0.1', 8080)) == 0 else 1)" 2>/dev/null; then
  echo "M52 Virtual Tuner Co-Pilot v6.2 ja esta rodando em http://127.0.0.1:8080 — abrindo navegador..."
  open_url "http://127.0.0.1:8080"
  exit 0
fi

echo "Iniciando M52 Virtual Tuner Co-Pilot v6.2 em http://127.0.0.1:8080 ..."
(sleep 1.8 && open_url "http://127.0.0.1:8080") &
if command -v caffeinate >/dev/null 2>&1; then
  exec caffeinate -dims ".venv/bin/uvicorn" copilot.web_app:app --host 127.0.0.1 --port 8080
fi
exec ".venv/bin/uvicorn" copilot.web_app:app --host 127.0.0.1 --port 8080
