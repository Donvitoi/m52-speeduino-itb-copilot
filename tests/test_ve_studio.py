"""File-only integration and safety regressions. No serial connection."""

import csv
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from copilot.ve_studio.analysis import Session, weights
from copilot.ve_studio.demo import demonstration, sample
from copilot.ve_studio.review import candidate, export_csv
from copilot.ve_studio.runner import Job
from copilot.ve_studio.sources import LogReader, Tune

ROOT = Path(__file__).resolve().parents[1]
A = ROOT / "dist/M52_StageA_ReadyToRun.msq"
B = ROOT / "dist/M52_StageB_ITB_Blended.msq"


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.tune = Tune.read(B)
        self.s = Session(self.tune)

    def drive(self, errors, **kwargs):
        for n, err in enumerate(errors):
            self.s.start_log(f"pass-{n}", self.tune.version)
            for i in range(65):
                row = sample(self.tune, 8 * n + 0.08 * i, 2000, 40, err)
                self.s.observe({**row, **kwargs})
        return self.s.fit()

    def test_axes_and_interpolation(self):
        self.assertEqual(Tune.read(A).unit, "kPa")
        self.assertEqual(self.tune.unit, "%")
        self.assertEqual(self.tune.load[9], 62)
        self.assertEqual(Tune.read(A).load[9], 60)
        self.assertEqual(dict(weights(self.tune, 2350, 43)), {85: 0.25, 86: 0.25, 101: 0.25, 102: 0.25})

    def test_no_invented_coverage(self):
        report = self.drive([0.04, 0.04, 0.04])
        self.assertEqual(report.changed, [85])
        self.assertGreater(report.cells[85].new, self.tune.ve[85])
        self.assertLess(report.after, report.before)
        self.assertTrue(all(c.new == c.base for c in report.cells if c.index != 85))

    def test_single_pass_is_not_validation(self):
        self.assertFalse(self.drive([0.06]).changed)
        self.assertFalse(self.drive([]).changed)

    def test_conflict_in_last_visit(self):
        self.assertFalse(self.drive([0.04, 0.04, -0.04]).changed)

    def test_ego_sign_and_cap(self):
        report = self.drive([0, 0, 0], Gego=94)
        c = report.cells[85]
        self.assertLess(c.new, c.base)
        self.assertGreaterEqual(c.new, 0.96 * c.base)

    def test_rejected_samples(self):
        for key, value in [
            ("CLT", 100),
            ("CLT", 50),
            ("Gwarm", 110),
            ("DFCO", 1),
            ("Gego", 110),
            ("Sync status", 1),
            ("M52 Status Flags", 2),
            ("Accel Enrich", 106),
            ("M52 ITB Load", 0),
            ("PW", 0),
            ("TPS DOT", -56),
            ("Hard Limiter", 1),
            ("AFR", 0),
            ("VE1", 5),
        ]:
            with self.subTest(key=key):
                self.s = Session(self.tune)
                self.assertFalse(self.drive([0.04] * 3, **{key: value}).changed)
                self.assertEqual(self.s.accepted, 0)

    def test_demo(self):
        for row in demonstration(self.tune):
            self.s.observe(row)
        report = self.s.fit()
        self.assertGreater(len(report.changed), 6)
        self.assertLess(report.after, report.before)
        for c in report.cells:
            self.assertLessEqual(abs(c.new - c.base), 0.04 * c.base)
            if c.new != c.base:
                self.assertGreaterEqual(c.visits, 3)
                self.assertLess(c.load, 65)

    def test_real_integer_lookup_veto(self):
        t = Tune.read(A)
        for rpm, ve in ((3500, 33), (3275, 36)):
            s = Session(t)
            for v in range(3):
                s.start_log(str(v), t.version)
                for i in range(50):
                    r = sample(t, i * 0.08, rpm, 26, 0)
                    r.update({"VE1": ve, "AFR": 15.1, "AFR Target": 14.7})
                    s.observe(r)
            self.assertFalse(s.fit().changed)
            if rpm == 3500:
                self.assertGreater(s.reasons["VE divergente"], 0)
            else:
                self.assertEqual(s.fit().cells[39].state, "Revisar")

    def test_time_duplicates_cannot_hide_critical_or_inflate_visits(self):
        for v in range(3):
            for i in range(55):
                s = sample(self.tune, v * 10 + i * 0.08, 2000, 40, 0.035)
                self.s.observe(s)
        self.assertEqual(self.s.fit().cells[85].visits, 1)
        self.s.observe({**s, "CLT": 107})
        self.assertEqual(self.s.fit().peak_clt, 107)
        self.assertTrue(self.s.warnings)

    def test_dyno_points_are_observations_only(self):
        for visit in range(3):
            self.s.start_log(str(visit), self.tune.version)
            for frame in range(60):
                self.s.observe(sample(self.tune, frame * 0.08, 5600, 88, 0.035))
        report = self.s.fit()
        high = report.cells[16 * 13 + 11]
        self.assertEqual(high.state, "Reservado")
        self.assertEqual(high.seen, 180)
        self.assertAlmostEqual(high.afr_error, 0.035 * 14.5)
        self.assertFalse(report.changed)

    def test_delay_alignment_uses_earlier_ego(self):
        for i in range(65):
            row = sample(self.tune, 0.05 * i, 800, 40, 0)
            row["Gego"] = 104 if i < 60 else 96
            self.s.observe(row)
        self.assertAlmostEqual(self.s.visits[82][-1].samples[-1][2], 0.04)

    def test_late_manual_edits_invalidate_session(self):
        self.assertTrue(self.drive([0.04] * 3).changed)
        for i in range(300):
            row = sample(self.tune, 22 + i * 0.08, 2000, 40, 0.04)
            row["VE1"] += 2
            self.s.observe(row)
        self.assertTrue(any("VE1" in w for w in self.s.warnings))
        self.assertFalse(self.s.fit().changed)

    def test_custom_transition_is_read_only(self):
        s = Session(replace(self.tune, baro_pct=80))
        for i in range(90):
            r = sample(self.tune, i * 0.08, 2700, 50, 0.035)
            r.update({"MAP": 74, "TPS": 13})
            s.observe(r)
        self.assertEqual(s.accepted, 0)
        self.assertEqual(s.fit().switchpoints[0][0], 2500)

    def test_switch_observations_not_used_for_ve(self):
        for i in range(90):
            s = sample(self.tune, i * 0.08, 4000, 50, 0.035)
            s.update({"MAP": 83, "TPS": 16.5})
            self.s.observe(s)
        self.assertEqual(self.s.accepted, 0)
        self.assertEqual(self.s.fit().switchpoints[0][0], 4000)
        self.assertAlmostEqual(self.s.fit().switchpoints[0][2], 16.5)

    def test_neighbor_with_limited_support_blocks_regression(self):
        t = Tune.read(A)
        s = Session(t)
        for visit in range(3):
            s.start_log(str(visit), t.version)
            for i in range(65):
                s.observe(sample(t, 0.08 * i, 2000, 36, 0.03))
        self.assertTrue(s.fit().changed)
        for i in range(65):
            s.observe(sample(t, 8 + 0.08 * i, 1640, 36, -0.006))
        self.assertFalse(s.fit().changed)

    def _log(self, directory, name="drive.msl", repeats=3):
        path = Path(directory) / name
        with path.open("w", newline="") as f:
            f.write('"speeduino 202501: Speeduino 2025.01.7"\n')
            w = csv.writer(f, delimiter="\t")
            for n in range(repeats):
                for i in range(120):
                    s = sample(
                        self.tune,
                        (120 * n + i) * 0.08,
                        2000 if i < 65 else 2700,
                        40,
                        0.04 if i < 65 else 0,
                    )
                    s["Engine Prot. RPM"] = "Off"
                    s["Engine Prot. CLT"] = "Off"
                    if not i and not n:
                        w.writerow(s)
                    w.writerow(s.values())
        return path

    def test_follow_and_export_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            file = self._log(d)
            split = file.read_bytes()
            file.write_bytes(split[:-10])
            job = Job(self.tune, [file], follow=True)
            partial = []

            def grow(report):
                partial.append(report)
                with file.open("ab") as writer:
                    writer.write(split[-10:])
                job.stop.set()

            result = job.run(grow)
            self.assertEqual(partial[0].total, 359)
            self.assertEqual(result.total, 360)
            self.assertEqual(result.changed, [85])
            dest = Path(d) / "review.msq"
            for report in [
                partial[0],
                replace(result, demo=True),
                replace(result, warnings=("blocked",)),
            ]:
                with self.assertRaises(ValueError):
                    candidate(report, dest, confirmed=True)
            for confirm in [False, 1, "yes"]:
                with self.assertRaises(ValueError):
                    candidate(result, dest, confirmed=confirm)
            with self.assertRaises(ValueError):
                candidate(result, Path(d) / "CurrentTune.msq", confirmed=True)
            candidate(result, dest, confirmed=True)
            check = Tune.read(dest)
            self.assertEqual(replace(check, sha=self.tune.sha, path=B, ve=self.tune.ve), self.tune)
            self.assertEqual(check.ve[85], result.cells[85].new)
            self.assertEqual(
                [i for i, (a, b) in enumerate(zip(check.ve, self.tune.ve)) if a != b], [85]
            )
            with self.assertRaises(FileExistsError):
                candidate(result, dest, confirmed=True)
            out = Path(d) / "review.csv"
            export_csv(result, out)
            with out.open(encoding="utf-8-sig") as file:
                self.assertEqual(len(list(csv.reader(file, delimiter=";"))), 257)

    def test_stop_mid_row_preserves_diagnostic_only(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._log(d)
            with p.open("ab") as out:
                out.write(b"42.0,2000,30")
            job = Job(self.tune, [p], True)
            report = job.run(lambda _: job.stop.set())
            self.assertEqual(report.total, 360)
            self.assertTrue(report.warnings)
            self.assertFalse(report.changed)
            with self.assertRaises(ValueError):
                candidate(report, Path(d) / "review.msq", confirmed=True)
            with self.assertRaises(ValueError):
                Job(self.tune, [p]).run()

    def test_stale_map_and_duplicate_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            p = self._log(d)
            cp = Path(d) / "other.msl"
            shutil.copy(p, cp)
            with self.assertRaisesRegex(ValueError, "duplicado"):
                Job(self.tune, [p, cp]).run()
            m = Path(d) / "base.msq"
            shutil.copy(B, m)
            rep = Job(Tune.read(m), [p]).run()
            m.write_bytes(m.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "mudou"):
                candidate(rep, Path(d) / "proposal.msq", confirmed=True)
            p.write_text(p.read_text().replace("2025.01.7", "2025.01.6"))
            with self.assertRaisesRegex(ValueError, "não combinam"):
                Job(self.tune, [p]).run()

    def test_archived_mlg(self):
        log = ROOT / "logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_21.32.12.mlg"
        reader = LogReader(log)
        try:
            self.assertEqual(reader.version, "2025.01.6")
            cuts = 0
            while rows := reader.batch(final=True):
                cuts += sum(r["Engine Prot. RPM"] for r in rows)
            self.assertEqual(cuts, 2)
            self.assertEqual(reader.count, 18330)
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "tail.mlg"
                data = log.read_bytes()
                p.write_bytes(data[:-1])
                stream = LogReader(p)
                try:
                    while stream.batch():
                        pass
                    self.assertEqual(stream.count, 18329)
                    with p.open("ab") as out:
                        out.write(data[-1:])
                    self.assertEqual(len(stream.batch(final=True)), 1)
                finally:
                    stream.close()
                p.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                with self.assertRaisesRegex(ValueError, "verificação"):
                    Job(Tune.read(log.parent.parent / "CurrentTune.msq"), [p]).run()
        finally:
            reader.close()


if __name__ == "__main__":
    unittest.main()
