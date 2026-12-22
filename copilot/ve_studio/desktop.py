"""Native, read-only TunerStudio companion for the M52. PT-BR operator UI."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .analysis import REGIONS, Session
from .axis_view import AxisDialog
from .demo import demo_tune, demonstration
from .guide_view import Guide
from .plan import problems, ranked, save_plan
from .review import candidate, export_csv
from .runner import Job
from .sources import Tune
from .workflow import Reading, Result, Welcome

INK = "#e8eef0"
GREY = "#99abb5"
MINT = "#69e3c4"
ORANGE = "#ffb36b"
BLUE = "#82bbff"
DARK = "#101418"
PALETTE = {
    "Reservado": ("#191e23", "#78848c"),
    "Sem dados": ("#222b32", "#b8c4cb"),
    "Coletando": ("#243d5c", BLUE),
    "Na meta": ("#15483f", MINT),
    "Revisar": ("#583626", ORANGE),
    "Proposta": ("#a3caff", "#0b2138"),
}
STYLE = """
QWidget { background:#101418; color:#e8eef0; font-size:13px; }
QWidget#panel, QFrame#panel { background:#171d22; border:1px solid #29343b; border-radius:8px; }
QLabel, QCheckBox {background:transparent; border:none;}
QPushButton, QComboBox {border:1px solid #35414a;border-radius:5px;background:#1d252c;
                        padding:8px 13px; font-weight:600;}
QPushButton:hover, QComboBox:hover {background:#2d3b44;color:white;}
QPushButton:checked {color:#69e3c4;border:1px solid #4a9a87;background:#183830;}
QPushButton#primary {background:#69e3c4;color:#102520;border:1px solid #69e3c4;}
QPushButton#primary:hover {background:#9af7de;}
QPushButton#stop {background:#ffb36b;color:#2b1908;}
QPushButton:disabled, QPushButton#primary:disabled {color:#68767f;background:#191e23;border-color:#28313a;}
QPushButton:focus,QComboBox:focus {border:1px solid #f6cb91;}
QToolTip {background:#253239; color:white; padding:6px;}
QScrollArea {border:none;}
QScrollBar:vertical {width:10px;background:#191e23;}
QScrollBar::handle:vertical {background:#586671;min-height:22px;}
QComboBox QAbstractItemView {background:#1d252c;selection-background-color:#305682;}
"""
CENTER = Qt.AlignmentFlag.AlignCenter


def label(text="", size=13, color=INK, weight=400, wrap=False):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setWordWrap(wrap)
    w.setStyleSheet(f"color:{color}; font-size:{size}px; font-weight:{weight};")
    return w


def row(parent, gap=8):
    layout = QHBoxLayout()
    layout.setSpacing(gap)
    parent.addLayout(layout)
    return layout


def button(layout, text, callback, role=""):
    w = QPushButton(text)
    w.setObjectName(role)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    w.clicked.connect(callback)
    layout.addWidget(w)
    return w


def panel(parent, margin=14, stretch=0):
    frame = QFrame()
    frame.setObjectName("panel")
    parent.addWidget(frame, stretch)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(8)
    return layout


def pct(val, signed=False):
    if val is None:
        return "—"
    return (f"{val:+.1f}%" if signed else f"{val:.1f}%").replace(".", ",")


def font(px, bold=False):
    f = QFont(
        "Menlo"
        if sys.platform == "darwin"
        else ("Consolas" if sys.platform == "win32" else "DejaVu Sans Mono")
    )
    f.setPixelSize(px)
    f.setBold(bold)
    return f


class Matrix(QWidget):
    picked = Signal(int)

    def __init__(self):
        super().__init__()
        self.report = None
        self.selected = 85
        self.layer = 0
        self.zone = None
        self.setMinimumSize(645, 304)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Mapa VE. Use as setas para consultar uma célula.")

    def geometry_grid(self):
        return (self.width() - 45) / 16, (self.height() - 33) / 16

    def mousePressEvent(self, event):
        dx, dy = self.geometry_grid()
        x, y = int((event.position().x() - 43) // dx), int(event.position().y() // dy)
        if 0 <= x < 16 and 0 <= y < 16:
            self.picked.emit(16 * (15 - y) + x)

    def keyPressEvent(self, event):
        steps = {
            Qt.Key.Key_Left: (0, -1),
            Qt.Key.Key_Right: (0, 1),
            Qt.Key.Key_Up: (1, 0),
            Qt.Key.Key_Down: (-1, 0),
        }
        if event.key() not in steps:
            return super().keyPressEvent(event)
        i, j = divmod(self.selected, 16)
        di, dj = steps[event.key()]
        if 0 <= i + di < 16 and 0 <= j + dj < 16:
            self.picked.emit((i + di) * 16 + j + dj)

    def paintEvent(self, event):
        if not self.report:
            return
        p = QPainter(self)
        dx, dy = self.geometry_grid()
        digits = min(14, max(10, int(dx / 3.8)), int(dy * 0.65))
        p.setFont(font(min(12, digits)))
        r0, c0 = divmod(self.selected, 16)
        for col, rpm in enumerate(self.report.tune.rpm):
            p.setPen(QColor(INK if col == c0 else GREY))
            p.drawText(QRectF(43 + col * dx, 16 * dy + 3, dx, 24), CENTER, str(rpm))
        for r, load in enumerate(self.report.tune.load):
            p.setPen(QColor(INK if r == r0 else GREY))
            p.drawText(QRectF(0, (15 - r) * dy, 38, dy), CENTER, str(load))
        p.setPen(QColor(MINT))
        p.drawText(QRectF(0, 16 * dy + 3, 40, 24), CENTER, "RPM")
        p.setFont(font(digits, True))
        for c in self.report.cells:
            y, x = divmod(c.index, 16)
            box = QRectF(43 + x * dx + 1, (15 - y) * dy + 1, dx - 2, dy - 2)
            bg, fg = PALETTE[c.state]
            if self.layer == 1:
                value = (
                    f"{c.new - c.base:+d}"
                    if c.new != c.base
                    else ("0" if c.state == "Na meta" else "·")
                )
                if c.new != c.base:
                    bg, fg = ("#a7d6ff", "#071b2d") if c.new > c.base else ("#f1b880", "#391e05")
            elif self.layer == 2:
                value = str(c.visits) if c.visits else "·"
            elif self.layer == 3:
                value = str(c.seen) if c.seen < 10000 else "9k+"
                if c.seen:
                    bg, fg = ("#324864" if c.seen < 50 else "#346c70"), INK
            elif self.layer == 4:
                value = str(c.new)
            else:
                value = str(c.base)
            p.setOpacity(0.24 if self.zone and c.zone != self.zone else 1.0)
            p.fillRect(box, QColor(bg))
            p.setPen(QColor(fg))
            p.drawText(box, CENTER, value)
            if c.state == "Revisar":
                p.fillRect(QRectF(box.right() - 5, box.top() + 2, 3, 3), QColor(ORANGE))
            if c.index == self.selected:
                p.setOpacity(1.0)
                p.setPen(QPen(QColor("#ffffff"), 2))
                p.drawRect(box.adjusted(1, 1, -1, -1))
        p.end()


class Plot(QWidget):
    def __init__(self):
        super().__init__()
        self.series = []
        self.setMinimumHeight(86)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(32, 12, self.width() - 48, self.height() - 40)
        p.setFont(font(11))
        for n in range(6):
            y = box.bottom() - box.height() * n / 5
            x = box.left() + box.width() * n / 5
            p.setPen(QPen(QColor("#303d44"), 1))
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
            p.setPen(QColor(GREY))
            p.drawText(QRectF(0, y - 10, 29, 20), CENTER, str(n * 20))
            p.drawText(QRectF(x - 16, box.bottom() + 3, 32, 20), CENTER, str(n * 20))
        p.setPen(QPen(QColor(GREY), 1, Qt.PenStyle.DashLine))
        p.drawLine(box.bottomLeft(), box.topRight())
        path = QPolygonF(
            [
                QPointF(box.left() + box.width() * x / 100, box.bottom() - box.height() * y / 100)
                for x, y in self.series
            ]
        )
        p.setPen(QPen(QColor(MINT), 2.5))
        p.drawPolyline(path)
        p.setBrush(QColor(DARK))
        for point in path:
            p.drawEllipse(point, 4, 4)
        p.end()


class ReaderThread(QThread):
    frame = Signal(object)

    def __init__(self, job):
        super().__init__()
        self.job = job
        self.result = self.error = None

    def run(self):
        try:
            self.result = self.job.run(self.frame.emit)
        except Exception as exc:  # noqa: BLE001 - no partial results may escape the worker
            self.error = str(exc) or "Não foi possível interpretar o log."


class Studio(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("M52 Co-Pilot   /   Acerto guiado")
        self.paths = ()
        self.setAcceptDrops(True)
        available = self.screen().availableGeometry()
        self.resize(min(1280, available.width()), min(810, available.height() - 55))
        self.setMinimumSize(min(1080, available.width()), min(690, available.height() - 55))
        self.job_thread = None
        self.report = None
        self.tune = None
        self.setStyleSheet(STYLE)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.setCentralWidget(scroll)
        self.shell = QStackedWidget()
        scroll.setWidget(self.shell)
        self.welcome = Welcome(self)
        self.shell.addWidget(self.welcome)
        page = QWidget()
        self.shell.addWidget(page)
        root = QVBoxLayout(page)
        root.setContentsMargins(16, 8, 16, 8)
        root.setSpacing(4)
        bar = row(root, 10)
        bar.addWidget(label("///", 25, ORANGE, 900))
        bar.addWidget(label("M52 CO-PILOT", 18, INK, 750))
        bar.addWidget(label("/  ITB", 14, GREY, 600))
        bar.addStretch()
        self.example = button(bar, "Treinar", self.train)
        self.open_map = button(bar, "1   Abrir mapa MSQ", self.choose_map)
        self.logs = button(bar, "2   Analisar logs", lambda: self.choose_logs(False))
        self.logs.setToolTip(
            "Selecione todas as gravações do mesmo mapa de uma vez. Substitui a sessão anterior."
        )
        self.follow = button(bar, "Ao vivo por log", lambda: self.choose_logs(True))
        self.follow.setToolTip(
            "Antes de sair, abra o arquivo em gravação no TunerStudio. Não é uma conexão com a ECU."
        )
        self.arm = button(bar, "Próximo MLG", self.next_log)
        self.arm.setToolTip(
            "Selecione DataLogs antes de iniciar uma gravação. Acompanha somente o primeiro MLG novo."
        )
        self.stop = button(bar, "Encerrar leitura", self.finish, "stop")
        self.badge = label("", 12, ORANGE, 700)
        self.context = label("", 13, GREY, 500)
        self.context.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        strip = row(root, 16)
        strip.addWidget(self.badge)
        strip.addWidget(self.context, 1)
        strip.addWidget(label("SEM ACESSO À ECU", 11, MINT, 700))
        self.stats = QWidget()
        root.addWidget(self.stats)
        stats = QHBoxLayout(self.stats)
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setSpacing(22)
        self.metrics = []
        for title in [
            "AMOSTRAS ACEITAS",
            "NA META  /  ELEGÍVEIS",
            "PROPOSTAS  VE",
            "ERRO NA ÚLTIMA VISITA   /   ATUAL → ESTIMADO",
        ]:
            col = QVBoxLayout()
            col.setSpacing(2)
            stats.addLayout(col, 1 if len(self.metrics) < 3 else 2)
            col.addWidget(label(title, 11, GREY, 600))
            number = label("", 24, MINT if self.metrics else INK, 650)
            col.addWidget(number)
            self.metrics.append(number)
        nav = row(root)
        self.guide_btn = button(nav, "Roteiro", lambda: self.go(3))
        self.plan_btn = button(nav, "Plano de acerto", lambda: self.go(0))
        self.map_btn = button(nav, "Mapa e detalhes", lambda: self.go(1))
        for btn in (self.plan_btn, self.map_btn, self.guide_btn):
            btn.setCheckable(True)
        self.notice = label("", 13, ORANGE, 500, True)
        nav.addWidget(self.notice, 1)
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        self.results = Result()
        self.results.request.connect(self.perform)
        self.results.focus_point.connect(self.show_cell)
        self.pages.addWidget(self.results)
        self.reading = Reading()
        map_page = QWidget()
        self.pages.addWidget(map_page)
        self.pages.addWidget(self.reading)
        self.guide = Guide(self)
        self.pages.addWidget(self.guide)
        body = QHBoxLayout(map_page)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(12)
        main = panel(body, 12, 1)
        header = row(main)
        self.head = label("VE  /  16 × 16", 15, INK, 650)
        header.addWidget(self.head)
        header.addStretch()
        self.area = QComboBox()
        self.area.addItems(["Mapa inteiro", *REGIONS])
        self.area.currentIndexChanged.connect(self.switch_area)
        self.layer = QComboBox()
        self.layer.addItems(
            ["VE original", "Δ pontos VE", "Visitas estáveis", "Registros brutos", "VE proposta"]
        )
        self.layer.currentIndexChanged.connect(self.switch_layer)
        header.addWidget(self.area)
        header.addWidget(self.layer)
        self.matrix = Matrix()
        self.matrix.setToolTip("Clique para ver o motivo da classificação. Use as setas para navegar.")
        self.matrix.picked.connect(self.pick)
        main.addWidget(self.matrix, 1)
        legend = row(main, 12)
        for key, (bg, fg) in PALETTE.items():
            legend.addWidget(label("■  " + key, 11, bg if key == "Proposta" else fg, 600))
        legend.addStretch()
        self.caption = label("", 12, GREY, 400, True)
        main.addWidget(self.caption)
        inspector = QFrame()
        inspector.setFixedWidth(340)
        inspector.setObjectName("panel")
        body.addWidget(inspector)
        side = QVBoxLayout(inspector)
        side.setContentsMargins(14, 14, 14, 14)
        tabs = row(side, 5)
        self.stack = QStackedWidget()
        self.tabs = []
        for i, name in enumerate(["Célula", "Sessão", "TPS / Ignição"]):
            tab = button(tabs, name, lambda checked=False, n=i: self.tab(n))
            tab.setCheckable(True)
            self.tabs.append(tab)
        side.addWidget(self.stack, 1)
        pages = []
        for i in range(3):
            holder = QWidget()
            holder.setStyleSheet("background:#171d22;")
            layout = QVBoxLayout(holder)
            layout.setContentsMargins(4, 8, 4, 4)
            layout.setSpacing(9)
            self.stack.addWidget(holder)
            pages.append(layout)
        a, b, c = pages
        self.coord = label("", 18, INK, 650)
        self.state = label("", 13, MINT, 650)
        self.proposal = label("", 26, INK, 700)
        self.evidence = label("", 13, GREY, 450, True)
        self.detail = label("", 13, INK, 450, True)
        for w in [self.coord, self.state, self.proposal, self.evidence, self.detail]:
            a.addWidget(w)
        a.addStretch()
        self.next_btn = button(a, "Próxima proposta   →", self.next_proposal)
        self.areas = label("", 13, INK, 500, True)
        self.diagnosis = label("", 13, GREY, 450, True)
        self.notes = label("", 12, ORANGE, 500, True)
        b.addWidget(label("REGIÕES   /   NA META + PROPOSTAS", 11, MINT, 650))
        b.addWidget(self.areas)
        b.addWidget(label("PRINCIPAIS DESCARTES", 11, MINT, 650))
        b.addWidget(self.diagnosis)
        b.addWidget(self.notes)
        b.addStretch()
        self.plot = Plot()
        self.curve = label("", 12, GREY, 450, True)
        self.ignition = label("", 12, INK, 450, True)
        c.addWidget(label("TPS   /   ENTRADA → SAÍDA (%)", 11, MINT, 700))
        c.addWidget(self.plot, 1)
        c.addWidget(self.curve)
        c.addWidget(label("IGNIÇÃO   /   APENAS AUDITORIA", 11, MINT, 700))
        c.addWidget(self.ignition)
        footer = row(root)
        footer.addWidget(
            label("Revise com o carro parado. Nenhuma gravação automática.", 12, GREY, 500, True), 1
        )
        self.axes_btn = button(footer, "Resolução e degraus", self.show_axes)
        self.export = button(footer, "Dados CSV", self.save_report)
        self.save_text = button(footer, "Salvar plano TXT", self.save_text_plan)
        self.copy = button(footer, "Revisar cópia MSQ", self.save_candidate, "primary")
        self.shell.setCurrentIndex(0)

    def perform(self, command):
        actions = {
            "why": self.results.explain,
            "map": self.choose_map,
            "logs": lambda: self.choose_logs(False),
            "cell": self.results.jump,
            "add": lambda: self.choose_logs(False, add=True),
            "copy": self.save_candidate,
            "axes": self.show_axes,
        }
        if not self.job_thread and command in actions:
            actions[command]()

    def go(self, index):
        if self.job_thread and index == 0:
            index = 2
        self.pages.setCurrentIndex(index)
        self.guide_btn.setChecked(index == 3)
        self.stats.setVisible(index != 3)
        if index != 3:
            self.guide.radio.stop()
            if self.guide.timer.isActive():
                self.guide.toggle_play()
        else:
            self.guide.redraw()
        self.plan_btn.setChecked(index in (0, 2))
        self.map_btn.setChecked(index == 1)
        self.copy.setVisible(index == 1 and self.copy.isEnabled())
        self.centralWidget().verticalScrollBar().setValue(0)

    def show_cell(self, k):
        self.area.setCurrentIndex(0)
        self.layer.setCurrentIndex(0)
        self.pick(k)
        self.go(1)

    def save_text_plan(self):
        if self.job_thread or not self.save_text.isEnabled():
            return
        path = self.destination("Plano-VE", "txt")
        if path:
            try:
                save_plan(self.report, path, guide=None if self.report.demo else self.guide.journey)
                self.notice.setText("Plano salvo: " + path.name)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Não foi possível salvar o plano.", str(exc))

    def tab(self, n):
        self.stack.setCurrentIndex(n)
        for i, w in enumerate(self.tabs):
            w.setChecked(i == n)

    def switch_area(self, n):
        self.matrix.zone = REGIONS[n - 1] if n else None
        if self.report:
            targets = [c for c in self.report.cells if not n or c.zone == self.matrix.zone]
            if targets:
                self.pick(next((c.index for c in targets if c.new != c.base), targets[0].index))
            self.refresh_caption()
            self.matrix.update()

    def switch_layer(self, n):
        self.matrix.layer = n
        self.refresh_caption()
        self.matrix.update()

    def pick(self, k):
        self.matrix.selected = k
        self.matrix.update()
        self.tab(0)
        self.inspect()

    def next_proposal(self):
        ids = [
            k
            for k in self.report.changed
            if not self.matrix.zone or self.report.cells[k].zone == self.matrix.zone
        ]
        if ids:
            self.pick(next((k for k in ids if k > self.matrix.selected), ids[0]))

    def inspect(self):
        c = self.report.cells[self.matrix.selected]
        self.coord.setText(f"{c.rpm} RPM    /    {c.load} {self.tune.unit}")
        self.state.setText(
            c.zone + "   ·   " + c.state.upper() if c.zone != c.state else c.state.upper()
        )
        self.proposal.setText(
            f"{c.base}  →  {c.new}   {pct(c.delta, True)}"
            if c.new != c.base
            else f"{c.base}   /   manter"
        )
        self.evidence.setText(
            f"{c.seen} registros próximos  ·  {c.count} aceitos\n{c.visits} visitas válidas  ·  {c.seconds:.1f} s\n\n"
            f"Erro com EGO     {pct(c.error, True)}\nAmplitude     {pct(c.spread).replace('%', ' pp')}\n"
            f"Última visita     {pct(c.before)} → {pct(c.after)}"
        )
        boundaries = sum(c.index in edge for edge in self.report.distribution.edges)
        note = f"\n{boundaries} borda(s) ITB sem suavização entre vizinhos." if boundaries else ""
        self.detail.setText(c.reason + note)
        ids = [
            i
            for i in self.report.changed
            if not self.matrix.zone or self.report.cells[i].zone == self.matrix.zone
        ]
        self.next_btn.setVisible(bool(ids) and (len(ids) > 1 or c.index not in ids))

    def refresh_caption(self):
        if self.report is None:
            return
        zone = self.matrix.zone
        ok, change, total = self.report.progress(zone)
        if self.matrix.layer == 3:
            msg = "Presença no log, inclusive trechos descartados. Não significa que a célula foi validada."
        elif self.matrix.layer == 1:
            msg = "Azul: adicionar VE  ·  Laranja: retirar VE  ·  Ponto: sem proposta  ·  Valores em pontos, não em %."
        elif zone == "Reservado":
            msg = "Somente observação. Use dinamômetro instrumentado para alta carga e potência."
        else:
            msg = f"{ok} de {total} na meta  ·  {change} propostas para conferir  ·  {total - change - ok} pendentes  /  Selecione uma célula."
        self.caption.setText(msg)

    def render(self, report):
        self.report = self.matrix.report = report
        self.tune = tune = report.tune
        active = self.job_thread is not None
        demo = report.demo
        self.head.setText("VE   /   " + ("ITB  %" if tune.itb else "MAP  kPa"))
        self.badge.setText(
            "EXEMPLO SIMULADO" if demo else ("LEITURA EM CURSO" if active else "REVISÃO LOCAL")
        )
        source = report.source or (self.job_thread.job.current_file if active else "")
        self.context.setText(
            f"{tune.path.name}   /   {tune.version}    ·    "
            + (source or "Escolha um log do mesmo mapa.")
        )
        self.context.setToolTip(self.context.text())
        ok, change, total = report.progress()
        values = (
            f"{report.accepted} / {report.total}",
            f"{ok} / {total}",
            str(change),
            (f"{pct(report.before)}  →  {pct(report.after)}" if change else "—"),
        )
        for w, v in zip(self.metrics, values):
            w.setText(v)
        if active:
            follow = self.job_thread.job.follow
            tick = report.guide.liveness
            if tick != self._last_count:
                self._last_count, self._last_update = tick, monotonic()
            if follow and report.at_tail and report.total:
                if self._tail_count is None:
                    self._tail_count = tick
                self._advancing = tick > self._tail_count
            age = int(monotonic() - self._last_update)
            self.reading.refresh(report, follow, age, self._advancing)
            if self.stop.isEnabled():
                self.stop.setText(
                    "Cancelar espera"
                    if report.waiting_for_log
                    else ("Encerrar leitura" if follow else "Cancelar")
                )
            self.notice.setText(
                ("Somente diagnóstico   /   " + problems(report)[0])
                if problems(report)
                else (
                    "Resultados provisórios  /  sem escrita na ECU"
                    if age < 4 or report.waiting_for_log
                    else "Sem atualização do arquivo • confira a gravação ao estacionar"
                )
            )
        self.plan_btn.setText("Leitura do log" if active else "Plano de acerto")
        self.areas.setText(
            "\n".join(
                f"{z}     {a} + {b} de {n}" for z in REGIONS[:-1] for a, b, n in [report.progress(z)]
            )
            + f"\nReservadas     {256 - total} de 256"
        )
        self.diagnosis.setText(
            "\n".join(f"{n}   {reason}" for reason, n in report.reasons.most_common(5))
            or "Ainda sem descartes."
        )
        peak = f"CLT máx. {report.peak_clt:.1f} °C" if report.peak_clt is not None else ""
        self.notes.setText(
            "\n".join([peak, problems(report)[0]] if problems(report) else [peak, report.next_review()])
        )
        self.plot.series = list(zip(tune.tps_x, tune.tps_y))
        self.plot.update()
        gains = [
            (b - a) / (y - x)
            for x, y, a, b in zip(tune.tps_x, tune.tps_x[1:], tune.tps_y, tune.tps_y[1:])
        ]
        idx = gains.index(max(gains))
        readings = "   ·   ".join(
            f"{rpm:g} rpm: {tps:.1f}/{ref:g}%" for rpm, _, tps, ref in report.switchpoints
        )
        self.curve.setText(
            ("Curva ativa" if tune.nonlinear else "Curva desativada")
            + f"   ·   {max(gains):.1f}× entre {tune.tps_x[idx]:g} e {tune.tps_x[idx + 1]:g}%."
            + (" Atenção: saída não crescente." if min(gains) <= 0 else "")
            + "\nO TPS do log já é processado. Não altere a curva durante o estudo da VE."
            + ("\nTransição ITB, mediana/referência: " + readings if readings else "")
        )
        self.ignition.setText(
            f"Knock no MSQ: {tune.knock_mode}. {len(report.spark_issues)} pontos acima de 28° com carga ≥ 85."
            + (f" Primeiro: {report.spark_issues[0][0]:g} RPM." if report.spark_issues else "")
            + "\nSem medida de torque e detonação não se determina o avanço ideal."
        )
        self.open_map.setEnabled(not active)
        self.example.setEnabled(not active and not self.guide.exercise)
        self.logs.setEnabled(not active and not demo)
        self.follow.setEnabled(not active and not demo)
        self.stop.setVisible(active)
        self.axes_btn.setEnabled(not active)
        self.export.setEnabled(not active and bool(report.total))
        self.save_text.setEnabled(not active and bool(report.total))
        self.export.setVisible(self.export.isEnabled())
        self.save_text.setVisible(self.save_text.isEnabled())
        self.follow.setVisible(not demo and not active)
        self.arm.setVisible(not demo and not active)
        self.logs.setVisible(not demo and not active)
        self.example.setVisible(not self.guide.exercise and not active)
        self.open_map.setVisible(not active)
        self.axes_btn.setVisible(not active)
        if not active:
            self.results.populate(report)
            issues = problems(report)
            if issues:
                self.notice.setText("Somente diagnóstico   /   " + issues[0])
            elif demo:
                self.notice.setText("Simulação • sem gravação")
            elif not report.total:
                self.notice.setText("Mapa pronto  /  escolha o log")
            else:
                self.notice.setText(
                    f"Análise concluída  •  {report.total} registros  •  {len(self.paths)} "
                    + ("arquivo" if len(self.paths) == 1 else "arquivos")
                )
        self.copy.setEnabled(
            not active
            and report.finalized
            and not demo
            and bool(change)
            and not report.warnings
            and not report.spark_issues
        )
        self.copy.setVisible(self.pages.currentIndex() == 1 and self.copy.isEnabled())
        self.refresh_caption()
        self.inspect()
        self.matrix.update()
        self.guide.refresh(
            report,
            active,
            active and follow,
            active and follow and self._advancing and report.at_tail and age < 4,
        )
        if self.guide.exercise:
            for w in (self.save_text, self.export, self.copy, self.axes_btn):
                w.hide()
                w.setEnabled(False)
            self.notice.setText("Treino acelerado • sem ECU e sem exportação")

    def reset_view(self):
        self.area.setCurrentIndex(0)
        self.layer.setCurrentIndex(0)
        self.tab(0)

    def train(self):
        self.guide.train()

    def demo(self):
        self.guide.detach()
        self.paths = ()
        self.shell.setCurrentIndex(1)
        s = Session(demo_tune(), demo=True)
        s.start_log("3 passagens sintéticas", s.tune.version)
        for sample in demonstration(s.tune):
            s.observe(sample)
        self.render(s.fit())
        self.reset_view()
        self.pick(ranked(self.report)[0].index)
        self.go(0)

    def choose_map(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Mapa salvo no TunerStudio", "", "Mapas (*.msq *.MSQ)"
        )
        if path:
            self.load_map(path)

    def load_map(self, path):
        try:
            fresh = Session(Tune.read(path)).fit()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(
                self,
                "Mapa não carregado",
                f"{Path(path).name}: {exc}\n\nSalve uma cópia completa do projeto M52 no TunerStudio. O arquivo anterior não foi trocado.",
            )
            return False
        self.paths = ()
        self.shell.setCurrentIndex(1)
        self.guide.real()
        self.render(fresh)
        self.reset_view()
        self.pick(0)
        self.tab(1)
        self.go(3)
        return True

    def dragEnterEvent(self, event):
        if (
            not self.job_thread
            and event.mimeData().hasUrls()
            and all(u.isLocalFile() for u in event.mimeData().urls())
        ):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.job_thread:
            return
        files = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        maps = [p for p in files if p.suffix.lower() == ".msq"]
        logs = [p for p in files if p.suffix.lower() in (".mlg", ".msl", ".csv")]
        if (
            not files
            or len(maps) > 1
            or len(maps) + len(logs) != len(files)
            or (not maps and (not self.report or self.report.demo))
        ):
            QMessageBox.warning(
                self,
                "Arquivos não carregados",
                "Arraste um MSQ completo e os logs MLG, MSL ou CSV do mesmo mapa.",
            )
            return
        if maps and not self.load_map(maps[0]):
            return
        if logs:
            self.import_logs(logs, False)
        event.acceptProposedAction()

    def next_log(self):
        if self.job_thread or not self.report or self.report.demo:
            return
        directory = self.tune.path.parent / "DataLogs"
        name = QFileDialog.getExistingDirectory(
            self,
            "Pasta onde o TunerStudio criará o próximo MLG",
            str(directory if directory.is_dir() else directory.parent),
        )
        if not name:
            return
        try:
            if Tune.read(self.tune.path) != self.tune:
                raise ValueError("O MSQ mudou. Abra o mapa novamente.")
            self.start_job(Job.next_recording(self.tune, name), preserve=True)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Não foi possível iniciar o acompanhamento", str(exc))

    def choose_logs(self, follow, add=False):
        filters = "Logs TunerStudio (*.mlg *.msl *.csv *.MLG *.MSL *.CSV)"
        parent = self.tune.path.parent
        start = str(parent / "DataLogs" if (parent / "DataLogs").is_dir() else parent)
        if follow:
            path, _ = QFileDialog.getOpenFileName(
                self, "Escolha o log que já está sendo gravado", start, filters
            )
            paths = [path] if path else []
        else:
            paths, _ = QFileDialog.getOpenFileNames(
                self, "Logs do mesmo mapa (processados por nome)", start, filters
            )
        if paths:
            self.import_logs(paths, follow, add)

    def import_logs(self, paths, follow=False, add=False):
        if self.job_thread or not self.report or self.report.demo:
            return
        try:
            if Tune.read(self.tune.path) != self.tune:
                raise ValueError("Seu MSQ mudou. Selecione a versão usada na gravação.")
            files = tuple(dict.fromkeys(Path(p).resolve() for p in paths))
            if add:
                files = tuple(dict.fromkeys((*self.paths, *files)))
                if len(files) == len(self.paths):
                    raise ValueError(
                        "Esses logs já estão na sessão. Selecione outra gravação do mesmo mapa."
                    )
            self.start_job(Job(self.tune, files, follow), preserve=add)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Sessão não iniciada", str(exc))

    def start_job(self, job, *, preserve=False):
        self.guide.real()
        self._prior = (
            (self.paths, self.report) if preserve and self.report and self.report.finalized else None
        )
        self._last_count, self._last_update = 0, monotonic()
        self._advancing = False
        self._tail_count = None
        self.shell.setCurrentIndex(1)
        self.job_thread = ReaderThread(job)
        self.reset_view()
        self.go(3 if job.follow else 2)
        self.render(job.session.fit())
        self.tab(1)
        self.stop.setEnabled(True)
        self.stop.setText("Encerrar leitura" if job.follow else "Cancelar")
        self.job_thread.frame.connect(self.progress_frame)
        self.job_thread.finished.connect(self.finished)
        self.job_thread.start()

    def progress_frame(self, report):
        if self.sender() is self.job_thread and self.job_thread is not None:
            self.render(report)

    def finish(self):
        worker = self.job_thread
        if worker:
            self.stop.setEnabled(False)
            self.stop.setText("Finalizando…")
            (worker.job.stop if worker.job.follow else worker.job.cancel).set()

    def finished(self):
        worker = self.job_thread
        self.job_thread = None
        prior, self._prior = self._prior, None
        if worker.result is None and prior:
            self.paths, report = prior
            self.render(report)
            self.go(0)
            message = "Não adicionei os novos logs. O plano anterior foi mantido."
            self.notice.setText(message)
            if worker.error:
                QMessageBox.warning(
                    self,
                    "Plano anterior mantido",
                    f"{worker.job.current_file}: {worker.error}\n\n{worker.job.recovery(worker.error)}\n\n{message}",
                )
            worker.deleteLater()
            return
        self.paths = worker.job.paths if worker.result else ()
        self.render(worker.result or Session(self.tune).fit())
        self.go(3 if worker.job.follow and worker.result else 0)
        if worker.error:
            self.results.title.setText("Não foi possível analisar estes arquivos")
            self.results.message.setText(worker.error)
            self.results.section.setText("COMO CORRIGIR")
            self.results.no_rows.setText(worker.job.recovery(worker.error))
            self.results.side_title.setText("Arquivo em análise")
            self.results.values.setText(worker.job.current_file)
            self.results.advice.setText(
                "Nenhum resultado parcial foi liberado. Corrija a seleção e tente novamente."
            )
            self.results.primary.setText("Escolher outros logs")
            self.notice.setText("Análise interrompida • nenhuma alteração salva")
        elif not worker.result:
            self.notice.setText("Análise cancelada. Escolha outro log.")
        elif self.results.current is not None:
            self.pick(self.results.current.index)
        worker.deleteLater()

    def closeEvent(self, event):
        self.guide.detach()
        if self.job_thread:
            self.job_thread.job.cancel.set()
            self.job_thread.job.stop.set()
            if not self.job_thread.wait(2000):
                event.ignore()
                return
        event.accept()

    def destination(self, name, suffix):
        dialog = QFileDialog(self, "Salvar novo arquivo fora do projeto ativo", str(Path.home()))
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setOption(QFileDialog.Option.DontConfirmOverwrite)
        dialog.setDefaultSuffix(suffix)
        dialog.setNameFilter(f"{suffix.upper()} (*.{suffix})")
        dialog.selectFile(f"{name}-{datetime.now():%Y%m%d-%H%M%S}.{suffix}")
        while dialog.exec():
            path = Path(dialog.selectedFiles()[0])
            if not path.exists() and path.name.lower() != "currenttune.msq":
                return path
            QMessageBox.warning(
                self, "Arquivo protegido", "Escolha um nome novo. O original nunca é substituído."
            )
        return None

    def show_axes(self):
        if not self.job_thread:
            AxisDialog(self.report, self).exec()

    def save_report(self):
        if self.job_thread or not self.export.isEnabled():
            return
        path = self.destination("VE-estudo", "csv")
        if path:
            try:
                export_csv(self.report, path)
                self.notice.setText("Relatório salvo: " + Path(path).name)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Não foi possível salvar. Use um novo nome.", str(exc))

    def save_candidate(self):
        if self.job_thread or not self.copy.isEnabled():
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Proposta para avaliação em bancada")
        layout = QVBoxLayout(dlg)
        layout.addWidget(label("Somente a VE muda. Nenhuma gravação na ECU.", 16, MINT, 650))
        view = QScrollArea()
        view.setWidgetResizable(True)
        view.setMinimumSize(490, 210)
        changes = [self.report.cells[k] for k in self.report.changed]
        detail = label(
            "\n".join(
                f"{c.rpm} RPM   /   {c.load} {self.tune.unit}      {c.base} → {c.new}     {pct(c.delta, True)}"
                for c in changes
            )
        )
        detail.setFont(font(13))
        view.setWidget(detail)
        layout.addWidget(view)
        checks = [
            QCheckBox(t)
            for t in (
                "Carro parado, sessão encerrada e mapa original salvo.",
                "Mesma calibração em todos os logs, sem VEAL ou edição simultânea.",
                "Wideband e alvos conferidos na mesma escala. Revisei as alterações.",
            )
        ]
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText("Salvar cópia para revisão")
        save.setEnabled(False)
        for check in checks:
            layout.addWidget(check)
            check.toggled.connect(lambda: save.setEnabled(all(w.isChecked() for w in checks)))
        layout.addWidget(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if not dlg.exec() or not all(w.isChecked() for w in checks):
            return
        path = self.destination("VE-REVISAR", "msq")
        if path:
            try:
                candidate(self.report, path, confirmed=True)
                self.notice.setText(
                    "Cópia para revisão salva. Compare offline e valide em bancada antes de qualquer uso."
                )
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Cópia não aprovada. Use um nome novo.", str(exc))


def main():
    app = QApplication(sys.argv)
    studio = Studio()
    studio.show()
    sys.exit(app.exec())
