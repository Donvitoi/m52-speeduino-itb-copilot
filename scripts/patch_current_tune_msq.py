#!/usr/bin/env python3
"""
patch_current_tune_msq.py
Aplica todas as configuracoes canonicas v3.1 (Consenso 34 Rodadas R33 + auditoria Red-Team 28/12) do projeto M52B28 ITB
(Escape com Catalisador, Pazi88 MS41 rev 1.3 ATmega2560 -> rev 3.0 STM32F407) sobre um CurrentTune.msq
em kPa, gerando:

  1) M52_StageA_ReadyToRun.msq (default --fw-target v3.1 para FW v3.1 / M52v3.1-LTPS-AVR; usar --fw-target v3.0 para v3.0 legado)
     - Remove MSDROID_COMPAT (habilita msEnvelope_1.0 + CRC-32)
     - Corte seguro p/ catalisador + protecao termica: Fuel Only, Full, hardRevMode="Coolant based",
       coolantProtTemp=[0,40,70,98,102,106], coolantProtRPM=[6800,6800,6800,6800,4500,3000],
       Soft 6650 (6600+50), Hard 6800, Histerese 120, SoftLimMax=0.4 s, airConClTempCut=98 C
     - Zera advTable2 e spark2Mode="Off" (restaura lenta quente de 3 deg para 10-12 deg)
     - advTable1: overrun 10-30 kPa >= 1800 RPM em 28-36 deg; carga >= 70 kPa estritamente <= 28 deg
     - Cranking & Prime: CrankAng=11 deg, crkngAddCLTAdv="No", primePulse=[8.0, 5.0, 2.5, 1.0] ms
     - Curva barometrica unificada (multiplyMAP="Baro", BARO_MIN=70, baroPin="A5"):
       baroFuelBins=[70,76,82,88,92,98,104,112] -> baroFuelValues=[76,83,89,96,100,107,113,122]
     - EGO lastOffset atomico: ego_min 10.8/0.735, ego_max 15.8/1.075 (abaixo do rail ODG 16.488),
       egoMAPMax=78.0, egoKD=0.0, egoLimit=0.0 (malha aberta Stage A para acerto de VE), egoCount=8
     - Standby Fan endurecido (88 C termostato): fanSP=95 C, fanHyster=4 C, fanWhenOff="No",
       fanWhenCranking="No", fanPWMBins=[80,88,94,100] (sem alterar fanEnable)
     - Travas FW v3.0 (Stage A): ADCFILTER_TPS=0, afrProtectEnabled="Off", fuelTrim5..8=0
     - secondarySerialProtocol="Generic (Fixed List)" (lockstep com ini:836)
     - Sanitizacao VE (picos <= 2500 RPM e penhasco WOT) + Page 15 idempotente

  2) M52_StageB_ITB_Blended.msq (default --fw-target v3.1: contrato linear-TPS 9+1)
     - Tudo do Stage A v2.2 + ADCFILTER_TPS=8 (/256) + afrProtectEnabled="Table mode"
     - Todos os 9+1 limiares globais de TPS estritamente LINEARES (dfcoTPSThresh=1.0, idleAdvTPS=1.0,
       taeMinChange=0.5, taeThresh=20.0, taeBins=[10,260,480,850], egoTPSMax=70.0, tpsflood=80.0,
       afrProtectTPS=60.0, afrProtectReactivationTPS=4.5, mapBins2 linear)
     - Apenas itbSwitchTps mapeado [27.5,32.0,38.0,45.5,51.0,54.0]
     - Eixo Y ITB_LOAD_BINS_FLOAT = [10,14,18,22,28,34,40,46,50,54,58,62,68,76,86,100] (todos pares: fuelLoadRes = 2.0)

  3) M52_StageA_All_Settings.msqpart (regenerado automaticamente a partir do Stage A, incluindo ADCFILTER_BARO)

Uso:
    python3 scripts/patch_current_tune_msq.py /caminho/para/CurrentTune.msq [pasta_saida] \
        [--fw-target v3.0|v3.1|stm32] [--preserve-page15] [--baro-kpa 92.0]
"""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Optional

