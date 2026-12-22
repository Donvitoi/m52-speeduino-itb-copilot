"""Strict readers for the M52 TunerStudio tune and growing MLG v2 / text logs."""

from __future__ import annotations

import csv
import hashlib
import os
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

from .coach import SCALE


def _version(text):
    hit = re.search(r"speeduino[ +:]+(2025\.01\.\d+)", text, re.IGNORECASE)
    return hit[1] if hit else None


@dataclass(frozen=True)
class Tune:
    path: Path
    sha: str
    version: str
    itb: bool
    rpm: tuple
    load: tuple
    ve: tuple
    delays: tuple
    ego_limit: float
    tps_x: tuple
    tps_y: tuple
    nonlinear: bool
    spark: tuple
    ign_load: tuple
    ign_rpm: tuple
    knock_mode: str
    xtau: bool
    warnings: tuple
    itb_rpm: tuple = ()
    switch: tuple = ()
    baro_pct: float = 0.0
    switch_load: tuple = ()
    calibration: tuple = field(default=(), repr=False, compare=False)

    @property
    def unit(self):
        return "%" if self.itb else "kPa"

    @classmethod
    def read(cls, path):
        path = Path(path)
        with path.open("rb") as fh:
            raw = fh.read(4_000_001)
        return cls.parse(path, raw)

    @classmethod
    def parse(cls, path, raw):
        if len(raw) > 4_000_000 or b"<!DOCTYPE" in raw.upper() or b"\x00" in raw:
            raise ValueError("MSQ muito grande ou em formato não suportado.")
        try:
            tree = ET.fromstring(raw)
        except (ET.ParseError, LookupError, ValueError) as exc:
            raise ValueError("O mapa não é um MSQ completo e legível.") from exc
        info = tree.find("{*}versionInfo")
        if info is None or info.get("signature") != "speeduino 202501":
            raise ValueError("É necessário um MSQ Speeduino 202501 completo.")
        version = _version(info.get("firmwareInfo", ""))
        if version not in ("2025.01.6", "2025.01.7"):
            raise ValueError("Versão desconhecida. Confira o projeto no TunerStudio.")
        fields = {}
        for item in tree.iter():
            if item.tag.split("}")[-1] == "constant":
                name = item.get("name")
                if name in fields:
                    raise ValueError(f"Campo repetido no MSQ: {name}")
                fields[name] = item

        def text(key):
            if key not in fields or not fields[key].text:
                raise ValueError(f"Falta {key} no MSQ. Salve o mapa completo.")
            return fields[key].text.strip().strip('"').strip()

        def numbers(key, n, low, high, *, axis=False, integer=False):
            vals = tuple(map(float, text(key).split()))
            if (
                len(vals) != n
                or any(not low <= x <= high for x in vals)
                or (integer and not all(x.is_integer() for x in vals))
                or (axis and any(a >= b for a, b in pairwise(vals)))
            ):
                raise ValueError(f"Valores ou dimensão inválidos em {key}.")
            return tuple(map(int, vals)) if integer else vals

        def flag(key):
            if text(key) not in ("Enabled", "Disabled"):
                raise ValueError(f"Opção desconhecida em {key}.")
            return version == "2025.01.7" and text(key) == "Enabled"

        if (
            text("algorithm") != "MAP"
            or text("fuel2Mode") != "Off"
            or text("stagingEnabled") != "Off"
            or text("egoType") != "Wide Band"
        ):
            raise ValueError(
                "Requer MAP ou ITB M52, uma tabela de combustível, sem staging e sonda wideband."
            )
        if any(
            fields.get("veTable") is None or fields["veTable"].get(k) != "16" for k in ("rows", "cols")
        ):
            raise ValueError("Esperada veTable 16 × 16.")
        warnings = []
        if numbers("stoich", 1, 5, 25)[0] != SCALE:
            warnings.append(
                "Escala de referência diferente da escala M52. Confira stoich e a sonda; não reconfigure o combustível para mudar a unidade."
            )
        if version != "2025.01.7":
            warnings.append("Firmware antigo: apenas diagnóstico. Não misture com dados M52 v3.")
        if text("engineProtectType") != "Fuel Only" or text("hardCutType") != "Full":
            warnings.append("Confira Fuel Only / Full antes de qualquer acerto.")
        if version == "2025.01.7":
            if text("resetControl") != "Prevent When Running":
                warnings.append(
                    "Proteção de reset serial desativada ou incompatível. Valide o circuito com o motor parado."
                )
            if (
                not flag("m52RevHystEnable")
                or text("hardRevMode") != "Fixed"
                or any(
                    float(text(k)) != expected
                    for k, expected in [
                        ("SoftRevLim", 6600),
                        ("m52SoftLimFineRpm", 50),
                        ("hardRevLim", 6800),
                        ("m52RevLimHystRpm", 120),
                    ]
                )
            ):
                warnings.append(
                    "Limites de giro diferentes dos parâmetros do projeto. Revise a calibração."
                )
        rpm = numbers("rpmBins", 16, 0, 15000, axis=True, integer=True)
        load = numbers("fuelLoadBins", 16, 0, 510, axis=True, integer=True)
        ve = numbers("veTable", 256, 1, 255, integer=True)
        delays = (
            numbers("egoDelayRpmBins", 6, 0, 15000, axis=True),
            numbers("egoDelayMs", 6, 50, 2550),
        )
        return cls(
            path,
            hashlib.sha256(raw).hexdigest(),
            version,
            flag("m52ItbLoadEnable"),
            rpm,
            load,
            ve,
            delays,
            numbers("egoLimit", 1, 0, 100)[0],
            numbers("nlTpsRawBins", 8, 0, 100, axis=True),
            numbers("nlTpsOutVals", 8, 0, 100),
            flag("m52NlTpsEnable"),
            numbers("advTable1", 256, -40, 100),
            numbers("mapBins1", 16, 0, 510, axis=True),
            numbers("rpmBins2", 16, 0, 15000, axis=True),
            text("knock_mode"),
            flag("m52XTauEnable"),
            tuple(warnings),
            numbers("itbRpmBins", 6, 0, 15000, axis=True),
            numbers("itbSwitchTps", 6, 0, 100),
            numbers("itbBaroSwitchPct", 1, 50, 100)[0],
            numbers("itbSwitchLoad", 6, 10, 90) if flag("m52ItbLoadEnable") else (),
            tuple(
                sorted(
                    (name, " ".join((item.text or "").split())) for name, item in fields.items() if name
                )
            ),
        )


