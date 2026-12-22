"""Evidence for guided M52 calibration. No I/O and no authority to change an ECU."""

from __future__ import annotations

from bisect import bisect_right
from collections import deque
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from statistics import median

SCALE = 14.7  # internal compatibility representation, not fuel stoichiometry
MAX_ERROR = 0.024
STAGE_B = (16, 20, 26, 30, 36, 40, 46, 50, 56, 62, 68, 74, 82, 88, 94, 100)
POINTS = (800, 1500, 2500, 4000, 5500, 7000)
REFERENCE = (8, 10, 13, 16.5, 20, 27)
STAGES = ("Base MAP", "Virada ITB", "Carga híbrida", "VE aberta", "Malha EGO", "Transientes")
ZONES = ("Lenta", "Speed Density", "Transição", "Ponte", "Alpha-N", "Alta carga")


def lam(number):
    return f"{number / SCALE:.3f}".replace(".", ",") + " λ"


def number(value, default=None):
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


def values(options, key):
    try:
        return tuple(map(float, options.get(key, "").split()))
    except ValueError:
        return ()


def zone(rpm, load):
    if 600 <= rpm <= 1100 and 16 <= load <= 46:
        return 0
    if not 1100 < rpm <= 6500:
        return None
    if 20 <= load < 46:
        return 1
    if 46 <= load <= 56:
        return 2
    if 56 < load < 62:
        return 3
    if 62 <= load < 85:
        return 4
    if 85 <= load <= 100:
        return 5
    return None


@dataclass(frozen=True)
class Evidence:
    frame: tuple
    koeo: bool
    pedal: int
    warm: float
    idle: float
    crossings: tuple
    ego_time: float
    ego_range: tuple
    tips: tuple
    dfco: int
    max_tip: float | None
    vanos: int
    thermal: float | None
    invalid: str
    holds: tuple
    coverage: tuple
    vanos_seen: tuple
    ego_active: bool
    bad_tip: bool
    liveness: int


