#!/usr/bin/env bash
# tools/macos_bluetooth_bridge/desinstalar_bluetooth_mac.command
# Para e remove o LaunchAgent automatico e o binario compilado do M52 Bluetooth Bridge.
# Nao apaga o codigo-fonte do repositorio nem altera o projeto do TunerStudio.

set -euo pipefail

LABEL="com.m52.btbridge"
UID_NUM="$(id -u)"
PLIST_PATH="$HOME/Library/LaunchAgents/$LABEL.plist"
INSTALL_DIR="$HOME/Library/Application Support/M52BluetoothBridge"

echo "Removendo servico $LABEL..."
launchctl bootout "gui/$UID_NUM/$LABEL" >/dev/null 2>&1 || true
rm -f "$PLIST_PATH"
rm -rf "$INSTALL_DIR"

echo "OK! M52 Bluetooth Bridge desinstalado deste Mac."
echo "(Configuracao local ~/.m52_bt_bridge.conf e logs em ~/.m52copilot/ foram preservados.)"
