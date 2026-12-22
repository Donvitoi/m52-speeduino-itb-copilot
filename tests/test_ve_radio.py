"""Isolated unit tests for the optional local Qt Radio voice controller."""

import os
import subprocess
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QObject, QProcess
    from PySide6.QtWidgets import QApplication

    from copilot.ve_studio import radio as radio_mod
    from copilot.ve_studio.radio import Radio
except ModuleNotFoundError as exc:
    if exc.name != "PySide6":
        raise
    raise unittest.SkipTest("Install requirements-studio.txt for Qt checks") from exc


class _SignalStub:
    def __init__(self):
        self._callbacks = []

    def connect(self, fn):
        self._callbacks.append(fn)

    def emit(self, *args):
        for fn in list(self._callbacks):
            fn(*args)


class _FakeProcess:
    def __init__(self, _parent=None):
        self.finished = _SignalStub()
        self.errorOccurred = _SignalStub()
        self._state = QProcess.ProcessState.NotRunning
        self.started: list[tuple[str, list[str]]] = []
        self.kills = 0
        self.auto_finish_on_kill = True

    def state(self):
        return self._state

    def start(self, program, args):
        self.started.append((program, list(args)))
        self._state = QProcess.ProcessState.Running

    def kill(self):
        self.kills += 1
        if self._state != QProcess.ProcessState.NotRunning and self.auto_finish_on_kill:
            self._state = QProcess.ProcessState.NotRunning
            self.finished.emit(0, QProcess.ExitStatus.NormalExit)

    def complete(self):
        if self._state != QProcess.ProcessState.NotRunning:
            self._state = QProcess.ProcessState.NotRunning
            self.finished.emit(0, QProcess.ExitStatus.NormalExit)


