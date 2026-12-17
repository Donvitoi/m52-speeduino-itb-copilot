---
name: speeduino-sil-bench
description: Executa testes unitários C++ com UBSan, suíte completa do Co-Pilot v5 e replay Software-in-the-Loop (SIL) de m52_advanced.cpp sobre os datalogs reais de rua (.mlg/.csv) com relatório de desvios de Pulsewidth (Hard Gate 3).
---

# Speeduino SIL Bench & Datalog Replay (Hard Gate 3)

Use esta skill para validar comportamento matemático e dinâmico (ITB Load, Charge Temp, X-Tau, EGO Delay, Rev Limiter) antes da auditoria Red Team.

## Execução

Na raiz do repositório:

```bash
python3 scripts/gates/gate3_sil_replay.py
```

Opções úteis:
- `--log logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_21.32.12.mlg` (testar um log específico)
- `--report /tmp/m52_sil_report.json` (exportar métricas detalhadas de replay)

## O que este Gate valida

1. **Testes C++ + Fuzz UBSan (`-Wall -Wextra -Werror -fsanitize=undefined`):** executa `tests/test_m52_advanced.cpp` (incluindo FMEA `0x00`/`0xFF`/`NULL`, rollover `millis()`, DFCO e 10.000 iterações fuzz).
2. **Suíte Co-Pilot v5 (`tests/test_copilot_suite.py`):** executa todas as 9 suítes (protocolo CRC32, clamping ±8%, Ignição <= 28°, 72k amostras, Page 15).
3. **Replay SIL sobre datalogs reais (`.mlg` v2 e `.csv`):**
   - Compila `firmware/m52_advanced.cpp` em biblioteca compartilhada nativa (`-fsanitize=undefined` opcional) e carrega via `ctypes`.
   - Decodifica os datalogs reais de rua em `logs_and_tunes/**/DataLogs/*.mlg`.
   - Reexecuta `m52ProcessTPS`, `m52CalcITBLoad`, `m52CalcChargeTemp` e `m52ApplyXTau` amostra a amostra comparando `PW` base vs `PW` com X-Tau.
   - Bloqueia se houver overflow, `PW > 65000 us`, travamento do filme (`xtauPuddle_us` preso fora de `[0..6_000_000]`), enriquecimento/corte fora dos clamps configurados (`xtauMaxAddPct`/`xtauMaxCutPct`), ou desvios anômalos em regime permanente.
