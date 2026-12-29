"""Testes unitarios para tunerstudio/dashboards/M52_Eco.dash."""

from __future__ import annotations

import pathlib
import re
import unittest
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
DASH_PATH = ROOT / "tunerstudio" / "dashboards" / "M52_Eco.dash"
INI_PATH = ROOT / "dist" / "speeduino_m52_adv.ini"
NS = {"d": "http://www.EFIAnalytics.com/:dsh"}

REQUIRED_CHANNELS = {
    "rpm",
    "lambda",
    "afr",
    "coolant",
    "iat",
    "map",
    "tps",
    "m52ItbLoad",
    "batteryVoltage",
    "egoCorrection",
    "advance",
}


def _ini_output_channels() -> set[str]:
    ini = INI_PATH.read_text(errors="replace")
    m = re.search(r"\[OutputChannels\](.*?)(?:\n\[|\Z)", ini, re.S)
    assert m, "[OutputChannels] nao encontrado no .ini"
    channels: set[str] = set()
    for line in m.group(1).splitlines():
        s = line.strip()
        if not s or s.startswith(";"):
            continue
        if "=" in s:
            channels.add(s.split("=", 1)[0].strip())
    return channels


def _ini_signature() -> str:
    ini = INI_PATH.read_text(errors="replace")
    m = re.search(r'^\s*signature\s*=\s*"([^"]+)"', ini, re.M)
    assert m, "signature nao encontrada no .ini"
    return m.group(1)


class EcoDashTest(unittest.TestCase):
    def test_eco_dash_valid_xml_and_signature(self) -> None:
        assert DASH_PATH.exists(), f"{DASH_PATH} nao encontrado"
        root = ET.parse(DASH_PATH).getroot()
        ver = root.find("d:versionInfo", NS)
        assert ver is not None
        assert ver.attrib["firmwareSignature"] == _ini_signature()
        assert DASH_PATH.stat().st_size < 50_000, "M52_Eco.dash deve permanecer ultraleve"

    def test_eco_dash_no_antialias_no_images_no_analog_gauges(self) -> None:
        root = ET.parse(DASH_PATH).getroot()
        cluster = root.find("d:gaugeCluster", NS)
        assert cluster is not None
        assert cluster.attrib.get("antiAliasing") == "false"
        assert cluster.attrib.get("clusterBackgroundImageFileName", "") == ""

        comps = cluster.findall("d:dashComp", NS)
        assert len(comps) >= len(REQUIRED_CHANNELS)
        for comp in comps:
            assert comp.attrib.get("type") == "Gauge"
            painter = comp.findtext("d:GaugePainter", "", NS)
            style = comp.findtext("d:GaugeStyle", "", NS)
            assert painter == "Basic Readout", f"GaugePainter inesperado: {painter}"
            assert style == "Basic Readout", f"GaugeStyle inesperado: {style}"
            assert comp.findtext("d:AntialiasingOn", "", NS) == "false"
            bg_img = comp.findtext("d:BackgroundImageFileName", "", NS)
            assert bg_img in ("", "null"), f"Imagem de fundo inesperada: {bg_img}"
            needle_img = comp.findtext("d:NeedleImageFileName", "", NS)
            assert needle_img in ("", "null"), f"Imagem de ponteiro inesperada: {needle_img}"

    def test_eco_dash_channels_exist_and_clt_thresholds(self) -> None:
        ini_channels = _ini_output_channels()
        root = ET.parse(DASH_PATH).getroot()
        found: dict[str, ET.Element] = {}
        for comp in root.findall(".//d:dashComp", NS):
            ch = comp.findtext("d:OutputChannel", "", NS)
            assert ch in ini_channels, f"Canal '{ch}' nao existe em [OutputChannels] do .ini"
            found[ch] = comp
        missing = REQUIRED_CHANNELS - set(found)
        assert not missing, f"Canais obrigatorios ausentes: {sorted(missing)}"

        clt = found["coolant"]
        assert float(clt.findtext("d:HighWarning", "0", NS)) == 100.0
        assert float(clt.findtext("d:HighCritical", "0", NS)) == 103.0

    def test_eco_dash_no_overlapping_tiles_and_inside_bounds(self) -> None:
        root = ET.parse(DASH_PATH).getroot()
        rects: list[tuple[str, float, float, float, float]] = []
        for comp in root.findall(".//d:dashComp", NS):
            ch = comp.findtext("d:OutputChannel", "", NS)
            x = float(comp.findtext("d:RelativeX", "0", NS))
            y = float(comp.findtext("d:RelativeY", "0", NS))
            w = float(comp.findtext("d:RelativeWidth", "0", NS))
            h = float(comp.findtext("d:RelativeHeight", "0", NS))
            assert w > 0 and h > 0
            assert 0.0 <= x and x + w <= 1.0 + 1e-6, f"{ch} fora da largura: {x}..{x + w}"
            assert 0.0 <= y and y + h <= 1.0 + 1e-6, f"{ch} fora da altura: {y}..{y + h}"
            rects.append((ch, x, y, x + w, y + h))

        eps = 1e-6
        for i in range(len(rects)):
            c1, x1a, y1a, x1b, y1b = rects[i]
            for j in range(i + 1, len(rects)):
                c2, x2a, y2a, x2b, y2b = rects[j]
                overlap_x = min(x1b, x2b) - max(x1a, x2a)
                overlap_y = min(y1b, y2b) - max(y1a, y2a)
                assert not (overlap_x > eps and overlap_y > eps), (
                    f"Sobreposicao entre {c1} e {c2}"
                )


if __name__ == "__main__":
    unittest.main()
