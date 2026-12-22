"""Axis diagnostics independent of VE edits: occupancy is not a tuning vote."""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, deque
from dataclasses import dataclass
from statistics import median

# Physical pressure and table load are separate even when their numbers coincide.
RPM_STEP = 250
MAP_STEP = 5
LOAD_STEP = 2


def barriers(tune):
    """Identify edges where a gradient penalty would mix distinct regimes."""
    edges = {}
    if not tune.itb:
        return edges
    for col, rpm in enumerate(tune.rpm):
        cross = None
        if tune.switch_load:
            xs, ys = tune.itb_rpm, tune.switch_load
            i = max(0, min(len(xs) - 2, bisect_right(xs, rpm) - 1))
            f = max(0.0, min(1.0, (rpm - xs[i]) / (xs[i + 1] - xs[i])))
            cross = ys[i] + f * (ys[i + 1] - ys[i])
        for row, load in enumerate(tune.load):
            k = 16 * row + col
            for step, valid in ((1, col < 15), (16, row < 15)):
                if not valid:
                    continue
                a, b = tune.ve[k], tune.ve[k + step]
                if step == 16 and cross is not None and load <= cross <= tune.load[row + 1]:
                    edges[k, k + step] = "Transição ITB"
                elif abs(a - b) >= 8 and (abs(a - b) >= 16 or 10 * abs(a - b) >= min(a, b)):
                    edges[k, k + step] = "Degrau existente"
    # A sharp flank can meet a very shallow one (e.g. 85, 70, 71).
    # Protect the direction on both sides of local extrema, not just the cliff.
    for k, center in enumerate(tune.ve):
        for stride, index in ((1, k % 16), (16, k // 16)):
            if 0 < index < 15 and (center - tune.ve[k - stride]) * (center - tune.ve[k + stride]) > 0:
                edges.setdefault((k - stride, k), "Flanco de pico/vale")
                edges.setdefault((k, k + stride), "Flanco de pico/vale")
    return edges


def preserves_edge(old_gap, new_gap):
    # Integer tolerance; do not flatten a peak/valley or reverse its sign.
    if not old_gap:
        return abs(new_gap) <= 2
    # Small shoulders must keep their sign but can move within the pre-existing limits.
    return old_gap * new_gap > 0 and (abs(old_gap) < 8 or abs(new_gap) >= abs(old_gap) * 9 // 10)


@dataclass(frozen=True)
class Interval:
    axis: str
    lo: int
    hi: int
    seconds: float
    stable: float
    peak_step: int
    cross: int
    protected: int
    verdict: str
    detail: str
    candidate: int | None = None
    residual: float | None = None


@dataclass(frozen=True)
class Distribution:
    # (rpm bin lower edge, pressure or load bin lower edge) -> (observed seconds, qualified seconds)
    pressure: dict
    fuel: dict
    intervals: tuple[Interval, ...]
    edges: dict


class Band:
    """Short, independent dwells; each plateau gives at most one median."""

    def __init__(self):
        self.track = None
        self.last = -1.0
        self.window = deque(maxlen=180)
        self.votes = deque(maxlen=12)
        self.saved = False

    def add(self, track, t, position, delta, iat, clt):
        if track != self.track:
            self.saved = False
        if track != self.track or t - self.last > 0.35:
            self.window.clear()
        self.track, self.last = track, t
        self.window.append((t, position, delta, iat, clt))
        if len(self.window) < 10 or t - self.window[0][0] < 1.2 - 1e-8:
            return
        _, positions, errors, air, water = zip(*self.window)
        y = median(errors)
        vote = (median(positions), y, median(abs(v - y) for v in errors), median(air), median(water))
        if self.saved:
            self.votes[-1] = vote
        else:
            self.votes.append(vote)
            self.saved = True

    def summary(self):
        if len(self.votes) < 3:
            return None
        xs, ys, noise, _, _ = zip(*self.votes)
        return median(xs), median(ys), max(max(ys) - min(ys), max(noise))


def _bucket(axis, value):
    if not axis[0] <= value <= axis[-1]:
        return None
    i = min(len(axis) - 2, bisect_right(axis, value) - 1)
    f = (value - axis[i]) / (axis[i + 1] - axis[i])
    if f <= 0.12:
        return 2 * i
    if f >= 0.88:
        return 2 * i + 2
    if 0.35 <= f <= 0.65:
        return 2 * i + 1
    return None


class Resolution:
    """Diagnostic only. No bin is relocated and no extra VE samples enter the fit."""

    def __init__(self, tune):
        self.tune = tune
        self.axes = (tune.rpm, tune.load)
        self.edges = barriers(tune)
        self.time = [Counter(), Counter()]
        self.qualified = [Counter(), Counter()]
        self.spans = [Counter(), Counter()]
        self.valid = [Counter(), Counter()]
        self.bands = {}
        self.segment = 0
        self.restart()

    def restart(self):
        self.segment += 1
        self._near = {}
        self._runs = Counter()
        self._dt = 0.0

    def _keys(self, s):
        x = int(s["RPM"] // RPM_STEP) * RPM_STEP
        return (x, int(s["MAP"] // MAP_STEP) * MAP_STEP), (
            x,
            int(s["FuelLoad"] // LOAD_STEP) * LOAD_STEP,
        )

    @staticmethod
    def running(s):
        return (
            s
            and s["Sync status"] == 2
            and 600 <= s["RPM"] < 8000
            and 10 <= s["MAP"] <= 115
            and 0 <= s["FuelLoad"] <= 510
        )

    def observe(self, s, prev, dt):
        # Right-end integration only between valid, consecutive logger timestamps.
        self._dt = 0.0
        if not 0 < dt <= 0.35 or not self.running(prev) or not self.running(s):
            # A gap breaks continuity, but does not establish an independent visit.
            self._near.clear()
            return
        self._dt = dt
        for n, key in enumerate(self._keys(s)):
            self.time[n][key] += dt
        for n, value in enumerate((s["RPM"], s["FuelLoad"])):
            axis = self.axes[n]
            if axis[0] <= value <= axis[-1]:
                i = min(14, bisect_right(axis, value) - 1)
                self.spans[n][i] += dt
        coords = (_bucket(self.tune.rpm, s["RPM"]), _bucket(self.tune.load, s["FuelLoad"]))
        now = s["Time"]
        if None not in coords:
            if now - self._near.get(coords, now) >= 2.0:
                self._runs[coords] += 1
            self._near[coords] = now

    def qualify(self, s, event, target_delta):
        """Count useful *interior* samples before the VE fit's dominant-corner test."""
        if not self._dt:
            return
        for n, key in enumerate(self._keys(s)):
            self.qualified[n][key] += self._dt
        now = s["Time"]
        coords = (_bucket(self.tune.rpm, event["RPM"]), _bucket(self.tune.load, event["FuelLoad"]))
        for n, value in enumerate((s["RPM"], s["FuelLoad"])):
            axis = self.axes[n]
            self.valid[n][min(14, bisect_right(axis, value) - 1)] += self._dt
        if None in coords or coords != (
            _bucket(self.tune.rpm, s["RPM"]),
            _bucket(self.tune.load, s["FuelLoad"]),
        ):
            return

        # Do not infer curvature from a change in VANOS or Speed Density/Alpha-N regime.
        def regime(row):
            duty = row.get("VVT1 Duty")
            return (int(row["M52 Status Flags"]) & 1, None if duty is None else duty >= 50)

        if regime(s) != regime(event):
            return
        track = (self.segment, self._runs[coords])
        for n, pos in enumerate((event["RPM"], event["FuelLoad"])):
            if coords[1 - n] % 2:
                continue
            key = (n, coords[n], coords[1 - n] // 2, regime(s))
            if key not in self.bands:
                self.bands[key] = Band()
            self.bands[key].add(track, now, pos, target_delta, event["IAT"], event["CLT"])

    def _curvature(self):
        candidates = {}
        thermal = set()
        for (n, idx, other, mode), mid in self.bands.items():
            if idx % 2 == 0:
                continue
            left = self.bands.get((n, idx - 1, other, mode))
            right = self.bands.get((n, idx + 1, other, mode))
            if not left or not right:
                continue
            trio = (left.summary(), mid.summary(), right.summary())
            if not all(trio):
                continue
            (x0, y0, _), (x, y, _), (x1, y1, _) = trio
            residual = y - (y0 + (y1 - y0) * (x - x0) / (x1 - x0))
            noise = max(b[2] for b in trio)
            if abs(residual) < max(2.5, 2 * noise) or noise > 1.5:
                continue
            k = (n, idx // 2)
            temperatures = [v[3:] for band in (left, mid, right) for v in band.votes]
            air, water = zip(*temperatures)
            if max(air) - min(air) > 8 or max(water) - min(water) > 6:
                thermal.add(k)
                continue
            if k not in candidates or abs(residual) > abs(candidates[k][0]):
                candidates[k] = residual, x, other, min(len(b.votes) for b in (left, mid, right))
        return candidates, thermal

    def snapshot(self, blocked):
        signals, thermal = self._curvature()
        intervals = []
        for n, axis in enumerate(self.axes):
            stride = (1, 16)[n]
            for i in range(15):
                lo, hi = axis[i : i + 2]
                starts = [i * stride + q * (17 - stride) for q in range(16)]
                gaps = [self.tune.ve[k + stride] - self.tune.ve[k] for k in starts]
                peak = max(gaps, key=abs)
                cross = self.axes[1 - n][gaps.index(peak)]
                protected = sum((k, k + stride) in self.edges for k in starts)
                seconds = self.spans[n][i]
                stable = self.valid[n][i]
                coord = ("RPM", self.tune.unit)[n]
                orth = (self.tune.unit, "RPM")[n]
                point = residual = None
                # Keep an actionable heat diagnosis even when every axis proposal is blocked.
                if (n, i) in thermal:
                    verdict, detail = (
                        "Rever temperatura",
                        "As passagens têm IAT ou CLT diferentes. Compare em condições térmicas semelhantes.",
                    )
                elif blocked:
                    verdict, detail = (
                        "Só diagnóstico",
                        "Há avisos na sessão. Não redistribua a malha por este log.",
                    )
                elif (n, i) in signals:
                    residual, at, other, visits = signals[n, i]
                    # The M52 INI encodes RPM in hundreds and fuel load in pairs.
                    step = (100, 2)[n]
                    available = range((lo // step + 1) * step, hi, step)
                    point = min(available, key=lambda p: abs(p - at), default=None)
                    verdict = "Avaliar divisão" if point is not None else "Sem espaço"
                    detail = (
                        f"{self.axes[1 - n][other]} {orth}: desvio central {residual:+.1f} pontos VE, "
                        f"≥ {visits} visitas por faixa. "
                        + (
                            f"Estudar {point} {coord}."
                            if point is not None
                            else "Rever os eixos em conjunto."
                        )
                    )
                elif not seconds:
                    verdict, detail = (
                        "Sem registro",
                        "Sem tempo observado. Ausência de dados não justifica retirar este ponto.",
                    )
                elif stable < 3.6:
                    verdict, detail = (
                        "Pouca evidência",
                        "Há ocupação, mas pouca leitura estável dentro do recorte de VE.",
                    )
                else:
                    verdict, detail = (
                        "Manter por ora",
                        "Sem curvatura confirmada nas três faixas. Tempo de uso sozinho não justifica mais pontos.",
                    )
                intervals.append(
                    Interval(
                        coord,
                        lo,
                        hi,
                        seconds,
                        stable,
                        peak,
                        cross,
                        protected,
                        verdict,
                        detail,
                        point,
                        residual,
                    )
                )

        def series(n):
            return {key: (sec, self.qualified[n][key]) for key, sec in self.time[n].items()}

        return Distribution(series(0), series(1), tuple(intervals), dict(self.edges))
