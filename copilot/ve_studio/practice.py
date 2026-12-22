"""Accelerated, synthetic signal exercises. Same filters, no MSQ or ECU I/O."""

from dataclasses import replace
from pathlib import Path

from .analysis import Session
from .coach import POINTS, REFERENCE, SCALE, STAGES, zone
from .demo import demo_tune, sample


def training_map(i, prepared=False):
    t = demo_tune()
    flags = lambda on: "Enabled" if on else "Disabled"
    cfg = {
        "engineProtectType": "Fuel Only",
        "hardCutType": "Full",
        "m52RevHystEnable": "Enabled",
        "SoftRevLim": 6600,
        "m52SoftLimFineRpm": 50,
        "hardRevLim": 6800,
        "m52RevLimHystRpm": 120,
        "m52ItbLoadEnable": flags(i >= 2),
        "m52NlTpsEnable": "Disabled",
        "m52ItbIgnVvtEnable": flags(i == 5 and not prepared),
        "m52XTauEnable": flags(i == 5),
        "m52ChargeTempEnable": "Enabled",
        "m52EgoDelayEnable": "Enabled",
        "m52TpsFailEnable": "Enabled",
        "tpsFailMinAdc": 15,
        "tpsFailMaxAdc": 252,
        "useExtBaro": "Yes",
        "ADCFILTER_TPS": 8,
        "egoLimit": 10 if i >= 4 else 0,
        "egoCount": 8,
        "egoAlgorithm": "PID",
        "egoRPM": 1000,
        "egoTPSMax": 70,
        "ego_min_lambda": 0.694,
        "ego_max_lambda": 1.122,
        "itbBaroSwitchPct": 90,
        "itbBlendBand": 2,
        "loadBinsAFR": " ".join(map(str, t.load)),
        "spark2Mode": "Off",
        "ignAlgorithm": "MAP",
        "vvtLoadSource": "MAP",
        "aeMode": "TPS",
        "taeRates": "0 0 0 0" if i == 5 else "8 10 12 14",
        "dfcoEnabled": "On",
        "dfcoMinCLT": 55,
        "vvtEnabled": "On",
        "loadBinsVVT": "20 30 40 50 62 74 88 100",
        "rpmBinsVVT": "900 1200 2000 3000 4000 4500 5000 6000",
        "vvtTable": " ".join("100" if k % 8 in (2, 3, 4) and k >= 24 else "0" for k in range(64)),
    }
    return replace(
        t,
        path=Path("TREINO • " + STAGES[i]),
        itb=i >= 2,
        nonlinear=False,
        xtau=i == 5,
        ego_limit=cfg["egoLimit"],
        calibration=tuple((k, str(v)) for k, v in cfg.items()),
    )


def exercises(tune, i):
    clock = 0.0

    def frame(rpm, load, pedal, dt=0.1, **kw):
        nonlocal clock
        clock = round(clock + dt, 3)
        s = sample(tune, clock, rpm or 800, load, 0.0)
        target = 1 if load <= 56 or not tune.itb else 0.94 if load < 85 else 0.85
        s.update(
            {
                "RPM": rpm,
                "TPS": pedal,
                "MAP": load if not tune.itb else min(92, load * 1.25),
                "Baro Pressure": 100,
                "AFR": target * SCALE,
                "AFR Target": target * SCALE,
                "VVT1 Duty": 0,
                "Free RAM": 400,
                **kw,
            }
        )
        return s

    if i == 0:
        for pedal in [0] * 20 + list(range(5, 101, 5)) + list(range(95, -1, -5)):
            yield frame(0, 100, pedal, PW=0, Engine=0, CLT=25, **{"Sync status": 0})
        for k in range(230):
            yield frame(800, 30, 0, CLT=min(86, 60 + k * 0.5))
    elif i == 1:
        for rpm, pedal in zip(POINTS[:5], REFERENCE):
            for _ in range(3):
                for k in range(25):
                    yield frame(rpm, 82 + min(10, k), pedal - 4 + min(k, 10) * 0.5)
    elif i == 3:
        points = sorted(
            (zone(r, l), r, l) for r in tune.rpm for l in tune.load if zone(r, l) is not None
        )
        for z in sorted({p[0] for p in points}):
            for _ in range(3):
                for group, r, l in points:
                    if group == z:
                        for k in range(29):
                            yield frame(r, l, max(2, (l - 14) * 0.6))
    elif i == 4:
        for k in range(3010):
            yield frame(2000, 36, 6, 0.2, Gego=99 + (k // 20) % 3)
    elif i == 5:
        for rpm in (900, 5000):
            for _ in range(15):
                yield frame(rpm, 30, 4)
        for _ in range(3):
            for pedal in (20, 60, 20):
                for k in range(23):
                    yield frame(
                        2700,
                        62,
                        pedal,
                        **{
                            "VVT1 Duty": 100,
                            "M52 X Tau Corr": (4 if pedal == 60 else -3) if k <= 1 else 0,
                        },
                    )
        for _ in range(12):
            yield frame(2800, 20, 0, DFCO=1, PW=0)
        for _ in range(15):
            yield frame(2200, 36, 6)


class Exercise:
    def __init__(self, i, prepared=False):
        self.index = i
        self.session = Session(training_map(i, prepared), demo=True)
        self.session.start_log("Simulação • sem ECU", self.session.tune.version)
        self.frames = iter(()) if prepared else exercises(self.session.tune, i)
        self.done = False

    def tick(self, count):
        for _ in range(count):
            row = next(self.frames, None)
            if row is None:
                self.done = True
                break
            self.session.observe(row)
        return replace(self.session.fit(), finalized=self.done)