class _Clock:
    def __init__(self, now=100.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class RadioTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def _make_radio(self, platform="linux", which_map=None, say_stdout="", clock=None):
        which_map = {"spd-say": "/usr/bin/spd-say"} if which_map is None else which_map
        fake_run = subprocess.CompletedProcess(
            args=["say", "-v", "?"], returncode=0, stdout=say_stdout, stderr=""
        )
        with (
            patch.object(radio_mod.sys, "platform", platform),
            patch.object(radio_mod.shutil, "which", side_effect=lambda cmd: which_map.get(cmd)),
            patch.object(radio_mod.subprocess, "run", return_value=fake_run),
            patch.object(radio_mod, "QProcess", _FakeProcess),
        ):
            r = Radio(QObject())
        if clock is not None:
            r._clock = clock
        return r

    def test_unavailable_platform_is_silent_and_cannot_enable(self):
        r = self._make_radio(platform="win32", which_map={})
        self.assertFalse(r.available)
        self.assertFalse(r.enabled)
        self.assertFalse(r.enable(True))
        self.assertFalse(r.enabled)
        self.assertFalse(r.announce("Teste", critical=True))
        self.assertEqual(r._proc.started, [])

    def test_linux_spdsay_default_opt_in_and_short_utterance(self):
        clock = _Clock()
        r = self._make_radio(platform="linux", which_map={"spd-say": "/usr/bin/spd-say"}, clock=clock)
        self.assertTrue(r.available)
        self.assertFalse(r.enabled)
        self.assertFalse(r.announce("Ignorado enquanto desligado"))
        self.assertEqual(r._proc.started, [])

        self.assertTrue(r.enable(True))
        self.assertTrue(r.enabled)
        long_msg = " ".join(["Aviso longo de teste"] * 12)
        self.assertTrue(r.announce(long_msg))
        self.assertEqual(len(r._proc.started), 1)
        prog, args = r._proc.started[0]
        self.assertEqual(prog, "/usr/bin/spd-say")
        self.assertEqual(args[:3], ["-l", "pt-BR", "-w"])
        self.assertLessEqual(len(args[3]), 140)

    def test_mac_say_selects_luciana_or_system_fallback(self):
        r_luc = self._make_radio(
            platform="darwin",
            which_map={"say": "/usr/bin/say"},
            say_stdout="Alex en_US # hello\nLuciana pt_BR # ola\n",
        )
        r_luc.enable(True)
        r_luc.announce("Mapa pronto.")
        self.assertEqual(r_luc._proc.started[0], ("/usr/bin/say", ["-v", "Luciana", "Mapa pronto."]))

        r_sys = self._make_radio(
            platform="darwin",
            which_map={"say": "/usr/bin/say"},
            say_stdout="Samantha en_US # hello\n",
        )
        r_sys.enable(True)
        r_sys.announce("Mapa pronto.")
        self.assertEqual(r_sys._proc.started[0], ("/usr/bin/say", ["Mapa pronto."]))

    def test_throttle_25s_and_deduplication(self):
        clock = _Clock(10.0)
        r = self._make_radio(clock=clock)
        r.enable(True)

        self.assertTrue(r.announce("Duas propostas."))
        r._proc.complete()
        clock.advance(5.0)
        self.assertFalse(r.announce("Três propostas."))
        clock.advance(20.0)
        self.assertTrue(r.announce("Três propostas."))
        r._proc.complete()

        clock.advance(30.0)
        self.assertFalse(r.announce("Três propostas."))
        self.assertTrue(r.announce("Três propostas.", repeat=True))
        self.assertEqual(len(r._proc.started), 3)

    def test_critical_preempts_once_and_stop_cancels_queued(self):
        clock = _Clock(50.0)
        r = self._make_radio(clock=clock)
        r._proc.auto_finish_on_kill = False
        r.enable(True)

        self.assertTrue(r.announce("Leitura iniciada."))
        self.assertEqual(len(r._proc.started), 1)

        # Critical while busy queues preemption, kills current, and does not repeat itself.
        self.assertTrue(r.announce("Água acima de 103 graus.", critical=True))
        self.assertEqual(r._proc.kills, 1)
        self.assertFalse(r.announce("Água acima de 103 graus.", critical=True))

        # Completing the killed process drains the queued critical message.
        r._proc.complete()
        self.assertEqual(len(r._proc.started), 2)
        self.assertEqual(r._proc.started[1][1][-1], "Água acima de 103 graus.")

        # A distinct critical message preempts once, and stop() cancels pending + active.
        self.assertTrue(r.announce("Detonação indicada.", critical=True))
        self.assertEqual(r._proc.kills, 2)
        r.stop()
        self.assertEqual(r._proc.kills, 3)
        r._proc.complete()
        self.assertEqual(len(r._proc.started), 2)

        # After stop(), the same message can be announced again cleanly.
        clock.advance(1.0)
        self.assertTrue(r.announce("Detonação indicada.", critical=True))
        self.assertEqual(len(r._proc.started), 3)

    def test_real_qprocess_silent_fallback_and_noncritical_respects_critical(self):
        parent = QObject()
        with patch.object(radio_mod.shutil, "which", return_value=None):
            real_radio = Radio(parent)
        self.assertFalse(real_radio.available)
        self.assertFalse(real_radio.enabled)
        real_radio.stop()

        clock = _Clock(10.0)
        r = self._make_radio(clock=clock)
        r.enable(True)
        self.assertTrue(r.announce("Temperatura crítica.", critical=True))
        # Repeat critical within 25s or while busy is suppressed (no flooding).
        self.assertFalse(r.announce("Temperatura crítica.", critical=True, repeat=True))
        clock.advance(30.0)
        # Non-critical cannot preempt an active critical utterance.
        self.assertFalse(r.announce("Status normal."))
        r._proc.complete()
        # Critical with repeat=True is allowed after 25s once idle.
        self.assertTrue(r.announce("Temperatura crítica.", critical=True, repeat=True))
        self.assertFalse(r.enable(False))
        self.assertFalse(r.enabled)
        self.assertEqual(r._proc.kills, 1)


if __name__ == "__main__":
    unittest.main()
