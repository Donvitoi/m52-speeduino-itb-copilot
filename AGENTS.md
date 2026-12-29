# M52B28 ITB Speeduino (ATmega2560) + M52 Co-Pilot — Protocolo de Revisão e Segurança

Este repositório contém:
- **Firmware embarcado** (`speeduino-m52-adv/` + fonte espelho `firmware/m52_advanced.{h,cpp}`): Speeduino `202501.7` M52 v3 para **Pazi88 MS41 rev 1.3 (ATmega2560, 16 MHz, 8 KB SRAM, 4 KB EEPROM)**, Wasted COP `6+3`, escape **com catalisador**.
- **M52 Co-Pilot** (`tunerstudio/plugin/`, entregue como `tunerstudio/M52-CoPilot.jar`): plugin nativo do TunerStudio que acerta a VE ao vivo em RAM, com Desfazer e **Burn estritamente manual** (botão **`Gravar na ECU (Burn)`**; nunca automático). O painel web aposentado vive arquivado em `archive/legacy_web_copilot/copilot/` apenas para testes de ABI/protocolo dos Hard Gates 2–3.
- **Hard Gates automatizados** (`scripts/gates/gate1..4_*.py`) e revisão independente por papel.

## 1. Fluxo de Revisão Obrigatório (Zero Auto-Aprovação)

Nenhum autor aprova o próprio código. Toda alteração de firmware ou protocolo deve percorrer a revisão independente por papéis distintos:

| Papel | Responsabilidade |
| :--- | :--- |
| 1. Arquiteto | Especificação em ponto fixo, mapeamento `configPage` / `.ini`, casos de borda (tip-in, DFCO, 0% TPS, WOT, rev cut). |
| 2. Implementador AVR | C/C++ cirúrgico estritamente dentro da spec, respeitando `.agents/rules/avr-constraints.md`. |
| 3. Triagem AVR | Checagem rápida de regras (`float`, `malloc`, `String`, `PROGMEM`, sincronismo `firmware/` ↔ `speeduino-m52-adv/`). |
| 4. Executor de Hard Gates | Executa os Hard Gates de terminal (`gate1..gate4`), consolida logs e bloqueia avanço se qualquer gate falhar. |
| 5. Engenheiro de SIL e `.ini` | Harness SIL, replay de datalogs reais `.mlg`/`.csv`, testes Co-Pilot e validador `structs` ↔ `.ini`. |
| 6. Auditor Red Team | Revisa o diff tentando quebrar o código (overflow 8/16-bit, div/0, ISR races, fail-safes). Se reprovar, devolve ao Implementador AVR com prova concreta do erro. |

## 2. Os 4 Hard Gates Obrigatórios (Terminal)

Nenhuma feature ou bugfix de firmware está pronto para bancada (Ardu-Stim/JimStim + TunerStudio) sem os 4 portões verdes:

```bash
python3 scripts/gates/gate1_avr_memory.py
python3 scripts/gates/gate2_ini_struct_sync.py
python3 scripts/gates/gate3_sil_replay.py
python3 scripts/gates/gate4_simavr_cycles.py
```

## 3. Regras Invioláveis do Motor e Segurança

Consulte `.agents/rules/avr-constraints.md` (sempre ativo) e `archive/handoffs/AGENT_CONTINUATION_HANDOFF.md`:
- **Catalisador:** `engineProtectType = "Fuel Only"` (nunca `"Spark Only"`), Soft `6650 RPM`, Hard `6800 RPM` com histerese `120 RPM`.
- **Hardware Pazi88 6+3:** preservar `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, inicialização de `pinCoil1..6` em `IGN_MODE_WASTEDCOP`, `-DM52_DISABLE_SERIAL3=1` e `-O2`.
- **ABI Page 15 (94 B, offsets `106..199`) e LiveData (`134 B`, canais `130..133`):** `firmware/m52_advanced.h`, `speeduino-m52-adv/speeduino/globals.h`, `dist/speeduino_m52_adv.ini`, `speeduino-m52-adv/reference/speeduino_m52_adv.ini` e `archive/legacy_web_copilot/copilot/m52_multitable_optimizer.py` devem permanecer 100% sincronizados.
- **Co-Pilot:** `auto_burn = False` sempre; nunca abrir porta serial física sem pedido explícito do usuário; manter travas VE `±8%` e Ignição `<= 28°` em carga `>= 85%`.
- **Documentação dos mapas:** toda alteração de mapa (`.msq`) deve atualizar `docs/mapas/mapas.json` (incluindo decisão) e regenerar as páginas e SVGs com `python3 scripts/build_map_docs.py`.
- **Zero Trust:** nunca commitar `.env.colab`, chaves privadas, tokens ou segredos (`scripts/git_stage_commit.py` valida padrões de segredo).
- **Critério de entrega:** apenas código aprovado nos 4 Hard Gates + Auditor Red Team segue para teste em bancada; nunca sugerir teste direto no veículo sem validação em bancada.
