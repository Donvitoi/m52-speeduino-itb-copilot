#!/usr/bin/env python3
"""
scripts/validate_msq_tunes.py

Automated safety & consistency validator for Speeduino M52B28 ITB (202501.7 M52 v3)
TunerStudio tune files (.msq, .msqpart) and VE Analyze Live preset (.json).

Implements rules R01..R18 from docs/specs/c3_tunes_msq_chaos_tests.md plus R19 (VE lean hole) and R20 (AFR = lambda). Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_INI_REL = Path("dist") / "speeduino_m52_adv.ini"
FILTER_BUILTIN_FUNCS = frozenset({"abs", "min", "max"})


@dataclass
class ValidationResult:
    path: str
    profile: str
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0

    def to_dict(self) -> Dict[str, object]:
        d = asdict(self)
        d["ok"] = self.ok
        return d


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _unquote(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def _parse_float(raw: str) -> Optional[float]:
    try:
        v = float(_unquote(raw))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _parse_float_list(raw: str) -> Optional[List[float]]:
    toks = raw.split()
    out: List[float] = []
    for tok in toks:
        try:
            v = float(tok)
        except ValueError:
            return None
        if not math.isfinite(v):
            return None
        out.append(v)
    return out


def _interp(x: float, xs: List[float], ys: List[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    for i in range(1, len(xs)):
        if x <= xs[i]:
            return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / max(1e-9, xs[i] - xs[i - 1])
    return ys[-1]


def _is_strictly_increasing(vals: List[float]) -> bool:
    return all(vals[i] < vals[i + 1] for i in range(len(vals) - 1))


def _is_non_decreasing(vals: List[float]) -> bool:
    return all(vals[i] <= vals[i + 1] for i in range(len(vals) - 1))


def _load_ini_output_channels(ini_path: Path) -> Set[str]:
    text = ini_path.read_text(encoding="latin-1")
    m = re.search(r"^\s*\[OutputChannels\]\s*$(.*?)(?=^\s*\[|\Z)", text, re.M | re.S)
    if not m:
        return set()
    channels: Set[str] = set()
    for line in m.group(1).splitlines():
        clean = line.split(";", 1)[0].strip()
        if not clean or clean.startswith("#") or "=" not in clean:
            continue
        name = clean.split("=", 1)[0].strip()
        if name:
            channels.add(name)
    return channels


def validate_msq_file(path: Path | str, profile: str = "auto") -> ValidationResult:
    p = Path(path)
    res = ValidationResult(path=str(p), profile=profile)
    if not p.exists():
        res.errors.append(f"[R01] File not found: {p}")
        return res

    try:
        raw_bytes = p.read_bytes()
        root = ET.fromstring(raw_bytes)
    except Exception as exc:
        res.errors.append(f"[R01] Malformed XML: {exc}")
        return res

    version_info: Optional[ET.Element] = None
    constants: Dict[str, str] = {}
    for el in root.iter():
        lt = _local_tag(el.tag)
        if lt == "versionInfo" and version_info is None:
            version_info = el
        elif lt == "constant":
            name = el.attrib.get("name")
            if name:
                constants[name] = el.text if el.text is not None else ""

    # Infer profile if auto
    eff_profile = profile
    if eff_profile == "auto":
        if p.suffix.lower() == ".msqpart":
            eff_profile = "msqpart"
        elif _unquote(constants.get("m52ItbLoadEnable", "")) == "Enabled":
            eff_profile = "stage_b"
        else:
            eff_profile = "stage_a"
    res.profile = eff_profile
    is_full = eff_profile in ("stage_a", "stage_b")

    def err(code: str, msg: str) -> None:
        res.errors.append(f"[{code}] {msg}")

    def warn(code: str, tag: str, msg: str) -> None:
        res.warnings.append(f"[{code}] [{tag}] {msg}")

    def get_str(name: str, code: str, required: bool = True) -> Optional[str]:
        if name not in constants:
            if required:
                err(code, f"Missing constant '{name}'")
            return None
        return _unquote(constants[name])

    def get_num(name: str, code: str, required: bool = True) -> Optional[float]:
        if name not in constants:
            if required:
                err(code, f"Missing constant '{name}'")
            return None
        v = _parse_float(constants[name])
        if v is None:
            err(code, f"Constant '{name}' is not a finite number: {constants[name]!r}")
        return v

    def get_arr(name: str, expected_len: int, code: str, required: bool = True) -> Optional[List[float]]:
        if name not in constants:
            if required:
                err(code, f"Missing array constant '{name}'")
            return None
        vals = _parse_float_list(constants[name])
        if vals is None:
            err(code, f"Array '{name}' contains non-numeric/non-finite entries")
            return None
        if len(vals) != expected_len:
            err(code, f"Array '{name}' length={len(vals)}, expected {expected_len}")
            return None
        return vals

    # R01: XML & Version
    if version_info is None:
        err("R01", "Missing <versionInfo> element")
    else:
        for attr, expected in (
            ("fileFormat", "5.0"),
            ("nPages", "15"),
            ("signature", "speeduino 202501"),
            ("firmwareInfo", "Speeduino+2025.01.7+M52v3"),
        ):
            actual = version_info.attrib.get(attr, "")
            if actual != expected:
                err("R01", f"versionInfo@{attr}={actual!r}, expected {expected!r}")
    if "UNALLOCATED_TOP_11" in constants:
        err("R01", "Obsolete 2025.01.6 constant 'UNALLOCATED_TOP_11' present")
    if "Unused15_106_255" in constants:
        err("R01", "Obsolete 2025.01.6 constant 'Unused15_106_255' present")

    # R02: Catalyst-Safe Rev Limiter
    ept = get_str("engineProtectType", "R02")
    if ept is not None and ept != "Fuel Only":
        err("R02", f"engineProtectType={ept!r}, must be 'Fuel Only' (catalyst protection)")
    hct = get_str("hardCutType", "R02")
    if hct is not None and hct != "Full":
        err("R02", f"hardCutType={hct!r}, must be 'Full'")
    slm = get_str("SoftLimitMode", "R02")
    if slm is not None and slm.strip() != "Relative":
        err("R02", f"SoftLimitMode={slm!r}, must be 'Relative '")
    srl = get_num("SoftRevLim", "R02")
    if srl is not None and srl != 6600.0:
        err("R02", f"SoftRevLim={srl}, expected 6600.0")
    srf = get_num("m52SoftLimFineRpm", "R02")
    if srf is not None and srf != 50.0:
        err("R02", f"m52SoftLimFineRpm={srf}, expected 50.0 (effective Soft 6650 RPM)")
    slret = get_num("SoftLimRetard", "R02")
    if slret is not None and not (4.0 <= slret <= 10.0):
        err("R02", f"SoftLimRetard={slret} out of [4.0..10.0]")
    slmax = get_num("SoftLimMax", "R02")
    if slmax is not None and not (0.5 <= slmax <= 2.0):
        err("R02", f"SoftLimMax={slmax} out of [0.5..2.0]")
    hrl = get_num("hardRevLim", "R02")
    if hrl is not None and hrl != 6800.0:
        err("R02", f"hardRevLim={hrl}, expected 6800.0")
    hyst = get_num("m52RevLimHystRpm", "R02")
    if hyst is not None and not (100.0 <= hyst <= 150.0):
        err("R02", f"m52RevLimHystRpm={hyst} out of [100.0..150.0]")
    rhen = get_str("m52RevHystEnable", "R02")
    if rhen is not None and rhen != "Enabled":
        err("R02", f"m52RevHystEnable={rhen!r}, expected 'Enabled'")
    if is_full:
        hrm = get_str("hardRevMode", "R02")
        if hrm is not None and hrm != "Fixed":
            err("R02", f"hardRevMode={hrm!r}, expected 'Fixed'")

    # R03: Hardware Pazi88 6+3 (full MSQ)
    if is_full:
        for k, exp in (
            ("pinLayout", "BMW PnP"),
            ("nCylinders", "6"),
            ("nInjectors", "6"),
            ("injLayout", "Semi-Sequential"),
            ("sparkMode", "Wasted COP"),
            ("IgInv", "Going Low"),
        ):
            v = get_str(k, "R03")
            if v is not None and v != exp:
                err("R03", f"{k}={v!r}, expected {exp!r}")

    # R04: Coils / Dwell (full MSQ)
    if is_full:
        dr = get_num("dwellrun", "R04")
        if dr is not None and not (1.8 <= dr <= 3.0):
            err("R04", f"dwellrun={dr} out of [1.8..3.0]")
        udl = get_str("useDwellLim", "R04")
        if udl is not None and udl != "On":
            err("R04", f"useDwellLim={udl!r}, expected 'On'")
        dl = get_num("dwellLim", "R04")
        if dl is not None and not (dl <= 8.5):
            err("R04", f"dwellLim={dl} exceeds 8.5")
        dc = get_num("dwellcrank", "R04")
        if dc is not None:
            if not (2.0 <= dc <= 7.0):
                err("R04", f"dwellcrank={dc} out of [2.0..7.0]")
            elif dc > 5.0:
                warn("R04", "DWELLCRANK_HIGH", f"dwellcrank={dc} ms (> 5.0 ms); monitor coil heat on bench")

    # R05: DFCO
    dfco_clt = get_num("dfcoMinCLT", "R05")
    if dfco_clt is not None and dfco_clt < 55.0:
        err("R05", f"dfcoMinCLT={dfco_clt} < 55.0 C (cold ethanol cut risk)")
    if is_full:
        dfco_en = get_str("dfcoEnabled", "R05")
        if dfco_en == "On":
            drpm = get_num("dfcoRPM", "R05")
            if drpm is not None and drpm < 1300.0:
                err("R05", f"dfcoRPM={drpm} < 1300.0")
            dhyst = get_num("dfcoHyster", "R05")
            if dhyst is not None and dhyst < 150.0:
                err("R05", f"dfcoHyster={dhyst} < 150.0")
            dtps = get_num("dfcoTPSThresh", "R05")
            if dtps is not None and not (0.0 < dtps <= 3.0):
                err("R05", f"dfcoTPSThresh={dtps} out of (0.0..3.0]")

    # R06: BMW Inverted TPS & Failsafe
    if is_full:
        tmin = get_num("tpsMin", "R06")
        tmax = get_num("tpsMax", "R06")
        if tmin is not None and tmin != 240.0:
            err("R06", f"tpsMin={tmin}, expected 240.0 (inverted BMW TPS)")
        if tmax is not None and tmax != 45.0:
            err("R06", f"tpsMax={tmax}, expected 45.0 (inverted BMW TPS)")
    tfen = get_str("m52TpsFailEnable", "R06")
    if tfen is not None and tfen != "Enabled":
        err("R06", f"m52TpsFailEnable={tfen!r}, expected 'Enabled'")
    tfmin = get_num("tpsFailMinAdc", "R06")
    if tfmin is not None and not (0.0 < tfmin <= 30.0):
        err("R06", f"tpsFailMinAdc={tfmin} out of (0..30]")
    tfmax = get_num("tpsFailMaxAdc", "R06")
    if tfmax is not None and not (248.0 <= tfmax <= 254.0):
        err("R06", f"tpsFailMaxAdc={tfmax} out of [248..254]")
    tffb = get_num("tpsFailFallbackPct", "R06")
    if tffb is not None:
        if tffb != 0.0:
            err("R06", f"tpsFailFallbackPct={tffb}, expected 0.0")
        if is_full:
            tflood = get_num("tpsflood", "R06")
            if tflood is not None and not (tffb < tflood):
                err("R06", f"tpsFailFallbackPct={tffb} must be < tpsflood={tflood}")
    adcf = get_num("ADCFILTER_TPS", "R06")
    if adcf is not None and not (8.0 <= adcf <= 80.0):
        err("R06", f"ADCFILTER_TPS={adcf} out of [8.0..80.0]")

    # R07: CTPS / RX0 Guard
    ctps = get_str("CTPSEnabled", "R07")
    if ctps is not None and ctps != "Off":
        err("R07", f"CTPSEnabled={ctps!r}, must be 'Off' (UART0 RX0 pinTranslate(0) guard)")

    # R08: External Baro
    ueb = get_str("useExtBaro", "R08")
    if ueb is not None and ueb != "Yes":
        err("R08", f"useExtBaro={ueb!r}, must be 'Yes' (MPXH6115A6U)")
    if is_full:
        bpin = get_str("baroPin", "R08")
        if bpin is not None and bpin != "A5":
            err("R08", f"baroPin={bpin!r}, expected 'A5'")
        bmin = get_num("baroMin", "R08")
        if bmin is not None and bmin != 10.0:
            err("R08", f"baroMin={bmin}, expected 10.0")
        bmax = get_num("baroMax", "R08")
        if bmax is not None and bmax != 121.0:
            err("R08", f"baroMax={bmax}, expected 121.0")
        mmap = get_str("multiplyMAP", "R08")
        if mmap is not None and mmap != "Baro":
            err("R08", f"multiplyMAP={mmap!r}, expected 'Baro'")

    # R09: Fan & CLT Thermal Audit
    fan_en = get_str("fanEnable", "R09", required=is_full)
    if fan_en == "INVALID":
        err("R09", "fanEnable='INVALID' is forbidden")
    elif fan_en == "Off":
        warn(
            "R09",
            "FAN_DISABLED_CLT_AUDIT",
            "fanEnable='Off' (street log peaked at 107-108 C CLT); verify pinFan=47 relay and mechanical cooling (thermostat/viscous/aux fan) before WOT runs",
        )
        fsp = get_num("fanSP", "R09")
        fh = get_num("fanHyster", "R09")
        fwo = get_str("fanWhenOff", "R09")
        fwc = get_str("fanWhenCranking", "R09")
        if fsp is not None and not (88.0 <= fsp <= 96.0):
            err("R09", f"standby fanSP={fsp} out of [88.0..96.0]")
        if fh is not None and not (3.0 <= fh <= 6.0):
            err("R09", f"standby fanHyster={fh} out of [3.0..6.0]")
        if fwo is not None and fwo != "No":
            err("R09", f"standby fanWhenOff={fwo!r}, must be 'No'")
        if fwc is not None and fwc != "No":
            err("R09", f"standby fanWhenCranking={fwc!r}, must be 'No'")
    elif fan_en in ("On/Off", "PWM"):
        fsp = get_num("fanSP", "R09")
        fh = get_num("fanHyster", "R09")
        fwc = get_str("fanWhenCranking", "R09")
        if fsp is not None and not (85.0 <= fsp <= 98.0):
            err("R09", f"active fanSP={fsp} out of [85.0..98.0]")
        if fh is not None and fh < 2.0:
            err("R09", f"active fanHyster={fh} < 2.0")
        if fwc is not None and fwc != "No":
            err("R09", f"active fanWhenCranking={fwc!r}, must be 'No'")
    elif fan_en is not None:
        err("R09", f"Unknown fanEnable={fan_en!r}")
    else:
        # msqpart omits fanEnable: still enforce standby bounds
        fsp = get_num("fanSP", "R09")
        fh = get_num("fanHyster", "R09")
        fwo = get_str("fanWhenOff", "R09")
        fwc = get_str("fanWhenCranking", "R09")
        if fsp is not None and not (88.0 <= fsp <= 96.0):
            err("R09", f"standby fanSP={fsp} out of [88.0..96.0]")
        if fh is not None and not (3.0 <= fh <= 6.0):
            err("R09", f"standby fanHyster={fh} out of [3.0..6.0]")
        if fwo is not None and fwo != "No":
            err("R09", f"standby fanWhenOff={fwo!r}, must be 'No'")
        if fwc is not None and fwc != "No":
            err("R09", f"standby fanWhenCranking={fwc!r}, must be 'No'")

    # R10: Closed-Loop EGO
    ec = get_num("egoCount", "R10")
    if ec is not None and (ec < 4.0 or (ec % 4.0) != 0.0):
        err("R10", f"egoCount={ec} must be >= 4.0 and a multiple of 4.0 (INI scale)")
    elim = get_num("egoLimit", "R10")
    if elim is not None and elim > 12.0:
        err("R10", f"egoLimit={elim} > 12.0")
    erpm = get_num("egoRPM", "R10")
    if erpm is not None and erpm < 800.0:
        err("R10", f"egoRPM={erpm} < 800.0")
    etps = get_num("egoTPSMax", "R10")
    if etps is not None and etps > 80.0:
        err("R10", f"egoTPSMax={etps} > 80.0")
    emin_a = get_num("ego_min_afr", "R10")
    emax_a = get_num("ego_max_afr", "R10")
    emin_l = get_num("ego_min_lambda", "R10")
    emax_l = get_num("ego_max_lambda", "R10")
    if emin_a is not None and not (9.8 <= emin_a <= 11.5):
        err("R10", f"ego_min_afr={emin_a} out of [9.8..11.5]")
    if emax_a is not None and not (15.5 <= emax_a <= 17.0):
        err("R10", f"ego_max_afr={emax_a} out of [15.5..17.0]")
    if emin_a is not None and emin_l is not None and abs(emin_l - emin_a / 14.7) >= 0.005:
        err("R10", f"ego_min_lambda={emin_l} inconsistent with ego_min_afr={emin_a}")
    if emax_a is not None and emax_l is not None and abs(emax_l - emax_a / 14.7) >= 0.005:
        err("R10", f"ego_max_lambda={emax_l} inconsistent with ego_max_afr={emax_a}")
    edel = get_str("m52EgoDelayEnable", "R10")
    if edel is not None and edel != "Enabled":
        err("R10", f"m52EgoDelayEnable={edel!r}, expected 'Enabled'")
    if is_full:
        etype = get_str("egoType", "R10")
        if etype is not None and etype != "Wide Band":
            err("R10", f"egoType={etype!r}, expected 'Wide Band'")
        etemp = get_num("egoTemp", "R10")
        if etemp is not None and etemp < 65.0:
            err("R10", f"egoTemp={etemp} < 65.0")

    # R11: Reset Control (DTR). "Prevent When Running" drives the control pin LOW at boot (utilities.cpp) and resets a wired board forever.
    rc = get_str("resetControl", "R11")
    if rc is not None and rc != "Serial Command":
        err("R11", f"resetControl={rc!r}, expected 'Serial Command'")

    # R12: Page 15 ABI, Flags & Monotonicity
    for k, exp in (
        ("m52ChargeTempEnable", "Enabled"),
        ("m52XTauEnable", "Disabled"),
        ("m52ItbIgnVvtEnable", "Disabled"),
    ):
        v = get_str(k, "R12")
        if v is not None and v != exp:
            err("R12", f"{k}={v!r}, expected {exp!r}")
    exp_stage = "Enabled" if eff_profile == "stage_b" else "Disabled"
    for k in ("m52NlTpsEnable", "m52ItbLoadEnable"):
        v = get_str(k, "R12")
        if v is not None and v != exp_stage:
            err("R12", f"{k}={v!r}, expected {exp_stage!r} for profile '{eff_profile}'")
    for k, n in (
        ("nlTpsRawBins", 8),
        ("itbRpmBins", 6),
        ("ctRpmBins", 6),
        ("xtauCltBins", 4),
        ("xtauRpmBins", 4),
        ("egoDelayRpmBins", 6),
    ):
        arr = get_arr(k, n, "R12")
        if arr is not None:
            if not _is_strictly_increasing(arr):
                err("R12", f"{k} must be strictly increasing: {arr}")
            if k == "nlTpsRawBins" and any(not (0.0 <= x <= 100.0) for x in arr):
                err("R12", f"nlTpsRawBins out of [0..100]: {arr}")
    nl_out = get_arr("nlTpsOutVals", 8, "R12")
    if nl_out is not None:
        if not _is_non_decreasing(nl_out):
            err("R12", f"nlTpsOutVals must be non-decreasing: {nl_out}")
        if any(not (0.0 <= x <= 100.0) for x in nl_out):
            err("R12", f"nlTpsOutVals out of [0..100]: {nl_out}")
    itb_load = get_arr("itbSwitchLoad", 6, "R12")
    if itb_load is not None and any(not (10.0 <= x <= 90.0) for x in itb_load):
        err("R12", f"itbSwitchLoad entries must be in [10..90]: {itb_load}")
    itb_band = get_num("itbBlendBand", "R12")
    if itb_band is not None and not (1.0 <= itb_band <= 20.0):
        err("R12", f"itbBlendBand={itb_band} out of [1.0..20.0]")
    itb_tps = get_arr("itbSwitchTps", 6, "R12")
    if itb_tps is not None:
        if not _is_strictly_increasing(itb_tps):
            err("R12", f"itbSwitchTps must be strictly increasing: {itb_tps}")
        if itb_band is not None and itb_tps[0] < itb_band + 2.0:
            err("R12", f"itbSwitchTps[0]={itb_tps[0]} < itbBlendBand+2.0 ({itb_band + 2.0})")
        # The firmware compares the pedal AFTER the Non-Linear TPS curve. Undo the curve: with ITBs the switch is never below 6 % of pedal.
        nl_raw = get_arr("nlTpsRawBins", 8, "R12")
        if get_str("m52NlTpsEnable", "R12") == "Enabled" and nl_raw is not None and nl_out is not None:
            pedal = [_interp(v, nl_out, nl_raw) for v in itb_tps]
            if min(pedal[1:]) < 6.0:
                err("R12", f"itbSwitchTps={itb_tps} is only {[round(v, 1) for v in pedal]} % of real pedal: write it through nlTpsOutVals")
    itb_baro = get_num("itbBaroSwitchPct", "R12")
    if itb_baro is not None and not (50.0 <= itb_baro <= 100.0):
        err("R12", f"itbBaroSwitchPct={itb_baro} out of [50..100]")

    # R13..R16: Full MSQ tables
    fuel_loads: Optional[List[float]] = None
    if is_full:
        ve_flat = get_arr("veTable", 256, "R13")
        rpm_bins = get_arr("rpmBins", 16, "R13")
        fuel_loads = get_arr("fuelLoadBins", 16, "R13")
        if rpm_bins is not None and not _is_strictly_increasing(rpm_bins):
            err("R13", f"rpmBins not strictly increasing: {rpm_bins}")
        if fuel_loads is not None and not _is_strictly_increasing(fuel_loads):
            err("R13", f"fuelLoadBins not strictly increasing: {fuel_loads}")
        if ve_flat is not None:
            bad_ve = [v for v in ve_flat if not (15.0 <= v <= 250.0)]
            if bad_ve:
                err("R13", f"veTable has {len(bad_ve)} value(s) outside [15..250], first={bad_ve[0]}")
            if rpm_bins is not None:
                ve = [ve_flat[r * 16:(r + 1) * 16] for r in range(16)]
                # R13: WOT top-row cliff
                for c in range(16):
                    if rpm_bins[c] <= 7000.0 and ve[14][c] >= 120.0 and ve[15][c] < 0.85 * ve[14][c]:
                        err(
                            "R13",
                            f"VE top-row lean cliff col={c} ({rpm_bins[c]:.0f} RPM): r15={ve[15][c]} < 0.85*r14 ({0.85 * ve[14][c]:.1f})",
                        )
                # R14: isolated low-RPM spikes
                for r in range(16):
                    for c in range(1, 15):
                        if rpm_bins[c] <= 2500.0 and ve[r][c] > 205.0:
                            nbr_avg = 0.5 * (ve[r][c - 1] + ve[r][c + 1])
                            if ve[r][c] > nbr_avg + 25.0:
                                err(
                                    "R14",
                                    f"VE low-RPM spike [{r},{c}] ({rpm_bins[c]:.0f} RPM): {ve[r][c]} > avg({nbr_avg:.1f})+25",
                                )

                # R19: more manifold pressure can never need clearly less fuel. A drop is a lean hole the wideband cannot measure (it pins at its limit).
                if fuel_loads is not None:
                    for r in range(15):
                        if not 30.0 <= fuel_loads[r] <= (50.0 if eff_profile == "stage_b" else 80.0):
                            continue
                        for c in range(16):
                            if 1100.0 <= rpm_bins[c] <= 4500.0 and ve[r + 1][c] * fuel_loads[r + 1] < 0.93 * ve[r][c] * fuel_loads[r]:
                                err(
                                    "R19",
                                    f"VE lean hole at {rpm_bins[c]:.0f} RPM: {ve[r][c]:.0f} at load {fuel_loads[r]:.0f} falls to {ve[r + 1][c]:.0f} at {fuel_loads[r + 1]:.0f}",
                                )

        # R20: lambdaTable and afrTable are two views of the same ECU bytes
        afr_flat = get_arr("afrTable", 256, "R20")
        lam_flat = get_arr("lambdaTable", 256, "R20")
        if afr_flat is not None and lam_flat is not None:
            off = [i for i in range(256) if abs(afr_flat[i] / 14.7 - lam_flat[i]) > 0.011]
            if off:
                err("R20", f"lambdaTable and afrTable disagree in {len(off)} cell(s), first at row {off[0] // 16} col {off[0] % 16}")

        # R15: Ignition table (advTable1)
        adv_flat = get_arr("advTable1", 256, "R15")
        map_bins1 = get_arr("mapBins1", 16, "R15")
        if map_bins1 is not None and not _is_strictly_increasing(map_bins1):
            err("R15", f"mapBins1 not strictly increasing: {map_bins1}")
        if adv_flat is not None:
            bad_adv = [v for v in adv_flat if not (6.0 <= v <= 42.0)]
            if bad_adv:
                err("R15", f"advTable1 has {len(bad_adv)} value(s) outside [6..42], first={bad_adv[0]}")
            if map_bins1 is not None:
                for r in range(16):
                    if map_bins1[r] >= 85.0:
                        for c in range(16):
                            av = adv_flat[r * 16 + c]
                            if av > 28.0:
                                err("R15", f"advTable1[{r},{c}] (load={map_bins1[r]} >= 85) = {av} > 28.0 deg")

        # R16: VANOS / VVT table
        vvt_flat = get_arr("vvtTable", 64, "R16")
        vvt_rpm = get_arr("rpmBinsVVT", 8, "R16")
        vvt_load = get_arr("loadBinsVVT", 8, "R16")
        if vvt_rpm is not None and not _is_strictly_increasing(vvt_rpm):
            err("R16", f"rpmBinsVVT not strictly increasing: {vvt_rpm}")
        if vvt_load is not None and not _is_strictly_increasing(vvt_load):
            err("R16", f"loadBinsVVT not strictly increasing: {vvt_load}")
        if vvt_flat is not None:
            bad_vvt = [v for v in vvt_flat if not (0.0 <= v <= 100.0)]
            if bad_vvt:
                err("R16", f"vvtTable has {len(bad_vvt)} value(s) outside [0..100], first={bad_vvt[0]}")
            if vvt_rpm is not None and vvt_load is not None:
                for r in range(8):
                    for c in range(8):
                        if (vvt_rpm[c] < 1400.0 and vvt_load[r] <= 30.0) or vvt_rpm[c] >= 4900.0:
                            vv = vvt_flat[r * 8 + c]
                            if vv != 0.0:
                                err(
                                    "R16",
                                    f"vvtTable[{r},{c}] (L={vvt_load[r]}, R={vvt_rpm[c]}) = {vv} != 0.0 in forbidden region",
                                )

    # R17: Stage B load axes
    if eff_profile == "stage_b":
        afr_loads = get_arr("loadBinsAFR", 16, "R17")
        if fuel_loads is not None:
            if fuel_loads[0] < 10.0:
                err("R17", f"fuelLoadBins[0]={fuel_loads[0]} < 10.0")
            if fuel_loads[-1] != 100.0:
                err("R17", f"fuelLoadBins[-1]={fuel_loads[-1]} != 100.0")
        if afr_loads is not None and afr_loads[-1] != 100.0:
            err("R17", f"loadBinsAFR[-1]={afr_loads[-1]} != 100.0")
        if fuel_loads is not None and afr_loads is not None and fuel_loads != afr_loads:
            err("R17", "fuelLoadBins != loadBinsAFR in stage_b")

    return res


def validate_veal_preset(
    path: Path | str,
    ini_path: Path | str,
    mirror_path: Optional[Path | str] = None,
) -> ValidationResult:
    p = Path(path)
    ip = Path(ini_path)
    res = ValidationResult(path=str(p), profile="veal")

    def err(msg: str) -> None:
        res.errors.append(f"[R18] {msg}")

    if not p.exists():
        err(f"VEAL preset not found: {p}")
        return res
    raw = p.read_bytes()
    if mirror_path is not None:
        mp = Path(mirror_path)
        if not mp.exists():
            err(f"VEAL preset mirror missing: {mp}")
        elif mp.read_bytes() != raw:
            err(f"VEAL preset mirror mismatch: {p} != {mp}")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        err(f"Invalid JSON: {exc}")
        return res
    if not isinstance(data, dict):
        err("Root JSON must be an object")
        return res

    adv = data.get("ve_analyze_live_advanced")
    if not isinstance(adv, dict):
        err("Missing 've_analyze_live_advanced' object")
    else:
        if adv.get("auto_burn") is not False:
            err(f"auto_burn={adv.get('auto_burn')!r}, must be False")
        mclt = adv.get("min_coolant_temp_c")
        if not isinstance(mclt, (int, float)) or isinstance(mclt, bool) or mclt < 75:
            err(f"min_coolant_temp_c={mclt!r}, must be >= 75")
        mrpm = adv.get("max_rpm")
        if not isinstance(mrpm, (int, float)) or isinstance(mrpm, bool) or mrpm > 6650:
            err(f"max_rpm={mrpm!r}, must be <= 6650")
        cfilt = adv.get("custom_filter")
        if not isinstance(cfilt, str) or not cfilt.strip():
            err("Missing/empty custom_filter")
        else:
            for bad in ("tpsDOT", "mapDOT"):
                if bad in cfilt:
                    err(f"custom_filter contains invalid case-sensitive channel '{bad}'")
            for req in ("TPSdot", "MAPdot", "DFCOOn", "coolant", "rpm >= 6650"):
                if req not in cfilt:
                    err(f"custom_filter missing required clause/channel '{req}'")
            if not ip.exists():
                err(f"INI file not found for OutputChannels check: {ip}")
            else:
                channels = _load_ini_output_channels(ip)
                if not channels:
                    err(f"No [OutputChannels] found in {ip}")
                else:
                    idents = sorted(set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", cfilt)))
                    unknown = [i for i in idents if i not in FILTER_BUILTIN_FUNCS and i not in channels]
                    if unknown:
                        err(f"custom_filter references unknown INI OutputChannels: {unknown}")

    rev = data.get("rev_limiter_catalyst_safe")
    if not isinstance(rev, dict):
        err("Missing 'rev_limiter_catalyst_safe' object")
    else:
        for k, exp in (
            ("engineProtectType", "Fuel Only"),
            ("hardCutType", "Full"),
            ("effective_soft_limit_rpm", 6650),
            ("hardRevLim_rpm", 6800),
            ("m52RevLimHystRpm", 120),
        ):
            if rev.get(k) != exp:
                err(f"rev_limiter_catalyst_safe.{k}={rev.get(k)!r}, expected {exp!r}")
    return res


def validate_all_dist(root: Path | str = ROOT) -> Tuple[bool, List[ValidationResult]]:
    r = Path(root)
    ini_path = r / DEFAULT_INI_REL
    results: List[ValidationResult] = [
        validate_msq_file(r / "dist" / "M52_StageA_ReadyToRun.msq", profile="stage_a"),
        validate_msq_file(r / "dist" / "M52_StageB_ITB_Blended.msq", profile="stage_b"),
        validate_msq_file(r / "dist" / "M52_StageA_All_Settings.msqpart", profile="msqpart"),
        validate_veal_preset(
            r / "dist" / "veal_m52_preset.json",
            ini_path,
            mirror_path=r / "tunerstudio" / "veal_m52_preset.json",
        ),
    ]

    # The shipped pair must be reproducible: patching dist Stage A gives dist Stage A back, and converting it gives dist Stage B.
    from scripts.patch_current_tune_msq import apply_common_v3

    source = r / "dist" / "M52_StageA_ReadyToRun.msq"
    for stage_b, prof, fname in ((False, "stage_a", source.name), (True, "stage_b", "M52_StageB_ITB_Blended.msq")):
        errors = []
        try:
            made = apply_common_v3(source.read_text(encoding="latin-1"), stage_b=stage_b)
            if made != (r / "dist" / fname).read_text(encoding="latin-1"):
                errors.append("[R01] dist file differs from what scripts/patch_current_tune_msq.py generates from dist Stage A")
        except Exception as exc:
            errors.append(f"[R01] Patcher exception: {exc}")
        results.append(ValidationResult(path=f"<roundtrip>/{fname}", profile=prof, errors=errors))

    all_ok = all(item.ok for item in results)
    return all_ok, results


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Validate M52B28 ITB Speeduino MSQ tunes & VEAL preset (R01..R18).")
    ap.add_argument("--audit", type=str, default=None, help="Audit a single .msq, .msqpart, or .json file.")
    ap.add_argument(
        "--profile",
        choices=("auto", "stage_a", "stage_b", "msqpart", "veal"),
        default="auto",
        help="Validation profile for --audit (default: auto).",
    )
    ap.add_argument("--ini", type=str, default=str(ROOT / DEFAULT_INI_REL), help="Path to speeduino_m52_adv.ini.")
    ap.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON report to stdout.")
    args = ap.parse_args(argv)

    if args.audit:
        target = Path(args.audit)
        prof = args.profile
        if prof == "auto" and target.suffix.lower() == ".json":
            prof = "veal"
        if prof == "veal":
            vr = validate_veal_preset(target, Path(args.ini))
        else:
            vr = validate_msq_file(target, profile=prof)
        results = [vr]
        ok = vr.ok
    else:
        ok, results = validate_all_dist(ROOT)

    if args.as_json:
        print(json.dumps({"ok": ok, "targets": [r.to_dict() for r in results]}, indent=2, ensure_ascii=False))
    else:
        for r in results:
            status = "PASS" if r.ok else "FAIL"
            print(f"[{status}] {r.path} (profile={r.profile}, errors={len(r.errors)}, warnings={len(r.warnings)})")
            for w in r.warnings:
                print(f"  [WARN] {w}")
            for e in r.errors:
                print(f"  [FAIL] {e}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
