"""Live file diagnostics: no serial driver, ECU or writable calibration file."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import median

from .coach import lam


@dataclass(frozen=True)
class Episode:
    source: str
    label: str
    start: float
    end: float
    count: int
    rpm: float
    load: float
    afr: float
    target: float
    ego: float

    def describe(self, unit):
        return (
            f"{self.source}  ·  {self.start:.2f}–{self.end:.2f} s  ·  {self.label}  ·  "
            f"{self.rpm:.0f} RPM / {self.load:g} {unit}  ·  {lam(self.afr)} vs {lam(self.target)}  ·  EGO {self.ego:.0f}%"
        )


class EpisodeTracker:
    """Show sustained phenomena even if attribution to one VE cell is unsafe.

    A diagnostic interval is never a vote. The region signals use the aligned
    samples from the VE engine, the clipped/thermal signals use raw timestamps.
    """

    def __init__(self):
        self.done = deque(maxlen=32)
        self.window = deque(maxlen=600)
        self.label = ""
        self.source = ""

    def current(self):
        if len(self.window) < 10 or self.window[-1][0] - self.window[0][0] < 1.2 - 1e-8:
            return None
        cols = list(zip(*self.window))
        return Episode(
            self.source,
            self.label,
            cols[0][0],
            cols[0][-1],
            len(self.window),
            *(median(c) for c in cols[1:]),
        )

    def split(self):
        if self.window:
            episode = self.current()
            if episode:
                self.done.append(episode)
            self.window.clear()
            self.label = ""

    def add(self, source, s, event, label):
        if self.window and (
            label != self.label
            or self.source != source
            or not 0 < s["Time"] - self.window[-1][0] <= 0.18
        ):
            self.split()
        self.label = label
        self.source = source
        self.window.append(
            (s["Time"], event["RPM"], event["FuelLoad"], s["AFR"], event["AFR Target"], event["Gego"])
        )

    def snapshot(self):
        current = self.current()
        return tuple(self.done) + ((current,) if current else ())


class VirtualVE:
    """Replace the whole in-memory projection on each tick; never compound deltas."""

    def __init__(self, tune):
        self.tune = tune
        self.values = tune.ve
        self.updates = 0

    def reset(self):
        self.values = self.tune.ve

    def refresh(self, report):
        proposed = self.tune.ve
        if (
            report.tune == self.tune
            and (report.finalized or report.at_tail)
            and not report.demo
            and not report.warnings
            and not report.spark_issues
            and report.total
            and len(report.cells) == 256
        ):
            values = tuple(c.new for c in report.cells)
            if all(
                c.index == k
                and c.base == self.tune.ve[k]
                and type(c.new) is int
                and 1 <= c.new <= 255
                and (
                    c.new == c.base
                    or (
                        c.state == "Proposta"
                        and c.visits >= 3
                        and c.zone != "Reservado"
                        and abs(c.delta) <= 4.0000001
                        and c.before is not None
                        and c.after is not None
                        and 0 <= c.after < c.before
                    )
                )
                for k, c in enumerate(report.cells)
            ):
                proposed = values
        if proposed != self.values:
            self.updates += 1
        self.values = proposed
        return self.values
