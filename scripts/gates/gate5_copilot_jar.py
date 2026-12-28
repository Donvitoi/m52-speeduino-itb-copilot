#!/usr/bin/env python3
"""
Hard Gate 5 — M52-CoPilot v2.0 Java 8 Plugin & Offline CLI Verification Gate.

Verifies:
  1. Shipped tunerstudio/M52-CoPilot.jar integrity:
     - MANIFEST.MF contains ApplicationPlugin: m52copilot.CoPilotPlugin and Implementation-Version >= 2.0.0
     - Every .class is Java 8 bytecode (major version 52)
     - Zero com.efiAnalytics.* or *Test.class leaked into the JAR
     - Every src/m52copilot/*.java class is present in the JAR
     - SHA-256 listed and matching in dist/RELEASE_SHA256.txt
  2. Strict Java 8 compilation (--release 8 -Xlint:all,-options,-serial -Werror) + EngineTest (0 failures)
     and HostTest (when TS_API_JAR is available).
  3. End-to-end OfflineRunner CLI smoke test (SPD_*.csv + Stage A v2.2 MSQ -> valid JSON output, zero errors).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN = ROOT / "tunerstudio" / "plugin"
JAR = ROOT / "tunerstudio" / "M52-CoPilot.jar"
MANIFEST = ROOT / "dist" / "RELEASE_SHA256.txt"
STAGE_A = ROOT / "dist" / "M52_StageA_ReadyToRun.msq"
NEEDS_API = {"TsEcu", "CoPilotPlugin", "Cockpit", "Report"}


def _find_jdk_bin(tool: str) -> Optional[str]:
    p = shutil.which(tool)
    if p:
        return p
    fb = Path("/usr/local/buildtools/java/jdk/bin") / tool
    return str(fb) if fb.is_file() else None


def _clean_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in ("_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_jar_structure(errors: List[str]) -> None:
    if not JAR.is_file():
        errors.append(f"JAR ausente: {JAR}")
        return
    try:
        with zipfile.ZipFile(JAR) as z:
            names = z.namelist()
            mf = z.read("META-INF/MANIFEST.MF").decode("utf-8", errors="replace")
            if "ApplicationPlugin: m52copilot.CoPilotPlugin" not in mf:
                errors.append("MANIFEST.MF sem ApplicationPlugin: m52copilot.CoPilotPlugin")
            m_ver = re.search(r"Implementation-Version:\s*(\d+)\.(\d+)\.(\d+)", mf)
            if not m_ver or int(m_ver.group(1)) < 2:
                errors.append(f"MANIFEST.MF Implementation-Version < 2.0.0: {mf!r}")
            leaked = [n for n in names if "efiAnalytics" in n or n.endswith("Test.class")]
            if leaked:
                errors.append(f"Classes proibidas no JAR: {leaked}")
            src_stems = {p.stem for p in (PLUGIN / "src" / "m52copilot").glob("*.java")}
            jar_stems = {Path(n).stem for n in names if n.endswith(".class") and "$" not in n}
            if src_stems != jar_stems:
                errors.append(f"Classes no JAR divergem de src/: faltando={sorted(src_stems - jar_stems)}, extras={sorted(jar_stems - src_stems)}")
            for n in names:
                if not n.endswith(".class"):
                    continue
                data = z.read(n)
                if len(data) < 8 or int.from_bytes(data[6:8], "big") != 52:
                    major = int.from_bytes(data[6:8], "big") if len(data) >= 8 else -1
                    errors.append(f"{n}: bytecode major={major} != 52 (Java 8 obrigatorio)")
                    break
    except Exception as exc:
        errors.append(f"Erro ao inspecionar JAR: {exc}")

    # Verify manifest entry in dist/RELEASE_SHA256.txt
    if not MANIFEST.is_file():
        errors.append(f"Manifesto ausente: {MANIFEST}")
    else:
        want = f"{_sha256(JAR)}  tunerstudio/M52-CoPilot.jar"
        lines = [ln.strip() for ln in MANIFEST.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if want not in lines:
            errors.append("dist/RELEASE_SHA256.txt nao contem o SHA-256 atual de tunerstudio/M52-CoPilot.jar")


def verify_compile_and_tests(errors: List[str]) -> None:
    javac = _find_jdk_bin("javac")
    java = _find_jdk_bin("java")
    if not javac or not java:
        errors.append("JDK (javac/java) ausente: Hard Gate 5 requer compilacao Java 8 + EngineTest.")
        return

    api_jar = os.environ.get("TS_API_JAR", "")
    with tempfile.TemporaryDirectory(prefix="m52_gate5_") as td:
        tdp = Path(td)
        out_main = tdp / "main"
        out_test = tdp / "test"
        out_main.mkdir()
        out_test.mkdir()
        env = _clean_env()

        if api_jar and Path(api_jar).is_file():
            src_files = sorted(str(p) for p in (PLUGIN / "src" / "m52copilot").glob("*.java"))
            c1 = subprocess.run(
                [javac, "--release", "8", "-encoding", "UTF-8", "-Xlint:all,-options,-serial", "-Werror", "-cp", api_jar, "-d", str(out_main), *src_files],
                capture_output=True, text=True, env=env, timeout=120,
            )
            if c1.returncode != 0:
                errors.append(f"javac main (-Werror) falhou:\n{c1.stderr[-2000:]}")
                return
            test_files = sorted(str(p) for p in (PLUGIN / "test" / "m52copilot").glob("*.java"))
            c2 = subprocess.run(
                [javac, "--release", "8", "-encoding", "UTF-8", "-Xlint:-options", "-cp", f"{api_jar}{os.pathsep}{out_main}", "-d", str(out_test), *test_files],
                capture_output=True, text=True, env=env, timeout=120,
            )
            if c2.returncode != 0:
                errors.append(f"javac tests falhou:\n{c2.stderr[-2000:]}")
                return
            t1 = subprocess.run([java, "-cp", f"{out_main}{os.pathsep}{out_test}", "m52copilot.EngineTest"], capture_output=True, text=True, env=env, timeout=240)
            if t1.returncode != 0 or " 0 falhas" not in t1.stdout:
                errors.append(f"EngineTest falhou (rc={t1.returncode}):\n{t1.stdout[-2000:]}\n{t1.stderr[-1000:]}")
            t2 = subprocess.run([java, "-Djava.awt.headless=true", "-cp", f"{api_jar}{os.pathsep}{out_main}{os.pathsep}{out_test}", "m52copilot.HostTest"], capture_output=True, text=True, env=env, timeout=240)
            if t2.returncode != 0 or " 0 falhas" not in t2.stdout:
                errors.append(f"HostTest falhou (rc={t2.returncode}):\n{t2.stdout[-2000:]}\n{t2.stderr[-1000:]}")
        else:
            # Core engine compile (-Werror) + EngineTest works everywhere without proprietary TS_API_JAR
            core_files = sorted(str(p) for p in (PLUGIN / "src" / "m52copilot").glob("*.java") if p.stem not in NEEDS_API)
            c1 = subprocess.run(
                [javac, "--release", "8", "-encoding", "UTF-8", "-Xlint:all,-options,-serial", "-Werror", "-d", str(out_main), *core_files],
                capture_output=True, text=True, env=env, timeout=120,
            )
            if c1.returncode != 0:
                errors.append(f"javac core (-Werror) falhou:\n{c1.stderr[-2000:]}")
                return
            c2 = subprocess.run(
                [javac, "--release", "8", "-encoding", "UTF-8", "-Xlint:-options", "-cp", str(out_main), "-d", str(out_test), str(PLUGIN / "test" / "m52copilot" / "EngineTest.java")],
                capture_output=True, text=True, env=env, timeout=120,
            )
            if c2.returncode != 0:
                errors.append(f"javac EngineTest falhou:\n{c2.stderr[-2000:]}")
                return
            t1 = subprocess.run([java, "-cp", f"{out_main}{os.pathsep}{out_test}", "m52copilot.EngineTest"], capture_output=True, text=True, env=env, timeout=240)
            if t1.returncode != 0 or " 0 falhas" not in t1.stdout:
                errors.append(f"EngineTest falhou (rc={t1.returncode}):\n{t1.stdout[-2000:]}\n{t1.stderr[-1000:]}")

        # L4: Verify shipped JAR bytecode matches freshly compiled src/ classes (prevents stale JAR shipping)
        if JAR.is_file():
            with zipfile.ZipFile(JAR) as z:
                mismatches = []
                for cls_file in sorted(out_main.rglob("*.class")):
                    rel = cls_file.relative_to(out_main).as_posix()
                    if rel not in z.namelist() or z.read(rel) != cls_file.read_bytes():
                        mismatches.append(rel)
                if mismatches:
                    errors.append(f"JAR desatualizado em relacao a src/ ({len(mismatches)} classe(s) divergente(s), ex: {mismatches[:4]}). Rode build.sh.")

        # OfflineRunner smoke test directly on shipped JAR using synthetic SPD_*.csv + Stage A v2.2 MSQ
        csv_file = tdp / "SPD_smoke.csv"
        rows = ["Time,RPM,MAP,Baro Pressure,TPS,FuelLoad,AFR,AFR Target,Gego,VE1,PW,Accel Enrich,Gwarm,CLT,IAT,Battery V,Duty Cycle,Advance _Current,VVT1 Duty,SecL,Sync Loss #,Engine,M52 Status Flags,DFCO,Sync status,Hard Limiter"]
        for i in range(60):
            t = i * 0.066
            afr = 15.1 + (i % 3) * 0.1
            rows.append(f"{t:.3f},2000,46,92,10,46,{afr:.1f},14.7,100,41,3.5,100,100,85,32,14.1,20,24,0,{int(t)},0,1,0,0,1,0")
        csv_file.write_text("\n".join(rows) + "\n", encoding="latin-1")
        out_json = tdp / "smoke.json"
        r_cli = subprocess.run(
            [java, "-cp", str(JAR), "m52copilot.OfflineRunner", "--tune", str(STAGE_A), "--logs", str(csv_file), "--out-json", str(out_json)],
            capture_output=True, text=True, env=env, timeout=60,
        )
        if r_cli.returncode != 0 or not out_json.is_file():
            errors.append(f"OfflineRunner CLI smoke falhou (rc={r_cli.returncode}):\n{r_cli.stdout}\n{r_cli.stderr}")
        else:
            doc = json.loads(out_json.read_text(encoding="utf-8"))
            if doc.get("fw_caps") != "M52v3.1-LTPS-AVR" or doc.get("observations", 0) < 1:
                errors.append(f"OfflineRunner smoke inesperado: {doc}")


def main() -> int:
    print("=== [GATE 5] M52-COPILOT v2.0 JAVA 8 PLUGIN & OFFLINE CLI GATE ===")
    errors: List[str] = []
    verify_jar_structure(errors)
    verify_compile_and_tests(errors)
    if errors:
        for e in errors:
            print(f"[FAIL] {e}")
        return 1
    print("[OK] tunerstudio/M52-CoPilot.jar: Java 8 (major=52), Manifest v2.x, zero vazamentos, SHA-256 sincronizado")
    print("[OK] Compilacao --release 8 -Werror + EngineTest + OfflineRunner CLI (SPD_*.csv + Stage A v2.2): PASS")
    print("[PASS] Hard Gate 5 aprovado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
