"""Testes unitarios para scripts/build_release_kit.py (stdlib only)."""

from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "build_release_kit.py"
PREV_TAG = "v4.3.0-m52-fw-v3.1-stageb-v3"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_builder(root: Path, tag: str, out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), "--tag", tag, "--out", str(out)],
        capture_output=True,
        text=True,
    )


def _has_tag(tag: str) -> bool:
    res = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", f"refs/tags/{tag}"],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


class BuildReleaseKitTest(unittest.TestCase):
    def test_builds_expected_assets_zip_layout_sums_and_modes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m52_kit_test_") as tmp:
            out = Path(tmp) / "out"
            res = _run_builder(ROOT, "v4.4.1", out)
            self.assertEqual(res.returncode, 0, msg=res.stderr)

            expected_assets = {
                "M52-Kit.zip",
                "M52-CoPilot.jar",
                "speeduino_m52_202501.7_pazi88.hex",
                "speeduino_m52_adv.ini",
                "M52_StageB_ITB_Blended.msq",
                "M52_StageA_ReadyToRun.msq",
                "M52_Eco.dash",
                "SHA256SUMS.txt",
            }
            actual_assets = {p.name for p in out.iterdir() if p.is_file()}
            self.assertEqual(actual_assets, expected_assets)

            # Verify SHA256SUMS.txt covers every flat asset except itself.
            sums_lines = [
                line for line in (out / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            parsed = {}
            for line in sums_lines:
                digest, name = line.split("  ", 1)
                self.assertNotIn("/", name)
                parsed[name] = digest

            self.assertEqual(set(parsed.keys()), expected_assets - {"SHA256SUMS.txt"})
            for name, digest in parsed.items():
                self.assertEqual(_sha256(out / name), digest, msg=f"mismatch for {name}")

            # Verify M52-Kit.zip single root folder, key contents, and executable bits.
            with zipfile.ZipFile(out / "M52-Kit.zip", "r") as zf:
                names = zf.namelist()
                top_dirs = {n.split("/", 1)[0] for n in names}
                self.assertEqual(top_dirs, {"M52-Kit-v4.4.1"})

                for required in (
                    "M52-Kit-v4.4.1/LEIA-ME.txt",
                    "M52-Kit-v4.4.1/1-Plugin/M52-CoPilot.jar",
                    "M52-Kit-v4.4.1/2-Definicao-INI/speeduino_m52_adv.ini",
                    "M52-Kit-v4.4.1/3-Mapas/M52_StageB_ITB_Blended.msq",
                    "M52-Kit-v4.4.1/3-Mapas/M52_StageA_ReadyToRun.msq",
                    "M52-Kit-v4.4.1/4-Firmware/speeduino_m52_202501.7_pazi88.hex",
                    "M52-Kit-v4.4.1/5-Dashboard/M52_Eco.dash",
                ):
                    self.assertIn(required, names)

                readme = zf.read("M52-Kit-v4.4.1/LEIA-ME.txt").decode("utf-8")
                self.assertIn("M52v3.1-LTPS-AVR", readme)

                commands = [
                    info for info in zf.infolist()
                    if info.filename.startswith("M52-Kit-v4.4.1/6-Ferramentas-Mac/")
                    and info.filename.endswith(".command")
                ]
                self.assertGreaterEqual(len(commands), 1)
                for info in commands:
                    self.assertEqual(info.create_system, 3)
                    unix_mode = info.external_attr >> 16
                    self.assertEqual(
                        unix_mode & 0o111,
                        0o111,
                        msg=f"missing exec bit on {info.filename}",
                    )

    def test_rejects_tampered_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m52_kit_tamper_") as tmp:
            fake_root = Path(tmp) / "repo"
            out = Path(tmp) / "out"
            manifest_src = ROOT / "dist" / "RELEASE_SHA256.txt"
            (fake_root / "dist").mkdir(parents=True)
            shutil.copyfile(manifest_src, fake_root / "dist" / "RELEASE_SHA256.txt")

            for line in manifest_src.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                _, rel = line.split(None, 1)
                src = ROOT / rel
                dst = fake_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)

            # Flip 1 byte in dist/speeduino_m52_adv.ini
            target = fake_root / "dist" / "speeduino_m52_adv.ini"
            data = bytearray(target.read_bytes())
            data[0] ^= 0x01
            target.write_bytes(bytes(data))

            res = _run_builder(fake_root, "v4.4.1", out)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("divergente", res.stderr.lower())

    def test_deterministic_rebuilds(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m52_kit_det_") as tmp:
            out1 = Path(tmp) / "out1"
            out2 = Path(tmp) / "out2"
            res1 = _run_builder(ROOT, "v4.4.1", out1)
            res2 = _run_builder(ROOT, "v4.4.1", out2)
            self.assertEqual(res1.returncode, 0, msg=res1.stderr)
            self.assertEqual(res2.returncode, 0, msg=res2.stderr)

            self.assertEqual(
                (out1 / "M52-Kit.zip").read_bytes(),
                (out2 / "M52-Kit.zip").read_bytes(),
            )
            self.assertEqual(
                (out1 / "SHA256SUMS.txt").read_bytes(),
                (out2 / "SHA256SUMS.txt").read_bytes(),
            )

    @unittest.skipUnless(_has_tag(PREV_TAG), f"tag {PREV_TAG} ausente neste repositorio")
    def test_builds_cleanly_from_v430_archive(self) -> None:
        with tempfile.TemporaryDirectory(prefix="m52_kit_v430_") as tmp:
            prev_root = Path(tmp) / "prev"
            prev_root.mkdir()
            out = Path(tmp) / "out"

            archive = subprocess.run(
                ["git", "-C", str(ROOT), "archive", "--format=tar", PREV_TAG],
                capture_output=True,
                check=True,
            )
            with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tf:
                tf.extractall(prev_root)

            res = _run_builder(prev_root, PREV_TAG, out)
            self.assertEqual(res.returncode, 0, msg=res.stderr)

            # v4.3.0 has no M52_Eco.dash
            self.assertFalse((out / "M52_Eco.dash").exists())
            self.assertTrue((out / "M52-Kit.zip").is_file())
            self.assertTrue((out / "SHA256SUMS.txt").is_file())
            with zipfile.ZipFile(out / "M52-Kit.zip", "r") as zf:
                names = zf.namelist()
                self.assertEqual({n.split("/", 1)[0] for n in names}, {f"M52-Kit-{PREV_TAG}"})
                self.assertIn(f"M52-Kit-{PREV_TAG}/LEIA-ME.txt", names)


if __name__ == "__main__":
    unittest.main()
