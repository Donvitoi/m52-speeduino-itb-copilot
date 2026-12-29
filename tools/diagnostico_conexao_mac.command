#!/usr/bin/env bash
# tools/diagnostico_conexao_mac.command
# Coletor SOMENTE-LEITURA de diagnostico USB/Serial/TunerStudio/Co-Pilot no macOS.
# Uso:
#   ./tools/diagnostico_conexao_mac.command [INICIO] [FIM]
# Padrao (quedas de 28-29/dez/2026):
#   "2026-12-28 23:10:00" "2026-12-29 00:40:00"

set -u

START_TS="${1:-2026-12-28 23:10:00}"
END_TS="${2:-2026-12-29 00:40:00}"
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/m52_diag_usb_${STAMP}.XXXXXX")"
ZIP_PATH="$HOME/Desktop/m52_diagnostico_usb_${STAMP}.zip"

cleanup() {
  rm -rf "$OUT_DIR"
}
trap cleanup EXIT

echo "Coletando diagnostico USB/Serial (somente leitura)..."
echo "Janela: $START_TS -> $END_TS"

{
  echo "=== SISTEMA ==="
  date
  uname -a
  command -v sw_vers >/dev/null 2>&1 && sw_vers
  echo "Janela solicitada: $START_TS -> $END_TS"
} > "$OUT_DIR/00_sistema.txt" 2>&1

echo "[1/6] Portas seriais (/dev/cu.* e /dev/tty.*)..."
ls -la /dev/cu.* /dev/tty.* > "$OUT_DIR/01_portas_seriais.txt" 2>&1 || true

echo "[2/6] Arvore USB (ioreg -p IOUSB)..."
if command -v ioreg >/dev/null 2>&1; then
  ioreg -p IOUSB -l -w 0 > "$OUT_DIR/02_ioreg_usb.txt" 2>&1 || true
else
  echo "ioreg indisponivel (fora do macOS)." > "$OUT_DIR/02_ioreg_usb.txt"
fi

echo "[3/6] Logs do sistema macOS (USB/Serial/CDC/FTDI/CH340/PL2303)..."
if command -v log >/dev/null 2>&1; then
  log show --style syslog --start "$START_TS" --end "$END_TS" \
    --predicate 'eventMessage CONTAINS[c] "usb" OR eventMessage CONTAINS[c] "serial" OR eventMessage CONTAINS[c] "cdc" OR eventMessage CONTAINS[c] "ftdi" OR eventMessage CONTAINS[c] "ch34" OR eventMessage CONTAINS[c] "tty" OR eventMessage CONTAINS[c] "usbmodem" OR process CONTAINS[c] "usb"' \
    > "$OUT_DIR/03_macos_usb_log.txt" 2>&1 || true
else
  echo "Comando 'log show' indisponivel (fora do macOS)." > "$OUT_DIR/03_macos_usb_log.txt"
fi

echo "[4/6] Energia / suspensao USB (pmset -g log, ultimas 300 linhas)..."
if command -v pmset >/dev/null 2>&1; then
  pmset -g > "$OUT_DIR/04_pmset_atual.txt" 2>&1 || true
  pmset -g log 2>&1 | tail -n 300 > "$OUT_DIR/04_pmset_log_tail.txt" || true
else
  echo "pmset indisponivel (fora do macOS)." > "$OUT_DIR/04_pmset_log_tail.txt"
fi

echo "[5/6] Log do M52 Co-Pilot (~/.m52copilot/copilot_session.log)..."
if [ -f "$HOME/.m52copilot/copilot_session.log" ]; then
  cp "$HOME/.m52copilot/copilot_session.log" "$OUT_DIR/05_copilot_session.log" 2>/dev/null || true
else
  echo "copilot_session.log nao encontrado em $HOME/.m52copilot/" > "$OUT_DIR/05_copilot_session.log"
fi

echo "[6/6] Logs do TunerStudio (TunerStudioAppDebug*, profundidade limitada)..."
mkdir -p "$OUT_DIR/06_tunerstudio"
find "$HOME" -maxdepth 3 \( -name "TunerStudioAppDebug*" -o -name "TunerStudio*.log" \) -type f 2>/dev/null | head -n 20 | while IFS= read -r f; do
  base="$(echo "$f" | sed 's|/|_|g' | sed 's|^_||')"
  tail -n 1500 "$f" > "$OUT_DIR/06_tunerstudio/${base}.tail.txt" 2>/dev/null || true
done

mkdir -p "$HOME/Desktop"
if command -v zip >/dev/null 2>&1; then
  (cd "$OUT_DIR" && zip -r "$ZIP_PATH" . >/dev/null)
  echo ""
  echo "Pronto! Envie este arquivo para analise:"
  echo "  $ZIP_PATH"
else
  TAR_PATH="$HOME/Desktop/m52_diagnostico_usb_${STAMP}.tar.gz"
  tar -czf "$TAR_PATH" -C "$OUT_DIR" .
  echo ""
  echo "zip indisponivel; gerado tar.gz:"
  echo "  $TAR_PATH"
fi
