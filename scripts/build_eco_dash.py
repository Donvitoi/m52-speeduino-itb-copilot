#!/usr/bin/env python3
"""Gera o dashboard ultraleve tunerstudio/dashboards/M52_Eco.dash.

Baseado exatamente no esquema XML de 'Basic Readout' de
speeduino-m52-adv/reference/Calculations.dash, usando apenas leituras digitais
com anti-aliasing desligado no cluster e em todos os componentes, sem imagens
de fundo e sem ponteiros analogicos.

Nota: o arquivo gerado NAO foi aberto dentro do TunerStudio neste ambiente;
valide visualmente ao carregar no Mac (Menu: botao direito no dash ->
Designer Mode -> Load / Save -> Load Dashboard).
"""

from __future__ import annotations

import pathlib
import sys
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "tunerstudio" / "dashboards" / "M52_Eco.dash"
NS = "http://www.EFIAnalytics.com/:dsh"
FIRMWARE_SIGNATURE = "speeduino 202501"


def argb(a: int, r: int, g: int, b: int) -> tuple[dict[str, str], str]:
    val = (a << 24) | (r << 16) | (g << 8) | b
    if val >= 0x80000000:
        val -= 0x100000000
    attrs = {
        "alpha": str(a),
        "blue": str(b),
        "green": str(g),
        "red": str(r),
        "type": "Color",
    }
    return attrs, str(val)


BG_CLUSTER = argb(255, 10, 11, 14)[1]       # #0A0B0E
COLOR_TILE_BG = argb(255, 20, 23, 29)      # #14171D
COLOR_TEXT = argb(255, 242, 244, 248)      # #F2F4F8
COLOR_TRIM = argb(255, 43, 50, 62)         # #2B323E
COLOR_WARN = argb(255, 255, 159, 28)       # #FF9F1C
COLOR_CRIT = argb(255, 255, 59, 48)        # #FF3B30
COLOR_TRANSPARENT = argb(0, 0, 0, 0)


# (channel, title, units, digits, min_v, max_v, low_crit, low_warn, high_warn, high_crit, x, y, w, h, font_adj)
READOUTS = [
    # Linha 1 (3 leitores principais maiores)
    ("rpm", "RPM", "rpm", 0, 0.0, 7500.0, 0.0, 0.0, 6600.0, 6800.0, 0.02, 0.04, 0.306, 0.28, 3),
    ("lambda", "Lambda", "λ", 3, 0.5, 1.5, 0.72, 0.78, 1.06, 1.12, 0.347, 0.04, 0.306, 0.28, 3),
    ("afr", "AFR", "AFR", 2, 7.0, 22.0, 10.6, 11.5, 15.6, 16.5, 0.674, 0.04, 0.306, 0.28, 3),
    # Linha 2 (temperaturas e carga)
    ("coolant", "CLT", "°C", 0, -20.0, 120.0, -40.0, -40.0, 100.0, 103.0, 0.02, 0.36, 0.225, 0.28, 2),
    ("iat", "IAT", "°C", 0, -20.0, 100.0, -40.0, -40.0, 65.0, 80.0, 0.265, 0.36, 0.225, 0.28, 2),
    ("map", "MAP", "kPa", 0, 0.0, 115.0, 0.0, 0.0, 98.0, 105.0, 0.510, 0.36, 0.225, 0.28, 2),
    ("tps", "TPS", "%", 1, 0.0, 100.0, -1.0, -1.0, 101.0, 101.0, 0.755, 0.36, 0.225, 0.28, 2),
    # Linha 3 (ITB, eletrica, EGO e ignicao)
    ("m52ItbLoad", "ITB Load", "%", 0, 0.0, 100.0, -1.0, -1.0, 101.0, 101.0, 0.02, 0.68, 0.225, 0.28, 2),
    ("batteryVoltage", "Bateria", "V", 1, 8.0, 18.0, 11.5, 12.2, 14.8, 15.5, 0.265, 0.68, 0.225, 0.28, 2),
    ("egoCorrection", "EGO Corr", "%", 0, 50.0, 150.0, 85.0, 90.0, 110.0, 115.0, 0.510, 0.68, 0.225, 0.28, 2),
    ("advance", "Avanço", "°", 0, -10.0, 50.0, -5.0, 0.0, 42.0, 48.0, 0.755, 0.68, 0.225, 0.28, 2),
]


def add_typed(parent: ET.Element, tag: str, typ: str, text: str) -> ET.Element:
    el = ET.SubElement(parent, tag, {"type": typ})
    el.text = text
    return el


def add_color(parent: ET.Element, tag: str, color: tuple[dict[str, str], str]) -> ET.Element:
    attrs, val = color
    el = ET.SubElement(parent, tag, attrs)
    el.text = val
    return el


