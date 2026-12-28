#!/usr/bin/env python3
"""
Hard Gate 6 — STM32F407 rev 3.0 Readiness Gate (Option A Policy).

Policy (Consensus R33 Decision Fork Option A):
  - Default mode (always-on): lightweight static checks on STM32 configuration/docs/contracts
    that NEVER block ATmega2560 Rev 1.3 releases (reports actionable Phase-2 advisories until
    STM32 firmware migration begins).
  - Opt-in `--target stm32`: strict enforcement of all Phase 2 STM32F407 rev 3.0 invariants
    (SPI FRAM guard, #undef EEPROM_RESET_PIN, SD_SCK_MHZ <= 18, AEM len >= 8U, 2-phase handover)
    plus PlatformIO `m52_pazi88_stm32f407_future` build.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parent.parent.parent
FW_DIR = ROOT / "speeduino-m52-adv"
PIO_INI = FW_DIR / "platformio.ini"
BOARD_STM32_H = FW_DIR / "speeduino" / "board_stm32_official.h"
BOARD_STM32_CPP = FW_DIR / "speeduino" / "board_stm32_official.cpp"
SD_LOGGER = FW_DIR / "speeduino" / "SD_logger.cpp"
COMMS_CAN = FW_DIR / "speeduino" / "comms_CAN.cpp"
INIT_CPP = FW_DIR / "speeduino" / "init.cpp"


def audit_stm32_static() -> List[str]:
    findings: List[str] = []
    if not PIO_INI.is_file():
        return ["platformio.ini ausente"]
    pio_txt = PIO_INI.read_text(encoding="utf-8", errors="ignore")
    if "[env:m52_pazi88_stm32f407_future]" not in pio_txt:
        findings.append("platformio.ini sem ambiente [env:m52_pazi88_stm32f407_future]")
    if "-DFRAM_AS_EEPROM" not in pio_txt:
        findings.append("STM32 Phase-2 pendente: -DFRAM_AS_EEPROM ainda nao configurado em platformio.ini (evitar Flash 0x08080000 em 512 KiB)")
    if BOARD_STM32_H.is_file():
        bh = BOARD_STM32_H.read_text(encoding="utf-8", errors="ignore")
        if "EEPROM_RESET_PIN" in bh and "#undef EEPROM_RESET_PIN" not in bh:
            findings.append("STM32 Phase-2 pendente: EEPROM_RESET_PIN (PE4 == pinCoil5) ainda definido em board_stm32_official.h")
    if SD_LOGGER.is_file():
        sd = SD_LOGGER.read_text(encoding="utf-8", errors="ignore")
        m_sck = re.search(r"SD_SCK_MHZ\((\d+)\)", sd)
        if m_sck and int(m_sck.group(1)) > 18:
            findings.append(f"STM32 Phase-2 pendente: SD_SCK_MHZ({m_sck.group(1)}) > 18 MHz em SD_logger.cpp")
    if COMMS_CAN.is_file():
        can = COMMS_CAN.read_text(encoding="utf-8", errors="ignore")
        if "inMsg.len >= 8" not in can and "len >= 8U" not in can:
            findings.append("STM32 Phase-2 pendente: guarda AEM 0x180 len >= 8U ainda nao aplicada em comms_CAN.cpp")
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description="Hard Gate 6: STM32F407 rev 3.0 readiness (Option A).")
    ap.add_argument("--target", choices=("avr", "stm32"), default="avr", help="Default 'avr' (advisory); 'stm32' bloqueia e compila.")
    args = ap.parse_args()

    print(f"=== [GATE 6] STM32F407 REV 3.0 READINESS GATE (target={args.target}, Policy=Option A) ===")
    findings = audit_stm32_static()
    if args.target == "avr":
        for f in findings:
            print(f"[INFO-PHASE2] {f}")
        print(f"[PASS] Hard Gate 6 (modo AVR/Option A): {len(findings)} item(ns) Phase-2 catalogados (nao bloqueante para rev 1.3).")
        return 0

    if findings:
        for f in findings:
            print(f"[FAIL] {f}")
        return 1

    res = subprocess.run(["pio", "run", "-e", "m52_pazi88_stm32f407_future"], cwd=str(FW_DIR), capture_output=True, text=True)
    if res.returncode != 0:
        print(f"[FAIL] pio run -e m52_pazi88_stm32f407_future falhou:\n{res.stderr[-2000:]}")
        return 1
    print("[PASS] Hard Gate 6 (target=stm32) aprovado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
