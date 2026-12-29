#!/usr/bin/env python3
"""Generate concise, grounded per-map documentation and SVGs from an MSQ + mapas.json.

Stdlib only. All numeric table/parameter values shown in Markdown and SVGs are read
directly from the target .msq file (never duplicated inside mapas.json).

Usage:
    python3 scripts/build_map_docs.py
    python3 scripts/build_map_docs.py --msq path/to/CurrentTune.msq
    python3 scripts/build_map_docs.py --check
"""

from __future__ import annotations

import argparse
import html
import json
import math
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_MSQ = ROOT / "dist" / "M52_StageB_ITB_Blended.msq"
DEFAULT_JSON = ROOT / "docs" / "mapas" / "mapas.json"
DEFAULT_DOCS_DIR = ROOT / "docs" / "mapas"
DEFAULT_SVG_DIR = ROOT / "docs" / "img" / "mapas"

# Explicit light-mode canvas & palette for readability on both light and dark GitHub themes
BG = "#ffffff"
PANEL = "#f8fafc"
BORDER = "#cbd5e1"
TEXT = "#0f172a"
MUTED = "#475569"
GRID = "#e2e8f0"

REGION_COLORS = [
    "#1d4ed8",  # 1 blue
    "#0f766e",  # 2 teal
    "#7c3aed",  # 3 violet
    "#047857",  # 4 emerald
    "#0369a1",  # 5 sky
    "#b45309",  # 6 amber
    "#be123c",  # 7 rose
    "#4f46e5",  # 8 indigo
    "#c2410c",  # 9 orange
    "#991b1b",  # 10 red
]


def parse_msq(path: pathlib.Path) -> Dict[str, str]:
    text = path.read_text(encoding="latin-1")
    constants: Dict[str, str] = {}
    for m in re.finditer(r'<constant[^>]*name="([^"]+)"[^>]*>(.*?)</constant>', text, re.S):
        constants[m.group(1)] = m.group(2).strip()
    return constants


def parse_msq_meta(path: pathlib.Path) -> Dict[str, str]:
    text = path.read_text(encoding="latin-1")
    meta: Dict[str, str] = {}
    m_bib = re.search(r'<bibliography[^>]*writeDate="([^"]*)"', text)
    if m_bib:
        meta["writeDate"] = m_bib.group(1)
    m_fw = re.search(r'<versionInfo[^>]*firmwareInfo="([^"]*)"', text)
    if m_fw:
        meta["firmwareInfo"] = m_fw.group(1).replace("+", " ")
    return meta


def parse_vec(constants: Dict[str, str], name: str) -> List[float]:
    raw = constants[name].strip().strip('"')
    return [float(x) for x in raw.split()]


def parse_scalar_str(constants: Dict[str, str], name: str) -> str:
    raw = constants[name].strip().strip('"')
    return " ".join(raw.split())


def parse_mat(constants: Dict[str, str], name: str) -> List[List[float]]:
    raw = constants[name].strip()
    return [[float(x) for x in line.split()] for line in raw.splitlines() if line.strip()]


def fmt_num(v: float, unidade: str = "") -> str:
    if unidade == "λ":
        return f"{v:.2f}"
    if abs(v - round(v)) < 1e-6:
        return str(int(round(v)))
    return f"{v:.2f}".rstrip("0").rstrip(".")


def fmt_val_range(vals: Sequence[float], unidade: str) -> str:
    lo, hi = min(vals), max(vals)
    if abs(hi - lo) < 1e-9:
        return f"{fmt_num(lo, unidade)}{unidade}"
    return f"{fmt_num(lo, unidade)}–{fmt_num(hi, unidade)}{unidade}"


def assign_regions(
    xs: Sequence[float],
    ys: Sequence[float],
    regioes: Sequence[Dict[str, Any]],
) -> Tuple[List[List[int]], List[str]]:
    ny, nx = len(ys), len(xs)
    grid = [[-1 for _ in range(nx)] for _ in range(ny)]
    errors: List[str] = []
    for r_idx, reg in enumerate(regioes):
        for box in reg["eixos"]:
            lo_y, hi_y = box["load"]
            lo_x, hi_x = box["rpm"]
            for iy, y in enumerate(ys):
                for ix, x in enumerate(xs):
                    if lo_y <= y <= hi_y and lo_x <= x <= hi_x:
                        if grid[iy][ix] != -1:
                            errors.append(
                                f"Sobreposição em ({y:g}, {x:g}): "
                                f"região {regioes[grid[iy][ix]]['num']} e {reg['num']}"
                            )
                        grid[iy][ix] = r_idx
    for iy, y in enumerate(ys):
        for ix, x in enumerate(xs):
            if grid[iy][ix] == -1:
                errors.append(f"Célula sem região: ({y:g}, {x:g})")
    return grid, errors


