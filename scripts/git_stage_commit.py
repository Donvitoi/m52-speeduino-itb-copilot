#!/usr/bin/env python3
"""
scripts/git_stage_commit.py
Pure-Python Git helper built on dulwich (does not require Xcode CLT /usr/bin/git).
Enforces Zero Trust secret scanning before staging or committing.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Iterable, List

try:
    from dulwich import porcelain
    from dulwich.repo import Repo
except ImportError:  # pragma: no cover - optional when importing scanner only
    porcelain = None  # type: ignore[assignment]
    Repo = None  # type: ignore[assignment]

ROOT_DIR = Path(__file__).resolve().parent.parent
AUTHOR = b"Donvitoi <58854285+Donvitoi@users.noreply.github.com>"

DENY_EXACT = {
    ".env",
    ".env.colab",
    ".github_token",
    ".DS_Store",
}
DENY_PREFIXES = (
    ".git/",
    ".venv/",
    ".pio/",
    ".tailscale_state/",
    "speeduino-m52-adv/.pio/",
    "speeduino-m52-adv/.git/",
)
DENY_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".crt",
    ".token",
    ".state",
    ".orig",
    ".bak",
    ".bkup",
    ".log",
    ".pyc",
    ".pyo",
)
ALLOWLISTED_IDENTIFIERS = {
    b"m52_pazi88_mega2560_sim_unittest",
    b"m52_pazi88_stm32f407_future",
}
SECRET_PATTERNS = [
    re.compile(rb"m52_[A-Za-z0-9_-]{24,}"),
    re.compile(rb"tskey-auth-[A-Za-z0-9_-]+"),
    re.compile(rb"ghp_[A-Za-z0-9]{20,}"),
    re.compile(rb"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(rb"gho_[A-Za-z0-9]{20,}"),
    re.compile(rb"AIza[0-9A-Za-z_-]{35}"),
    re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
]


def _is_denied(rel_path: str) -> bool:
    if rel_path in DENY_EXACT:
        return True
    if any(rel_path.startswith(pref) for pref in DENY_PREFIXES):
        return True
    if "/__pycache__/" in f"/{rel_path}/":
        return True
    if rel_path.endswith(DENY_SUFFIXES):
        return True
    if "_authkey" in rel_path or Path(rel_path).name.startswith(".env.") and Path(rel_path).name != ".env.colab.example":
        return True
    return False


def _scan_for_secrets(rel_path: str, abs_path: Path) -> None:
    if Path(rel_path).name == ".env.colab.example":
        return
    try:
        data = abs_path.read_bytes()
    except OSError:
        return
    if b"\x00" in data[:4096]:
        return
    for pat in SECRET_PATTERNS:
        for m in pat.finditer(data):
            if m.group(0) in ALLOWLISTED_IDENTIFIERS:
                continue
            raise RuntimeError(f"Zero Trust block: potential secret detected in '{rel_path}'")


def _collect_trackable_files() -> List[str]:
    files: List[str] = []
    for p in sorted(ROOT_DIR.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT_DIR).as_posix()
        if _is_denied(rel):
            continue
        _scan_for_secrets(rel, p)
        files.append(rel)
    return files


def _require_dulwich() -> None:
    if porcelain is None or Repo is None:
        raise RuntimeError("dulwich is required for git_stage_commit repository operations")


def cmd_init() -> int:
    _require_dulwich()
    if not (ROOT_DIR / ".git").exists():
        repo = Repo.init(str(ROOT_DIR))
        cfg = repo.get_config()
        cfg.set((b"user",), b"name", b"Donvitoi")
        cfg.set((b"user",), b"email", b"58854285+Donvitoi@users.noreply.github.com")
        cfg.write_to_path()
        repo.refs.set_symbolic_ref(b"HEAD", b"refs/heads/main")
        print(f"[OK] Initialized Git repository on branch 'main' at {ROOT_DIR}")
    else:
        print(f"[OK] Git repository already initialized at {ROOT_DIR}")
    return 0


def cmd_commit(message: str, paths: Iterable[str] | None = None) -> int:
    _require_dulwich()
    if not (ROOT_DIR / ".git").exists():
        cmd_init()
    repo = Repo(str(ROOT_DIR))
    if paths:
        rel_list = []
        for raw in paths:
            p = (ROOT_DIR / raw).resolve()
            rel = p.relative_to(ROOT_DIR).as_posix()
            if _is_denied(rel):
                raise RuntimeError(f"Zero Trust block: refused to stage '{rel}'")
            if p.is_file():
                _scan_for_secrets(rel, p)
                rel_list.append(rel)
    else:
        rel_list = _collect_trackable_files()

    if not rel_list:
        print("[INFO] Nothing to stage.")
        return 0

    porcelain.add(repo, paths=[str(ROOT_DIR / r) for r in rel_list])
    commit_id = porcelain.commit(repo, message=message.encode("utf-8"), author=AUTHOR, committer=AUTHOR)
    print(f"[OK] Committed {len(rel_list)} file(s): {commit_id.decode('ascii')[:8]} - {message}")
    return 0


def cmd_status() -> int:
    _require_dulwich()
    repo = Repo(str(ROOT_DIR))
    st = porcelain.status(repo)
    print("Staged:", st.staged)
    print("Unstaged:", [p.decode("utf-8", errors="ignore") for p in st.unstaged])
    print("Untracked:", st.untracked)
    return 0


def cmd_log(max_entries: int = 10) -> int:
    _require_dulwich()
    repo = Repo(str(ROOT_DIR))
    if b"HEAD" not in repo.refs or repo.refs[b"HEAD"] not in repo.object_store:
        print("(no commits yet)")
        return 0
    walker = repo.get_walker(max_entries=max_entries)
    for entry in walker:
        c = entry.commit
        msg = c.message.decode("utf-8", errors="replace").strip().splitlines()[0]
        print(f"{c.id.decode('ascii')[:8]} {msg}")
    return 0


def cmd_push(remote: str = "origin", branch: str = "main") -> int:
    _require_dulwich()
    repo = Repo(str(ROOT_DIR))
    cfg = repo.get_config()
    url = cfg.get((b"remote", remote.encode("utf-8")), b"url").decode("utf-8")
    refspec = f"refs/heads/{branch}:refs/heads/{branch}".encode("utf-8")
    res = porcelain.push(repo, remote_location=url, refspecs=[refspec])
    head_sha = repo.refs[f"refs/heads/{branch}".encode("utf-8")].decode("ascii")[:8]
    print(f"[OK] Pushed {branch} ({head_sha}) -> {url}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Pure-Python Dulwich Git helper")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    c_p = sub.add_parser("commit")
    c_p.add_argument("-m", "--message", required=True)
    c_p.add_argument("paths", nargs="*")
    sub.add_parser("status")
    sub.add_parser("log")
    p_p = sub.add_parser("push")
    p_p.add_argument("--remote", default="origin")
    p_p.add_argument("--branch", default="main")
    args = parser.parse_args()

    if args.cmd == "init":
        return cmd_init()
    if args.cmd == "commit":
        return cmd_commit(args.message, args.paths or None)
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "log":
        return cmd_log()
    if args.cmd == "push":
        return cmd_push(args.remote, args.branch)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
