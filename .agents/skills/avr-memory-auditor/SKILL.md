---
name: avr-memory-auditor
description: Compila o firmware Speeduino ATmega2560 (env m52_pazi88_mega2560), audita SRAM/Flash via avr-size e avr-nm --size-sort, verifica regras AVR estáticas e bloqueia regressões de memória (Hard Gate 1).
---

# AVR Memory Auditor (Hard Gate 1)

Use esta skill sempre antes de avançar qualquer alteração C/C++ de firmware para testes SIL ou Red Team.

## Execução

Na raiz do repositório (`~/Projects/m52-speeduino-itb-copilot`):

```bash
python3 scripts/gates/gate1_avr_memory.py
```

Para gravar uma nova linha de base após aprovação explícita do usuário:

```bash
python3 scripts/gates/gate1_avr_memory.py --update-baseline
```

## O que este Gate valida

1. **Sincronismo de espelhos:** `firmware/m52_advanced.{h,cpp}` idênticos a `speeduino-m52-adv/speeduino/m52_advanced.{h,cpp}`.
2. **Checagem estática AVR (`avr-constraints`):** zero `float`, `double`, `malloc`, `calloc`, `realloc`, `new` ou `String` em `m52_advanced.{h,cpp}`.
3. **Compilação limpa:** `pio run -e m52_pazi88_mega2560` (ATmega2560, `-O2`, `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, `-DM52_ADV_FORK=1`, `-DM52_DISABLE_SERIAL3=1`).
4. **Orçamento SRAM/Flash (`avr-size`):**
   - Bloqueia se SRAM ultrapassar o teto configurado em `scripts/gates/memory_baseline.json` (ou se SRAM livre cair abaixo do piso de segurança).
   - Bloqueia se Flash exceder `90%` (`228.556 B` de `253.952 B` úteis).
   - Bloqueia se `m52State` ultrapassar o orçamento dedicado (`<= 32 B`).
5. **Auditoria por símbolo (`avr-nm --size-sort`):** imprime os 20 maiores símbolos em SRAM (`.bss`/`.data`) e todos os símbolos `*m52*`, destacando qualquer delta positivo contra `scripts/gates/memory_baseline.json`.