# Human-readable names as emitted by the supplied INI, not raw ADC/byte fields.
REQUIRED = (
    "Time",
    "RPM",
    "FuelLoad",
    "MAP",
    "Baro Pressure",
    "TPS",
    "AFR",
    "AFR Target",
    "Gego",
    "Gwarm",
    "Accel Enrich",
    "CLT",
    "IAT",
    "Battery V",
    "PW",
    "VE1",
    "DFCO",
    "Hard Limiter",
    "Sync status",
    "Sync Loss #",
    "Engine",
    "Duty Cycle",
    "M52 Status Flags",
    "M52 ITB Load",
    "M52 X Tau Corr",
)
OPTIONAL = (
    "Lambda",
    "Lambda Target",
    "VVT1 Duty",
    "TPS DOT",
    "MAP DOT",
    "rpm/s",
    "Knock Retard",
    "Knock Active",
    "Hard Launch",
    "Boost cut",
    "Soft Limiter",
    "Fuel Cut",
    "TPS ADC",
    "Free RAM",
    "Engine Prot. RPM",
    "Engine Prot. CLT",
    "Engine Prot. MAP",
    "Engine Prot. Oil Pressure",
    "Engine Prot. AFR",
    "Fuel Staging",
    "Advance 1",
    "IgnitionLoad",
)


