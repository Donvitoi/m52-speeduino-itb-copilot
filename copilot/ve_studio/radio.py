"""Optional local-only non-blocking Portuguese opt-in voice controller."""

from __future__ import annotations

import shutil
import subprocess
import sys
from time import monotonic

from PySide6.QtCore import QObject, QProcess

_THROTTLE_SECONDS = 25.0
_MAX_CHARS = 140


def _shorten(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= _MAX_CHARS:
        return clean
    cut = clean[:_MAX_CHARS].rsplit(" ", 1)[0].rstrip(",;:-")
    return cut or clean[:_MAX_CHARS]


def _has_luciana(say_path: str) -> bool:
    try:
        probe = subprocess.run(
            [say_path, "-v", "?"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if probe.returncode != 0:
        return False
    for line in probe.stdout.splitlines():
        head = line.strip().split(None, 1)
        if head and head[0] == "Luciana":
            return True
    return False


def _detect_backend() -> tuple[str | None, tuple[str, ...]]:
    if sys.platform == "darwin":
        say_path = shutil.which("say")
        if not say_path:
            return None, ()
        return say_path, ("-v", "Luciana") if _has_luciana(say_path) else ()
    if sys.platform.startswith("linux"):
        spd_path = shutil.which("spd-say")
        if not spd_path:
            return None, ()
        return spd_path, ("-l", "pt-BR", "-w")
    return None, ()


class Radio(QObject):
    """Opt-in, local-only speech helper using macOS ``say`` or Linux ``spd-say``."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._program, self._base_args = _detect_backend()
        self._enabled = False
        self._throttle = _THROTTLE_SECONDS
        self._clock = monotonic
        self._proc = QProcess(self)
        self._proc.finished.connect(self._on_finished)
        self._proc.errorOccurred.connect(self._on_error)
        self._pending: tuple[str, bool] | None = None
        self._current_critical = False
        self._last_text = ""
        self._last_critical = ""
        self._last_spoken_at: float | None = None
        self._last_critical_at: float | None = None

    @property
    def available(self) -> bool:
        return self._program is not None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def enable(self, active: bool) -> bool:
        if not self.available:
            self._enabled = False
            self.stop()
            return False
        want = bool(active)
        if not want:
            self._enabled = False
            self.stop()
            return False
        self._enabled = True
        return True

    def stop(self) -> None:
        self._pending = None
        self._current_critical = False
        self._last_text = ""
        self._last_critical = ""
        self._last_spoken_at = None
        self._last_critical_at = None
        try:
            if self._proc.state() != QProcess.ProcessState.NotRunning:
                self._proc.kill()
        except RuntimeError:
            pass

    def announce(self, text: str, *, critical: bool = False, repeat: bool = False) -> bool:
        if not self.available or not self._enabled:
            return False
        clean = _shorten(text)
        if not clean:
            return False
        now = self._clock()
        if critical:
            if not repeat and clean == self._last_critical:
                return False
            if (
                repeat
                and clean == self._last_critical
                and (
                    self._is_busy()
                    or (
                        self._last_critical_at is not None
                        and now - self._last_critical_at < self._throttle
                    )
                )
            ):
                return False
            self._last_critical = clean
            self._last_critical_at = now
            self._last_text = clean
            self._last_spoken_at = now
            if self._is_busy():
                self._pending = (clean, True)
                self._proc.kill()
                if not self._is_busy():
                    self._drain()
                return True
            self._start(clean, critical=True)
            return True

        if not repeat and clean == self._last_text:
            return False
        if self._last_spoken_at is not None and now - self._last_spoken_at < self._throttle:
            return False
        if self._is_busy():
            if self._current_critical or (self._pending is not None and self._pending[1]):
                return False
            self._last_text = clean
            self._last_spoken_at = now
            self._pending = (clean, False)
            return True
        self._last_text = clean
        self._last_spoken_at = now
        self._start(clean, critical=False)
        return True

    def _is_busy(self) -> bool:
        try:
            return self._proc.state() != QProcess.ProcessState.NotRunning
        except RuntimeError:
            return False

    def _start(self, text: str, *, critical: bool) -> None:
        if not self._program:
            return
        self._current_critical = critical
        self._proc.start(self._program, [*self._base_args, text])

    def _drain(self) -> None:
        if not self._enabled or self._pending is None or self._is_busy():
            return
        text, critical = self._pending
        self._pending = None
        self._start(text, critical=critical)

    def _on_finished(self, *_args) -> None:
        self._current_critical = False
        self._drain()

    def _on_error(self, *_args) -> None:
        self._current_critical = False
        if not self._is_busy():
            self._pending = None
