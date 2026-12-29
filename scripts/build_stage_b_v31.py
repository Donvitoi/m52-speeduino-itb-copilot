#!/usr/bin/env python3
"""
scripts/build_stage_b_v31.py

Reproducible stdlib-only generator for Stage B v3.1 (dist/M52_StageB_ITB_Blended.msq)
and modular TunerStudio .msqpart files under tunes/stage_b_v31_parts/.

Base input: tunes/M52_StageB_2026-12-29_usuario.msq (byte-exact rollback of
logs_and_tunes/M52-Speeduino-v3/CurrentTune.msq from commit 1d7641c).

The VE table embedded below was fitted via weighted sparse least-squares with
4-fold 20s-block cross-validation on 28,414 steady-state frames from
logs_and_tunes/M52-Speeduino-v3/DataLogs/2026-12-28_23.12.28.mlg:
  - Baseline axes exact CV: wRMSE=3.798%, wMAE=2.728% (in-sample MAE=1.988%)
  - New axes exact CV: wRMSE=3.708%, wMAE=2.672% (in-sample MAE=1.952%, p90=3.907%)
  - Support rule (in CV folds and final fit): any change requires cw>=8,
    making a cell leaner requires cw>=20; else keep rounded interpolated prior.
  - Exact integer limits vs FLOAT interpolated user prior: [ceil(p*lo), floor(p*1.06)]
    with lo=0.92 (<=14 %load), lo=0.99 (>=76 %load), lo=0.94 (other). Zero rounding violations.
"""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE = ROOT / "tunes" / "M52_StageB_2026-12-29_usuario.msq"
DEFAULT_OUT_MSQ = ROOT / "dist" / "M52_StageB_ITB_Blended.msq"
DEFAULT_PARTS_DIR = ROOT / "tunes" / "stage_b_v31_parts"

# --- Stage B v3.1 Axes (100 RPM / 2 %load INI-representable) ---
NEW_RPM_BINS = [600, 800, 1000, 1300, 1500, 1900, 2100, 2300, 2700, 3200, 3700, 4200, 4800, 5400, 5900, 6800]
NEW_LOAD_BINS = [10, 14, 18, 22, 28, 34, 40, 44, 50, 54, 58, 62, 68, 76, 86, 100]

# Fitted VE table (rows = NEW_LOAD_BINS ascending 10..100, cols = NEW_RPM_BINS ascending 600..6800)
FITTED_VE_V31: List[List[int]] = [
    [46, 46, 44, 37, 34, 30, 28, 28, 29, 25, 29, 29, 30, 33, 35, 40],  # 10
    [50, 37, 42, 42, 41, 37, 36, 37, 33, 30, 30, 29, 29, 36, 38, 49],  # 14
    [49, 46, 48, 48, 46, 42, 40, 39, 36, 34, 31, 32, 30, 36, 41, 56],  # 18
    [52, 58, 56, 57, 52, 48, 46, 43, 39, 36, 35, 34, 37, 38, 42, 52],  # 22
    [62, 63, 62, 60, 57, 56, 51, 50, 48, 42, 40, 39, 40, 38, 41, 46],  # 28
    [64, 62, 67, 74, 68, 59, 57, 55, 53, 48, 46, 44, 46, 46, 43, 52],  # 34
    [76, 74, 81, 75, 71, 59, 59, 59, 57, 51, 49, 48, 46, 44, 49, 65],  # 40
    [83, 81, 86, 76, 70, 59, 56, 54, 54, 48, 51, 53, 50, 47, 50, 70],  # 44
    [90, 88, 88, 82, 71, 75, 65, 66, 66, 62, 53, 58, 56, 59, 65, 90],  # 50
    [89, 87, 88, 82, 79, 74, 74, 73, 74, 71, 65, 66, 66, 68, 78, 96],  # 54
    [88, 87, 90, 85, 88, 78, 77, 76, 76, 78, 70, 73, 72, 79, 87, 97],  # 58
    [86, 87, 94, 94, 95, 93, 88, 82, 89, 85, 77, 79, 77, 88, 94, 97],  # 62
    [86, 87, 96, 100, 97, 103, 91, 89, 97, 92, 88, 92, 92, 98, 102, 97],  # 68
    [85, 86, 96, 102, 99, 103, 97, 94, 99, 100, 97, 97, 102, 106, 104, 97],  # 76
    [83, 84, 93, 103, 100, 102, 95, 93, 99, 105, 102, 97, 102, 106, 104, 97],  # 86
    [83, 84, 93, 101, 104, 101, 95, 90, 100, 100, 100, 102, 103, 106, 103, 97],  # 100
]

