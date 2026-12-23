#!/usr/bin/env python3
"""
Hard Gate 3 — Testes C++ UBSan + Suíte Co-Pilot + Replay SIL sobre Datalogs Reais (.mlg / .csv).

Valida:
  1. Compilação e execução de tests/test_m52_advanced.cpp com -Wall -Wextra -Werror -fsanitize=undefined
  2. Execução completa de tests/test_copilot_suite.py
  3. Replay Software-in-the-Loop (SIL) de firmware/m52_advanced.cpp (compilado em shared lib C++ nativa)
     sobre os datalogs reais de rua (.mlg v2 e .csv), verificando ausência de picos anômalos,
     estabilidade em regime permanente, limites de clamps X-Tau e integridade do filme de combustível.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import glob
import json
import math
import statistics
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent.parent
LEGACY_COPILOT = ROOT / "archive" / "legacy_web_copilot"
for p in (ROOT, LEGACY_COPILOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

# MLG v2 field data types -> (struct format, byte size)
MLG_TYPE_FMT = {
    0: (">B", 1),   # U08
    1: (">b", 1),   # S08
    2: (">H", 2),   # U16
    3: (">h", 2),   # S16
    4: (">I", 4),   # U32
    5: (">i", 4),   # S32
    6: (">q", 8),   # S64
    7: (">f", 4),   # F32
    10: (">B", 1),  # U08 bitfield
    11: (">H", 2),  # U16 bitfield
    12: (">I", 4),  # U32 bitfield
    16: (">B", 1),  # U08_BITFIELD (TunerStudio MLG v2)
    17: (">H", 2),  # U16_BITFIELD
    18: (">I", 4),  # U32_BITFIELD
}


class M52AdvConfigC(ctypes.Structure):
    _fields_ = [
        ("m52AdvFlags", ctypes.c_uint8),
        ("nlTpsRawBins", ctypes.c_uint8 * 8),
        ("nlTpsOutVals", ctypes.c_uint8 * 8),
        ("itbRpmBins", ctypes.c_uint8 * 6),
        ("itbSwitchTps", ctypes.c_uint8 * 6),
        ("itbSwitchLoad", ctypes.c_uint8 * 6),
        ("itbBaroSwitchPct", ctypes.c_uint8),
        ("itbBlendBand", ctypes.c_uint8),
        ("ctRpmBins", ctypes.c_uint8 * 6),
        ("ctCltWeightLow", ctypes.c_uint8 * 6),
        ("ctCltWeightHigh", ctypes.c_uint8 * 6),
        ("xtauCltBins", ctypes.c_uint8 * 4),
        ("xtauPuddleFrac", ctypes.c_uint8 * 4),
        ("xtauEvapTime", ctypes.c_uint8 * 4),
        ("xtauRpmBins", ctypes.c_uint8 * 4),
        ("xtauRpmMult", ctypes.c_uint8 * 4),
        ("xtauMaxAddPct", ctypes.c_uint8),
        ("xtauMaxCutPct", ctypes.c_uint8),
        ("egoDelayRpmBins", ctypes.c_uint8 * 6),
        ("egoDelayMs", ctypes.c_uint8 * 6),
        ("tpsFailMinAdc", ctypes.c_uint8),
        ("tpsFailMaxAdc", ctypes.c_uint8),
        ("tpsFailFallbackPct", ctypes.c_uint8),
        ("revSoftFine10Rpm", ctypes.c_uint8),
        ("revHardHyst10Rpm", ctypes.c_uint8),
    ]


class M52AdvStateC(ctypes.Structure):
    _fields_ = [
        ("xtauPuddle_us", ctypes.c_int32),
        ("xtauLastMs", ctypes.c_uint32),
        ("egoLastStepMs", ctypes.c_uint32),
        ("chargeTempC", ctypes.c_int16),
        ("nlTpsPct2", ctypes.c_uint8),
        ("itbLoad", ctypes.c_uint8),
        ("xtauLastCorrPct", ctypes.c_int8),
        ("statusFlags", ctypes.c_uint8),
        ("tpsFaultCounter", ctypes.c_uint8),
        ("revHardLatched", ctypes.c_uint8),
        ("xtauRemNum", ctypes.c_int16),
    ]


def parse_mlg_v2(path: Path) -> List[Dict[str, float]]:
    raw = path.read_bytes()
    if len(raw) < 24 or raw[:6] != b"MLVLG\x00":
        raise ValueError(f"Arquivo MLG inválido: {path}")
    _, ver, _, info_start, data_start, rec_len, num_fields = struct.unpack_from(">6sHIIIHH", raw, 0)
    if ver != 2:
        raise ValueError(f"Versão MLG não suportada ({ver}) em {path}")

    fields: List[Tuple[str, int, float, float]] = []
    pos = 24
    for _ in range(num_fields):
        ft = raw[pos]
        if ft not in MLG_TYPE_FMT:
            raise ValueError(f"Tipo MLG desconhecido {ft} em {path} offset {pos}")
        name = raw[pos + 1 : pos + 35].split(b"\x00", 1)[0].decode("latin1", "replace").strip()
        if ft in (10, 11, 12, 16, 17, 18):
            scale, transform = 1.0, 0.0
        else:
            scale, transform = struct.unpack_from(">ff", raw, pos + 46)
        fields.append((name, ft, scale, transform))
        pos += 89

    rows: List[Dict[str, float]] = []
    p = data_start
    total_len = len(raw)
    while p + 4 <= total_len:
        btype = raw[p]
        if btype == 0:
            if p + 4 + rec_len + 1 > total_len:
                break
            payload = raw[p + 4 : p + 4 + rec_len]
            off = 0
            row: Dict[str, float] = {}
            for name, ft, sc, tr in fields:
                fmt, sz = MLG_TYPE_FMT[ft]
                val = struct.unpack_from(fmt, payload, off)[0]
                off += sz
                row[name] = (val + tr) * sc
            rows.append(row)
            p += 4 + rec_len + 1
        elif btype == 1:
            p += 54
        else:
            break
    return rows


def parse_csv_log(path: Path) -> List[Dict[str, float]]:
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    hdr_idx = 0
    for i, ln in enumerate(lines[:15]):
        if "RPM" in ln and ("MAP" in ln or "TPS" in ln):
            hdr_idx = i
            break
    delim = "\t" if "\t" in lines[hdr_idx] else ","
    reader = csv.DictReader(lines[hdr_idx:], delimiter=delim)
    rows: List[Dict[str, float]] = []
    for r in reader:
        out: Dict[str, float] = {}
        for k, v in r.items():
            if not k or v is None:
                continue
            try:
                out[k.strip()] = float(v)
            except ValueError:
                pass
        if "RPM" in out:
            rows.append(out)
    return rows


def build_sil_library(tmpdir: Path) -> ctypes.CDLL:
    wrapper_cpp = tmpdir / "m52_sil_wrapper.cpp"
    wrapper_cpp.write_text(
        f"""
