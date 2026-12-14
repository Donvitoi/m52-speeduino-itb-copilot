#!/usr/bin/env python3
"""
colab/offload_client.py
Zero Trust OpenAI-compatible client for the Colab GPU worker (Ollama + 256-bit Auth Proxy)
reachable over Tailscale WireGuard (http://100.x.y.z:8000/v1 or https://<host>.ts.net/v1).

Security guarantees:
- Reads COLAB_API_URL, COLAB_API_KEY, COLAB_MODEL from .env.colab (or COLAB_ENV_FILE / env).
- Enforces chmod 0600 on .env.colab when present.
- Never logs or embeds COLAB_API_KEY in exceptions or outputs.
"""

from __future__ import annotations

import argparse
import csv
import ipaddress
import json
import os
import socket
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = ROOT_DIR / ".env.colab"
USERSPACE_HTTP_PROXY = "http://127.0.0.1:1056"
_TAILNET_CIDR = ipaddress.ip_network("100.64.0.0/10")


def _is_tailscale_host(url: str) -> bool:
    if not url:
        return False
    host = (urlparse(url).hostname or "").strip().lower()
    if not host:
        return False
    if host.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip in _TAILNET_CIDR
    except ValueError:
        return False


def _detect_userspace_proxy(api_url: str, configured_proxy: str = "") -> Optional[str]:
    cfg_p = configured_proxy.strip()
    if cfg_p.lower() in ("none", "off", "direct"):
        return None
    if cfg_p:
        return cfg_p
    if _is_tailscale_host(api_url):
        try:
            with socket.create_connection(("127.0.0.1", 1056), timeout=0.2):
                return USERSPACE_HTTP_PROXY
        except OSError:
            return None
    return None


def mask_secret(token: str) -> str:
    """Return a non-sensitive masked preview of a token for logs."""
    if not token:
        return "<empty>"
    if len(token) <= 8:
        return f"***({len(token)} chars)"
    return f"{token[:6]}...({len(token)} chars)"


def _normalize_urls(raw_url: str) -> Tuple[str, str]:
    """Return (api_base_ending_with_v1, origin_without_v1)."""
    url = raw_url.strip().rstrip("/")
    if not url:
        return "", ""
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid COLAB_API_URL: '{raw_url}'")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        api_base = f"{origin}{path}"
    elif path:
        api_base = f"{origin}{path}/v1"
    else:
        api_base = f"{origin}/v1"
    return api_base, origin


def _parse_env_file(path: Path) -> Dict[str, str]:
    vals: Dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
            v = v[1:-1]
        vals[k] = v
    return vals


def enforce_env_permissions(path: Path) -> None:
    """Ensure .env.colab has 0600 permissions (owner read/write only)."""
    if path.exists():
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            os.chmod(path, 0o600)


@dataclass
class ColabConfig:
    api_url: str
    origin_url: str
    api_key: str
    model: str
    env_path: Optional[Path] = None
    proxy_url: Optional[str] = None

    @property
    def is_configured(self) -> bool:
        return bool(self.api_url and self.api_key and self.model)


def load_colab_config(env_path: Optional[Path | str] = None, require: bool = True) -> ColabConfig:
    """Load Colab Zero Trust config from .env.colab and/or OS environment."""
    chosen: Optional[Path] = None
    if env_path is not None:
        chosen = Path(env_path).expanduser().resolve()
    elif os.environ.get("COLAB_ENV_FILE"):
        chosen = Path(os.environ["COLAB_ENV_FILE"]).expanduser().resolve()
    elif DEFAULT_ENV_PATH.exists():
        chosen = DEFAULT_ENV_PATH

    file_vals: Dict[str, str] = {}
    if chosen is not None and chosen.exists():
        enforce_env_permissions(chosen)
        file_vals = _parse_env_file(chosen)

    raw_url = file_vals.get("COLAB_API_URL") or os.environ.get("COLAB_API_URL", "")
    api_key = file_vals.get("COLAB_API_KEY") or os.environ.get("COLAB_API_KEY", "")
    model = file_vals.get("COLAB_MODEL") or os.environ.get("COLAB_MODEL", "")
    raw_proxy = file_vals.get("COLAB_HTTP_PROXY") or os.environ.get("COLAB_HTTP_PROXY", "")

    if require and (not raw_url or not api_key):
        raise FileNotFoundError(
            "Colab Zero Trust config missing. Provide .env.colab with COLAB_API_URL, "
            "COLAB_API_KEY and COLAB_MODEL (see .env.colab.example)."
        )

    api_base, origin = _normalize_urls(raw_url) if raw_url else ("", "")
    proxy_url = _detect_userspace_proxy(api_base, raw_proxy)
    return ColabConfig(
        api_url=api_base,
        origin_url=origin,
        api_key=api_key.strip(),
        model=model.strip() or "gemma4:31b",
        env_path=chosen,
        proxy_url=proxy_url,
    )