PAGE15_M52_STAGE_A = """  <constant name="m52NlTpsEnable">"Disabled"</constant>
  <constant name="m52ItbLoadEnable">"Disabled"</constant>
  <constant name="m52ChargeTempEnable">"Enabled"</constant>
  <constant name="m52XTauEnable">"Disabled"</constant>
  <constant name="m52EgoDelayEnable">"Enabled"</constant>
  <constant name="m52TpsFailEnable">"Enabled"</constant>
  <constant name="m52ItbIgnVvtEnable">"Disabled"</constant>
  <constant name="m52RevHystEnable">"Enabled"</constant>
  <constant cols="1" digits="1" name="nlTpsRawBins" rows="8" units="%">
 0.0
2.0
5.0
10.0
20.0
40.0
70.0
100.0
</constant>
  <constant cols="1" digits="1" name="nlTpsOutVals" rows="8" units="%">
 0.0
8.0
18.0
30.0
48.0
70.0
88.0
100.0
</constant>
  <constant cols="1" digits="0" name="itbRpmBins" rows="6" units="RPM">
 800.0
1500.0
2500.0
4000.0
5500.0
7000.0
</constant>
  <constant cols="1" digits="1" name="itbSwitchTps" rows="6" units="%">
 9.0
11.0
14.5
18.5
22.5
25.5
</constant>
  <constant cols="1" digits="0" name="itbSwitchLoad" rows="6" units="%Load">
 50.0
50.0
50.0
50.0
50.0
50.0
</constant>
  <constant digits="0" name="itbBaroSwitchPct" units="%Baro">90.0</constant>
  <constant digits="1" name="itbBlendBand" units="%TPS">2.0</constant>
  <constant cols="1" digits="0" name="ctRpmBins" rows="6" units="RPM">
 800.0
1400.0
2200.0
3200.0
4500.0
6500.0
</constant>
  <constant cols="1" digits="0" name="ctCltWeightLow" rows="6" units="%CLT">
 40.0
32.0
24.0
15.0
8.0
4.0
</constant>
  <constant cols="1" digits="0" name="ctCltWeightHigh" rows="6" units="%CLT">
 15.0
10.0
6.0
3.0
2.0
0.0
</constant>
  <constant cols="1" digits="0" name="xtauCltBins" rows="4" units="C">
 20.0
45.0
70.0
90.0
</constant>
  <constant cols="1" digits="0" name="xtauPuddleFrac" rows="4" units="%">
 48.0
36.0
26.0
20.0
</constant>
  <constant cols="1" digits="0" name="xtauEvapTime" rows="4" units="ms">
 650.0
420.0
260.0
180.0
</constant>
  <constant cols="1" digits="0" name="xtauRpmBins" rows="4" units="RPM">
 800.0
2000.0
4000.0
6500.0
</constant>
  <constant cols="1" digits="0" name="xtauRpmMult" rows="4" units="%">
 120.0
100.0
75.0
55.0
</constant>
  <constant digits="0" name="xtauMaxAddPct" units="%">80.0</constant>
  <constant digits="0" name="xtauMaxCutPct" units="%">35.0</constant>
  <constant cols="1" digits="0" name="egoDelayRpmBins" rows="6" units="RPM">
 800.0
1500.0
2500.0
3500.0
5000.0
6500.0
</constant>
  <constant cols="1" digits="0" name="egoDelayMs" rows="6" units="ms">
 480.0
320.0
220.0
160.0
120.0
100.0
</constant>
  <constant digits="0" name="tpsFailMinAdc" units="ADC">15.0</constant>
  <constant digits="0" name="tpsFailMaxAdc" units="ADC">252.0</constant>
  <constant digits="1" name="tpsFailFallbackPct" units="%TPS">0.0</constant>
  <constant digits="0" name="m52SoftLimFineRpm" units="RPM">50.0</constant>
  <constant digits="0" name="m52RevLimHystRpm" units="RPM">120.0</constant>
  <constant cols="1" digits="0" name="Unused15_200_255" rows="56" units="%">
""" + "\n".join(["0.0"] * 56) + "\n</constant>"

# Canonical v3.1 hybrid load rows (identical to StageB.LOAD in M52-CoPilot v2.3.1).
ITB_LOAD_BINS_FLOAT = [
    10.0, 14.0, 18.0, 22.0, 28.0, 34.0, 40.0, 46.0,
    50.0, 54.0, 58.0, 62.0, 68.0, 76.0, 86.0, 100.0,
]
KNEE_RPM = [800.0, 1500.0, 2500.0, 4000.0, 5500.0, 7000.0]
KNEE_PEDAL = [9.0, 11.0, 14.5, 18.5, 22.5, 25.5]
BARO_KPA = 92.0
FLEX_FUEL_ADJ_V31 = [100.0, 108.0, 117.0, 128.0, 141.0, 157.0]

BARO_BINS_V22 = [70.0, 76.0, 82.0, 88.0, 92.0, 98.0, 104.0, 112.0]
BARO_VALUES_V22 = [76.0, 83.0, 89.0, 96.0, 100.0, 107.0, 113.0, 122.0]
COOLANT_PROT_TEMP_V22 = [0.0, 40.0, 70.0, 98.0, 102.0, 106.0]
COOLANT_PROT_RPM_V22 = [6800.0, 6800.0, 6800.0, 6800.0, 4500.0, 3000.0]
PRIME_PULSE_V22 = [8.0, 5.0, 2.5, 1.0]
FAN_PWM_BINS_V22 = [80.0, 88.0, 94.0, 100.0]

FW_TOKENS = {
    "v3.0": "M52v3.0-AVR",
    "v3.1": "M52v3.1-LTPS-AVR",
    "stm32": "M52v3.1-LTPS-STM32-XTAU",
}


