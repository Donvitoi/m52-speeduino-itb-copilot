#!/usr/bin/env python3
"""Unit tests for docs/mapas/ generated docs, region tiling, constants, links, and SVGs."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "build_map_docs.py"
JSON_PATH = ROOT / "docs" / "mapas" / "mapas.json"
MSQ_PATH = ROOT / "dist" / "M52_StageB_ITB_Blended.msq"
DOCS_DIR = ROOT / "docs" / "mapas"
SVG_DIR = ROOT / "docs" / "img" / "mapas"

sys.path.insert(0, str(ROOT / "scripts"))
import build_map_docs as bmd  # noqa: E402


class TestMapDocs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = json.loads(JSON_PATH.read_text(encoding="utf-8"))
        cls.constants = bmd.parse_msq(MSQ_PATH)

    def test_build_check_passes(self) -> None:
        res = subprocess.run(
            [sys.executable, str(SCRIPT), "--check"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, msg=f"stdout={res.stdout}\nstderr={res.stderr}")

    def test_every_table_cell_covered_exactly_once(self) -> None:
        for key, cfg in self.data["mapas"].items():
            xs = bmd.parse_vec(self.constants, cfg["eixo_x"])
            ys = bmd.parse_vec(self.constants, cfg["eixo_y"])
            grid, errs = bmd.assign_regions(xs, ys, cfg["regioes"])
            self.assertEqual(errs, [], msg=f"{key}: {errs}")
            for iy, row in enumerate(grid):
                for ix, val in enumerate(row):
                    self.assertGreaterEqual(val, 0, msg=f"{key} missing cell ({iy},{ix})")

    def test_all_referenced_constants_exist(self) -> None:
        for key, cfg in self.data["mapas"].items():
            for field in ("constante", "eixo_x", "eixo_y"):
                self.assertIn(cfg[field], self.constants, msg=f"{key}.{field}={cfg[field]}")
        for key, cfg in self.data["secoes"].items():
            for cname in cfg["constantes"]:
                self.assertIn(cname, self.constants, msg=f"{key}: missing constant {cname}")

    def test_ignition_safety_ceiling_in_msq(self) -> None:
        cfg = self.data["mapas"]["ignicao"]
        ys = bmd.parse_vec(self.constants, cfg["eixo_y"])
        mat = bmd.parse_mat(self.constants, cfg["constante"])
        for iy, y in enumerate(ys):
            if y >= 70.0:
                for val in mat[iy]:
                    self.assertLessEqual(val, 28.0, msg=f"advTable1 > 28 at {y} kPa: {val}")

    def test_all_svgs_parse_as_xml_with_background(self) -> None:
        svgs = sorted(SVG_DIR.glob("*.svg"))
        self.assertEqual(len(svgs), 9)
        for p in svgs:
            root = ET.fromstring(p.read_text(encoding="utf-8"))
            self.assertTrue(root.tag.endswith("svg"), msg=str(p))
            rects = [el for el in root if el.tag.endswith("rect")]
            self.assertTrue(rects and rects[0].attrib.get("fill") == "#ffffff", msg=f"Missing bg rect in {p}")

    def test_all_markdown_links_resolve(self) -> None:
        md_files = sorted(DOCS_DIR.glob("*.md"))
        self.assertEqual(len(md_files), 10)
        link_re = re.compile(r"!?\[[^\]]*\]\(([^)#]+)(?:#[^)]*)?\)")
        for md in md_files:
            text = md.read_text(encoding="utf-8")
            for target in link_re.findall(text):
                if target.startswith(("http://", "https://", "mailto:")):
                    continue
                resolved = (md.parent / target).resolve()
                self.assertTrue(resolved.exists(), msg=f"Broken link in {md.name}: {target} -> {resolved}")

    def test_region_required_fields_present(self) -> None:
        req = {
            "id", "num", "nome", "eixos", "objetivo", "o_que_sente_no_carro",
            "por_que", "se_aumentar", "se_diminuir", "limite_seguro",
            "como_medir", "depende_de", "evidencia", "confianca", "status",
        }
        for group in ("mapas", "secoes"):
            for key, cfg in self.data[group].items():
                for reg in cfg["regioes"]:
                    missing = req - set(reg.keys())
                    self.assertEqual(missing, set(), msg=f"{key}/{reg.get('id')} missing {missing}")
                    self.assertIn(reg["confianca"], ("alta", "média", "baixa"))

    def test_no_dangerous_baro_flat_advice(self) -> None:
        raw_json = JSON_PATH.read_text(encoding="utf-8").lower()
        self.assertNotIn("100% plano", raw_json)
        for md in sorted(DOCS_DIR.glob("*.md")):
            self.assertNotIn("100% plano", md.read_text(encoding="utf-8").lower(), msg=md.name)

    def test_svg_badges_do_not_overlap_cell_values(self) -> None:
        ns = "{http://www.w3.org/2000/svg}"
        for p in sorted(SVG_DIR.glob("*.svg")):
            root = ET.fromstring(p.read_text(encoding="utf-8"))
            badges = {}
            for c in root.iter(f"{ns}circle"):
                if c.attrib.get("class") == "region-badge":
                    key = (c.attrib["data-r"], c.attrib["data-c"])
                    badges[key] = (float(c.attrib["cx"]), float(c.attrib["r"]))
            for t in root.iter(f"{ns}text"):
                if t.attrib.get("class") != "cell-val":
                    continue
                key = (t.attrib["data-r"], t.attrib["data-c"])
                if key not in badges:
                    continue
                bx, br = badges[key]
                badge_right = bx + br
                txt = (t.text or "").strip()
                fs = float(t.attrib.get("font-size", "10.5"))
                est_w = len(txt) * fs * 0.62
                tx = float(t.attrib["x"])
                anchor = t.attrib.get("text-anchor", "start")
                text_left = tx - est_w if anchor == "end" else tx - est_w / 2.0
                self.assertGreater(
                    text_left,
                    badge_right + 1.0,
                    msg=f"{p.name} badge/text overlap at {key}: badge_right={badge_right:.1f} text_left={text_left:.1f} ({txt})",
                )


if __name__ == "__main__":
    unittest.main()
