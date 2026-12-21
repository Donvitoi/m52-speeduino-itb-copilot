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
        self.assertIsNone(w.report)
        w.welcome.example.click()
        self.assertTrue(w.report.demo)
        self.assertEqual(w.pages.currentIndex(), 0)
        w.results.inspect.click()
        self.assertEqual(w.pages.currentIndex(), 1)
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

    def test_operator_clicks_from_files_to_verified_copy(self):
        from unittest.mock import patch

        from PySide6.QtCore import QMimeData, QPointF, QUrl
        from PySide6.QtGui import QDropEvent
        from PySide6.QtWidgets import (
            QCheckBox,
            QDialogButtonBox,
            QFileDialog,
            QMessageBox,
        )

        app = QApplication.instance() or QApplication([])
        w = Studio()
        w.resize(1080, 690)
        w.show()
        app.processEvents()
        self.addCleanup(w.close)
        base = Path(__file__).resolve().parents[1] / "dist/M52_StageB_ITB_Blended.msq"
        tune = Tune.read(base)

        def wait():
            loop = QEventLoop()
            timer = QTimer()
            timer.setSingleShot(True)
            timer.timeout.connect(loop.quit)
            w.job_thread.finished.connect(loop.quit)
            timer.start(6000)
            loop.exec()
            app.processEvents()
            self.assertIsNone(w.job_thread)

        def launch(paths):
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
            event = QDropEvent(
                QPointF(10, 10),
                Qt.DropAction.CopyAction,
                mime,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            w.dropEvent(event)
            self.assertTrue(event.isAccepted())
            wait()

        with tempfile.TemporaryDirectory() as td:
            logs = [Path(td) / f"trip{n}.msl" for n in range(3)]
            for n, path in enumerate(logs):
                with path.open("w", newline="") as stream:
                    stream.write("Speeduino 2025.01.7\n")
                    writer = csv.writer(stream, delimiter="\t")
                    for i in range(75):
                        row = sample(tune, i * 0.08, 2000, 40, 0.04 + n * 0.0001)
                        row.update({"Engine Prot. RPM": 0, "Engine Prot. CLT": 0})
                        if not i:
                            writer.writerow(row)
                        writer.writerow(row.values())
            launch([base, logs[0]])
            self.assertEqual(w.results.plan.command, "add")
            self.assertIn("Faltam 2", w.results.message.text())
            self.assertFalse(w.copy.isEnabled())
            self.assertEqual(w.centralWidget().verticalScrollBar().maximum(), 0)
            bad = Path(td) / "wrong.csv"
            bad.write_text("Time,RPM,AFR\n0,2000,14.5\n")
            with patch.object(QMessageBox, "warning") as warn:
                w.import_logs([bad], add=True)
                wait()
                warn.assert_called_once()
            self.assertEqual(w.paths, (logs[0].resolve(),))
            self.assertEqual(w.report.total, 75)
            with patch.object(
                QFileDialog, "getOpenFileNames", return_value=([str(p) for p in logs[1:]], "")
            ):
                w.results.primary.click()
                wait()
            self.assertEqual(w.results.plan.command, "copy")
            self.assertEqual(w.report.changed, [85])
            self.assertEqual(w.pages.currentIndex(), 0)
            self.assertTrue(w.results.primary.isVisible())
            self.assertIn("74 →", w.results.message.text())
            w.results.inspect.click()
            self.assertEqual(w.matrix.selected, 85)
            w.plan_btn.click()
            file = Path(td) / "review.msq"
            checks = []

            def confirm():
                dlg = app.activeModalWidget()
                buttons = dlg.findChild(QDialogButtonBox)
                save = buttons.button(QDialogButtonBox.StandardButton.Save)
                checks.append(save.isEnabled())
                for chk in dlg.findChildren(QCheckBox):
                    chk.click()
                checks.append(save.isEnabled())
                save.click()

            with patch.object(w, "destination", return_value=file):
                QTimer.singleShot(0, confirm)
                w.results.primary.click()
            self.assertEqual(checks, [False, True])
            self.assertTrue(file.exists())
            saved = Tune.read(file)
            self.assertEqual([i for i in range(256) if saved.ve[i] != tune.ve[i]], [85])
            self.assertEqual(saved.ve[85], w.report.cells[85].new)
            txt = Path(td) / "plan.txt"
            with patch.object(w, "destination", return_value=txt):
                w.save_text.click()
            self.assertIn("74 →", txt.read_text(encoding="utf-8-sig"))
            launch([bad])
            self.assertIn("Faltam canais", w.results.message.text())
            self.assertFalse(w.copy.isEnabled())
            self.assertFalse(w.export.isVisible())
            self.assertFalse(w.save_text.isEnabled())
            self.assertEqual(w.results.plan.command, "logs")
            self.assertTrue(w.results.primary.isVisible())

    def test_live_hides_stale_frame(self):
        from copilot.ve_studio.analysis import Session

        app = QApplication.instance() or QApplication([])
        w = Studio()
        w.show()
        self.addCleanup(w.close)
        t = Tune.read(Path(__file__).resolve().parents[1] / "dist/M52_StageB_ITB_Blended.msq")
        s = Session(t)
        s.observe(sample(t, 1.0, 2000, 40, 0.02))
        report = s.fit()
        w.reading.refresh(report, True, 0, False)
        app.processEvents()
        self.assertEqual(w.reading.metrics[1].text(), "2000")
        w.reading.refresh(report, True, 6, False)
        app.processEvents()
        self.assertIn("Sem novos", w.reading.status.text())
        self.assertEqual(w.reading.metrics[1].text(), "—")
