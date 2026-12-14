#!/usr/bin/env python3
"""
colab/colab_offload_mcp.py
MCP stdio server + CLI wrapper exposing the Colab GPU offload worker
(Ollama behind 256-bit Auth Proxy over Tailscale WireGuard) to Antigravity.

Usage:
  .venv/bin/python colab/colab_offload_mcp.py                 # Run MCP stdio server
  .venv/bin/python colab/colab_offload_mcp.py --check-mcp     # Verify MCPServer & tools
  .venv/bin/python colab/colab_offload_mcp.py --cli status    # CLI mode
  .venv/bin/python colab/colab_offload_mcp.py --cli chat --prompt "..."
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

from mcp.server import MCPServer

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from colab.offload_client import ColabOffloadClient, load_colab_config, mask_secret

mcp_server = MCPServer(
    name="m52-colab-offload",
    instructions=(
        "Zero Trust GPU offload worker for BMW M52B28 Speeduino kit. "
        "Use for summarizing large Speeduino files, generating UI/HTML/JS/CSS boilerplate, "
        "documentation, and analyzing MegaLogViewer CSV logs."
    ),
)


def _get_tailscale_summary() -> Dict[str, Any]:
    userspace_sock = Path("/tmp/m52_tailscaled.sock")
    userspace_cli = ROOT_DIR / ".venv" / "bin" / "tailscale"
    if userspace_sock.exists() and userspace_cli.exists():
        try:
            st_res = subprocess.run(
                [str(userspace_cli), f"--socket={userspace_sock}", "status", "--json"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if st_res.returncode == 0 and st_res.stdout.strip():
                st = json.loads(st_res.stdout)
                self_node = st.get("Self") or {}
                ips = self_node.get("TailscaleIPs") or []
                ip4 = next((ip for ip in ips if "." in ip), None)
                peers = []
                for p in (st.get("Peer") or {}).values():
                    h = p.get("HostName") or ""
                    d = (p.get("DNSName") or "").rstrip(".")
                    if "m52" in h.lower() or "colab" in h.lower() or "m52" in d.lower():
                        p_ip = next((ip for ip in (p.get("TailscaleIPs") or []) if "." in ip), None)
                        peers.append(f"{h} ({p_ip}, online={bool(p.get('Online'))})")
                return {
                    "installed": True,
                    "mode": "userspace",
                    "backend_state": st.get("BackendState"),
                    "ip4": ip4,
                    "http_proxy": "http://127.0.0.1:1056",
                    "auth_url": st.get("AuthURL"),
                    "colab_peers": peers,
                }
        except Exception as exc:
            return {"installed": True, "mode": "userspace", "ip4": None, "status": f"error: {exc}"}

    ts_bin = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    if not Path(ts_bin).exists():
        return {"installed": False, "ip4": None, "status": "tailscale binary not found"}
    try:
        ip_res = subprocess.run([ts_bin, "ip", "-4"], capture_output=True, text=True, timeout=5)
        st_res = subprocess.run([ts_bin, "status"], capture_output=True, text=True, timeout=5)
        ip4 = ip_res.stdout.strip().splitlines()[0] if ip_res.returncode == 0 and ip_res.stdout.strip() else None
        peers = [
            line.strip()
            for line in (st_res.stdout or "").splitlines()
            if "m52" in line.lower() or "colab" in line.lower()
        ]
        return {
            "installed": True,
            "mode": "system",
            "ip4": ip4,
            "colab_peers": peers,
            "status_snippet": (st_res.stdout or st_res.stderr).strip()[:400],
        }
    except Exception as exc:
        return {"installed": True, "ip4": None, "status": f"error: {exc}"}


def _build_status_payload() -> Dict[str, Any]:
    ts_info = _get_tailscale_summary()
    try:
        cfg = load_colab_config(require=True)
    except Exception as exc:
        return {
            "configured": False,
            "error": str(exc),
            "tailscale": ts_info,
        }

    client = ColabOffloadClient(config=cfg)
    result: Dict[str, Any] = {
        "configured": True,
        "api_url": cfg.api_url,
        "model": cfg.model,
        "token_preview": mask_secret(cfg.api_key),
        "tailscale": ts_info,
    }
    try:
        ok401, code = client.verify_unauthenticated_401()
        result["zero_trust_401"] = {"ok": ok401, "http_status": code}
        result["health"] = client.health()
        result["available_models"] = client.list_models()
    except Exception as exc:
        result["connection_error"] = str(exc)
    return result


@mcp_server.tool()
def colab_status() -> str:
    """Check Tailscale WireGuard status, Zero Trust HTTP 401 enforcement, /health, and models (never exposes API key)."""
    return json.dumps(_build_status_payload(), indent=2, ensure_ascii=False)


@mcp_server.tool()
def colab_chat(prompt: str, system: str = "", temperature: float = 0.2, max_tokens: int = 4096) -> str:
    """Send an OpenAI-compatible chat completion prompt to the Colab A100/G4 GPU worker."""
    client = ColabOffloadClient()
    res = client.chat(
        messages=prompt,
        system=system or None,
        temperature=temperature,
        max_tokens=max_tokens,
        stream=False,
    )
    meta = f"[model={res.model} | {res.completion_tokens} tok | {res.elapsed_sec:.2f}s | {res.tokens_per_sec:.1f} tok/s]"
    return f"{res.content}\n\n{meta}"


@mcp_server.tool()
def colab_summarize_file(file_path: str, focus: str = "") -> str:
    """Summarize a large Speeduino firmware/reference/doc file using the Colab GPU worker."""
    client = ColabOffloadClient()
    res = client.summarize_file(file_path=file_path, focus=focus)
    meta = f"[model={res.model} | {res.completion_tokens} tok | {res.elapsed_sec:.2f}s | {res.tokens_per_sec:.1f} tok/s]"
    return f"{res.content}\n\n{meta}"


@mcp_server.tool()
def colab_generate_code(task: str, context: str = "", language: str = "html/js/css") -> str:
    """Generate UI boilerplate (HTML/JS/CSS), docs, or helper scripts using the Colab GPU worker."""
    client = ColabOffloadClient()
    res = client.generate_code(task=task, context=context, language=language)
    meta = f"[model={res.model} | {res.completion_tokens} tok | {res.elapsed_sec:.2f}s | {res.tokens_per_sec:.1f} tok/s]"
    return f"{res.content}\n\n{meta}"


@mcp_server.tool()
def colab_analyze_csv(csv_path: str, max_rows: int = 250) -> str:
    """Analyze a MegaLogViewer CSV datalog using the Colab GPU worker."""
    client = ColabOffloadClient()
    res = client.analyze_csv(csv_path=csv_path, max_rows=max_rows)
    meta = f"[model={res.model} | {res.completion_tokens} tok | {res.elapsed_sec:.2f}s | {res.tokens_per_sec:.1f} tok/s]"
    return f"{res.content}\n\n{meta}"


async def _verify_mcp_server() -> int:
    tools = await mcp_server.list_tools()
    names = sorted(t.name for t in tools)
    expected = [
        "colab_analyze_csv",
        "colab_chat",
        "colab_generate_code",
        "colab_status",
        "colab_summarize_file",
    ]
    assert names == expected, f"Expected tools {expected}, got {names}"
    print(f"[PASS] MCPServer '{mcp_server.name}' registered {len(names)} tools: {names}")
    return 0


def _run_cli(args: argparse.Namespace) -> int:
    cmd = args.cli
    if cmd == "status":
        print(colab_status())
        return 0
    if cmd == "chat":
        if not args.prompt:
            raise ValueError("--prompt is required for --cli chat")
        print(colab_chat(args.prompt, system=args.system or "", max_tokens=args.max_tokens))
        return 0
    if cmd == "summarize":
        if not args.file:
            raise ValueError("--file is required for --cli summarize")
        print(colab_summarize_file(args.file, focus=args.focus or ""))
        return 0
    if cmd == "generate":
        if not args.prompt:
            raise ValueError("--prompt is required for --cli generate")
        print(colab_generate_code(args.prompt, context=args.system or "", language=args.language))
        return 0
    if cmd == "analyze-csv":
        if not args.file:
            raise ValueError("--file is required for --cli analyze-csv")
        print(colab_analyze_csv(args.file))
        return 0
    raise ValueError(f"Unsupported --cli command: {cmd}")


def main() -> int:
    parser = argparse.ArgumentParser(description="M52 Colab Offload MCP Server & CLI")
    parser.add_argument("--check-mcp", action="store_true", help="Verify MCPServer tool registration and exit")
    parser.add_argument(
        "--cli",
        choices=["status", "chat", "summarize", "generate", "analyze-csv"],
        default=None,
        help="Run a single tool directly via CLI instead of MCP stdio server",
    )
    parser.add_argument("--prompt", type=str, default=None)
    parser.add_argument("--system", type=str, default=None)
    parser.add_argument("--file", type=str, default=None)
    parser.add_argument("--focus", type=str, default="")
    parser.add_argument("--language", type=str, default="html/js/css")
    parser.add_argument("--max-tokens", type=int, default=4096)
    args = parser.parse_args()

    if args.check_mcp:
        return asyncio.run(_verify_mcp_server())
    if args.cli:
        return _run_cli(args)

    mcp_server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
