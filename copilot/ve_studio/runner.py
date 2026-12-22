"""The same streaming job backs native follow mode and file replay."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import replace
from pathlib import Path
from threading import Event
from time import monotonic

from .analysis import Session
from .live import VirtualVE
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
        self.current_file = ""
        self.virtual = VirtualVE(tune)
        self.folder = None
        self.matched_logs = True

    @classmethod
    def next_recording(cls, tune, directory):
        folder = Path(directory).resolve(strict=True)
        if not folder.is_dir():
            raise ValueError("Selecione a pasta DataLogs do TunerStudio.")
        job = cls(tune, [folder], True)
        job.folder = folder
        job.paths = ()
        job.existing = job._recordings()
        job.current_file = "Aguardando novo MLG em " + folder.name
        return job

    def _recordings(self):
        return {
            p
            for p in self.folder.iterdir()
            if p.suffix.lower() == ".mlg"
            and not p.name.startswith(".")
            and not p.is_symlink()
            and p.is_file()
        }

    def _wait_for_recording(self, emit):
        emit(replace(self.session.fit(), waiting_for_log=True))
        while not self.stop.is_set() and not self.cancel.is_set():
            new = self._recordings() - self.existing
            if len(new) > 1:
                raise ValueError("Mais de um log novo. Escolha o arquivo correto em Ao vivo por log.")
            if new:
                self.paths = tuple(new)
                return True
            self.stop.wait(0.2)
        return False

    def _compare_snapshot(self, reader):
        if reader.snapshot_issue or reader.snapshot is None:
            self.matched_logs = False
        if reader.snapshot_issue:
            self.session._warn(reader.snapshot_issue)
        elif reader.snapshot is not None:
            selected = dict(self.session.tune.calibration)
            recorded = dict(reader.snapshot.calibration)
            delta = sorted(
                k for k in selected.keys() | recorded.keys() if selected.get(k) != recorded.get(k)
            )
            if delta or self.session.tune.version != reader.snapshot.version:
                self.matched_logs = False
                changes = ", ".join(delta[:5]) or "versão"
                self.session._warn(
                    f"{reader.path.name}: o MSQ incorporado diverge em {changes}. Analise este arquivo separadamente com o MSQ da coleta."
                )
        elif reader.binary:
            self.session._warn("Sem MSQ incorporado no MLG. Somente diagnóstico.")

    def _project(self, report):
        values = self.virtual.refresh(report)
        return replace(
            report,
            virtual_changes=tuple((i, v) for i, v in enumerate(values) if v != self.virtual.tune.ve[i]),
        )

    @staticmethod
    def recovery(message):
        if "não combinam" in message:
            return "O log e o MSQ indicam versões diferentes. Em “Abrir mapa MSQ”, selecione a cópia salva quando gravou este log. Não troque o firmware para contornar o aviso."
        if "canal" in message.lower() or "coluna" in message.lower():
            return "Abra o MLG v2 original de DataLogs. Se o erro continuar, verifique no TunerStudio se o INI M52 e os canais listados estão presentes. Um CSV reduzido pode não conter as proteções necessárias."
        if "duplicado" in message:
            return "A mesma gravação foi selecionada duas vezes. Selecione arquivos distintos, sem trechos sobrepostos."
        if "incompleto" in message or "Sem amostras" in message:
            return "Finalize a gravação no TunerStudio. Use Analisar logs para abrir o arquivo completo. Um registro cortado não pode validar a VE."
        return "Confira se a gravação terminou e se o arquivo abre no TunerStudio. Selecione o log original do mesmo projeto sem concatenar ou converter dados."

    def _open(self, path, emit):
        # A TS log can exist before the complete header is flushed. Wait only
        # for an incomplete header on an explicitly selected growing file.
        started = monotonic()
        while not self.cancel.is_set():
            try:
                return LogReader(path)
            except ValueError as exc:
                if not self.follow or not any(
                    k in str(exc) for k in ("Cabeçalho MLG incompleto", "Cabeçalho Time / RPM ausente")
                ):
                    raise
                if self.stop.is_set() or monotonic() - started >= 20:
                    raise ValueError("Cabeçalho incompleto. Nenhuma gravação legível.") from exc
                emit(self.session.fit())
                self.stop.wait(0.60)
        return None

    def run(self, emit=lambda report: None):
        try:
            if self.folder and not self._wait_for_recording(emit):
                return None
            return self._read(emit)
        finally:
            self.virtual.reset()

    def _read(self, emit):
        seen = set()
        if self.session.logs:
            raise ValueError("Sessão já usada. Inicie uma nova análise.")
        last_emit = 0.0
        for path in self.paths:
            self.current_file = path.name
            reader = self._open(path, emit)
            if reader is None:
                return None
            try:
                self.session.start_log(path.name, reader.version)
                self._compare_snapshot(reader)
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
                        preview = self.session.fit()
                        if self.follow:
                            preview = replace(
                                preview,
                                at_tail=not reader.partial
                                and reader.file.tell() == path.stat().st_size,
                            )
                        if self.follow and not preview.at_tail:
                            self.virtual.reset()
                        emit(self._project(preview) if self.follow else preview)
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
        if self.cancel.is_set():
            return None
        result = replace(self.session.fit(), finalized=True, matched_logs=self.matched_logs)
        return self._project(result) if self.follow else result
