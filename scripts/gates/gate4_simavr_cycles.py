#!/usr/bin/env python3
"""
Hard Gate 4 — Suíte de integração + benchmark de ciclos no ATmega2560 real via simavr, com as flags de PRODUÇÃO.

Executa em [env:m52_pazi88_mega2560_sim_unittest] (simavr @ 16 MHz; mesmas build_flags de [env:m52_pazi88_mega2560]
+ -DSIMULATOR; ver docs/specs/w10_simavr_full_ecu_suite.md):
  - test_m52_perf          : paridade funcional AVR + ciclos/µs dos hooks M52 (orçamento em perf_baseline.json)
  - test_m52_integration   : I1..I10 — PW()/getVE1()/getAdvance1()/checkRevLimit()/initialiseAll()/freeRam() reais
  - test_fuel, test_init, test_schedules : suítes upstream sob as flags de produção
  (--full acrescenta test_schedule_calcs, test_math, test_tables, test_sensors, test_ign, test_decoders)

Falha se: flags do env divergirem da produção, qualquer suíte falhar/não rodar/travar, faltar métrica M52_PERF,
faltar a linha M52_STACK ou a pilha medida do caminho de loop exceder 450 B, ou houver violação de teto/regressão.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent.parent
FW_DIR = ROOT / "speeduino-m52-adv"
PLATFORMIO_INI = FW_DIR / "platformio.ini"
BASELINE_PATH = Path(__file__).resolve().parent / "perf_baseline.json"
ENV_NAME = "m52_pazi88_mega2560_sim_unittest"
PROD_ENV_NAME = "m52_pazi88_mega2560"
DEFAULT_FILTERS = ["test_m52_perf", "test_m52_integration", "test_fuel", "test_init", "test_schedules"]
FULL_EXTRA_FILTERS = ["test_schedule_calcs", "test_math", "test_tables", "test_sensors", "test_ign", "test_decoders"]
STACK_LIMIT_BYTES = 450
PIO_TIMEOUT_S = 1800
REQUIRED_PROD_FLAGS = ["-O2", "-DINJ_CHANNELS=6", "-DIGN_CHANNELS=3", "-DM52_ADV_FORK=1", "-DM52_DISABLE_SERIAL3=1"]
REQUIRED_INTEGRATION_TESTS = [
    "test_m52i_I1_pw_dfco",
    "test_m52i_I2_pw_masked_cut",
    "test_m52i_I3_pw_limits",
    "test_m52i_I4_itb_load_axis",
    "test_m52i_I5_rev_limit",
    "test_m52i_I5_rev_bypass_upstream",
    "test_m52i_I5_rev_hyst_sweep",
    "test_m52i_I6_coil_preload_going_low",
    "test_m52i_I6_coil_preload_going_high",
    "test_m52i_I6_coil_boot_going_low",
    "test_m52i_I6_coil_boot_going_high",
    "test_m52i_I7_blank_eeprom_bmw_pnp",
    "test_m52i_I8_xtau_hook_golden",
    "test_m52i_I9_freeram_high_water",
    "test_m52i_I10_loop_stack",
]


def find_pio() -> str:
    p = shutil.which("pio")
    if p:
        return p
    local = Path.home() / ".local" / "bin" / "pio"
    if local.exists():
        return str(local)
    raise FileNotFoundError("pio não encontrado no PATH")


def read_env_option(ini_text: str, env: str, key: str) -> Optional[List[str]]:
    """Tokens do valor de `key` em [env:<env>] (comentários ';'/'#' removidos, linhas de continuação incluídas).
    None se a seção ou a chave não existir; ValueError se estiver duplicada."""
    header = f"[env:{env}]"
    in_section = False
    in_key = False
    sections = 0
    found = 0
    tokens: List[str] = []
    for raw in ini_text.splitlines():
        if raw[:1] in (";", "#"):
            continue
        line = raw.split(" ;", 1)[0].rstrip()
        if not line.strip():
            continue
        if line.startswith("["):
            in_section = line.strip() == header
            sections += 1 if in_section else 0
            in_key = False
            continue
        if not in_section:
            continue
        if line[:1] in (" ", "\t"):
            if in_key:
                tokens.extend(line.split())
            continue
        name, sep, value = line.partition("=")
        in_key = bool(sep) and name.strip() == key
        if in_key:
            found += 1
            tokens.extend(value.split())
    if sections > 1 or found > 1:
        raise ValueError(f"[env:{env}] / {key} duplicado em platformio.ini")
    return tokens if found == 1 else None


def check_production_flags(failures: List[str]) -> None:
    """W10-I1: o env do simavr compila com exatamente as build_flags/build_unflags da produção."""
    ini_text = PLATFORMIO_INI.read_text(encoding="utf-8")
    try:
        prod_flags = read_env_option(ini_text, PROD_ENV_NAME, "build_flags")
        prod_unflags = read_env_option(ini_text, PROD_ENV_NAME, "build_unflags")
        sim_flags = read_env_option(ini_text, ENV_NAME, "build_flags")
        sim_unflags = read_env_option(ini_text, ENV_NAME, "build_unflags")
        sim_extends = read_env_option(ini_text, ENV_NAME, "extends")
        sim_src_flags = read_env_option(ini_text, ENV_NAME, "build_src_flags")
    except ValueError as exc:
        failures.append(str(exc))
        return
    if prod_flags is None or sim_flags is None:
        failures.append(f"platformio.ini sem build_flags em [env:{PROD_ENV_NAME}] ou [env:{ENV_NAME}]")
        return
    if sim_flags != prod_flags:
        failures.append(f"build_flags de [env:{ENV_NAME}] != produção: {sim_flags} vs {prod_flags}")
    if sim_unflags != prod_unflags or sim_unflags != ["-Os"]:
        failures.append(f"build_unflags de [env:{ENV_NAME}] != produção (-Os): {sim_unflags} vs {prod_unflags}")
    for flag in REQUIRED_PROD_FLAGS:
        if sim_flags.count(flag) != 1:
            failures.append(f"flag de produção ausente/duplicada em [env:{ENV_NAME}]: {flag}")
    if [t for t in sim_flags if t.startswith("-O")] != ["-O2"]:
        failures.append(f"[env:{ENV_NAME}] deve ter -O2 como único nível de otimização: {sim_flags}")
    if sim_extends != ["env:megaatmega2560_sim_unittest"]:
        failures.append(f"[env:{ENV_NAME}] deve estender env:megaatmega2560_sim_unittest (simavr + -DSIMULATOR): {sim_extends}")
    if sim_src_flags is not None:
        failures.append(f"[env:{ENV_NAME}] não pode redefinir build_src_flags: {sim_src_flags}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Hard Gate 4: simavr ATmega2560 integration suite + CPU cycle benchmark")
    ap.add_argument("--full", action="store_true", help="Acrescenta as demais suítes upstream (auditoria de release)")
    ap.add_argument("--with-core-math", action="store_true", help="Executa também test_math do Speeduino no simavr")
    ap.add_argument("--update-baseline", action="store_true", help="Salva os valores medidos em perf_baseline.json")
    args = ap.parse_args()

    print("=== [GATE 4] SIMAVR ATMEGA2560 (16 MHz) — PRODUCTION-FLAG INTEGRATION SUITE & CYCLE BENCHMARK ===")
    failures: List[str] = []
    check_production_flags(failures)
    if failures:
        for f in failures:
            print(f"[FAIL] {f}")
        return 1
    print(f"[OK] [env:{ENV_NAME}] usa as build_flags/build_unflags de [env:{PROD_ENV_NAME}] (+ -DSIMULATOR herdado)")

    pio = find_pio()
    filters = list(DEFAULT_FILTERS)
    if args.full:
        filters.extend(FULL_EXTRA_FILTERS)
    if args.with_core_math and "test_math" not in filters:
        filters.append("test_math")

    cmd = [pio, "test", "-e", ENV_NAME, "-v"]
    for f in filters:
        cmd.extend(["-f", f])

    print(f"[RUN] {' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd, cwd=str(FW_DIR), capture_output=True, text=True, timeout=PIO_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        tail = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        print((tail or "")[-2000:])
        print(f"[FAIL] pio test não terminou em {PIO_TIMEOUT_S} s (suíte travada no simavr).")
        return 1
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")

    # Estado por suíte (tabela de resumo do PlatformIO): toda suíte pedida tem de aparecer como PASSED.
    status: Dict[str, str] = {}
    for m in re.finditer(rf"^{re.escape(ENV_NAME)}\s+(\S+)\s+(PASSED|FAILED|ERRORED|SKIPPED)\b", combined, flags=re.M):
        status[m.group(1)] = m.group(2)
    print("\n--- Suítes (simavr, flags de produção) ---")
    for name in filters:
        st = status.get(name, "NÃO EXECUTADA")
        print(f"  {name:22s}: {st}")
        if st != "PASSED":
            failures.append(f"suíte {name}: {st}")
    if proc.returncode != 0 and not failures:
        failures.append(f"pio test saiu com código {proc.returncode}")
    if failures:
        print(combined[-3000:])
        for f in failures:
            print(f"[FAIL] {f}")
        return 1

    # Suíte de integração: todos os casos I1..I10 executados e aprovados (nenhum ignorado).
    passed_tests = set(re.findall(r":(test_m52i_\w+):PASS", combined))
    for name in REQUIRED_INTEGRATION_TESTS:
        if name not in passed_tests:
            failures.append(f"test_m52_integration: caso obrigatório sem PASS: {name}")
    if re.search(r":test_m52i_\w+:IGNORE", combined):
        failures.append("test_m52_integration: caso ignorado (suíte compilada sem M52_ADV_FORK?)")

    # Pilha do caminho de loop (W10-I3).
    stack_m = re.search(r"M52_STACK\s+used=(\d+)\s+ref_sp=0x([0-9A-Fa-f]+)", combined)
    if not stack_m:
        failures.append("linha M52_STACK ausente na saída do simavr")
    else:
        stack_used = int(stack_m.group(1))
        print(f"\n[INFO] M52_STACK: caminho de loop usa {stack_used} B de pilha (teto {STACK_LIMIT_BYTES} B; ref_sp=0x{stack_m.group(2)})")
        if stack_used > STACK_LIMIT_BYTES:
            failures.append(f"pilha do caminho de loop {stack_used} B excede {STACK_LIMIT_BYTES} B")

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
    if doc.get("env") != ENV_NAME and not args.update_baseline:
        failures.append(f"perf_baseline.json ancorado em env '{doc.get('env')}', esperado '{ENV_NAME}'")
    for name in hard_max:
        if name not in measured:
            failures.append(f"métrica com teto rígido não medida: {name}")

    print("\n--- Resultados simavr (ATmega2560 @ 16 MHz, -O2 produção) ---")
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
        doc["env"] = ENV_NAME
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
