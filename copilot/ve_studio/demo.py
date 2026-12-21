"""Synthetic repeatable plateaus, with bad data and an intentional conflict."""

import math
from pathlib import Path

from .analysis import fixed_basis, lookup
from .sources import Tune


def demo_tune():
    rpm = (400, 600, 800, 1100, 1400, 2000, 2700, 3500, 4300, 5000, 5300, 5600, 6200, 6500, 7000, 7500)
    load = (16, 20, 26, 30, 36, 40, 46, 50, 56, 62, 68, 74, 82, 88, 94, 100)
    return Tune(
        Path("DEMO"),
        "simulation",
        "2025.01.7",
        True,
        rpm,
        load,
        tuple(round(52 + l * 0.7 + 17 * math.sin(r / 2600)) for l in load for r in rpm),
        ((800, 1500, 2500, 3500, 5000, 6500), (480, 320, 220, 160, 120, 100)),
        10,
        (0, 2, 5, 10, 20, 40, 70, 100),
        (0, 8, 18, 30, 48, 70, 88, 100),
        True,
        (18,) * 256,
        load,
        rpm,
        "Off",
        False,
        (),
        (800, 1500, 2500, 4000, 5500, 7000),
        (8, 10, 13, 16.5, 20, 27),
        90,
        (50,) * 6,
    )


def sample(tune, t, rpm, load, err):
    ve = lookup(tune.ve, fixed_basis(tune, rpm, load))
    return {
        "Time": t,
        "RPM": rpm,
        "FuelLoad": load,
        "MAP": load,
        "Baro Pressure": 92,
        "TPS": max(0, (load - 14) * 0.46),
        "AFR": 14.5 * (1 + err),
        "AFR Target": 14.5,
        "Gego": 100,
        "Gwarm": 100,
        "Accel Enrich": 100,
        "CLT": 86,
        "IAT": 32,
        "Battery V": 13.8,
        "PW": 3.5,
        "VE1": round(ve),
        "DFCO": 0,
        "Hard Limiter": 0,
        "Sync status": 2,
        "Sync Loss #": 0,
        "Engine": 1,
        "Duty Cycle": 15,
        "M52 Status Flags": 0,
        "M52 ITB Load": load if tune.itb else 0,
        "M52 X Tau Corr": 0,
    }


def demonstration(tune):
    t = 0.0
    for visit in range(3):
        for ri in range(2, 9):
            for li in range(1, 9):
                if (li + ri) % 9 == 0 or (visit == 2 and (li * ri) % 11 == 2):
                    continue
                err = 0.037 * math.sin(ri * 0.86 + li * 0.53)
                if visit == 2 and li == 5 and ri == 5:
                    err = 0.07
                for i in range(52):
                    t += 0.08
                    s = sample(
                        tune,
                        t,
                        tune.rpm[ri] + 12 * visit,
                        tune.load[li],
                        err + 0.003 * math.sin(i + visit),
                    )
                    if i < 4:
                        s["Accel Enrich"] = 120
                    # Illustrative physical pressure, distinct from the ITB table load.
                    s["MAP"] = min(78, 1.30 * s["FuelLoad"] + 4)
                    yield s
        # A repeatable mid-interval residual for the resolution inspector only.
        for i in range(52):
            t += 0.08
            r = sample(tune, t, 3100, 46, -0.04)
            r["MAP"] = 64
            yield r
