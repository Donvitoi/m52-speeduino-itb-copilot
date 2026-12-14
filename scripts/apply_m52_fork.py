#!/usr/bin/env python3
"""
apply_m52_fork.py (v3)
Aplica automaticamente o fork M52B28 ITB Advanced v3 sobre a Speeduino 202501.7
(alvo: Pazi88 MS41 rev 1.3 + ATmega2560 6+3 Wasted COP / futuro STM32F407 6+6).

Uso:
    python3 scripts/apply_m52_fork.py ./speeduino-m52-adv
"""

import re
import sys
import shutil
from pathlib import Path

ROOT_PKG = Path(__file__).resolve().parent.parent

CONFIG15_STRUCT_REPLACEMENT = """  // === M52_ADV_FORK v3 (offsets 106..199, 94 bytes) ===
  uint8_t m52AdvFlags;
  uint8_t nlTpsRawBins[8];
  uint8_t nlTpsOutVals[8];
  uint8_t itbRpmBins[6];
  uint8_t itbSwitchTps[6];
  uint8_t itbSwitchLoad[6];
  uint8_t itbBaroSwitchPct;
  uint8_t itbBlendBand;
  uint8_t ctRpmBins[6];
  uint8_t ctCltWeightLow[6];
  uint8_t ctCltWeightHigh[6];
  uint8_t xtauCltBins[4];
  uint8_t xtauPuddleFrac[4];
  uint8_t xtauEvapTime[4];
  uint8_t xtauRpmBins[4];
  uint8_t xtauRpmMult[4];
  uint8_t xtauMaxAddPct;
  uint8_t xtauMaxCutPct;
  uint8_t egoDelayRpmBins[6];
  uint8_t egoDelayMs[6];
  uint8_t tpsFailMinAdc;
  uint8_t tpsFailMaxAdc;
  uint8_t tpsFailFallbackPct;
  uint8_t revSoftFine10Rpm;
  uint8_t revHardHyst10Rpm;
  uint8_t Unused15_200_255[56];
  // === END M52_ADV_FORK ==="""

PLATFORMIO_EXTRA = """
; ==============================================================================
; M52B28 Pazi88 MS41 rev 1.3 Custom Environments (Speeduino 202501.7)
; ==============================================================================
[env:m52_pazi88_mega2560]
platform = atmelavr
board = megaatmega2560
framework = arduino
build_unflags = -Os
build_flags = -DUSE_LIBDIVIDE -O2 -fshort-enums -Wall -Wextra -std=c99 -DINJ_CHANNELS=6 -DIGN_CHANNELS=3 -DM52_ADV_FORK=1 -DM52_DISABLE_SERIAL3=1
lib_deps = EEPROM, Time, fp64lib, simplyatomic
monitor_speed = 115200

[env:m52_pazi88_stm32f407_future]
platform = ststm32
board = black_f407ve
framework = arduino
build_flags =
  -O2
  -DM52_ADV_FORK=1
  -DPIO_FRAMEWORK_ARDUINO_ENABLE_CDC
  -DUSBCON
  -DHAL_CAN_MODULE_ENABLED
lib_ldf_mode = deep+
"""


def backup_file(p: Path):
    bak = p.with_suffix(p.suffix + ".orig")
    if not bak.exists():
        shutil.copy2(p, bak)


def patch_board_avr2560(speeduino_dir: Path):
    candidates = [
        speeduino_dir / "speeduino" / "board_avr2560.h",
        speeduino_dir / "speeduino" / "src" / "hal" / "boards" / "board_avr2560.h",
    ]
    for p in candidates:
        if p.exists():
            backup_file(p)
            txt = p.read_text(encoding="utf-8", errors="ignore")
            txt = re.sub(r"(#define\s+INJ_CHANNELS\s+)(\d+)", r"#ifndef INJ_CHANNELS\n\g<1>6 // Pazi88 6-cyl\n#endif", txt, count=1)
            txt = re.sub(r"(#define\s+IGN_CHANNELS\s+)(\d+)", r"#ifndef IGN_CHANNELS\n\g<1>3 // Pazi88 6-cyl Wasted COP\n#endif", txt, count=1)
            txt = txt.replace(
                "#if not defined(__AVR_ATmega2561__)",
                "#if not defined(__AVR_ATmega2561__) && !defined(M52_DISABLE_SERIAL3)",
            ).replace(
                "#if ( defined(__AVR_ATmega1280__) || defined(__AVR_ATmega2560__) )",
                "#if ( defined(__AVR_ATmega1280__) || defined(__AVR_ATmega2560__) ) && !defined(M52_DISABLE_SERIAL3)",
            )
            p.write_text(txt, encoding="utf-8")
            print(f"[OK] Configurado 6-cyl AVR2560 em: {p}")
            return
    print("[AVISO] board_avr2560.h nao encontrado automaticamente; confira INJ_CHANNELS=6 e IGN_CHANNELS=3 manualmente.")


def patch_config_pages(speeduino_dir: Path):
    candidates = [
        speeduino_dir / "speeduino" / "config_pages.h",
        speeduino_dir / "speeduino" / "globals.h",
    ]
    pattern = re.compile(r"(?:byte|uint8_t)\s+unused15_106_255\s*\[\s*150\s*\]\s*;", re.IGNORECASE)
    for p in candidates:
        if p.exists():
            txt = p.read_text(encoding="utf-8", errors="ignore")
            if "M52_ADV_FORK" in txt:
                print(f"[SKIP] {p} ja possui M52_ADV_FORK.")
                return
            if pattern.search(txt):
                backup_file(p)
                txt = pattern.sub(CONFIG15_STRUCT_REPLACEMENT, txt, count=1)
                p.write_text(txt, encoding="utf-8")
                print(f"[OK] Struct config15 v3 (94 bytes) expandida em: {p}")
                return
    print("[AVISO] Campo unused15_106_255[150] nao encontrado; aplique o bloco da struct config15 manualmente.")