#include "{(ROOT / 'firmware' / 'm52_advanced.h').as_posix()}"

extern "C" {{
  void sil_init(void) {{ m52AdvInit(); }}
  void sil_get_state(struct m52_adv_state_t *out) {{ *out = m52State; }}
  uint8_t sil_process_tps(const struct m52_adv_config_t *cfg, uint8_t rawAdc, uint8_t linTps2) {{
    return m52ProcessTPS(cfg, rawAdc, linTps2);
  }}
  uint8_t sil_calc_itb(const struct m52_adv_config_t *cfg, uint16_t mapKpa, uint16_t baroKpa,
                       uint16_t rpm, uint8_t tpsPct2) {{
    return m52CalcITBLoad(cfg, mapKpa, baroKpa, rpm, tpsPct2);
  }}
  int16_t sil_calc_ct(const struct m52_adv_config_t *cfg, int16_t iatC, int16_t cltC,
                      uint16_t rpm, uint8_t loadPct) {{
    return m52CalcChargeTemp(cfg, iatC, cltC, rpm, loadPct);
  }}
  uint16_t sil_apply_xtau(const struct m52_adv_config_t *cfg, uint16_t basePwUs,
                          int16_t cltC, uint16_t rpm, uint32_t nowMs) {{
    return m52ApplyXTau(cfg, basePwUs, cltC, rpm, nowMs);
  }}
  uint16_t sil_xtau_fuel_hook(const struct m52_adv_config_t *cfg, uint32_t baseIntermediateUs,
                              uint8_t allFuelChannelsOff, int16_t cltC, uint16_t rpm, uint32_t nowMs) {{
    return m52XTauFuelHook(cfg, baseIntermediateUs, allFuelChannelsOff != 0U, cltC, rpm, nowMs);
  }}
}}
""",
        encoding="utf-8",
    )
    so_path = tmpdir / "libm52_sil.so"
    subprocess.check_call(
        [
            "g++",
            "-std=c++11",
            "-shared",
            "-fPIC",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            str(ROOT / "firmware" / "m52_advanced.cpp"),
            str(wrapper_cpp),
            "-o",
            str(so_path),
        ]
    )
    lib = ctypes.CDLL(str(so_path))
    lib.sil_process_tps.argtypes = [ctypes.POINTER(M52AdvConfigC), ctypes.c_uint8, ctypes.c_uint8]
    lib.sil_process_tps.restype = ctypes.c_uint8
    lib.sil_calc_itb.argtypes = [
        ctypes.POINTER(M52AdvConfigC),
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint16,
        ctypes.c_uint8,
    ]
    lib.sil_calc_itb.restype = ctypes.c_uint8
    lib.sil_calc_ct.argtypes = [
        ctypes.POINTER(M52AdvConfigC),
        ctypes.c_int16,
        ctypes.c_int16,
        ctypes.c_uint16,
        ctypes.c_uint8,
    ]
    lib.sil_calc_ct.restype = ctypes.c_int16
    lib.sil_apply_xtau.argtypes = [
        ctypes.POINTER(M52AdvConfigC),
        ctypes.c_uint16,
        ctypes.c_int16,
        ctypes.c_uint16,
        ctypes.c_uint32,
    ]
    lib.sil_apply_xtau.restype = ctypes.c_uint16
    lib.sil_xtau_fuel_hook.argtypes = [
        ctypes.POINTER(M52AdvConfigC),
        ctypes.c_uint32,
        ctypes.c_uint8,
        ctypes.c_int16,
        ctypes.c_uint16,
        ctypes.c_uint32,
    ]
    lib.sil_xtau_fuel_hook.restype = ctypes.c_uint16
    lib.sil_get_state.argtypes = [ctypes.POINTER(M52AdvStateC)]
    return lib


def build_default_cfg_c() -> M52AdvConfigC:
    from copilot.m52_multitable_optimizer import M52Page15Config

    cfg_py = M52Page15Config()
    # Ativar todas as features M52 no SIL para exercitar o pipeline completo (incluindo X-Tau e ITB)
    cfg_py.m52_adv_flags = 0xFF
    raw = cfg_py.to_bytes()
    assert len(raw) == ctypes.sizeof(M52AdvConfigC) == 94
    return M52AdvConfigC.from_buffer_copy(raw)


def get_col(row: Dict[str, float], names: Tuple[str, ...], default: float = 0.0) -> float:
    for n in names:
        if n in row and math.isfinite(row[n]):
            return row[n]
    return default


def replay_log(lib: ctypes.CDLL, cfg: M52AdvConfigC, log_path: Path) -> Tuple[dict, List[str]]:
    rows = parse_mlg_v2(log_path) if log_path.suffix.lower() == ".mlg" else parse_csv_log(log_path)
    errors: List[str] = []
    if not rows:
        return {"file": log_path.name, "records": 0}, [f"Log vazio: {log_path}"]

    lib.sil_init()
    st = M52AdvStateC()

    max_add_lim = int(cfg.xtauMaxAddPct) + 2
    max_cut_lim = -(int(cfg.xtauMaxCutPct) + 2)

    an_zone_cnt = 0
    xtau_active_cnt = 0
    fuel_cut_cnt = 0
    prev_puddle = 0  # sil_init() zera o filme; só o X-Tau altera xtauPuddle_us entre amostras
    steady_corrs: List[int] = []
    all_corrs: List[int] = []
    max_pw_out = 0
    max_puddle = 0
    max_rpm = 0
    prev_tps: Optional[float] = None
    prev_t: Optional[float] = None

    for idx, row in enumerate(rows):
        if "Time" in row and not math.isfinite(row["Time"]):
            continue
        t_sec = get_col(row, ("Time", "time"), idx * 0.05)
        now_ms = max(1, int(round(t_sec * 1000.0)))
        rpm = max(0, min(12000, int(round(get_col(row, ("RPM",), 0.0)))))
        map_kpa = max(10, min(255, int(round(get_col(row, ("MAP",), 92.0)))))
        baro_kpa = max(60, min(115, int(round(get_col(row, ("Baro", "Barometer"), 92.0)))))
        tps_pct = max(0.0, min(100.0, get_col(row, ("TPS",), 0.0)))
        tps2 = max(0, min(200, int(round(tps_pct * 2.0))))
        # Reconstruir ADC invertido aproximado dentro da janela válida para não forçar falso TPS fault em logs sem TPS ADC
        raw_adc = max(45, min(240, int(round(240.0 - tps_pct * 1.95))))
        clt_c = max(-40, min(150, int(round(get_col(row, ("CLT", "Coolant"), 85.0)))))
        iat_c = max(-40, min(150, int(round(get_col(row, ("IAT", "MAT"), 35.0)))))
        pw_ms = max(0.0, get_col(row, ("PW", "PW1"), 0.0))
        # Remover ~1.0ms estimado de deadtime quando PW > 1.0ms para obter baseFuelPw realista
        base_pw_us = 0 if pw_ms <= 0.15 else min(65000, max(100, int(round(max(0.1, pw_ms - 0.9) * 1000.0))))

        tps_mapped = lib.sil_process_tps(ctypes.byref(cfg), raw_adc, tps2)
        itb_load = lib.sil_calc_itb(ctypes.byref(cfg), map_kpa, baro_kpa, rpm, tps_mapped)
        ct_c = lib.sil_calc_ct(ctypes.byref(cfg), iat_c, clt_c, rpm, itb_load)
        # PW() alimenta o X-Tau via m52XTauFuelHook() (docs/specs/xtau_dfco_hook.md). Os datalogs não trazem
        # fuelChannelsOn, então allFuelChannelsOff=0: base 0 (DFCO / corte) precisa sair 0 e apenas secar o filme.
        pw_out = lib.sil_xtau_fuel_hook(ctypes.byref(cfg), base_pw_us, 0, clt_c, rpm, now_ms)
        lib.sil_get_state(ctypes.byref(st))

        if base_pw_us == 0:
            fuel_cut_cnt += 1
            if pw_out != 0:
                errors.append(f"{log_path.name}#{idx}: corte de combustível (base=0) retornou pw_out={pw_out} != 0")
            if st.xtauPuddle_us > prev_puddle:
                errors.append(
                    f"{log_path.name}#{idx}: filme X-Tau cresceu durante corte ({prev_puddle} -> {st.xtauPuddle_us} us)"
                )
        prev_puddle = int(st.xtauPuddle_us)

        max_rpm = max(max_rpm, rpm)
        max_pw_out = max(max_pw_out, int(pw_out))
        max_puddle = max(max_puddle, int(st.xtauPuddle_us))

        if tps_mapped > 200:
            errors.append(f"{log_path.name}#{idx}: tps_mapped={tps_mapped} > 200")
        if itb_load > 100:
            errors.append(f"{log_path.name}#{idx}: itb_load={itb_load} > 100")
        if ct_c < -40 or ct_c > 150:
            errors.append(f"{log_path.name}#{idx}: chargeTempC={ct_c} fora de [-40..150]")
        if pw_out > 65000:
            errors.append(f"{log_path.name}#{idx}: pw_out={pw_out} > 65000")
        if st.xtauPuddle_us < 0 or st.xtauPuddle_us > 6_000_000:
            errors.append(f"{log_path.name}#{idx}: xtauPuddle_us={st.xtauPuddle_us} fora de [0..6e6]")

        if st.statusFlags & 0x01:
            an_zone_cnt += 1
        if st.statusFlags & 0x04:
            xtau_active_cnt += 1
            corr = int(st.xtauLastCorrPct)
            all_corrs.append(corr)
            if corr > max_add_lim or corr < max_cut_lim:
                errors.append(f"{log_path.name}#{idx}: xtauCorr={corr}% fora dos clamps [{max_cut_lim}, {max_add_lim}]")
            if prev_tps is not None and prev_t is not None and (t_sec - prev_t) > 0.005:
                tps_dot = abs(tps_pct - prev_tps) / (t_sec - prev_t)
                if rpm >= 1400 and base_pw_us >= 1200 and tps_dot < 3.0:
                    steady_corrs.append(abs(corr))

        prev_tps = tps_pct
        prev_t = t_sec
        if len(errors) >= 10:
            break

    med_steady = statistics.median(steady_corrs) if steady_corrs else 0.0
    if steady_corrs and med_steady > 8.0:
        errors.append(f"{log_path.name}: mediana |X-Tau corr| em regime permanente muito alta ({med_steady:.1f}% > 8.0%)")

    summary = {
        "file": log_path.name,
        "records": len(rows),
        "max_rpm": max_rpm,
        "itb_an_zone_pct": round(100.0 * an_zone_cnt / len(rows), 1),
        "xtau_active_samples": xtau_active_cnt,
        "fuel_cut_samples": fuel_cut_cnt,
        "xtau_corr_min_pct": min(all_corrs) if all_corrs else 0,
        "xtau_corr_max_pct": max(all_corrs) if all_corrs else 0,
        "steady_median_abs_corr_pct": round(med_steady, 2),
        "max_pw_out_us": max_pw_out,
        "max_puddle_us": max_puddle,
    }
    return summary, errors


def pick_python() -> str:
    venv_py = Path.home() / ".venvs" / "speeduino-pio" / "bin" / "python"
    return str(venv_py) if venv_py.exists() else sys.executable


def main() -> int:
    ap = argparse.ArgumentParser(description="Hard Gate 3: UBSan C++ + Co-Pilot Suite + Real Datalog SIL Replay")
    ap.add_argument("--log", type=str, default=None, help="Rodar replay SIL apenas em um arquivo .mlg/.csv específico")
    ap.add_argument("--skip-copilot", action="store_true", help="Pular suíte Python do Co-Pilot")
    ap.add_argument("--report", type=str, default=None, help="Salvar relatório JSON de replay SIL neste caminho")
    args = ap.parse_args()

    print("=== [GATE 3] C++ UBSAN + CO-PILOT SUITE + REAL DATALOG SIL REPLAY ===")

    with tempfile.TemporaryDirectory(prefix="m52_gate3_") as td:
        tmpdir = Path(td)

        # 1) C++ Unit + UBSan Fuzz
        test_bin = tmpdir / "test_m52_ubsan"
        print("[RUN] Compilando e rodando tests/test_m52_advanced.cpp (-Wall -Wextra -Werror -fsanitize=undefined)...")
        subprocess.check_call(
            [
                "g++",
                "-std=c++11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsanitize=undefined",
                str(ROOT / "firmware" / "m52_advanced.cpp"),
                str(ROOT / "tests" / "test_m52_advanced.cpp"),
                "-o",
                str(test_bin),
            ]
        )
        subprocess.check_call([str(test_bin)])

        # 2) Co-Pilot Suite + Chaos & Fault-Injection Suite
        if not args.skip_copilot:
            py = pick_python()
            print(f"[RUN] Rodando tests/test_copilot_suite.py via {py}...")
            subprocess.check_call([py, str(ROOT / "tests" / "test_copilot_suite.py")], cwd=str(ROOT))
            print(f"[RUN] Rodando tests/test_copilot_chaos.py via {py}...")
            subprocess.check_call([py, str(ROOT / "tests" / "test_copilot_chaos.py")], cwd=str(ROOT))

        # 3) Real Datalog SIL Replay
        lib = build_sil_library(tmpdir)
        cfg = build_default_cfg_c()
        if args.log:
            logs = [Path(args.log)]
        else:
            logs = sorted(Path(p) for p in glob.glob(str(ROOT / "logs_and_tunes" / "**" / "DataLogs" / "*.mlg"), recursive=True))

        if not logs:
            print("[FAIL] Nenhum datalog real (.mlg/.csv) encontrado para replay SIL.")
            return 1

        summaries: List[dict] = []
        all_errors: List[str] = []
        print(f"\n--- Replay SIL em {len(logs)} datalogs reais ---")
        for lp in logs:
            s, errs = replay_log(lib, cfg, lp)
            summaries.append(s)
            all_errors.extend(errs)
            print(
                f"  {s['file']:28s} | {s['records']:5d} rec | maxRPM={s['max_rpm']:4d} | "
                f"AN={s['itb_an_zone_pct']:4.1f}% | X-Tau=[{s['xtau_corr_min_pct']:+3d}%, {s['xtau_corr_max_pct']:+3d}%] | "
                f"steadyMed={s['steady_median_abs_corr_pct']:.1f}% | maxPW={s['max_pw_out_us']}us"
            )

        if args.report:
            Path(args.report).write_text(json.dumps({"logs": summaries, "errors": all_errors}, indent=2) + "\n", encoding="utf-8")
            print(f"[OK] Relatório SIL salvo em {args.report}")

        if all_errors:
            for e in all_errors:
                print(f"[FAIL] {e}")
            return 1

    print("[PASS] Hard Gate 3 aprovado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
