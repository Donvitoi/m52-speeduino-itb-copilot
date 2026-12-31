#!/usr/bin/env bash
# tools/macos_bluetooth_bridge/status_bluetooth_m52.command
# Verifica o status do M52 Bluetooth Bridge e testa (somente leitura) a comunicacao
# CRC32 com a Speeduino via 127.0.0.1:2000 (nao escreve nem faz Burn na ECU).

set -euo pipefail

LABEL="com.m52.btbridge"
UID_NUM="$(id -u)"
STATUS_FILE="$HOME/.m52copilot/bt_bridge_status.json"
LOG_FILE="$HOME/.m52copilot/bt_bridge.log"
TCP_PORT="${1:-2000}"

echo "=== M52 Bluetooth Bridge (macOS IOBluetooth -> TCP 127.0.0.1:$TCP_PORT) ==="
if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
  PID="$(launchctl print "gui/$UID_NUM/$LABEL" 2>/dev/null | awk '/pid =/{print $3; exit}')"
  echo "Servico LaunchAgent : ATIVO (PID ${PID:-?})"
else
  echo "Servico LaunchAgent : INATIVO (rode ./tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command)"
fi

if [ -f "$STATUS_FILE" ]; then
  echo ""
  echo "--- Status atual ($STATUS_FILE) ---"
  cat "$STATUS_FILE"
fi

echo ""
echo "--- Teste SOMENTE-LEITURA na Speeduino via 127.0.0.1:$TCP_PORT ---"
python3 - "$TCP_PORT" <<'PY'
import socket, struct, sys, time, zlib

port = int(sys.argv[1])

def crc_frame(payload: bytes) -> bytes:
    return struct.pack(">H", len(payload)) + payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)

def recv_exact(sock: socket.socket, n: int, timeout: float = 4.0) -> bytes:
    sock.settimeout(timeout)
    buf = bytearray()
    deadline = time.monotonic() + timeout
    while len(buf) < n:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        sock.settimeout(rem)
        chunk = sock.recv(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)

def query_crc(sock: socket.socket, payload: bytes, timeout: float = 4.0):
    sock.sendall(crc_frame(payload))
    hdr = recv_exact(sock, 2, timeout)
    if len(hdr) != 2:
        return None, "timeout_hdr"
    (plen,) = struct.unpack(">H", hdr)
    if plen == 0 or plen > 512:
        return None, f"bad_len={plen}"
    body = recv_exact(sock, plen + 4, timeout)
    if len(body) != plen + 4:
        return None, f"timeout_body({len(body)}/{plen+4})"
    p, c = body[:plen], body[plen:]
    (got,) = struct.unpack(">I", c)
    if (zlib.crc32(p) & 0xFFFFFFFF) != got:
        return None, "crc_mismatch"
    return p, "OK"

# Up to 2 tries: 1st connects RFCOMM (~2.5s), 2nd verifies instant warm link
for attempt in (1, 2):
    t0 = time.monotonic()
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=5.0)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception as e:
        print(f"ERRO ao conectar 127.0.0.1:{port}: {e}")
        sys.exit(1)
    try:
        pQ, stQ = query_crc(s, b"Q", timeout=5.0)
        if stQ != "OK" or not pQ or pQ[0] != 0x00:
            s.close()
            if attempt == 1:
                time.sleep(0.5)
                continue
            print(f"ECU nao respondeu via Bluetooth ({stQ}). Verifique se a chave esta ligada e o celular desconectado.")
            sys.exit(2)
        pS, stS = query_crc(s, b"S", timeout=3.0)
        cmd_r = b"r\x00\x30" + struct.pack("<HH", 0, 134)
        ok = 0
        lats = []
        b0 = time.monotonic()
        for _ in range(20):
            ts = time.monotonic()
            pr, str_r = query_crc(s, cmd_r, timeout=2.0)
            if str_r == "OK" and pr and pr[0] == 0x00 and len(pr) == 135:
                ok += 1
                lats.append((time.monotonic() - ts) * 1000.0)
        dt = time.monotonic() - b0
        lats.sort()
        sig = pQ[1:].decode("ascii", errors="replace")
        fw = pS[1:].decode("ascii", errors="replace") if (stS == "OK" and pS) else "?"
        print(f"CONECTADO! (tentativa {attempt}, handshake {(time.monotonic()-t0-dt)*1000:.0f} ms)")
        print(f"  Assinatura : {sig}")
        print(f"  Firmware   : {fw}")
        if lats:
            print(f"  LiveData   : {ok}/20 OK ({ok/dt:.1f} Hz | lat min={lats[0]:.1f}ms med={lats[len(lats)//2]:.1f}ms max={lats[-1]:.1f}ms)")
        s.close()
        sys.exit(0)
    except Exception as e:
        s.close()
        if attempt == 1:
            time.sleep(0.5)
            continue
        print(f"Falha na comunicacao: {e}")
        sys.exit(2)
PY

echo ""
if [ -f "$LOG_FILE" ]; then
  echo "--- Ultimas linhas do log ($LOG_FILE) ---"
  tail -n 12 "$LOG_FILE"
fi
