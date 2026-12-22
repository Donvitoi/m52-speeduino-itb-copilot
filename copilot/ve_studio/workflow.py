"""Qt views for the three operator questions: what happened, why, what next?"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .coach import SCALE, lam
from .plan import (
    action_for,
    explanation,
    finding,
    location,
    make_plan,
    pct,
    problems,
    ranked,
)

TEXT = "#ebf1f5"
MUTED = "#acbec9"
MINT = "#69e3c4"
AMBER = "#ffbe7d"


def text(value="", size=14, color=TEXT, weight=450):
    w = QLabel(value)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setWordWrap(True)
    w.setStyleSheet(f"background:transparent;color:{color};font-size:{size}px;font-weight:{weight};")
    return w


def link(value, fn, primary=False):
    btn = QPushButton(value)
    if primary:
        btn.setObjectName("primary")
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.clicked.connect(fn)
    return btn


def block(parent, stretch=0):
    frame = QFrame()
    frame.setObjectName("panel")
    parent.addWidget(frame, stretch)
    layout = QVBoxLayout(frame)
    layout.setSpacing(10)
    layout.setContentsMargins(16, 15, 16, 15)
    return layout


class Welcome(QWidget):
    def __init__(self, desk):
        super().__init__()
        root = QVBoxLayout(self)
        root.setContentsMargins(60, 24, 60, 24)
        root.setSpacing(14)
        root.addStretch()
        root.addWidget(text("M52   /   CO-PILOT     •     ITB", 14, MINT, 700))
        root.addWidget(text("Do primeiro sensor à revisão do mapa.", 31, TEXT, 700))
        root.addWidget(
            text(
                "Treine as seis fases sem conectar o carro ou abra o seu MSQ para acompanhar uma gravação.",
                16,
                MUTED,
            )
        )
        steps = QHBoxLayout()
        steps.setSpacing(14)
        root.addLayout(steps)
        for number, title, detail in [
            ("01", "Mapa do motor", "Cópia completa do TunerStudio (.msq). Não use um mapa parcial."),
            (
                "02",
                "Dados da sessão",
                "Selecione logs salvos ou acompanhe um arquivo em gravação no TunerStudio.",
            ),
            (
                "03",
                "Plano de acerto",
                "Confira mudanças de VE, motivos de descarte e o que medir de novo.",
            ),
        ]:
            col = block(steps, 1)
            col.addWidget(text(number, 15, AMBER, 650))
            col.addWidget(text(title, 17, TEXT, 650))
            col.addWidget(text(detail, 14, MUTED))
            col.addStretch()
        buttons = QHBoxLayout()
        root.addLayout(buttons)
        self.open = link("Abrir mapa MSQ", desk.choose_map, True)
        buttons.addWidget(self.open)
        self.training = link("Treinar as 6 fases", desk.train)
        buttons.addWidget(self.training)
        self.example = link("Exemplo de proposta VE", desk.demo)
        buttons.addWidget(self.example)
        buttons.addStretch()
        root.addWidget(text("Atalho: arraste o MSQ e os logs juntos para esta janela.", 14, MINT))
        root.addStretch()
        root.addWidget(
            text(
                "O TunerStudio controla a USB. Esta janela só lê arquivos e cria cópias para revisão. Não opere a tela dirigindo.",
                13,
                MUTED,
            )
        )


class Result(QWidget):
    request = Signal(str)
    focus_point = Signal(int)

    def __init__(self):
        super().__init__()
        self.rows = []
        self.plan = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)
        summary = block(root)
        line = QHBoxLayout()
        summary.addLayout(line)
        self.title = text("", 21, TEXT, 700)
        line.addWidget(self.title, 1)
        self.primary = link("", lambda: self.request.emit(self.plan.command), True)
        line.addWidget(self.primary)
        self.message = text("", 14, MUTED)
        summary.addWidget(self.message)
        mid = QHBoxLayout()
        mid.setSpacing(12)
        root.addLayout(mid, 1)
        left = block(mid, 1)
        self.section = text("", 12, MINT, 700)
        left.addWidget(self.section)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["RPM", "Carga", "VE atual", "Visitas", "Erro c/ EGO", "Resultado"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setMinimumSize(540, 122)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(33)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        h.setStretchLastSection(True)
        self.table.setStyleSheet(
            "QHeaderView::section {background:#27323a;color:#c5d4df;border:0;padding:7px;} QTableWidget {background:#12181e; alternate-background-color:#182129; border:0;selection-background-color:#205149;selection-color:white;} QTableWidget::item {padding:4px 8px;}"
        )
        self.table.currentCellChanged.connect(self.selected)
        self.table.cellDoubleClicked.connect(self.jump)
        left.addWidget(self.table, 1)
        self.no_rows = text("", 15, MUTED)
        left.addWidget(self.no_rows, 1)
        self.tip = text("", 13, MUTED)
        left.addWidget(self.tip)
        box = QFrame()
        box.setObjectName("panel")
        box.setFixedWidth(346)
        mid.addWidget(box)
        side = QVBoxLayout(box)
        side.setSpacing(6)
        side.setContentsMargins(13, 11, 13, 11)
        self.side_title = text("", 17, MINT, 700)
        side.addWidget(self.side_title)
        self.values = text("", 13, TEXT)
        side.addWidget(self.values)
        self.advice = text("", 13, AMBER)
        side.addWidget(self.advice)
        side.addStretch()
        self.inspect = link("Localizar no mapa  →", self.jump)
        side.addWidget(self.inspect)
        self.why = link("Entender os descartes", self.explain)
        side.addWidget(self.why)
        self.add = link("Adicionar logs do mesmo mapa", lambda: self.request.emit("add"))
        side.addWidget(self.add)

    def populate(self, report):
        self.report = report
        self.plan = make_plan(report)
        self.blocked = bool(problems(report))
        self.title.setText(self.plan.title)
        self.primary.setText(self.plan.action)
        self.primary.setVisible(bool(self.plan.action))
        self.message.setText(self.plan.detail)
        self.rows = ranked(report)
        self.table.blockSignals(True)
        self.table.clearContents()
        self.table.setRowCount(len(self.rows))
        for i, c in enumerate(self.rows):
            values = [
                str(c.rpm),
                f"{c.load} {report.tune.unit}",
                str(c.base),
                str(c.visits),
                pct(c.error, True) if not self.blocked else "—",
                finding(c, self.blocked),
            ]
            for j, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setToolTip(v)
                if j == 5:
                    item.setForeground(
                        QColor(
                            MINT if not self.blocked and c.state in ("Proposta", "Na meta") else AMBER
                        )
                    )
                self.table.setItem(i, j, item)
        self.table.setVisible(bool(self.rows))
        self.no_rows.setVisible(not self.rows)
        self.no_rows.setText(
            "Selecione um ou mais logs. Não é preciso apertar outro botão para iniciar a análise."
            if not report.total
            else "Nenhum registro atingiu a grade da VE. Veja os descartes e confira os canais RPM e FuelLoad. Não há valores para alterar."
        )
        if self.rows:
            self.table.setCurrentCell(0, 0)
            self.table.scrollToTop()
        self.table.blockSignals(False)
        self.section.setText(
            "PONTOS OBSERVADOS    /    " + str(len(self.rows)) if report.total else "AGUARDANDO DADOS"
        )
        self.tip.setText(
            "Selecione uma linha. Erro positivo indica tendência pobre; negativo, rica. Não aplique esse percentual diretamente."
            if self.rows and not self.blocked
            else "O mapa original permanece intacto. Nenhuma escrita na ECU."
        )
        self.add.setVisible(report.finalized and self.plan.command != "add" and not self.blocked)
        self.why.setVisible(bool(report.total) and self.plan.command != "why")
        self.selected()

    def selected(self, *_):
        idx = self.table.currentRow()
        self.current = self.rows[idx] if 0 <= idx < len(self.rows) else None
        c = self.current
        self.inspect.setVisible(c is not None)
        if not self.report.total:
            self.side_title.setText("Qual log escolher?")
            self.values.setText(
                "Use MLG v2, MSL ou CSV do TunerStudio gravado com este MSQ. Selecione vários arquivos de uma vez."
            )
            self.advice.setText(
                "Antes de gravar, use “Próximo MLG”. Se o arquivo já existe, use “Ao vivo por log”."
            )
        elif self.blocked or not self.report.accepted or not c:
            self.side_title.setText("Por que não há cópia?")
            top = self.report.reasons.most_common(3)
            self.values.setText(
                "\n".join(f"{count}   {key}" for key, count in top)
                or "Há restrições de compatibilidade ou segurança."
            )
            self.advice.setText(
                (
                    f"{location(c, self.report.tune)}: {c.seen} registros próximos, {c.count} aceitos. "
                    if c
                    else ""
                )
                + "Ocupação não confirma o acerto. Confira o diagnóstico antes de repetir a análise."
            )
        else:
            self.side_title.setText(location(c, self.report.tune))
            obs = (
                f"{lam(c.afr)}  /  alvo {lam(c.target)}  ·  EGO {c.ego:.1f}%".replace(".", ",")
                if c.afr is not None
                else "Sem leitura estável suficiente."
            )
            visits = "1 visita" if c.visits == 1 else f"{c.visits} visitas"
            self.values.setText(
                f"{c.zone}   ·   {c.state}\n{c.count} aceitas   ·   {visits}   ·   {c.seconds:.1f} s\n".replace(
                    ".", ","
                )
                + obs
            )
            advice = action_for(c)
            if c.state == "Proposta":
                advice = f"VE {c.base} → {c.new} ({pct(c.delta, True)}). Erro na última visita: {pct(c.before)} → {pct(c.after)} estimado, não medido."
            elif c.state == "Coletando" and c.error is not None:
                advice += f" Tendência: {pct(c.error, True)} com EGO. Não mude a VE ainda."
            self.advice.setText(advice)
        for widget in (self.values, self.advice):
            widget.setToolTip(widget.text())
            widget.setMinimumHeight(widget.heightForWidth(310))

    def jump(self, *_):
        if self.current is not None:
            self.focus_point.emit(self.current.index)

    def explain(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Trechos e diagnóstico do log")
        dlg.resize(720, 520)
        layout = QVBoxLayout(dlg)
        layout.addWidget(text("O que aconteceu e em que momento?", 19, MINT, 700))
        info = QPlainTextEdit()
        info.setReadOnly(True)
        info.setPlainText(explanation(self.report))
        layout.addWidget(info, 1)
        layout.addWidget(link("Voltar ao plano", dlg.accept, True))
        dlg.exec()


class Reading(QWidget):
    """Status of an asynchronous file read, deliberately not an ECU gauge."""

    def __init__(self):
        super().__init__()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(14)
        head = block(root)
        self.status = text("", 21, MINT, 700)
        head.addWidget(self.status)
        self.hint = text("", 14, MUTED)
        head.addWidget(self.hint)
        line = QHBoxLayout()
        root.addLayout(line)
        self.metrics = []
        for name in ("TEMPO DO LOG", "RPM", "CARGA VE", "λ / ALVO", "ÁGUA"):
            col = block(line, 1)
            col.addWidget(text(name, 12, MUTED, 700))
            value = text("—", 22, TEXT, 650)
            col.addWidget(value)
            self.metrics.append(value)
        bottom = block(root, 1)
        self.last = text("", 17, TEXT, 600)
        bottom.addWidget(self.last)
        self.summary = text("", 14, MUTED)
        bottom.addWidget(self.summary)
        self.projection = text("", 14, MINT, 550)
        bottom.addWidget(self.projection)
        self.warn = text("", 14, AMBER, 550)
        bottom.addWidget(self.warn)
        bottom.addStretch()
        self.episode = text("", 13, AMBER)
        bottom.addWidget(self.episode)
        self.end_note = text("", 13, MUTED)
        bottom.addWidget(self.end_note)

    def refresh(self, report, follow, age, advancing):
        # The mtime or a recent file selection is not proof the producer is live.
        if not follow:
            title = "Analisando os arquivos…"
            note = "A análise abre o plano automaticamente ao terminar."
        elif report.waiting_for_log:
            title = "Pronto. Inicie a gravação no TunerStudio."
            note = "Aguardando o próximo MLG na pasta selecionada. Os arquivos antigos não serão importados."
        elif not report.total:
            title = "Aguardando o primeiro registro"
            note = "Inicie a gravação no TunerStudio e verifique se escolheu o arquivo certo. Não é uma leitura USB."
        elif age >= 4:
            title = f"Sem novos registros há {age} s"
            note = "A gravação pode ter terminado ou o TunerStudio pode estar retendo os dados. Os últimos valores foram ocultados."
        elif not report.at_tail:
            title = "Lendo os registros já gravados…"
            note = "Os valores exibidos são do arquivo, não da ECU em tempo real."
        elif not advancing:
            title = "Arquivo lido. Aguardando novos dados…"
            note = "Acompanhe o contador para confirmar se este é o arquivo em gravação."
        else:
            title = "Novos registros recebidos do arquivo"
            note = "A leitura pode ter atraso. Não é um monitor de segurança. Não interaja ao dirigir."
        self.status.setText(title)
        self.hint.setText(note)
        if report.last_frame and age < 4 and report.last_filter != "Dados inválidos":
            sec, rpm, load, afr, target, clt = report.last_frame
            values = (
                f"{sec:.1f} s",
                f"{rpm:.0f}",
                f"{load:g} {report.tune.unit}",
                f"{afr / SCALE:.3f} / {target / SCALE:.3f}",
                f"{clt:.0f} °C",
            )
        else:
            values = ("—",) * 5
        for widget, value in zip(self.metrics, values):
            widget.setText(value.replace(".", ","))
        self.last.setText("Última leitura: " + (report.last_filter or "sem dados"))
        count = sum(c.visits > 0 for c in report.cells)
        self.summary.setText(
            f"{count} pontos com passagem válida   /   {len(report.changed)} propostas provisórias\n"
            + "   ·   ".join(f"{n} {reason.lower()}" for reason, n in report.reasons.most_common(3))
        )
        alerts = problems(report)
        if report.waiting_for_log:
            projection = "Nenhuma conexão com a ECU. Não use a tela em movimento."
        elif alerts:
            projection = "VE virtual bloqueada. Nenhuma correção aplicada."
        elif not follow or age >= 4:
            projection = ""
        elif report.virtual_changes:
            point, new = report.virtual_changes[0]
            cell = report.cells[point]
            projection = f"VE virtual • {len(report.virtual_changes)} ponto(s). Ex.: {location(cell, report.tune)}: {cell.base} → {new}. Apenas em memória no computador."
        else:
            projection = "VE virtual • sem ajuste repetível até agora."
        self.projection.setText(projection)
        last = max(report.episodes, key=lambda e: e.end, default=None)
        self.episode.setText(
            "Último trecho registrado: " + last.describe(report.tune.unit) if last and follow else ""
        )
        self.warn.setText(alerts[0] if alerts else "Nenhuma alteração é enviada à ECU.")
        self.end_note.setText(
            "Depois de estacionar, finalize a gravação no TunerStudio. Clique em “Encerrar e ver plano” para revisar."
            if follow
            else "Nenhum arquivo será alterado durante a análise."
        )