def _extract_constant(xml_txt: str, name: str) -> str:
    m = re.search(rf'<constant[^>]*\bname="{re.escape(name)}"[^>]*>(.*?)</constant>', xml_txt, re.S)
    return m.group(1) if m else ""


def _interp1d_vals(x: float, xs: List[float], ys: List[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(len(xs) - 1):
        if x <= xs[i + 1]:
            span = xs[i + 1] - xs[i]
            if span <= 0.0:
                return ys[i]
            return ys[i] + ((x - xs[i]) / span) * (ys[i + 1] - ys[i])
    return ys[-1]


def _numbers(xml_txt: str, name: str) -> List[float]:
    return [float(x) for x in _extract_constant(xml_txt, name).split()]


def _fmt_1d(vals: List[float], digits: int = 1) -> str:
    return "\n " + "\n".join(f"{v:.{digits}f}" for v in vals) + "\n"


def _fmt_2d(rows: List[List[float]], digits: int = 1) -> str:
    body = "\n".join("         " + " ".join(f"{v:.{digits}f}" for v in row) + " " for row in rows)
    return "\n" + body + "\n      "


def switch_tps(raw_bins: List[float], out_vals: List[float]) -> List[float]:
    """itbSwitchTps as the firmware compares it: m52CalcITBLoad sees nlTpsPct2 after the Non-Linear TPS curve."""
    return [round(_interp1d_vals(k, raw_bins, out_vals) * 2.0) / 2.0 for k in KNEE_PEDAL]


def pressure_at_load(load: float, rpm: float, raw_bins: List[float], out_vals: List[float], baro_kpa: float = BARO_KPA) -> float:
    """Manifold pressure (kPa) the engine sees at a hybrid load. Mirrors StageB.pressure() of the TunerStudio plugin."""
    if load <= 50.0:
        return load / 50.0 * 0.9 * baro_kpa
    knee = _interp1d_vals(rpm, KNEE_RPM, KNEE_PEDAL)
    switch = _interp1d_vals(knee, raw_bins, out_vals)
    pedal = _interp1d_vals(switch + (load - 50.0) / 50.0 * (100.0 - switch), out_vals, raw_bins)
    return baro_kpa * (1.0 - 0.10 * max(1.0, pedal / knee) ** -1.9)


def _resample_table_to_itb_load(
    xml_txt: str,
    table: str,
    load_axis: str,
    rpm_axis: str,
    digits: int,
    never_leaner: bool,
    baro_kpa: float = BARO_KPA,
) -> str:
    vals, loads, rpms = _numbers(xml_txt, table), _numbers(xml_txt, load_axis), _numbers(xml_txt, rpm_axis)
    raw_bins, out_vals = _numbers(xml_txt, "nlTpsRawBins"), _numbers(xml_txt, "nlTpsOutVals")
    if len(vals) != 256 or len(loads) != 16 or len(rpms) != 16:
        raise ValueError(f"{table}: tabela ou eixos ausentes.")
    rows: List[List[float]] = []
    for lb in ITB_LOAD_BINS_FLOAT:
        row = [
            _interp1d_vals(
                pressure_at_load(lb, rpms[c], raw_bins, out_vals, baro_kpa=baro_kpa),
                loads,
                [vals[r * 16 + c] for r in range(16)],
            )
            for c in range(16)
        ]
        if never_leaner and lb > 50.0:
            row = [min(a, b) for a, b in zip(row, rows[-1])]
        rows.append([round(v, digits) for v in row])
    text = "\n".join("         " + " ".join(f"{v:.{max(1, digits)}f}" for v in row) for row in rows)
    return replace_scalar(xml_txt, table, "\n " + text.lstrip() + "\n")


def replace_scalar(xml_txt: str, name: str, new_val: str, required: bool = True) -> str:
    pat = re.compile(rf'(<constant[^>]*\bname="{re.escape(name)}"[^>]*>)(.*?)(</constant>)', re.S)
    res, n = pat.subn(lambda m: m.group(1) + new_val + m.group(3), xml_txt, count=1)
    if n == 0:
        if required:
            raise ValueError(f"Constante obrigatoria '{name}' nao encontrada no .msq base.")
        print(f"[AVISO] Constante opcional '{name}' nao encontrada no .msq base.")
    return res


def _sanitize_ve_table(xml_txt: str) -> str:
    """
    Remove isolated low-RPM VE spikes (<= 2500 RPM) and top-row WOT lean cliffs
    (r15 < 0.85 * r14) deterministically BEFORE any Stage B load-axis resample.
    """
    raw_ve = _extract_constant(xml_txt, "veTable")
    raw_rpm = _extract_constant(xml_txt, "rpmBins")
    if not raw_ve or not raw_rpm:
        return xml_txt
    vals = [float(x) for x in raw_ve.split() if x]
    rpms = [float(x) for x in raw_rpm.split() if x]
    if len(vals) != 256 or len(rpms) != 16:
        return xml_txt

    ve = [vals[r * 16:(r + 1) * 16] for r in range(16)]
    changed = False

    for r in range(16):
        for c in range(1, 15):
            if rpms[c] <= 2500.0:
                nbr_avg = 0.5 * (ve[r][c - 1] + ve[r][c + 1])
                if ve[r][c] > 205.0 and ve[r][c] > nbr_avg + 25.0:
                    ve[r][c] = float(max(15, min(245, int(round(nbr_avg)))))
                    changed = True

    for c in range(16):
        if rpms[c] <= 7000.0 and ve[14][c] >= 60.0 and ve[15][c] < 0.85 * ve[14][c]:
            ve[15][c] = float(int(round(max(ve[15][c], ve[14][c]))))
            changed = True

    if not changed:
        return xml_txt
    return replace_scalar(xml_txt, "veTable", _fmt_2d([[int(round(v)) for v in row] for row in ve], digits=1))


def _harden_spark_tables(xml_txt: str) -> str:
    """
    Applies R33 §3 spark safety hardening:
      1) spark2Mode = "Off" & advTable2 = all 0.0 deg (restores hot idle from 3 deg back to 10-12 deg).
      2) advTable1 overrun (10..30 kPa, >= 1800 RPM): smooth 28..36 deg to cut decel EGT/catalyst heat.
      3) advTable1 high load (>= 70 kPa): strictly <= 28.0 deg (protects M52 without knock sensor across 0.85*baro).
    """
    xml_txt = replace_scalar(xml_txt, "spark2Mode", '"Off"')
    zeros16 = [[0.0] * 16 for _ in range(16)]
    xml_txt = replace_scalar(xml_txt, "advTable2", _fmt_2d(zeros16, digits=1))

    adv = _numbers(xml_txt, "advTable1")
    loads = _numbers(xml_txt, "mapBins1")
    rpms = _numbers(xml_txt, "rpmBins2")
    if len(adv) != 256 or len(loads) != 16 or len(rpms) != 16:
        raise ValueError("advTable1 / mapBins1 / rpmBins2 incompletos no .msq.")

    grid = [adv[r * 16:(r + 1) * 16] for r in range(16)]
    for r in range(16):
        ld = loads[r]
        for c in range(16):
            rpm = rpms[c]
            v = grid[r][c]
            if ld <= 30.0 and rpm >= 1800.0:
                target = round(28.0 + 8.0 * min(1.0, max(0.0, (rpm - 1800.0) / (7000.0 - 1800.0))))
                v = float(max(v, min(36.0, target)))
            if ld >= 70.0 and v > 28.0:
                v = 28.0
            grid[r][c] = float(int(round(v)))
    return replace_scalar(xml_txt, "advTable1", _fmt_2d(grid, digits=1))


def _zero_unused_fuel_trims(xml_txt: str) -> str:
    zeros6 = [[0.0] * 6 for _ in range(6)]
    fmt = _fmt_2d(zeros6, digits=1)
    for k in ("fuelTrim5Table", "fuelTrim6Table", "fuelTrim7Table", "fuelTrim8Table"):
        if f'name="{k}"' in xml_txt:
            xml_txt = replace_scalar(xml_txt, k, fmt, required=False)
    return xml_txt


def _strip_msdroid_compat(xml_txt: str) -> str:
    return re.sub(r'[ \t]*<setting\b[^>]*\bname="MSDROID_COMPAT"[^>]*/>\r?\n?', "", xml_txt)


def _update_tune_comment(xml_txt: str, stage_b: bool, fw_target: str) -> str:
    token = FW_TOKENS[fw_target]
    label = "Stage B v3.0 ITB Blended" if stage_b else "Stage A v3.0 ReadyToRun (MAP/SD)"
    comment = f"{label} | fwTarget={token} | R33 Catalyst-Safe"
    pat = re.compile(r'(<bibliography\b[^>]*\btuneComment=")([^"]*)(")', re.S)
    res, n = pat.subn(lambda m: m.group(1) + comment + m.group(3), xml_txt, count=1)
    return res if n else xml_txt


def _upsert_pc_variable(xml_txt: str, name: str, value: str) -> str:
    pat = re.compile(rf'(<pcVariable\b[^>]*\bname="{re.escape(name)}"[^>]*>)(.*?)(</pcVariable>)', re.S)
    res, n = pat.subn(lambda m: m.group(1) + value + m.group(3), xml_txt, count=1)
    if n:
        return res
    anchor = re.compile(r'(<pcVariable\b[^>]*\bname="tsCanId"[^>]*>.*?</pcVariable>)', re.S)
    res, n = anchor.subn(lambda m: m.group(1) + f'\n<pcVariable name="{name}">{value}</pcVariable>', xml_txt, count=1)
    return res if n else xml_txt


def apply_common_v3(
    xml_txt: str,
    stage_b: bool = False,
    fw_target: Optional[str] = None,
    preserve_page15: bool = False,
    baro_kpa: float = BARO_KPA,
) -> str:
    if fw_target is None:
        fw_target = "v3.1"
    if fw_target not in FW_TOKENS:
        raise ValueError(f"fw_target invalido: {fw_target!r} (esperado v3.0, v3.1 ou stm32)")
    if stage_b and fw_target == "v3.0":
        raise ValueError("Stage B exige --fw-target v3.1 ou stm32 (FW v3.0 usa Stage A em kPa).")

    token = FW_TOKENS[fw_target]
    fw_info_str = "Speeduino+2025.01.7+M52v3" if fw_target == "v3.0" else f"Speeduino+2025.01.7+{token}"
    pat_ver = re.compile(r'(<versionInfo\b[^>]*\bfirmwareInfo=")([^"]*)(")', re.S)
    xml_txt, n_ver = pat_ver.subn(lambda m: m.group(1) + fw_info_str + m.group(3), xml_txt, count=1)
    if n_ver == 0:
        raise ValueError("Tag <versionInfo ... firmwareInfo=...> nao encontrada no .msq.")

    xml_txt = _update_tune_comment(xml_txt, stage_b=stage_b, fw_target=fw_target)
    xml_txt = _upsert_pc_variable(xml_txt, "m52FwTarget", f'"{token}"')
    xml_txt = _strip_msdroid_compat(xml_txt)

    # Catalyst-Safe Rev Limiter + Coolant-Based Thermal Protection (6650 Soft / 6800 Hard Fuel Cut / 120 Hyst)
    xml_txt = replace_scalar(xml_txt, "hardCutType", '"Full"')
    xml_txt = replace_scalar(xml_txt, "engineProtectType", '"Fuel Only"')
    xml_txt = replace_scalar(xml_txt, "hardRevMode", '"Coolant based"')
    xml_txt = replace_scalar(xml_txt, "coolantProtTemp", _fmt_1d(COOLANT_PROT_TEMP_V22, digits=1))
    xml_txt = replace_scalar(xml_txt, "coolantProtRPM", _fmt_1d(COOLANT_PROT_RPM_V22, digits=1))
    xml_txt = replace_scalar(xml_txt, "SoftLimitMode", '"Relative "')
    xml_txt = replace_scalar(xml_txt, "SoftRevLim", "6600.0")
    xml_txt = replace_scalar(xml_txt, "SoftLimRetard", "6.0")
    xml_txt = replace_scalar(xml_txt, "SoftLimMax", "0.4")
    xml_txt = replace_scalar(xml_txt, "hardRevLim", "6800.0")
    xml_txt = replace_scalar(xml_txt, "airConClTempCut", "98.0", required=False)

    # Spark hardening (advTable2 = 0 / spark2Mode = Off + advTable1 overrun & <= 28 deg high load)
    xml_txt = _harden_spark_tables(xml_txt)

    # Cranking & Prime (no hot kickback, no catalyst flooding)
    xml_txt = replace_scalar(xml_txt, "CrankAng", "11.0")
    xml_txt = replace_scalar(xml_txt, "crkngAddCLTAdv", '"No"')
    xml_txt = replace_scalar(xml_txt, "primePulse", _fmt_1d(PRIME_PULSE_V22, digits=1))

    # DFCO, External Baro (unified [70..112]->[76..122], pin A5), CTPS (RX0 guard), DTR Reset Control
    xml_txt = replace_scalar(xml_txt, "dfcoMinCLT", "55.0")
    xml_txt = replace_scalar(xml_txt, "useExtBaro", '"Yes"')
    xml_txt = replace_scalar(xml_txt, "baroPin", '"A5"')
    xml_txt = replace_scalar(xml_txt, "baroFuelBins", _fmt_1d(BARO_BINS_V22, digits=1))
    xml_txt = replace_scalar(xml_txt, "baroFuelValues", _fmt_1d(BARO_VALUES_V22, digits=1))
    xml_txt = replace_scalar(xml_txt, "CTPSEnabled", '"Off"')
    xml_txt = replace_scalar(xml_txt, "resetControl", '"Serial Command"')
    xml_txt = replace_scalar(xml_txt, "secondarySerialProtocol", '"Generic (Fixed List)"', required=False)

    # Firmware-target-specific TPS filter & AFR protect guards (+ INI /256 units sync on all 7 ADCFILTER_* constants)
    for af in ("ADCFILTER_TPS", "ADCFILTER_CLT", "ADCFILTER_IAT", "ADCFILTER_O2", "ADCFILTER_BAT", "ADCFILTER_MAP", "ADCFILTER_BARO"):
        xml_txt = re.sub(
            rf'(<constant[^>]*\bname="{af}"[^>]*\bunits=")[^"]*(")',
            r'\g<1>/256\g<2>',
            xml_txt,
            count=1,
        )
    if fw_target == "v3.0":
        xml_txt = replace_scalar(xml_txt, "ADCFILTER_TPS", "0.0")
        xml_txt = replace_scalar(xml_txt, "afrProtectEnabled", '"Off"')
    else:
        xml_txt = replace_scalar(xml_txt, "ADCFILTER_TPS", "8.0")
        xml_txt = replace_scalar(xml_txt, "ADCFILTER_BARO", "48.0", required=False)
        xml_txt = replace_scalar(xml_txt, "afrProtectEnabled", '"Table mode"')
    xml_txt = replace_scalar(xml_txt, "flexFuelAdj", _fmt_1d(FLEX_FUEL_ADJ_V31, digits=1), required=False)
    xml_txt = replace_scalar(xml_txt, "afrProtectMAP", "80.0", required=False)
    xml_txt = replace_scalar(xml_txt, "afrProtectRPM", "3500.0", required=False)
    xml_txt = replace_scalar(xml_txt, "afrProtectTPS", "60.0", required=False)
    xml_txt = replace_scalar(xml_txt, "afrProtectDeviation", "1.4", required=False)
    xml_txt = replace_scalar(xml_txt, "afrProtectDeviationLambda", "0.095", required=False)
    xml_txt = replace_scalar(xml_txt, "afrProtectCutTime", "0.8", required=False)
    xml_txt = replace_scalar(xml_txt, "afrProtectReactivationTPS", "4.5", required=False)

    # Standby Fan hardening (88 C thermostat: off at 91 C = T_stat + 3 C; never alters fanEnable)
    xml_txt = replace_scalar(xml_txt, "fanSP", "95.0")
    xml_txt = replace_scalar(xml_txt, "fanHyster", "4.0")
    xml_txt = replace_scalar(xml_txt, "fanWhenOff", '"No"')
    xml_txt = replace_scalar(xml_txt, "fanWhenCranking", '"No"')
    xml_txt = replace_scalar(xml_txt, "fanPWMBins", _fmt_1d(FAN_PWM_BINS_V22, digits=1), required=False)

    # Closed-Loop EGO refinements (atomic lastOffset pairs below ODG 16.488 AFR 5V rail; open-loop ready in Stage A)
    xml_txt = replace_scalar(xml_txt, "egoCount", "8.0")
    xml_txt = replace_scalar(xml_txt, "egoRPM", "1000.0")
    xml_txt = replace_scalar(xml_txt, "egoTPSMax", "70.0")
    xml_txt = replace_scalar(xml_txt, "egoMAPMax", "78.0")
    xml_txt = replace_scalar(xml_txt, "egoKD", "0.0")
    xml_txt = replace_scalar(xml_txt, "egoLimit", "0.0")
    xml_txt = replace_scalar(xml_txt, "ego_min_afr", "10.8")
    xml_txt = replace_scalar(xml_txt, "ego_min_lambda", "0.735")
    xml_txt = replace_scalar(xml_txt, "ego_max_afr", "15.8")
    xml_txt = replace_scalar(xml_txt, "ego_max_lambda", "1.075")

    # Zero unused cylinder 5..8 trims (were 50% in stock Speeduino base)
    xml_txt = _zero_unused_fuel_trims(xml_txt)

    # Neutralize latent Flex Fuel spark & fuel-temperature tables while flexEnabled="Off" (N2):
    # stock flexAdvAdj adds +10 deg at E100 (28 -> 38 deg WOT!) and uninitialized fuelTempTable spans 12-213%.
    xml_txt = replace_scalar(xml_txt, "flexAdvAdj", _fmt_1d([0.0] * 6, digits=1), required=False)
    xml_txt = replace_scalar(xml_txt, "fuelTempBins", _fmt_1d([0.0, 20.0, 40.0, 60.0, 80.0, 100.0], digits=1), required=False)
    xml_txt = replace_scalar(xml_txt, "fuelTempValues", _fmt_1d([100.0] * 6, digits=1), required=False)

    # Sanitize VE spikes & top-row WOT cliff BEFORE any Stage B load-axis resample
    xml_txt = _sanitize_ve_table(xml_txt)

    # Reject attempting to convert an already-ITB tune with a different switch curve
    hybrid = "Enabled" in _extract_constant(xml_txt, "m52ItbLoadEnable")
    if not preserve_page15:
        p15_block = PAGE15_M52_STAGE_A
        if stage_b:
            stage_a_switch = _extract_constant(p15_block, "itbSwitchTps")
            curve = switch_tps(_numbers(p15_block, "nlTpsRawBins"), _numbers(p15_block, "nlTpsOutVals"))
            p15_block = p15_block.replace(
                '<constant name="m52NlTpsEnable">"Disabled"</constant>',
                '<constant name="m52NlTpsEnable">"Enabled"</constant>',
            ).replace(
                '<constant name="m52ItbLoadEnable">"Disabled"</constant>',
                '<constant name="m52ItbLoadEnable">"Enabled"</constant>',
            ).replace(stage_a_switch, _fmt_1d(curve, digits=1))
            if hybrid and _numbers(xml_txt, "itbSwitchTps") != curve:
                raise ValueError("O tune ja esta em carga ITB com outra curva de virada. Gere o Stage B a partir de um Stage A em kPa.")
        elif hybrid:
            raise ValueError("O tune esta em carga ITB (%Load). Carregue primeiro um Stage A em kPa.")

        pat_unused = re.compile(r'[ \t]*<constant[^>]*\bname="Unused15_106_255"[^>]*>.*?</constant>', re.S)
        xml_txt, n_u = pat_unused.subn(lambda _m: p15_block, xml_txt, count=1)
        if n_u == 0:
            pat_v3 = re.compile(
                r'[ \t]*<constant[^>]*\bname="m52NlTpsEnable"[^>]*>.*?</constant>'
                r'.*?<constant[^>]*\bname="Unused15_200_255"[^>]*>.*?</constant>',
                re.S,
            )
            xml_txt, n_v3 = pat_v3.subn(lambda _m: p15_block, xml_txt, count=1)
            if n_v3 == 0:
                raise ValueError(
                    "Ancora Page 15 (Unused15_106_255 ou m52NlTpsEnable..Unused15_200_255) nao encontrada no .msq."
                )

    if stage_b and not hybrid:
        bins = _fmt_1d(ITB_LOAD_BINS_FLOAT, digits=1)
        xml_txt = _resample_table_to_itb_load(xml_txt, "veTable", "fuelLoadBins", "rpmBins", 0, False, baro_kpa=baro_kpa)
        for table, digits in (("afrTable", 1), ("lambdaTable", 4)):
            xml_txt = _resample_table_to_itb_load(xml_txt, table, "loadBinsAFR", "rpmBinsAFR", digits, True, baro_kpa=baro_kpa)
        xml_txt = replace_scalar(xml_txt, "fuelLoadBins", bins)
        xml_txt = replace_scalar(xml_txt, "loadBinsAFR", bins)

    if stage_b:
        # FW v3.1+ 9+1 linear-TPS domain contract: ALL global TPS thresholds stay strictly linear!
        # (Only itbSwitchTps is mapped via nlTpsOutVals above.)
        for name, value in (
            ("tpsflood", "80.0"),
            ("dfcoTPSThresh", "1.0"),
            ("idleAdvTPS", "1.0"),
            ("taeMinChange", "0.5"),
            ("taeThresh", "20.0"),
            ("egoTPSMax", "70.0"),
        ):
            xml_txt = replace_scalar(xml_txt, name, value)
        xml_txt = replace_scalar(xml_txt, "taeBins", _fmt_1d([10.0, 260.0, 480.0, 850.0], digits=1))

    # Remove obsolete 2025.01.6 unallocated padding constant if present
    xml_txt = re.sub(r'[ \t]*<constant[^>]*\bname="UNALLOCATED_TOP_11"[^>]*>.*?</constant>\r?\n?', "", xml_txt, flags=re.S)

    # Post-generation self-check: well-formed XML & zero obsolete constants remaining
    ET.fromstring(xml_txt.encode("latin-1", errors="ignore"))
    if re.search(r'\bname="UNALLOCATED_TOP_11"', xml_txt) or re.search(r'\bname="Unused15_106_255"', xml_txt):
        raise ValueError("Constante obsoleta (UNALLOCATED_TOP_11 ou Unused15_106_255) ainda presente apos patch.")
    return xml_txt


def generate_stage_a_msqpart(stage_a_xml: str) -> str:
    """Regenerates M52_StageA_All_Settings.msqpart directly from Stage A v2.2 so it never drifts."""
    def grab(name: str) -> str:
        m = re.search(rf'([ \t]*<constant[^>]*\bname="{re.escape(name)}"[^>]*>.*?</constant>)', stage_a_xml, re.S)
        if not m:
            raise ValueError(f"msqpart: constante '{name}' ausente em Stage A.")
        return "  " + m.group(1).strip()

    p0 = "\n".join(grab(k) for k in ("SoftLimitMode", "hardCutType", "dfcoMinCLT", "CTPSEnabled", "fanWhenOff", "fanWhenCranking", "crkngAddCLTAdv", "primePulse"))
    p3 = "\n".join(grab(k) for k in ("resetControl", "CrankAng", "SoftRevLim", "SoftLimRetard", "SoftLimMax", "hardRevLim", "ADCFILTER_TPS", "ADCFILTER_BARO", "baroFuelBins", "baroFuelValues"))
    p5 = "\n".join(grab(k) for k in ("engineProtectType", "useExtBaro", "baroPin", "egoKD", "egoCount", "egoLimit", "ego_min_afr", "ego_min_lambda", "ego_max_afr", "ego_max_lambda", "egoRPM", "egoTPSMax", "fanSP", "fanHyster", "fanPWMBins"))
    p8 = "\n".join(grab(k) for k in (
        "secondarySerialProtocol", "egoMAPMax", "hardRevMode", "coolantProtRPM", "coolantProtTemp",
        "afrProtectEnabled", "afrProtectMAP", "afrProtectRPM", "afrProtectTPS",
        "afrProtectDeviationLambda", "afrProtectDeviation", "afrProtectCutTime", "afrProtectReactivationTPS",
    ))
    p9 = "\n".join(grab(k) for k in ("spark2Mode",))
    p13 = "\n".join(grab(k) for k in ("advTable2",))
    p14_names = (
        "airConClTempCut",
        "m52NlTpsEnable", "m52ItbLoadEnable", "m52ChargeTempEnable", "m52XTauEnable",
        "m52EgoDelayEnable", "m52TpsFailEnable", "m52ItbIgnVvtEnable", "m52RevHystEnable",
        "nlTpsRawBins", "nlTpsOutVals", "itbRpmBins", "itbSwitchTps", "itbSwitchLoad",
        "itbBaroSwitchPct", "itbBlendBand", "ctRpmBins", "ctCltWeightLow", "ctCltWeightHigh",
        "xtauCltBins", "xtauPuddleFrac", "xtauEvapTime", "xtauRpmBins", "xtauRpmMult",
        "xtauMaxAddPct", "xtauMaxCutPct", "egoDelayRpmBins", "egoDelayMs",
        "tpsFailMinAdc", "tpsFailMaxAdc", "tpsFailFallbackPct", "m52SoftLimFineRpm", "m52RevLimHystRpm",
    )
    p14 = "\n".join(grab(k) for k in p14_names)
    m_c = re.search(r'<bibliography\b[^>]*\btuneComment="([^"]*)"', stage_a_xml, re.S)
    m_f = re.search(r'<versionInfo\b[^>]*\bfirmwareInfo="([^"]*)"', stage_a_xml, re.S)
    comment = m_c.group(1) if m_c else "Stage A v3.0 | fwTarget=M52v3.1-LTPS-AVR | R33 Catalyst-Safe"
    fw_info = m_f.group(1) if m_f else "Speeduino+2025.01.7+M52v3.1-LTPS-AVR"
    out = f"""<?xml version="1.0" encoding="ISO-8859-1"?>
<msq xmlns="http://www.msefi.com/:msq">
<bibliography author="M52B28 ITB Advanced Fork v3.1 (Catalyst-Safe)" tuneComment="{comment} + Unified Baro + Atomic EGO + M52 Page 15" writeDate="Mon Dec 28 2026"/>
<versionInfo fileFormat="5.0" firmwareInfo="{fw_info}" nPages="15" signature="speeduino 202501"/>
<page number="0" size="128">
{p0}
</page>
<page number="3" size="128">
{p3}
</page>
<page number="5" size="128">
{p5}
</page>
<page number="8" size="192">
{p8}
</page>
<page number="9" size="192">
{p9}
</page>
<page number="13" size="288">
{p13}
</page>
<page number="14" size="256">
{p14}
</page>
</msq>
"""
    ET.fromstring(out.encode("latin-1", errors="ignore"))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Gera Stage A v2.2 (FW v3.0), Stage B v2.2 (FW v3.1) e msqpart.")
    ap.add_argument("input_msq", help="Caminho para CurrentTune.msq em kPa (Stage A).")
    ap.add_argument("out_dir", nargs="?", default=None, help="Pasta de saida (default: pasta do input_msq).")
    ap.add_argument("--fw-target", choices=("v3.0", "v3.1", "stm32"), default="v3.1", help="Target de firmware para Stage A (default: v3.1).")
    ap.add_argument("--preserve-page15", action="store_true", help="Nao sobrescreve os valores existentes da Page 15.")
    ap.add_argument("--baro-kpa", type=float, default=BARO_KPA, help="Baro de referencia para conversao Stage B (default: 92.0 kPa).")
    ap.add_argument("--write-msqpart", action="store_true", help="Regenera tambem M52_StageA_All_Settings.msqpart.")
    args = ap.parse_args()

    in_path = Path(args.input_msq).resolve()
    out_dir = Path(args.out_dir).resolve() if args.out_dir else in_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    raw = in_path.read_text(encoding="latin-1")
    stage_a = apply_common_v3(raw, stage_b=False, fw_target=args.fw_target, preserve_page15=args.preserve_page15, baro_kpa=args.baro_kpa)
    stage_b_target = "v3.1" if args.fw_target == "v3.0" else args.fw_target
    stage_b = apply_common_v3(raw, stage_b=True, fw_target=stage_b_target, preserve_page15=args.preserve_page15, baro_kpa=args.baro_kpa)

    out_a = out_dir / "M52_StageA_ReadyToRun.msq"
    out_b = out_dir / "M52_StageB_ITB_Blended.msq"
    out_a.write_text(stage_a, encoding="latin-1")
    out_b.write_text(stage_b, encoding="latin-1")
    print(f"[OK] Gerado Stage A v2.3 ({args.fw_target}): {out_a}")
    print(f"[OK] Gerado Stage B v2.3 ({stage_b_target}): {out_b}")
    if args.write_msqpart:
        out_p = out_dir / "M52_StageA_All_Settings.msqpart"
        out_p.write_text(generate_stage_a_msqpart(stage_a), encoding="latin-1")
        print(f"[OK] Regenerado msqpart: {out_p}")


if __name__ == "__main__":
    main()
