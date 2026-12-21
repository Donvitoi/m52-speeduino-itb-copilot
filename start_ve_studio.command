#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
if ! python3 -c 'import sys; sys.exit(not (3,10) <= sys.version_info[:2] <= (3,13))'; then
  echo 'Instale Python 3.10 a 3.13 com venv.' >&2
  exit 1
fi
version=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
root=".venv/studio-$version"
py="$root/bin/python"
if [ ! -x "$py" ] || ! "$py" -m pip --version >/dev/null 2>&1; then
  python3 -m venv "$root" || { echo 'Verifique se o Python tem venv e pip.' >&2; exit 1; }
fi
if ! "$py" -c 'from PySide6.QtWidgets import QApplication' 2>/dev/null; then
  "$py" -m pip install -r requirements-studio.txt
fi
exec "$py" -m copilot.ve_studio