# Ignition axes (NA-focused: drops 126 kPa waste, keeps 104 kPa top row, focuses 16..98 kPa)
NEW_MAP_BINS1 = [16, 22, 28, 34, 40, 46, 52, 58, 64, 70, 76, 82, 88, 92, 98, 104]
NEW_RPM_BINS2 = [600, 900, 1200, 1500, 1800, 2100, 2500, 3000, 3500, 4000, 4500, 5000, 5500, 6000, 6500, 6800]

# Lambda targets by load and RPM cap
LAMBDA_BY_LOAD: Dict[int, float] = {
    10: 1.00, 14: 1.00, 18: 1.00, 22: 1.00, 28: 1.00, 34: 1.00, 40: 1.00,
    44: 0.97, 50: 0.93, 54: 0.90, 58: 0.88, 62: 0.87, 68: 0.86,
    76: 0.85, 86: 0.85, 100: 0.85,
}
LAMBDA_CAP_BY_RPM: Dict[int, float] = {
    4200: 0.99, 4800: 0.98, 5400: 0.96, 5900: 0.94, 6800: 0.92,
}


def _extract_constant(xml_txt: str, name: str) -> str:
    m = re.search(rf'<constant[^>]*\bname="{re.escape(name)}"[^>]*>(.*?)</constant>', xml_txt, re.S)
    if not m:
        raise ValueError(f"Missing constant '{name}'")
    return m.group(1).strip()


def _replace_constant(xml_txt: str, name: str, new_body: str, required: bool = True) -> str:
    pat = re.compile(rf'(<constant[^>]*\bname="{re.escape(name)}"[^>]*>)(.*?)(</constant>)', re.S)
    out, n = pat.subn(lambda m: m.group(1) + new_body + m.group(3), xml_txt, count=1)
    if n == 0 and required:
        raise ValueError(f"Missing constant '{name}' for replacement")
    return out


def _numbers(xml_txt: str, name: str) -> List[float]:
    return [float(x) for x in _extract_constant(xml_txt, name).split()]


def _fmt_1d(vals: List[float], digits: int = 1) -> str:
    return " ".join(f"{v:.{digits}f}" for v in vals)


def _fmt_2d(rows: List[List[float]], digits: int = 1) -> str:
    return "\n" + "\n".join("         " + " ".join(f"{v:.{digits}f}" for v in row) for row in rows) + "\n      "


def _bilinear(table: List[List[float]], xs: List[float], ys: List[float], x: float, y: float) -> float:
    xc = min(max(x, xs[0]), xs[-1])
    yc = min(max(y, ys[0]), ys[-1])
    ix = 0
    for k in range(len(xs) - 1):
        ix = k
        if xc <= xs[k + 1]:
            break
    iy = 0
    for k in range(len(ys) - 1):
        iy = k
        if yc <= ys[k + 1]:
            break
    u = (xc - xs[ix]) / max(1e-9, xs[ix + 1] - xs[ix])
    w = (yc - ys[iy]) / max(1e-9, ys[iy + 1] - ys[iy])
    v00 = table[iy][ix]
    v01 = table[iy][ix + 1]
    v10 = table[iy + 1][ix]
    v11 = table[iy + 1][ix + 1]
    return v00 * (1 - u) * (1 - w) + v01 * u * (1 - w) + v10 * (1 - u) * w + v11 * u * w


def build_lambda_and_afr() -> Tuple[List[List[float]], List[List[float]]]:
    lam_rows: List[List[float]] = []
    afr_rows: List[List[float]] = []
    for ld in NEW_LOAD_BINS:
        base = LAMBDA_BY_LOAD[ld]
        lrow: List[float] = []
        arow: List[float] = []
        for rpm in NEW_RPM_BINS:
            cap = LAMBDA_CAP_BY_RPM.get(rpm, 1.00)
            lam = round(min(base, cap), 2)
            lrow.append(lam)
            arow.append(round(lam * 14.7, 1))
        lam_rows.append(lrow)
        afr_rows.append(arow)
    return lam_rows, afr_rows


