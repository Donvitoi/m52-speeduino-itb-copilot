"""Stage evidence uses real signal processing, never a simulated ECU connection."""

import csv
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from copilot.ve_studio.analysis import Session
from copilot.ve_studio.coach import (
    Recorder,
    build_stages,
    mapped,
    measured_cells,
    spark_guard,
    switch_result,
)
from copilot.ve_studio.journey import Journey, stop_reason
from copilot.ve_studio.practice import Exercise, exercises, training_map
from copilot.ve_studio.sources import LogReader


def replay(i, rows):
    r = Recorder(training_map(i))
    for row in rows:
        r.observe(row)
    return r.snapshot()


def series(i):
    return list(exercises(training_map(i), i))


def changed(report, **kwargs):
    cfg = dict(report.tune.calibration)
    cfg.update(kwargs)
    return replace(report, tune=replace(report.tune, calibration=tuple(cfg.items())))


class StageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stages = [Exercise(i).tick(20000) for i in range(6)]
        cls.offline = Exercise(5, True).tick(1)

    def journey(self, count):
        j = Journey(True)
        for r in self.stages[:count]:
            self.assertTrue(j.confirm(r, reviewed=True), j.block(r))
        return j

    def test_complete_with_conversion_review_and_no_skips(self):
        self.assertFalse(Journey(True).confirm(self.stages[1], reviewed=True))
        self.assertFalse(Journey(True).confirm(self.stages[0]))
        j = self.journey(5)
        self.assertFalse(j.confirm(self.stages[5], reviewed=True))
        self.assertTrue(j.confirm(self.offline, reviewed=True))
        self.assertEqual(j.active, 5)
        self.assertTrue(j.confirm(self.stages[5], reviewed=True))
        self.assertEqual(j.active, 6)
        self.assertFalse(j.confirm(self.stages[5], reviewed=True))

    def test_no_receipts_from_other_projects_or_exercises(self):
        j = self.journey(1)
        self.assertFalse(j.confirm(changed(self.stages[1], reqFuel="8"), reviewed=True))
        self.assertFalse(Journey().confirm(self.stages[0], reviewed=True))
        self.assertFalse(Journey().confirm(replace(self.stages[0], demo=False), reviewed=True))
        self.assertFalse(self.journey(4).confirm(changed(self.stages[4], veTable="22"), reviewed=True))

    def test_offline_checks_reject_activity_and_ambiguous_axes(self):
        j = self.journey(2)
        for patch in ({"total": 5, "finalized": False}, {"waiting_for_log": True}, {"at_tail": True}):
            self.assertFalse(j.confirm(replace(self.stages[2], **patch), reviewed=True))
        j = self.journey(5)
        self.assertFalse(j.confirm(replace(self.offline, waiting_for_log=True), reviewed=True))
        for key, value in [
            ("spark2Mode", "Multiplied %"),
            ("vvtEnabled", "Off"),
            ("dfcoEnabled", "Off"),
            ("dfcoMinCLT", "40"),
            ("ignAlgorithm", "TPS"),
            ("vvtLoadSource", "TPS"),
            ("loadBinsVVT", "0 " * 8),
            ("rpmBinsVVT", "4000 " * 8),
            ("vvtTable", "0 " * 64),
        ]:
            # Same configuration at the previous stage: this must fail the predicate itself.
            invalid = changed(self.offline, **{key: value})
            prev = changed(self.stages[4], **{key: value})
            j.receipts[-1] = (prev.tune, *j.receipts[-1][1:])
            self.assertFalse(j.confirm(invalid, reviewed=True), key)

    def test_koeo_requires_continuous_pedal(self):
        self.assertEqual(self.stages[0].guide.pedal, 3)
        frames = series(0)
        for r in frames:
            if r["RPM"] == 0:
                r["TPS"] = 0 if r["TPS"] < 50 else 100
        self.assertLess(replay(0, frames).pedal, 3)

    def test_crossing_needs_rising_tps_and_repetition(self):
        self.assertEqual(self.journey(2).readings, (8, 10, 13, 16.5, 20))
        self.assertEqual(self.stages[1].guide.crossings[5], ())
        self.assertIsNone(switch_result([8, 9, 13]))
        for tps in (0, 4):
            self.assertFalse(any(replay(1, [dict(row, TPS=tps) for row in series(1)]).crossings))
        zero = replace(self.stages[2].tune, switch=(0,) * 6)
        self.assertFalse(self.journey(2).confirm(replace(self.stages[2], tune=zero), reviewed=True))

    def test_nonlinear_conversion_once(self):
        j = self.journey(2)
        t = replace(self.stages[2].tune, nonlinear=True)
        self.assertFalse(j.confirm(replace(self.stages[2], tune=t), reviewed=True))
        self.assertEqual(mapped(t, 8), 25.0)
        converted = replace(t, switch=tuple(mapped(t, v) for v in t.switch))
        self.assertTrue(j.confirm(replace(self.stages[2], tune=converted), reviewed=True))

    def test_one_zone_cannot_borrow_from_another(self):
        r = self.stages[3]
        self.assertEqual(len(measured_cells(r)), 171)
        partial = replace(
            r,
            guide=replace(
                r.guide, coverage=tuple(x for x in r.guide.coverage if r.cells[x[0]].load != 50)
            ),
        )
        self.assertEqual(build_stages(partial)[3].next.title, "Transição")
        self.assertFalse(self.journey(3).confirm(partial, reviewed=True))
        self.assertFalse(r.changed)

    def test_plateau_and_dropout_are_not_three_visits(self):
        t = training_map(3)
        sess = Session(t)
        sample = next(exercises(t, 3))
        for n in range(200):
            sess.observe(dict(sample, Time=n * 0.1 + n // 50 * 6))
        self.assertEqual([x[1] for x in sess.fit().guide.coverage], [1])

    def test_thermal_lock_retracts_an_earlier_proposal(self):
        from copilot.ve_studio.demo import sample

        tune = training_map(3)
        session = Session(tune)
        for n in range(3):
            session.start_log(str(n), tune.version)
            for k in range(55):
                session.observe(sample(tune, k * 0.08, 2000, 40, 0.04))
        self.assertEqual(session.fit().changed, [85])
        session.observe(dict(sample(tune, 4.4, 2000, 40, 0.04), CLT=96))
        report = session.fit()
        self.assertFalse(report.changed)
        self.assertFalse(any(b.candidate for b in report.distribution.intervals))
        self.assertIn("96", stop_reason(report))

    def test_threshold_and_highest_temperature_survive_later_data(self):
        r = self.stages[0]
        last = series(0)[-1]
        e = replay(0, [dict(last, CLT=104), dict(last, CLT=95, Time=31, **{"Sync Loss #": 2})])
        self.assertIn("103", e.invalid)
        for clt in (96, 100, 103):
            bad = replace(r, guide=replay(0, series(0) + [dict(last, CLT=clt, Time=30)]))
            self.assertTrue(stop_reason(bad))
            self.assertFalse(Journey(True).confirm(bad, reviewed=True))

    def test_no_credit_during_fuel_cut(self):
        for i in (0, 1, 4, 5):
            evidence = replay(i, [dict(row, **{"Fuel Cut": 1}) for row in series(i)])
            self.assertIsNotNone(build_stages(replace(self.stages[i], guide=evidence))[i].next)

    def test_pid_must_move_repeatedly_and_survive_normal_stop(self):
        rows = series(4)
        self.assertTrue(replay(4, rows + [dict(rows[-1], Time=603, DFCO=1, PW=0)]).ego_active)
        for i, r in enumerate(rows):
            r["Gego"] = 99 if i == 50 else 100
        self.assertFalse(replay(4, rows).ego_active)
        for i, r in enumerate(rows):
            r["Gego"] = 97 if i % 2 else 103
        self.assertFalse(replay(4, rows).ego_active)

    def test_cut_requires_recovery_and_tip_needs_actual_response(self):
        rows = series(5)
        self.assertEqual(replay(5, rows).dfco, 1)
        self.assertEqual(replay(5, rows[:-15]).dfco, 0)
        self.assertEqual(replay(5, [dict(r, PW=3) if r["DFCO"] else r for r in rows]).dfco, 0)
        self.assertEqual(replay(5, [dict(r, **{"M52 X Tau Corr": 0}) for r in rows]).tips, (0, 0))
        self.assertEqual(replay(5, [dict(r, TPS=30 + r["TPS"] * 0.1) for r in rows]).tips, (0, 0))
        self.assertEqual(
            replay(5, [{k: v for k, v in r.items() if k != "VVT1 Duty"} for r in rows]).vanos_seen, ()
        )

    def test_interpolation_can_break_limit_even_when_nodes_pass(self):
        rpm = training_map(5).ign_rpm
        axis = (16, 18, 20, 26, 32, 38, 44, 50, 56, 62, 70, 78, 86, 92, 96, 100)
        adv = tuple(34 if y == 78 and x >= 4500 else 28 for y in axis for x in rpm)
        self.assertFalse(spark_guard(rpm, axis, adv))
        self.assertTrue(spark_guard(rpm, axis, (28,) * 256))

    def test_lambda_only_and_contradictory_scales(self):
        row = series(0)[-1]
        row["Lambda"] = 1
        row["Lambda Target"] = 1
        del row["AFR"]
        del row["AFR Target"]
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "data.csv"
            for conflict in (False, True):
                if conflict:
                    row["AFR"] = 12
                with file.open("w", newline="") as out:
                    writer = csv.writer(out)
                    writer.writerow(row)
                    writer.writerow(row.values())
                reader = LogReader(file)
                try:
                    if conflict:
                        with self.assertRaisesRegex(ValueError, "incompatíveis"):
                            reader.batch(final=True)
                    else:
                        self.assertAlmostEqual(reader.batch(final=True)[0]["AFR"], 14.7)
                finally:
                    reader.close()