def lerp_color(c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float) -> str:
    t = max(0.0, min(1.0, t))
    r = int(round(c1[0] + (c2[0] - c1[0]) * t))
    g = int(round(c1[1] + (c2[1] - c1[1]) * t))
    b = int(round(c1[2] + (c2[2] - c1[2]) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


def cell_fill(map_key: str, val: float, vmin: float, vmax: float) -> Tuple[str, str]:
    span = max(1e-9, vmax - vmin)
    t = (val - vmin) / span
    if map_key == "vanos":
        return ("#10b981", "#ffffff") if val >= 100 else ("#e2e8f0", "#334155")
    if map_key == "lambda":
        fill = lerp_color((191, 219, 254), (220, 252, 231), t)
        return fill, "#0f172a"
    if map_key == "ignicao":
        if t < 0.5:
            fill = lerp_color((219, 234, 254), (254, 243, 199), t * 2.0)
        else:
            fill = lerp_color((254, 243, 199), (253, 186, 116), (t - 0.5) * 2.0)
        return fill, "#0f172a"
    if t < 0.5:
        fill = lerp_color((241, 245, 249), (186, 230, 253), t * 2.0)
    else:
        fill = lerp_color((186, 230, 253), (253, 224, 155), (t - 0.5) * 2.0)
    return fill, "#0f172a"


def svg_wrap(w: int, h: int, body: str, title: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
        f'viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(title)}">\n'
        f'<rect width="{w}" height="{h}" rx="10" fill="{BG}" stroke="{BORDER}" stroke-width="1"/>\n'
        f'<style>'
        f'text{{font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;}}'
        f'</style>\n'
        f'{body}\n'
        f'</svg>\n'
    )


def render_heatmap_svg(
    map_key: str,
    cfg: Dict[str, Any],
    xs: Sequence[float],
    ys: Sequence[float],
    mat: Sequence[Sequence[float]],
    grid: Sequence[Sequence[int]],
) -> str:
    nx, ny = len(xs), len(ys)
    # Generous cell width so region badges in the top-left corner never touch digits
    cw = 58 if nx > 8 else 84
    ch = 28 if ny > 8 else 36
    pad_l, pad_t, pad_r = 78, 66, 24
    legend_cols = 2
    n_reg = len(cfg["regioes"])
    legend_rows = math.ceil(n_reg / legend_cols)
    legend_h = 26 + legend_rows * 24 + 14
    pad_b = 46 + legend_h

    w = pad_l + nx * cw + pad_r
    h = pad_t + ny * ch + pad_b

    flat = [v for row in mat for v in row]
    vmin, vmax = min(flat), max(flat)
    parts: List[str] = []

    # Pre-compute which cell holds each region badge so we can shift its value text right
    badge_cells: Dict[Tuple[int, int], int] = {}
    for r_idx in range(n_reg):
        cells = [
            (ny - 1 - iy, ix)
            for iy in range(ny)
            for ix in range(nx)
            if grid[iy][ix] == r_idx
        ]
        if cells:
            badge_cells[min(cells)] = r_idx

    parts.append(
        f'<text x="{pad_l}" y="28" font-size="16" font-weight="700" fill="{TEXT}">'
        f'{html.escape(cfg["titulo"])}</text>'
    )
    parts.append(
        f'<text x="{pad_l}" y="47" font-size="11.5" fill="{MUTED}">'
        f'Eixo X: {html.escape(cfg["label_x"])} · Eixo Y: {html.escape(cfg["label_y"])} · '
        f'Contornos numerados = regiões do documento</text>'
    )

    for disp_r in range(ny):
        iy = ny - 1 - disp_r
        y0 = pad_t + disp_r * ch
        parts.append(
            f'<text x="{pad_l - 8}" y="{y0 + ch / 2 + 4:.1f}" text-anchor="end" '
            f'font-size="11" font-weight="600" fill="{MUTED}">{fmt_num(ys[iy])}</text>'
        )
        for ix in range(nx):
            x0 = pad_l + ix * cw
            val = mat[iy][ix]
            fill, ink = cell_fill(map_key, val, vmin, vmax)
            parts.append(
                f'<rect x="{x0}" y="{y0}" width="{cw}" height="{ch}" '
                f'fill="{fill}" stroke="#cbd5e1" stroke-width="0.6"/>'
            )
            # If this cell has a region badge on its left edge, anchor the number on the right
            if (disp_r, ix) in badge_cells:
                tx = x0 + cw - 5
                anchor = "end"
            else:
                tx = x0 + cw / 2
                anchor = "middle"
            parts.append(
                f'<text class="cell-val" data-r="{disp_r}" data-c="{ix}" x="{tx:.1f}" '
                f'y="{y0 + ch / 2 + 4:.1f}" text-anchor="{anchor}" '
                f'font-size="{10.5 if nx > 8 else 12}" font-weight="600" fill="{ink}">'
                f'{fmt_num(val, cfg["unidade"])}</text>'
            )

    y_bot = pad_t + ny * ch
    for ix, x in enumerate(xs):
        x0 = pad_l + ix * cw
        parts.append(
            f'<text x="{x0 + cw / 2:.1f}" y="{y_bot + 16}" text-anchor="middle" '
            f'font-size="10.5" font-weight="600" fill="{MUTED}">{fmt_num(x)}</text>'
        )
    parts.append(
        f'<text x="{pad_l + nx * cw / 2:.1f}" y="{y_bot + 34}" text-anchor="middle" '
        f'font-size="11" font-weight="600" fill="{TEXT}">{html.escape(cfg["label_x"])}</text>'
    )
    parts.append(
        f'<text x="20" y="{pad_t + ny * ch / 2:.1f}" text-anchor="middle" '
        f'font-size="11" font-weight="600" fill="{TEXT}" '
        f'transform="rotate(-90 20 {pad_t + ny * ch / 2:.1f})">{html.escape(cfg["label_y"])}</text>'
    )

    # Region boundaries & badge numbers
    for r_idx, reg in enumerate(cfg["regioes"]):
        color = REGION_COLORS[r_idx % len(REGION_COLORS)]
        edge_lines: List[str] = []
        for disp_r in range(ny):
            iy = ny - 1 - disp_r
            y0 = pad_t + disp_r * ch
            for ix in range(nx):
                if grid[iy][ix] != r_idx:
                    continue
                x0 = pad_l + ix * cw
                if disp_r == 0 or grid[iy + 1][ix] != r_idx:
                    edge_lines.append(f"M{x0},{y0}L{x0 + cw},{y0}")
                if disp_r == ny - 1 or grid[iy - 1][ix] != r_idx:
                    edge_lines.append(f"M{x0},{y0 + ch}L{x0 + cw},{y0 + ch}")
                if ix == 0 or grid[iy][ix - 1] != r_idx:
                    edge_lines.append(f"M{x0},{y0}L{x0},{y0 + ch}")
                if ix == nx - 1 or grid[iy][ix + 1] != r_idx:
                    edge_lines.append(f"M{x0 + cw},{y0}L{x0 + cw},{y0 + ch}")
        if edge_lines:
            parts.append(
                f'<path d="{"".join(edge_lines)}" fill="none" stroke="{color}" '
                f'stroke-width="2.4" stroke-linecap="square"/>'
            )

    for (top_dr, left_ix), r_idx in sorted(badge_cells.items()):
        reg = cfg["regioes"][r_idx]
        color = REGION_COLORS[r_idx % len(REGION_COLORS)]
        bx = pad_l + left_ix * cw + 10
        by = pad_t + top_dr * ch + ch / 2
        parts.append(
            f'<circle class="region-badge" data-r="{top_dr}" data-c="{left_ix}" '
            f'cx="{bx:.1f}" cy="{by:.1f}" r="7.5" fill="{color}" stroke="#ffffff" stroke-width="1.2"/>'
        )
        parts.append(
            f'<text x="{bx:.1f}" y="{by + 3.0:.1f}" text-anchor="middle" '
            f'font-size="8.5" font-weight="700" fill="#ffffff">{reg["num"]}</text>'
        )

    # Legend box
    ly = y_bot + 46
    lw = nx * cw
    parts.append(
        f'<rect x="{pad_l}" y="{ly}" width="{lw}" height="{legend_h}" rx="6" '
        f'fill="{PANEL}" stroke="{BORDER}" stroke-width="0.8"/>'
    )
    parts.append(
        f'<text x="{pad_l + 12}" y="{ly + 17}" font-size="11" font-weight="700" fill="{TEXT}">'
        f'Legenda das regiões</text>'
    )
    col_w = (lw - 24) / legend_cols
    for r_idx, reg in enumerate(cfg["regioes"]):
        color = REGION_COLORS[r_idx % len(REGION_COLORS)]
        col = r_idx % legend_cols
        row = r_idx // legend_cols
        tx = pad_l + 12 + col * col_w
        ty = ly + 36 + row * 24
        objs = ", ".join(reg["objetivo"])
        parts.append(f'<circle cx="{tx + 8}" cy="{ty - 3.5:.1f}" r="7.5" fill="{color}"/>')
        parts.append(
            f'<text x="{tx + 8}" y="{ty - 0.5:.1f}" text-anchor="middle" '
            f'font-size="8.5" font-weight="700" fill="#ffffff">{reg["num"]}</text>'
        )
        parts.append(
            f'<text x="{tx + 21}" y="{ty}" font-size="10.5" fill="{TEXT}">'
            f'<tspan font-weight="700">{html.escape(reg["nome"])}</tspan> '
            f'<tspan fill="{MUTED}">({html.escape(objs)})</tspan></text>'
        )

    return svg_wrap(w, h, "\n".join(parts), cfg["titulo"])


def draw_panel_curve(
    x0: float,
    y0: float,
    pw: float,
    ph: float,
    title: str,
    xlabel: str,
    ylabel: str,
    xs: Sequence[float],
    ys: Sequence[float],
    color: str = "#1d4ed8",
    series2: Optional[Tuple[Sequence[float], Sequence[float], str, str]] = None,
    y_min: Optional[float] = None,
    y_max: Optional[float] = None,
    ref_line: Optional[Tuple[float, str]] = None,
) -> str:
    pl, pt, pr, pb = 50, 30, 16, 36
    gx, gy = x0 + pl, y0 + pt
    gw, gh = pw - pl - pr, ph - pt - pb

    all_x = list(xs) + (list(series2[0]) if series2 else [])
    all_y = list(ys) + (list(series2[1]) if series2 else [])
    if ref_line:
        all_y.append(ref_line[0])
    xmin, xmax = min(all_x), max(all_x)
    ymin = min(all_y) if y_min is None else y_min
    ymax = max(all_y) if y_max is None else y_max
    if abs(xmax - xmin) < 1e-9:
        xmax = xmin + 1.0
    if abs(ymax - ymin) < 1e-9:
        ymax = ymin + 1.0

    def sx(v: float) -> float:
        return gx + (v - xmin) / (xmax - xmin) * gw

    def sy(v: float) -> float:
        return gy + gh - (v - ymin) / (ymax - ymin) * gh

    p: List[str] = [
        f'<rect x="{x0}" y="{y0}" width="{pw}" height="{ph}" rx="6" fill="{PANEL}" stroke="{BORDER}" stroke-width="0.8"/>',
        f'<text x="{x0 + 12}" y="{y0 + 19}" font-size="11.5" font-weight="700" fill="{TEXT}">{html.escape(title)}</text>',
    ]
    for i in range(5):
        frac = i / 4.0
        yv = ymin + (ymax - ymin) * frac
        yy = sy(yv)
        p.append(f'<line x1="{gx}" y1="{yy:.1f}" x2="{gx + gw}" y2="{yy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        p.append(f'<text x="{gx - 6}" y="{yy + 3.5:.1f}" text-anchor="end" font-size="9.5" fill="{MUTED}">{fmt_num(yv)}</text>')
    for i in range(5):
        frac = i / 4.0
        xv = xmin + (xmax - xmin) * frac
        xx = sx(xv)
        p.append(f'<line x1="{xx:.1f}" y1="{gy}" x2="{xx:.1f}" y2="{gy + gh}" stroke="{GRID}" stroke-width="1"/>')
        p.append(f'<text x="{xx:.1f}" y="{gy + gh + 13}" text-anchor="middle" font-size="9.5" fill="{MUTED}">{fmt_num(xv)}</text>')

    p.append(f'<rect x="{gx}" y="{gy}" width="{gw}" height="{gh}" fill="none" stroke="{BORDER}" stroke-width="1"/>')
    if ref_line:
        ry = sy(ref_line[0])
        p.append(f'<line x1="{gx}" y1="{ry:.1f}" x2="{gx + gw}" y2="{ry:.1f}" stroke="#dc2626" stroke-width="1.2" stroke-dasharray="4 3"/>')
        p.append(f'<text x="{gx + gw - 4}" y="{ry - 4:.1f}" text-anchor="end" font-size="9" font-weight="600" fill="#dc2626">{html.escape(ref_line[1])}</text>')

    def plot_line(px: Sequence[float], py: Sequence[float], col: str, dash: str = "") -> None:
        pts = " ".join(f"{sx(a):.1f},{sy(b):.1f}" for a, b in zip(px, py))
        da = f' stroke-dasharray="{dash}"' if dash else ""
        p.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="2.2"{da}/>')
        for a, b in zip(px, py):
            p.append(f'<circle cx="{sx(a):.1f}" cy="{sy(b):.1f}" r="3.2" fill="{col}" stroke="#ffffff" stroke-width="1"/>')

    plot_line(xs, ys, color)
    if series2:
        plot_line(series2[0], series2[1], series2[2], "5 3")
        # Place legend below curve when series2 sits below primary series at the right end
        if series2[1][-1] <= ys[-1] and series2[1][-2] < ys[-2]:
            p.append(f'<text x="{gx + gw - 6}" y="{gy + gh - 8}" text-anchor="end" font-size="9.5" font-weight="600" fill="{series2[2]}">--- {html.escape(series2[3])}</text>')
        else:
            p.append(f'<text x="{gx + gw - 6}" y="{gy + 12}" text-anchor="end" font-size="9.5" font-weight="600" fill="{series2[2]}">--- {html.escape(series2[3])}</text>')

    p.append(f'<text x="{gx + gw / 2:.1f}" y="{y0 + ph - 7}" text-anchor="middle" font-size="10" fill="{MUTED}">{html.escape(xlabel)}</text>')
    p.append(
        f'<text x="{x0 + 13}" y="{gy + gh / 2:.1f}" text-anchor="middle" font-size="10" fill="{MUTED}" '
        f'transform="rotate(-90 {x0 + 13} {gy + gh / 2:.1f})">{html.escape(ylabel)}</text>'
    )
    return "\n".join(p)


def interp_linear(x: float, xs: Sequence[float], ys: Sequence[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(len(xs) - 1):
        if xs[i] <= x <= xs[i + 1]:
            span = xs[i + 1] - xs[i]
            if abs(span) < 1e-9:
                return ys[i]
            return ys[i] + (ys[i + 1] - ys[i]) * ((x - xs[i]) / span)
    return ys[-1]


def invert_curve(y: float, xs: Sequence[float], ys: Sequence[float]) -> float:
    return interp_linear(y, ys, xs)


def render_section_svg(sec_key: str, constants: Dict[str, str]) -> str:
    w, h = 840, 272
    if sec_key == "acelerador":
        raw = parse_vec(constants, "nlTpsRawBins")
        out = parse_vec(constants, "nlTpsOutVals")
        sw_rpm = parse_vec(constants, "itbRpmBins")
        sw_post = parse_vec(constants, "itbSwitchTps")
        sw_lin = [invert_curve(v, raw, out) for v in sw_post]
        b1 = draw_panel_curve(16, 46, 396, 210, "Curva NL-TPS (pedal → TPS interno)", "TPS físico (%)", "TPS pós-NL (%)", raw, out, "#1d4ed8", ([0, 100], [0, 100], "#94a3b8", "Linear 1:1"), 0, 100)
        b2 = draw_panel_curve(428, 46, 396, 210, "Virada ITB (itbSwitchTps vs RPM)", "RPM", "TPS (%)", sw_rpm, sw_post, "#b45309", (sw_rpm, sw_lin, "#0f766e", "Eq. pedal linear"), 0, 60)
        title = "Acelerador (NL-TPS) e Ponto de Virada ITB"
    elif sec_key == "transientes":
        tb = parse_vec(constants, "taeBins")
        tr = parse_vec(constants, "taeRates")
        ae_t = float(parse_scalar_str(constants, "aeTime"))
        df_enabled = parse_scalar_str(constants, "dfcoEnabled")
        df_tps = parse_scalar_str(constants, "dfcoTPSThresh")
        df_tap_en = parse_scalar_str(constants, "dfcoTaperEnable")
        df_rpm = float(parse_scalar_str(constants, "dfcoRPM"))
        df_hys = float(parse_scalar_str(constants, "dfcoHyster"))
        df_del = float(parse_scalar_str(constants, "dfcoDelay"))
        df_tap = float(parse_scalar_str(constants, "dfcoTaperTime")) if df_tap_en.lower() == "on" else 0.0
        b1 = draw_panel_curve(16, 46, 396, 210, f"AE por TPSdot (aeTime = {fmt_num(ae_t)} ms)", "TPSdot (%/s)", "Adicional (%)", tb, tr, "#1d4ed8", None, 0, max(140.0, max(tr) + 10))
        tx, ty, tw, th = 428, 46, 396, 210
        t_tot = max(1.5, df_del + df_tap + 0.8)

        def sx(v: float) -> float:
            return tx + 44 + (v / t_tot) * (tw - 62)

        if df_enabled.lower() == "on":
            b2_pts = [
                f"{sx(0):.1f},{ty + 72}",
                f"{sx(df_del):.1f},{ty + 72}",
                f"{sx(df_del + df_tap):.1f},{ty + 150}",
                f"{sx(t_tot):.1f},{ty + 150}",
            ]
            taper_label = (
                f'<text x="{sx(df_del + df_tap / 2) + 18:.1f}" y="{ty + 96}" text-anchor="start" font-size="9.5" font-weight="600" fill="#be123c">taper {fmt_num(df_tap)} s</text>'
                if df_tap > 0
                else ""
            )
            dfco_body = "\n".join([
                f'<text x="{tx + 12}" y="{ty + 19}" font-size="11.5" font-weight="700" fill="{TEXT}">DFCO: entra &gt;{fmt_num(df_rpm + df_hys)} / sai &lt;={fmt_num(df_rpm)} RPM</text>',
                f'<polyline points="{" ".join(b2_pts)}" fill="none" stroke="#be123c" stroke-width="2.6"/>',
                f'<text x="{sx(df_del / 2):.1f}" y="{ty + 62}" text-anchor="middle" font-size="9.5" fill="{MUTED}">delay {fmt_num(df_del)} s</text>',
                taper_label,
                f'<text x="{sx(df_del + df_tap + 0.38):.1f}" y="{ty + 141}" text-anchor="middle" font-size="9.5" fill="{MUTED}">0% (corte)</text>',
            ])
        else:
            dfco_body = (
                f'<text x="{tx + 12}" y="{ty + 19}" font-size="11.5" font-weight="700" fill="{TEXT}">DFCO: desligado ({html.escape(df_enabled)})</text>\n'
                f'<line x1="{sx(0):.1f}" y1="{ty + 72}" x2="{sx(t_tot):.1f}" y2="{ty + 72}" stroke="{MUTED}" stroke-width="2.2" stroke-dasharray="5 3"/>'
            )
        b2 = "\n".join([
            f'<rect x="{tx}" y="{ty}" width="{tw}" height="{th}" rx="6" fill="{PANEL}" stroke="{BORDER}" stroke-width="0.8"/>',
            dfco_body,
            f'<line x1="{sx(0):.1f}" y1="{ty + 150}" x2="{sx(t_tot):.1f}" y2="{ty + 150}" stroke="{BORDER}" stroke-width="1"/>',
            f'<line x1="{sx(0):.1f}" y1="{ty + 48}" x2="{sx(0):.1f}" y2="{ty + 150}" stroke="{BORDER}" stroke-width="1"/>',
            f'<text x="{tx + tw / 2:.1f}" y="{ty + th - 12}" text-anchor="middle" font-size="10" fill="{MUTED}">Tempo após soltar o pé (TPS &lt; {html.escape(df_tps)}%)</text>',
            f'<text x="{tx + 36}" y="{ty + 75}" text-anchor="end" font-size="9" fill="{MUTED}">100%</text>',
            f'<text x="{tx + 36}" y="{ty + 153}" text-anchor="end" font-size="9" fill="{MUTED}">0%</text>',
        ])
        title = "Transientes: AE e Sequência de DFCO"
    elif sec_key == "partida_e_lenta":
        wb = parse_vec(constants, "wueBins")
        wr = parse_vec(constants, "wueRates")
        ib = parse_vec(constants, "idleAdvBins")
        iv = parse_vec(constants, "idleAdvValues")
        b1 = draw_panel_curve(16, 46, 396, 210, "Aquecimento (WUE % vs CLT)", "CLT (°C)", "Mult. (%)", wb, wr, "#0f766e", None, 95, max(140.0, max(wr) + 5), (100.0, "100% (base)"))
        idle_adv_mode = parse_scalar_str(constants, "idleAdvEnabled")
        b2 = draw_panel_curve(428, 46, 396, 210, f"Avanço de lenta ({idle_adv_mode} vs delta RPM)", "Alvo − RPM (positivo = abaixo)", "Avanço (°)", ib, iv, "#7c3aed", None, 0, max(28.0, max(iv) + 3))
        title = "Aquecimento (WUE) e Avanço de Lenta"
    elif sec_key == "malha_fechada":
        er = parse_vec(constants, "egoDelayRpmBins")
        ed = parse_vec(constants, "egoDelayMs")
        lim = float(parse_scalar_str(constants, "egoLimit"))
        b1 = draw_panel_curve(16, 46, 534, 210, "Atraso de Transporte EGO (ms vs RPM)", "RPM", "Atraso (ms)", er, ed, "#1d4ed8", None, 0, max(520.0, max(ed) + 40))
        bx, by, bw, bh = 566, 46, 258, 210
        b2 = "\n".join([
            f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" rx="6" fill="{PANEL}" stroke="{BORDER}" stroke-width="0.8"/>',
            f'<text x="{bx + 14}" y="{by + 22}" font-size="11.5" font-weight="700" fill="{TEXT}">Resumo EGO atual</text>',
            f'<text x="{bx + 14}" y="{by + 48}" font-size="10.5" fill="{MUTED}">Algoritmo: <tspan font-weight="700" fill="{TEXT}">{html.escape(parse_scalar_str(constants, "egoAlgorithm"))}</tspan></text>',
            f'<text x="{bx + 14}" y="{by + 72}" font-size="10.5" fill="{MUTED}">Autoridade: <tspan font-weight="700" fill="{TEXT}">±{fmt_num(lim)}%</tspan></text>',
            f'<text x="{bx + 14}" y="{by + 96}" font-size="10.5" fill="{MUTED}">Atraso partida: <tspan font-weight="700" fill="{TEXT}">{parse_scalar_str(constants, "ego_sdelay")} s</tspan></text>',
            f'<text x="{bx + 14}" y="{by + 120}" font-size="10.5" fill="{MUTED}">RPM mín.: <tspan font-weight="700" fill="{TEXT}">{parse_scalar_str(constants, "egoRPM")}</tspan></text>',
            f'<text x="{bx + 14}" y="{by + 144}" font-size="10.5" fill="{MUTED}">TPS máx.: <tspan font-weight="700" fill="{TEXT}">{parse_scalar_str(constants, "egoTPSMax")}%</tspan></text>',
            f'<text x="{bx + 14}" y="{by + 168}" font-size="10.5" fill="{MUTED}">Trava FW: <tspan font-weight="700" fill="#be123c">&gt;= 85% carga OFF</tspan></text>',
        ])
        title = "Malha Fechada Wideband (EGO) e Atraso"
    elif sec_key == "protecoes":
        ct = parse_vec(constants, "coolantProtTemp")
        cr = parse_vec(constants, "coolantProtRPM")
        bb = parse_vec(constants, "baroFuelBins")
        bv = parse_vec(constants, "baroFuelValues")
        b1 = draw_panel_curve(16, 46, 396, 210, "Teto de giro por CLT (coolantProtRPM)", "CLT (°C)", "RPM máx.", ct, cr, "#be123c", None, 2000, 7200)
        b2 = draw_panel_curve(428, 46, 396, 210, "baroFuelTable (% vs Baro)", "Baro (kPa)", "Fator (%)", bb, bv, "#0369a1", None, 70, 128, (100.0, "100% (SP ~92 kPa)"))
        title = "Proteção Térmica e Compensação Barométrica"
    else:
        raise ValueError(f"Seção desconhecida: {sec_key}")

    body = (
        f'<text x="16" y="28" font-size="15.5" font-weight="700" fill="{TEXT}">{html.escape(title)}</text>\n'
        f'{b1}\n{b2}'
    )
    return svg_wrap(w, h, body, title)


def render_decisoes(decisoes: Sequence[Dict[str, str]], num: int) -> List[str]:
    lines = [
        f"## {num}. Decisões",
        "",
        "| Data | O que mudou | Por quê | Evidência | Como desfazer |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for d in decisoes:
        ev = d["evidencia"]
        ev_link = f"[`{ev}`](../../{ev})" if (ROOT / ev).exists() else f"`{ev}`"
        lines.append(
            f"| {d['data']} | {d['mudanca']} | {d['por_que']} | {ev_link} | {d['desfazer']} |"
        )
    return lines


def render_em_aberto(items: Sequence[str], num: int) -> List[str]:
    lines = [f"## {num}. Em aberto", ""]
    for it in items:
        lines.append(f"- {it}")
    return lines


def render_map_md(
    map_key: str,
    cfg: Dict[str, Any],
    constants: Dict[str, str],
    msq_rel: str,
    meta: Dict[str, str],
) -> Tuple[str, str]:
    xs = parse_vec(constants, cfg["eixo_x"])
    ys = parse_vec(constants, cfg["eixo_y"])
    mat = parse_mat(constants, cfg["constante"])
    grid, errs = assign_regions(xs, ys, cfg["regioes"])
    if errs:
        raise ValueError(f"Erros de cobertura em {map_key}: " + "; ".join(errs))

    svg_content = render_heatmap_svg(map_key, cfg, xs, ys, mat, grid)
    svg_rel = f"../img/mapas/{cfg['svg']}"

    lines: List[str] = [
        f"<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de {msq_rel} e docs/mapas/mapas.json -->",
        f"# {cfg['titulo']}",
        "",
        f"{cfg['resumo']}",
        "",
        f"**Menu no TunerStudio:** `{cfg['menu_ts']}`  ",
        f"**Fonte numérica:** [`{msq_rel}`](../../{msq_rel}) (`{meta.get('firmwareInfo', '')}`, {meta.get('writeDate', '')})",
        "",
        f"> **Nota:** {cfg['aviso']}",
        "",
        f"![Mapa visual — {cfg['titulo']}]({svg_rel})",
        "",
        "## 1. Regiões do mapa",
        "",
        "| # | Região | Valores hoje | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |",
        "| :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for r_idx, reg in enumerate(cfg["regioes"]):
        vals = [
            mat[iy][ix]
            for iy in range(len(ys))
            for ix in range(len(xs))
            if grid[iy][ix] == r_idx
        ]
        val_txt = fmt_val_range(vals, cfg["unidade"])
        objs = ", ".join(reg["objetivo"])
        lines.append(
            f"| {reg['num']} | **{reg['nome']}** | `{val_txt}` | {objs} | "
            f"{reg['por_que']} | {reg['se_aumentar']} | {reg['se_diminuir']} | {reg['limite_seguro']} |"
        )

    lines += [
        "",
        "## 2. Como medir / confiança",
        "",
        "| # | Região | O que sente no carro | Como medir | Confiança | Status |",
        "| :-: | :--- | :--- | :--- | :-: | :--- |",
    ]
    for reg in cfg["regioes"]:
        lines.append(
            f"| {reg['num']} | {reg['nome']} | {reg['o_que_sente_no_carro']} | "
            f"{reg['como_medir']} | `{reg['confianca']}` | {reg['status']} |"
        )

    lines.append("")
    lines += render_decisoes(cfg["decisoes"], 3)
    lines.append("")
    lines += render_em_aberto(cfg["em_aberto"], 4)
    lines += ["", "---", "Voltar ao [índice dos mapas](README.md)."]
    return "\n".join(lines) + "\n", svg_content


def format_const_summary(sec_key: str, constants: Dict[str, str]) -> List[str]:
    lines = ["## 1. Parâmetros atuais no `.msq`", "", "| Constante | Valor |", "| :--- | :--- |"]
    if sec_key == "acelerador":
        raw = parse_vec(constants, "nlTpsRawBins")
        out = parse_vec(constants, "nlTpsOutVals")
        sw_rpm = parse_vec(constants, "itbRpmBins")
        sw_post = parse_vec(constants, "itbSwitchTps")
        sw_lin = [round(invert_curve(v, raw, out), 1) for v in sw_post]
        rows = [
            ("m52NlTpsEnable / m52ItbLoadEnable", f"{parse_scalar_str(constants, 'm52NlTpsEnable')} / {parse_scalar_str(constants, 'm52ItbLoadEnable')}"),
            ("nlTpsRawBins (%)", " ".join(fmt_num(x) for x in raw)),
            ("nlTpsOutVals (%)", " ".join(fmt_num(x) for x in out)),
            ("itbRpmBins (RPM)", " ".join(fmt_num(x) for x in sw_rpm)),
            ("itbSwitchTps pós-NL (%)", " ".join(fmt_num(x) for x in sw_post)),
            ("Eq. pedal linear (calculado)", " ".join(fmt_num(x) for x in sw_lin)),
            ("itbSwitchLoad (%)", parse_scalar_str(constants, "itbSwitchLoad")),
            ("itbBaroSwitchPct / itbBlendBand", f"{parse_scalar_str(constants, 'itbBaroSwitchPct')}% / ±{parse_scalar_str(constants, 'itbBlendBand')}%"),
        ]
    elif sec_key == "transientes":
        rows = [
            ("taeBins (%/s)", parse_scalar_str(constants, "taeBins")),
            ("taeRates (%)", parse_scalar_str(constants, "taeRates")),
            ("aeTime / taeThresh / taeMinChange", f"{parse_scalar_str(constants, 'aeTime')} ms / {parse_scalar_str(constants, 'taeThresh')} %/s / {parse_scalar_str(constants, 'taeMinChange')}%"),
            ("aeColdPct (taper)", f"{parse_scalar_str(constants, 'aeColdPct')}% ({parse_scalar_str(constants, 'aeColdTaperMin')}..{parse_scalar_str(constants, 'aeColdTaperMax')} °C)"),
            ("aeTaper (RPM)", f"{parse_scalar_str(constants, 'aeTaperMin')}..{parse_scalar_str(constants, 'aeTaperMax')}"),
            ("dfcoEnabled / RPM / Hyster", f"{parse_scalar_str(constants, 'dfcoEnabled')} / {parse_scalar_str(constants, 'dfcoRPM')} / {parse_scalar_str(constants, 'dfcoHyster')}"),
            ("dfcoTPSThresh / Delay / MinCLT", f"{parse_scalar_str(constants, 'dfcoTPSThresh')}% / {parse_scalar_str(constants, 'dfcoDelay')} s / {parse_scalar_str(constants, 'dfcoMinCLT')} °C"),
            ("dfcoTaper", f"{parse_scalar_str(constants, 'dfcoTaperEnable')} ({parse_scalar_str(constants, 'dfcoTaperTime')} s, fuel={parse_scalar_str(constants, 'dfcoTaperFuel')}, adv={parse_scalar_str(constants, 'dfcoTaperAdvance')})"),
            ("m52XTauEnable", parse_scalar_str(constants, "m52XTauEnable")),
        ]
    elif sec_key == "partida_e_lenta":
        rows = [
            ("primeBins (°C) → primePulse (ms)", f"[{parse_scalar_str(constants, 'primeBins')}] → [{parse_scalar_str(constants, 'primePulse')}]"),
            ("crankingEnrichBins → Values (%)", f"[{parse_scalar_str(constants, 'crankingEnrichBins')}] → [{parse_scalar_str(constants, 'crankingEnrichValues')}] (taper {parse_scalar_str(constants, 'crankingEnrichTaper')} s)"),
            ("crankRPM / CrankAng", f"{parse_scalar_str(constants, 'crankRPM')} RPM / {parse_scalar_str(constants, 'CrankAng')}°"),
            ("aseBins → asePct / aseCount", f"[{parse_scalar_str(constants, 'aseBins')}] → [{parse_scalar_str(constants, 'asePct')}]% / [{parse_scalar_str(constants, 'aseCount')}] (taper {parse_scalar_str(constants, 'aseTaperTime')} s)"),
            ("wueBins (°C) → wueRates (%)", f"[{parse_scalar_str(constants, 'wueBins')}] → [{parse_scalar_str(constants, 'wueRates')}]"),
            ("iacAlgorithm / idleFreq / Dir", f"{parse_scalar_str(constants, 'iacAlgorithm')} / {parse_scalar_str(constants, 'idleFreq')} Hz / {parse_scalar_str(constants, 'iacPWMdir')}"),
            ("iacBins (°C) → iacOLPWMVal (%)", f"[{parse_scalar_str(constants, 'iacBins')}] → [{parse_scalar_str(constants, 'iacOLPWMVal')}]"),
            ("iacBins (°C) → iacCLValues (alvo RPM)", f"[{parse_scalar_str(constants, 'iacBins')}] → [{parse_scalar_str(constants, 'iacCLValues')}]"),
            ("iacCrankBins → iacCrankDuty (%)", f"[{parse_scalar_str(constants, 'iacCrankBins')}] → [{parse_scalar_str(constants, 'iacCrankDuty')}] (taper {parse_scalar_str(constants, 'idleTaperTime')} s)"),
            ("idleAdvEnabled / Alg / RPM / TPS", f"{parse_scalar_str(constants, 'idleAdvEnabled')} / {parse_scalar_str(constants, 'idleAdvAlgorithm')} / <{parse_scalar_str(constants, 'idleAdvRPM')} / <{parse_scalar_str(constants, 'idleAdvTPS')}%"),
            ("idleAdvBins → idleAdvValues (°)", f"[{parse_scalar_str(constants, 'idleAdvBins')}] → [{parse_scalar_str(constants, 'idleAdvValues')}]"),
        ]
    elif sec_key == "malha_fechada":
        rows = [
            ("egoType / egoAlgorithm", f"{parse_scalar_str(constants, 'egoType')} / {parse_scalar_str(constants, 'egoAlgorithm')}"),
            ("egoLimit / egoCount", f"±{parse_scalar_str(constants, 'egoLimit')}% / {parse_scalar_str(constants, 'egoCount')} ign."),
            ("egoTemp / egoRPM / egoTPSMax", f"{parse_scalar_str(constants, 'egoTemp')} °C / {parse_scalar_str(constants, 'egoRPM')} RPM / {parse_scalar_str(constants, 'egoTPSMax')}%"),
            ("egoMAPMin..egoMAPMax", f"{parse_scalar_str(constants, 'egoMAPMin')}..{parse_scalar_str(constants, 'egoMAPMax')} kPa"),
            ("ego_min_lambda..ego_max_lambda", f"{float(parse_scalar_str(constants, 'ego_min_lambda')):.3f}..{float(parse_scalar_str(constants, 'ego_max_lambda')):.3f}"),
            ("ego_sdelay", f"{parse_scalar_str(constants, 'ego_sdelay')} s"),
            ("m52EgoDelayEnable", parse_scalar_str(constants, "m52EgoDelayEnable")),
            ("egoDelayRpmBins → egoDelayMs", f"[{parse_scalar_str(constants, 'egoDelayRpmBins')}] → [{parse_scalar_str(constants, 'egoDelayMs')}] ms"),
        ]
    elif sec_key == "protecoes":
        rows = [
            ("engineProtectType / hardCutType", f"{parse_scalar_str(constants, 'engineProtectType')} / {parse_scalar_str(constants, 'hardCutType')}"),
            ("SoftRevLim + fine / hardRevLim / hyst", f"{parse_scalar_str(constants, 'SoftRevLim')} + {parse_scalar_str(constants, 'm52SoftLimFineRpm')} / {parse_scalar_str(constants, 'hardRevLim')} / {parse_scalar_str(constants, 'm52RevLimHystRpm')} RPM"),
            ("hardRevMode", parse_scalar_str(constants, "hardRevMode")),
            ("coolantProtTemp → coolantProtRPM", f"[{parse_scalar_str(constants, 'coolantProtTemp')}] °C → [{parse_scalar_str(constants, 'coolantProtRPM')}] RPM"),
            ("reqFuel / injOpen / dutyLim / stoich", f"{parse_scalar_str(constants, 'reqFuel')} ms / {parse_scalar_str(constants, 'injOpen')} ms / {parse_scalar_str(constants, 'dutyLim')}% / {parse_scalar_str(constants, 'stoich')}"),
            ("m52TpsFailEnable (ADC min..max)", f"{parse_scalar_str(constants, 'm52TpsFailEnable')} ({parse_scalar_str(constants, 'tpsFailMinAdc')}..{parse_scalar_str(constants, 'tpsFailMaxAdc')}, fallback={parse_scalar_str(constants, 'tpsFailFallbackPct')})"),
            ("dwellcrank / dwellrun / dwellLim", f"{parse_scalar_str(constants, 'dwellcrank')} / {parse_scalar_str(constants, 'dwellrun')} / {parse_scalar_str(constants, 'dwellLim')} ms"),
            ("useExtBaro / baroPin / multiplyMAP / baroCorr", f"{parse_scalar_str(constants, 'useExtBaro')} / {parse_scalar_str(constants, 'baroPin')} / {parse_scalar_str(constants, 'multiplyMAP')} / {parse_scalar_str(constants, 'baroCorr')} (não usada)"),
            ("baroFuelBins → baroFuelValues", f"[{parse_scalar_str(constants, 'baroFuelBins')}] → [{parse_scalar_str(constants, 'baroFuelValues')}]%"),
            ("fanEnable / fanSP / fanHyster", f"{parse_scalar_str(constants, 'fanEnable')} / {parse_scalar_str(constants, 'fanSP')} °C / {parse_scalar_str(constants, 'fanHyster')} °C"),
            ("knock_mode / flexEnabled", f"{parse_scalar_str(constants, 'knock_mode')} / {parse_scalar_str(constants, 'flexEnabled')}"),
            ("afrProtectEnabled (limiares)", f"{parse_scalar_str(constants, 'afrProtectEnabled')} (>={parse_scalar_str(constants, 'afrProtectRPM')} RPM, >={parse_scalar_str(constants, 'afrProtectMAP')} kPa, >={parse_scalar_str(constants, 'afrProtectTPS')} %TPS, desvio {parse_scalar_str(constants, 'afrProtectDeviation')} AFR / {float(parse_scalar_str(constants, 'afrProtectDeviationLambda')):.3f} λ, {parse_scalar_str(constants, 'afrProtectCutTime')} s)"),
        ]
    else:
        rows = []
    for k, v in rows:
        lines.append(f"| `{k}` | `{v}` |")
    return lines


def render_section_md(
    sec_key: str,
    cfg: Dict[str, Any],
    constants: Dict[str, str],
    msq_rel: str,
    meta: Dict[str, str],
) -> Tuple[str, str]:
    svg_content = render_section_svg(sec_key, constants)
    svg_rel = f"../img/mapas/{cfg['svg']}"
    lines: List[str] = [
        f"<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de {msq_rel} e docs/mapas/mapas.json -->",
        f"# {cfg['titulo']}",
        "",
        f"{cfg['resumo']}",
        "",
        f"**Menu no TunerStudio:** `{cfg['menu_ts']}`  ",
        f"**Fonte numérica:** [`{msq_rel}`](../../{msq_rel}) (`{meta.get('firmwareInfo', '')}`, {meta.get('writeDate', '')})",
        "",
        f"> **Nota:** {cfg['aviso']}",
        "",
        f"![Gráfico — {cfg['titulo']}]({svg_rel})",
        "",
    ]
    lines += format_const_summary(sec_key, constants)
    lines += [
        "",
        "## 2. Blocos e comportamento",
        "",
        "| # | Bloco | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |",
        "| :-: | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for reg in cfg["regioes"]:
        objs = ", ".join(reg["objetivo"])
        lines.append(
            f"| {reg['num']} | **{reg['nome']}** | {objs} | {reg['por_que']} | "
            f"{reg['se_aumentar']} | {reg['se_diminuir']} | {reg['limite_seguro']} |"
        )
    lines += [
        "",
        "## 3. Como medir / confiança",
        "",
        "| # | Bloco | O que sente no carro | Como medir | Confiança | Status |",
        "| :-: | :--- | :--- | :--- | :-: | :--- |",
    ]
    for reg in cfg["regioes"]:
        lines.append(
            f"| {reg['num']} | {reg['nome']} | {reg['o_que_sente_no_carro']} | "
            f"{reg['como_medir']} | `{reg['confianca']}` | {reg['status']} |"
        )
    lines.append("")
    lines += render_decisoes(cfg["decisoes"], 4)
    lines.append("")
    lines += render_em_aberto(cfg["em_aberto"], 5)
    lines += ["", "---", "Voltar ao [índice dos mapas](README.md)."]
    return "\n".join(lines) + "\n", svg_content


def render_readme(data: Dict[str, Any], msq_rel: str, meta: Dict[str, str]) -> str:
    lines: List[str] = [
        f"<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de {msq_rel} e docs/mapas/mapas.json -->",
        f"# {data['titulo']}",
        "",
        f"{data['nota_base']}",
        "",
        f"**Mapa lido:** [`{msq_rel}`](../../{msq_rel}) (`{meta.get('firmwareInfo', '')}`, {meta.get('writeDate', '')})",
        "",
        "## 1. Índice dos mapas",
        "",
        "| Página | Mapa / Bloco | Resumo |",
        "| :--- | :--- | :--- |",
    ]
    for key in ("ve", "lambda", "ignicao", "vanos"):
        m = data["mapas"][key]
        lines.append(f"| [{m['doc']}]({m['doc']}) | **{m['titulo']}** | {m['resumo']} |")
    for key in ("acelerador", "transientes", "partida_e_lenta", "malha_fechada", "protecoes"):
        s = data["secoes"][key]
        lines.append(f"| [{s['doc']}]({s['doc']}) | **{s['titulo']}** | {s['resumo']} |")

    lines += [
        "",
        "## 2. Quero mudar X → mexa aqui → não mexa ali",
        "",
        "| Quero mudar / sintoma | Mexa aqui | Não mexa aqui |",
        "| :--- | :--- | :--- |",
    ]
    for row in data["sintomas"]:
        lines.append(f"| **{row['sintoma']}** | {row['mexa_aqui']} | {row['nao_mexa_aqui']} |")

    lines += [
        "",
        "## 3. Ordem de acerto e dependências",
        "",
        "| Passo | Documento | Foco | Por que nesta ordem |",
        "| :-: | :--- | :--- | :--- |",
    ]
    for st in data["ordem_de_acerto"]:
        lines.append(f"| {st['passo']} | [{st['doc']}]({st['doc']}) | **{st['titulo']}** | {st['por_que']} |")

    lines += [
        "",
        "## 4. Regras para uma IA",
        "",
    ]
    for rule in data["regras_ia"]:
        lines.append(f"- {rule}")
    lines += [
        "",
        "## 5. Atualizar com outro `.msq`",
        "",
        "```bash",
        "python3 scripts/build_map_docs.py",
        "python3 scripts/build_map_docs.py --msq caminho/para/outro_mapa.msq",
        "python3 scripts/build_map_docs.py --check",
        "```",
        "",
        "Se o outro `.msq` usar eixos diferentes dos do Stage B v3.1, atualize também as regiões correspondentes em `docs/mapas/mapas.json`.",
    ]
    return "\n".join(lines) + "\n"


def generate_all(msq_path: pathlib.Path, json_path: pathlib.Path) -> Dict[pathlib.Path, str]:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    constants = parse_msq(msq_path)
    meta = parse_msq_meta(msq_path)
    try:
        msq_rel = msq_path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        msq_rel = msq_path.name

    outputs: Dict[pathlib.Path, str] = {}
    outputs[DEFAULT_DOCS_DIR / "README.md"] = render_readme(data, msq_rel, meta)

    for map_key, cfg in data["mapas"].items():
        md, svg = render_map_md(map_key, cfg, constants, msq_rel, meta)
        outputs[DEFAULT_DOCS_DIR / cfg["doc"]] = md
        outputs[DEFAULT_SVG_DIR / cfg["svg"]] = svg

    for sec_key, cfg in data["secoes"].items():
        md, svg = render_section_md(sec_key, cfg, constants, msq_rel, meta)
        outputs[DEFAULT_DOCS_DIR / cfg["doc"]] = md
        outputs[DEFAULT_SVG_DIR / cfg["svg"]] = svg

    return outputs


def main() -> int:
    ap = argparse.ArgumentParser(description="Build per-map documentation & SVGs from MSQ + mapas.json.")
    ap.add_argument("--msq", type=pathlib.Path, default=DEFAULT_MSQ)
    ap.add_argument("--json", type=pathlib.Path, default=DEFAULT_JSON)
    ap.add_argument("--check", action="store_true", help="Exit non-zero if generated outputs differ on disk.")
    args = ap.parse_args()

    outputs = generate_all(args.msq, args.json)
    if args.check:
        diffs: List[str] = []
        for path, content in sorted(outputs.items()):
            if not path.exists():
                diffs.append(f"AUSENTE: {path.relative_to(ROOT)}")
            elif path.read_text(encoding="utf-8") != content:
                diffs.append(f"DESATUALIZADO: {path.relative_to(ROOT)}")
        if diffs:
            for d in diffs:
                print(d, file=sys.stderr)
            return 1
        print(f"build_map_docs --check OK: {len(outputs)} arquivos sincronizados.")
        return 0

    for path, content in sorted(outputs.items()):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    print(f"Gerados {len(outputs)} arquivos em docs/mapas/ e docs/img/mapas/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
