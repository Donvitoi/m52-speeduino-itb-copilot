#!/usr/bin/env python3
"""
Hard Gate 2 — Validador Cruzado structs C++ <-> speeduino_m52_adv.ini <-> Co-Pilot Python.

Verifica offset por offset, tamanho e tipo de dado entre:
  1. firmware/m52_advanced.h (struct m52_adv_config_t)
  2. speeduino-m52-adv/speeduino/globals.h (struct config15, offsets 106..255)
  3. dist/speeduino_m52_adv.ini e speeduino-m52-adv/reference/speeduino_m52_adv.ini (Page 15 + OutputChannels)
  4. speeduino-m52-adv/speeduino/logger.h e logger.cpp (LOG_ENTRY_SIZE == 134 + canais 130..133)
  5. copilot/m52_multitable_optimizer.py (M52Page15Config.to_bytes / from_bytes)
  6. tunerstudio/m52_advanced_ini_snippet.ini (toda linha não-comentário presente verbatim no .ini distribuído)
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent.parent
LEGACY_COPILOT = ROOT / "archive" / "legacy_web_copilot"
for p in (ROOT, LEGACY_COPILOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

M52_H = ROOT / "firmware" / "m52_advanced.h"
GLOBALS_H = ROOT / "speeduino-m52-adv" / "speeduino" / "globals.h"
LOGGER_H = ROOT / "speeduino-m52-adv" / "speeduino" / "logger.h"
LOGGER_CPP = ROOT / "speeduino-m52-adv" / "speeduino" / "logger.cpp"
DIST_INI = ROOT / "dist" / "speeduino_m52_adv.ini"
REF_INI = ROOT / "speeduino-m52-adv" / "reference" / "speeduino_m52_adv.ini"
SNIPPET_INI = ROOT / "tunerstudio" / "m52_advanced_ini_snippet.ini"

# Mapeamento canônico entre nome do campo na struct C++ e nome no .ini (quando diferem)
CPP_TO_INI_NAME = {
    "revSoftFine10Rpm": "m52SoftLimFineRpm",
    "revHardHyst10Rpm": "m52RevLimHystRpm",
}

C_TYPE_TO_INI = {
    "uint8_t": ("U08", 1),
    "byte": ("U08", 1),
    "int8_t": ("S08", 1),
    "uint16_t": ("U16", 2),
    "int16_t": ("S16", 2),
}


@dataclass
class CField:
    name: str
    c_type: str
    ini_type: str
    elem_size: int
    count: int
    offset: int

    @property
    def total_bytes(self) -> int:
        return self.elem_size * self.count


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def parse_c_fields(block: str, start_offset: int) -> List[CField]:
    fields: List[CField] = []
    off = start_offset
    pat = re.compile(r"^\s*(uint8_t|int8_t|uint16_t|int16_t|byte)\s+(\w+)(?:\s*\[\s*(\d+)\s*\])?\s*;")
    for line in strip_comments(block).splitlines():
        m = pat.match(line)
        if not m:
            continue
        ctype, name, arr = m.group(1), m.group(2), m.group(3)
        ini_type, elem_sz = C_TYPE_TO_INI[ctype]
        count = int(arr) if arr else 1
        fields.append(CField(name=name, c_type=ctype, ini_type=ini_type, elem_size=elem_sz, count=count, offset=off))
        off += elem_sz * count
    return fields


def extract_m52_struct() -> List[CField]:
    txt = M52_H.read_text(encoding="utf-8")
    m = re.search(r"struct\s+m52_adv_config_t\s*\{(.*?)\};", txt, flags=re.S)
    if not m:
        raise RuntimeError("struct m52_adv_config_t não encontrada em firmware/m52_advanced.h")
    return parse_c_fields(m.group(1), start_offset=106)


def extract_globals_m52_block() -> List[CField]:
    txt = GLOBALS_H.read_text(encoding="utf-8")
    m = re.search(r"// === M52_ADV_FORK.*?===(.*?)// === END M52_ADV_FORK ===", txt, flags=re.S)
    if not m:
        raise RuntimeError("Bloco M52_ADV_FORK não encontrado em speeduino-m52-adv/speeduino/globals.h")
    return parse_c_fields(m.group(1), start_offset=106)


def parse_ini_page15(ini_path: Path) -> Tuple[Dict[str, dict], List[Tuple[str, int, str]]]:
    txt = ini_path.read_text(encoding="utf-8", errors="ignore")
    in_constants = False
    cur_page = None
    entries: Dict[str, dict] = {}
    bitfields_106: List[Tuple[str, int, str]] = []

    line_pat = re.compile(
        r"^\s*(\w+)\s*=\s*(scalar|array|bits)\s*,\s*(U08|S08|U16|S16|U32|S32)\s*,\s*(\d+)\s*,\s*(.*)$"
    )
    for raw in txt.splitlines():
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_constants = line.lower() == "[constants]"
            cur_page = None
            continue
        if not in_constants:
            continue
        pm = re.match(r"^page\s*=\s*(\d+)\b", line)
        if pm:
            cur_page = int(pm.group(1))
            continue
        if cur_page != 15:
            continue
        lm = line_pat.match(line)
        if not lm:
            continue
        name, kind, dtype, off_s, rest = lm.groups()
        off = int(off_s)
        if off < 106:
            continue
        if kind == "bits":
            bm = re.search(r"\[(\d+):(\d+)\]", rest)
            bit_spec = f"{bm.group(1)}:{bm.group(2)}" if bm else "?"
            bitfields_106.append((name, off, bit_spec))
            entries[name] = {"kind": kind, "dtype": dtype, "offset": off, "count": 1, "bits": bit_spec}
        elif kind == "array":
            am = re.search(r"\[\s*(\d+)\s*\]", rest)
            cnt = int(am.group(1)) if am else -1
            entries[name] = {"kind": kind, "dtype": dtype, "offset": off, "count": cnt}
        else:
            entries[name] = {"kind": kind, "dtype": dtype, "offset": off, "count": 1}
    return entries, bitfields_106


def validate_output_channels(ini_path: Path, errors: List[str]) -> None:
    ini_txt = ini_path.read_text(encoding="utf-8", errors="ignore")
    m_och = re.search(r"^\s*ochBlockSize\s*=\s*(\d+)", ini_txt, flags=re.M)
    if not m_och or int(m_och.group(1)) != 134:
        errors.append(f".ini ochBlockSize esperado 134, encontrado: {m_och.group(1) if m_och else 'AUSENTE'}")

    lh_txt = LOGGER_H.read_text(encoding="utf-8")
    if not re.search(r"#define\s+LOG_ENTRY_SIZE\s+134\b", lh_txt):
        errors.append("logger.h não define LOG_ENTRY_SIZE 134 sob M52_ADV_FORK")

    lcpp_txt = LOGGER_CPP.read_text(encoding="utf-8")
    for ch in (130, 131, 132, 133):
        if f"case {ch}:" not in lcpp_txt:
            errors.append(f"logger.cpp não possui case {ch}: para telemetria M52")

    expected_channels = [
        ("m52ItbLoad", "U08", 130),
        ("m52ChargeTemp", "U08", 131),
        ("m52XTauCorrPct", "S08", 132),
        ("m52StatusFlags", "U08", 133),
    ]
    for name, dtype, off in expected_channels:
        pat = re.compile(rf"^\s*{name}\s*=\s*scalar\s*,\s*{dtype}\s*,\s*{off}\b", flags=re.M)
        if not pat.search(ini_txt):
            errors.append(f".ini [OutputChannels] sem entrada exata: {name} = scalar, {dtype}, {off}")


def _norm_ws(line: str) -> str:
    """Colapsa sequências de espaços/tabs em um espaço e remove as bordas."""
    return " ".join(line.split())


def validate_snippet_subset(errors: List[str]) -> int:
    """W9-T7: toda linha não-comentário do snippet TunerStudio deve existir verbatim
    (espaços normalizados, linha inteira) em dist/speeduino_m52_adv.ini, pelo menos tantas vezes
    quantas o snippet a utiliza (linhas genéricas de curva se repetem). Retorna o nº de linhas verificadas."""
    if not SNIPPET_INI.is_file():
        errors.append(f"Snippet TunerStudio ausente: {SNIPPET_INI}")
        return 0
    ini_count: Dict[str, int] = {}
    for raw in DIST_INI.read_text(encoding="utf-8").splitlines():
        key = _norm_ws(raw)
        ini_count[key] = ini_count.get(key, 0) + 1
    seen: Dict[str, int] = {}
    checked = 0
    for lineno, raw in enumerate(SNIPPET_INI.read_text(encoding="utf-8").splitlines(), 1):
        line = _norm_ws(raw)
        if not line or line.startswith(";"):
            continue
        checked += 1
        seen[line] = seen.get(line, 0) + 1
        have = ini_count.get(line, 0)
        if have == 0:
            errors.append(f"Snippet L{lineno} ausente (verbatim) em dist/speeduino_m52_adv.ini: {line}")
        elif have < seen[line]:
            errors.append(
                f"Snippet L{lineno}: linha usada {seen[line]}x no snippet mas só {have}x em dist/speeduino_m52_adv.ini: {line}"
            )
    if checked == 0:
        errors.append("Snippet TunerStudio sem nenhuma linha não-comentário (verificação vazia)")
    return checked


def validate_python_page15(cpp_fields: List[CField], errors: List[str]) -> None:
    from copilot.m52_multitable_optimizer import M52Page15Config

    base = M52Page15Config()
    raw = base.to_bytes()
    if len(raw) != 94:
        errors.append(f"M52Page15Config.to_bytes() retornou {len(raw)} B (esperado 94 B)")
        return
    if M52Page15Config.from_bytes(raw) != base:
        errors.append("M52Page15Config roundtrip falhou")
    if not M52Page15Config.from_bytes(bytes([0x00] * 94)).is_erased_or_uninitialized():
        errors.append("M52Page15Config não detectou EEPROM 0x00 como apagada")
    if not M52Page15Config.from_bytes(bytes([0xFF] * 94)).is_erased_or_uninitialized():
        errors.append("M52Page15Config não detectou EEPROM 0xFF como apagada")

    # Mapa explícito de cada campo C++ -> posição relativa [0..93] no buffer Python
    py_probes: List[Tuple[str, int, int, callable]] = [
        ("m52AdvFlags", 0, 1, lambda c: setattr(c, "m52_adv_flags", (c.m52_adv_flags ^ 0x01) & 0xFF)),
        ("nlTpsRawBins", 1, 8, lambda c: c.nl_tps_raw_bins_pct.__setitem__(0, c.nl_tps_raw_bins_pct[0] + 0.5)),
        ("nlTpsOutVals", 9, 8, lambda c: c.nl_tps_out_vals_pct.__setitem__(0, c.nl_tps_out_vals_pct[0] + 0.5)),
        ("itbRpmBins", 17, 6, lambda c: c.itb_rpm_bins.__setitem__(0, c.itb_rpm_bins[0] + 100)),
        ("itbSwitchTps", 23, 6, lambda c: c.itb_switch_tps_pct.__setitem__(0, c.itb_switch_tps_pct[0] + 1.0)),
        ("itbSwitchLoad", 29, 6, lambda c: c.itb_switch_load_pct.__setitem__(0, c.itb_switch_load_pct[0] + 1)),
        ("itbBaroSwitchPct", 35, 1, lambda c: setattr(c, "itb_baro_switch_pct", c.itb_baro_switch_pct - 1)),
        ("itbBlendBand", 36, 1, lambda c: setattr(c, "itb_blend_band_pct", c.itb_blend_band_pct + 0.5)),
        ("ctRpmBins", 37, 6, lambda c: c.ct_rpm_bins.__setitem__(0, c.ct_rpm_bins[0] + 100)),
        ("ctCltWeightLow", 43, 6, lambda c: c.ct_clt_weight_low.__setitem__(0, c.ct_clt_weight_low[0] + 1)),
        ("ctCltWeightHigh", 49, 6, lambda c: c.ct_clt_weight_high.__setitem__(0, c.ct_clt_weight_high[0] + 1)),
        ("xtauCltBins", 55, 4, lambda c: c.xtau_clt_bins_c.__setitem__(0, c.xtau_clt_bins_c[0] + 1)),
        ("xtauPuddleFrac", 59, 4, lambda c: c.xtau_puddle_frac.__setitem__(0, c.xtau_puddle_frac[0] + 1)),
        ("xtauEvapTime", 63, 4, lambda c: c.xtau_evap_ms.__setitem__(0, c.xtau_evap_ms[0] + 10)),
        ("xtauRpmBins", 67, 4, lambda c: c.xtau_rpm_bins.__setitem__(0, c.xtau_rpm_bins[0] + 100)),
        ("xtauRpmMult", 71, 4, lambda c: c.xtau_rpm_mult.__setitem__(0, c.xtau_rpm_mult[0] + 1)),
        ("xtauMaxAddPct", 75, 1, lambda c: setattr(c, "xtau_max_add_pct", c.xtau_max_add_pct - 1)),
        ("xtauMaxCutPct", 76, 1, lambda c: setattr(c, "xtau_max_cut_pct", c.xtau_max_cut_pct - 1)),
        ("egoDelayRpmBins", 77, 6, lambda c: c.ego_delay_rpm_bins.__setitem__(0, c.ego_delay_rpm_bins[0] + 100)),
        ("egoDelayMs", 83, 6, lambda c: c.ego_delay_ms.__setitem__(0, c.ego_delay_ms[0] + 10)),
        ("tpsFailMinAdc", 89, 1, lambda c: setattr(c, "tps_fail_min_adc", c.tps_fail_min_adc + 1)),
        ("tpsFailMaxAdc", 90, 1, lambda c: setattr(c, "tps_fail_max_adc", c.tps_fail_max_adc - 1)),
        ("tpsFailFallbackPct", 91, 1, lambda c: setattr(c, "tps_fail_fallback_pct", 10.0)),
        ("revSoftFine10Rpm", 92, 1, lambda c: setattr(c, "rev_soft_fine_rpm", c.rev_soft_fine_rpm + 10)),
        ("revHardHyst10Rpm", 93, 1, lambda c: setattr(c, "rev_hard_hyst_rpm", c.rev_hard_hyst_rpm + 10)),
    ]

    cpp_by_name = {f.name: f for f in cpp_fields}
    for cname, expected_rel, expected_len, mutator in py_probes:
        cf = cpp_by_name.get(cname)
        if cf is None:
            errors.append(f"Campo C++ {cname} ausente no probe Python")
            continue
        if cf.offset - 106 != expected_rel or cf.total_bytes != expected_len:
            errors.append(
                f"Offset/tamanho divergente em {cname}: C++ rel={cf.offset - 106} len={cf.total_bytes} vs probe rel={expected_rel} len={expected_len}"
            )
            continue
        c = M52Page15Config.from_bytes(raw)
        mutator(c)
        mut_raw = c.to_bytes()
        changed = [i for i in range(94) if mut_raw[i] != raw[i]]
        if changed != [expected_rel]:
            errors.append(
                f"M52Page15Config mutação de '{cname}' alterou bytes {changed}, esperado [{expected_rel}] (offset Page15={106 + expected_rel})"
            )


def validate_ini_protocol_and_veal(errors: List[str]) -> None:
    """Checks R33 blockingFactor/tableBlockingFactor parity vs comms.h, ini:836 commas, ADCFILTER /256, and VEAL mask."""
    import json
    ini_txt = DIST_INI.read_text(encoding="utf-8", errors="ignore")
    comms_h = (ROOT / "speeduino-m52-adv" / "speeduino" / "comms.h").read_text(encoding="utf-8")
    m_bf_h = re.search(r"#elif defined\(CORE_AVR\).*?#define\s+BLOCKING_FACTOR\s+(\d+).*?#define\s+TABLE_BLOCKING_FACTOR\s+(\d+)", comms_h, re.S)
    if not m_bf_h:
        errors.append("comms.h sem BLOCKING_FACTOR / TABLE_BLOCKING_FACTOR para CORE_AVR")
    else:
        avr_bf, avr_tbf = int(m_bf_h.group(1)), int(m_bf_h.group(2))
        m_bf_ini = re.search(r"#if\s+mcu_teensy.*?#else\s+blockingFactor\s*=\s*(\d+)", ini_txt, re.S)
        m_tbf_ini = re.search(r"#if\s+mcu_teensy.*?#else\s+tableBlockingFactor\s*=\s*(\d+)", ini_txt, re.S)
        if not m_bf_ini or int(m_bf_ini.group(1)) != avr_bf:
            errors.append(f"INI AVR blockingFactor != comms.h ({avr_bf})")
        if not m_tbf_ini or int(m_tbf_ini.group(1)) != avr_tbf:
            errors.append(f"INI AVR tableBlockingFactor != comms.h ({avr_tbf})")
    if '"Generic (Fixed List)".' in ini_txt or '"Generic (ini File)".' in ini_txt:
        errors.append("dist/speeduino_m52_adv.ini:836 ainda contem pontos no lugar de virgulas em secondarySerialProtocol")
    if re.search(r"^\s*ADCFILTER_TPS\s*=\s*scalar\s*,\s*U08\s*,\s*64\s*,\s*\"%\"", ini_txt, re.M):
        errors.append("dist/speeduino_m52_adv.ini: ADCFILTER_TPS ainda com unidade '%' (esperado '/256')")
    if "0.0698" in ini_txt:
        errors.append("dist/speeduino_m52_adv.ini ainda contem fator 0.0698 (esperado 0.06894757)")
    # Verify VEAL statusFlags mask matches m52_advanced.h bits (TPS_FAULT=2 | XTAU_ACTIVE=4 | REV_HARD_LATCH=32 | BARO_FAULT=128 == 166)
    m52_h = M52_H.read_text(encoding="utf-8")
    for macro, bit in (("M52_STAT_TPS_FAULT", 1), ("M52_STAT_XTAU_ACTIVE", 2), ("M52_STAT_REV_HARD_LATCH", 5), ("M52_STAT_BARO_FAULT", 7)):
        if f"#define {macro}" not in m52_h or f"(1U << {bit})" not in m52_h:
            errors.append(f"m52_advanced.h diverge do bit esperado para {macro}")
    veal_doc = json.loads((ROOT / "dist" / "veal_m52_preset.json").read_text(encoding="utf-8"))
    cfilt = veal_doc.get("ve_analyze_live_advanced", {}).get("custom_filter", "")
    if "(m52StatusFlags & 166) > 0" not in cfilt:
        errors.append("dist/veal_m52_preset.json sem mascara canonica FW v3.1 '(m52StatusFlags & 166) > 0'")


def main() -> int:
    print("=== [GATE 2] STRUCTS C++ <-> TUNERSTUDIO INI <-> CO-PILOT ABI VALIDATOR ===")
    errors: List[str] = []

    if DIST_INI.read_bytes() != REF_INI.read_bytes():
        errors.append("Drift detectado entre dist/speeduino_m52_adv.ini e speeduino-m52-adv/reference/speeduino_m52_adv.ini")

    validate_ini_protocol_and_veal(errors)

    m52_fields = extract_m52_struct()
    globals_fields = extract_globals_m52_block()

    m52_size = sum(f.total_bytes for f in m52_fields)
    if m52_size != 94:
        errors.append(f"sizeof(struct m52_adv_config_t) calculado = {m52_size} B (esperado 94 B)")

    globals_m52 = [f for f in globals_fields if f.name != "Unused15_200_255"]
    if [(f.name, f.ini_type, f.count, f.offset) for f in m52_fields] != [
        (f.name, f.ini_type, f.count, f.offset) for f in globals_m52
    ]:
        errors.append("Divergência entre struct m52_adv_config_t (m52_advanced.h) e bloco M52 em struct config15 (globals.h)")

    unused = [f for f in globals_fields if f.name == "Unused15_200_255"]
    if not unused or unused[0].offset != 200 or unused[0].total_bytes != 56:
        errors.append(f"Unused15_200_255 inválido em globals.h: {unused}")

    ini_entries, bitfields_106 = parse_ini_page15(DIST_INI)

    # Validar bitfields no offset 106 (bits 0..7)
    bits_seen = sorted(b for _, off, b in bitfields_106 if off == 106)
    expected_bits = [f"{i}:{i}" for i in range(8)]
    if bits_seen != expected_bits:
        errors.append(f"Offset 106 bitfields .ini inválidos: encontrados {bits_seen}, esperados {expected_bits}")

    # Validar cada campo C++ >= 107 contra o .ini
    covered = set([106]) if bits_seen == expected_bits else set()
    for f in globals_fields:
        if f.name == "m52AdvFlags":
            continue
        ini_name = CPP_TO_INI_NAME.get(f.name, f.name)
        entry = ini_entries.get(ini_name)
        if not entry:
            errors.append(f"Campo '{f.name}' (INI '{ini_name}') ausente em [Constants] page = 15 do .ini")
            continue
        expected_kind = "array" if f.count > 1 else "scalar"
        if entry["kind"] != expected_kind:
            errors.append(f"{ini_name}: kind .ini={entry['kind']} != esperado {expected_kind}")
        if entry["dtype"] != f.ini_type:
            errors.append(f"{ini_name}: tipo .ini={entry['dtype']} != C++ {f.ini_type}")
        if entry["offset"] != f.offset:
            errors.append(f"{ini_name}: offset .ini={entry['offset']} != C++ {f.offset}")
        if entry["count"] != f.count:
            errors.append(f"{ini_name}: count .ini={entry['count']} != C++ {f.count}")
        for byte_pos in range(f.offset, f.offset + f.total_bytes):
            if byte_pos in covered:
                errors.append(f"Sobreposição de byte detectada no offset {byte_pos} ({ini_name})")
            covered.add(byte_pos)

    missing_bytes = sorted(set(range(106, 256)) - covered)
    if missing_bytes:
        errors.append(f"Lacunas na Page 15 (offsets 106..255): {missing_bytes}")

    validate_output_channels(DIST_INI, errors)
    snippet_lines = validate_snippet_subset(errors)
    validate_python_page15(m52_fields, errors)

    # Check 7 (Wave C3): MSQ/MSQPART/VEAL safety & patch_current_tune_msq.py round-trip (R01..R18)
    from scripts.validate_msq_tunes import validate_all_dist

    msq_ok, msq_results = validate_all_dist(ROOT)
    for mres in msq_results:
        for w in mres.warnings:
            print(f"[WARN] {mres.path}: {w}")
        for e in mres.errors:
            errors.append(f"MSQ {mres.path}: {e}")

    if errors:
        for e in errors:
            print(f"[FAIL] {e}")
        return 1

    print(
        f"[OK] C++ m52_adv_config_t ({len(m52_fields)} campos, {m52_size} B) == globals.h config15 == speeduino_m52_adv.ini (offsets 106..255 sem lacunas/sobreposições)"
    )
    print("[OK] LiveData LOG_ENTRY_SIZE=134 == ochBlockSize=134 == logger.cpp cases 130..133 == .ini OutputChannels")
    print(f"[OK] Snippet TunerStudio: {snippet_lines} linhas não-comentário presentes verbatim em dist/speeduino_m52_adv.ini")
    print("[OK] Python M52Page15Config validado campo por campo contra offsets C++ e .ini")
    print(f"[OK] MSQ/MSQPART/VEAL + round-trip patcher (R01..R18): {len(msq_results)}/{len(msq_results)} alvos aprovados (ok={msq_ok})")
    print("[PASS] Hard Gate 2 aprovado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
