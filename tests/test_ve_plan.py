import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from copilot.ve_studio.analysis import Session
from copilot.ve_studio.demo import sample
from copilot.ve_studio.plan import explanation, make_plan, ranked, save_plan
from copilot.ve_studio.runner import Job
from copilot.ve_studio.sources import Tune

ROOT = Path(__file__).resolve().parents[1]


class PlanTests(unittest.TestCase):
    def data(self, errors, **kw):
        t = Tune.read(ROOT / "dist/M52_StageB_ITB_Blended.msq")
        s = Session(t)
        for j, err in enumerate(errors):
            s.start_log(f"{j}.mlg", t.version)
            for i in range(80):
                s.observe({**sample(t, i * 0.08, 2000, 40, err), **kw})
        return replace(s.fit(), finalized=True)

    def test_plan_even_without_proposal(self):
        r = self.data([0.04])
        self.assertEqual(make_plan(r).command, "add")
        self.assertIn("1/3", make_plan(r).detail)
        self.assertEqual(r.changed, [])
        self.assertEqual(ranked(r)[0].index, 85)
        self.assertAlmostEqual(ranked(r)[0].afr, 15.08)
        self.assertAlmostEqual(ranked(r)[0].target, 14.5)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "acerto.txt"
            save_plan(r, path)
            self.assertIn("2000 RPM / 40 %", path.read_text(encoding="utf-8-sig"))
            with self.assertRaises(FileExistsError):
                save_plan(r, path)

    def test_clear_next_action(self):
        for errors, cmd in (
            ([0, 0, 0], "axes"),
            ([0.04] * 3, "copy"),
            ([0.04, 0.04, -0.04], "cell"),
            ([0.04] * 2, "add"),
        ):
            r = self.data(errors)
            self.assertEqual(make_plan(r).command, cmd)
        self.assertIn("74 →", make_plan(self.data([0.04] * 3)).detail)
        self.assertEqual(make_plan(replace(r, finalized=False)).command, "wait")
        self.assertEqual(make_plan(replace(r, spark_issues=((2500, 90, 33),))).command, "why")

    def test_historical_log_is_explained(self):
        base = ROOT / "logs_and_tunes/M52-202501-7-M52v3"
        r = Job(Tune.read(base / "CurrentTune.msq"), [base / "DataLogs/2026-12-14_21.32.12.mlg"]).run()
        self.assertEqual(make_plan(r).command, "why")
        self.assertIn("103", make_plan(r).detail)
        for word in ("arrefecimento", "VE1", "Firmware antigo", "107.0", "13967"):
            self.assertIn(word, explanation(r))
        self.assertEqual(r.changed, [])

    def test_rejected_session(self):
        r = self.data([0.04], CLT=52)
        self.assertFalse(r.accepted)
        self.assertIn("Gwarm", make_plan(r).detail)
        self.assertEqual(make_plan(r).command, "why")
        self.assertIn("80", explanation(r))
        self.assertEqual(r.last_frame[1], 2000)
        self.assertEqual(r.last_filter, "Aquecimento / temperatura")

    def test_spark_block_is_consistent_across_csv_matrix_and_plan(self):
        from copilot.ve_studio.review import export_csv

        t = Tune.read(ROOT / "dist/M52_StageB_ITB_Blended.msq")
        t = replace(t, spark=t.spark[:-1] + (31,))
        s = Session(t)
        for n in range(3):
            s.start_log(str(n), t.version)
            for i in range(60):
                s.observe(sample(t, i * 0.08, 2000, 40, 0.04))
        r = replace(s.fit(), finalized=True)
        self.assertTrue(r.spark_issues)
        self.assertFalse(r.changed)
        self.assertEqual(make_plan(r).command, "why")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "report.csv"
            export_csv(r, p)
            self.assertNotIn(";Proposta;", p.read_text(encoding="utf-8-sig"))
            self.assertIn("Ignição:", p.read_text(encoding="utf-8-sig"))

    def test_bad_wideband_at_load_cannot_unlock_low_load_copy(self):
        t = Tune.read(ROOT / "dist/M52_StageB_ITB_Blended.msq")
        for afr, cut in [(17.4, False), (16, False), (0, False), (17.4, True)]:
            s = Session(t)
            for n in range(3):
                s.start_log(str(n), t.version)
                for i in range(60):
                    s.observe(sample(t, i * 0.08, 2000, 40, 0.04))
            self.assertTrue(s.fit().changed)
            for i in range(80):
                row = sample(t, 5 + i * 0.08, 3500, 94, 0)
                row.update(
                    {
                        "AFR": afr,
                        "AFR Target": 12.5,
                        "MAP": 91,
                        "TPS": 90,
                        "DFCO": int(cut),
                        "PW": 0 if cut else 3,
                    }
                )
                s.observe(row)
            self.assertEqual(bool(s.fit().changed), cut)
            self.assertEqual(any("sob carga" in w for w in s.warnings), not cut)

    def test_read_before_header_then_growing_file(self):
        import csv

        t = Tune.read(ROOT / "dist/M52_StageB_ITB_Blended.msq")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "growing.msl"
            p.touch()
            job = Job(t, [p], True)
            seen = []

            def produce(rep):
                seen.append(rep.total)
                if rep.total:
                    job.stop.set()
                    return
                with p.open("w", newline="") as f:
                    f.write("Speeduino 2025.01.7\n")
                    writer = csv.writer(f, delimiter="\t")
                    for i in range(80):
                        row = sample(t, i * 0.08, 2000, 40, 0.04)
                        row.update({"Engine Prot. RPM": 0, "Engine Prot. CLT": 0})
                        if not i:
                            writer.writerow(row.keys())
                        writer.writerow(row.values())

            result = job.run(produce)
            self.assertEqual(seen, [0, 80])
            self.assertEqual(result.total, 80)
            self.assertTrue(result.finalized)
            self.assertFalse(result.changed)
