"""VE surface estimation. Input is a log, output is a review, never an ECU command."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter, deque
from dataclasses import dataclass
from statistics import median

from .coach import SCALE, Evidence, Recorder
from .live import EpisodeTracker
from .resolution import Distribution, Resolution, preserves_edge
from .sources import REQUIRED, Tune

# Limits on proposals, not engine operating recommendations.
STEP = 0.04
DEADBAND = 0.012
MAX_SPREAD = 0.025
MIN_SECONDS = 1.2
MIN_FRAMES = 10
MIN_VISITS = 3
REGIONS = ("Lenta", "Transição", "Cruzeiro", "Carga parcial", "Reservado")


def _span(axis, value):
    i = min(len(axis) - 2, max(0, bisect_right(axis, value) - 1))
    f = min(1.0, max(0.0, (value - axis[i]) / (axis[i + 1] - axis[i])))
    return i, f


def weights(tune, rpm, load):
    """Bilinear basis on actual non-uniform VE axes (load rows, RPM columns)."""
    i, x = _span(tune.rpm, rpm)
    j, y = _span(tune.load, load)
    return tuple(
        (16 * b + a, u * v)
        for b, v in ((j, 1 - y), (j + 1, y))
        for a, u in ((i, 1 - x), (i + 1, x))
        if u * v > 1e-9
    )


def fixed_basis(tune, rpm, load):
    """Speeduino table3d_interpolate.cpp: Q8 position, rounded corner products."""
    x, y = int(rpm), int(load)
    i, _ = _span(tune.rpm, x)
    j, _ = _span(tune.load, y)
    p = (x - tune.rpm[i]) * 256 // (tune.rpm[i + 1] - tune.rpm[i])
    q = (y - tune.load[j]) * 256 // (tune.load[j + 1] - tune.load[j])
    if not (0 <= p <= 256 and 0 <= q <= 256):
        raise ValueError("Ponto fora da tabela.")
    return tuple(
        (16 * b + a, (u * v + 128) >> 8)
        for b, v in ((j, 256 - q), (j + 1, q))
        for a, u in ((i, 256 - p), (i + 1, p))
    )


def lookup(table, basis):
    first = table[basis[0][0]]
    if all(table[j] == first for j, _ in basis):
        return first
    return (sum(table[j] * w for j, w in basis) >> 8) & 255


def region(tune, k):
    r, c = divmod(k, 16)
    rpm, load = tune.rpm[c], tune.load[r]
    # Keep a buffer: a changed node affects the entire next interpolation interval.
    if (
        rpm < 600
        or rpm > 4500
        or load >= 65
        or c == 15
        or r == 15
        or tune.load[r + 1] > 65
        or tune.rpm[c + 1] > 5000
    ):
        return REGIONS[4]
    if rpm <= 1100 and load <= 46:
        return REGIONS[0]
    if rpm < 1800:
        return REGIONS[1]
    return REGIONS[2 if load <= 40 else 3]


def neighbors(k):
    i, j = divmod(k, 16)
    for a, b in ((i - 1, j), (i + 1, j), (i, j - 1), (i, j + 1)):
        if 0 <= a < 16 and 0 <= b < 16:
            yield 16 * a + b


@dataclass(frozen=True)
class Observation:
    basis: tuple
    error: float  # fractional residual including closed-loop correction
    afr_error: float
    seconds: float
    count: int
    noise: float
    replay: tuple
    afr: float
    target: float
    ego: float


class Visit:
    """One vote per continuous dwell, never one vote per logger frame."""

    def __init__(self, start, log):
        self.log = log
        self.earlier = None
        self.end = start
        self.samples = deque(maxlen=240)

    def append(self, t, basis, err, afr_error, fixed, original, afr, target, ego):
        self.end = t
        self.samples.append((t, basis, err, afr_error, fixed, original, afr, target, ego))

    def summary(self):
        if len(self.samples) < MIN_FRAMES or self.end - self.samples[0][0] < MIN_SECONDS - 1e-8:
            return None
        center = median(s[2] for s in self.samples)
        noise = median(abs(s[2] - center) for s in self.samples)
        good = [s for s in self.samples if abs(s[2] - center) <= max(0.01, 3 * noise)]
        if len(good) < MIN_FRAMES or good[-1][0] - good[0][0] < MIN_SECONDS - 1e-8:
            return None
        sums = Counter()
        for _, basis, *_ in good:
            for k, w in basis:
                sums[k] += w
        return Observation(
            tuple((k, w / len(good)) for k, w in sums.items()),
            center,
            median(s[3] for s in good),
            good[-1][0] - good[0][0],
            len(good),
            noise,
            tuple((s[4], s[5], s[2]) for s in good),
            median(s[6] for s in good),
            median(s[7] for s in good),
            median(s[8] for s in good),
        )


@dataclass
class Cell:
    index: int
    rpm: int
    load: int
    base: int
    new: int
    zone: str
    seen: int
    count: int
    visits: int
    seconds: float
    error: float | None = None
    spread: float | None = None
    afr_error: float | None = None
    state: str = "Sem dados"
    reason: str = "Não houve registro próximo deste ponto."
    before: float | None = None
    after: float | None = None
    discard: str = ""
    afr: float | None = None
    target: float | None = None
    ego: float | None = None

    @property
    def delta(self):
        return 100 * (self.new - self.base) / self.base


@dataclass
class Report:
    tune: Tune
    cells: list[Cell]
    total: int
    accepted: int
    reasons: Counter
    warnings: tuple
    source: str
    demo: bool
    peak_clt: float | None
    switchpoints: tuple
    spark_issues: tuple
    before: float | None
    after: float | None
    distribution: Distribution
    finalized: bool = False
    last_frame: tuple = ()
    last_filter: str = ""
    at_tail: bool = False
    episodes: tuple = ()
    virtual_changes: tuple = ()
    waiting_for_log: bool = False
    guide: Evidence | None = None
    matched_logs: bool = False

    @property
    def changed(self):
        return [c.index for c in self.cells if c.new != c.base]

    def next_review(self):
        if self.warnings:
            return "Resolva os avisos antes de comparar mapas."
        if not self.total:
            return "Abra o log gravado com o MSQ selecionado."
        if not self.accepted:
            return "Sem dados úteis. Confira os descartes nesta sessão."
        for zone in REGIONS[:-1]:
            area = [c for c in self.cells if c.zone == zone and c.seen]
            for state, action in [
                ("Revisar", "Investigue a divergência"),
                ("Proposta", "Confira a proposta"),
                ("Coletando", "Compare com outra gravação"),
            ]:
                choices = [c for c in area if c.state == state]
                if choices:
                    point = max(choices, key=lambda c: c.seen)
                    return f"{action}: {zone}, {point.rpm} RPM / {point.load} {self.tune.unit}."
        return "Compare as regiões com uma nova sessão. Não tente preencher pontos inalcançáveis."

    def progress(self, zone=None):
        pool = [c for c in self.cells if c.zone != "Reservado" and (not zone or c.zone == zone)]
        return (sum(c.state == "Na meta" for c in pool), sum(c.new != c.base for c in pool), len(pool))


def _solve(groups, edges):
    """Robust relative VE least squares on a sparse grid, with gradient penalty.

    Fit corrections, *not* the underlying VE shape. Each input equation estimates
    the interpolated change, not four identical point corrections. Unknowns only
    exist for supported nodes. Huber reweighting, weak ridge and a graph Laplacian
    keep isolated outliers from dominating the fit. Last visits are not training.
    """
    x = {k: 0.0 for k in groups}
    train = [obs for visits in groups.values() for obs in visits[:-1]]
    for _ in range(4):
        normal = {k: Counter({k: 0.10}) for k in x}
        rhs = Counter()
        for obs in train:
            res = obs.error - sum(x.get(k, 0.0) * w for k, w in obs.basis)
            gain = min(1.0, 0.015 / max(abs(res), 1e-8)) / (1 + (obs.noise / 0.012) ** 2)
            for k, w in obs.basis:
                if k not in x:
                    continue
                rhs[k] += gain * w * obs.error
                for j, u in obs.basis:
                    if j in x:
                        normal[k][j] += gain * w * u
        for k in x:
            for j in neighbors(k):
                if j in x and (min(j, k), max(j, k)) not in edges:
                    normal[k][k] += 0.14
                    normal[k][j] -= 0.14
        for _ in range(32):
            change = 0.0
            for k, row in normal.items():
                val = (rhs[k] - sum(v * x[j] for j, v in row.items() if j != k)) / row[k]
                val = min(STEP, max(-STEP, val))
                change = max(change, abs(val - x[k]))
                x[k] = val
            if change < 1e-7:
                break
    return x


def _check_surface(cells, held, edges):
    # Re-test the actual integer table after each rejection: a change at a
    # neighbor can invalidate an earlier decision, including a cell already OK.
    while True:
        reject = {}
        table = tuple(c.new for c in cells)
        for k, obs in held.items():
            before = median(abs(e) for _, _, e in obs.replay)
            after = median(
                abs((1 + e) * old / max(1, lookup(table, fixed)) - 1) for fixed, old, e in obs.replay
            )
            c = cells[k]
            c.before, c.after = before * 100, after * 100
            if after > before + 0.003:
                for j, _ in obs.basis:
                    if cells[j].new != cells[j].base:
                        reject[j] = (
                            "A proposta piorou uma passagem reservada. Confira as células vizinhas."
                        )
            if c.new == c.base:
                continue
            if after >= before - 0.002 or c.delta * obs.error <= 0:
                reject[k] = "Sem melhora consistente na última passagem, separada do ajuste."
            for j in neighbors(k):
                other = cells[j]
                gap = abs(c.new - other.new)
                if (min(j, k), max(j, k)) in edges and not preserves_edge(
                    c.base - other.base, c.new - other.new
                ):
                    reject[k] = (
                        "A correção apagaria ou inverteria uma borda ITB. Confira os dois lados."
                    )
                elif gap > max(7, abs(c.base - other.base) + 2) or abs(c.delta - other.delta) > 4.01:
                    reject[k] = "Criaria um degrau entre vizinhos. Revise o contorno da VE."
        if not reject:
            return
        for k, reason in reject.items():
            c = cells[k]
            c.new, c.state, c.reason = c.base, "Revisar", reason


class Session:
    """Bounded evidence from one unchanged MSQ. New logs reset all time state."""

    def __init__(self, tune: Tune, demo=False):
        self.tune, self.demo = tune, demo
        self.resolution = Resolution(tune)
        self.coach = Recorder(tune)
        self.episodes = EpisodeTracker()
        self.signals = EpisodeTracker()
        self.total = self.accepted = 0
        self.peak_clt = None
        self.reasons = Counter()
        self.local_reasons = [Counter() for _ in range(256)]
        self._nearest = None
        self.seen = Counter()
        self.counts = Counter()
        self.warnings = list(tune.warnings)
        self.spark_issues = tuple(
            (tune.ign_rpm[k % 16], tune.ign_load[k // 16], v)
            for k, v in enumerate(tune.spark)
            if tune.ign_load[k // 16] >= 85 and v > 28
        )
        if self.spark_issues:
            rpm, load, val = self.spark_issues[0]
            self._warn(
                f"Ignição: {len(self.spark_issues)} ponto(s) acima de 28° com carga ≥ 85. Primeiro: {rpm:g} RPM, carga {load:g}, {val:g}°. Revise TPS / Ignição."
            )
        self.logs = []
        self.history = deque(maxlen=640)
        self.visits = [deque(maxlen=16) for _ in range(256)]
        self.breakpoints = [deque(maxlen=256) for _ in tune.itb_rpm]
        self._active = None
        self._last = None
        self._until = -1.0
        self._t = -1.0
        self._mismatch = 0
        self._consecutive_mismatch = 0
        self._serial = 0
        self._last_visit = {}
        self._last_near = {}
        self._departed = set()
        self._reserved = [deque(maxlen=240) for _ in range(256)]
        self.latest = None
        self.last_filter = ""
        self._cut_until = -1.0

    def start_log(self, name, version):
        if version and version != self.tune.version:
            raise ValueError(f"Log {version} e mapa {self.tune.version} não combinam.")
        if not version:
            self._warn("Versão ausente no log. Apenas diagnóstico; prefira MLG do projeto.")
        self.coach.start_log()
        self.episodes.split()
        self.signals.split()
        self.resolution.restart()
        self.logs.append(name)
        self._serial += 1
        self._last_near.clear()
        self._departed.clear()
        self._last, self._t, self._until, self._active = None, -1.0, -1.0, None
        self._cut_until = -1.0
        self.latest = None
        self.last_filter = ""
        self.history.clear()

    def _warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def _reject(self, reason, pause=0.0):
        self.last_filter = reason
        self.reasons[reason] += 1
        if self._nearest is not None:
            self.local_reasons[self._nearest][reason] += 1
        if pause:
            self._until = max(self._until, self._t + pause)
            self.history.clear()
            self._active = None

    def _filter(self, s, prev, dt):
        rpm, load, tps = s["RPM"], s["FuelLoad"], s["TPS"]
        flags = s["M52 Status Flags"]
        if not 0 <= flags <= 255 or int(flags) != flags or int(flags) & 0x22:
            return "Falha TPS ou corte"
        if s["CLT"] >= 100:
            return "Temperatura alta"
        if not 75 <= s["CLT"] < 100 or not -10 <= s["IAT"] <= 60 or abs(s["Gwarm"] - 100) > 0.5:
            return "Aquecimento / temperatura"
        if s["Sync status"] != 2 or s["Sync Loss #"] != 0:
            return "Sincronia"
        if s["Engine"] != 1:
            return "Regime não estacionário"
        if not 12.2 <= s["Battery V"] <= 15.2 or ("Free RAM" in s and s["Free RAM"] < 250):
            return "Tensão ou RAM"
        if (
            s["DFCO"]
            or s["PW"] <= 0.15
            or s["Hard Limiter"]
            or any(
                s.get(k, 0)
                for k in (
                    "Hard Launch",
                    "Boost cut",
                    "Soft Limiter",
                    "Fuel Cut",
                    "Engine Prot. RPM",
                    "Engine Prot. CLT",
                    "Engine Prot. MAP",
                    "Engine Prot. AFR",
                    "Engine Prot. Oil Pressure",
                    "Fuel Staging",
                )
            )
        ):
            return "Corte / DFCO"
        if s.get("Knock Active", 0) or s.get("Knock Retard", 0):
            return "Detonação indicada"
        if not (0 <= tps <= 100 and 65 <= s["Baro Pressure"] <= 108 and 10 <= s["MAP"] <= 115):
            return "Pressão / TPS inválido"
        if (self.tune.itb and (s["M52 ITB Load"] <= 0 or abs(s["M52 ITB Load"] - load) > 1)) or (
            not self.tune.itb and (abs(s["MAP"] - load) > 2 or s["M52 ITB Load"] > 0)
        ):
            return "Eixo incompatível"
        if not 600 <= rpm < 6650:
            return "Fora da faixa de estudo"
        if load < self.tune.load[0]:
            return "Abaixo da primeira linha de carga"
        if not (self.tune.rpm[0] <= rpm <= self.tune.rpm[-1] and load <= self.tune.load[-1]):
            return "Fora da tabela"
        if not 1.3 <= s["PW"] <= 30 or not 0 < s["Duty Cycle"] < 80 or (rpm > 1300 and tps < 2):
            return "Pulso / alívio"
        if not (10.5 <= s["AFR"] <= 16.8 and 11.5 <= s["AFR Target"] <= 16):
            return "Sonda / alvo"
        if abs(s["Gego"] - 100) > min(9.0, max(0.0, self.tune.ego_limit - 0.5)):
            return "Correção EGO saturada"
        if abs(s["Accel Enrich"] - 100) > 0.5 or s["M52 X Tau Corr"] != 0:
            return "Enriquecimento / X-Tau"
        if (
            abs(s.get("TPS DOT", 0)) > 8
            or abs(s.get("MAP DOT", 0)) > 25
            or abs(s.get("rpm/s", 0)) > 350
        ):
            return "Transiente"
        if prev and (
            any(
                abs(s[k] - prev[k]) > max(floor, rate * dt)
                for k, floor, rate in (
                    ("TPS", 0.51, 8),
                    ("MAP", 1.01, 25),
                    ("FuelLoad", 1.01, 25),
                    ("RPM", 15.0, 350),
                )
            )
            or s.get("VVT1 Duty") != prev.get("VVT1 Duty")
        ):
            return "Transiente"
        return None

    def _check_loaded_afr(self, s):
        # Safety triage is independent of fit eligibility: a clipped wideband
        # reading must not make an earlier low-load candidate exportable.
        now = s["Time"]
        if (
            s["DFCO"]
            or s["PW"] <= 0.15
            or s["Hard Limiter"]
            or s["RPM"] >= 6650
            or (s["TPS"] < 2 and s["RPM"] > 1300)
            or s.get("TPS DOT", 0) < -25
            or int(s["M52 Status Flags"]) & 0x20
            or any(
                s.get(k, 0)
                for k in (
                    "Fuel Cut",
                    "Soft Limiter",
                    "Hard Launch",
                    "Boost cut",
                    "Engine Prot. RPM",
                    "Engine Prot. CLT",
                )
            )
        ):
            self._cut_until = max(self._cut_until, now + 0.65)
            return
        if (
            now < self._cut_until
            or s["Sync status"] != 2
            or s["RPM"] < 600
            or s["TPS"] < 15
            or s["CLT"] < 60
        ):
            return
        loaded = (
            s["FuelLoad"] >= 65
            or s["TPS"] >= 55
            or (s["Baro Pressure"] >= 65 and s["MAP"] >= 0.85 * s["Baro Pressure"])
        )
        suspect = (
            not 10.5 <= s["AFR"] <= 16.8
            or not 11.5 <= s["AFR Target"] <= 16
            or s["AFR"] - s["AFR Target"] > 1.1
        )
        if loaded and suspect:
            self._warn(
                "Leitura de λ suspeita sob carga. Confira sonda, alvo e alimentação em dinamômetro. Isso não confirma mistura pobre."
            )

    def observe(self, s):
        self.total += 1
        self._nearest = None
        if not all(k in s for k in REQUIRED) or not all(
            type(x) in (float, int) and math.isfinite(x) for x in s.values()
        ):
            self._last = None
            self.coach.start_log()
            self._warn("Amostras ausentes ou não finitas. Sessão apenas para diagnóstico.")
            return self._reject("Dados inválidos", 0.65)
        self.coach.observe(s)
        if self.coach.invalid:
            self._warn(self.coach.invalid)
        if self.coach.vanos:
            self._warn("Comando de VANOS fora da janela do projeto. Confira a atuação física.")
        if self.coach.bad_tip:
            self._warn("Excursão de λ no transiente. Investigue a resposta antes de ajustar a VE.")
        self._check_loaded_afr(s)
        source = self.logs[-1] if self.logs else "Sessão"
        if s["CLT"] >= 103:
            self.signals.add(source, s, s, "CLT crítica (bruto)")
        elif (
            s["Time"] >= self._cut_until
            and s["TPS"] >= 15
            and s["PW"] > 0.15
            and s["Engine"] == 1
            and s["Sync status"] == 2
            and s["CLT"] >= 75
        ):
            if s["AFR"] >= 17.3:
                self.signals.add(source, s, s, "λ no limite de leitura (bruto)")
                if self.signals.current():
                    self._warn(
                        "λ no limite de leitura com injeção ativa. Confira a wideband, o escape e a alimentação antes de ajustar."
                    )
            elif s["AFR"] - s["AFR Target"] > 1.1:
                self.signals.add(source, s, s, "λ acima do alvo (bruto)")
            elif s["AFR Target"] - s["AFR"] > 0.65 and s["FuelLoad"] >= 85:
                self.signals.add(source, s, s, "λ abaixo do alvo em alta carga (bruto)")
            else:
                self.signals.split()
        else:
            self.signals.split()
        now, rpm, load = s["Time"], s["RPM"], s["FuelLoad"]
        self.peak_clt = s["CLT"] if self.peak_clt is None else max(self.peak_clt, s["CLT"])
        critical = (
            s["CLT"] >= 103
            or s.get("Knock Active", 0)
            or s.get("Knock Retard", 0)
            or s.get("Engine Prot. AFR", 0)
            or s.get("Engine Prot. Oil Pressure", 0)
        )
        if s["CLT"] >= 103:
            self._warn("CLT ≥ 103 °C. Investigue o arrefecimento antes de retomar.")
        if s.get("Knock Active", 0) or s.get("Knock Retard", 0):
            self._warn("Registro de detonação ou atraso por knock. Investigue antes de retomar.")
        if s.get("Engine Prot. AFR", 0) or s.get("Engine Prot. Oil Pressure", 0):
            self._warn("Proteção de mistura ou óleo acionada. Investigue antes de retomar.")
        dt = now - self._t
        if now < 0 or dt <= 0:
            # Some legacy logs have duplicate timestamps and short clock slips.
            if dt < -1:
                self._warn("Relógio reiniciado: separe as gravações.")
            return self._reject(
                "Tempo repetido / invertido",
                0.65 if dt < 0 or critical or self._filter(s, None, 0) else 0,
            )
        if self._last is not None and dt > 0.35:
            self.history.clear()
            self._active = self._last = None
            self._last_near.clear()
            self._departed.clear()
            self._until = now + 0.65
        prev = self._last
        self.resolution.observe(s, prev, dt)
        self._t, self._last, self.latest = now, s, s
        if (
            self.tune.rpm[0] <= rpm <= self.tune.rpm[-1]
            and self.tune.load[0] <= load <= self.tune.load[-1]
        ):
            closest = max(weights(self.tune, rpm, load), key=lambda p: p[1])[0]
            self._nearest = closest
            self.seen[closest] += 1
            # A dropped logging interval or a long dwell is not a new visit.
            # Require actual telemetry in other cells between visits.
            if prev and now - self._last_near.get(closest, now) >= 2.0:
                self._departed.add(closest)
            self._last_near[closest] = now
        problem = self._filter(s, prev, dt)
        if problem:
            if problem == "Eixo incompatível":
                self._warn(
                    "FuelLoad e o canal de conferência divergiram. Confira escala e sincronização dos canais; isso não prova erro no mapa."
                )
            return self._reject(problem, 0.65)
        # Separate descriptive ITB crossover observations from the VE estimator.
        ratio = s["MAP"] / s["Baro Pressure"]
        if self.tune.itb and self.tune.itb_rpm and abs(ratio - self.tune.baro_pct / 100) <= 0.03:
            bucket = min(range(len(self.tune.itb_rpm)), key=lambda j: abs(self.tune.itb_rpm[j] - rpm))
            if abs(self.tune.itb_rpm[bucket] - rpm) <= 300:
                self.breakpoints[bucket].append(s["TPS"])
        pressure_limit = (
            min(0.85, self.tune.baro_pct / 100 - 0.03) if self.tune.itb and self.tune.baro_pct else 0.85
        )
        reserved = rpm > 4500 or load >= 65 or s["TPS"] >= 55 or ratio >= pressure_limit
        if now < self._until:
            return self._reject("Estabilização")
        self.history.append(s)
        xs, ys = self.tune.delays
        i, f = _span(xs, rpm)
        delay = (ys[i] * (1 - f) + ys[i + 1] * f) / 1000
        # Never bridge an interruption, rollover, invalid segment or a gap.
        while len(self.history) > 1 and self.history[1]["Time"] < now - 2.8:
            self.history.popleft()
        if now - self.history[0]["Time"] < max(delay, 0.40):
            return self._reject("Aguardando histórico da sonda")
        ev = min(reversed(self.history), key=lambda x: abs(now - delay - x["Time"]))
        if (
            abs(now - delay - ev["Time"]) > 0.12
            or abs(ev["RPM"] - rpm) > 100
            or abs(ev["FuelLoad"] - load) > 2
            or abs(ev["TPS"] - s["TPS"]) > 1.5
            or abs(ev["AFR Target"] - s["AFR Target"]) > 0.2
        ):
            return self._reject("Alinhamento da sonda", 0.35)
        shape = weights(self.tune, ev["RPM"], ev["FuelLoad"])
        interpolated = sum(self.tune.ve[k] * w for k, w in shape)
        fixed = fixed_basis(self.tune, ev["RPM"], ev["FuelLoad"])
        original = lookup(self.tune.ve, fixed)
        if not original or abs(original - ev["VE1"]) > 0.01:
            self._mismatch += 1
            self._consecutive_mismatch += 1
            if self._consecutive_mismatch >= 3 or (
                self._mismatch >= 3 and self._mismatch > self.accepted * 0.10
            ):
                self._warn("VE1 não corresponde ao MSQ. Confira se houve edição ou outro acerto ativo.")
            return self._reject("VE divergente", 0.35)
        self._consecutive_mismatch = 0
        k, peak = max(shape, key=lambda p: p[1])
        error = s["AFR"] / ev["AFR Target"] * ev["Gego"] / 100 - 1
        self.coach.aligned(s, ev, k, peak)
        if (
            reserved
            or ev["RPM"] > 4500
            or ev["FuelLoad"] >= 65
            or ev["TPS"] >= 55
            or ev["MAP"] / ev["Baro Pressure"] >= pressure_limit
            or region(self.tune, k) == "Reservado"
        ):
            # Raw AFR deviation is diagnostic only; no fitted delta at high load.
            if reserved and ev["TPS"] >= 15 and s["AFR"] - ev["AFR Target"] > 1.1:
                self._warn(
                    "Desvio grande de λ em área reservada. Revise sonda e alimentação no dinamômetro."
                )
            if peak >= 0.55 and region(self.tune, k) == "Reservado":
                self._reserved[k].append(abs(s["AFR"] - ev["AFR Target"]))
            self._active = None
            return self._reject("Reservado / diagnóstico")
        if abs(error) > 0.12 or abs(s["AFR"] - ev["AFR Target"]) > 1.1:
            return self._reject("Erro excessivo: diagnosticar", 0.65)
        self.episodes.add(
            source, s, ev, "Entre nós (sem alteração)" if peak < 0.55 else "Região de VE (observação)"
        )
        self.resolution.qualify(s, ev, original * (1 + error) - interpolated)
        if peak < 0.55:
            return self._reject("Entre células")
        self.last_filter = "Amostra aceita"
        self.accepted += 1
        self.counts[k] += 1
        # Contribution to the *relative* change in interpolated VE.
        basis = tuple((j, w * self.tune.ve[j] / interpolated) for j, w in shape)
        previous = self._last_visit.get(k)
        if previous != self._active or self._active is None or now - self._active.end > 0.35:
            # A short interruption cannot create a second vote. Retain the
            # longer plateau and do not conflate two segments across a gap.
            visit = Visit(now, self._serial)
            if previous is None or previous.log != self._serial or k in self._departed:
                self.visits[k].append(visit)
            else:
                visit.earlier = self.visits[k][-1]
            self._departed.discard(k)
            self._active = self._last_visit[k] = visit
        self._active.append(
            now,
            basis,
            error,
            abs(s["AFR"] - ev["AFR Target"]),
            fixed,
            original,
            s["AFR"],
            ev["AFR Target"],
            ev["Gego"],
        )
        if self._active.earlier is not None and len(self._active.samples) > len(
            self._active.earlier.samples
        ):
            self.visits[k][-1] = self._active
            self._active.earlier = None

    def fit(self):
        cells, groups, held = [], {}, {}
        for k, base in enumerate(self.tune.ve):
            r, c = divmod(k, 16)
            obs = [o for v in self.visits[k] if (o := v.summary()) is not None]
            cell = Cell(
                k,
                self.tune.rpm[c],
                self.tune.load[r],
                base,
                base,
                region(self.tune, k),
                self.seen[k],
                self.counts[k],
                len(obs),
                sum(o.seconds for o in obs),
            )
            cells.append(cell)
            if self.local_reasons[k]:
                cell.discard = self.local_reasons[k].most_common(1)[0][0]
            if cell.zone == "Reservado":
                cell.state, cell.reason = (
                    "Reservado",
                    "Fora do recorte ou na borda. Sem proposta; alta carga exige dinamômetro.",
                )
                if len(self._reserved[k]) >= MIN_FRAMES:
                    cell.afr_error = median(self._reserved[k])
                    cell.reason += f" Desvio absoluto mediano: {cell.afr_error / SCALE:.3f} λ ({len(self._reserved[k])} amostras recentes)."
                continue
            if obs:
                held[k] = obs[-1]
                cell.afr = median(o.afr for o in obs)
                cell.target = median(o.target for o in obs)
                cell.ego = median(o.ego for o in obs)
                cell.error = median(o.error for o in obs) * 100
                cell.spread = (max(o.error for o in obs) - min(o.error for o in obs)) * 100
                cell.afr_error = median(o.afr_error for o in obs)
            if len(obs) < MIN_VISITS:
                if cell.seen:
                    cell.state = "Coletando"
                    cell.reason = f"{len(obs)}/3 visitas estáveis. Faltam dados repetidos neste ponto."
                    if self.local_reasons[k]:
                        why, n = self.local_reasons[k].most_common(1)[0]
                        cell.reason += f" Principal descarte local: {why.lower()} ({n})."
                continue
            if (
                cell.spread > 100 * MAX_SPREAD
                or max(o.noise for o in obs) > 0.015
                or any(abs(o.error) > 0.08 for o in obs)
            ):
                cell.state, cell.reason = (
                    "Revisar",
                    "Passagens discordantes ou erro grande. Revise sonda, pressão e atraso.",
                )
            elif max(abs(o.error) for o in obs) <= DEADBAND and max(o.afr_error for o in obs) <= 0.35:
                cell.state, cell.reason = (
                    "Na meta",
                    "Erro corrigido ≤ 1,2% e desvio de até 0,024 λ nas passagens válidas.",
                )
            elif min(o.error for o in obs) * max(o.error for o in obs) <= 0:
                cell.state, cell.reason = (
                    "Revisar",
                    "O sentido da correção não se repetiu. Verifique o EGO.",
                )
            else:
                groups[k] = obs
        for k, x in _solve(groups, self.resolution.edges).items():
            cell = cells[k]
            limit = int(cell.base * STEP + 1e-9)
            cell.new = max(
                1, cell.base - limit, min(255, cell.base + limit, round(cell.base * (1 + x)))
            )
            if cell.new == cell.base:
                cell.state, cell.reason = (
                    "Revisar",
                    "A resolução inteira da VE não permite confirmar melhora.",
                )
            else:
                cell.state, cell.reason = (
                    "Proposta",
                    "Ajuste conjunto. Melhora estimada na última visita; ainda não medida no motor.",
                )
        _check_surface(cells, held, self.resolution.edges)
        if self.warnings:
            for cell in cells:
                cell.after = cell.before
                if cell.state in ("Proposta", "Na meta"):
                    cell.state, cell.reason, cell.new = "Revisar", self.warnings[0], cell.base
        changes = [c for c in cells if c.new != c.base]
        before = median(c.before for c in changes) if changes else None
        after = median(c.after for c in changes) if changes else None
        spark = self.spark_issues
        points = []
        for rpm, ref, readings in zip(self.tune.itb_rpm, self.tune.switch, self.breakpoints):
            if len(readings) >= 10:
                points.append((rpm, len(readings), median(readings), ref))
        return Report(
            self.tune,
            cells,
            self.total,
            self.accepted,
            self.reasons.copy(),
            tuple(self.warnings),
            " · ".join(self.logs),
            self.demo,
            self.peak_clt,
            tuple(points),
            tuple(spark),
            before,
            after,
            self.resolution.snapshot(bool(self.warnings or spark)),
            last_frame=tuple(
                self.latest[key] for key in ("Time", "RPM", "FuelLoad", "AFR", "AFR Target", "CLT")
            )
            if self.latest
            else (),
            last_filter=self.last_filter,
            guide=self.coach.snapshot(),
            episodes=self.signals.snapshot() + self.episodes.snapshot(),
        )
