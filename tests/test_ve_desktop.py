"""Optional Qt integration test; uses only temporary log files and offscreen widgets."""

import csv
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QEventLoop, Qt, QTimer
    from PySide6.QtTest import QTest

    from copilot.ve_studio.desktop import AxisDialog, QApplication, Studio
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("Install requirements-studio.txt for Qt checks") from exc
from copilot.ve_studio.demo import sample
from copilot.ve_studio.runner import Job
from copilot.ve_studio.sources import Tune


class DesktopTest(unittest.TestCase):
    def test_interactions_follow_and_stop(self):
        app = QApplication.instance() or QApplication([])
        w = Studio()
        w.show()
        app.processEvents()
        self.assertTrue(w.report.demo)
        self.assertFalse(w.copy.isEnabled())
        self.assertFalse(w.follow.isEnabled())
        axis = AxisDialog(w.report, w)
        axis.show()
        for index in range(4):
            axis.mode.setCurrentIndex(index)
            axis.filtered.setChecked(index == 1)
            app.processEvents()
            self.assertFalse(axis.grab().isNull())
        self.assertEqual(axis.table.rowCount(), 30)
        self.assertGreater(axis.edges.rowCount(), 0)
        self.assertTrue(any(b.candidate for b in axis.bands))
        axis.close()
        w.area.setCurrentIndex(3)
        w.layer.setCurrentIndex(1)
        w.pick(85)
        self.assertIn("2000", w.coord.text())
        QTest.keyClick(w.matrix, Qt.Key.Key_Right)
        self.assertEqual(w.matrix.selected, 86)
        w.tabs[2].click()
        self.assertEqual(w.stack.currentIndex(), 2)
        self.assertFalse(w.grab().isNull())
        with tempfile.TemporaryDirectory() as tmp:
            tune = Tune.read(Path(__file__).resolve().parents[1] / "dist/M52_StageB_ITB_Blended.msq")
            path = Path(tmp) / "watch.msl"
            with path.open("w", newline="") as out:
                out.write("Speeduino 2025.01.7\n")
                writer = csv.writer(out, delimiter="\t")
                for i in range(70):
                    r = sample(tune, i * 0.08, 2000, 40, 0.03)
                    r.update({"Engine Prot. RPM": 0, "Engine Prot. CLT": 0})
                    if not i:
                        writer.writerow(r.keys())
                    writer.writerow(r.values())
            loop = QEventLoop()
            w.start_job(Job(tune, [path], follow=True))
            self.assertFalse(w.copy.isEnabled())
            self.assertFalse(w.export.isEnabled())

            def stop(report):
                if report.total:
                    w.stop.click()

            w.job_thread.frame.connect(stop)
            w.job_thread.finished.connect(loop.quit)
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            timeout.start(5000)
            loop.exec()
            self.assertIsNone(w.job_thread)
            self.assertTrue(w.report.finalized)
            self.assertTrue(w.export.isEnabled())
            self.assertFalse(w.copy.isEnabled())
            self.assertEqual(w.report.total, 70)
            w.close()
