"""The same streaming job backs native follow mode and file replay."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic

from .analysis import Session
from .sources import REQUIRED, LogReader


class Job:
    def __init__(self, tune, paths, follow=False):
        self.session = Session(tune)
        self.paths = tuple(sorted(map(Path, paths), key=lambda p: p.name.casefold()))
        if not self.paths or (follow and len(self.paths) != 1):
            raise ValueError("Para acompanhar, selecione um único log em gravação.")
        self.follow = follow
        self.stop = Event()
        self.cancel = Event()

    def run(self, emit=lambda report: None):
        seen = set()
        if self.session.logs:
            raise ValueError("Sessão já usada. Inicie uma nova análise.")
        last_emit = 0.0
        for path in self.paths:
            reader = LogReader(path)
            try:
                self.session.start_log(path.name, reader.version)
                if (
                    self.session.tune.knock_mode != "Off"
                    and not {"Knock Active", "Knock Retard"} <= reader.columns.keys()
                ):
                    self.session._warn("Detonação habilitada no MSQ, mas faltam canais no log.")
                if not {"Engine Prot. RPM", "Engine Prot. CLT"} <= reader.columns.keys():
                    self.session._warn("Faltam os estados de proteção do motor no log.")
                digest = hashlib.sha256()
                while not self.cancel.is_set():
                    final = not self.follow or self.stop.is_set()
                    batch = reader.batch(final=not self.follow)
                    for row in batch:
                        digest.update(struct.pack(">7d", *(row[k] for k in REQUIRED[:7])))
                        self.session.observe(row)
                    now = monotonic()
                    if now - last_emit >= 0.6:
                        emit(self.session.fit())
                        last_emit = now
                    if not batch:
                        if final:
                            if self.follow and reader.partial:
                                self.session._warn(
                                    "Último registro incompleto. Encerre a gravação e reabra o log para exportar o MSQ."
                                )
                            break
                        self.stop.wait(0.18)
                if self.cancel.is_set():
                    return None
                if not reader.count:
                    raise ValueError(f"Sem amostras em {path.name}.")
                if digest.digest() in seen:
                    raise ValueError("Log duplicado: não conte a mesma volta duas vezes.")
                seen.add(digest.digest())
            finally:
                reader.close()
        return replace(self.session.fit(), finalized=True)
