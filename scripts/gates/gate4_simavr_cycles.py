#!/usr/bin/env python3
"""
Hard Gate 4 — Benchmark de Ciclos de CPU e Microssegundos no ATmega2560 real via simavr.

Executa speeduino-m52-adv/test/test_m52_perf em [env:megaatmega2560_sim_unittest] (simavr @ 16 MHz),
valida corretude funcional em instrução AVR 8-bit real e verifica o orçamento de tempo/ciclos
do loop principal contra scripts/gates/perf_baseline.json.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent.parent.parent
FW_DIR = ROOT / "speeduino-m52-adv"
BASELINE_PATH = Path(__file__).resolve().parent / "perf_baseline.json"
ENV_NAME = "megaatmega2560_sim_unittest"


def find_pio() -> str:
    p = shutil.which("pio")
    if p:
        return p
    local = Path.home() / ".local" / "bin" / "pio"
    if local.exists():
        return str(local)
    raise FileNotFoundError("pio não encontrado no PATH")


def main() -> int:
    ap = argparse.ArgumentParser(description="Hard Gate 4: simavr ATmega2560 CPU Cycle Benchmark")
    ap.add_argument("--with-core-math", action="store_true", help="Executa também test_math do Speeduino no simavr")
    ap.add_argument("--update-baseline", action="store_true", help="Salva os valores medidos em perf_baseline.json")
    args = ap.parse_args()

    print("=== [GATE 4] SIMAVR ATMEGA2560 (16 MHz) CYCLE & LATENCY BENCHMARK ===")
    pio = find_pio()

    filters = ["test_m52_perf"]
    if args.with_core_math:
        filters.append("test_math")

    cmd = [pio, "test", "-e", ENV_NAME, "-v"]
    for f in filters:
        cmd.extend(["-f", f])

    print(f"[RUN] {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(FW_DIR), capture_output=True, text=True)
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0:
        print(combined[-3000:])
        print(f"[FAIL] simavr unit/perf test falhou (exit {proc.returncode}).")
        return 1

    perf_pat = re.compile(r"M52_PERF\s+(\w+)\s+iters=(\d+)\s+total_us=(\d+)")
    measured: Dict[str, float] = {}
    for m in perf_pat.finditer(combined):
        name, iters_s, total_s = m.groups()
        iters = int(iters_s)
        total_us = int(total_s)
        measured[name] = round(total_us / float(iters), 2)

    if not measured:
        print(combined[-2000:])
        print("[FAIL] Nenhuma métrica M52_PERF encontrada na saída do simavr.")
        return 1

    doc = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    f_cpu_mhz = float(doc["f_cpu_hz"]) / 1_000_000.0
    max_reg_pct = float(doc["max_regression_pct"])
    hard_max = doc["hard_max_us_per_call"]
    base = doc.get("baseline_us_per_call", {})

    failures: List[str] = []
    print("\n--- Resultados simavr (ATmega2560 @ 16 MHz) ---")
    for name, us in measured.items():
        cycles = int(round(us * f_cpu_mhz))
        base_us = base.get(name)
        delta_s = ""
        if base_us and base_us > 0:
            reg_pct = ((us - base_us) / base_us) * 100.0
            delta_s = f" | delta={reg_pct:+.1f}% vs {base_us:.2f}us"
            if reg_pct > max_reg_pct and (us - base_us) > 4.0:
                failures.append(f"{name}: regressão {reg_pct:+.1f}% ({base_us:.2f}us -> {us:.2f}us, teto +{max_reg_pct:.0f}%)")
        lim = hard_max.get(name)
        lim_s = f" (teto <= {lim:.0f}us)" if lim else ""
        if lim and us > lim:
            failures.append(f"{name}: {us:.2f}us excede orçamento rígido ({lim:.0f}us)")
        print(f"  {name:20s}: {us:6.2f} us/call (~{cycles:5d} ciclos){lim_s}{delta_s}")

    if "m52FullLoopHook" in measured:
        hook_us = measured["m52FullLoopHook"]
        # Impacto percentual sobre um loop principal típico de 500 Hz (2000 us)
        print(f"\n[INFO] Overhead combinado M52 no loop principal @ 500 Hz (2000 us): {100.0 * hook_us / 2000.0:.1f}%")

    if args.update_baseline and not failures:
        doc["baseline_us_per_call"] = measured
        BASELINE_PATH.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"[OK] Baseline de performance salvo em {BASELINE_PATH}")

    if failures:
        for f in failures:
            print(f"[FAIL] {f}")
        return 1

    print("[PASS] Hard Gate 4 aprovado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
