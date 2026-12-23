#!/usr/bin/env python3
"""
patch_current_tune_msq.py
Aplica TODAS as configuracoes propostas do projeto M52B28 ITB (v3 - Escape com Catalisador)
diretamente sobre o CurrentTune.msq real do carro, sem alterar nenhuma outra calibracao,
gerando dois arquivos prontos para carregar no TunerStudio:

  1) M52_StageA_ReadyToRun.msq
     - Seguro para dar partida imediata na tabela VE atual!
     - Corte de giro seguro p/ catalisador: Fuel Only, Soft 6650 RPM (6600+50), Hard 6800 RPM, Histerese 120 RPM
     - ADCFILTER_TPS = 8%, egoCount = 8, EGO limitado (1000 RPM, 70% TPS, +/-10%, AFR 10.2..16.5)
     - dfcoMinCLT = 55 C, useExtBaro = "Yes", CTPSEnabled = "Off", resetControl = "Serial Command"
     - Standby Fan pre-endurecido (fanSP = 93 C, fanHyster = 4 C, fanWhenOff = "No") sem alterar fanEnable
     - Sanitizacao VE (picos <= 2500 RPM e penhasco WOT na linha de topo) e Page 15 idempotente
     - Todas as curvas da Page 15 preenchidas; Failsafe + Charge Temp + EGO Delay + Rev Hyst ATIVOS

  2) M52_StageB_ITB_Blended.msq
     - Tudo da Stage A + Non-Linear TPS + Modo ITB Blended ATIVOS
     - veTable, afrTable e lambdaTable convertidas de kPa para %Load com a virada medida nos logs de 21-22/12/2026
     - itbSwitchTps gravado na unidade que o firmware compara: pedal JA passado pela curva Non-Linear TPS
     - So converte uma entrada em kPa. Um tune que ja esteja em carga ITB e recusado (nao ha como saber a virada dele)

Uso:
    python3 scripts/patch_current_tune_msq.py /caminho/para/CurrentTune.msq [pasta_saida]
"""

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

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
 8.5
11.0
14.5
18.0
20.5
23.0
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

# Hybrid load rows. 10 covers closed-throttle overrun. Above 50 the row is throttle; the map saturates near 75, so the resolution sits
# where VE still changes. Same numbers as StageB.LOAD in the TunerStudio plugin.
ITB_LOAD_BINS_FLOAT = [
    10.0, 16.0, 20.0, 26.0, 30.0, 36.0, 40.0, 46.0,
    50.0, 54.0, 58.0, 62.0, 66.0, 70.0, 76.0, 100.0,
]
# Pedal opening (linear %) where MAP reaches 90 % of Baro, measured in the owner's 21-22 Dec 2026 logs.
# 5500 and 7000 RPM are extrapolated. Same numbers as Guide.LOGGED_KNEE in the TunerStudio plugin.
KNEE_RPM = [800.0, 1500.0, 2500.0, 4000.0, 5500.0, 7000.0]
KNEE_PEDAL = [8.5, 11.0, 14.5, 18.0, 20.5, 23.0]
BARO_KPA = 92.0


def _extract_constant(xml_txt: str, name: str) -> str:
    m = re.search(rf'<constant[^>]*\bname="{re.escape(name)}"[^>]*>(.*?)</constant>', xml_txt, re.S)
    if not m:
        return ""
    return m.group(1)


def _interp1d_vals(x: float, xs: list[float], ys: list[float]) -> float:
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


def _numbers(xml_txt: str, name: str) -> list[float]:
    return [float(x) for x in _extract_constant(xml_txt, name).split()]


def switch_tps(raw_bins: list[float], out_vals: list[float]) -> list[float]:
    """itbSwitchTps as the firmware compares it: m52CalcITBLoad sees the pedal after the Non-Linear TPS curve."""
    return [round(_interp1d_vals(k, raw_bins, out_vals) * 2.0) / 2.0 for k in KNEE_PEDAL]


def pressure_at_load(load: float, rpm: float, raw_bins: list[float], out_vals: list[float]) -> float:
    """Manifold pressure (kPa) the engine sees at a hybrid load. Mirrors StageB.pressure() of the TunerStudio plugin."""
    if load <= 50.0:
        return load / 50.0 * 0.9 * BARO_KPA
    knee = _interp1d_vals(rpm, KNEE_RPM, KNEE_PEDAL)
    switch = _interp1d_vals(knee, raw_bins, out_vals)
    pedal = _interp1d_vals(switch + (load - 50.0) / 50.0 * (100.0 - switch), out_vals, raw_bins)
    return BARO_KPA * (1.0 - 0.10 * max(1.0, pedal / knee) ** -1.9)


