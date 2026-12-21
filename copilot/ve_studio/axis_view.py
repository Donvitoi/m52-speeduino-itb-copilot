"""Native review of physical occupancy, VE axes and preserved ITB edges."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .resolution import LOAD_STEP, MAP_STEP, RPM_STEP
from .review import export_resolution


def _label(text, color="#bac9d0", size=13):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setStyleSheet(f"font-size:{size}px; color:{color};")
    w.setWordWrap(True)
    return w


class Heat(QWidget):
    selected = Signal(str)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(720, 345)
        self.data = {}
        self.setMouseTracking(True)

    def load(self, data, step, unit, filtered, rpm_nodes, load_nodes):
        self.rpm_nodes = rpm_nodes
        self.load_nodes = load_nodes
        self.data = data
        self.step = step
        self.unit = unit
        self.value_index = int(filtered)
        self.total = sum(p[self.value_index] for p in data.values())
        self.peak = max((p[self.value_index] for p in data.values()), default=0)
        self.ymin = max(0, min((y for _, y in data), default=10) - step)
        self.ymax = max(max((y for _, y in data), default=100) + step, self.ymin + step * 8)
        self.highlight = (
            max(data, key=lambda key: data[key][self.value_index], default=None) if self.total else None
        )
        self.describe()
        self.update()

    def describe(self):
        if not self.highlight:
            self.selected.emit("Sem tempo nesta camada. Não há evidência para redistribuir pontos.")
            return
        rpm, y = self.highlight
        obs, useful = self.data.get(self.highlight, (0.0, 0.0))
        share = (
            self.data.get(self.highlight, (0.0, 0.0))[self.value_index] / self.total * 100
            if self.total
            else 0.0
        )
        self.selected.emit(
            f"{max(600, rpm)}–{rpm + RPM_STEP - 1} RPM   /   {y} a <{y + self.step} {self.unit}     •     {obs:.1f} s observados     •     {useful:.1f} s filtrados     •     {share:.1f}% da camada"
        )

    def grid(self):
        return (self.width() - 68) / 30, (self.height() - 48) / (
            (self.ymax - self.ymin) // self.step + 1
        )

    def mouseMoveEvent(self, event):
        if not self.data or not self.total:
            return
        dx, dy = self.grid()
        col = int((event.position().x() - 54) // dx)
        y = self.ymax - int((event.position().y() - 12) // dy) * self.step
        if 0 <= col < 30 and self.ymin <= y <= self.ymax:
            self.highlight = (500 + RPM_STEP * col, y)
            self.describe()
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        if not self.data or not self.total:
            p.setPen(QColor("#a8b6c4"))
            hint = (
                "Nenhuma leitura passou nos filtros. Confira os descartes em Sessão."
                if self.data
                else "Abra um log do mesmo mapa para visualizar o tempo por faixa."
            )
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, hint)
            p.end()
            return
        dx, dy = self.grid()
        f = p.font()
        f.setPixelSize(11)
        p.setFont(f)
        center = Qt.AlignmentFlag.AlignCenter
        every = max(1, math.ceil(17 / dy))
        for i, y in enumerate(range(self.ymax, self.ymin - 1, -self.step)):
            if i % every == 0:
                p.setPen(QColor("#9fb1bc"))
                p.drawText(QRectF(0, 12 + i * dy, 45, dy), center, str(y))
            for col, rpm in enumerate(range(500, 8000, RPM_STEP)):
                sec = self.data.get((rpm, y), (0.0, 0.0))[self.value_index]
                fraction = math.log1p(sec) / math.log1p(self.peak)
                box = QRectF(54 + col * dx, 12 + i * dy, dx - 1, max(0.6, dy - 1))
                color = (
                    QColor("#1b242c")
                    if not sec
                    else QColor.fromHsvF(
                        0.59 - 0.15 * fraction, 0.78 - 0.28 * fraction, 0.40 + 0.58 * fraction
                    )
                )
                p.fillRect(box, color)
                if sec and dy >= 16 and dx >= 26:
                    p.setPen(QColor("#101618" if fraction > 0.65 else "#f1f6ff"))
                    p.drawText(box, center, "<1" if sec < 1 else str(round(sec)))
                if self.highlight == (rpm, y):
                    p.setPen(QPen(QColor("#ffb36b"), 2))
                    p.drawRect(box.adjusted(1, 1, -1, -1))
        # Ticks mark the actual non-uniform MSQ nodes, not centers of display bins.
        p.setPen(QPen(QColor("#ffb36b"), 2))
        for rpm in self.rpm_nodes:
            if 500 <= rpm < 8000:
                x = 54 + dx * (rpm - 500) / RPM_STEP
                p.drawLine(QPointF(x, 2), QPointF(x, 10))
        for y in self.load_nodes:
            if self.ymin <= y <= self.ymax:
                pos = 12 + dy * (self.ymax + self.step - y) / self.step
                p.drawLine(QPointF(45, pos), QPointF(52, pos))
        for col, rpm in enumerate(range(500, 8000, 500)):
            p.setPen(QColor("#a8b6c4"))
            p.drawText(
                QRectF(54 + (col * 2 + 0.5) * dx - 24, self.height() - 30, 48, 22),
                center,
                str(max(rpm, 600)),
            )
        p.end()


def _table(headers, rows):
    w = QTableWidget(len(rows), len(headers))
    w.setHorizontalHeaderLabels(headers)
    w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    w.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(29)
    w.setStyleSheet(
        "QHeaderView::section {background:#253039;color:#c0d0d7;border:0;padding:7px;} QTableWidget {gridline-color:#28333a;selection-background-color:#24585a;}"
    )
    for row, values in enumerate(rows):
        for col, v in enumerate(values):
            item = QTableWidgetItem(str(v))
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setToolTip(str(v))
            if v in ("Avaliar divisão", "Transição ITB", "Sem espaço"):
                item.setForeground(QColor("#ffb36b"))
            w.setItem(row, col, item)
    w.resizeColumnsToContents()
    w.horizontalHeader().setStretchLastSection(True)
    return w


class AxisDialog(QDialog):
    def __init__(self, report, parent):
        super().__init__(parent)
        self.report = report
        d, tune = report.distribution, report.tune
        self.setWindowTitle("M52   /   Resolução e degraus")
        self.resize(min(1100, parent.width()), min(710, parent.height() - 20))
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        header = QHBoxLayout()
        root.addLayout(header)
        header.addWidget(_label("RESOLUÇÃO   /   16 × 16", "#69e3c4", 17))
        header.addStretch()
        self.filtered = QCheckBox("Só tempo filtrado")
        header.addWidget(self.filtered)
        self.mode = QComboBox()
        self.mode.addItems(
            [
                "RPM × MAP físico (kPa)",
                "RPM × " + ("carga ITB (%)" if tune.itb else "FuelLoad (kPa)"),
                "Intervalos dos eixos",
                "Degraus protegidos",
            ]
        )
        header.addWidget(self.mode)
        self.summary = _label("")
        root.addWidget(self.summary)
        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.heat = Heat()
        self.stack.addWidget(self.heat)
        self.bands = sorted(
            d.intervals, key=lambda b: (b.candidate is None, -abs(b.residual or 0), b.axis, b.lo)
        )
        self.table = _table(
            [
                "Eixo",
                "Intervalo",
                "Largura",
                "Tempo (s)",
                "Filtrado (s)",
                "Maior ΔVE",
                "Bordas",
                "Estudar",
                "Diagnóstico",
            ],
            [
                (
                    b.axis,
                    f"{b.lo}–{b.hi}",
                    b.hi - b.lo,
                    f"{b.seconds:.1f}",
                    f"{b.stable:.1f}",
                    f"{b.peak_step:+d}",
                    b.protected,
                    b.candidate or "—",
                    b.verdict,
                )
                for b in self.bands
            ],
        )
        self.stack.addWidget(self.table)
        edges = []
        for (a, b), reason in d.edges.items():
            c, e = report.cells[a], report.cells[b]
            edges.append(
                (
                    reason,
                    c.rpm if c.rpm == e.rpm else f"{c.rpm}–{e.rpm}",
                    c.load if c.load == e.load else f"{c.load}–{e.load}",
                    f"{c.base} → {e.base}",
                    f"{e.base - c.base:+d}",
                    f"{e.new - c.new:+d}",
                    f"{c.visits} / {e.visits}",
                )
            )
        self.edges = _table(
            [
                "Proteção",
                "RPM",
                f"Carga ({tune.unit})",
                "VE de origem",
                "Δ original",
                "Δ proposto",
                "Visitas A / B",
            ],
            sorted(edges, key=lambda x: -abs(int(x[4]))),
        )
        self.edges.setColumnWidth(0, max(self.edges.columnWidth(0), 154))
        self.edges.setColumnWidth(1, max(self.edges.columnWidth(1), 106))
        self.stack.addWidget(self.edges)
        self.detail = _label("", "#ffb36b")
        root.addWidget(self.detail)
        footer = QHBoxLayout()
        root.addLayout(footer)
        footer.addWidget(_label("Nenhum eixo será movido. A malha tem 16 linhas e 16 colunas."))
        footer.addStretch()
        export = QPushButton("Exportar diagnóstico CSV")
        footer.addWidget(export)
        export.clicked.connect(self.export)
        close = QPushButton("Fechar")
        footer.addWidget(close)
        close.clicked.connect(self.accept)
        self.table.currentCellChanged.connect(self.describe_interval)
        self.heat.selected.connect(self.detail.setText)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.filtered.toggled.connect(self.refresh)
        self.mode.setCurrentIndex(0 if d.pressure else 2)
        self.refresh()

    def describe_interval(self, *_):
        b = self.bands[max(0, self.table.currentRow())]
        unit = self.report.tune.unit if b.axis == "RPM" else "RPM"
        self.detail.setText(
            f"Maior degrau do mapa original: {b.peak_step:+d} em {b.cross} {unit}.   /   {b.detail}"
        )

    def refresh(self, *_):
        d = self.report.distribution
        n = self.mode.currentIndex()
        self.filtered.setVisible(n < 2)
        self.stack.setCurrentIndex(max(0, n - 1))
        prefix = (
            "EXEMPLO   /   "
            if self.report.demo
            else ("SÓ DIAGNÓSTICO   /   " if self.report.warnings else "")
        )
        if n < 2:
            tune = self.report.tune
            self.heat.load(
                d.pressure if n == 0 else d.fuel,
                MAP_STEP if n == 0 else LOAD_STEP,
                "kPa" if n == 0 else tune.unit,
                self.filtered.isChecked(),
                tune.rpm,
                () if n == 0 and tune.itb else tune.load,
            )
            note = (
                "Em ITB, MAP não é o eixo da VE."
                if n == 0 and tune.itb
                else "Traços laranja: pontos do MSQ."
            )
            self.summary.setText(
                prefix
                + f"{self.heat.total:.1f} s   ·   250 RPM × {self.heat.step} {self.heat.unit}   ·   Mais claro = mais tempo. {note}"
                if self.heat.total
                else prefix + "Sem dados nesta camada."
            )
        elif n == 2:
            count = sum(b.candidate is not None for b in self.bands)
            self.summary.setText(
                prefix
                + f"Intervalos a investigar: {count}. Nem todo degrau exige mais pontos. Selecione uma linha para ver o motivo."
            )
            if self.table.currentRow() < 0:
                self.table.selectRow(0)
            self.describe_interval()
        else:
            self.summary.setText(
                prefix
                + f"{len(d.edges)} pares sem suavização entre vizinhos. O sinal de Δ vai do primeiro ponto para o segundo."
            )
            self.detail.setText(
                "Proteção preventiva: uma diferença pode ser funcional ou um erro. Compare os dois lados com dados repetidos."
                if d.edges
                else "Sem bordas ITB sinalizadas neste mapa."
            )

    def export(self):
        path = self.parent().destination("VE-resolucao", "csv")
        if path:
            try:
                export_resolution(self.report, path)
                self.detail.setText("Diagnóstico salvo: " + path.name)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Não foi possível exportar.", str(exc))
