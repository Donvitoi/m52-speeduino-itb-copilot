#!/usr/bin/env python3
"""
Hard Gate 1 — Compilação ATmega2560, Regras AVR Estáticas e Orçamento de Memória.

Valida:
  1. Espelhamento exato: firmware/m52_advanced.{h,cpp} == speeduino-m52-adv/speeduino/m52_advanced.{h,cpp}
  2. Restrições estáticas AVR: zero float/double/malloc/calloc/realloc/free/new/delete/String em m52_advanced.{h,cpp}
  3. Build limpo: pio run -e m52_pazi88_mega2560
  4. Orçamento SRAM/Flash via avr-size e auditoria por símbolo via avr-nm --size-sort
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent.parent
FW_DIR = ROOT / "speeduino-m52-adv"
BASELINE_PATH = Path(__file__).resolve().parent / "memory_baseline.json"
ENV_NAME = "m52_pazi88_mega2560"

FORBIDDEN_AVR_PATTERNS = [
    (re.compile(r"\bfloat\b"), "float (proibido em caminhos críticos AVR)"),
    (re.compile(r"\bdouble\b"), "double (proibido em caminhos críticos AVR)"),
    (re.compile(r"\b(?:malloc|calloc|realloc|free)\s*\("), "alocação dinâmica heap C"),
    (re.compile(r"\b(?:new|delete)\b"), "alocação dinâmica C++ new/delete"),
    (re.compile(r"\bString\b"), "objeto Arduino String (heap)"),
]


def strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def check_mirror_sync() -> List[str]:
    errors: List[str] = []
    for fname in ("m52_advanced.h", "m52_advanced.cpp"):
        src = ROOT / "firmware" / fname
        dst = FW_DIR / "speeduino" / fname
        if not src.exists() or not dst.exists():
            errors.append(f"Arquivo ausente: {src} ou {dst}")
            continue
        if src.read_bytes() != dst.read_bytes():
            errors.append(f"Drift detectado entre firmware/{fname} e speeduino-m52-adv/speeduino/{fname}")
    return errors


def check_avr_static_rules() -> List[str]:
    errors: List[str] = []
    for fname in ("m52_advanced.h", "m52_advanced.cpp"):
        p = ROOT / "firmware" / fname
        clean = strip_c_comments(p.read_text(encoding="utf-8"))
        for lineno, line in enumerate(clean.splitlines(), start=1):
            for pat, desc in FORBIDDEN_AVR_PATTERNS:
                if pat.search(line):
                    errors.append(f"firmware/{fname}:{lineno}: violação AVR -> {desc}: {line.strip()}")
    return errors


def find_tool(name: str) -> str:
    p = shutil.which(name)
    if p:
        return p
    local = Path.home() / ".local" / "bin" / name
    if local.exists():
        return str(local)
    raise FileNotFoundError(f"Ferramenta obrigatória não encontrada no PATH: {name}")


def parse_avr_size(elf_path: Path) -> Tuple[int, int, int]:
    avr_size = find_tool("avr-size")
    out = subprocess.check_output([avr_size, "-B", str(elf_path)], text=True)
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise RuntimeError(f"Saída inesperada de avr-size: {out}")
    parts = lines[1].split()
    text_b, data_b, bss_b = int(parts[0]), int(parts[1]), int(parts[2])
    return text_b, data_b, bss_b


def parse_sram_symbols(elf_path: Path) -> Tuple[List[Tuple[int, str, str]], Dict[str, int]]:
    avr_nm = find_tool("avr-nm")
    out = subprocess.check_output(
        [avr_nm, "--size-sort", "-r", "--radix=d", str(elf_path)],
        text=True,
    )
    sram_rows: List[Tuple[int, str, str]] = []
    sym_map: Dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            size = int(parts[0])
        except ValueError:
            continue
        stype, name = parts[1], parts[2]
        if stype in ("b", "B", "d", "D"):
            sram_rows.append((size, stype, name))
            sym_map[name] = sym_map.get(name, 0) + size
    return sram_rows, sym_map


def main() -> int:
    ap = argparse.ArgumentParser(description="Hard Gate 1: AVR Compile, Static Rules & Memory Audit")
    ap.add_argument("--skip-build", action="store_true", help="Não reexecutar pio run (usa ELF existente)")
    ap.add_argument("--update-baseline", action="store_true", help="Atualiza memory_baseline.json com os números atuais")
    args = ap.parse_args()

    print("=== [GATE 1] AVR COMPILE, STATIC RULES & MEMORY AUDITOR ===")

    failures: List[str] = []
    warnings: List[str] = []

    failures.extend(check_mirror_sync())
    failures.extend(check_avr_static_rules())
    if not failures:
        print("[OK] Espelho firmware/ <-> speeduino-m52-adv/ sincronizado; 0 violações AVR estáticas.")

    if not args.skip_build:
        pio = find_tool("pio")
        print(f"[RUN] {pio} run -e {ENV_NAME} ...")
        res = subprocess.run([pio, "run", "-e", ENV_NAME], cwd=str(FW_DIR))
        if res.returncode != 0:
            print(f"[FAIL] Compilação PlatformIO falhou (exit {res.returncode}).")
            return 1

    build_dir = FW_DIR / ".pio" / "build" / ENV_NAME
    elf_path = build_dir / "firmware.elf"
    hex_path = build_dir / "firmware.hex"
    if not elf_path.exists():
        print(f"[FAIL] ELF não encontrado: {elf_path}")
        return 1

    text_b, data_b, bss_b = parse_avr_size(elf_path)
    flash_b = text_b + data_b
    sram_b = data_b + bss_b

    baseline_doc = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    total_sram = int(baseline_doc["total_sram_bytes"])
    usable_flash = int(baseline_doc["usable_flash_bytes"])
    free_sram = total_sram - sram_b
    limits = baseline_doc["limits"]
    base = baseline_doc["baseline"]

    sram_rows, sym_map = parse_sram_symbols(elf_path)
    m52_state_b = sym_map.get("m52State", 0)
    hex_sha = hashlib.sha256(hex_path.read_bytes()).hexdigest() if hex_path.exists() else ""

    sram_delta = sram_b - int(base["sram_bytes"])
    flash_delta = flash_b - int(base["flash_bytes"])

    print(
        f"[MEM] Flash: {flash_b:,} / {usable_flash:,} B ({100.0 * flash_b / usable_flash:.1f}%, delta {flash_delta:+d} B)"
    )
    print(
        f"[MEM] SRAM : {sram_b:,} / {total_sram:,} B ({100.0 * sram_b / total_sram:.1f}%, livre {free_sram:,} B, delta {sram_delta:+d} B)"
    )
    print(f"[MEM] m52State: {m52_state_b} B (limite <= {limits['max_m52_state_bytes']} B)")
    if hex_sha:
        print(f"[HEX] SHA-256: {hex_sha}")

    print("\n--- Top 15 Símbolos em SRAM (avr-nm --size-sort) ---")
    prev_syms = baseline_doc.get("top_sram_symbols", {})
    for size, stype, name in sram_rows[:15]:
        prev = prev_syms.get(name)
        delta_s = f" (delta {size - prev:+d} B)" if prev is not None and size != prev else ""
        print(f"  {size:5d} B  [{stype}]  {name}{delta_s}")

    if sram_b > int(limits["max_sram_bytes"]):
        failures.append(
            f"SRAM {sram_b} B excede teto configurado ({limits['max_sram_bytes']} B; livre={free_sram} B < {limits['min_free_sram_bytes']} B)"
        )
    if free_sram < int(limits["min_free_sram_bytes"]):
        failures.append(f"SRAM livre {free_sram} B abaixo do piso ({limits['min_free_sram_bytes']} B)")
    if flash_b > int(limits["max_flash_bytes"]):
        failures.append(f"Flash {flash_b} B excede limite ({limits['max_flash_bytes']} B)")
    if m52_state_b > int(limits["max_m52_state_bytes"]):
        failures.append(f"m52State ({m52_state_b} B) excede limite ({limits['max_m52_state_bytes']} B)")

    if sram_delta > int(limits.get("warn_sram_delta_bytes", 8)):
        warnings.append(f"SRAM cresceu {sram_delta:+d} B em relação ao baseline ({base['sram_bytes']} B).")

    if args.update_baseline and not failures:
        baseline_doc["baseline"] = {
            "sram_bytes": sram_b,
            "free_sram_bytes": free_sram,
            "flash_bytes": flash_b,
            "m52_state_bytes": m52_state_b,
            "hex_sha256": hex_sha,
        }
        top_map = {name: size for size, _, name in sram_rows[:12]}
        top_map["m52State"] = m52_state_b
        baseline_doc["top_sram_symbols"] = top_map
        BASELINE_PATH.write_text(json.dumps(baseline_doc, indent=2) + "\n", encoding="utf-8")
        print(f"[OK] Baseline atualizado em {BASELINE_PATH}")

    for w in warnings:
        print(f"[WARN] {w}")

    if failures:
        for f in failures:
            print(f"[FAIL] {f}")
        return 1

    print("[PASS] Hard Gate 1 aprovado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