def _resample_table_to_itb_load(xml_txt: str, table: str, load_axis: str, rpm_axis: str, digits: int, never_leaner: bool) -> str:
    """Resample a 16x16 table from MAP (kPa) rows to hybrid %Load rows along the measured throttle curve."""
    vals, loads, rpms = _numbers(xml_txt, table), _numbers(xml_txt, load_axis), _numbers(xml_txt, rpm_axis)
    raw_bins, out_vals = _numbers(xml_txt, "nlTpsRawBins"), _numbers(xml_txt, "nlTpsOutVals")
    if len(vals) != 256 or len(loads) != 16 or len(rpms) != 16:
        raise ValueError(f"{table}: tabela ou eixos ausentes.")
    rows: list[list[float]] = []
    for lb in ITB_LOAD_BINS_FLOAT:
        row = [_interp1d_vals(pressure_at_load(lb, rpms[c], raw_bins, out_vals), loads, [vals[r * 16 + c] for r in range(16)]) for c in range(16)]
        if never_leaner and lb > 50.0:      # at and above the switch the engine is at high load whatever the pedal says
            row = [min(a, b) for a, b in zip(row, rows[-1])]
        rows.append([round(v, digits) for v in row])
    text = "\n".join("         " + " ".join(f"{v:.{max(1, digits)}f}" for v in row) for row in rows)
    return replace_scalar(xml_txt, table, "\n " + text.lstrip() + "\n")


def replace_scalar(xml_txt: str, name: str, new_val: str) -> str:
    pat = re.compile(rf'(<constant[^>]*\bname="{re.escape(name)}"[^>]*>)(.*?)(</constant>)', re.S)
    res, n = pat.subn(rf'\g<1>{new_val}\g<3>', xml_txt, count=1)
    if n == 0:
        print(f"[AVISO] Constante '{name}' nao encontrada no .msq base.")
    return res


