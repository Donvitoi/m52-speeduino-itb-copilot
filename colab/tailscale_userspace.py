#!/usr/bin/env python3
"""
colab/tailscale_userspace.py
Terminal-only Tailscale userspace-networking manager for macOS (bypasses Tailscale.app GUI/VPN).
Runs .venv/bin/tailscaled in userspace mode with local HTTP proxy (127.0.0.1:1056) and SOCKS5 (127.0.0.1:1055).

Usage:
  .venv/bin/python colab/tailscale_userspace.py start
  .venv/bin/python colab/tailscale_userspace.py login [--hostname m52-macbook] [--authkey tskey-...]
  .venv/bin/python colab/tailscale_userspace.py status
  .venv/bin/python colab/tailscale_userspace.py stop
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
TS_BIN = ROOT_DIR / ".venv" / "bin" / "tailscale"
TSD_BIN = ROOT_DIR / ".venv" / "bin" / "tailscaled"
TS_SOCK = Path("/tmp/m52_tailscaled.sock")
TS_STATE_DIR = ROOT_DIR / ".tailscale_state"
TS_STATE_FILE = TS_STATE_DIR / "tailscaled.state"
TS_LOG_FILE = Path("/tmp/m52_tailscaled.log")
HTTP_PROXY_ADDR = "127.0.0.1:1056"
SOCKS5_ADDR = "127.0.0.1:1055"

AUTH_URL_RE = re.compile(r"https://login\.tailscale\.com/\S+")


def _tcp_listening(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _run_ts(args: List[str], timeout: float = 12.0) -> subprocess.CompletedProcess[str]:
    if not TS_BIN.exists():
        raise FileNotFoundError(f"tailscale CLI not found at {TS_BIN}")
    return subprocess.run(
        [str(TS_BIN), f"--socket={TS_SOCK}", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _get_status_json() -> Optional[Dict[str, Any]]:
    if not TS_SOCK.exists() or not TS_BIN.exists():
        return None
    try:
        res = _run_ts(["status", "--json"], timeout=5.0)
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception:
        return None
    return None


def cmd_start() -> int:
    if not TSD_BIN.exists() or not TS_BIN.exists():
        raise FileNotFoundError(f"Missing userspace binaries in {ROOT_DIR / '.venv' / 'bin'}")

    TS_STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(TS_STATE_DIR, 0o700)

    if _get_status_json() is not None and _tcp_listening("127.0.0.1", 1056):
        if TS_STATE_FILE.exists():
            os.chmod(TS_STATE_FILE, 0o600)
        print(f"[OK] tailscaled userspace already running (socket={TS_SOCK}, proxy={HTTP_PROXY_ADDR})")
        return 0

    if TS_SOCK.exists():
        try:
            TS_SOCK.unlink()
        except OSError:
            pass

    log_f = open(TS_LOG_FILE, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(TSD_BIN),
            "--tun=userspace-networking",
            f"--state={TS_STATE_FILE}",
            f"--socket={TS_SOCK}",
            f"--outbound-http-proxy-listen={HTTP_PROXY_ADDR}",
            f"--socks5-server={SOCKS5_ADDR}",
        ],
        stdout=log_f,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    log_f.close()

    deadline = time.monotonic() + 10.0
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = TS_LOG_FILE.read_text(encoding="utf-8", errors="ignore")[-1200:] if TS_LOG_FILE.exists() else ""
            raise RuntimeError(f"tailscaled exited early (rc={proc.returncode}):\n{tail}")
        if TS_SOCK.exists() and _tcp_listening("127.0.0.1", 1056):
            ready = True
            break
        time.sleep(0.25)

    if not ready:
        tail = TS_LOG_FILE.read_text(encoding="utf-8", errors="ignore")[-1200:] if TS_LOG_FILE.exists() else ""
        raise TimeoutError(f"Timed out waiting for tailscaled socket/proxy:\n{tail}")

    if TS_STATE_FILE.exists():
        os.chmod(TS_STATE_FILE, 0o600)

    print(f"[OK] tailscaled userspace started (pid={proc.pid}, socket={TS_SOCK}, proxy=http://{HTTP_PROXY_ADDR})")
    return 0


def _format_status(st: Optional[Dict[str, Any]], extra_auth_url: Optional[str] = None) -> Dict[str, Any]:
    if not st:
        return {
            "running": False,
            "backend_state": "Stopped",
            "http_proxy": f"http://{HTTP_PROXY_ADDR}" if _tcp_listening("127.0.0.1", 1056) else None,
            "auth_url": extra_auth_url,
            "ip4": None,
            "peers": [],
        }

    self_node = st.get("Self") or {}
    ips = self_node.get("TailscaleIPs") or []
    ip4 = next((ip for ip in ips if "." in ip), None)
    auth_url = st.get("AuthURL") or extra_auth_url

    peers = []
    for p in (st.get("Peer") or {}).values():
        p_ips = p.get("TailscaleIPs") or []
        p_ip4 = next((ip for ip in p_ips if "." in ip), None)
        peers.append({
            "hostname": p.get("HostName") or "",
            "dns_name": (p.get("DNSName") or "").rstrip("."),
            "ip4": p_ip4,
            "online": bool(p.get("Online")),
        })

    return {
        "running": True,
        "backend_state": st.get("BackendState") or "Unknown",
        "self_dns": (self_node.get("DNSName") or "").rstrip("."),
        "ip4": ip4,
        "http_proxy": f"http://{HTTP_PROXY_ADDR}" if _tcp_listening("127.0.0.1", 1056) else None,
        "auth_url": auth_url,
        "peers": peers,
    }


def cmd_login(hostname: str = "m52-macbook", authkey: str = "") -> int:
    cmd_start()
    up_args = [
        "up",
        f"--hostname={hostname}",
        "--accept-dns=false",
        "--accept-routes=false",
    ]
    if authkey.strip():
        up_args.append(f"--authkey={authkey.strip()}")
        timeout_s = 30.0
    else:
        up_args.append("--timeout=8s")
        timeout_s = 12.0

    captured_url: Optional[str] = None
    try:
        res = _run_ts(up_args, timeout=timeout_s)
        combined = f"{res.stdout}\n{res.stderr}"
    except subprocess.TimeoutExpired as exc:
        combined = f"{exc.stdout or ''}\n{exc.stderr or ''}"

    m = AUTH_URL_RE.search(combined)
    if m:
        captured_url = m.group(0)

    if TS_STATE_FILE.exists():
        os.chmod(TS_STATE_FILE, 0o600)

    st = _get_status_json()
    summary = _format_status(st, extra_auth_url=captured_url)
    print(json.dumps(summary, indent=2))
    return 0


def cmd_status() -> int:
    st = _get_status_json()
    summary = _format_status(st)
    print(json.dumps(summary, indent=2))
    return 0 if summary["running"] else 1


def cmd_stop() -> int:
    subprocess.run(["pkill", "-f", str(TS_SOCK)], stderr=subprocess.DEVNULL)
    time.sleep(0.3)
    if TS_SOCK.exists():
        try:
            TS_SOCK.unlink()
        except OSError:
            pass
    print("[OK] tailscaled userspace stopped.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Terminal-only Tailscale userspace daemon manager")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start")
    login_p = sub.add_parser("login")
    login_p.add_argument("--hostname", default="m52-macbook")
    login_p.add_argument("--authkey", default="")
    sub.add_parser("status")
    sub.add_parser("stop")
    args = parser.parse_args()

    if args.cmd == "start":
        return cmd_start()
    if args.cmd == "login":
        return cmd_login(hostname=args.hostname, authkey=args.authkey)
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "stop":
        return cmd_stop()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