class Recorder:
    """Use every frame, not just the slower UI refresh. Break continuity at file boundaries."""

    def __init__(self, tune):
        self.tune = tune
        self.frame = ()
        self.koeo = False
        self.pedal = 0
        self.warm = self.idle = 0.0
        self.crossings = [deque(maxlen=16) for _ in POINTS]
        self.ego_time = 0.0
        self.ego_min = self.ego_max = None
        self.tips = [0, 0]
        self.max_tip = None
        self.vanos = 0
        self.dfco = 0
        self.thermal = None
        self.invalid = ""
        self.coverage = {}
        self.vanos_seen = set()
        self.ego_active = False
        self.bad_tip = False
        self.liveness = 0
        self.start_log()

    def start_log(self):
        self.prev = None
        self._baro = self._idle = self._warm = self._ego = self._cut = 0.0
        self._armed = None
        self._pedal = 0
        self._tip = None
        self._motion = deque(maxlen=100)
        self._last_tip = -10.0
        self._trims = deque(maxlen=600)
        self._cut_ok = False
        self._cross_at = -10.0
        self._run = None
        self._left = {}
        self._away = {}
        self._trim_changes = deque(maxlen=2500)
        self._last_trim = None
        self._settle_until = -1.0
        self._entry = False
        self._recovery = None
        self._sweep = []
        self._previous_hold = set()

    def snapshot(self):
        return Evidence(
            self.frame,
            self.koeo,
            self.pedal,
            self.warm,
            self.idle,
            tuple(tuple(x) for x in self.crossings),
            self.ego_time,
            (self.ego_min, self.ego_max),
            tuple(self.tips),
            self.dfco,
            self.max_tip,
            self.vanos,
            self.thermal,
            self.invalid,
            (self._baro, self._warm, self._idle, self._ego),
            tuple((k, len(v), max(v)) for k, v in self.coverage.items() if v),
            tuple(sorted(self.vanos_seen)),
            self.ego_active,
            self.bad_tip,
            self.liveness,
        )

    def aligned(self, s, ev, k, peak):
        # This coverage ledger is observational only. It does not authorize any VE writes.
        if (
            not self.tune.itb
            or self.tune.ego_limit != 0
            or peak < 0.55
            or s["Gego"] != 100
            or ev["Gego"] != 100
            or not 75 <= s["CLT"] < 96
            or self.invalid
        ):
            self._run = None
            return
        now = s["Time"]
        err = abs(s["AFR"] - ev["AFR Target"]) / SCALE
        if self._run is None or self._run[0] != k or not 0 < now - self._run[1] <= 0.35:
            independent = k not in self._left or (k in self._away and now - self._away[k] >= 2.0)
            self._run = [k, now, deque(maxlen=240), independent, False]
        _, _, window, independent, saved = self._run
        for other in self._left:
            if other != k:
                self._away.setdefault(other, now)
        self._away.pop(k, None)
        self._left[k] = now
        self._run[1] = now
        window.append((now, err))
        if independent and len(window) >= 10 and now - window[0][0] >= 1.2 - 1e-8:
            error = sum(v for _, v in window) / len(window)
            records = self.coverage.setdefault(k, deque(maxlen=3))
            if saved:
                records[-1] = max(records[-1], error)
            else:
                records.append(error)
                self._run[4] = True

    def observe(self, s):
        t, rpm, load, baro, mp, tps = (
            s["Time"],
            s["RPM"],
            s["FuelLoad"],
            s["Baro Pressure"],
            s["MAP"],
            s["TPS"],
        )
        prev = self.prev
        dt = t - prev["Time"] if prev else 0.0
        clt = s["CLT"]
        self.thermal = max(clt, self.thermal) if self.thermal is not None else clt
        if self.thermal >= 103:
            self.invalid = (
                "CLT crítica ≥ 103 °C. Se estiver em operação, pare em segurança e desligue o motor."
            )
        elif self.thermal >= 100:
            self.invalid = "CLT ≥ 100 °C. Interrompa o ensaio e verifique o arrefecimento."
        elif not self.invalid:
            if (
                s.get("Free RAM", 250) < 250
                or int(s["M52 Status Flags"]) & 2
                or s.get("Knock Active", 0)
                or s.get("Knock Retard", 0)
                or s["Sync Loss #"]
                or (rpm >= 600 and s["Sync status"] != 2)
            ):
                self.invalid = "Confira TPS, memória, sincronismo e detonação antes de retomar."
            elif (
                rpm >= 6650
                or int(s["M52 Status Flags"]) & 32
                or any(
                    s.get(key, 0)
                    for key in (
                        "Hard Limiter",
                        "Soft Limiter",
                        "Hard Launch",
                        "Boost cut",
                        "Engine Prot. RPM",
                        "Engine Prot. CLT",
                        "Engine Prot. MAP",
                        "Engine Prot. AFR",
                        "Engine Prot. Oil Pressure",
                    )
                )
            ):
                self.invalid = "Limite ou proteção acionada. Interrompa a coleta e investigue."
            elif clt >= 96:
                self.invalid = "CLT ≥ 96 °C. Pause e verifique o arrefecimento antes de nova coleta."
            elif s.get("IgnitionLoad", 0) >= 85 and s.get("Advance 1", 0) > 28:
                self.invalid = "Avanço acima de 28° em carga ≥ 85. Revise as tabelas e correções."
        if prev and dt == 0:
            return
        if prev and dt < 0:
            self.invalid = self.invalid or "Relógio do log voltou. Separe as gravações."
        if not 0 < dt <= 0.35:
            seen = self._left
            self.start_log()
            prev = None
            dt = 0.0
            self._left = dict.fromkeys(seen, t)
        self.liveness += 1
        self.prev = s
        measured = s["AFR"] / SCALE
        target = s["AFR Target"] / SCALE
        self.frame = (t, rpm, load, baro, mp, tps, clt, measured, target, s["Gego"], s["PW"])
        off = (
            rpm == 0
            and s["PW"] <= 0.15
            and 65 <= baro <= 108
            and abs(mp - baro) <= 5
            and 11.8 <= s["Battery V"] <= 15.2
            and not self.invalid
        )
        if off:
            self._baro += dt
            if self._baro >= 1:
                self.koeo = True
                if self._pedal == 0 and 0 <= tps <= 1:
                    self._pedal = 1
                    self._sweep = [0]
                elif self._pedal in (1, 2):
                    change = (tps - self._sweep[-1]) * (1 if self._pedal == 1 else -1)
                    if not 0 <= tps <= 100 or change < -2 or change > 20:
                        self._pedal = 0
                    else:
                        self._sweep.append(tps)
                        if self._pedal == 1 and tps >= 99:
                            self._pedal = 2
                        elif self._pedal == 2 and tps <= 1:
                            self._pedal = 3
                        self._sweep = self._sweep[-1:]
                self.pedal = max(self.pedal, self._pedal)
        else:
            self._baro = 0.0
            self._pedal = 0
        running = (
            600 <= rpm < 6650
            and s["Sync status"] == 2
            and 75 <= clt < 96
            and 12.2 <= s["Battery V"] <= 15.2
            and 65 <= baro <= 108
            and 10 <= mp <= 115
            and 0 <= tps <= 100
            and not s["Hard Limiter"]
            and not s.get("Soft Limiter", 0)
            and not self.invalid
        )
        cut = s.get("Fuel Cut", 0) or s.get("Fuel Staging", 0)
        if cut or s["DFCO"] or s["PW"] <= 0.15:
            self._settle_until = t + 0.65
        fuel = (
            running
            and t >= self._settle_until
            and not s["DFCO"]
            and s["PW"] > 0.15
            and 0.714 <= measured <= 1.143
            and 0.69 <= target <= 1.12
        )
        compatible = (
            abs(s["M52 ITB Load"] - load) <= 1 and s["M52 ITB Load"] > 0
            if self.tune.itb
            else abs(mp - load) <= 2 and s["M52 ITB Load"] == 0
        )
        steady = (
            fuel
            and compatible
            and 0 < s["Duty Cycle"] < 80
            and not s["M52 X Tau Corr"]
            and s["Engine"] == 1
            and abs(s["Gwarm"] - 100) <= 0.5
            and abs(s["Accel Enrich"] - 100) <= 0.5
            and abs(s.get("TPS DOT", 0)) <= 8
            and abs(s.get("rpm/s", 0)) <= 350
            and abs(s.get("MAP DOT", 0)) <= 25
            and prev
            and dt
            and abs(prev["RPM"] - rpm) <= max(15, 350 * dt)
            and abs(prev["MAP"] - mp) <= max(1, 25 * dt)
            and abs(prev["TPS"] - tps) <= max(0.51, 8 * dt)
            and s.get("VVT1 Duty") == prev.get("VVT1 Duty")
        )

        def hold(key, condition, elapsed):
            if not condition:
                self._previous_hold.discard(key)
                return 0.0
            if key in self._previous_hold:
                return elapsed + dt
            self._previous_hold.add(key)
            return 0.0

        self._warm = hold("warm", running, self._warm)
        self.warm = max(self.warm, self._warm)
        idle = (
            steady
            and 600 <= rpm <= 1100
            and tps <= 1.5
            and abs(measured - 1) <= MAX_ERROR
            and abs(target - 1) <= 0.01
            and s["Gego"] == 100
            and s.get("VVT1 Duty", 0) == 0
        )
        self._idle = hold("idle", idle, self._idle)
        self.idle = max(self.idle, self._idle)
        if fuel and compatible and "VVT1 Duty" in s:
            duty = s["VVT1 Duty"]
            if not 0 <= duty <= 100 or (duty > 0 and not 1500 <= rpm <= 4800):
                self.vanos += 1
            elif duty > 0 and load >= 50:
                self.vanos_seen.add("on")
            elif duty == 0 and rpm < 1500:
                self.vanos_seen.add("low")
            elif duty == 0 and rpm > 4800:
                self.vanos_seen.add("high")
        # A slow opening is required throughout the approach. Pressure alone is not a sweep.
        if not steady or self.tune.itb or self.tune.nonlinear or s["Gego"] != 100:
            self._armed = None
        else:
            ratio = mp / baro
            idx = min(range(5), key=lambda i: abs(rpm - POINTS[i]))
            if self._armed and (
                idx != self._armed[0]
                or tps < prev["TPS"]
                or t - self._armed[2] > 5
                or abs(baro - self._armed[3]) > 1
            ):
                self._armed = None
            if abs(rpm - POINTS[idx]) > 100:
                self._armed = None
            elif ratio < 0.87 and not self._armed:
                self._armed = (idx, tps, t, baro)
            elif ratio >= 0.90 and self._armed:
                _, initial, start, _ = self._armed
                self._armed = None
                prior = prev["MAP"] / prev["Baro Pressure"]
                if (
                    0.86 <= prior < 0.90
                    and ratio <= 0.94
                    and t - self._cross_at >= 2
                    and t - start >= 0.25
                    and abs(rpm - prev["RPM"]) <= 100
                ):
                    value = prev["TPS"] + (0.90 - prior) / (ratio - prior) * (tps - prev["TPS"])
                    if 1 <= value <= 95 and value - initial >= 1:
                        self.crossings[idx].append(value)
                        self._cross_at = t
        # Consecutive cruise only. A neutral or frozen Gego cannot prove active regulation.
        trim = s["Gego"]
        if (
            steady
            and 1100 <= rpm <= 4500
            and 20 <= load < 46
            and 2 <= tps < 55
            and mp / baro < 0.85
            and 95 <= trim <= 105
            and abs(measured - target) <= MAX_ERROR
        ):
            self._trims.append((t, trim))
            while self._trims and t - self._trims[0][0] > 10:
                self._trims.popleft()
            vals = [x - 100 for _, x in self._trims if abs(x - 100) >= 2]
            if sum(a * b < 0 for a, b in pairwise(vals)) >= 6:
                self._reset_trim()
            else:
                self._ego = hold("ego", True, self._ego)
                if self._last_trim is not None and round(trim) != self._last_trim:
                    self._trim_changes.append(t)
                self._last_trim = round(trim)
                while self._trim_changes and t - self._trim_changes[0] > 600:
                    self._trim_changes.popleft()
                # Require activity throughout the window; one outlier is not regulation.
                if self._ego >= 600 - 1e-6 and len(self._trim_changes) >= 10:
                    slices = {int((t - ts) // 60) for ts in self._trim_changes}
                    if all(k in slices for k in range(10)):
                        self.ego_active = True
                self.ego_time = max(self.ego_time, self._ego)
                if self.ego_min is None:
                    self.ego_min = self.ego_max = trim
                self.ego_min = min(self.ego_min, trim)
                self.ego_max = max(self.ego_max, trim)
        else:
            self._reset_trim()
        # Credit only a complete in-log event. A flag alone is not fuel cut or recovery.
        if s["DFCO"]:
            if not prev or not prev["DFCO"]:
                self._entry = bool(
                    prev and prev["PW"] > 0.15 and not prev.get("Fuel Cut", 0) and rpm >= 2500
                )
                self._cut = 0.0
                self._cut_ok = False
                self._recovery = None
            if not running or s["PW"] != 0 or tps >= 2 or s.get("Fuel Staging", 0):
                self._entry = self._cut_ok = False
            if self._entry:
                self._cut += dt if prev["DFCO"] else 0
                self._cut_ok = self._cut >= 0.4 - 1e-8
        elif self._cut_ok:
            if not running or cut or s["PW"] <= 0.15 or not compatible or s["Engine"] != 1:
                self._cut_ok = False
            elif t >= self._settle_until:
                if not fuel or not 0.714 <= measured <= 1.10:
                    self._cut_ok = False
                elif self._recovery is None:
                    self._recovery = t
                elif t - self._recovery >= 0.4 - 1e-8:
                    self.dfco += 1
                    self._cut_ok = False
        if not running or t < self._settle_until or not compatible or not prev or not dt:
            self._tip = None
            self._motion.clear()
            return
        self._motion.append((t, tps, s["M52 X Tau Corr"]))
        while self._motion and t - self._motion[0][0] > 0.55:
            self._motion.popleft()
        rate = (tps - prev["TPS"]) / dt
        if self._tip and t >= self._tip[0]:
            start, direction, samples = self._tip
            if t - start <= 0.45:
                samples.append(measured)
                if not fuel or measured > 1.10 or measured < target - 0.10:
                    self.bad_tip = True
            else:
                if len(samples) >= 3 and not self.bad_tip:
                    self.tips[direction] += 1
                    self.max_tip = max(self.max_tip or 0.0, max(samples))
                self._tip = None
        opening = rate > 40 and tps >= 55 and min(x[1] for x in self._motion) <= 25
        closing = rate < -40 and tps <= 25 and max(x[1] for x in self._motion) >= 55
        response = any(x[2] * (1 if opening else -1) > 0 for x in self._motion)
        if (
            (opening or closing)
            and response
            and t - self._last_tip >= 1.5
            and 1500 <= rpm <= 4500
            and fuel
        ):
            xs, ys = self.tune.delays
            i = min(range(len(xs)), key=lambda i: abs(xs[i] - rpm))
            self._tip = (t + ys[i] / 1000, int(rate < 0), [])
            self._last_tip = t

    def _reset_trim(self):
        self._ego = 0.0
        self._trims.clear()
        self._trim_changes.clear()
        self._last_trim = None
        self._previous_hold.discard("ego")


@dataclass(frozen=True)
class Goal:
    title: str
    evidence: str
    instruction: str
    where: str
    ok: bool
    point: int | None = None


@dataclass(frozen=True)
class Stage:
    title: str
    goals: tuple
    why: str

    @property
    def next(self):
        return next((g for g in self.goals if not g.ok), None)

    @property
    def score(self):
        return sum(g.ok for g in self.goals)


def switch_result(readings):
    return median(readings) if len(readings) >= 3 and max(readings) - min(readings) <= 2 else None


def mapped(tune, x):
    # Match m52InterpU8 on the half-percent grid, not a second transform of logged ITB TPS.
    if not tune.nonlinear:
        return x
    i = max(0, min(6, bisect_right(tune.tps_x, x) - 1))
    lo, hi = tune.tps_x[i : i + 2]
    a, b = tune.tps_y[i : i + 2]
    return a + int((b - a) * (round(x * 2) - lo * 2) / (hi - lo)) * 0.5


@lru_cache(maxsize=16)
def spark_guard(rpm, load, adv):
    """Check even non-node loads against Speeduino Q8 (+40 storage bias)."""
    if (
        len(adv) != 256
        or len(rpm) != 16
        or len(load) != 16
        or any(a >= b for axis in (rpm, load) for a, b in pairwise(axis))
        or any(int(x) != x for x in rpm + load + adv)
    ):
        return False
    if rpm[0] > 600 or rpm[-1] < 6800 or load[0] > 85 or load[-1] < 100:
        return False
    if any(v > 28 for k, v in enumerate(adv) if load[k // 16] >= 85):
        return False
    # Nonnegative corner weights sum to at most 258/256: 68*258 >> 8 is 68.
    if max(adv[(bisect_right(load, 85) - 1) * 16 :]) <= 28:
        return True
    from types import SimpleNamespace

    from .analysis import fixed_basis, lookup

    axes = SimpleNamespace(rpm=tuple(map(int, rpm)), load=tuple(map(int, load)))
    table = tuple(int(x) + 40 for x in adv)
    # Above the first node >=85 all contributing corners are already bounded.
    high = min(100, axes.load[bisect_right(axes.load, 85)])
    return all(
        lookup(table, fixed_basis(axes, x, y)) <= 68 for y in range(85, high) for x in range(600, 6801)
    )


def vvt_valid(cfg):
    load, rpm, table = (values(cfg, k) for k in ("loadBinsVVT", "rpmBinsVVT", "vvtTable"))
    return (
        len(load) == len(rpm) == 8
        and len(table) == 64
        and all(a < b for axis in (load, rpm) for a, b in pairwise(axis))
        and 16 <= load[0] <= 30
        and load[-1] == 100
        and 0 < rpm[0] < 1500
        and 4800 < rpm[-1] <= 15000
        and all(x.is_integer() for x in rpm + load)
        and any(table)
        and all(0 <= v <= 100 and (not v or 1500 <= rpm[k % 8] <= 4800) for k, v in enumerate(table))
    )


def measured_cells(report):
    coverage = {k: (n, err) for k, n, err in report.guide.coverage}
    return {
        c.index
        for c in report.cells
        if c.index in coverage
        and coverage[c.index][0] >= 3
        and coverage[c.index][1] <= MAX_ERROR
        and c.state in ("Na meta", "Reservado")
    }


def build_stages(report, readings=()):
    tune, e = report.tune, report.guide
    cfg = {k: v.strip('"').strip() for k, v in tune.calibration}
    master = "M52 Advanced → Master Feature Switches, Failsafe & Rev Hyst"
    ego = "Tuning → AFR/O2"
    ve = "Tuning → VE Table"
    itb = "M52 Advanced → ITB Blended Load Settings"
    switches = "M52 Advanced → ITB Switchpoint Curve (TPS vs RPM)"
    goals = []
    stages = []

    def goal(title, ok, evidence, action, path, point=None):
        goals.append(Goal(title, str(evidence), action, path, bool(ok), point))

    def setting(name, expected, title, path=master):
        v = cfg.get(name, "ausente")
        match = v == expected if isinstance(expected, str) else number(v) == expected
        goal(
            title,
            match,
            f"{v}  /  referência: {expected}",
            (
                "Não altere a fonte de carga em operação. Valide primeiro as duas tabelas em cópia offline e em bancada."
                if name == "m52ItbIgnVvtEnable"
                else f"Confira {title}. Compare com {expected}. Salve e reabra a cópia do MSQ."
            ),
            path,
        )

    def close(why):
        stages.append(Stage(STAGES[len(stages)], tuple(goals), why))
        goals.clear()

    def loop_off():
        setting("egoLimit", 0, "Controller Auth +/-", ego)

    def base():
        for key, name in [
            ("m52ItbLoadEnable", "ITB Blended Load (Fuel VE/AFR)"),
            ("m52NlTpsEnable", "Non-Linear TPS Curve"),
            ("m52ItbIgnVvtEnable", "ITB Load on Ignition & VANOS"),
            ("m52XTauEnable", "Wall-Wetting (X-Tau) Transients"),
        ]:
            setting(key, "Disabled", name)

    def blended():
        setting("m52ItbLoadEnable", "Enabled", "ITB Blended Load (Fuel VE/AFR)")
        setting("m52ItbIgnVvtEnable", "Disabled", "ITB Load on Ignition & VANOS")
        setting("m52XTauEnable", "Disabled", "Wall-Wetting (X-Tau) Transients")

    goal(
        "Limites e catalisador",
        cfg.get("engineProtectType") == "Fuel Only"
        and cfg.get("hardCutType") == "Full"
        and cfg.get("m52RevHystEnable") == "Enabled"
        and tuple(
            number(cfg.get(k))
            for k in ("SoftRevLim", "m52SoftLimFineRpm", "hardRevLim", "m52RevLimHystRpm")
        )
        == (6600, 50, 6800, 120),
        "Fuel Only · Full · 6.650 / 6.800 · 120 RPM exigidos",
        "Confira o corte por combustível e a histerese. Não use Spark Only.",
        "Tuning → Engine Protection → Common Engine Protection / Rev Limiters",
    )
    base()
    for name, title in [
        ("m52ChargeTempEnable", "Charge Temp Blending (IAT/CLT)"),
        ("m52EgoDelayEnable", "EGO Transport Delay"),
        ("m52TpsFailEnable", "TPS ADC Plausibility Failsafe"),
    ]:
        setting(name, "Enabled", title)
    for name, expected, txt in [
        ("tpsFailMinAdc", 15, "TPS Valid Min Raw ADC (0-255)"),
        ("tpsFailMaxAdc", 252, "TPS Valid Max Raw ADC (0-255)"),
    ]:
        setting(name, expected, txt)
    setting("useExtBaro", "Yes", "Use external Baro sensor", "Tools → Calibrate Pressure Sensors")
    setting("ADCFILTER_TPS", 8, "Throttle Position sensor", "Tools → Set analog sensor filters")
    loop_off()
    goal(
        "Contato ligado · motor parado",
        e.koeo,
        "MAP e Baro a até 5 kPa por 1 s",
        "Com motor desligado, confira MAP e Baro no log. Registre a tensão e o pulso nulo.",
        "Engine MAP / Baro Pressure",
    )
    goal(
        "Varredura do TPS",
        e.pedal == 3,
        f"{e.pedal}/3 · solto, aberto, solto",
        "Com o motor desligado, registre o pedal de 0 a 100% e de volta a zero. Confira a curva sem falhas.",
        "Throttle Position",
    )
    goal(
        "Temperatura estável",
        e.warm >= 10,
        f"{e.warm:.1f} / 10 s · 75 a <96 °C",
        "Observe a temperatura. Aguarde estabilidade no intervalo de estudo.",
        "Coolant Temp",
    )
    goal(
        "Lenta em malha aberta",
        e.idle >= 15,
        f"{e.idle:.1f} / 15 s · 1,000 ± 0,024 λ",
        "Confira a lenta estável, a sonda e o alvo de 1,000 λ. Não altere uma célula por uma oscilação.",
        ve,
    )
    close(
        "Isole o combustível em MAP. Antes de mudar o eixo, salve o mapa que funciona e confirme a base em bancada."
    )
    base()
    loop_off()
    for i, rpm in enumerate(POINTS[:-1]):
        read = e.crossings[i]
        value = switch_result(read)
        info = (
            f"{len(read)} cruzamentos · "
            + (f"{value:.1f}% TPS" if value is not None else "sem estimativa")
            + f" · referência {REFERENCE[i]:g}%"
        )
        goal(
            f"{rpm} RPM · TPS linear",
            value is not None,
            info,
            "Analise três cruzamentos ascendentes de 90% do Baro em dinamômetro. Não provoque carga em baixa rotação na rua.",
            switches,
        )
    close(
        "Use MAP ÷ Baro, não 82 kPa fixos. O fluxo cresce com a rotação; os valores de referência não são medidas. 7.000 RPM é só uma âncora acima do corte. Nunca persiga esse giro."
    )
    blended()
    loop_off()
    setting("itbBaroSwitchPct", 90, "Baro Saturation Threshold (%Baro)", itb)
    setting("itbBlendBand", 2, "Smooth Blend Half-Band (%TPS)", itb)
    goal(
        "Eixo da virada",
        tune.itb_rpm == POINTS,
        " / ".join(f"{i:g}" for i in tune.itb_rpm),
        "Compare os seis pontos em ordem crescente. O último é apenas âncora.",
        switches,
    )
    match = (
        len(readings) == 5
        and len(tune.switch) == 6
        and all(
            v is not None and abs(mapped(tune, v) - actual) <= 0.5
            for v, actual in zip(readings, tune.switch)
        )
    )
    valid_curve = len(tune.switch) == 6 and all(
        1 <= x <= 95 and (x * 2).is_integer() for x in map(float, tune.switch)
    )
    goal(
        "Switch TPS %",
        valid_curve and match,
        "MSQ: "
        + " / ".join(f"{v:g}" for v in tune.switch)
        + " · "
        + (
            "medido → escala do mapa: " + " / ".join(f"{mapped(tune, v):g}" for v in readings)
            if readings
            else "falta a fase 2"
        ),
        "Compare as cinco medianas na escala do MSQ (±0,5 ponto). O sexto ponto é âncora, não medição.",
        switches,
    )
    goal(
        "Linha de transição",
        tune.switch_load == (50,) * 6,
        " / ".join(f"{v:g}" for v in tune.switch_load) or "sem dados",
        "Confira a curva de carga de transição de referência em 50%.",
        "M52 Advanced → ITB Switch Load Curve (%Load vs RPM)",
    )
    other = values(cfg, "loadBinsAFR")
    goal(
        "Eixos VE e alvo",
        tune.itb and tune.load == other and tune.load[0] == 16 and tune.load[-1] == 100,
        " / ".join(map(str, tune.load)),
        "Alvo: "
        + " / ".join(f"{v:g}" for v in other)
        + " • Stage B: "
        + " / ".join(map(str, STAGE_B))
        + ". Não troque apenas os rótulos.",
        ve + " / Tuning → Lambda Target Table",
    )
    goal(
        "Escala de TPS",
        not tune.nonlinear
        or (
            tune.tps_x[0] == 0
            and tune.tps_x[-1] == 100
            and tune.tps_y[0] == 0
            and tune.tps_y[-1] == 100
            and all(a < b for a, b in zip(tune.tps_y, tune.tps_y[1:]))
        ),
        "TPS remapeado" if tune.nonlinear else "TPS linear",
        "Confira se a curva é crescente de 0 a 100%. Nunca aplique o remapeamento duas vezes.",
        "M52 Advanced → Non-Linear TPS Curve",
    )
    close(
        "A carga ITB é percentual, mesmo se o rótulo indicar kPa. A grade Stage B é referência, não uma ordem para substituir a sua. Confirme a conversão dos pontos medidos antes de avançar."
    )
    blended()
    loop_off()
    converged = measured_cells(report)
    for z, name in enumerate(ZONES):
        pool = [c for c in report.cells if zone(c.rpm, c.load) == z]
        if not pool and z == 3:
            continue
        done = [c for c in pool if c.index in converged]
        target = 1.0 if z in (0, 5) else 0.8
        unresolved = any(c.state in ("Revisar", "Proposta") for c in pool)
        eligible = bool(pool) and len(done) >= len(pool) * target and not unresolved
        pending = [c for c in pool if c not in done]
        focus = max(pending, key=lambda c: (c.state in ("Revisar", "Proposta"), c.count), default=None)
        note = "Só dinamômetro. Sem proposta automática nesta faixa. " if z >= 4 else ""
        if unresolved:
            note += "Ainda há divergências ou propostas sem nova medição. "
        goal(
            name,
            eligible,
            f"{len(done)}/{len(pool)} na meta · mínimo {target:.0%}",
            note
            + "Confira três visitas por ponto e o erro absoluto de até 0,024 λ. Verifique os dois lados do degrau.",
            ve,
            focus.index if focus else None,
        )
    close(
        "Não confunda cobertura com convergência. Uma proposta não conta como resultado medido. A região reservada exige validação externa em dinamômetro. Não há prêmio por acelerar."
    )
    blended()
    for key, v, name in [
        ("egoAlgorithm", "PID", "Algorithm"),
        ("egoCount", 8, "Ignition Events per Step"),
        ("egoLimit", 10, "Controller Auth +/-"),
        ("egoRPM", 1000, "Active Above RPM"),
        ("egoTPSMax", 70, "Active Below TPS"),
    ]:
        setting(key, v, name, ego)
    for key, target, name in [
        ("ego_min_lambda", 0.690, "Only correct above"),
        ("ego_max_lambda", 1.120, "and correct below"),
    ]:
        v = number(cfg.get(key))
        goal(
            name,
            v is not None and abs(v - target) <= 0.005,
            f"{v:.3f} λ / ref. {target:.3f} λ" if v else "ausente",
            f"Confira a referência de {target:.3f} λ e a resolução do campo.",
            ego,
        )
    setting("m52EgoDelayEnable", "Enabled", "EGO Transport Delay")
    goal(
        "Atraso de transporte",
        tune.delays == ((800, 1500, 2500, 3500, 5000, 6500), (480, 320, 220, 160, 120, 100)),
        " / ".join(f"{v:g}" for v in tune.delays[1]) + " ms",
        "Compare o atraso por RPM com a resposta da sonda.",
        "M52 Advanced → EGO Transport Delay (ms vs RPM)",
    )
    goal(
        "Cruzeiro contínuo",
        e.ego_active,
        f"{e.ego_time:.1f} / 600 s · EGO 95–105% · variação por minuto",
        "Analise o trecho estável. Procure saturação, oscilação ou sinal congelado. Não persiga a pontuação na rua.",
        ego,
    )
    close(
        "Use a malha fechada para conferir a base. Uma correção congelada em 100% não comprova que o PID está ativo."
    )
    setting("m52ItbLoadEnable", "Enabled", "ITB Blended Load (Fuel VE/AFR)")
    ae = values(cfg, "taeRates")
    goal(
        "Estratégia de transientes",
        tune.xtau and len(ae) == 4 and not any(ae) and cfg.get("aeMode") == "TPS",
        f"X-Tau: {'ON' if tune.xtau else 'OFF'} · Added: " + ", ".join(f"{v:g}" for v in ae),
        "Revise a estratégia com o calibrador. Não desative o enriquecimento sem uma alternativa validada.",
        "Tuning → Acceleration Enrichment → TPS based AE / M52 Advanced → Wall-Wetting (X-Tau) Settings",
    )
    goal(
        "Abertura e alívio",
        min(e.tips) >= 3 and e.max_tip is not None and e.max_tip <= 1.10 and not e.bad_tip,
        f"{e.tips[0]} aberturas · {e.tips[1]} alívios",
        "Confira três eventos distintos de cada tipo no dinamômetro. Investigue picos acima de 1,100 λ e excesso no alívio.",
        "M52 Advanced → Wall-Wetting (X-Tau) Settings",
    )
    goal(
        "Configuração DFCO",
        cfg.get("dfcoEnabled") == "On" and number(cfg.get("dfcoMinCLT")) == 55,
        f"{cfg.get('dfcoEnabled', '?')} · {cfg.get('dfcoMinCLT', '?')} °C / referência On · 55 °C",
        "Revise o corte e a temperatura mínima na cópia offline.",
        "Tuning → Acceleration Enrichment → Deceleration Fuel Cutoff (DFCO)",
    )
    goal(
        "Corte de desaceleração",
        e.dfco > 0,
        f"{e.dfco} cortes com pulso nulo e retomada",
        "Confirme o mínimo de 55 °C. Verifique o pulso zero durante o corte e a retomada sem tranco.",
        "Tuning → Acceleration Enrichment → Deceleration Fuel Cutoff (DFCO)",
    )
    secondary = values(cfg, "advTable2")
    isolated = cfg.get("spark2Mode") == "Off" or (
        cfg.get("spark2Mode") == "Added"
        and len(secondary) == 256
        and all(-40 <= v <= 0 for v in secondary)
    )
    guard = spark_guard(tune.ign_rpm, tune.ign_load, tune.spark)
    goal(
        "Conversão da ignição",
        guard and isolated and tune.ign_load == tune.load and cfg.get("ignAlgorithm") == "MAP",
        f"{len(report.spark_issues)} nós acima de 28° · interpolação: "
        + ("ok" if guard else "revisar"),
        "Valide fora da ECU os valores reescalonados e a segunda tabela. Não basta mudar os rótulos de kPa.",
        "Tuning → Spark Table / Spark → Spark Settings",
    )
    goal(
        "Conversão do VANOS",
        vvt_valid(cfg) and cfg.get("vvtEnabled") == "On" and cfg.get("vvtLoadSource") == "MAP",
        " / ".join(f"{v:g}" for v in values(cfg, "loadBinsVVT")),
        "Confira os oito pontos, a carga, a janela e os comandos. Só compare offline.",
        "Accessories → VVT Target/Duty",
    )
    setting("m52ItbIgnVvtEnable", "Enabled", "ITB Load on Ignition & VANOS")
    goal(
        "Janela VANOS",
        e.vanos == 0 and len(e.vanos_seen) == 3,
        f"{e.vanos} fora da janela · {len(e.vanos_seen)}/3 estados",
        "Exija comando ativo sob carga dentro de 1.500–4.800 RPM e inativo acima e abaixo. Comando não prova posição.",
        "Accessories → VVT Control",
    )
    close(
        "Exija validação de torque, detonação, temperaturas, eixos e recuperação de corte. Confira memória livre ≥ 250 B em instrumento independente. Burn somente manual e parado. Nenhum comando é enviado."
    )
    return tuple(stages)
