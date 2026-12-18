# Esteira Multiagente `/swarm` + `swarmctl` + `modelctl` — M52 Speeduino

Esta pasta configura a esteira adversarial de **6 papéis com modelos fixados** e **4 Hard Gates executáveis** validada no baseline da branch `chore/multiagent-gates-setup`.

## 1. Decisões e Baselines Fechados (2026-12-17)

- **Política de SRAM (Gate 1 — Opção A aprovada):** trava anti-regressão sobre o baseline real do ATmega2560 (`7.490 / 8.192 B`, `702 B` livres — `+149 B` acima do Speeduino `202501.7` stock). Hard Fail acima de `7.520 B` (`< 672 B` livres), aviso acima de `+8 B`, `m52State <= 32 B`, Flash `< 90%` (`228.556 B`).
- **Baseline de Ciclos (`simavr` @ 16 MHz — Gate 4):**
  - `m52ProcessTPS`: `51,04 µs` (~`817` ciclos)
  - `m52CalcITBLoad`: `214,36 µs` (~`3.430` ciclos)
  - `m52CalcChargeTemp`: `181,84 µs` (~`2.909` ciclos)
  - `m52ApplyXTau`: `573,08 µs` (~`9.169` ciclos — gargalo de divisões 32-bit em software)
  - `m52FullLoopHook`: `947,96 µs` (~`15.167` ciclos)
- **Baseline SIL (`gate3_sil_replay.py`):** 5 datalogs `.mlg` reais (`53.002` amostras), UBSan C++ fuzz (`10.000` iterações) e 9 suítes Co-Pilot v5 (`PASS`).
- **Baseline ABI (`gate2_ini_struct_sync.py`):** Page 15 (`94 B`, offsets `106..199`) + LiveData (`134 B`, canais `130..133`) 100% sincronizados entre C++, `.ini` e Co-Pilot Python.

## 2. Matriz de Workers e Modelos (`swarmctl` + `modelctl`)

| Worker | Papel no Protocolo | Modelo Fixado (`model:`) | Bucket de Cota |
| :--- | :--- | :--- | :--- |
| `architect` | 1. Arquiteto & Spec | `opus-5.5-high` | `3p-wtu-daily` |
| `avr-coder` | 2. Implementador AVR (C/C++) | `Gemini Neon Next (High)` | `gemini-google-teamfood-wtu-v2` |
| `triage` | 6. Triagem Rápida AVR | `hydrogen-l-tf-high` | `gemini-3.8-flash-pool` |
| `gate-runner` | 5. Orquestrador & Hard Gates *(ex-Carbon)* | `auto` (`Gemini Pro Next`) | `gemini-next-v2` |
| `sil-eng` | 3. Engenheiro SIL & `.ini` | `fable-5.2-high` | `3p-wtu-daily` |
| `red-team` | 4. Auditor Red Team | `gemini-4-neon-high` | `gemini-google-teamfood-wtu-v2` |

## 3. Prompt Pronto de Handoff (copie e cole no novo chat do workspace)

Abra um **novo chat no Jetski** com o workspace apontando para:
`/usr/local/google/home/vitoialongo/Projects/m52-speeduino-itb-copilot` *(fora do CitC)*

E envie exatamente o prompt abaixo:

```text
/swarm Vamos iniciar o desenvolvimento multiagente do firmware Speeduino M52B28 ITB (ATmega2560) neste workspace local.

Contexto já validado (não refazer setup):
- Toolchain AVR completa instalada no PATH (pio 6.2.0, avr-gcc 7.3.0, avr-size, avr-nm, simavr atmega2560, pytest 9.2.0) e GitHub SSH funcionando (Donvitoi <vitoialongo@gmail.com>).
- Regras permanentes em AGENTS.md e .agents/rules/avr-constraints.md; 4 skills em .agents/skills/.
- Política SRAM aprovada (Opção A): manter teto <= 7.520 B (>= 672 B livres, m52State <= 32 B) em scripts/gates/memory_baseline.json.
- Todos os 4 Hard Gates (scripts/gates/gate1..4_*.py) já passam no baseline atual da branch chore/multiagent-gates-setup.

Instruções de inicialização:
1. Crie a branch de trabalho feat/xtau-dfco-fix a partir da branch atual (chore/multiagent-gates-setup).
2. Inicialize o DAG com:
   swarmctl bootstrap scripts/swarm/dag_spec.json --watch
   (O item inicial da Onda 1 é xtau_dfco_hook: corrigir speeduino-m52-adv/speeduino/speeduino.ino:1276 onde m52ApplyXTau() está dentro de if (intermediate != 0), impedindo o secamento do filme na parede durante DFCO/Hard Fuel Cut quando intermediate == 0, mantendo 0 regressão nos 4 Hard Gates e respeitando todas as travas do motor/catalisador.)
3. Adicione os 6 workers em paralelo (workspace: inherit) com estes modelos exatos:
   - architect    -> model: "opus-5.5-high"
   - avr-coder    -> model: "Gemini Neon Next (High)"
   - triage       -> model: "hydrogen-l-tf-high"
   - gate-runner  -> model: "auto"
   - sil-eng      -> model: "fable-5.2-high"
   - red-team     -> model: "gemini-4-neon-high"
4. Aplique o worker brief padrão do swarmctl (next --claim / done --claim-next / reject --upstream) e garanta zero auto-aprovação.
5. Ao concluir com os 4 Hard Gates verdes e aprovação do red-team, NÃO dê push automático em main: deixe commitado na branch feat/xtau-dfco-fix e me apresente o resumo final pronto para bancada.
```

## 4. Próxima Onda Sugerida (Onda 2 — Otimização de Ciclos AVR)

Após fechar `xtau_dfco_hook`, adicione a otimização de ciclos de `m52ApplyXTau` (`573 µs` → meta `< 200 µs` trocando `/ 100` por `div100()` e bit-shifts):

```bash
swarmctl add-wave \
  --items xtau_avr_cycles_opt \
  --stages "spec:architect -> code:avr-coder -> precheck:triage -> gates:gate-runner -> sil:sil-eng -> redteam:red-team:verify" \
  --stage-gate "precheck=python3 scripts/gates/gate1_avr_memory.py --skip-build" \
  --stage-gate "gates=python3 scripts/gates/gate1_avr_memory.py && python3 scripts/gates/gate4_simavr_cycles.py" \
  --stage-gate "sil=python3 scripts/gates/gate2_ini_struct_sync.py && python3 scripts/gates/gate3_sil_replay.py"
```
