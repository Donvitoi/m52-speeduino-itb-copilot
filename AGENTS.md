# M52B28 ITB Speeduino (ATmega2560) + M52 Co-Pilot — Agent Protocol

Este repositório contém:
- **Firmware embarcado** (`speeduino-m52-adv/` + fonte espelho `firmware/m52_advanced.{h,cpp}`): Speeduino `202501.7` M52 v3 para **Pazi88 MS41 rev 1.3 (ATmega2560, 16 MHz, 8 KB SRAM, 4 KB EEPROM)**, Wasted COP `6+3`, escape **com catalisador**.
- **M52 Co-Pilot** (`tunerstudio/plugin/`, entregue como `tunerstudio/M52-CoPilot.jar`): plugin nativo do TunerStudio que acerta a VE ao vivo em RAM, com Undo e Burn estritamente manual. O painel web aposentado vive arquivado em `archive/legacy_web_copilot/copilot/` apenas para testes de ABI/protocolo dos Hard Gates 2–3.
- **Hard Gates automatizados** (`scripts/gates/gate1..4_*.py`) e **esteira multiagente `/swarm` + `swarmctl`** (`scripts/swarm/dag_spec.json`).

## 1. Fluxo Multiagente Obrigatório (Zero Auto-Aprovação)

Nenhum modelo aprova o próprio código. Toda alteração de firmware ou protocolo deve percorrer a esteira adversarial (`/swarm` + `swarmctl` + `modelctl`):

| Papel | Worker | Modelo Designado | Responsabilidade |
| :--- | :--- | :--- | :--- |
| 1. Arquiteto & Spec | `architect` | `opus-5.5-high` | Especificação em ponto fixo, mapeamento `configPage` / `.ini`, casos de borda (tip-in, DFCO, 0% TPS, WOT, rev cut). |
| 2. Implementador AVR | `avr-coder` | `Gemini Neon Next (High)` | C/C++ cirúrgico estritamente dentro da spec, respeitando `.agents/rules/avr-constraints.md`. |
| 3. Pré-checagem AVR | `triage` | `hydrogen-l-tf-high` | Checagem rápida de regras (`float`, `malloc`, `String`, `PROGMEM`, sincronismo `firmware/` ↔ `speeduino-m52-adv/`). |
| 4. Orquestrador & Hard Gates | `gate-runner` | `auto` (`Gemini Pro Next`) | Executa os Hard Gates de terminal (`gate1..gate4`), consolida logs e bloqueia avanço se qualquer gate falhar. |
| 5. Engenheiro SIL & `.ini` | `sil-eng` | `fable-5.2-high` | Harness SIL, replay de datalogs reais `.mlg`/`.csv`, testes Co-Pilot e validador `structs` ↔ `.ini`. |
| 6. Auditor Red Team | `red-team` | `gemini-4-neon-high` | Revisa o diff tentando quebrar o código (overflow 8/16-bit, div/0, ISR races, fail-safes). Se reprovar: `swarmctl reject --upstream code:<item>`. |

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
- **Zero Trust:** nunca commitar `.env.colab`, chaves privadas, tokens ou segredos (`scripts/git_stage_commit.py` valida padrões de segredo).
- **Critério de entrega:** apenas código aprovado nos 4 Hard Gates + Red Team segue para teste em bancada; nunca sugerir teste direto no veículo sem validação em bancada.
