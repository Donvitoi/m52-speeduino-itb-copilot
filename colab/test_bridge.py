#!/usr/bin/env python3
"""
colab/test_bridge.py
Validates the Zero Trust Tailscale + 256-bit Auth Proxy + Ollama bridge.

Usage:
  .venv/bin/python colab/test_bridge.py              # Live check against .env.colab
  .venv/bin/python colab/test_bridge.py --self-test  # Local mock Auth Proxy check (no Colab needed)
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from colab.offload_client import ColabOffloadClient, load_colab_config, mask_secret


def _check_gitignore() -> None:
    gi = ROOT_DIR / ".gitignore"
    assert gi.exists(), ".gitignore missing at workspace root"
    txt = gi.read_text(encoding="utf-8")
    for required in (".env.colab", "*.pem"):
        assert required in txt, f".gitignore missing '{required}'"
    print("[PASS] .gitignore protects .env.colab and *.pem")


def _print_tailscale_status() -> None:
    userspace_sock = Path("/tmp/m52_tailscaled.sock")
    userspace_cli = ROOT_DIR / ".venv" / "bin" / "tailscale"
    if userspace_sock.exists() and userspace_cli.exists():
        ts_cmd = [str(userspace_cli), f"--socket={userspace_sock}"]
        mode = "userspace"
    else:
        ts_bin = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
        if not Path(ts_bin).exists():
            print("[INFO] Tailscale CLI not found")
            return
        ts_cmd = [ts_bin]
        mode = "system"
    try:
        ip_res = subprocess.run([*ts_cmd, "ip", "-4"], capture_output=True, text=True, timeout=5)
        st_res = subprocess.run([*ts_cmd, "status"], capture_output=True, text=True, timeout=5)
        if ip_res.returncode == 0 and ip_res.stdout.strip():
            print(f"[PASS] Tailscale ({mode}) Mac WireGuard IPv4: {ip_res.stdout.strip().splitlines()[0]}")
        else:
            msg = (ip_res.stderr or ip_res.stdout).strip().splitlines()[0] if (ip_res.stderr or ip_res.stdout).strip() else "disconnected"
            print(f"[INFO] Tailscale ({mode}) status: {msg}")
        if st_res.returncode == 0:
            for line in st_res.stdout.splitlines()[:10]:
                if "m52" in line.lower() or "colab" in line.lower():
                    print(f"[PASS] Tailnet Colab peer visible: {line.strip()}")
    except Exception as exc:
        print(f"[INFO] Tailscale status check skipped: {exc}")


def run_bridge_checks(env_path: Path, skip_tailscale: bool = False) -> int:
    _check_gitignore()

    if not env_path.exists():
        print(f"[FAIL] Config file not found: {env_path}")
        return 1

    cfg = load_colab_config(env_path=env_path, require=True)
    mode = stat.S_IMODE(env_path.stat().st_mode)
    assert mode == 0o600, f"Expected chmod 600 on {env_path}, got {oct(mode)}"
    print(f"[PASS] {env_path.name} permissions strictly 0600 | URL={cfg.api_url} | Token={mask_secret(cfg.api_key)}")

    if not skip_tailscale:
        _print_tailscale_status()

    client = ColabOffloadClient(config=cfg)

    ok_no_auth, code_no_auth = client.verify_unauthenticated_401()
    assert ok_no_auth, f"Expected HTTP 401 on GET /v1/models without Bearer, got {code_no_auth}"
    ok_bad_auth, code_bad_auth = client.verify_invalid_token_401()
    assert ok_bad_auth, f"Expected HTTP 401 on GET /v1/models with invalid Bearer, got {code_bad_auth}"
    ok_chat_401, code_chat_401 = client.verify_unauth_chat_401()
    assert ok_chat_401, f"Expected HTTP 401 on POST /v1/chat/completions without Bearer, got {code_chat_401}"
    print("[PASS] Zero Trust Auth Proxy enforced HTTP 401 on all unauthenticated / invalid-token probes")

    health = client.health()
    assert health.get("status") == "ok", f"Unexpected /health payload: {health}"
    models = client.list_models()
    assert len(models) >= 1, "No models returned from /v1/models"
    print(f"[PASS] /health=ok | /v1/models={models}")

    res_sync = client.chat(
        messages="Responda apenas com: M52_BRIDGE_OK",
        system="Siga exatamente a instrucao do usuario.",
        temperature=0.0,
        max_tokens=32,
        stream=False,
    )
    assert res_sync.content.strip(), "Empty response from non-streaming /v1/chat/completions"
    print(
        f"[PASS] Sync inference OK | model={res_sync.model} | "
        f"tokens={res_sync.completion_tokens} | {res_sync.elapsed_sec:.2f}s | {res_sync.tokens_per_sec:.1f} tok/s"
    )

    res_stream = client.chat(
        messages="Cite em 1 linha o limite de rotacao seguro para catalisador do M52B28 (6650/6800 RPM).",
        temperature=0.1,
        max_tokens=64,
        stream=True,
    )
    assert res_stream.content.strip(), "Empty response from streaming /v1/chat/completions"
    print(
        f"[PASS] Streaming SSE inference OK | model={res_stream.model} | "
        f"tokens={res_stream.completion_tokens} | {res_stream.elapsed_sec:.2f}s | {res_stream.tokens_per_sec:.1f} tok/s"
    )
    print("\nALL ZERO TRUST BRIDGE CHECKS PASSED.")
    return 0


def _run_self_test() -> int:
    import secrets

    expected_token = "selftest_" + secrets.token_hex(24)
    model_name = "gemma4:31b"

    class MockAuthProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def _send_json(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)

        def _authorized(self) -> bool:
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth, f"Bearer {expected_token}"):
                self._send_json(401, {"error": {"message": "Unauthorized", "type": "auth_error"}})
                return False
            return True

        def do_GET(self):
            if not self._authorized():
                return
            if self.path == "/health":
                self._send_json(200, {"status": "ok"})
            elif self.path == "/v1/models":
                self._send_json(200, {"object": "list", "data": [{"id": model_name, "object": "model"}]})
            else:
                self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            if not self._authorized():
                return
            if self.path != "/v1/chat/completions":
                self._send_json(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                self.end_headers()
                chunks = [
                    {"id": "chatcmpl-1", "choices": [{"delta": {"content": "Soft 6650 RPM / "}}]},
                    {"id": "chatcmpl-1", "choices": [{"delta": {"content": "Hard Fuel Cut 6800 RPM."}}]},
                ]
                for c in chunks:
                    payload = f"data: {json.dumps(c)}\n\n".encode("utf-8")
                    self.wfile.write(f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n")
                done = b"data: [DONE]\n\n"
                self.wfile.write(f"{len(done):x}\r\n".encode("ascii") + done + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            else:
                time.sleep(0.02)
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl-sync",
                        "model": model_name,
                        "choices": [{"message": {"role": "assistant", "content": "M52_BRIDGE_OK"}}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 4},
                    },
                )

    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockAuthProxyHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    tmp_dir = Path(tempfile.mkdtemp(prefix="m52_bridge_selftest_"))
    tmp_env = tmp_dir / ".env.colab"
    try:
        tmp_env.write_text(
            f"COLAB_API_URL=http://127.0.0.1:{port}/v1\n"
            f"COLAB_API_KEY={expected_token}\n"
            f"COLAB_MODEL={model_name}\n",
            encoding="utf-8",
        )
        os.chmod(tmp_env, 0o644)  # Intentionally permissive to verify auto-chmod 0600
        return run_bridge_checks(tmp_env, skip_tailscale=True)
    finally:
        srv.shutdown()
        srv.server_close()
        if tmp_env.exists():
            tmp_env.unlink()
        if tmp_dir.exists():
            tmp_dir.rmdir()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Colab Tailscale Zero Trust Bridge")
    parser.add_argument("--env", type=str, default=str(ROOT_DIR / ".env.colab"), help="Path to .env.colab")
    parser.add_argument("--self-test", action="store_true", help="Run against local mock Auth Proxy")
    args = parser.parse_args()

    if args.self_test:
        return _run_self_test()
    return run_bridge_checks(Path(args.env).expanduser().resolve(), skip_tailscale=False)


if __name__ == "__main__":
    raise SystemExit(main())
