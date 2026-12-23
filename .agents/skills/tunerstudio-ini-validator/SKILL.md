---
name: tunerstudio-ini-validator
description: Valida integridade byte-a-byte e tipo-a-tipo entre structs C++ (globals.h, m52_advanced.h), arquivos TunerStudio (.ini) e o modelo Python do Co-Pilot (M52Page15Config), prevenindo corrupção de EEPROM (Hard Gate 2).
---

# TunerStudio INI & Struct Validator (Hard Gate 2)

Use esta skill sempre que alterar qualquer campo em `configPage*`, `m52_adv_config_t`, `logger.cpp`/`logger.h`, `speeduino_m52_adv.ini` ou `archive/legacy_web_copilot/copilot/m52_multitable_optimizer.py`.

## Execução

Na raiz do repositório:

```bash
python3 scripts/gates/gate2_ini_struct_sync.py
```

## O que este Gate valida

1. **Layout C++ (`m52_advanced.h` ↔ `globals.h`):** verifica cada campo da região M52 (`offsets 106..199`, total exato `94 bytes` + `Unused15_200_255[56]`, total `config15 == 176 bytes` pós-offset 80).
2. **Sincronismo `.ini` (`dist/speeduino_m52_adv.ini` ↔ `speeduino-m52-adv/reference/speeduino_m52_adv.ini` ↔ `tunerstudio/m52_advanced_ini_snippet.ini`):**
   - Confirma que todos os offsets, tipos (`U08`/`S08`/`bits`/`array`/`scalar`), dimensões de array e faixas em `[Constants] page = 15` batem exatamente com a struct C++ (zero sobreposição, zero lacuna).
   - Confirma `ochBlockSize = 134`, `LOG_ENTRY_SIZE = 134` em `logger.h` e os 4 canais M52 (`130..133`) em `[OutputChannels]` e `logger.cpp`.
3. **Sincronismo Co-Pilot Python:** executa `M52Page15Config.to_bytes()` / `from_bytes()` confirmando `94 bytes`, offsets idênticos aos da struct C++ e detecção de EEPROM zerada/apagada (`0x00`/`0xFF`).