def build_ignition(old_xml: str) -> Tuple[List[List[float]], List[List[float]]]:
    old_x = _numbers(old_xml, "rpmBins2")
    old_y = _numbers(old_xml, "mapBins1")
    old_flat = _numbers(old_xml, "advTable1")
    old_tbl = [old_flat[r * 16:(r + 1) * 16] for r in range(16)]

    # 1. Resample base surface onto new axes
    base = [
        [_bilinear(old_tbl, old_x, old_y, float(rpm), float(mp)) for rpm in NEW_RPM_BINS2]
        for mp in NEW_MAP_BINS1
    ]
    out = [[v for v in row] for row in base]

    # 2. Apply cruise advance bump on 34..64 kPa tapering linearly to 0 at 70 kPa
    for r, mp in enumerate(NEW_MAP_BINS1):
        if not (34 <= mp <= 64):
            continue
        taper = (70.0 - float(mp)) / (70.0 - 34.0)
        for c, rpm in enumerate(NEW_RPM_BINS2):
            if rpm <= 1200:
                continue
            elif 1500 <= rpm <= 2000:
                bump = 3.0
            elif 2100 <= rpm <= 3500:
                bump = 4.0
            elif 4000 <= rpm <= 5000:
                bump = 3.0
            else:
                bump = 2.0
            old_v = base[r][c]
            cap = min(42.0, max(old_v, 40.0))
            cand = min(cap, old_v + bump * taper)
            # Max +4 deg vs resampled old anywhere in 34..64
            out[r][c] = min(cand, old_v + 4.0)

    # 3. Round, enforce WOT <= 28 for >= 70 kPa, and keep <= 22 kPa / <= 1200 RPM unchanged
    for r, mp in enumerate(NEW_MAP_BINS1):
        for c, rpm in enumerate(NEW_RPM_BINS2):
            if mp >= 70:
                out[r][c] = float(min(28, round(base[r][c])))
            elif mp <= 22 or rpm <= 1200:
                out[r][c] = float(round(base[r][c]))
            else:
                out[r][c] = float(round(out[r][c]))

    # 4. Fix 28 kPa inversion at >= 1500 RPM (matches 34 kPa bump start): >= row(34 kPa) - 2, max +6 deg vs old
    r28 = NEW_MAP_BINS1.index(28)
    r34 = NEW_MAP_BINS1.index(34)
    for c, rpm in enumerate(NEW_RPM_BINS2):
        if rpm >= 1500:
            old_v = round(base[r28][c])
            target = out[r34][c] - 2.0
            val = max(out[r28][c], target)
            val = min(val, old_v + 6.0, 42.0)
            out[r28][c] = float(round(val))

    # 5. Enforce non-increasing with MAP from 34 kPa upward (keep >= 70 kPa <= 28)
    for c in range(16):
        for r in range(r34 + 1, 16):
            if out[r][c] > out[r - 1][c]:
                out[r][c] = out[r - 1][c]
            if NEW_MAP_BINS1[r] >= 70 and out[r][c] > 28.0:
                out[r][c] = 28.0
            # Never drop below 6 deg or exceed 42 deg
            out[r][c] = float(max(6, min(42, round(out[r][c]))))

    # 6. Re-verify step cap vs resampled base (keep rounded integers)
    for r, mp in enumerate(NEW_MAP_BINS1):
        for c in range(16):
            max_inc = 6.0 if (mp == 28 and NEW_RPM_BINS2[c] >= 1500) else 4.0
            if out[r][c] > round(base[r][c]) + max_inc:
                out[r][c] = float(round(base[r][c]) + max_inc)
            if mp >= 70 and out[r][c] > 28.0:
                out[r][c] = 28.0

    # Ensure monotonic invariant holds after step cap
    for c in range(16):
        for r in range(r34 + 1, 16):
            if out[r][c] > out[r - 1][c]:
                out[r][c] = out[r - 1][c]

    return out, base


