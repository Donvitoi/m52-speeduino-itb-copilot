"""Offscreen operator interaction: training cannot confirm or overwrite a real tune."""

import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit

    from copilot.ve_studio.desktop import Studio
    from copilot.ve_studio.guide_view import Glossary
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("Install requirements-studio.txt for Qt checks") from exc
from copilot.ve_studio.practice import Exercise

BASE = Path(__file__).resolve().parents[1] / "dist/M52_StageB_ITB_Blended.msq"


class GuideScreenTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.desk = Studio()
        self.desk.resize(1080, 690)
        self.desk.show()
        self.addCleanup(self.desk.close)
        self.guide = self.desk.guide
        self.app.processEvents()

    def test_training_finished_stays_interactive_and_returns_to_real_map(self):
        d, g = self.desk, self.guide
        d.welcome.training.click()
        self.assertEqual(d.pages.currentWidget(), g)
        self.assertFalse(g.radio.enabled)
        self.assertTrue(g.timer.isActive())
        g.pause.click()
        self.assertFalse(g.timer.isActive())
        self.assertFalse(g.advance.isEnabled())
        g.steps[4].click()
        self.assertFalse(g.advance.isEnabled())
        g.back.click()
        self.assertEqual(g.selected, 0)
        g.fast.click()
        self.assertTrue(g.timer.isActive())
        for stage in (0, 1, 2, 3, 4, 5, 5):
            self.assertEqual(g.journey.active, stage)
            if not g.exercise.done:
                g.fast.click()
                for _ in range(40):
                    g.tick()
                    if g.exercise.done:
                        break
            self.app.processEvents()
            self.assertFalse(d.copy.isEnabled())
            self.assertFalse(d.export.isEnabled())
            self.assertFalse(g.timer.isActive())
            self.assertTrue(g.advance.isEnabled(), g.advance.toolTip())
            self.assertEqual(d.centralWidget().verticalScrollBar().maximum(), 0)
            if stage == 3:
                QTest.mouseClick(g.map, Qt.MouseButton.LeftButton)
                self.assertEqual(d.pages.currentIndex(), 1)
                d.guide_btn.click()
            g.advance.click()
        self.assertIn("6 de 6", g.title.text())
        self.assertFalse(g.advance.isVisible())
        self.assertTrue(d.load_map(BASE))
        self.assertFalse(d.report.demo)
        self.assertEqual(g.journey.active, 0)
        self.assertEqual(g.journey.readings, ())
        self.assertIsNone(g.exercise)
        self.assertFalse(g.timer.isActive())
        self.assertTrue(d.follow.isEnabled())
        self.assertFalse(g.advance.isEnabled())

    def test_silent_replay_and_stale_data(self):
        d, g = self.desk, self.guide
        d.load_map(BASE)
        r = replace(Exercise(0).tick(2000), demo=False)
        with patch.object(g.radio, "announce") as voice:
            g.refresh(r, False, False, False)
            voice.assert_not_called()
            g.refresh(r, True, True, False)
            voice.assert_not_called()
            self.assertIn("Sem dados atuais", g.strip.text())
            self.assertIsNone(g.map.current)
            g.refresh(r, True, True, True)
            self.assertIn("800 RPM", g.strip.text())
            voice.assert_called_once()
            self.assertFalse(g.advance.isEnabled())
            voice.reset_mock()
            g.refresh(r, True, True, False)
            voice.assert_not_called()
            self.assertNotIn("800 RPM", g.strip.text())

    def test_armed_prompt_and_modal_silence(self):
        d, g = self.desk, self.guide
        d.load_map(BASE)
        r = replace(Exercise(0).tick(2000), demo=False)
        g.refresh(replace(d.report, waiting_for_log=True), True, True, False)
        self.assertIn("Inicie a gravação", g.title.text())
        dialog = Glossary(g)
        dialog.setModal(True)
        dialog.show()
        self.app.processEvents()
        with patch.object(g.radio, "announce") as voice:
            g.refresh(r, True, True, True)
            voice.assert_not_called()
        dialog.close()

    def test_glossary_searches_fields_and_labels(self):
        dialog = Glossary(self.guide)
        self.addCleanup(dialog.close)
        search = dialog.findChild(QLineEdit)
        search.setText("itbSwitchTps")
        self.assertGreaterEqual(dialog.keys.count(), 1)
        self.assertIn("Switch TPS", dialog.path.text())
        search.setText("zz_not_here")
        self.assertEqual(dialog.keys.count(), 0)
