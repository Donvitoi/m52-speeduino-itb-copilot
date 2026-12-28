#!/usr/bin/env python3
"""
scripts/preflight_car_check.py

Automated pre-flight release gatekeeper for BMW E36 328i M52B28 ITB
(Speeduino 2025.01.7 M52 v3, Pazi88 MS41 rev 1.3, ATmega2560).

Properties:
  - 100% Python 3 stdlib (runs on /usr/bin/python3 or venv without extra packages)
  - 100% read-only (never mutates repository files; patch tests run in TemporaryDirectory)
  - Zero physical serial port access, zero network access
  - Fail-closed: exit 1 if any executed check fails
  - release_ready=True ONLY in full mode (no --fast / --skip-simavr / --skip-gates) with 0 failures
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent

HEX_FILENAME = "speeduino_m52_202501.7_pazi88.hex"
BUILD_HEX_REL = "speeduino-m52-adv/.pio/build/m52_pazi88_mega2560/firmware.hex"
BASELINE_REL = "scripts/gates/memory_baseline.json"
MANIFEST_REL = "dist/RELEASE_SHA256.txt"
PATCH_REL = "patches/speeduino_202501.7_m52_v3.patch"
INI_REL = "dist/speeduino_m52_adv.ini"
COMMS_LEGACY_REL = "speeduino-m52-adv/speeduino/comms_legacy.cpp"
KOEO_DOC_REL = "docs/KOEO_ZERO_STIM_CHECKLIST.md"

RELEASE_BANNER = "=== LIBERADO PARA FLASH NO CARRO (PROSSIGA PARA O CHECKLIST KOEO) ==="

MAX_SRAM_LIMIT = 7520
MIN_FREE_SRAM_LIMIT = 672
MAX_M52_STATE_LIMIT = 32
MAX_FLASH_LIMIT = 228556

UPSTREAM_14_FILES: Tuple[str, ...] = (
    "platformio.ini",
    "speeduino/auxiliaries.cpp",
    "speeduino/board_avr2560.cpp",
    "speeduino/board_avr2560.h",
    "speeduino/comms.cpp",
    "speeduino/comms_legacy.cpp",
    "speeduino/corrections.cpp",
    "speeduino/engineProtection.cpp",
    "speeduino/globals.cpp",
    "speeduino/globals.h",
    "speeduino/init.cpp",
    "speeduino/logger.cpp",
    "speeduino/logger.h",
    "speeduino/sensors.cpp",
    "speeduino/speeduino.ino",
    "speeduino/utilities.cpp",
)

MIRROR_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("firmware/m52_advanced.h", "speeduino-m52-adv/speeduino/m52_advanced.h"),
    ("firmware/m52_advanced.cpp", "speeduino-m52-adv/speeduino/m52_advanced.cpp"),
    ("dist/speeduino_m52_adv.ini", "speeduino-m52-adv/reference/speeduino_m52_adv.ini"),
    ("dist/veal_m52_preset.json", "tunerstudio/veal_m52_preset.json"),
    ("dist/M52_StageA_All_Settings.msqpart", "tunes/M52_StageA_All_Settings.msqpart"),
)

RELEASE_MANIFEST_FILES: Tuple[str, ...] = (
    "dist/M52_StageA_All_Settings.msqpart",
    "dist/M52_StageA_ReadyToRun.msq",
    "dist/M52_StageB_ITB_Blended.msq",
    "dist/speeduino_m52_202501.7_pazi88.hex",
    "dist/speeduino_m52_adv.ini",
    "dist/veal_m52_preset.json",
    "patches/speeduino_202501.7_m52_v3.patch",
    "tunerstudio/M52-CoPilot.jar",
)

ALLOWLISTED_IDENTIFIERS = frozenset(
    {
        b"m52_pazi88_mega2560_sim_unittest",
        b"m52_pazi88_stm32f407_future",
    }
)

DENY_EXACT = frozenset({".env", ".env.colab", ".github_token", ".DS_Store"})
DENY_PREFIXES: Tuple[str, ...] = (
    ".git/",
    ".venv/",
    ".pio/",
    ".tailscale_state/",
    "speeduino-m52-adv/.pio/",
    "speeduino-m52-adv/.git/",
)
FORBIDDEN_SECRET_SUFFIXES: Tuple[str, ...] = (".pem", ".key", ".p12", ".crt", ".token")
IGNORED_NONTRACKABLE_SUFFIXES: Tuple[str, ...] = (
    ".state",
    ".orig",
    ".bak",
    ".bkup",
    ".log",
    ".pyc",
    ".pyo",
)

SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[bytes]], ...] = (
    ("m52_token", re.compile(rb"m52_[A-Za-z0-9_-]{24,}")),
    ("tailscale_authkey", re.compile(rb"tskey-auth-[A-Za-z0-9_-]+")),
    ("github_pat_classic", re.compile(rb"ghp_[A-Za-z0-9]{20,}")),
    ("github_pat_fine", re.compile(rb"github_pat_[A-Za-z0-9_]{20,}")),
    ("github_oauth", re.compile(rb"gho_[A-Za-z0-9]{20,}")),
    ("google_api_key", re.compile(rb"AIza[0-9A-Za-z_-]{35}")),
    ("openai_secret_key", re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}")),
    ("private_key_header", re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)

_MANIFEST_LINE_RE = re.compile(r"^([0-9a-f]{64})  (.+)$")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _strict_int(val: Any) -> Optional[int]:
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return val


def _make_result(
    check_id: str,
    errors: Sequence[str],
    warnings: Sequence[str] = (),
    details: str = "",
    status: Optional[str] = None,
) -> Dict[str, Any]:
    st = status if status is not None else ("FAIL" if errors else "PASS")
    return {
        "id": check_id,
        "status": st,
        "details": details,
        "errors": list(errors),
        "warnings": list(warnings),
    }


def _pick_python() -> str:
    venv_py = Path.home() / ".venvs" / "speeduino-pio" / "bin" / "python"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def _tail(text: str, max_lines: int = 20) -> str:
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    return "\n".join(lines[-max_lines:])


def validate_memory_baseline(
    baseline_path: Path,
    expected_hex_sha: Optional[str] = None,
) -> Tuple[List[str], Dict[str, Any]]:
    errors: List[str] = []
    metrics: Dict[str, Any] = {
        "sram_bytes": None,
        "free_sram_bytes": None,
        "m52_state_bytes": None,
        "hex_sha256": "",
    }
    if not baseline_path.is_file():
        return [f"memory_baseline.json ausente: {baseline_path}"], metrics
    try:
        doc = json.loads(baseline_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"memory_baseline.json JSON invalido: {exc}"], metrics
    if not isinstance(doc, dict):
        return ["memory_baseline.json raiz deve ser objeto JSON"], metrics

    limits = doc.get("limits")
    base = doc.get("baseline")
    total_sram = _strict_int(doc.get("total_sram_bytes"))
    if not isinstance(limits, dict) or not isinstance(base, dict):
        return ["memory_baseline.json sem secoes 'limits' ou 'baseline'"], metrics

    max_sram = _strict_int(limits.get("max_sram_bytes"))
    min_free = _strict_int(limits.get("min_free_sram_bytes"))
    max_state = _strict_int(limits.get("max_m52_state_bytes"))
    max_flash = _strict_int(limits.get("max_flash_bytes"))

    if max_sram is None or max_sram > MAX_SRAM_LIMIT:
        errors.append(f"limits.max_sram_bytes invalido ({max_sram}; exigido <= {MAX_SRAM_LIMIT})")
    if min_free is None or min_free < MIN_FREE_SRAM_LIMIT:
        errors.append(f"limits.min_free_sram_bytes invalido ({min_free}; exigido >= {MIN_FREE_SRAM_LIMIT})")
    if max_state is None or max_state > MAX_M52_STATE_LIMIT:
        errors.append(f"limits.max_m52_state_bytes invalido ({max_state}; exigido <= {MAX_M52_STATE_LIMIT})")
    if max_flash is None or max_flash > MAX_FLASH_LIMIT:
        errors.append(f"limits.max_flash_bytes invalido ({max_flash}; exigido <= {MAX_FLASH_LIMIT})")

    sram_b = _strict_int(base.get("sram_bytes"))
    free_b = _strict_int(base.get("free_sram_bytes"))
    flash_b = _strict_int(base.get("flash_bytes"))
    state_b = _strict_int(base.get("m52_state_bytes"))
    base_sha = base.get("hex_sha256")

    metrics["sram_bytes"] = sram_b
    metrics["free_sram_bytes"] = free_b
    metrics["m52_state_bytes"] = state_b
    if isinstance(base_sha, str):
        metrics["hex_sha256"] = base_sha

    eff_max_sram = min(max_sram, MAX_SRAM_LIMIT) if max_sram is not None else MAX_SRAM_LIMIT
    eff_min_free = max(min_free, MIN_FREE_SRAM_LIMIT) if min_free is not None else MIN_FREE_SRAM_LIMIT
    eff_max_state = min(max_state, MAX_M52_STATE_LIMIT) if max_state is not None else MAX_M52_STATE_LIMIT
    eff_max_flash = min(max_flash, MAX_FLASH_LIMIT) if max_flash is not None else MAX_FLASH_LIMIT

    if sram_b is None or sram_b < 0 or sram_b > eff_max_sram:
        errors.append(f"baseline.sram_bytes fora do teto ({sram_b}; max {eff_max_sram})")
    if free_b is None or free_b < eff_min_free:
        errors.append(f"baseline.free_sram_bytes abaixo do piso ({free_b}; min {eff_min_free})")
    if total_sram is not None and sram_b is not None and free_b is not None:
        if sram_b + free_b != total_sram:
            errors.append(f"baseline sram+free ({sram_b}+{free_b}) != total_sram_bytes ({total_sram})")
    if state_b is None or state_b < 0 or state_b > eff_max_state:
        errors.append(f"baseline.m52_state_bytes fora do teto ({state_b}; max {eff_max_state})")
    if flash_b is None or flash_b < 0 or flash_b > eff_max_flash:
        errors.append(f"baseline.flash_bytes fora do teto ({flash_b}; max {eff_max_flash})")
    if not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", base_sha):
        errors.append("baseline.hex_sha256 ausente ou formato SHA-256 invalido")
    elif expected_hex_sha and base_sha != expected_hex_sha:
        errors.append(
            f"baseline.hex_sha256 ({base_sha[:12]}...) != dist .hex ({expected_hex_sha[:12]}...)"
        )
    return errors, metrics


def verify_release_sha256(manifest_path: Path, root: Path = ROOT) -> List[str]:
    errors: List[str] = []
    if not manifest_path.is_file():
        return [f"Manifesto SHA-256 ausente: {manifest_path}"]
    try:
        lines = manifest_path.read_text(encoding="utf-8").splitlines()
    except Exception as exc:
        return [f"Erro lendo manifesto {manifest_path}: {exc}"]

    seen: Dict[str, str] = {}
    root_resolved = root.resolve()
    for lineno, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        m = _MANIFEST_LINE_RE.fullmatch(raw)
        if not m:
            errors.append(f"RELEASE_SHA256.txt:{lineno}: formato invalido (esperado '<64-hex>  <path>')")
            continue
        digest, rel = m.group(1), m.group(2)
        if rel in seen:
            errors.append(f"RELEASE_SHA256.txt:{lineno}: caminho duplicado '{rel}'")
            continue
        if rel.startswith("/") or ".." in Path(rel).parts:
            errors.append(f"RELEASE_SHA256.txt:{lineno}: caminho inseguro '{rel}'")
            continue
        target = (root / rel).resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError:
            errors.append(f"RELEASE_SHA256.txt:{lineno}: caminho fora do repositorio '{rel}'")
            continue
        seen[rel] = digest
        if not target.is_file():
            errors.append(f"RELEASE_SHA256.txt:{lineno}: arquivo ausente '{rel}'")
            continue
        actual = _sha256_file(target)
        if actual != digest:
            errors.append(
                f"RELEASE_SHA256.txt:{lineno}: SHA-256 divergente em '{rel}' "
                f"(esperado {digest[:12]}..., obtido {actual[:12]}...)"
            )

    missing = [rel for rel in RELEASE_MANIFEST_FILES if rel not in seen]
    for rel in missing:
        errors.append(f"RELEASE_SHA256.txt: artefato obrigatorio ausente '{rel}'")
    return errors


def check_release_artifacts(
    root: Path = ROOT,
    require_build_hex: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    errors: List[str] = []
    warnings: List[str] = []
    dist_dir = root / "dist"
    dist_hex_sha = ""

    if not dist_dir.is_dir():
        errors.append(f"Diretorio dist/ ausente: {dist_dir}")
    else:
        hex_files = sorted(dist_dir.glob("*.hex"))
        if len(hex_files) != 1 or hex_files[0].name != HEX_FILENAME:
            names = [p.name for p in hex_files]
            errors.append(
                f"dist/ deve conter exatamente 1 .hex ('{HEX_FILENAME}'), encontrado: {names}"
            )
        else:
            dist_hex_sha = _sha256_file(hex_files[0])

    build_hex = root / BUILD_HEX_REL
    if build_hex.is_file():
        build_sha = _sha256_file(build_hex)
        if dist_hex_sha and build_sha != dist_hex_sha:
            errors.append(
                f"dist/{HEX_FILENAME} ({dist_hex_sha[:12]}...) != build firmware.hex ({build_sha[:12]}...)"
            )
    elif require_build_hex:
        errors.append(f"firmware.hex de build ausente: {BUILD_HEX_REL}")
    else:
        warnings.append(f"firmware.hex de build nao encontrado ({BUILD_HEX_REL}); comparacao pulada.")

    base_errs, metrics = validate_memory_baseline(
        root / BASELINE_REL,
        expected_hex_sha=dist_hex_sha or None,
    )
    errors.extend(base_errs)
    if dist_hex_sha:
        metrics["hex_sha256"] = dist_hex_sha

    for a_rel, b_rel in MIRROR_PAIRS:
        pa = root / a_rel
        pb = root / b_rel
        if not pa.is_file() or not pb.is_file():
            errors.append(f"Espelho ausente: {a_rel} <-> {b_rel}")
        elif pa.read_bytes() != pb.read_bytes():
            errors.append(f"Drift de espelho byte-a-byte: {a_rel} != {b_rel}")

    errors.extend(verify_release_sha256(root / MANIFEST_REL, root=root))

    details = (
        f"hex={dist_hex_sha[:12]}... mirrors={len(MIRROR_PAIRS)}/{len(MIRROR_PAIRS)} "
        f"manifest={len(RELEASE_MANIFEST_FILES)} SRAM={metrics['sram_bytes']}/8192 B"
        if not errors
        else f"{len(errors)} falha(s) em artefatos/espelhos/baseline"
    )
    return _make_result("release_artifacts", errors, warnings, details), metrics


def check_patch_roundtrip(root: Path = ROOT) -> Dict[str, Any]:
    errors: List[str] = []
    patch_path = root / PATCH_REL
    if not patch_path.is_file():
        return _make_result("patch_roundtrip", [f"Patch ausente: {PATCH_REL}"])

    raw_bytes = patch_path.read_bytes()
    if b"-build_type = debug+build_type = debug" in raw_bytes:
        errors.append("Patch contem linha corrompida '-build_type = debug+build_type = debug'")

    raw_lines = raw_bytes.decode("latin-1").splitlines()
    found_files: List[str] = []
    for i in range(len(raw_lines) - 1):
        ln_a = raw_lines[i]
        ln_b = raw_lines[i + 1]
        if ln_a.startswith("--- speeduino-m52-adv/") and ln_b.startswith("+++ speeduino-m52-adv/"):
            rel_b = ln_b[len("+++ speeduino-m52-adv/"):].split("\t", 1)[0]
            rel_a = ln_a[len("--- speeduino-m52-adv/"):].split("\t", 1)[0]
            if rel_a.endswith(".orig"):
                rel_a = rel_a[:-5]
            if rel_a != rel_b:
                errors.append(f"Cabecalho diff divergente: '{rel_a}' vs '{rel_b}'")
            found_files.append(rel_b)

    expected_set = set(UPSTREAM_14_FILES)
    found_set = set(found_files)
    if len(found_files) != len(found_set):
        errors.append("Patch contem entradas de arquivo duplicadas")
    missing = sorted(expected_set - found_set)
    extra = sorted(found_set - expected_set)
    if missing:
        errors.append(f"Patch omite arquivo(s) upstream: {missing}")
    if extra:
        errors.append(f"Patch inclui arquivo(s) inesperados: {extra}")

    patch_bin = shutil.which("patch")
    if not patch_bin:
        errors.append("Ferramenta 'patch' nao encontrada no PATH")
        return _make_result("patch_roundtrip", errors)

    for rel in UPSTREAM_14_FILES:
        if not (root / "speeduino-m52-adv" / rel).is_file():
            errors.append(f"Arquivo upstream ausente no workspace: speeduino-m52-adv/{rel}")
    if errors:
        return _make_result("patch_roundtrip", errors)

    env = dict(os.environ, LC_ALL="C")
    with tempfile.TemporaryDirectory(prefix="m52_patch_rt_") as td:
        tmp = Path(td)
        orig_hashes: Dict[str, str] = {}
        for rel in UPSTREAM_14_FILES:
            src = root / "speeduino-m52-adv" / rel
            dst = tmp / "speeduino-m52-adv" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            orig_hashes[rel] = _sha256_file(src)

        rev = subprocess.run(
            [patch_bin, "-p0", "-R", "--batch", "--fuzz=0", "-i", str(patch_path)],
            cwd=str(tmp),
            env=env,
            capture_output=True,
            text=True,
        )
        if rev.returncode != 0:
            errors.append(f"patch -R --fuzz=0 falhou (rc={rev.returncode}): {_tail(rev.stdout + rev.stderr, 8)}")
        elif list(tmp.rglob("*.rej")) or list(tmp.rglob("*.orig")):
            errors.append("patch -R gerou arquivos .rej/.orig")

        if not errors:
            fwd = subprocess.run(
                [patch_bin, "-p0", "--batch", "--forward", "--fuzz=0", "-i", str(patch_path)],
                cwd=str(tmp),
                env=env,
                capture_output=True,
                text=True,
            )
            if fwd.returncode != 0:
                errors.append(
                    f"patch --forward --fuzz=0 falhou (rc={fwd.returncode}): {_tail(fwd.stdout + fwd.stderr, 8)}"
                )
            elif list(tmp.rglob("*.rej")) or list(tmp.rglob("*.orig")):
                errors.append("patch --forward gerou arquivos .rej/.orig")

        if not errors:
            for rel in UPSTREAM_14_FILES:
                cur_sha = _sha256_file(tmp / "speeduino-m52-adv" / rel)
                if cur_sha != orig_hashes[rel]:
                    errors.append(f"Round-trip patch divergiu em speeduino-m52-adv/{rel}")

    details = f"{len(UPSTREAM_14_FILES)}/{len(UPSTREAM_14_FILES)} arquivos reverse+forward bit-exact (--fuzz=0, 0 .rej)" if not errors else f"{len(errors)} falha(s)"
    return _make_result("patch_roundtrip", errors, details=details)


def check_ini_signature_abi(root: Path = ROOT) -> Dict[str, Any]:
    errors: List[str] = []
    ini_path = root / INI_REL
    comms_path = root / COMMS_LEGACY_REL

    if not ini_path.is_file():
        errors.append(f"INI ausente: {INI_REL}")
    else:
        ini_txt = ini_path.read_text(encoding="latin-1")
        required_ini = [
            (r'^\s*signature\s*=\s*"speeduino 202501"(?:\s*;.*|\s*)$', 'signature = "speeduino 202501"'),
            (r'^\s*queryCommand\s*=\s*"Q"(?:\s*;.*|\s*)$', 'queryCommand = "Q"'),
            (r'^\s*versionInfo\s*=\s*"S"(?:\s*;.*|\s*)$', 'versionInfo = "S"'),
            (r'^\s*ochBlockSize\s*=\s*134(?:\s*;.*|\s*)$', "ochBlockSize = 134"),
            (r'^\s*m52ItbLoad\s*=\s*scalar\s*,\s*U08\s*,\s*130\b', "m52ItbLoad @ offset 130"),
            (r'^\s*m52ChargeTemp\s*=\s*scalar\s*,\s*U08\s*,\s*131\b', "m52ChargeTemp @ offset 131"),
            (r'^\s*m52XTauCorrPct\s*=\s*scalar\s*,\s*S08\s*,\s*132\b', "m52XTauCorrPct @ offset 132"),
            (r'^\s*m52StatusFlags\s*=\s*scalar\s*,\s*U08\s*,\s*133\b', "m52StatusFlags @ offset 133"),
        ]
        for pat, desc in required_ini:
            if not re.search(pat, ini_txt, flags=re.M):
                errors.append(f"{INI_REL}: ausente/divergente -> {desc}")

    if not comms_path.is_file():
        errors.append(f"Firmware ausente: {COMMS_LEGACY_REL}")
    else:
        comms_txt = comms_path.read_text(encoding="latin-1")
        for needle in ("speeduino 202501", "Speeduino 2025.01.7"):
            if f'"{needle}"' not in comms_txt and needle not in comms_txt:
                errors.append(f"{COMMS_LEGACY_REL}: string ausente '{needle}'")

    details = "signature/Q/S/ochBlockSize=134/ch130..133 + comms_legacy.cpp 2025.01.7 OK" if not errors else f"{len(errors)} falha(s)"
    return _make_result("ini_signature_abi", errors, details=details)


def _strip_quotes(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def _as_float(val: Optional[str]) -> Optional[float]:
    s = _strip_quotes(val)
    if s is None:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _as_float_list(val: Optional[str]) -> Optional[List[float]]:
    if val is None:
        return None
    try:
        vals = [float(tok) for tok in val.split() if tok]
    except ValueError:
        return None
    return vals if all(math.isfinite(v) for v in vals) else None


def audit_msq_file(path: Path, profile: str = "auto") -> Tuple[List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    label = path.name
    if not path.is_file():
        return [f"{label}: arquivo ausente ({path})"], warnings
    try:
        raw_bytes = path.read_bytes()
        tree = ET.fromstring(raw_bytes)
    except Exception as exc:
        return [f"{label}: XML invalido: {exc}"], warnings

    ver: Dict[str, str] = {}
    consts: Dict[str, str] = {}
    for el in tree.iter():
        tag = el.tag.split("}")[-1]
        if tag == "versionInfo":
            ver = dict(el.attrib)
        elif tag == "constant":
            name = el.attrib.get("name")
            if name:
                consts[name] = (el.text or "").strip()

    if profile == "auto":
        if path.suffix.lower() == ".msqpart":
            profile = "msqpart"
        elif _strip_quotes(consts.get("m52ItbLoadEnable")) == "Enabled":
            profile = "stage_b"
        else:
            profile = "stage_a"

    def req(cond: bool, msg: str) -> None:
        if not cond:
            errors.append(f"{label}: {msg}")

    # (a) signature
    req(ver.get("signature") == "speeduino 202501", f"signature={ver.get('signature')!r} != 'speeduino 202501'")

    # (b) catalyst protection
    req(_strip_quotes(consts.get("engineProtectType")) == "Fuel Only",
        f"engineProtectType={_strip_quotes(consts.get('engineProtectType'))!r} != 'Fuel Only'")
    req(_strip_quotes(consts.get("hardCutType")) == "Full",
        f"hardCutType={_strip_quotes(consts.get('hardCutType'))!r} != 'Full'")

    # (c) rev limits
    soft = _as_float(consts.get("SoftRevLim"))
    fine = _as_float(consts.get("m52SoftLimFineRpm"))
    hard = _as_float(consts.get("hardRevLim"))
    hyst = _as_float(consts.get("m52RevLimHystRpm"))
    req(soft == 6600.0, f"SoftRevLim={soft} != 6600.0")
    req(fine == 50.0, f"m52SoftLimFineRpm={fine} != 50.0")
    req(hard == 6800.0, f"hardRevLim={hard} != 6800.0")
    req(_strip_quotes(consts.get("m52RevHystEnable")) == "Enabled",
        f"m52RevHystEnable={_strip_quotes(consts.get('m52RevHystEnable'))!r} != 'Enabled'")
    req(hyst is not None and 100.0 <= hyst <= 150.0, f"m52RevLimHystRpm={hyst} fora de [100..150]")

    # (d) TPS failsafe
    req(_strip_quotes(consts.get("m52TpsFailEnable")) == "Enabled",
        f"m52TpsFailEnable={_strip_quotes(consts.get('m52TpsFailEnable'))!r} != 'Enabled'")
    tmin_adc = _as_float(consts.get("tpsFailMinAdc"))
    tmax_adc = _as_float(consts.get("tpsFailMaxAdc"))
    req(
        tmin_adc is not None and tmax_adc is not None and 5.0 <= tmin_adc < tmax_adc <= 254.0,
        f"tpsFailMinAdc/MaxAdc invalidos ({tmin_adc}, {tmax_adc})",
    )

    # (e) Page 15 flags
    req(_strip_quotes(consts.get("m52ChargeTempEnable")) == "Enabled", "m52ChargeTempEnable != 'Enabled'")
    req(_strip_quotes(consts.get("m52EgoDelayEnable")) == "Enabled", "m52EgoDelayEnable != 'Enabled'")
    req(_strip_quotes(consts.get("m52XTauEnable")) == "Disabled", "m52XTauEnable != 'Disabled'")
    req(_strip_quotes(consts.get("m52ItbIgnVvtEnable")) == "Disabled", "m52ItbIgnVvtEnable != 'Disabled'")

    # (f) Stage A vs Stage B flags & baro
    if profile in ("stage_a", "msqpart"):
        req(_strip_quotes(consts.get("m52ItbLoadEnable")) == "Disabled", "m52ItbLoadEnable != 'Disabled'")
        req(_strip_quotes(consts.get("m52NlTpsEnable")) == "Disabled", "m52NlTpsEnable != 'Disabled'")
    elif profile == "stage_b":
        req(_strip_quotes(consts.get("m52ItbLoadEnable")) == "Enabled", "m52ItbLoadEnable != 'Enabled'")
        req(_strip_quotes(consts.get("m52NlTpsEnable")) == "Enabled", "m52NlTpsEnable != 'Enabled'")
        req(_strip_quotes(consts.get("useExtBaro")) == "Yes", "useExtBaro != 'Yes' em Stage B")

    # zero UNALLOCATED_TOP_11
    req("UNALLOCATED_TOP_11" not in consts and b'name="UNALLOCATED_TOP_11"' not in raw_bytes,
        "constante obsoleta UNALLOCATED_TOP_11 presente")

    # (i) dfcoMinCLT
    dfco_clt = _as_float(consts.get("dfcoMinCLT"))
    if dfco_clt is None:
        req(False, "dfcoMinCLT ausente")
    elif dfco_clt < 30.0 or dfco_clt > 95.0:
        req(False, f"dfcoMinCLT={dfco_clt} fora de [30..95]")
    elif dfco_clt < 55.0:
        warnings.append(f"{label}: [DFCO_MIN_CLT_LOW] dfcoMinCLT={dfco_clt} C (< 55 C)")

    if profile in ("stage_a", "stage_b"):
        # TPS inverted calibration
        req(_as_float(consts.get("tpsMin")) == 240.0, f"tpsMin={_as_float(consts.get('tpsMin'))} != 240.0")
        req(_as_float(consts.get("tpsMax")) == 45.0, f"tpsMax={_as_float(consts.get('tpsMax'))} != 45.0")

        # (g) advTable1
        adv = _as_float_list(consts.get("advTable1"))
        ign_bins_raw = consts["mapBins1"] if "mapBins1" in consts else consts.get("ignLoadBins")
        ign_bins = _as_float_list(ign_bins_raw)
        if adv is None or len(adv) != 256:
            req(False, f"advTable1 ausente ou tamanho != 256 (got {None if adv is None else len(adv)})")
        else:
            if not all(6.0 <= v <= 42.0 for v in adv):
                req(False, f"advTable1 fora de [6..42] (min={min(adv)}, max={max(adv)})")
            if ign_bins is None or len(ign_bins) != 16:
                req(False, "mapBins1/ignLoadBins ausente ou tamanho != 16")
            else:
                for r in range(16):
                    if ign_bins[r] >= 85.0:
                        for c in range(16):
                            v = adv[r * 16 + c]
                            if v > 28.0:
                                req(False, f"advTable1[{r}][{c}]={v} > 28.0 deg em carga {ign_bins[r]}")

        # (h) veTable & afrTable
        ve = _as_float_list(consts.get("veTable"))
        if ve is None or len(ve) != 256 or not all(1.0 <= v <= 255.0 for v in ve):
            req(False, "veTable ausente, tamanho != 256 ou fora de [1..255]")
        afr = _as_float_list(consts.get("afrTable"))
        if afr is None or len(afr) != 256 or not all(10.5 <= v <= 16.0 for v in afr):
            req(False, "afrTable ausente, tamanho != 256 ou fora de [10.5..16.0]")

        # (j) fanEnable thermal audit
        fan_en = _strip_quotes(consts.get("fanEnable"))
        req(fan_en != "INVALID" and fan_en is not None, f"fanEnable invalido ({fan_en!r})")
        if fan_en == "Off":
            warnings.append(
                f"{label}: [FAN_DISABLED_CLT_AUDIT] fanEnable='Off' (pico real historico 108 C); "
                "verificar pinFan=47 e arrefecimento mecanico na FASE 5 KOEO."
            )

    return errors, warnings


def check_msq_safety_audit(root: Path = ROOT) -> Dict[str, Any]:
    targets = (
        ("dist/M52_StageA_ReadyToRun.msq", "stage_a"),
        ("dist/M52_StageB_ITB_Blended.msq", "stage_b"),
        ("dist/M52_StageA_All_Settings.msqpart", "msqpart"),
        ("tunes/M52_StageA_All_Settings.msqpart", "msqpart"),
    )
    errors: List[str] = []
    warnings: List[str] = []
    for rel, prof in targets:
        e, w = audit_msq_file(root / rel, profile=prof)
        errors.extend(e)
        warnings.extend(w)
    details = f"{len(targets)} arquivos MSQ/MSQPART auditados" if not errors else f"{len(errors)} falha(s)"
    return _make_result("msq_safety_audit", errors, warnings, details)


def check_hard_gates_1_to_4(
    root: Path = ROOT,
    fast: bool = False,
    skip_simavr: bool = False,
    skip_gates: bool = False,
) -> Dict[str, Any]:
    if skip_gates:
        return _make_result(
            "hard_gates_1_to_4",
            [],
            ["Gates 1-4 pulados via --skip-gates (release_ready=False)."],
            "SKIP (--skip-gates)",
            status="SKIP",
        )
    py = _pick_python()
    errors: List[str] = []
    warnings: List[str] = []
    ran: List[str] = []

    gate_cmds: List[Tuple[str, List[str]]] = [
        ("gate1", [py, str(root / "scripts/gates/gate1_avr_memory.py")] + (["--skip-build"] if fast else [])),
        ("gate2", [py, str(root / "scripts/gates/gate2_ini_struct_sync.py")]),
        ("gate3", [py, str(root / "scripts/gates/gate3_sil_replay.py")]),
    ]
    if fast or skip_simavr:
        warnings.append("Gate 4 (simavr) pulado (release_ready=False).")
    else:
        gate_cmds.append(("gate4", [py, str(root / "scripts/gates/gate4_simavr_cycles.py")]))

    gate5 = root / "scripts/gates/gate5_copilot_jar.py"
    if gate5.is_file():
        gate_cmds.append(("gate5", [py, str(gate5)]))
    gate6 = root / "scripts/gates/gate6_stm32_rev3.py"
    if gate6.is_file():
        gate_cmds.append(("gate6", [py, str(gate6), "--target", "avr"]))

    for name, cmd in gate_cmds:
        res = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True)
        ran.append(f"{name}={'OK' if res.returncode == 0 else f'FAIL({res.returncode})'}")
        if res.returncode != 0:
            combined = res.stdout + "\n" + res.stderr
            errors.append(f"{name} falhou (rc={res.returncode}):\n{_tail(combined, 20)}")
            break

    return _make_result("hard_gates_1_to_4", errors, warnings, ", ".join(ran))


def check_extra_chaos_tests(root: Path = ROOT, skip_gates: bool = False) -> Dict[str, Any]:
    if skip_gates:
        return _make_result(
            "extra_chaos_tests",
            [],
            ["Suites extras puladas via --skip-gates (release_ready=False)."],
            "SKIP (--skip-gates)",
            status="SKIP",
        )
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        return _make_result("extra_chaos_tests", [], [], "tests/ ausente (0 suites extras)")
    suites = sorted(
        p
        for p in set(tests_dir.glob("test_*chaos*.py")) | set(tests_dir.glob("test_*msq*.py"))
        if p.is_file() and p.name != "test_copilot_suite.py"
    )
    if not suites:
        return _make_result("extra_chaos_tests", [], [], "0 suites extras descobertas")

    py = _pick_python()
    errors: List[str] = []
    ran: List[str] = []
    for sp in suites:
        rel = sp.relative_to(root).as_posix()
        res = subprocess.run([py, str(sp)], cwd=str(root), capture_output=True, text=True)
        ran.append(f"{sp.name}={'OK' if res.returncode == 0 else f'FAIL({res.returncode})'}")
        if res.returncode != 0:
            combined = res.stdout + "\n" + res.stderr
            errors.append(f"{rel} falhou (rc={res.returncode}):\n{_tail(combined, 20)}")
    return _make_result("extra_chaos_tests", errors, [], ", ".join(ran))


def _is_forbidden_secret_file(rel_path: str) -> bool:
    name = Path(rel_path).name
    if name in DENY_EXACT:
        return True
    if name.startswith(".env.") and name != ".env.colab.example":
        return True
    if name.endswith(FORBIDDEN_SECRET_SUFFIXES):
        return True
    if "_authkey" in rel_path:
        return True
    return False


def scan_bytes_for_secrets(data: bytes, rel_path: str = "<mem>") -> List[str]:
    if b"\x00" in data[:4096]:
        return []
    hits: List[str] = []
    for pat_name, pat in SECRET_PATTERNS:
        for m in pat.finditer(data):
            if m.group(0) in ALLOWLISTED_IDENTIFIERS:
                continue
            hits.append(f"Zero Trust block: potential secret ({pat_name}) detected in '{rel_path}'")
            break
    return hits


def scan_file_for_secrets(path: Path, rel_path: str) -> List[str]:
    if Path(rel_path).name == ".env.colab.example":
        return []
    try:
        data = path.read_bytes()
    except OSError:
        return []
    return scan_bytes_for_secrets(data, rel_path=rel_path)


def check_zero_trust_secrets(root: Path = ROOT) -> Dict[str, Any]:
    errors: List[str] = []
    scanned = 0

    if (root / ".git").exists():
        ls = subprocess.run(["git", "ls-files"], cwd=str(root), capture_output=True, text=True)
        if ls.returncode == 0:
            for rel in ls.stdout.splitlines():
                rel = rel.strip()
                if rel and _is_forbidden_secret_file(rel):
                    errors.append(f"Zero Trust block: arquivo proibido rastreado no git '{rel}'")

    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(root).as_posix()
        if any(rel.startswith(pref) for pref in DENY_PREFIXES) or "/__pycache__/" in f"/{rel}/":
            continue
        if _is_forbidden_secret_file(rel):
            errors.append(f"Zero Trust block: arquivo proibido presente em '{rel}'")
            continue
        if Path(rel).name == ".env.colab.example" or rel.endswith(IGNORED_NONTRACKABLE_SUFFIXES):
            continue
        scanned += 1
        errors.extend(scan_file_for_secrets(p, rel))

    details = f"{scanned} arquivos escaneados, 0 segredos/arquivos proibidos" if not errors else f"{len(errors)} violacao(oes) Zero Trust"
    return _make_result("zero_trust_secrets", errors, details=details)


def check_koeo_checklist_doc(root: Path = ROOT) -> Dict[str, Any]:
    errors: List[str] = []
    doc_path = root / KOEO_DOC_REL
    if not doc_path.is_file():
        return _make_result("koeo_checklist_doc", [f"Documento KOEO ausente: {KOEO_DOC_REL}"])
    txt = doc_path.read_text(encoding="utf-8")
    required = [
        (r"\bFASE\s*0\b", "FASE 0"),
        (r"\bFASE\s*1\b", "FASE 1"),
        (r"\bFASE\s*2\b", "FASE 2"),
        (r"\bFASE\s*3\b", "FASE 3"),
        (r"\bFASE\s*4\b", "FASE 4"),
        (r"\bFASE\s*5\b", "FASE 5"),
        (r"\bFASE\s*6\b", "FASE 6"),
        (r"bobinas?", "Isolamento de bobinas"),
        (r"#18", "Fusivel #18 da bomba"),
        (r"2025\.01\.7", "Flash 2025.01.7"),
        (r"ochBlockSize\s*=\s*134", "ochBlockSize = 134"),
        (r"240[^\n]{0,60}45", "TPS 240/45"),
        (r"91[^\n]{0,20}92", "Baro 91/92"),
        (r"60-2", "Cranking a seco 60-2"),
        (r"100\s*°?C", "Limite termico 100 C"),
        (r"103\s*°?C", "Limite termico critico 103 C"),
        (r"auto_burn\s*=\s*False", "auto_burn = False"),
        (r"ABORT", "Criterios de abortar"),
    ]
    for pat, label in required:
        if not re.search(pat, txt, flags=re.I):
            errors.append(f"{KOEO_DOC_REL}: secao/item obrigatorio ausente -> {label}")
    details = f"{KOEO_DOC_REL} completo ({len(required)}/{len(required)} secoes/criterios)" if not errors else f"{len(errors)} item(ns) ausente(s)"
    return _make_result("koeo_checklist_doc", errors, details=details)


def run_preflight(
    root: Path = ROOT,
    fast: bool = False,
    skip_simavr: bool = False,
    skip_gates: bool = False,
) -> Dict[str, Any]:
    if skip_gates:
        mode = "skip-gates"
    elif fast:
        mode = "fast"
    elif skip_simavr:
        mode = "skip-simavr"
    else:
        mode = "full"

    checks: List[Dict[str, Any]] = []
    top_warnings: List[str] = []
    if mode == "fast":
        top_warnings.append("MODO FAST: Gate 1 com --skip-build e Gate 4 (simavr) pulado; release_ready=False.")
    elif mode == "skip-simavr":
        top_warnings.append("MODO SKIP-SIMAVR: Gate 4 (simavr) pulado; release_ready=False.")
    elif mode == "skip-gates":
        top_warnings.append("MODO SKIP-GATES: Gates 1-4 e suites extras pulados; release_ready=False.")

    c2 = check_patch_roundtrip(root=root)
    c3 = check_ini_signature_abi(root=root)
    c4 = check_msq_safety_audit(root=root)
    # Run Hard Gates (incl. Gate 1 firmware rebuild) BEFORE check_release_artifacts
    # to eliminate stale-firmware.hex TOCTOU and support clean git clones without .pio/.
    c5 = check_hard_gates_1_to_4(root=root, fast=fast, skip_simavr=skip_simavr, skip_gates=skip_gates)
    c1, metrics = check_release_artifacts(root=root, require_build_hex=not skip_gates)
    c6 = check_extra_chaos_tests(root=root, skip_gates=skip_gates)
    c7 = check_zero_trust_secrets(root=root)
    c8 = check_koeo_checklist_doc(root=root)
    checks = [c1, c2, c3, c4, c5, c6, c7, c8]

    all_errors: List[str] = []
    all_warnings: List[str] = list(top_warnings)
    for chk in checks:
        for e in chk["errors"]:
            all_errors.append(f"[{chk['id']}] {e}")
        for w in chk["warnings"]:
            all_warnings.append(f"[{chk['id']}] {w}")

    ok = all(chk["status"] in ("PASS", "SKIP") for chk in checks)
    release_ready = bool(ok and mode == "full")

    return {
        "ok": ok,
        "release_ready": release_ready,
        "mode": mode,
        "hex_sha256": metrics.get("hex_sha256", ""),
        "sram_bytes": metrics.get("sram_bytes"),
        "free_sram_bytes": metrics.get("free_sram_bytes"),
        "m52_state_bytes": metrics.get("m52_state_bytes"),
        "checks": checks,
        "warnings": all_warnings,
        "errors": all_errors,
    }


def _print_koeo_checklist(root: Path = ROOT) -> int:
    doc_path = root / KOEO_DOC_REL
    if not doc_path.is_file():
        print(f"[FAIL] Checklist KOEO ausente: {doc_path}", file=sys.stderr)
        return 1
    print(doc_path.read_text(encoding="utf-8"))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Pre-voo read-only/zero-serial para release Speeduino 2025.01.7 M52 v3."
    )
    ap.add_argument("--fast", action="store_true", help="Gate 1 com --skip-build e pula Gate 4 (release_ready=False)")
    ap.add_argument("--skip-simavr", action="store_true", help="Pula apenas Gate 4 (release_ready=False)")
    ap.add_argument("--skip-gates", action="store_true", help="Pula Gates 1-4 e suites extras (release_ready=False)")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Emite relatorio JSON estruturado em stdout")
    ap.add_argument("--no-checklist", action="store_true", help="Omite impressao do checklist KOEO")
    ap.add_argument("--print-koeo-only", action="store_true", help="Imprime apenas o checklist KOEO e sai 0")
    args = ap.parse_args(argv)

    if args.print_koeo_only:
        return _print_koeo_checklist(ROOT)

    report = run_preflight(
        root=ROOT,
        fast=args.fast,
        skip_simavr=args.skip_simavr,
        skip_gates=args.skip_gates,
    )

    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        return 0 if report["ok"] else 1

    print(f"=== M52 PRE-FLIGHT CAR CHECK (mode={report['mode']}) ===")
    for idx, chk in enumerate(report["checks"], start=1):
        print(f"[{chk['status']:4s}] {idx}/8 {chk['id']}: {chk['details']}")
        for e in chk["errors"]:
            for ln in e.splitlines():
                print(f"       ERR : {ln}")
        for w in chk["warnings"]:
            print(f"       WARN: {w}")

    print(
        f"[INFO] hex_sha256={report['hex_sha256']} "
        f"SRAM={report['sram_bytes']}/8192 B (livre={report['free_sram_bytes']} B) "
        f"m52State={report['m52_state_bytes']} B release_ready={report['release_ready']}"
    )

    if report["release_ready"]:
        print(f"\n{RELEASE_BANNER}\n")
    elif report["ok"]:
        print("\n=== PRE-VOO PARCIAL OK (NAO LIBERADO — RODE SEM FLAGS DE SKIP PARA LIBERACAO FINAL) ===\n")
    else:
        print("\n=== PRE-VOO REPROVADO — NAO GRAVAR NO CARRO ===\n")
        return 1

    if not args.no_checklist:
        _print_koeo_checklist(ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
