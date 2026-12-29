"""Testes unitarios para tools/benchmark_mac.command com stubs de macOS."""

from __future__ import annotations

import csv
import os
import pathlib
import stat
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "benchmark_mac.command"


def _make_exe(path: pathlib.Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class BenchmarkMacTest(unittest.TestCase):
    def test_benchmark_mac_script_with_macos_stubs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m52 bench home ") as tmp:
            tmp_path = pathlib.Path(tmp)
            fake_bin = tmp_path / "fake bin"
            fake_bin.mkdir()
            fake_home = tmp_path / "User Home"
            fake_home.mkdir()
            out_dir = fake_home / "Desktop"
            out_dir.mkdir()
            python_marker = tmp_path / "python3_was_called"
            lc_marker = tmp_path / "top_lc_all.txt"

            # Logs preexistentes (linhas antigas NAO devem aparecer no resumo)
            copilot_dir = fake_home / ".m52copilot"
            copilot_dir.mkdir()
            copilot_log = copilot_dir / "copilot_session.log"
            copilot_log.write_text(
                "2026-12-29 [PERF] OLD_PERF\n2026-12-29 [DROP] OLD_DROP\n",
                encoding="utf-8",
            )
            ts_proj = fake_home / "TunerStudioProjects" / "M52-Speeduino-v3"
            ts_proj.mkdir(parents=True)
            ts_debug = ts_proj / "TunerStudioAppDebug.txt"
            ts_debug.write_text(
                "Warning: Data Log write time OLD_WARN\n",
                encoding="utf-8",
            )

            # Stubs de macOS colocados antes no PATH
            _make_exe(
                fake_bin / "ps",
                """#!/usr/bin/env bash
cat <<'EOF'
  111  2000 /usr/bin/caffeinate -dims /Applications/TunerStudio_MS.app/Contents/MacOS/TunerStudio
  222  1000 /bin/bash -c echo TunerStudio_MS.app
  333 150000 /Applications/TunerStudio_MS.app/Contents/MacOS/JavaAppLauncher -Xmx512m
  444 450000 /Applications/TunerStudio_MS.app/Contents/MacOS/TunerStudioMS -Xmx512m
  555  3000 bash /tmp/tools/benchmark_mac.command 10
EOF
""",
            )
            _make_exe(
                fake_bin / "pgrep",
                """#!/usr/bin/env bash
if [ "${1:-}" = "-x" ] && [ "${2:-}" = "WindowServer" ]; then
  echo "999"
  exit 0
fi
exit 1
""",
            )
            # top inclui linha em branco final para garantir robustez do parser
            _make_exe(
                fake_bin / "top",
                f"""#!/usr/bin/env bash
printf '%s' "${{LC_ALL:-}}" > "{lc_marker}"
pid=""
prev=""
for a in "$@"; do
  if [ "$prev" = "-pid" ]; then pid="$a"; fi
  prev="$a"
done
echo "Processes: 200 total"
echo "%CPU"
echo "0.0"
if [ "$pid" = "444" ]; then
  echo "12.5"
elif [ "$pid" = "999" ]; then
  echo "7.2"
else
  echo "0.0"
fi
echo ""
""",
            )
            _make_exe(
                fake_bin / "pmset",
                """#!/usr/bin/env bash
echo "Note: No thermal warning level has been recorded"
echo "CPU_Speed_Limit = 100"
""",
            )
            # Nested LegacyBatteryInfo com chaves duplicadas ANTES das chaves de topo
            _make_exe(
                fake_bin / "ioreg",
                """#!/usr/bin/env bash
cat <<'EOF'
+-o AppleSmartBattery  <class AppleSmartBattery>
  {
    "LegacyBatteryInfo" = {
      "Amperage" = 999999
      "Voltage" = 1000
      "ExternalConnected" = Yes
    }
    "BatteryData" = {"Amperage"=888888,"Voltage"=2000}
    "ExternalConnected" = No
    "Amperage" = 18446744073709550616
    "Voltage" = 12000
  }
EOF
""",
            )
            # Stub python3 que falha e grava marcador se for chamado
            _make_exe(
                fake_bin / "python3",
                f"""#!/usr/bin/env bash
touch "{python_marker}"
exit 99
""",
            )

            env = os.environ.copy()
            env["HOME"] = str(fake_home)
            env["M52_BENCH_OUT_DIR"] = str(out_dir)
            env["LC_ALL"] = "pt_BR.UTF-8"
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

            # Verifica sintaxe antes de rodar
            chk = subprocess.run(
                ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False
            )
            self.assertEqual(chk.returncode, 0, chk.stderr)

            def append_new_events() -> None:
                time.sleep(2.0)
                with copilot_log.open("a", encoding="utf-8") as fh:
                    fh.write("2026-12-29 [PERF] NEW_PERF fps=8.0\n")
                    fh.write("2026-12-29 [DROP] NEW_DROP gap=2.1s\n")
                with ts_debug.open("a", encoding="utf-8") as fh:
                    fh.write("Warning: Data Log write time NEW_WARN\n")

            t = threading.Thread(target=append_new_events, daemon=True)
            t.start()

            proc = subprocess.run(
                ["bash", str(SCRIPT), "10"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            t.join(timeout=5)
            self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}")

            # python3 jamais pode ter sido invocado e LC_ALL deve ser forcado para C
            self.assertFalse(python_marker.exists(), "python3 nao deve ser chamado pelo script!")
            self.assertTrue(lc_marker.exists(), "top stub nao gravou LC_ALL")
            self.assertEqual(lc_marker.read_text(encoding="utf-8"), "C")

            csv_files = list(out_dir.glob("m52_bench_*.csv"))
            sum_files = list(out_dir.glob("m52_bench_*_resumo.txt"))
            self.assertEqual(len(csv_files), 1, csv_files)
            self.assertEqual(len(sum_files), 1, sum_files)

            with csv_files[0].open("r", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertGreaterEqual(len(rows), 2)
            row = rows[0]
            # Escolheu PID 444 (maior RSS real de TunerStudio_MS.app), ignorou caffeinate (111) e bash (222/555)
            self.assertEqual(row["ts_pid"], "444")
            self.assertEqual(row["ts_cpu_pct"], "12.5")
            self.assertEqual(row["ws_cpu_pct"], "7.2")
            self.assertEqual(row["cpu_speed_limit_pct"], "100")
            self.assertEqual(row["power_src"], "BAT")
            self.assertEqual(row["amperage_mA"], "-1000")
            self.assertEqual(row["voltage_mV"], "12000")
            self.assertEqual(row["power_W"], "-12.00")

            summary = sum_files[0].read_text(encoding="utf-8")
            self.assertIn("NEW_PERF", summary)
            self.assertIn("NEW_DROP", summary)
            self.assertIn("NEW_WARN", summary)
            self.assertNotIn("OLD_PERF", summary)
            self.assertNotIn("OLD_DROP", summary)
            self.assertNotIn("OLD_WARN", summary)


if __name__ == "__main__":
    unittest.main()
