#!/usr/bin/env python3
"""Generic privacy and secret scanner for tracked repository files.

Exits non-zero if any unmasked credential, private key, personal home path,
computer name, USB serial identifier, or non-allowed email address is found.
All printed values are masked because CI logs are publicly visible.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys
from typing import Iterable, List, Sequence, Tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent

TEXT_SKIP_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".jar",
    ".zip",
    ".hex",
    ".mlg",
    ".bin",
    ".pkl",
    ".pdf",
)

ALLOWED_HOME_NAMES = frozenset(
    {
        "usuario",
        "user",
        "username",
        "yourname",
        "yourusername",
        "community",
        "where-to-buy",
        "runner",
        "admin",
        "example",
        "owner",
        "alice",
        "bob",
    }
)

ALLOWED_HOST_MARKERS = frozenset({"DESKTOP-PC", "MACBOOK-AIR"})

ALLOWED_EMAIL_DOMAINS = (
    "@users.noreply.github.com",
    "@example.com",
    "@example.org",
)
ALLOWED_EXACT_EMAILS = frozenset(
    {
        "noreply@github.com",
        "speeduino_firmware@speeduino.com",
    }
)

# Synthetic test fixtures intentionally containing fake token-shaped strings.
FAKE_KEY_ALLOWLIST_PATHS = frozenset(
    {
        "tests/test_copilot_suite.py",
        "tests/test_copilot_chaos.py",
    }
)

PATTERNS: Sequence[Tuple[str, re.Pattern[str]]] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("gh_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b")),
    ("cloud_key", re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{35}|ya29\.[0-9A-Za-z_\-]{20,}|AKIA[0-9A-Z]{16})\b")),
    ("api_token", re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{20,}|hf_[A-Za-z0-9]{30,}|xox[baprs]-[A-Za-z0-9\-]{10,})\b")),
    ("vpn_key", re.compile(r"\btskey-[A-Za-z0-9\-]{10,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{15,}\.eyJ[A-Za-z0-9_\-]{15,}")),
    ("custom_key", re.compile(r"\bm52_[A-Za-z0-9]{24,}\b")),
    ("unix_home", re.compile(r"(?:/Users|/home)/([A-Za-z0-9._\-]+)")),
    ("win_home", re.compile(r"(?i)C:\\+Users\\+([A-Za-z0-9._\-]+)")),
    ("hostname_mac", re.compile(r"\b[A-Za-z0-9][A-Za-z0-9\-]*s-MacBook-(?:Air|Pro)\b")),
    ("hostname_win", re.compile(r"\bDESKTOP-[A-Z0-9]{5,}\b")),
    ("usb_serial", re.compile(r"\busbserial-([A-Za-z0-9_]{6,})\b")),
    ("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,10}")),
)


def mask_value(val: str) -> str:
    if len(val) <= 6:
        return "***"
    return f"{val[:2]}***{val[-2:]} (len={len(val)})"


def _is_placeholder(val: str) -> bool:
    u = val.upper()
    return (
        set(val) <= {"X", "x", "0", "*", "_"}
        or "REPLACE_WITH" in u
        or "YOUR_" in u
        or "FAKE" in u
        or "EXAMPLE" in u
        or "DUMMY" in u
        or "TEST-" in u
    )


def scan_text(rel_path: str, text: str) -> List[Tuple[str, int, str, str]]:
    """Returns list of (rel_path, line_no, rule, masked_match)."""
    findings: List[Tuple[str, int, str, str]] = []
    norm = rel_path.replace("\\", "/")
    is_upstream = norm.startswith("speeduino-m52-adv/")
    is_fake_fixture = norm in FAKE_KEY_ALLOWLIST_PATHS

    for line_no, line in enumerate(text.splitlines(), start=1):
        for rule, regex in PATTERNS:
            for match in regex.finditer(line):
                val = match.group(0)
                if rule in ("cloud_key", "api_token", "custom_key", "gh_token") and is_fake_fixture:
                    continue
                if rule == "custom_key" and _is_placeholder(val):
                    continue
                if rule in ("unix_home", "win_home"):
                    user = match.group(1)
                    if user.lower() in ALLOWED_HOME_NAMES or _is_placeholder(user):
                        continue
                if rule in ("hostname_mac", "hostname_win"):
                    if val.upper() in ALLOWED_HOST_MARKERS:
                        continue
                if rule == "usb_serial":
                    serial = match.group(1)
                    if _is_placeholder(serial):
                        continue
                if rule == "email":
                    lower = val.lower()
                    if is_upstream:
                        continue
                    if lower in ALLOWED_EXACT_EMAILS:
                        continue
                    if any(lower.endswith(dom) for dom in ALLOWED_EMAIL_DOMAINS):
                        continue
                findings.append((norm, line_no, rule, mask_value(val)))
    return findings


def tracked_files(root: pathlib.Path) -> List[str]:
    out = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z"],
        stderr=subprocess.DEVNULL,
    )
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def scan_repo(root: pathlib.Path, paths: Iterable[str] | None = None) -> List[Tuple[str, int, str, str]]:
    findings: List[Tuple[str, int, str, str]] = []
    targets = list(paths) if paths is not None else tracked_files(root)
    for rel in targets:
        if rel.lower().endswith(TEXT_SKIP_SUFFIXES):
            continue
        fp = root / rel
        if not fp.is_file():
            continue
        try:
            data = fp.read_bytes()
        except OSError:
            continue
        if b"\x00" in data[:4096]:
            continue
        text = data.decode("utf-8", errors="replace")
        findings.extend(scan_text(rel, text))
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    root = pathlib.Path(argv[0]).resolve() if argv else ROOT
    findings = scan_repo(root)
    if findings:
        for path, line_no, rule, masked in findings:
            print(f"::error file={path},line={line_no}::privacy[{rule}] match={masked}")
        print(f"Privacy check FAILED: {len(findings)} finding(s).")
        return 1
    print("Privacy check OK: 0 findings.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