def patch_ini(speeduino_dir: Path):
    ini_path = speeduino_dir / "reference" / "speeduino.ini"
    if not ini_path.exists():
        print("[AVISO] reference/speeduino.ini nao encontrado.")
        return

    snippet = (ROOT_PKG / "tunerstudio" / "m52_advanced_ini_snippet.ini").read_text(encoding="utf-8")

    def extract_block(tag):
        m = re.search(rf";{tag}_START(.*?);{tag}_END", snippet, re.S)
        return m.group(1).strip() if m else ""

    const_blk  = extract_block("M52_ADV_CONSTANTS")
    menu_blk   = extract_block("M52_ADV_MENU")
    curves_blk = extract_block("M52_ADV_CURVES")
    dlg_blk    = extract_block("M52_ADV_DIALOGS")

    txt = ini_path.read_text(encoding="utf-8", errors="ignore")
    if "m52NlTpsEnable" in txt:
        print("[SKIP] reference/speeduino.ini ja esta patcheado.")
        return

    backup_file(ini_path)
    txt, n1 = re.subn(r"^\s*Unused15_106_255\s*=.*$", const_blk, txt, count=1, flags=re.M)
    txt, n2 = re.subn(r"(\[Menu\][^\n]*\n)", r"\1\n" + menu_blk + "\n", txt, count=1)
    txt, n3 = re.subn(r"(\[CurveEditor\][^\n]*\n)", r"\1\n" + curves_blk + "\n", txt, count=1)
    txt, n4 = re.subn(r"(\[UserDefined\][^\n]*\n)", r"\1\n" + dlg_blk + "\n", txt, count=1)

    # Update liveData ochBlockSize 130 -> 134 and append 4 M52 v3 telemetry channels
    txt, n5 = re.subn(r"(^\s*ochBlockSize\s*=\s*)130\b", r"\g<1>134", txt, count=1, flags=re.M)
    outputs_blk = (
        "  m52ItbLoad        = scalar,   U08,   130, \"%\",     1.000,   0.000\n"
        "  m52ChargeTemp     = scalar,   U08,   131, \"°C\",    1.000, -40.000\n"
        "  m52XTauCorrPct    = scalar,   S08,   132, \"%\",     1.000,   0.000\n"
        "  m52StatusFlags    = scalar,   U08,   133, \"bits\",  1.000,   0.000\n"
    )
    txt, n6 = re.subn(r"(^\s*knockCor\s*=[^\n]*\n)", r"\1" + outputs_blk, txt, count=1, flags=re.M)
    datalog_blk = (
        "  entry = m52ItbLoad,       \"M52 ITB Load\",         int,    \"%d\"\n"
        "  entry = m52ChargeTemp,    \"M52 Charge Temp\",      int,    \"%d\"\n"
        "  entry = m52XTauCorrPct,   \"M52 X-Tau Corr\",       int,    \"%d\"\n"
        "  entry = m52StatusFlags,   \"M52 Status Flags\",     int,    \"%d\"\n"
    )
    txt, n7 = re.subn(r"(^\s*entry\s*=\s*knockActive\s*,[^\n]*\n)", r"\1" + datalog_blk, txt, count=1, flags=re.M)
    # Unlock Soft Rev Limiter dialog fields when Fuel Only + M52 Rev Hysteresis is enabled
    txt = txt.replace(
        "{ engineProtectType == 2 }",
        "{ engineProtectType == 2 && !m52RevHystEnable }",
    ).replace(
        "{ engineProtectType == 1 || engineProtectType == 3 }",
        "{ engineProtectType == 1 || engineProtectType == 3 || (engineProtectType == 2 && m52RevHystEnable) }",
    )

    out_ini = speeduino_dir / "reference" / "speeduino_m52_adv.ini"
    out_ini.write_text(txt, encoding="utf-8")
    print(f"[OK] Gerado INI v3 pronto: {out_ini} (const={n1}, menu={n2}, curves={n3}, dlg={n4}, och={n5}, out={n6}, log={n7})")


def copy_firmware_files(speeduino_dir: Path):
    dst = speeduino_dir / "speeduino"
    for fname in ("m52_advanced.h", "m52_advanced.cpp"):
        shutil.copy2(ROOT_PKG / "firmware" / fname, dst / fname)
        print(f"[OK] Copiado {fname} -> {dst / fname}")


def patch_platformio(speeduino_dir: Path):
    pio = speeduino_dir / "platformio.ini"
    if pio.exists():
        txt = pio.read_text(encoding="utf-8", errors="ignore")
        if "m52_pazi88_mega2560" not in txt:
            backup_file(pio)
            pio.write_text(txt + "\n" + PLATFORMIO_EXTRA, encoding="utf-8")
            print(f"[OK] Adicionado [env:m52_pazi88_mega2560] em {pio}")


def main():
    if len(sys.argv) < 2:
        print("Uso: python3 scripts/apply_m52_fork.py /caminho/para/speeduino")
        sys.exit(1)
    sp_dir = Path(sys.argv[1]).resolve()
    if not (sp_dir / "speeduino").exists():
        print(f"[ERRO] Pasta '{sp_dir}' nao parece ser um repositorio Speeduino valido.")
        sys.exit(1)
    copy_firmware_files(sp_dir)
    patch_board_avr2560(sp_dir)
    patch_config_pages(sp_dir)
    patch_ini(sp_dir)
    patch_platformio(sp_dir)
    print("\n=== PROXIMO PASSO: Integrar os 6 hooks descritos em ANTIGRAVITY_HANDOFF.md (v3) ===")


if __name__ == "__main__":
    main()