def build_dash() -> ET.Element:
    dsh = ET.Element("dsh", {"xmlns": NS})
    ET.SubElement(
        dsh,
        "bibliography",
        {
            "author": "M52 Co-Pilot (scripts/build_eco_dash.py)",
            "company": "m52-speeduino-itb-copilot",
            "writeDate": "2026-12-29",
        },
    )
    ET.SubElement(
        dsh,
        "versionInfo",
        {
            "fileFormat": "3.0",
            "firmwareSignature": FIRMWARE_SIGNATURE,
        },
    )
    cluster = ET.SubElement(
        dsh,
        "gaugeCluster",
        {
            "antiAliasing": "false",
            "backgroundDitherColor": BG_CLUSTER,
            "clusterBackgroundColor": BG_CLUSTER,
            "clusterBackgroundImageFileName": "",
            "clusterBackgroundImageStyle": "Center",
            "forceAspect": "false",
            "forceAspectHeight": "9.0",
            "forceAspectWidth": "16.0",
        },
    )

    for (
        channel,
        title,
        units,
        digits,
        min_v,
        max_v,
        low_crit,
        low_warn,
        high_warn,
        high_crit,
        x,
        y,
        w,
        h,
        font_adj,
    ) in READOUTS:
        comp = ET.SubElement(cluster, "dashComp", {"type": "Gauge"})
        add_typed(comp, "Value", "double", "0.0")
        add_typed(comp, "Units", "String", units)
        add_typed(comp, "Dirty", "boolean", "false")
        add_typed(comp, "RunDemo", "boolean", "false")
        add_typed(comp, "Max", "double", f"{max_v}")
        add_typed(comp, "MaxVP", "ValueProvider", f"{max_v}")
        add_typed(comp, "Min", "double", f"{min_v}")
        add_typed(comp, "MinVP", "ValueProvider", f"{min_v}")
        add_typed(comp, "GroupId", "int", "0")
        add_typed(comp, "MustPaint", "boolean", "false")
        add_color(comp, "BackColor", COLOR_TILE_BG)
        add_typed(comp, "BackgroundImageFileName", "String", "null")
        add_typed(comp, "BorderWidth", "int", "1")
        add_color(comp, "CriticalColor", COLOR_CRIT)
        add_typed(comp, "DefaultMax", "double", f"{max_v}")
        add_typed(comp, "DefaultMin", "double", f"{min_v}")
        add_typed(comp, "DisplayValue", "String", "0")
        add_typed(comp, "FaceAngle", "int", "360")
        add_color(comp, "FontColor", COLOR_TEXT)
        add_typed(comp, "FontSizeAdjustment", "int", str(font_adj))
        add_typed(comp, "GaugePainter", "GaugePainter", "Basic Readout")
        add_typed(comp, "GaugeStyle", "String", "Basic Readout")
        add_typed(comp, "HighCritical", "double", f"{high_crit}")
        add_typed(comp, "HighCriticalVP", "ValueProvider", f"{high_crit}")
        add_typed(comp, "HighWarning", "double", f"{high_warn}")
        add_typed(comp, "HighWarningVP", "ValueProvider", f"{high_warn}")
        add_typed(comp, "HistoricalPeakValue", "double", "0.0")
        add_typed(comp, "HistoryDelay", "int", "0")
        add_typed(comp, "LabelDigits", "int", str(digits))
        add_typed(comp, "LowCritical", "double", f"{low_crit}")
        add_typed(comp, "LowCriticalVP", "ValueProvider", f"{low_crit}")
        add_typed(comp, "LowWarning", "double", f"{low_warn}")
        add_typed(comp, "LowWarningVP", "ValueProvider", f"{low_warn}")
        add_typed(comp, "MajorTicks", "double", "-1.0")
        add_typed(comp, "MinorTicks", "double", "-1.0")
        add_color(comp, "NeedleColor", COLOR_TRANSPARENT)
        add_typed(comp, "NeedleImageFileName", "String", "null")
        add_typed(comp, "NeedleSmoothing", "int", "1")
        add_typed(comp, "RelativeBorderWidth2", "double", "0.005")
        add_typed(comp, "ShortestSize", "int", "80")
        add_typed(comp, "SmoothedValue", "double", "0.0")
        add_typed(comp, "StartAngle", "int", "0")
        add_typed(comp, "SweepAngle", "int", "300")
        add_typed(comp, "SweepBeginDegree", "int", "300")
        add_color(comp, "TrimColor", COLOR_TRIM)
        add_typed(comp, "ValueDigits", "int", str(digits))
        add_typed(comp, "ValueDigitsVP", "ValueProvider", f"{float(digits)}")
        add_color(comp, "WarnColor", COLOR_WARN)
        add_typed(comp, "CounterClockwise", "boolean", "false")
        add_typed(comp, "DisplayValueAt180", "boolean", "false")
        add_typed(comp, "PegLimits", "boolean", "true")
        add_typed(comp, "ShapeLockedToAspect", "boolean", "false")
        add_typed(comp, "ShowHistory", "boolean", "false")
        add_typed(comp, "GoingDead", "boolean", "false")
        add_typed(comp, "Title", "String", title)
        add_typed(comp, "OutputChannel", "String", channel)
        ET.SubElement(comp, "LongClickAction", {"type": "String"})
        ET.SubElement(comp, "ShortClickAction", {"type": "String"})
        ET.SubElement(comp, "Id", {"type": "String"})
        ET.SubElement(comp, "EcuConfigurationName", {"type": "String"})
        add_typed(comp, "RelativeHeight", "double", f"{h:.6f}")
        add_typed(comp, "RelativeWidth", "double", f"{w:.6f}")
        add_typed(comp, "RelativeX", "double", f"{x:.6f}")
        add_typed(comp, "RelativeY", "double", f"{y:.6f}")
        add_typed(comp, "AntialiasingOn", "boolean", "false")
        add_typed(comp, "InvalidState", "boolean", "false")
        add_typed(comp, "ItalicFont", "boolean", "false")
        ET.SubElement(comp, "FontFamily", {"type": "String"})

    return dsh


def main() -> int:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    root = build_dash()
    ET.indent(root, space="    ")
    xml_bytes = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        + ET.tostring(root, encoding="utf-8", xml_declaration=False)
        + b"\n"
    )
    OUT_PATH.write_bytes(xml_bytes)
    print(f"Gerado: {OUT_PATH} ({len(xml_bytes)} bytes, {len(READOUTS)} Basic Readouts)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
