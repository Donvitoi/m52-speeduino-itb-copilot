---
trigger: always_on
description: Regras permanentes de código AVR ATmega2560 e travas de segurança do motor BMW M52B28 ITB (Speeduino 202501.7).
---

# AVR Constraints & Engine Safety Guardrails (ATmega2560 / Speeduino)

Aplique estas restrições em **todo** código embarcado sob `firmware/` e `speeduino-m52-adv/speeduino/`:

1. **Zero `float` / `double` em caminhos críticos:**
   - Proibido ponto flutuante dentro de ISRs e no loop principal de cálculo de combustível, ignição, ITB Load, Charge Temp, X-Tau ou EGO.
   - Use aritmética inteira de ponto fixo (`uint8_t`, `int16_t`, `uint16_t`, `int32_t`, `uint32_t`) e *bit-shifting* (`>>`, `<<`, `rshift<>`, `div100`).
   - Sempre cast explícito antes de multiplicar para prevenir overflow silencioso de 16 bits no AVR (`int` é 16-bit no `avr-gcc`!).
2. **Zero alocação dinâmica:**
   - Proibido `malloc`, `calloc`, `realloc`, `free`, `new`, `delete` e objetos Arduino `String`.
3. **Uso obrigatório de `PROGMEM` para dados constantes:**
   - Toda nova tabela constante ou lookup table estática deve residir na Flash (`PROGMEM` + `pgm_read_*`), nunca consumir SRAM.
4. **Segurança de Interrupções (ISRs):**
   - Qualquer variável lida ou escrita por ISR deve ser `volatile` e acessada fora de ISR com proteção atômica (`ATOMIC_BLOCK(ATOMIC_RESTORESTATE)` ou `noInterrupts()`/`interrupts()`).
   - Nunca introduza laços longos, divisões 32-bit desnecessárias ou I/O bloqueante dentro de ISRs.
5. **Orçamento de Memória & Espelhamento:**
   - Manter `firmware/m52_advanced.{h,cpp}` 100% idêntico a `speeduino-m52-adv/speeduino/m52_advanced.{h,cpp}` e `dist/speeduino_m52_adv.ini` idêntico a `speeduino-m52-adv/reference/speeduino_m52_adv.ini`.
   - Toda alteração deve passar no `scripts/gates/gate1_avr_memory.py` sem regressão não justificada de SRAM (ATmega2560 tem apenas `8.192 B` totais).
6. **Proteção de Fail-Safes e EEPROM:**
   - EEPROM apagada (`0x00` ou `0xFF`) e ponteiros `NULL` devem resultar em bypass 100% transparente (nunca ativar correção sem configuração válida).
   - Nunca alterar `engineProtection.cpp`, limites CLT/RPM (`Soft 6650 / Hard 6800 / Hyst 120`, `Fuel Only`), TPS failsafe ou `pinCoil1..6` Wasted COP `6+3` sem testes de regressão explícitos nos Gates 3 e 4.
