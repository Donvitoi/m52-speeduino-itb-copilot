"""Non-destructive review exports. No TunerStudio or ECU control."""

from __future__ import annotations

import csv
import hashlib
import math
import re
from pathlib import Path

from .analysis import STEP, Report, region
from .coach import SCALE
from .resolution import LOAD_STEP, MAP_STEP, RPM_STEP, barriers, preserves_edge
from .sources import Tune


def export_resolution(report: Report, destination):
    """Long-form table: two time maps, axis intervals and protected edges."""
    path = Path(destination)
    if path.suffix.lower() != ".csv" or (report.total and not report.demo and not report.finalized):
        raise ValueError("Finalize a leitura e escolha um novo CSV.")
    d = report.distribution
    with path.open("x", encoding="utf-8-sig", newline="") as out:
        w = csv.writer(out, delimiter=";")
        w.writerow(
            (
                "Origem",
                "SHA256 MSQ",
                "Vista",
                "RPM início",
                "RPM fim",
                "Unidade Y",
                "Y início",
                "Y fim",
                "Segundos",
                "Filtrados s",
                "Δ VE base",
                "Δ VE proposta",
                "Ponto a estudar",
                "Estado",
                "Detalhe",
            )
        )
        prefix = ("SIMULAÇÃO" if report.demo else "Análise: " + report.source, report.tune.sha)
        for view, data, step, unit in (
            ("MAP", d.pressure, MAP_STEP, "kPa"),
            ("FuelLoad", d.fuel, LOAD_STEP, report.tune.unit),
        ):
            for (rpm, y), (sec, good) in sorted(data.items()):
                w.writerow(
                    (
                        *prefix,
                        view,
                        max(600, rpm),
                        rpm + RPM_STEP,
                        unit,
                        y,
                        y + step,
                        round(sec, 3),
                        round(good, 3),
                        "",
                        "",
                        "",
                        "Ocupação",
                        "Fim exclusivo",
                    )
                )
        for b in d.intervals:
            coords = (
                (b.lo, b.hi, report.tune.unit, b.cross, b.cross)
                if b.axis == "RPM"
                else (b.cross, b.cross, b.axis, b.lo, b.hi)
            )
            w.writerow(
                (
                    *prefix,
                    "Intervalo " + b.axis,
                    *coords,
                    round(b.seconds, 3),
                    round(b.stable, 3),
                    b.peak_step,
                    "",
                    b.candidate,
                    b.verdict,
                    b.detail,
                )
            )
        for (i, j), why in d.edges.items():
            a, b = report.cells[i], report.cells[j]
            w.writerow(
                (
                    *prefix,
                    "Borda",
                    a.rpm,
                    b.rpm,
                    report.tune.unit,
                    a.load,
                    b.load,
                    "",
                    "",
                    b.base - a.base,
                    b.new - a.new,
                    "",
                    why,
                    f"Visitas {a.visits} / {b.visits}",
                )
            )


def export_csv(report: Report, destination):
    if not report.finalized and not report.demo:
        raise ValueError("Aguarde o fim da sessão antes de exportar.")
    path = Path(destination)
    if path.suffix.lower() != ".csv":
        raise ValueError("Escolha um novo arquivo .csv.")
    with path.open("x", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out, delimiter=";")
        writer.writerow(
            (
                "Origem",
                "SHA256 MSQ",
                "RPM",
                "Carga",
                "Unidade",
                "Região",
                "Estado",
                "VE original",
                "VE proposta",
                "Delta %",
                "Registros próximos",
                "Aceitos",
                "Visitas",
                "Segundos",
                "Erro corrigido %",
                "Amplitude pp",
                "Erro absoluto λ",
                "Reserva antes %",
                "Reserva estimada %",
                "Motivo",
                "Avisos",
            )
        )
        for c in report.cells:
            writer.writerow(
                (
                    "SIMULAÇÃO" if report.demo else "Análise: " + report.source,
                    report.tune.sha,
                    c.rpm,
                    c.load,
                    report.tune.unit,
                    c.zone,
                    c.state,
                    c.base,
                    c.new,
                    round(c.delta, 3),
                    c.seen,
                    c.count,
                    c.visits,
                    round(c.seconds, 2),
                    *(
                        round(v, 3) if v is not None else ""
                        for v in (
                            c.error,
                            c.spread,
                            c.afr_error / SCALE if c.afr_error is not None else None,
                            c.before,
                            c.after,
                        )
                    ),
                    c.reason,
                    " / ".join(report.warnings),
                )
            )


_TABLE = re.compile(rb"""<constant\b[^>]*\bname\s*=\s*["']veTable["'][^>]*>([^<]+)</constant>""")


def candidate(report: Report, destination, *, confirmed=False):
    """Write a new copy, replacing only veTable's numeric tokens; never overwrite."""
    tune, path = report.tune, Path(destination)
    if (
        not report.finalized
        or confirmed is not True
        or report.demo
        or report.warnings
        or tune.warnings
        or report.spark_issues
        or not report.source
        or not report.changed
        or tune.version != "2025.01.7"
    ):
        raise ValueError("Sem proposta exportável. Revise a origem e as pendências.")
    if (
        path.suffix.lower() != ".msq"
        or path.name.lower() == "currenttune.msq"
        or path.resolve() == tune.path.resolve()
    ):
        raise ValueError("Escolha um novo nome .msq, fora do projeto ativo.")
    if Tune.read(tune.path) != tune:
        raise ValueError("O mapa de origem mudou. Abra nova sessão com o MSQ correto.")
    with tune.path.open("rb") as fh:
        raw = fh.read(4_000_001)
    if hashlib.sha256(raw).hexdigest() != tune.sha:
        raise ValueError("O arquivo de origem mudou.")
    matches = list(_TABLE.finditer(raw))
    if len(matches) != 1 or len(report.cells) != 256:
        raise ValueError("Formato de veTable incompatível.")
    table = matches[0]
    tokens = list(re.finditer(rb"\S+", table[1]))
    if len(tokens) != 256:
        raise ValueError("Dimensão incorreta da VE.")
    for a, b in barriers(tune):
        if not preserves_edge(tune.ve[a] - tune.ve[b], report.cells[a].new - report.cells[b].new):
            raise ValueError("Uma borda ITB seria apagada. Revise o contorno do mapa.")
    output = bytearray(raw)
    for k in reversed(range(256)):
        c, tok = report.cells[k], tokens[k]
        if c.index != k or c.base != tune.ve[k] or float(tok[0]) != c.base:
            raise ValueError("Mapa de origem inconsistente.")
        if c.base == c.new:
            continue
        if (
            type(c.new) is not int
            or not 1 <= c.new <= 255
            or c.state != "Proposta"
            or c.visits < 3
            or region(tune, k) == "Reservado"
            or abs(c.delta) > STEP * 100 + 1e-8
            or c.before is None
            or c.after is None
            or not math.isfinite(c.before)
            or not 0 <= c.after < c.before
        ):
            raise ValueError("Proposta fora dos critérios.")
        offset = table.start(1)
        output[offset + tok.start() : offset + tok.end()] = f"{c.new}.0".encode("ascii")
    with path.open("xb") as fh:
        fh.write(output)
    if Tune.read(path).ve != tuple(c.new for c in report.cells):
        raise ValueError("Cópia inconsistente: descarte-a e não a use.")
    return path