@dataclass
class ChatResult:
    content: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    elapsed_sec: float
    tokens_per_sec: float
    streamed: bool = False


class ColabOffloadClient:
    """Synchronous OpenAI-compatible HTTP client for Ollama behind the 256-bit Auth Proxy."""

    def __init__(
        self,
        config: Optional[ColabConfig] = None,
        env_path: Optional[Path | str] = None,
        timeout: Optional[httpx.Timeout] = None,
    ):
        self.config = config or load_colab_config(env_path=env_path, require=True)
        self.timeout = timeout or httpx.Timeout(connect=15.0, read=300.0, write=30.0, pool=15.0)

    def _auth_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }

    def _new_client(self) -> httpx.Client:
        return httpx.Client(timeout=self.timeout, follow_redirects=False, proxy=self.config.proxy_url)

    def verify_unauthenticated_401(self) -> Tuple[bool, int]:
        """Verify GET /v1/models without Authorization returns HTTP 401."""
        with self._new_client() as client:
            resp = client.get(f"{self.config.api_url}/models")
        return resp.status_code == 401, resp.status_code

    def verify_invalid_token_401(self) -> Tuple[bool, int]:
        """Verify GET /v1/models with an invalid Bearer token returns HTTP 401."""
        with self._new_client() as client:
            resp = client.get(
                f"{self.config.api_url}/models",
                headers={"Authorization": "Bearer invalid_zero_trust_probe"},
            )
        return resp.status_code == 401, resp.status_code

    def verify_unauth_chat_401(self) -> Tuple[bool, int]:
        """Verify POST /v1/chat/completions without Authorization returns HTTP 401."""
        with self._new_client() as client:
            resp = client.post(
                f"{self.config.api_url}/chat/completions",
                json={"model": self.config.model, "messages": [{"role": "user", "content": "ping"}]},
            )
        return resp.status_code == 401, resp.status_code

    def health(self) -> Dict[str, Any]:
        """Call /health WITH Bearer token (Auth Proxy enforces auth before /health)."""
        with self._new_client() as client:
            resp = client.get(
                f"{self.config.origin_url}/health",
                headers={"Authorization": f"Bearer {self.config.api_key}"},
            )
        if resp.status_code != 200:
            raise RuntimeError(f"/health returned HTTP {resp.status_code}: {resp.text[:300]}")
        return resp.json()

    def list_models(self) -> List[str]:
        """Return model IDs from /v1/models."""
        with self._new_client() as client:
            resp = client.get(
                f"{self.config.api_url}/models",
                headers={"Authorization": f"Bearer {self.config.api_key}"},
            )
        if resp.status_code != 200:
            raise RuntimeError(f"/v1/models returned HTTP {resp.status_code}: {resp.text[:300]}")
        payload = resp.json()
        data = payload.get("data", [])
        return [item["id"] for item in data if isinstance(item, dict) and "id" in item]

    @staticmethod
    def _build_messages(
        messages: List[Dict[str, str]] | str,
        system: Optional[str] = None,
    ) -> List[Dict[str, str]]:
        built: List[Dict[str, str]] = []
        if system:
            built.append({"role": "system", "content": system})
        if isinstance(messages, str):
            built.append({"role": "user", "content": messages})
        else:
            built.extend(messages)
        return built

    def stream_chat(
        self,
        messages: List[Dict[str, str]] | str,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
    ) -> Iterator[str]:
        """Stream assistant text chunks over SSE from /v1/chat/completions."""
        chosen_model = model or self.config.model
        payload = {
            "model": chosen_model,
            "messages": self._build_messages(messages, system=system),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        with self._new_client() as client:
            with client.stream(
                "POST",
                f"{self.config.api_url}/chat/completions",
                headers=self._auth_headers(),
                json=payload,
            ) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", errors="ignore")[:300]
                    raise RuntimeError(f"Streaming chat failed (HTTP {resp.status_code}): {body}")
                for line in resp.iter_lines():
                    if not line:
                        continue
                    text = line.strip()
                    if not text.startswith("data:"):
                        continue
                    data_str = text[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        yield piece

    def chat(
        self,
        messages: List[Dict[str, str]] | str,
        model: Optional[str] = None,
        system: Optional[str] = None,
        temperature: float = 0.2,
        max_tokens: int = 4096,
        stream: bool = False,
    ) -> ChatResult:
        """Execute chat completion (non-streaming or streaming) and report tok/s."""
        chosen_model = model or self.config.model
        t0 = time.perf_counter()

        if stream:
            parts: List[str] = []
            for piece in self.stream_chat(
                messages=messages,
                model=chosen_model,
                system=system,
                temperature=temperature,
                max_tokens=max_tokens,
            ):
                parts.append(piece)
            elapsed = max(1e-6, time.perf_counter() - t0)
            content = "".join(parts)
            approx_tokens = max(1, int(round(len(content.split()) * 1.3))) if content.strip() else 0
            return ChatResult(
                content=content,
                model=chosen_model,
                prompt_tokens=0,
                completion_tokens=approx_tokens,
                elapsed_sec=elapsed,
                tokens_per_sec=approx_tokens / elapsed,
                streamed=True,
            )

        payload = {
            "model": chosen_model,
            "messages": self._build_messages(messages, system=system),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        with self._new_client() as client:
            resp = client.post(
                f"{self.config.api_url}/chat/completions",
                headers=self._auth_headers(),
                json=payload,
            )
        elapsed = max(1e-6, time.perf_counter() - t0)
        if resp.status_code != 200:
            raise RuntimeError(f"Chat completion failed (HTTP {resp.status_code}): {resp.text[:300]}")

        data = resp.json()
        choices = data.get("choices") or []
        content = ""
        if choices:
            msg = choices[0].get("message") or {}
            content = msg.get("content") or ""
        usage = data.get("usage") or {}
        prompt_tok = int(usage.get("prompt_tokens") or 0)
        comp_tok = int(usage.get("completion_tokens") or 0)
        if comp_tok <= 0 and content.strip():
            comp_tok = max(1, int(round(len(content.split()) * 1.3)))
        return ChatResult(
            content=content,
            model=data.get("model") or chosen_model,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
            elapsed_sec=elapsed,
            tokens_per_sec=comp_tok / elapsed,
            streamed=False,
        )

    def summarize_file(self, file_path: str, focus: str = "", max_chars: int = 48000) -> ChatResult:
        """Offload summarization of a large Speeduino/firmware/doc file to the Colab GPU."""
        p = Path(file_path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"File not found: {p}")
        text = p.read_text(encoding="utf-8", errors="ignore")
        truncated = len(text) > max_chars
        excerpt = text[:max_chars]
        focus_note = f"Foco especifico: {focus}\n" if focus else ""
        prompt = (
            f"Resuma tecnicamente o arquivo `{p.name}` ({len(text)} chars"
            f"{', truncado para os primeiros ' + str(max_chars) + ' chars' if truncated else ''}).\n"
            f"{focus_note}"
            "Liste simbolos principais, dependencias, configuracoes criticas e pontos de atencao em bullets objetivos.\n\n"
            f"```\n{excerpt}\n```"
        )
        return self.chat(
            messages=prompt,
            system="Voce e um engenheiro embarcado especialista em Speeduino, ATmega2560 e BMW M52B28 ITB.",
            temperature=0.1,
            max_tokens=2048,
        )

    def generate_code(self, task: str, context: str = "", language: str = "html/js/css") -> ChatResult:
        """Offload UI boilerplate, JS/CSS/HTML, docs, or helper tests to the Colab GPU."""
        prompt = (
            f"Linguagem/Alvo: {language}\n"
            f"Tarefa: {task}\n"
        )
        if context:
            prompt += f"\nContexto tecnico:\n{context}\n"
        prompt += "\nRetorne codigo limpo, completo e pronto para producao sem placeholders."
        return self.chat(
            messages=prompt,
            system="Voce e um engenheiro full-stack senior especializado em interfaces automotivas escuras de telemetria.",
            temperature=0.2,
            max_tokens=4096,
        )

    def analyze_csv(self, csv_path: str, max_rows: int = 250) -> ChatResult:
        """Offload MegaLogViewer CSV analysis to the Colab GPU using compact sampled statistics."""
        p = Path(csv_path).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"CSV not found: {p}")
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        if not lines:
            raise ValueError(f"Empty CSV: {p}")

        header_idx = next((i for i, l in enumerate(lines[:15]) if "RPM" in l and ("Time" in l or "TPS" in l)), 0)
        header_line = lines[header_idx]
        delim = "\t" if "\t" in header_line else (";" if ";" in header_line else ",")
        data_lines = lines[header_idx:]
        reader = csv.DictReader(data_lines, delimiter=delim)
        rows = list(reader)

        if not rows:
            raise ValueError(f"No data rows parsed from CSV: {p}")

        stride = max(1, len(rows) // max_rows)
        sampled = rows[::stride][:max_rows]
        cols = list(rows[0].keys())[:24]
        sample_csv = delim.join(cols) + "\n" + "\n".join(
            delim.join(str(r.get(c, "")) for c in cols) for r in sampled[:60]
        )
        prompt = (
            f"Analise este datalog MegaLogViewer do BMW E36 M52B28 ITB (Etanol, escape com catalisador, "
            f"Soft Limit 6650 RPM, Hard Fuel Cut 6800 RPM).\n"
            f"Arquivo: {p.name} | Total linhas: {len(rows)} | Colunas: {', '.join(cols)}\n\n"
            f"Amostra ({min(60, len(sampled))} linhas representativas):\n```csv\n{sample_csv}\n```\n\n"
            "Entregue: (1) qualidade de AFR vs alvo em carga/cruzeiro/lenta, (2) possiveis zonas pobres >65% load, "
            "(3) comportamento de CLT/IAT/bateria e (4) sugestoes objetivas para ITB switchpoint e X-Tau."
        )
        return self.chat(
            messages=prompt,
            system="Voce e um calibrador de injecao programavel especialista em Speeduino e motores BMW M52 com ITBs.",
            temperature=0.15,
            max_tokens=2048,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="M52 Zero Trust Colab Offload Client")
    parser.add_argument("--env", type=str, default=None, help="Path to .env.colab")
    parser.add_argument("--health", action="store_true", help="Check /health and Zero Trust 401")
    parser.add_argument("--models", action="store_true", help="List available models")
    parser.add_argument("--prompt", type=str, default=None, help="Send chat prompt")
    parser.add_argument("--system", type=str, default=None, help="Optional system prompt")
    parser.add_argument("--file", type=str, default=None, help="Summarize file")
    parser.add_argument("--stream", action="store_true", help="Stream tokens to stdout")
    parser.add_argument("--max-tokens", type=int, default=2048)
    args = parser.parse_args()

    client = ColabOffloadClient(env_path=args.env)

    if args.health:
        ok401, code = client.verify_unauthenticated_401()
        h = client.health()
        print(json.dumps({"unauth_401": ok401, "unauth_code": code, "health": h}, indent=2))
        return 0 if ok401 else 1

    if args.models:
        print(json.dumps({"models": client.list_models()}, indent=2))
        return 0

    if args.file:
        res = client.summarize_file(args.file)
        print(res.content)
        print(f"\n[{res.model} | {res.completion_tokens} tok | {res.elapsed_sec:.2f}s | {res.tokens_per_sec:.1f} tok/s]", file=sys.stderr)
        return 0

    if args.prompt:
        if args.stream:
            for chunk in client.stream_chat(args.prompt, system=args.system, max_tokens=args.max_tokens):
                sys.stdout.write(chunk)
                sys.stdout.flush()
            print()
            return 0
        res = client.chat(args.prompt, system=args.system, max_tokens=args.max_tokens)
        print(res.content)
        print(f"\n[{res.model} | {res.completion_tokens} tok | {res.elapsed_sec:.2f}s | {res.tokens_per_sec:.1f} tok/s]", file=sys.stderr)
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
