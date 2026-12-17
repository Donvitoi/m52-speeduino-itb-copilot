# Esteira Multiagente `/swarm` + `swarmctl` + `modelctl` — M52 Speeduino

Esta pasta configura a esteira adversarial de **6 papéis com modelos fixados** e **4 Hard Gates executáveis** definida no Protocolo de Engenharia AVR.

## 1. Matriz de Workers e Modelos

| Worker | Papel no Protocolo | Modelo Fixado (`model:`) | Bucket de Cota |
| :--- | :--- | :--- | :--- |
| `architect` | 1. Arquiteto & Spec | `opus-5.5-high` | `3p-wtu-daily` |
| `avr-coder` | 2. Implementador AVR (C/C++) | `Gemini Neon Next (High)` | `gemini-google-teamfood-wtu-v2` |
| `triage` | 6. Triagem Rápida AVR | `hydrogen-l-tf-high` | `gemini-3.8-flash-pool` |
| `gate-runner` | 5. Orquestrador & Hard Gates *(ex-Carbon)* | `auto` (`Gemini Pro Next`) | `gemini-next-v2` |
| `sil-eng` | 3. Engenheiro SIL & `.ini` | `fable-5.2-high` | `3p-wtu-daily` |
| `red-team` | 4. Auditor Red Team | `gemini-4-neon-high` | `gemini-google-teamfood-wtu-v2` |

## 2. Como iniciar uma sessão `/swarm` neste repositório

1. Abra um **novo chat no Jetski** com o workspace apontando para:
   `~/Projects/m52-speeduino-itb-copilot` *(fora do CitC!)*.
2. Digite `/swarm` e cole o prompt abaixo (ajustando o item em `scripts/swarm/dag_spec.json` ou passando via `swarmctl add-wave`):

```text
/swarm Inicialize a esteira multiagente definida em scripts/swarm/dag_spec.json usando swarmctl bootstrap --watch e modelctl.
Crie exatamente os 6 workers abaixo (workspace: inherit) com os modelos fixados:
- architect: opus-5.5-high
- avr-coder: Gemini Neon Next (High)
- triage: hydrogen-l-tf-high
- gate-runner: auto
- sil-eng: fable-5.2-high
- red-team: gemini-4-neon-high
Siga as regras de AGENTS.md e .agents/rules/avr-constraints.md. Nenhum worker pode aprovar o próprio código.
```

## 3. Como rodar todos os 4 Hard Gates manualmente no terminal

```bash
cd ~/Projects/m52-speeduino-itb-copilot
python3 scripts/gates/gate1_avr_memory.py
python3 scripts/gates/gate2_ini_struct_sync.py
python3 scripts/gates/gate3_sil_replay.py
python3 scripts/gates/gate4_simavr_cycles.py
```

## 4. Como adicionar novas features (ondas) no DAG

```bash
swarmctl add-wave \
  --items itb_switchpoint_refinement,xtau_transient_tuning \
  --stages "spec:architect -> code:avr-coder -> precheck:triage -> gates:gate-runner -> sil:sil-eng -> redteam:red-team:verify" \
  --stage-gate "precheck=python3 scripts/gates/gate1_avr_memory.py --skip-build" \
  --stage-gate "gates=python3 scripts/gates/gate1_avr_memory.py && python3 scripts/gates/gate4_simavr_cycles.py" \
  --stage-gate "sil=python3 scripts/gates/gate2_ini_struct_sync.py && python3 scripts/gates/gate3_sil_replay.py"
```
