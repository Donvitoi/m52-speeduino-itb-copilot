"""Builds and runs the TunerStudio plugin's own tests. Skips without a JDK; the host test also needs TunerStudioPluginAPI.jar (TS_API_JAR)."""

import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "tunerstudio/plugin"
JAR = ROOT / "tunerstudio/M52-CoPilot.jar"
JAVAC = shutil.which("javac") or next((p for p in ("/usr/local/buildtools/java/jdk/bin/javac",) if Path(p).exists()), None)
API = os.environ.get("TS_API_JAR")
NEEDS_API = {"TsEcu", "CoPilotPlugin", "Cockpit", "Report"}


def run(*cmd) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")}
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=300, env=env)
    if p.returncode:
        raise AssertionError(p.stdout[-6000:] + p.stderr[-3000:])
    return p.stdout


class PluginTest(unittest.TestCase):
    @unittest.skipUnless(JAVAC, "sem JDK")
    def test_engine(self):
        with tempfile.TemporaryDirectory() as out:
            files = [p for p in (PLUGIN / "src").rglob("*.java") if p.stem not in NEEDS_API] + [PLUGIN / "test/m52copilot/EngineTest.java"]
            run(JAVAC, "--release", "8", "-encoding", "UTF-8", "-Xlint:-options", "-d", out, *files)
            self.assertIn(" 0 falhas", run(Path(JAVAC).with_name("java"), "-cp", out, "m52copilot.EngineTest"))

    @unittest.skipUnless(JAVAC and API, "sem TS_API_JAR")
    def test_inside_stand_in_host(self):
        with tempfile.TemporaryDirectory() as out:
            run(JAVAC, "--release", "8", "-encoding", "UTF-8", "-Xlint:-options", "-cp", API, "-d", out, *PLUGIN.rglob("*.java"))
            text = run(Path(JAVAC).with_name("java"), "-Djava.awt.headless=true", "-cp", f"{API}{os.pathsep}{out}", "m52copilot.HostTest")
            self.assertIn(" 0 falhas", text)

    def test_shipped_jar(self):
        with zipfile.ZipFile(JAR) as z:
            names = z.namelist()
            self.assertIn("ApplicationPlugin: m52copilot.CoPilotPlugin", z.read("META-INF/MANIFEST.MF").decode())
            self.assertFalse([n for n in names if "efiAnalytics" in n or "Test" in n])
            self.assertEqual({p.stem for p in (PLUGIN / "src").rglob("*.java")}, {Path(n).stem for n in names if n.endswith(".class") and "$" not in n})
            self.assertEqual(z.read("m52copilot/CoPilotPlugin.class")[6:8], (52).to_bytes(2, "big"), "Java 8")


if __name__ == "__main__":
    unittest.main()