def _sanitize_ve_table(xml_txt: str) -> str:
    """
    Remove isolated low-RPM VE spikes (<= 2500 RPM) and top-row WOT lean cliffs
    (r15 < 0.85 * r14) deterministically BEFORE any Stage B load-axis resample.
    Leaves xml_txt byte-identical when no cell violates the criteria.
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

    # Step 1: isolated low-RPM spikes (e.g. 222/226 @ 1100 RPM)
    for r in range(16):
        for c in range(1, 15):
            if rpms[c] <= 2500.0:
                nbr_avg = 0.5 * (ve[r][c - 1] + ve[r][c + 1])
                if ve[r][c] > 205.0 and ve[r][c] > nbr_avg + 25.0:
                    ve[r][c] = float(max(15, min(245, int(round(nbr_avg)))))
                    changed = True

    # Step 2: top-row WOT lean cliff repair (row 15 vs row 14)
    for c in range(16):
        if rpms[c] <= 7000.0 and ve[14][c] >= 120.0 and ve[15][c] < 0.85 * ve[14][c]:
            ve[15][c] = float(int(round(max(ve[15][c], ve[14][c]))))
            changed = True

    if not changed:
        return xml_txt

    rows_out = [
        "         " + " ".join(f"{int(round(v))}.0" for v in row) + " "
        for row in ve
    ]
    formatted = "\n" + "\n".join(rows_out) + "\n      "
    return replace_scalar(xml_txt, "veTable", formatted)


def apply_common_v3(xml_txt: str, stage_b: bool = False) -> str:
    # Update firmwareInfo header to match M52 v3 2025.01.7 (0 TunerStudio mismatch warnings)
    pat_ver = re.compile(r'(<versionInfo\b[^>]*\bfirmwareInfo=")([^"]*)(")', re.S)
    xml_txt, n_ver = pat_ver.subn(r'\g<1>Speeduino+2025.01.7+M52v3\g<3>', xml_txt, count=1)
    if n_ver == 0:
        raise ValueError("Tag <versionInfo ... firmwareInfo=...> nao encontrada no .msq.")

    # Catalyst-Safe Rev Limiter (6650 Soft / 6800 Hard Fuel Cut / 120 Hyst)
    xml_txt = replace_scalar(xml_txt, "hardCutType", '"Full"')
    xml_txt = replace_scalar(xml_txt, "engineProtectType", '"Fuel Only"')
    xml_txt = replace_scalar(xml_txt, "hardRevMode", '"Fixed"')
    xml_txt = replace_scalar(xml_txt, "SoftLimitMode", '"Relative "')
    xml_txt = replace_scalar(xml_txt, "SoftRevLim", "6600.0")
    xml_txt = replace_scalar(xml_txt, "SoftLimRetard", "6.0")
    xml_txt = replace_scalar(xml_txt, "SoftLimMax", "1.0")
    xml_txt = replace_scalar(xml_txt, "hardRevLim", "6800.0")

    # DFCO, TPS, External Baro, CTPS (UART0 RX0 guard) & DTR Reset Control
    xml_txt = replace_scalar(xml_txt, "dfcoMinCLT", "55.0")
    xml_txt = replace_scalar(xml_txt, "useExtBaro", '"Yes"')
    xml_txt = replace_scalar(xml_txt, "CTPSEnabled", '"Off"')
    xml_txt = replace_scalar(xml_txt, "ADCFILTER_TPS", "8.0")
    # "Serial Command" holds the control pin HIGH from boot, which blocks the DTR reset when D43 is wired to RESET and is harmless when
    # it is not. "Prevent When Running" drives that pin LOW at boot: with the wire fitted the board would reset forever.
    xml_txt = replace_scalar(xml_txt, "resetControl", '"Serial Command"')

    # Standby Fan hardening (DO NOT alter fanEnable without physical KOEO verification of pinFan=47)
    xml_txt = replace_scalar(xml_txt, "fanSP", "93.0")
    xml_txt = replace_scalar(xml_txt, "fanHyster", "4.0")
    xml_txt = replace_scalar(xml_txt, "fanWhenOff", '"No"')
    xml_txt = replace_scalar(xml_txt, "fanWhenCranking", '"No"')

    # Closed-Loop EGO refinements (egoCount multiple of INI scale 4.0; bounded authority)
    xml_txt = replace_scalar(xml_txt, "egoCount", "8.0")
    xml_txt = replace_scalar(xml_txt, "egoRPM", "1000.0")
    xml_txt = replace_scalar(xml_txt, "egoTPSMax", "70.0")
    xml_txt = replace_scalar(xml_txt, "egoLimit", "10.0")
    xml_txt = replace_scalar(xml_txt, "ego_min_afr", "10.2")
    xml_txt = replace_scalar(xml_txt, "ego_min_lambda", "0.6938776")
    xml_txt = replace_scalar(xml_txt, "ego_max_afr", "16.5")
    xml_txt = replace_scalar(xml_txt, "ego_max_lambda", "1.122449")

    # Sanitize VE spikes & top-row WOT cliff BEFORE any Stage B load-axis resample
    xml_txt = _sanitize_ve_table(xml_txt)

    # A tune already in hybrid load has VE rows that only make sense with its own switch curve: it cannot become Stage A, nor Stage B again.
    hybrid = "Enabled" in _extract_constant(xml_txt, "m52ItbLoadEnable")
    p15_block = PAGE15_M52_STAGE_A
    if stage_b:
        stage_a_switch = _extract_constant(p15_block, "itbSwitchTps")
        curve = switch_tps(_numbers(p15_block, "nlTpsRawBins"), _numbers(p15_block, "nlTpsOutVals"))
        p15_block = p15_block.replace(
            '<constant name="m52NlTpsEnable">"Disabled"</constant>',
            '<constant name="m52NlTpsEnable">"Enabled"</constant>'
        ).replace(
            '<constant name="m52ItbLoadEnable">"Disabled"</constant>',
            '<constant name="m52ItbLoadEnable">"Enabled"</constant>'
        ).replace(stage_a_switch, "\n " + "\n".join(f"{v:.1f}" for v in curve) + "\n")
        if hybrid and _numbers(xml_txt, "itbSwitchTps") != curve:
            raise ValueError("O tune ja esta em carga ITB com outra curva de virada. Gere o Stage B a partir de um Stage A em kPa.")
    elif hybrid:
        raise ValueError("O tune esta em carga ITB (%Load). Carregue primeiro um Stage A em kPa.")

    # Idempotent Page 15 replacement: supports virgin 2025.01.6 (Unused15_106_255) and existing M52 v3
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
                "Ancora Page 15 (Unused15_106_255 ou m52NlTpsEnable..Unused15_200_255) "
                "nao encontrada no .msq."
            )

    if stage_b and not hybrid:
        bins = "\n " + "\n".join(f"{x:.1f}" for x in ITB_LOAD_BINS_FLOAT) + "\n"
        xml_txt = _resample_table_to_itb_load(xml_txt, "veTable", "fuelLoadBins", "rpmBins", 0, False)
        for table, digits in (("afrTable", 1), ("lambdaTable", 4)):     # both views of the same ECU bytes: they must agree
            xml_txt = _resample_table_to_itb_load(xml_txt, table, "loadBinsAFR", "rpmBinsAFR", digits, True)
        xml_txt = replace_scalar(xml_txt, "fuelLoadBins", bins)
        xml_txt = replace_scalar(xml_txt, "loadBinsAFR", bins)
    if stage_b:
        # The pedal curve stretches small openings by up to 4x and every TPS threshold sees the stretched value:
        # one ADC count at rest reads 2 %, so closed-throttle limits and the acceleration trigger must sit above that.
        for name, value in (("dfcoTPSThresh", "2.5"), ("idleAdvTPS", "2.5"), ("taeMinChange", "2.0"), ("taeThresh", "65.0")):
            xml_txt = replace_scalar(xml_txt, name, value)
        # The high load loop inhibit looks at the load value, which now reads 50 where MAP is 83 kPa: keep the loop open there as in Stage A.
        xml_txt = replace_scalar(xml_txt, "egoMAPMax", "78.0")
        # Hybrid load follows MAP/Baro and pedal, so only air density is left to correct: Baro / 92 in every row.
        xml_txt = replace_scalar(xml_txt, "baroFuelValues", "\n 87.0\n92.0\n98.0\n103.0\n109.0\n114.0\n120.0\n125.0\n")
        if not hybrid:
            if "TPS" in _extract_constant(xml_txt, "spark2Algorithm"):       # same timing at the same foot position
                raw_bins, out_vals = _numbers(xml_txt, "nlTpsRawBins"), _numbers(xml_txt, "nlTpsOutVals")
                pedal = [round(_interp1d_vals(v, raw_bins, out_vals) * 2.0) / 2.0 for v in _numbers(xml_txt, "mapBins2")]
                xml_txt = replace_scalar(xml_txt, "mapBins2", "\n " + "\n".join(f"{v:.1f}" for v in pedal) + "\n")
            rates = [min(2550.0, round(v * 0.21) * 10.0) for v in _numbers(xml_txt, "taeBins")]    # same enrichment for the same foot speed
            xml_txt = replace_scalar(xml_txt, "taeBins", "\n " + "\n".join(f"{v:.1f}" for v in rates) + "\n")

    # Remove obsolete 2025.01.6 unallocated padding constant if present so 2025.01.7 loads with 0 warnings
    xml_txt = re.sub(r'[ \t]*<constant[^>]*\bname="UNALLOCATED_TOP_11"[^>]*>.*?</constant>\r?\n?', "", xml_txt, flags=re.S)

    # Post-generation self-check: well-formed XML & zero obsolete constants remaining
    ET.fromstring(xml_txt.encode("latin-1", errors="ignore"))
    if re.search(r'\bname="UNALLOCATED_TOP_11"', xml_txt) or re.search(r'\bname="Unused15_106_255"', xml_txt):
        raise ValueError("Constante obsoleta (UNALLOCATED_TOP_11 ou Unused15_106_255) ainda presente apos patch.")
    return xml_txt


def main():
    if len(sys.argv) < 2:
        print("Uso: python3 scripts/patch_current_tune_msq.py /caminho/para/CurrentTune.msq [pasta_saida]")
        sys.exit(1)
    in_path = Path(sys.argv[1]).resolve()
    out_dir = Path(sys.argv[2]).resolve() if len(sys.argv) >= 3 else in_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    raw = in_path.read_text(encoding="latin-1")
    stage_a = apply_common_v3(raw, stage_b=False)
    stage_b = apply_common_v3(raw, stage_b=True)

    out_a = out_dir / "M52_StageA_ReadyToRun.msq"
    out_b = out_dir / "M52_StageB_ITB_Blended.msq"
    out_a.write_text(stage_a, encoding="latin-1")
    out_b.write_text(stage_b, encoding="latin-1")
    print(f"[OK] Gerado Stage A (Drop-In seguro c/ catalisador): {out_a}")
    print(f"[OK] Gerado Stage B (Modo ITB + NL-TPS + Baro):     {out_b}")


if __name__ == "__main__":
    main()
