"""Six-stage operator display. No serial, network or writing path."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .coach import MAX_ERROR, STAGES, ZONES, measured_cells, zone
from .journey import CONFIRM, Journey, stop_reason
from .practice import Exercise
from .radio import Radio
from .reference import GLOSSARY
from .workflow import block, link, text

AQUA = "#61edd1"
GREY = "#a3b6c6"
GOLD = "#ffb46d"
WHITE = "#f1f5fa"
BLUE = "#80bcff"


def line(title="", size=13, color=GREY, weight=500):
    v = text(title, size, color, weight)
    v.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return v


def mono(px):
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setPixelSize(px)
    return f


class Glossary(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("M52  /  Localizar no TunerStudio")
        self.resize(785, 470)
        root = QVBoxLayout(self)
        query = QLineEdit()
        query.setPlaceholderText("Busque um termo, uma função ou um menu…")
        query.setStyleSheet("padding:10px; background:#1b2730;")
        root.addWidget(query)
        body = QSplitter()
        root.addWidget(body)
        self.keys = QListWidget()
        body.addWidget(self.keys)
        right = QWidget()
        body.addWidget(right)
        card = QVBoxLayout(right)
        self.title = line("", 19, AQUA, 650)
        self.path = line("", 16, WHITE, 550)
        self.detail = line("", 15)
        for w in (self.title, self.path, self.detail):
            card.addWidget(w)
        card.addStretch()
        body.setSizes([305, 460])

        def filter_list(term):
            self.keys.clear()
            for i, item in enumerate(GLOSSARY):
                if term.casefold() in " ".join(item).casefold():
                    row = QListWidgetItem(item[0])
                    row.setData(Qt.ItemDataRole.UserRole, i)
                    self.keys.addItem(row)
            self.keys.setCurrentRow(0)

        def show_key(row):
            record = GLOSSARY[row.data(Qt.ItemDataRole.UserRole)] if row else ("Sem resultado", "", "")
            for label, value in zip((self.title, self.path, self.detail), record):
                label.setText(value)

        self.keys.currentItemChanged.connect(show_key)
        query.textChanged.connect(filter_list)
        filter_list("")
        query.setFocus()
        root.addWidget(link("Voltar ao roteiro", self.accept))


class Surface(QWidget):
    picked = Signal(int)

    def __init__(self):
        super().__init__()
        self.report = None
        self.setMinimumSize(220, 157)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Visitas à VE. Clique para abrir o ponto no mapa completo.")

    def show_frame(self, report, focus, area, frame):
        self.report = report
        self.focus = focus
        self.area = area
        self.current = None
        if (
            frame
            and report.tune.rpm[0] <= frame[1] <= report.tune.rpm[-1]
            and report.tune.load[0] <= frame[2] <= report.tune.load[-1]
        ):
            t = report.tune
            self.current = 16 * min(range(16), key=lambda i: abs(t.load[i] - frame[2])) + min(
                range(16), key=lambda i: abs(t.rpm[i] - frame[1])
            )
        self.update()

    def grid(self):
        return (self.width() - 32) / 16, (self.height() - 17) / 16

    def at(self, pos):
        dx, dy = self.grid()
        x = int((pos.x() - 30) // dx)
        y = int(pos.y() // dy)
        if 0 <= x < 16 and 0 <= y < 16:
            return (15 - y) * 16 + x
        return None

    def mousePressEvent(self, event):
        k = self.at(event.position())
        if k is not None:
            self.picked.emit(k)

    def paintEvent(self, event):
        if not self.report:
            return
        p = QPainter(self)
        dx, dy = self.grid()
        p.setFont(mono(10))
        ok = measured_cells(self.report)
        seen = {k: n for k, n, _ in self.report.guide.coverage}
        for cell in self.report.cells:
            k = cell.index
            y, x = divmod(k, 16)
            box = QRectF(30 + dx * x, (15 - y) * dy, dx - 1.5, dy - 1.5)
            z = zone(cell.rpm, cell.load)
            highlight = z == self.area and z is not None
            color = "#29353e" if z is not None else "#1c252d"
            if highlight:
                color = "#3d597a"
            if cell.state in ("Revisar", "Proposta"):
                color = "#995f37"
            elif k in ok:
                color = "#45d5a8"
            elif k in seen:
                color = ("#327887", "#2b9d9a", "#a6854c")[seen[k] - 1]
            p.fillRect(box, QColor(color))
            if k in seen and dx > 15 and dy > 10:
                p.setPen(QColor("#0b272d" if k in ok else WHITE))
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, "✓" if k in ok else str(seen[k]))
            if k in (self.current, self.focus):
                p.setPen(QPen(QColor(WHITE if k == self.current else GOLD), 2))
                p.drawRect(box.adjusted(1, 1, -1, -1))
            p.setPen(QColor(GREY))
            if x == 0 and (dy >= 12 or y % 2 == 1):
                p.drawText(
                    QRectF(0, box.center().y() - 7, 26, 14),
                    Qt.AlignmentFlag.AlignCenter,
                    str(cell.load),
                )
            if y == 0 and x % 3 == 0:
                p.drawText(
                    QRectF(box.center().x() - 18, self.height() - 16, 36, 15),
                    Qt.AlignmentFlag.AlignCenter,
                    str(cell.rpm),
                )
        p.end()


# Spoken phrases describe evidence; they never ask a driver to hit an RPM or operate a screen.
CALLS = (
    "Base. Verifique os sensores e a estabilidade da lenta.",
    "Virada. Comparando pressão e pedal no ensaio.",
    "Carga híbrida. Confira a escala das duas tabelas.",
    "Mapa de combustível. Contam somente passagens independentes.",
    "Malha fechada. Avaliando estabilidade e correção.",
    "Transientes. Revise o corte e a resposta da sonda.",
)


class Guide(QWidget):
    def __init__(self, desk):
        super().__init__()
        self.desk = desk
        self.radio = Radio(self)
        self.record = None
        self.journey = Journey()
        self.exercise = None
        self.selected = 0
        self.pinned = None
        self.last_key = None
        self.timer = QTimer(self)
        self.timer.setInterval(160)
        self.timer.timeout.connect(self.tick)
        self.follow = self.fresh = self.busy = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        rail = QHBoxLayout()
        root.addLayout(rail)
        self.steps = []
        for n in range(6):
            w = link("", lambda checked=False, i=n: self.select(i))
            w.setCheckable(True)
            rail.addWidget(w, 1)
            self.steps.append(w)
        self.strip = line("", 14, WHITE, 600)
        self.strip.setFont(mono(14))
        root.addWidget(self.strip)
        split = QHBoxLayout()
        root.addLayout(split, 1)
        left = block(split, 5)
        left.setContentsMargins(12, 10, 12, 10)
        left.setSpacing(5)
        self.kicker = line("", 11, AQUA, 750)
        left.addWidget(self.kicker)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(5)
        self.bar.setTextVisible(False)
        self.bar.setStyleSheet(
            "QProgressBar{border:0;background:#34424c} QProgressBar::chunk{background:#61edd1;}"
        )
        left.addWidget(self.bar)
        self.title = line("", 19, WHITE, 700)
        left.addWidget(self.title)
        self.todo = line("", 14, WHITE)
        left.addWidget(self.todo)
        self.where = line("", 12, BLUE)
        left.addWidget(self.where)
        self.list = QListWidget()
        self.list.setMinimumHeight(75)
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setStyleSheet(
            "QListWidget{border:0;background:#10171d;} QListWidget::item{padding:5px;} QListWidget::item:selected{background:#223951;color:white;}"
        )
        self.list.itemClicked.connect(self.inspect)
        self.list.itemActivated.connect(self.inspect)
        left.addWidget(self.list, 1)
        right = block(split, 4)
        right.setContentsMargins(12, 10, 12, 10)
        right.setSpacing(6)
        self.toolbar = line("", 12, AQUA, 650)
        right.addWidget(self.toolbar)
        self.map = Surface()
        self.map.picked.connect(desk.show_cell)
        right.addWidget(self.map, 1)
        self.legend = line("Branco: leitura  •  nº de visitas  •  verde: na meta", 11)
        right.addWidget(self.legend)
        self.filter = line("", 13, WHITE)
        right.addWidget(self.filter)
        self.help = line("", 12, GREY)
        right.addWidget(self.help)
        actions = QHBoxLayout()
        root.addLayout(actions)
        self.audio = link("Voz: desligada", self.toggle)
        self.audio.setCheckable(True)
        self.audio.setEnabled(self.radio.available)
        if not self.radio.available:
            self.audio.setText("Sem voz local")
        self.pause = link("Pausar", self.toggle_play)
        self.fast = link("Avançar dados", self.skip)
        self.glossary = link("Glossário", self.gloss)
        self.reset = link("Reiniciar", self.restart)
        self.advance = link("Revisar fase", self.accept, True)
        self.back = link("Ver pendência", self.resume)
        for w in (self.audio, self.glossary, self.reset, self.pause, self.fast):
            actions.addWidget(w)
        actions.addStretch()
        actions.addWidget(self.back)
        actions.addWidget(self.advance)

    def gloss(self):
        playing = self.timer.isActive()
        self.timer.stop()
        self.radio.stop()
        Glossary(self).exec()
        if playing and self.exercise and not self.exercise.done:
            self.timer.start()

    def detach(self):
        self.timer.stop()
        self.exercise = None
        self.radio.stop()
        self.last_key = None
        self.pinned = None
        self.record = None

    def real(self):
        self.detach()
        if self.journey.demo:
            self.journey = Journey()
            self.audio.setChecked(False)
            self.radio.enable(False)
            if self.radio.available:
                self.audio.setText("Voz: desligada")
        self.selected = min(5, self.journey.active)

    def train(self):
        if self.desk.job_thread:
            return
        if (
            self.journey.active
            and not self.journey.demo
            and (
                QMessageBox.question(
                    self,
                    "Treinar em uma nova sessão?",
                    "O treino apaga as confirmações desta janela. Os arquivos não mudam. Continuar?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            )
        ):
            return
        self.detach()
        self.journey = Journey(True)
        self.desk.paths = ()
        self.desk.shell.setCurrentIndex(1)
        self.desk.reset_view()
        self.record = None
        self.desk.go(3)
        self.begin()

    def begin(self):
        self.selected = i = self.journey.active
        self.pinned = None
        self.last_key = None
        self.exercise = Exercise(i, i == 5 and not self.journey.conversion)
        self.pause.setText("Pausar")
        self.fast.setChecked(False)
        self.boost = False
        self.timer.start()
        self.tick()

    def tick(self):
        if not self.exercise:
            return
        batch = (4, 6, 1, 104, 36, 5)[self.exercise.index]
        r = self.exercise.tick(batch if not self.boost else 500)
        if self.exercise.done:
            self.timer.stop()
        self.desk.render(r)

    def skip(self):
        self.boost = True
        self.fast.setEnabled(False)
        self.play()

    def play(self):
        if self.exercise and not self.exercise.done:
            self.timer.start()
            self.pause.setText("Pausar")

    def toggle_play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.pause.setText("Continuar")
            self.radio.stop()
        else:
            self.play()
        self.redraw()

    def toggle(self, checked):
        self.audio.setText("Voz: ligada" if self.radio.enable(checked) else "Voz: desligada")
        self.redraw()

    def select(self, i):
        self.selected = i
        self.pinned = None
        self.last_key = None
        self.redraw()

    def resume(self):
        self.select(min(5, self.journey.active))

    def inspect(self, item):
        self.pinned = self.list.row(item)
        self.redraw()

    def restart(self):
        if self.busy:
            return
        self.radio.stop()
        if (
            QMessageBox.question(
                self,
                "Reiniciar roteiro?",
                "Apagar apenas as confirmações desta janela? Os arquivos não mudam.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if self.exercise:
            self.train()
        else:
            self.journey = Journey()
            self.resume()

    def accept(self):
        r = self.record
        j = self.journey
        if not r or self.busy or self.selected != j.active or j.block(r):
            return
        if not j.demo:
            self.radio.stop()
            msg = (
                "Confirmação com o veículo parado.\n\n"
                + (
                    "Revisei fora da ECU as tabelas reescalonadas e a segunda ignição, sem trocar a fonte de carga. A validação em bancada é obrigatória."
                    if j.offline(r)
                    else CONFIRM[j.active]
                )
                + "\n\nConfirmar a revisão? Nenhum valor será enviado à ECU."
            )
            if (
                QMessageBox.question(
                    self,
                    "Revisão manual",
                    msg,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
        if not j.confirm(r, reviewed=True):
            return
        self.radio.stop()
        if self.exercise and j.active < 6:
            self.begin()
        else:
            self.resume()

    def refresh(self, r, busy, follow, fresh):
        self.record = r
        self.busy = busy
        self.follow = follow
        self.fresh = fresh
        self.redraw()

    def redraw(self):
        r = self.record
        if r is None:
            return
        j = self.journey
        i = self.selected
        active = j.active
        training = self.exercise is not None
        stages = j.stages(r)
        preview = i != active
        complete = active == 6
        stage = stages[i] if i >= active else j.receipts[i][1]
        for n, b in enumerate(self.steps):
            b.setText(("✓ " if n < active else f"{n + 1:02}  ") + STAGES[n])
            b.setChecked(i == n)
        paused = training and not self.timer.isActive() and not self.exercise.done
        stale = self.busy and not self.fresh and not r.waiting_for_log
        frame = () if stale else r.guide.frame
        halt = stop_reason(r)
        blocked = j.incompatible(r) if not complete else ""
        mode = "TREINO" if training else "MLG / LOG" if self.follow and self.fresh else "REVISÃO"
        if frame:
            _, rpm, load, baro, mp, tps, clt, meas, target, ego, pw = frame
            valid_scale = not any("stoich" in w for w in r.warnings)
            mixture = (
                f"{meas:.3f} λ  /  alvo {target:.3f}" if valid_scale and rpm and pw > 0.15 else "λ  —"
            )
            self.strip.setText(
                f"{mode}   {rpm:.0f} RPM  •  carga {load:g}{r.tune.unit}  •  TPS {tps:g}%  •  MAP {mp:g} kPa  •  {clt:g} °C  •  {mixture}  •  EGO {ego:g}%".replace(
                    ".", ","
                )
            )
        else:
            self.strip.setText(
                "Sem dados atuais  /  aguardando o próximo MLG"
                if r.waiting_for_log
                else "Sem dados atuais  /  verifique a gravação"
                if stale
                else mode + "   /   Sem telemetria. Abra a gravação correspondente para medir."
            )
        main = stage.next
        if self.pinned is not None and self.pinned >= len(stage.goals):
            self.pinned = None
        shown = stage.goals[self.pinned] if self.pinned is not None else main
        pos = stage.goals.index(shown) if shown else -1
        label = (
            "REVISÃO CONFIRMADA"
            if i < active
            else "PRÉVIA"
            if preview
            else "EM PAUSA"
            if paused
            else "FASE ATUAL"
        )
        key = (i, pos, stage.title)
        if self.list.count() != len(stage.goals) or self.last_key is None:
            self.list.clear()
            self.list.addItems([""] * len(stage.goals))
        for n, g in enumerate(stage.goals):
            item = self.list.item(n)
            item.setText(("✓   " if g.ok else "○   ") + g.title + "    ·    " + g.evidence)
            item.setForeground(QColor(AQUA if g.ok else GREY))
            item.setToolTip(g.where + "\n" + g.instruction)
        if key != self.last_key:
            self.list.setCurrentRow(pos)
            self.last_key = key
            if pos >= 0:
                self.list.scrollToItem(self.list.item(pos))
        self.bar.setRange(0, len(stage.goals))
        self.bar.setValue(stage.score)
        self.kicker.setText(
            f"{label}   /   {stage.score} de {len(stage.goals)} verificações   •   {active}/6 fases confirmadas"
        )
        title = shown.title if shown else "Confira os resultados antes de avançar"
        body = shown.instruction if shown else stage.why
        where = shown.where if shown else ""
        if training and not self.exercise.done and not shown:
            title = "Fechando a amostra simulada"
        if j.offline(r) and not preview:
            title = "Revisão offline  /  ignição e VANOS"
            body = "Confira as duas tabelas antes de usar carga híbrida na ignição. Alterar só o nome do eixo pode antecipar demais o ponto."
            where = "Spark Table  /  VVT Target/Duty"
        if (
            not preview
            and i == 5
            and j.conversion
            and dict(r.tune.calibration).get("m52ItbIgnVvtEnable", "").strip('"') == "Disabled"
            and self.pinned is None
        ):
            title = "Conversão conferida • falta o ensaio"
            body = "Somente após validação externa em bancada, abra o MSQ do ensaio e a gravação correspondente. O guia não troca a fonte de carga."
            where = "1 Abrir mapa MSQ  /  2 Analisar logs"
        if complete and i == 5 and self.pinned is None:
            title = "Treino concluído • 6 de 6" if training else "Seis revisões registradas"
            body = (
                "Nada foi gravado. Abra seu MSQ para começar uma sessão independente."
                if training
                else "A revisão não libera uso no veículo. Preserve o backup e o resultado da bancada. Burn somente manual."
            )
        if not preview and blocked and not halt:
            title = "Verifique a versão do mapa"
            body = blocked
            where = ""
        if halt:
            title = (
                "Coleta bloqueada" if self.follow and self.fresh else "Bloqueio na gravação ou no mapa"
            )
            body = halt
            where = (
                "Sem avanço • veja os avisos no Plano de acerto."
                if not self.busy
                else "Sem avanço • consulte os avisos ao encerrar."
            )
        elif r.waiting_for_log:
            title = "Pronto. Inicie a gravação no TunerStudio."
            body = "Aguardando o próximo MLG na pasta selecionada. Não edite a calibração durante a coleta."
            where = "Data Logging → Start Logging"
        elif stale:
            title = "Aguardando dados do arquivo"
            body = "A voz e a telemetria estão pausadas. O TunerStudio pode gravar em blocos."
            where = ""
        self.title.setStyleSheet(
            f"color:{GOLD if halt or blocked or stale else WHITE};font-size:19px;font-weight:700;"
        )
        self.title.setText(title)
        self.todo.setText(body)
        self.where.setText(where)
        area = ZONES.index(shown.title) if i == 3 and shown and shown.title in ZONES else None
        focus = shown.point if shown and not halt and not stale and not preview else None
        self.map.show_frame(r, focus, area, frame)
        self.toolbar.setText(
            "VE   /   "
            + ("ITB %" if r.tune.itb else "MAP kPa")
            + "    ×    RPM     •     "
            + (ZONES[area] if area is not None else "16 × 16")
        )
        info = "Clique no mapa para inspecionar uma célula."
        if frame:
            if i == 1:
                info = f"90% do Baro: {baro * 0.90:.1f} kPa   •   MAP: {mp:g} kPa   •   TPS: {tps:g}%"
            elif i == 3:
                diff = meas - target
                status = (
                    "na faixa"
                    if abs(diff) <= MAX_ERROR
                    else "acima do alvo"
                    if diff > 0
                    else "abaixo do alvo"
                )
                info = (
                    f"Δ λ {diff:+.3f} • {status}   /   "
                    if valid_scale
                    and pw > 0.15
                    and r.last_filter in ("Amostra aceita", "Reservado / diagnóstico")
                    else ""
                ) + r.last_filter
            elif i == 4:
                info = f"Cruzeiro: {r.guide.holds[3]:.1f} / 600 s  •  melhor trecho: {r.guide.ego_time:.1f} s"
            elif i == 5:
                info = f"Pulso {pw:.2f} ms  •  pico em transiente: " + (
                    f"{r.guide.max_tip:.3f} λ" if r.guide.max_tip is not None else "—"
                )
            elif i == 0:
                info = f"MAP − Baro: {mp - baro:+.1f} kPa  •  lenta contínua: {r.guide.holds[2]:.1f} s"
        if i == 3 and focus is not None:
            c = r.cells[focus]
            visits = next((n for k, n, _ in r.guide.coverage if k == focus), 0)
            result = f"VE {c.base} → {c.new} virtual" if c.new != c.base else f"{visits}/3 visitas"
            info += f"\nRevisar: {c.rpm} RPM / {c.load}{r.tune.unit}  •  {result}"
        if halt and r.guide.thermal is not None and not stale:
            info = f"Pico registrado: {r.guide.thermal:g} °C   •   {len(r.spark_issues)} nós de ignição acima do teto"
        if self.pinned is not None and shown and (halt or blocked or j.offline(r)):
            info = shown.where + "  •  " + shown.instruction
        self.filter.setText(info)
        reason = j.block(r) if not complete else ""
        clue = stage.why if shown else "Confira cada linha. A confirmação é sempre manual."
        if preview and not complete:
            clue = "Veja as verificações. Para avançar, retorne à fase " + str(active + 1) + "."
        elif reason and reason != "Faltam verificações nesta fase." and reason not in (halt, blocked):
            clue = reason
        if halt:
            clue = "Confira o diagnóstico. Não mude eixos nem tente completar o mapa na rua."
        elif i == 0 and r.tune.itb and not training and not self.pinned:
            clue = "O seu MSQ já usa ITB. A fase 1 é uma referência, não uma indicação de voltar para MAP. Inspecione as fases 3 e 4 sem trocar de mapa."
        if not halt and training and not self.exercise.done:
            clue = "Treino pausado. Use Continuar ou Avançar dados." if paused else stage.why
        if r.waiting_for_log:
            clue = "Escolha apenas uma nova gravação. A voz fica em pausa até o arquivo avançar."
        self.help.setText(clue)
        self.reset.setEnabled(not self.busy)
        self.back.setVisible(preview and not complete or self.pinned is not None)
        self.back.setText("Fase atual" if preview else "Ver pendência")
        self.pause.setVisible(training and not self.exercise.done)
        self.fast.setVisible(self.pause.isVisibleTo(self))
        self.fast.setEnabled(training and not self.boost)
        self.advance.setVisible(not complete)
        self.advance.setEnabled(
            not preview and not self.busy and not reason and (not training or self.exercise.done)
        )
        self.advance.setText(
            "Confirmar conversão"
            if j.offline(r)
            else "Concluir revisão"
            if i == 5
            else "Confirmar fase   →"
        )
        self.advance.setToolTip(reason)
        if (
            not self.isVisible()
            or QApplication.activeModalWidget() is not None
            or r.waiting_for_log
            or paused
            or stale
            or preview
            or not (training or self.follow and self.fresh)
        ):
            self.radio.stop()
        elif halt:
            self.radio.announce(
                halt
                if halt == r.guide.invalid
                else "Validação bloqueada. Confira o diagnóstico com o veículo parado.",
                critical=True,
            )
        elif not blocked:
            call = CALLS[i]
            if not main:
                call = "Dados disponíveis. Revise a fase com o veículo parado."
            elif i == 3 and area is not None:
                call = "Região de " + ZONES[area] + ". Conferindo a repetição das leituras."
            elif i == 0 and main.title.startswith("Lenta"):
                call = "Avaliando estabilidade da lenta."
            self.radio.announce(call)
