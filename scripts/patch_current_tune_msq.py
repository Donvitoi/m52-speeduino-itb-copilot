#!/usr/bin/env python3
"""
patch_current_tune_msq.py
Aplica TODAS as configuracoes propostas do projeto M52B28 ITB (v3 - Escape com Catalisador)
diretamente sobre o CurrentTune.msq real do carro, sem alterar nenhuma outra calibracao,
gerando dois arquivos prontos para carregar no TunerStudio:

  1) M52_StageA_ReadyToRun.msq
     - Seguro para dar partida imediata na tabela VE atual!
     - Corte de giro seguro p/ catalisador: Fuel Only, Soft 6650 RPM (6600+50), Hard 6800 RPM, Histerese 120 RPM
     - ADCFILTER_TPS = 8%, egoCount = 6
     - Todas as curvas da Page 15 preenchidas; Failsafe + Charge Temp + EGO Delay + Rev Hyst ATIVOS
     - useExtBaro mantido como no original ate validacao rapida de 10s do gauge Barometer (~92 kPa)

  2) M52_StageB_ITB_Blended.msq
     - Tudo da Stage A + Non-Linear TPS + Modo ITB Blended ATIVOS + useExtBaro = "Yes"
     - Eixo Y da veTable e afrTable reescalonado para 15..100 %Load pronto para Co-Piloto / VEAL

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
 4.0
6.0
9.0
14.0
20.0
27.0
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

ITB_LOAD_BINS_FLOAT = [
    16.0, 20.0, 26.0, 30.0, 36.0, 40.0, 46.0, 50.0,
    56.0, 62.0, 68.0, 74.0, 82.0, 88.0, 94.0, 100.0,
]

ITB_LOAD_BINS_16 = "\n".join(
    [f" {x:.1f}" if i == 0 else f"{x:.1f}" for i, x in enumerate(ITB_LOAD_BINS_FLOAT)]
)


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


def _resample_table_to_itb_load(
    xml_txt: str,
    table_name: str,
    src_load_name: str,
    dst_loads: list[float],
    safety_mult_high: float = 1.0,
    min_val: float = 1.0,
    max_val: float = 255.0,
    digits: int = 0,
) -> str:
    """
    Resample a 16x16 Speeduino table from Stage A MAP (kPa) bins onto Stage B ITB %Load bins.
    Mapping matches Sao Paulo Baro (~91 kPa, 90% switchpoint = 82 kPa @ 50 %Load) and maps
    50..100 %Load smoothly across 82..96 kPa so Stage B starts/idles/drives cleanly out of the box.
    """
    raw_tbl = _extract_constant(xml_txt, table_name)
    raw_src = _extract_constant(xml_txt, src_load_name)
    if not raw_tbl or not raw_src:
        return xml_txt
    vals = [float(x) for x in raw_tbl.split() if x]
    src_loads = [float(x) for x in raw_src.split() if x]
    if len(vals) != 256 or len(src_loads) != 16:
        return xml_txt

    rows_out = []
    for lb in dst_loads:
        if lb <= 50.0:
            map_eq = lb * (82.0 / 50.0)
        else:
            map_eq = 82.0 + ((lb - 50.0) / 50.0) * 14.0
        row_vals = []
        for col in range(16):
            col_series = [vals[r * 16 + col] for r in range(16)]
            v = _interp1d_vals(map_eq, src_loads, col_series)
            if lb >= 62.0:
                v *= safety_mult_high
            v = max(min_val, min(max_val, v))
            if digits == 0:
                row_vals.append(f"{int(round(v))}.0")
            else:
                row_vals.append(f"{v:.{digits}f}")
        rows_out.append("         " + " ".join(row_vals))

    formatted = "\n " + "\n".join(rows_out).lstrip() + "\n"
    return replace_scalar(xml_txt, table_name, formatted)


def replace_scalar(xml_txt: str, name: str, new_val: str) -> str:
    pat = re.compile(rf'(<constant[^>]*\bname="{re.escape(name)}"[^>]*>)(.*?)(</constant>)', re.S)
    res, n = pat.subn(rf'\g<1>{new_val}\g<3>', xml_txt, count=1)
    if n == 0:
        print(f"[AVISO] Constante '{name}' nao encontrada no .msq base.")
    return res


def apply_common_v3(xml_txt: str, stage_b: bool = False) -> str:
    # Catalyst-Safe Rev Limiter (6650 Soft / 6800 Hard Fuel Cut / 120 Hyst)
    xml_txt = replace_scalar(xml_txt, "hardCutType", '"Full"')
    xml_txt = replace_scalar(xml_txt, "engineProtectType", '"Fuel Only"')
    xml_txt = replace_scalar(xml_txt, "SoftRevLim", "6600.0")
    xml_txt = replace_scalar(xml_txt, "SoftLimRetard", "6.0")
    xml_txt = replace_scalar(xml_txt, "SoftLimMax", "1.0")
    xml_txt = replace_scalar(xml_txt, "hardRevLim", "6800.0")

    # Sensor & Closed-Loop EGO refinements
    xml_txt = replace_scalar(xml_txt, "ADCFILTER_TPS", "8.0")
    xml_txt = replace_scalar(xml_txt, "egoCount", "6.0")

    # Replace Unused15_106_255 with full M52 v3 Page 15 block
    p15_block = PAGE15_M52_STAGE_A
    if stage_b:
        p15_block = p15_block.replace(
            '<constant name="m52NlTpsEnable">"Disabled"</constant>',
            '<constant name="m52NlTpsEnable">"Enabled"</constant>'
        ).replace(
            '<constant name="m52ItbLoadEnable">"Disabled"</constant>',
            '<constant name="m52ItbLoadEnable">"Enabled"</constant>'
        )
        # Resample VE & AFR tables onto the Stage B ITB %Load axis BEFORE overwriting bin constants
        xml_txt = _resample_table_to_itb_load(
            xml_txt, "veTable", "fuelLoadBins", ITB_LOAD_BINS_FLOAT,
            safety_mult_high=1.03, min_val=20.0, max_val=250.0, digits=0,
        )
        xml_txt = _resample_table_to_itb_load(
            xml_txt, "afrTable", "loadBinsAFR", ITB_LOAD_BINS_FLOAT,
            safety_mult_high=1.0, min_val=11.0, max_val=15.0, digits=1,
        )
        xml_txt = replace_scalar(xml_txt, "useExtBaro", '"Yes"')
        xml_txt = replace_scalar(xml_txt, "fuelLoadBins", "\n" + ITB_LOAD_BINS_16 + "\n")
        xml_txt = replace_scalar(xml_txt, "loadBinsAFR", "\n" + ITB_LOAD_BINS_16 + "\n")

    pat_unused = re.compile(r'<constant[^>]*\bname="Unused15_106_255"[^>]*>.*?</constant>', re.S)
    xml_txt, n_u = pat_unused.subn(p15_block, xml_txt, count=1)
    if n_u == 0:
        print("[AVISO] Unused15_106_255 nao encontrado na Page 15.")

    # Remove obsolete 2025.01.6 unallocated padding constant if present so 2025.01.7 loads with 0 warnings
    xml_txt = re.sub(r'[ \t]*<constant[^>]*\bname="UNALLOCATED_TOP_11"[^>]*>.*?</constant>\r?\n?', "", xml_txt, flags=re.S)

    # Validate well-formed XML
    ET.fromstring(xml_txt.encode("latin-1", errors="ignore"))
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