def build_stage_b_v31_xml(base_xml: str) -> Tuple[str, Dict[str, object]]:
    xml = base_xml

    # Strip obsolete 2025.01.6 constant if carried over by TunerStudio cache
    xml = re.sub(r'[ \t]*<constant[^>]*\bname="UNALLOCATED_TOP_11"[^>]*>.*?</constant>\r?\n?', "", xml, flags=re.S)

    # Update bibliography comment & writeDate (preserve firmwareInfo)
    xml = re.sub(
        r'(<bibliography\b[^>]*\btuneComment=")[^"]*(")',
        r'\g<1>Stage B v3.1 (ITB Blended, VE fitted Dec 28-29, Lambda ramp, Cruise Spark, AE/DFCO, Start/Idle) | fwTarget=M52v3.1-LTPS-AVR | R33 Catalyst-Safe\g<2>',
        xml,
        count=1,
    )
    xml = re.sub(
        r'(<bibliography\b[^>]*\bwriteDate=")[^"]*(")',
        r'\g<1>Tue Dec 29 2026\g<2>',
        xml,
        count=1,
    )

    # 1. VE table & axes (sync rpmBinsAFR/loadBinsAFR too)
    xml = _replace_constant(xml, "rpmBins", "\n         " + "\n         ".join(f"{float(v):.1f}" for v in NEW_RPM_BINS) + "\n      ")
    xml = _replace_constant(xml, "fuelLoadBins", "\n         " + "\n         ".join(f"{float(v):.1f}" for v in NEW_LOAD_BINS) + "\n      ")
    xml = _replace_constant(xml, "rpmBinsAFR", "\n         " + "\n         ".join(f"{float(v):.1f}" for v in NEW_RPM_BINS) + "\n      ")
    xml = _replace_constant(xml, "loadBinsAFR", "\n         " + "\n         ".join(f"{float(v):.1f}" for v in NEW_LOAD_BINS) + "\n      ")
    xml = _replace_constant(xml, "veTable", _fmt_2d([[float(v) for v in row] for row in FITTED_VE_V31], digits=0))

    # 2. Lambda & AFR tables in exact sync
    lam_rows, afr_rows = build_lambda_and_afr()
    xml = _replace_constant(xml, "lambdaTable", _fmt_2d(lam_rows, digits=2))
    xml = _replace_constant(xml, "afrTable", _fmt_2d(afr_rows, digits=1))

    # 3. Ignition advTable1 & axes
    adv_rows, adv_base = build_ignition(base_xml)
    xml = _replace_constant(xml, "rpmBins2", "\n         " + "\n         ".join(f"{float(v):.1f}" for v in NEW_RPM_BINS2) + "\n      ")
    xml = _replace_constant(xml, "mapBins1", "\n         " + "\n         ".join(f"{float(v):.1f}" for v in NEW_MAP_BINS1) + "\n      ")
    xml = _replace_constant(xml, "advTable1", _fmt_2d(adv_rows, digits=0))

    # 4. AE / DFCO (corrections.cpp:534-551 decrements dfcoTaper at 10 Hz; dfcoTaperAdvance=0 keeps ignition clean)
    xml = _replace_constant(xml, "aeTime", "120.0")
    xml = _replace_constant(xml, "taeRates", "\n         6.0\n         75.0\n         110.0\n         125.0\n      ")
    xml = _replace_constant(xml, "dfcoDelay", "0.5")
    xml = _replace_constant(xml, "dfcoTaperEnable", '"On"')
    xml = _replace_constant(xml, "dfcoTaperTime", "0.5")
    xml = _replace_constant(xml, "dfcoTaperFuel", "0.0")
    xml = _replace_constant(xml, "dfcoTaperAdvance", "0.0")

    # 5. Start / warm-up / idle (keep idleFreq = 120.0)
    # wueBins = [0, 10, 15, 20, 30, 40, 45, 55, 60, 70]
    # Keep user values below 55 C (no cold-start data on current map; Dec 26-27 needed ~107-109% at 40-45 C).
    wue_new = [135.0, 120.0, 118.0, 112.0, 108.0, 105.0, 104.0, 100.0, 100.0, 100.0]
    xml = _replace_constant(xml, "wueRates", "\n         " + "\n         ".join(f"{v:.1f}" for v in wue_new) + "\n      ")
    xml = _replace_constant(xml, "iacCrankDuty", "\n         60.0\n         52.0\n         42.0\n         34.0\n      ")
    xml = _replace_constant(xml, "idleTaperTime", "5.0")
    # iacBins = [0, 20, 30, 40, 50, 60, 70, 75, 80, 90]
    iac_new = [57.0, 51.0, 47.0, 41.0, 37.0, 32.0, 26.0, 24.0, 23.0, 22.0]
    xml = _replace_constant(xml, "iacOLPWMVal", "\n         " + "\n         ".join(f"{v:.1f}" for v in iac_new) + "\n      ")

    # Normalize stale user floats that differ only by float rounding? Leave untouched so diff stays surgical!
    # Well-formed XML check
    ET.fromstring(xml.encode("latin-1"))

    meta = {
        "adv_rows": adv_rows,
        "adv_base": adv_base,
        "lam_rows": lam_rows,
        "afr_rows": afr_rows,
    }
    return xml, meta


def _grab_constant_tag(xml_txt: str, name: str) -> str:
    m = re.search(rf'([ \t]*<constant[^>]*\bname="{re.escape(name)}"[^>]*>.*?</constant>)', xml_txt, re.S)
    if not m:
        raise ValueError(f"msqpart: constant '{name}' not found")
    return "  " + m.group(1).strip()


