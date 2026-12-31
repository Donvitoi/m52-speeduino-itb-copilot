#!/usr/bin/env bash
# tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command
# Compila e instala a ponte nativa IOBluetooth RFCOMM -> TCP 127.0.0.1:2000
# como LaunchAgent automatico no macOS (zero DriverKit / zero JSSC).
#
# Uso:
#   ./tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command [NOME_DISPOSITIVO_BT] [PORTA_TCP]
# Exemplo:
#   ./tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command BMW328i 2000

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC="$SCRIPT_DIR/m52_bt_bridge.m"
DEVICE_NAME="${1:-BMW328i}"
TCP_PORT="${2:-2000}"

INSTALL_DIR="$HOME/Library/Application Support/M52BluetoothBridge"
BIN_PATH="$INSTALL_DIR/m52_bt_bridge"
LOG_DIR="$HOME/.m52copilot"
LOG_PATH="$LOG_DIR/bt_bridge.log"
CONF_PATH="$HOME/.m52_bt_bridge.conf"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/com.m52.btbridge.plist"
LABEL="com.m52.btbridge"

if [ ! -f "$SRC" ]; then
  echo "ERRO: codigo-fonte nao encontrado em $SRC"
  exit 1
fi

if ! command -v clang >/dev/null 2>&1; then
  echo "ERRO: clang nao encontrado. Instale o Xcode Command Line Tools (xcode-select --install)."
  exit 1
fi

mkdir -p "$INSTALL_DIR" "$LOG_DIR" "$PLIST_DIR"

echo "[1/4] Compilando m52_bt_bridge (IOBluetooth.framework nativo)..."
clang -O2 -Wall -Wextra -fobjc-arc \
  -framework IOBluetooth -framework Foundation \
  "$SRC" -o "$BIN_PATH.new"
mv -f "$BIN_PATH.new" "$BIN_PATH"
chmod 755 "$BIN_PATH"

echo "[2/4] Gravando configuracao local em $CONF_PATH..."
cat > "$CONF_PATH" <<EOF
# Configuracao local do M52 Bluetooth Bridge (nao versionada no git)
DEVICE_NAME=$DEVICE_NAME
TCP_PORT=$TCP_PORT
IDLE_CLOSE_SEC=12
FAIL_COOLDOWN_SEC=3
EOF
chmod 600 "$CONF_PATH"

echo "[3/4] Instalando LaunchAgent ($LABEL)..."
cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$BIN_PATH</string>
    <string>--config</string>
    <string>$CONF_PATH</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ProcessType</key>
  <string>Interactive</string>
  <key>StandardOutPath</key>
  <string>$LOG_PATH</string>
  <key>StandardErrorPath</key>
  <string>$LOG_PATH</string>
</dict>
</plist>
EOF

echo "[4/4] Iniciando servico em segundo plano..."
UID_NUM="$(id -u)"
launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if ! launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
launchctl enable "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$UID_NUM" "$PLIST_PATH"
launchctl kickstart -k "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
sleep 0.6

if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
  echo ""
  echo "OK! M52 Bluetooth Bridge ativo automaticamente em segundo plano."
  echo "  Dispositivo BT : $DEVICE_NAME"
  echo "  Endereco TS    : 127.0.0.1:$TCP_PORT (TCP/IP - WiFi driver)"
  echo "  Log            : $LOG_PATH"
  echo ""
  "$BIN_PATH" --list-paired | grep -iE "Paired|$DEVICE_NAME" || true
else
  echo "AVISO: LaunchAgent nao confirmou inicializacao; verifique $LOG_PATH"
  exit 1
fi
