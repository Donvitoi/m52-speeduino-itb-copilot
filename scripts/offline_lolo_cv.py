#!/usr/bin/env python3
"""
scripts/offline_lolo_cv.py

Option A (C1) thin Python orchestrator for zero-serial Leave-One-Log-Out Cross-Validation (LOLO-CV)
over real TunerStudio .mlg / SD SPD_*.csv logs.

Delegates 100% of parsing, Bierman UDU^T + Tobit/Huber learning, Schur barriers, and Q8 VE evaluation
to the exact Java 8 engine bundled in tunerstudio/M52-CoPilot.jar (m52copilot.OfflineRunner) —
zero duplicated math in Python.

Usage:
    python3 scripts/offline_lolo_cv.py --tune dist/M52_StageA_ReadyToRun.msq --logs log1.mlg log2.mlg ...
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_JAR = ROOT / "tunerstudio" / "M52-CoPilot.jar"


def _find_java() -> str:
    j = shutil.which("java")
    if j:
        return j
    fb = Path("/usr/local/buildtools/java/jdk/bin/java")
    if fb.is_file():
        return str(fb)
    raise RuntimeError("JDK/java nao encontrado no PATH.")


def _run_offline_runner(
    java_bin: str,
    jar: Path,
    tune: Path,
    train_logs: List[Path],
    eval_log: Path | None = None,
    out_table: Path | None = None,
    track: bool = False,
) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="m52_lolo_") as td:
        out_json = Path(td) / "out.json"
        cmd = [
            java_bin,
            "-cp",
            str(jar),
            "m52copilot.OfflineRunner",
            "--tune",
            str(tune),
            "--logs",
            *[str(p) for p in train_logs],
            "--out-json",
            str(out_json),
        ]
        if eval_log is not None:
            cmd.extend(["--eval-log", str(eval_log)])
        if out_table is not None:
            cmd.extend(["--out-table", str(out_table)])
        if track:
            cmd.append("--track")
        env = {k: v for k, v in os.environ.items() if k not in ("_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")}
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=env)
        if proc.returncode != 0:
            raise RuntimeError(f"OfflineRunner falhou (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
        return json.loads(out_json.read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser(description="Leave-One-Log-Out CV via M52-CoPilot.jar OfflineRunner (Option A C1).")
    ap.add_argument("--jar", type=Path, default=DEFAULT_JAR, help="Caminho para tunerstudio/M52-CoPilot.jar")
    ap.add_argument("--tune", type=Path, required=True, help="Arquivo .msq base (ex: dist/M52_StageA_ReadyToRun.msq)")
    ap.add_argument("--logs", type=Path, nargs="+", required=True, help="Lista de logs .mlg/.csv")
    ap.add_argument("--out-table", type=Path, default=None, help="Opcional: exportar .table VE sugerida com todos os logs")
    ap.add_argument("--out-json", type=Path, default=None, help="Opcional: salvar relatorio LOLO-CV completo em JSON")
    ap.add_argument("--track", action="store_true", help="Habilita modo pista no OfflineRunner")
    args = ap.parse_args()

    java_bin = _find_java()
    jar = args.jar.resolve()
    tune = args.tune.resolve()
    logs = [p.resolve() for p in args.logs]

    # Full-dataset run
    full = _run_offline_runner(java_bin, jar, tune, logs, eval_log=None, out_table=args.out_table, track=args.track)

    # Leave-One-Log-Out CV (only when >= 2 logs)
    folds: List[Dict[str, Any]] = []
    if len(logs) >= 2:
        for i, held in enumerate(logs):
            train = [p for j, p in enumerate(logs) if j != i]
            res = _run_offline_runner(java_bin, jar, tune, train, eval_log=held, track=args.track)
            folds.append({
                "held_out": held.name,
                "train_obs": res["observations"],
                "cells_changed": res["cells_changed"],
                "base_eval": res["base_eval"],
                "suggested_eval": res["suggested_eval"],
            })

    tot_sec = sum(f["base_eval"]["seconds"] for f in folds)
    lolo_base_mae = (
        sum(f["base_eval"]["mae_pct"] * f["base_eval"]["seconds"] for f in folds) / tot_sec
        if tot_sec > 0
        else full["base_eval"]["mae_pct"]
    )
    lolo_sugg_mae = (
        sum(f["suggested_eval"]["mae_pct"] * f["suggested_eval"]["seconds"] for f in folds) / tot_sec
        if tot_sec > 0
        else full["suggested_eval"]["mae_pct"]
    )

    summary = {
        "tune": str(tune),
        "jar": str(jar),
        "version": full["version"],
        "fw_caps": full["fw_caps"],
        "fingerprint": full["fingerprint"],
        "rail_lambda": full["rail_lambda"],
        "total_frames": full["total_frames"],
        "checksum_errors": full["checksum_errors"],
        "observations": full["observations"],
        "cells_changed": full["cells_changed"],
        "full_base_eval": full["base_eval"],
        "full_suggested_eval": full["suggested_eval"],
        "lolo_weighted_base_mae_pct": round(lolo_base_mae, 3),
        "lolo_weighted_suggested_mae_pct": round(lolo_sugg_mae, 3),
        "switch_knee": full["switch_knee"],
        "folds": folds,
    }

    if args.out_json:
        args.out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"=== M52-CoPilot v{summary['version']} Offline LOLO-CV ({summary['fw_caps']}, rail={summary['rail_lambda']} λ) ===")
    print(f"Tune: {tune.name} | fp={summary['fingerprint'][:12]} | frames={summary['total_frames']} | crc_err={summary['checksum_errors']} | obs={summary['observations']}")
    b, s = summary["full_base_eval"], summary["full_suggested_eval"]
    print(f"In-sample  ({b['seconds']:.1f}s steady, {b['rail_seconds']:.1f}s rail): Base MAE={b['mae_pct']:.2f}% (med {b['median_err_pct']:+.2f}%, >5% lean {b['pct_lean_over_5']:.1f}%) -> Sugerido MAE={s['mae_pct']:.2f}% ({summary['cells_changed']} cel.)")
    if folds:
        print(f"LOLO-CV ({len(folds)} folds, {tot_sec:.1f}s): Base MAE={lolo_base_mae:.2f}% -> Sugerido MAE={lolo_sugg_mae:.2f}%")
        for f in folds:
            fb, fs = f["base_eval"], f["suggested_eval"]
            print(f"  - {f['held_out']}: {fb['seconds']:.1f}s | Base {fb['mae_pct']:.2f}% -> Sugg {fs['mae_pct']:.2f}% (rail {fb['rail_seconds']:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