def _parse_pages_map(xml_txt: str) -> Dict[str, Tuple[str, str]]:
    """Returns constant_name -> (page_number, page_size)."""
    root = ET.fromstring(xml_txt.encode("latin-1"))
    out: Dict[str, Tuple[str, str]] = {}
    for el in root:
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "page" and "number" in el.attrib:
            pnum = el.attrib["number"]
            psize = el.attrib.get("size", "")
            for ce in el:
                ctag = ce.tag.rsplit("}", 1)[-1]
                if ctag == "constant" and "name" in ce.attrib:
                    out[ce.attrib["name"]] = (pnum, psize)
    return out


def _write_msqpart(out_path: Path, title: str, xml_txt: str, const_names: List[str], page_map: Dict[str, Tuple[str, str]]) -> None:
    grouped: Dict[Tuple[str, str], List[str]] = {}
    for name in const_names:
        key = page_map[name]
        grouped.setdefault(key, []).append(_grab_constant_tag(xml_txt, name))
    pages_xml = []
    for (pnum, psize), items in sorted(grouped.items(), key=lambda kv: int(kv[0][0])):
        size_attr = f' size="{psize}"' if psize else ""
        pages_xml.append(f'<page number="{pnum}"{size_attr}>\n' + "\n".join(items) + "\n</page>")
    content = (
        '<?xml version="1.0" encoding="ISO-8859-1"?>\n'
        '<msq xmlns="http://www.msefi.com/:msq">\n'
        f'<bibliography author="M52B28 ITB Stage B v3.1" tuneComment="{title}" writeDate="Tue Dec 29 2026"/>\n'
        '<versionInfo fileFormat="5.0" firmwareInfo="Speeduino+2025.01.7+M52v3.1-LTPS-AVR" nPages="15" signature="speeduino 202501"/>\n'
        + "\n".join(pages_xml)
        + "\n</msq>\n"
    )
    ET.fromstring(content.encode("latin-1"))
    out_path.write_text(content, encoding="latin-1")


def write_parts(full_xml: str, parts_dir: Path) -> List[Path]:
    parts_dir.mkdir(parents=True, exist_ok=True)
    pmap = _parse_pages_map(full_xml)
    specs = [
        ("1_ve_eixos_v31.msqpart", "Stage B v3.1 Parte 1 - VE e eixos (load 44 / rpm 1500,2100)", ["rpmBins", "fuelLoadBins", "veTable"]),
        ("2_lambda_v31.msqpart", "Stage B v3.1 Parte 2 - Lambda e AFR sincronizados", ["rpmBinsAFR", "loadBinsAFR", "lambdaTable", "afrTable"]),
        ("3_ignicao_v31.msqpart", "Stage B v3.1 Parte 3 - Ignicao advTable1 (cruzeiro + inversao 28 kPa, WOT max 28 deg)", ["rpmBins2", "mapBins1", "advTable1"]),
        ("4_transientes_v31.msqpart", "Stage B v3.1 Parte 4 - Transientes AE e DFCO", ["aeTime", "taeRates", "dfcoDelay", "dfcoTaperEnable", "dfcoTaperTime", "dfcoTaperFuel", "dfcoTaperAdvance"]),
        ("5_partida_warmup_lenta_v31.msqpart", "Stage B v3.1 Parte 5 - Partida, Warm-up e Lenta", ["wueRates", "iacCrankDuty", "idleTaperTime", "iacOLPWMVal"]),
    ]
    written: List[Path] = []
    for fname, title, names in specs:
        p = parts_dir / fname
        _write_msqpart(p, title, full_xml, names, pmap)
        written.append(p)
    return written


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build Stage B v3.1 MSQ and modular .msqpart files (stdlib only).")
    ap.add_argument("--base", type=Path, default=DEFAULT_BASE)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT_MSQ)
    ap.add_argument("--parts-dir", type=Path, default=DEFAULT_PARTS_DIR)
    ap.add_argument("--no-parts", action="store_true")
    args = ap.parse_args(argv)

    base_xml = args.base.read_text(encoding="latin-1")
    out_xml, _ = build_stage_b_v31_xml(base_xml)
    args.out.write_text(out_xml, encoding="latin-1")
    print(f"Wrote {args.out} ({len(out_xml)} bytes)")
    if not args.no_parts:
        parts = write_parts(out_xml, args.parts_dir)
        for p in parts:
            print(f"Wrote {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
