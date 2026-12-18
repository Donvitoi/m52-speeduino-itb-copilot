---
name: embedded-red-team
description: Checklist fixo de auditoria adversarial para firmware AVR ATmega2560 (executado exclusivamente pelo Auditor Red Team, nunca pelo autor do código) antes de consolidar commits ou liberar para bancada.
---

# Embedded Red Team Audit Checklist (Auditor != Autor)

Esta skill deve ser executada **exclusivamente** por um agente auditor distinto do autor (`red-team`, modelo `gemini-4-neon-high`). Receba o `git diff` + saídas dos Gates 1–4 com o objetivo de **quebrar o código**.

## Checklist Obrigatório (Caça a Falhas Críticas)

1. **Overflow / Underflow em AVR 8/16-bit:**
   - Lembre: no `avr-gcc`, `int` tem **16 bits** (`-32768..32767`). Toda multiplicação intermediária (ex: `RPM * x`, `PW * pct`, `delta * weight`) faz cast explícito para `uint32_t`/`int32_t` antes da operação?
   - Subtrações `uint8_t`/`uint16_t` protegem contra *underflow* (ex: `a > b ? a - b : 0`)?
   - Timestamps `millis()`/`micros()` usam subtração `uint32_t` (`now - last`) segura contra rollover de 49,7 dias / 71,6 min?
2. **Divisão por Zero e Degeneração de Tabelas:**
   - Todo divisor (`x1 - x0`, `baroKpa`, `mapSwitchKpa`, `tpsSpan`, `tauMs`, `cycleMs`, `100 - xPct`, `basePw_us`, `width`) tem guarda explícita contra `0` mesmo com EEPROM corrompida ou bins não-monotônicos?
3. **Consistência dos Hooks no Firmware Real (`speeduino.ino`, `sensors.cpp`, `corrections.cpp`, `engineProtection.cpp`, `auxiliaries.cpp`, `logger.cpp`):**
   - Alguma condicional externa impede a execução de caminhos críticos (ex: DFCO / `PW == 0`, corte duro, cranking, TPS 0%, WOT 100%)?
   - As unidades batem no ponto de chamada (ex: TPS em `0..200` = `0.5%`, CLT com/sem `CALIBRATION_TEMPERATURE_OFFSET = 40`, `PW` em `µs` vs `ms`, `RPM` vs `RPMdiv100`)?
4. **ISRs, Atomicidade & Concorrência:**
   - Alguma variável compartilhada com ISR deixou de ser `volatile` ou está sendo lida em 16/32 bits sem `ATOMIC_BLOCK`?
5. **Fail-Safes & Proteção do Motor (Catalisador + Pazi88 6+3):**
   - EEPROM `0x00` ou `0xFF` faz bypass 100% transparente?
   - `Fuel Only` + Soft `6650 RPM` + Hard `6800 RPM` + Histerese `120 RPM` + release em stall (`RPM == 0`) preservados?
   - `pinCoil1..6` em `IGN_MODE_WASTEDCOP` preservados?
6. **Hard Gates Confirmados:**
   - Gates 1, 2, 3 e 4 executados **após o último edit** com `exit 0`?

## Veredito (Sem Meia-Medida)

- **Se encontrar qualquer falha crítica/alta:** NÃO aprove. Execute:
  `swarmctl reject <TASK_ID> --reason "<arquivo:linha - prova concreta do bug e condição de disparo>"`
- **Somente com 0 apontamentos críticos/altos e 4 Gates verdes:** aprove com `swarmctl done <TASK_ID> --result "Red Team PASS: 0 critical findings"`.
