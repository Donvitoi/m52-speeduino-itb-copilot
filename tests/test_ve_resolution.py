"""Distinguish occupied bins, repeatable interpolation error and real ITB shapes."""

import csv
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from copilot.ve_studio.analysis import Session
from copilot.ve_studio.demo import sample
from copilot.ve_studio.resolution import barriers, preserves_edge
from copilot.ve_studio.review import export_resolution
from copilot.ve_studio.sources import Tune

BASE = Path(__file__).resolve().parents[1] / "dist"


class GridTest(unittest.TestCase):
    def setUp(self):
        self.t = Tune.read(BASE / "M52_StageB_ITB_Blended.msq")
        self.s = Session(self.t)

    def sweep(self, points, errors, *, times=3, hot=False, vvt=False):
        for visit in range(times):
            self.s.start_log(str(visit), self.t.version)
            for j, ((rpm, load), err) in enumerate(zip(points, errors)):
                for i in range(60):
                    r = sample(self.t, (60 * j + i) * 0.08, rpm, load, err)
                    r.update(
                        {
                            "MAP": 60,
                            "VVT1 Duty": 100 if vvt and j == 1 else 0,
                            "IAT": 55 if hot and j == 1 else 28,
                            "CLT": 96 if hot and j == 1 else 86,
                        }
                    )
                    self.s.observe(r)
        return self.s.fit()

    def test_residual_between_cells_does_not_tune_neighbors(self):
        report = self.sweep([(2700, 36), (3100, 36), (3500, 36)], [0, 0.06, 0])
        diag = report.distribution
        self.assertEqual(len(diag.intervals), 30)
        self.assertEqual(diag.intervals[6].candidate, 3100)
        self.assertFalse(report.changed)
        self.assertIn((3000, 60), diag.pressure)
        self.assertIn((3000, 36), diag.fuel)
        self.assertNotIn((3000, 60), diag.fuel)
        self.assertGreater(diag.pressure[3000, 60][1], 0)
        self.assertGreater(report.reasons["Entre células"], 0)
        self.assertEqual(diag.intervals[5].candidate, None)
        self.assertNotIn(3100, self.t.rpm)
        self.s.warnings.append("mismatch")
        self.assertFalse(any(b.candidate for b in self.s.fit().distribution.intervals))

    def test_vertical_axis_uses_firmware_increment_and_does_not_rebin(self):
        before = self.t.load
        d = self.sweep([(2000, 40), (2000, 43), (2000, 46)], [0, 0.055, 0]).distribution
        b = d.intervals[15 + 5]
        self.assertEqual((b.axis, b.lo, b.hi), ("%", 40, 46))
        self.assertIn(b.candidate, (42, 44))
        self.assertEqual(self.t.load, before)
        self.assertEqual(b.peak_step, 46)
        self.assertEqual(b.cross, 2700)

    def test_heat_and_vvt_are_not_new_bins(self):
        for hot, vvt in ((True, False), (False, True)):
            self.s = Session(self.t)
            d = self.sweep(
                [(2000, 30), (2350, 30), (2700, 30)], [0, 0.04, 0], hot=hot, vvt=vvt
            ).distribution
            self.assertFalse(any(b.candidate for b in d.intervals))
            if hot:
                self.assertEqual(d.intervals[5].verdict, "Rever temperatura")

    def test_usage_alone_is_not_resolution(self):
        for errors, times in (([0, 0.04, 0], 1), ([0, 0, 0], 5), ([0.03, 0.03, 0.03], 3)):
            self.s = Session(self.t)
            r = self.sweep([(2700, 36), (3100, 36), (3500, 36)], errors, times=times)
            self.assertFalse(any(b.candidate for b in r.distribution.intervals))

    def test_gaps_and_key_off_do_not_accumulate(self):
        for i in (0, 0.1, 0.1, 20, 20.1):
            self.s.observe(sample(self.t, i, 2000, 40, 0.04))
        a = self.s.fit().distribution
        self.assertAlmostEqual(sum(x[0] for x in a.pressure.values()), 0.2)
        self.s.start_log("other", self.t.version)
        for i in range(20):
            r = sample(self.t, i * 0.1, 2000, 40, 0.04)
            r["RPM"] = 0
            self.s.observe(r)
        self.assertEqual(a.pressure, self.s.fit().distribution.pressure)

    def test_preserve_both_flanks(self):
        for load, err in ((26, 0.027), (40, 0.041)):
            self.s = Session(self.t)
            r = self.sweep([(2700, load)], [err])
            k = self.t.load.index(load) * 16 + 6
            self.assertEqual(r.cells[k].visits, 3)
            self.assertEqual(r.cells[k].new, r.cells[k].base)
            self.assertIn("ITB", r.cells[k].reason)
        self.assertFalse(preserves_edge(-14, -6))
        self.assertFalse(preserves_edge(1, -1))
        self.assertTrue(preserves_edge(46, 45))
        self.assertFalse(barriers(Tune.read(BASE / "M52_StageA_ReadyToRun.msq")))

    def test_gaps_cannot_manufacture_evidence(self):
        self.s.start_log("only", self.t.version)
        for sweep in range(3):
            for j, rpm in enumerate((2700, 3100, 3500)):
                for i in range(45):
                    self.s.observe(
                        sample(
                            self.t, (sweep * 3 + j) * 10 + i * 0.08, rpm, 36, 0.06 if j == 1 else 0.0
                        )
                    )
        self.assertFalse(any(b.candidate for b in self.s.fit().distribution.intervals))

    def test_actual_transition_and_csv(self):
        diag = self.s.fit().distribution
        self.assertEqual(diag.edges[102, 118], "Transição ITB")
        self.assertEqual(diag.edges[86, 102], "Degrau existente")
        self.assertEqual(diag.edges[38, 39], "Flanco de pico/vale")
        custom = replace(self.t, switch_load=(36,) * 6)
        self.assertEqual(barriers(custom)[70, 86], "Transição ITB")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "grid.csv"
            export_resolution(self.s.fit(), p)
            with p.open(encoding="utf-8-sig") as f:
                rows = list(csv.reader(f, delimiter=";"))
            self.assertEqual(len(rows), 31 + len(diag.edges))
            self.assertTrue(all(len(r) == len(rows[0]) for r in rows))
            with self.assertRaises(FileExistsError):
                export_resolution(self.s.fit(), p)
