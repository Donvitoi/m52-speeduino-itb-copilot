#!/usr/bin/env python3
"""
scripts/virtual_dyno.py

Stdlib-only virtual road dyno comparator for Speeduino MLG v2 datalogs.
Extracts clean WOT pulls and compares acceleration rate (RPM/s) across RPM
bins between a baseline log (e.g. before ignition change) and a candidate log.

Usage:
  python3 scripts/virtual_dyno.py baseline.mlg candidate.mlg [--tps-min 80] [--bin-rpm 250]
"""

from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.gates.gate3_sil_replay import parse_mlg_v2  # noqa: E402


def extract_wot_samples(
    rows: Sequence[Dict[str, float]],
    tps_min: float = 80.0,
    min_clt: float = 75.0,
    max_clt: float = 101.0,
    min_rpm: float = 2000.0,
    max_rpm: float = 6500.0,
    min_pull_sec: float = 1.0,
    smooth_half: int = 2,
) -> List[Tuple[float, float]]:
    """Returns list of (rpm, d_rpm_per_s) samples from clean contiguous WOT pulls."""
    if len(rows) < 5:
        return []

    # Group contiguous valid WOT frames
    pulls: List[List[Tuple[float, float]]] = []
    cur: List[Tuple[float, float]] = []
    prev_t: Optional[float] = None
    for r in rows:
        t = r.get("Time", 0.0)
        rpm = r.get("RPM", 0.0)
        tps = r.get("TPS", 0.0)
        clt = r.get("CLT", 0.0)
        dfco = r.get("DFCO", 0.0)
        hard = r.get("Hard Limiter", 0.0)
        gap = (prev_t is not None) and ((t - prev_t) > 0.35 or t <= prev_t)
        valid = (
            (not gap)
            and (tps >= tps_min)
            and (min_clt <= clt <= max_clt)
            and (min_rpm <= rpm <= max_rpm)
            and (dfco == 0.0)
            and (hard == 0.0)
        )
        if valid:
            cur.append((t, rpm))
        else:
            if len(cur) >= 5 and (cur[-1][0] - cur[0][0]) >= min_pull_sec:
                pulls.append(cur)
            cur = [(t, rpm)] if (
                (tps >= tps_min)
                and (min_clt <= clt <= max_clt)
                and (min_rpm <= rpm <= max_rpm)
                and (dfco == 0.0)
                and (hard == 0.0)
            ) else []
        prev_t = t
    if len(cur) >= 5 and (cur[-1][0] - cur[0][0]) >= min_pull_sec:
        pulls.append(cur)

    # Central finite difference over +-smooth_half window inside each pull
    out: List[Tuple[float, float]] = []
    for p in pulls:
        if len(p) <= 2 * smooth_half:
            continue
        for i in range(smooth_half, len(p) - smooth_half):
            dt = p[i + smooth_half][0] - p[i - smooth_half][0]
            if dt <= 0.01:
                continue
            drpm = p[i + smooth_half][1] - p[i - smooth_half][1]
            slope = drpm / dt
            if slope > 0.0:
                out.append((p[i][1], slope))
    return out


def bin_rates(
    samples: Sequence[Tuple[float, float]],
    bin_rpm: int = 250,
    min_samples: int = 3,
) -> Dict[int, Tuple[float, int]]:
    """Groups (rpm, rpm_per_s) into bin centers -> (median_rate, count)."""
    buckets: Dict[int, List[float]] = {}
    for rpm, rate in samples:
        b = int(rpm // bin_rpm) * bin_rpm + (bin_rpm // 2)
        buckets.setdefault(b, []).append(rate)
    return {
        b: (statistics.median(vals), len(vals))
        for b, vals in sorted(buckets.items())
        if len(vals) >= min_samples
    }


def compare_logs(
    base_rows: Sequence[Dict[str, float]],
    cand_rows: Sequence[Dict[str, float]],
    tps_min: float = 80.0,
    bin_rpm: int = 250,
    min_samples: int = 3,
) -> List[Dict[str, float]]:
    b_bins = bin_rates(extract_wot_samples(base_rows, tps_min=tps_min), bin_rpm=bin_rpm, min_samples=min_samples)
    c_bins = bin_rates(extract_wot_samples(cand_rows, tps_min=tps_min), bin_rpm=bin_rpm, min_samples=min_samples)
    rows: List[Dict[str, float]] = []
    for b in sorted(set(b_bins) & set(c_bins)):
        br, bn = b_bins[b]
        cr, cn = c_bins[b]
        pct = (cr / br - 1.0) * 100.0 if br > 0 else 0.0
        rows.append({
            "rpm_bin": float(b),
            "base_rpm_s": br,
            "base_n": float(bn),
            "cand_rpm_s": cr,
            "cand_n": float(cn),
            "delta_pct": pct,
        })
    return rows


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Compare WOT acceleration rate (RPM/s) between two MLG v2 datalogs.")
    ap.add_argument("baseline", type=Path, help="Baseline .mlg file")
    ap.add_argument("candidate", type=Path, help="Candidate .mlg file")
    ap.add_argument("--tps-min", type=float, default=80.0)
    ap.add_argument("--bin-rpm", type=int, default=250)
    ap.add_argument("--min-samples", type=int, default=3)
    args = ap.parse_args(argv)

    base_rows = parse_mlg_v2(args.baseline)
    cand_rows = parse_mlg_v2(args.candidate)
    comp = compare_logs(base_rows, cand_rows, tps_min=args.tps_min, bin_rpm=args.bin_rpm, min_samples=args.min_samples)
    if not comp:
        print("Sem faixas de RPM com amostras WOT suficientes em ambos os logs.")
        return 1
    print(f"Comparacao virtual (mesma marcha, via plana, IAT/CLT proximos) — TPS >= {args.tps_min:.0f}%")
    print(f"{'RPM':>6} | {'Base RPM/s':>10} (n) | {'Cand RPM/s':>10} (n) | {'Delta %':>8}")
    print("-" * 55)
    for r in comp:
        print(
            f"{int(r['rpm_bin']):>6} | {r['base_rpm_s']:>10.1f} ({int(r['base_n']):>2}) | "
            f"{r['cand_rpm_s']:>10.1f} ({int(r['cand_n']):>2}) | {r['delta_pct']:>+7.2f}%"
        )
    mean_delta = statistics.mean(r["delta_pct"] for r in comp)
    print("-" * 55)
    print(f"Delta medio nas faixas sobrepostas: {mean_delta:+.2f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