def _key(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


_NAMES = {_key(k): k for k in REQUIRED + OPTIONAL}
_NAMES[_key("Knock Detected")] = "Knock Active"
_ON_OFF = {"on": 1.0, "off": 0.0}


def _number(value):
    text = value.strip().lower()
    return _ON_OFF[text] if text in _ON_OFF else float(text.replace(",", "."))


_TYPES = {
    0: "B",
    1: "b",
    2: "H",
    3: "h",
    4: "I",
    5: "i",
    6: "q",
    7: "f",
    10: "B",
    11: "H",
    12: "I",
    16: "B",
    17: "H",
    18: "I",
}


class LogReader:
    """Read only complete records; leave a partial tail at its original offset."""

    def __init__(self, path):
        self.path = Path(path)
        self.binary = self.path.suffix.lower() == ".mlg"
        self.file = self.path.open("rb")
        self.version = None
        self.snapshot = None
        self.snapshot_issue = ""
        self.count = 0
        self.partial = False
        self.columns = {}
        self._previous_size = 0
        try:
            if self.binary:
                self._binary_header()
            else:
                self._text_header()
            missing = set(REQUIRED) - self.columns.keys()
            if {"Lambda", "Lambda Target"} <= self.columns.keys():
                missing -= {"AFR", "AFR Target"}
            if missing:
                raise ValueError("Faltam canais no log: " + ", ".join(sorted(missing)))
            self._previous_size = os.fstat(self.file.fileno()).st_size
        except Exception:
            self.close()
            raise

    def close(self):
        self.file.close()

    def _column(self, raw, index):
        name = _NAMES.get(_key(raw))
        if name:
            if name in self.columns:
                raise ValueError(f"Coluna duplicada: {name}")
            self.columns[name] = index

    def _binary_header(self):
        def take(n):
            data = self.file.read(n)
            if len(data) != n:
                raise ValueError("Cabeçalho MLG incompleto. Aguarde o TunerStudio gravar os dados.")
            return data

        magic, version, _, _, start, size, n = struct.unpack(">6sHIIIHH", take(24))
        if (
            magic != b"MLVLG\0"
            or version != 2
            or not 1 <= n <= 2048
            or not 24 + 89 * n <= start <= 8_000_000
        ):
            raise ValueError("Esperado um arquivo MLG v2 de TunerStudio.")
        fmt = ">"
        self.scaling = []
        packed = []
        self.bits = {}
        for idx in range(n):
            field = take(89)
            code = field[0]
            if code not in _TYPES:
                raise ValueError(f"Tipo MLG não reconhecido: {code}")
            fmt += _TYPES[code]
            name = field[1:35].split(b"\0")[0].decode("latin1")
            if code in (16, 17, 18) and not name:
                offset, count = struct.unpack_from(">IB", field, 47)
                if not 1 <= count <= struct.calcsize(_TYPES[code]) * 8:
                    raise ValueError("Contagem inválida de estados compactados.")
                packed.append((idx, offset, count))
            elif not name:
                raise ValueError("Canal MLG sem identificação.")
            else:
                self._column(name, idx)
            self.scaling.append((1.0, 0.0) if code >= 10 else struct.unpack_from(">ff", field, 46))
        self.record = struct.Struct(fmt)
        if self.record.size != size:
            raise ValueError("Tamanho de registro MLG inconsistente.")
        base = self.file.tell()
        info = take(start - base)
        for idx, offset, count in packed:
            pos = offset - base
            for bit in range(count):
                end = info.find(b"\0", pos)
                if pos < 0 or end <= pos or end - pos > 128:
                    raise ValueError("Descrição inválida dos estados MLG.")
                name = info[pos:end].decode("latin1")
                self._column(name, idx)
                if _key(name) in _NAMES:
                    self.bits[_NAMES[_key(name)]] = bit
                pos = end + 1
        # Only the logger preamble identifies the session. Embedded XML is a separate source.
        self.version = _version(
            info.partition(b"NEW_INFO_PROVIDER")[0].partition(b"<?xml")[0].decode("latin1")
        )
        marker = b"LogStart_MAIN_TUNE"
        if marker in info:
            offset = info.index(marker)
            start_xml = info.find(b"<?xml", offset)
            end_xml = info.find(b"</msq>", start_xml)
            if start_xml < 0 or end_xml < start_xml or info.count(marker) != 1:
                self.snapshot_issue = "MSQ incorporado ausente, ambíguo ou incompleto."
            else:
                try:
                    self.snapshot = Tune.parse(self.path, info[start_xml : end_xml + 6])
                except ValueError as exc:
                    self.snapshot_issue = f"MSQ incorporado não conferido: {exc}"

    def _text_header(self):
        for _ in range(24):
            line = self.file.readline(65536).decode("utf-8-sig", "replace")
            self.version = self.version or _version(line)
            if "RPM" not in line or "Time" not in line:
                continue
            self.sep = max(("\t", ";", ","), key=line.count)
            header = next(csv.reader([line], delimiter=self.sep))
            self.width = len(header)
            for i, name in enumerate(header):
                self._column(name, i)
            return
        raise ValueError("Cabeçalho Time / RPM ausente. Selecione MLG v2, MSL ou CSV do projeto.")

    def batch(self, limit=512, *, final=False):
        stat = self.path.stat()
        if (
            not os.path.samestat(stat, os.fstat(self.file.fileno()))
            or stat.st_size < self._previous_size
        ):
            raise ValueError("O log foi substituído ou truncado. Reabra a sessão.")
        self._previous_size = stat.st_size
        self.partial = False
        rows = []
        while len(rows) < limit:
            pos = self.file.tell()
            if self.binary:
                marker = self.file.read(1)
                if not marker:
                    break
                if marker not in (b"\x00", b"\x01"):
                    raise ValueError(f"Bloco MLG inválido na posição {pos}.")
                length = self.record.size + 4 if marker == b"\x00" else 53
                block = self.file.read(length)
                partial = len(block) != length
            else:
                line = self.file.readline(65536)
                if not line:
                    break
                if len(line) == 65536:
                    raise ValueError("Linha de log muito longa.")
                partial = not line.endswith(b"\n") and not final
            if partial:
                self.partial = True
                self.file.seek(pos)
                if final:
                    raise ValueError("Último registro MLG incompleto. Feche a gravação e reabra o log.")
                break
            if self.binary:
                if marker == b"\x01":
                    continue
                payload = block[3:-1]
                if sum(payload) % 256 != block[-1]:
                    raise ValueError(f"Falha na soma de verificação do MLG: registro {self.count + 1}.")
                values = self.record.unpack(payload)
                row = {
                    name: (
                        (values[i] >> self.bits[name]) & 1
                        if name in self.bits
                        else (values[i] + self.scaling[i][1]) * self.scaling[i][0]
                    )
                    for name, i in self.columns.items()
                }
            else:
                if not line.strip() or line.startswith((b"MARK", b'"MARK')):
                    continue
                values = next(csv.reader([line.decode("utf-8", "replace")], delimiter=self.sep))
                if (
                    not self.count
                    and len(values) == self.width
                    and _key(values[self.columns["Time"]]) in ("s", "sec", "time", "seconds")
                ):
                    continue
                if len(values) != self.width:
                    raise ValueError(f"Colunas incompletas no registro {self.count + 1}.")
                try:
                    row = {name: _number(values[i]) for name, i in self.columns.items()}
                except ValueError as exc:
                    raise ValueError(f"Valor inválido no registro {self.count + 1}.") from exc
            # Normalize lambda-only logs once. Detect inconsistent simultaneous channels.
            for key, native in [("AFR", "Lambda"), ("AFR Target", "Lambda Target")]:
                if native in row:
                    if key in row and abs(row[key] / SCALE - row[native]) > 0.005:
                        raise ValueError(
                            "Escalas de λ incompatíveis. Confira stoich e a configuração do projeto."
                        )
                    row.setdefault(key, row[native] * SCALE)
            # Session.observe quarantines non-finite rows, invalidates the
            # entire export, and still allows a diagnostic replay.
            # The session rejects timestamps out of order and resets its delay window.
            self.count += 1
            rows.append(row)
        return rows
