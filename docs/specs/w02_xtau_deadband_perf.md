# Spec — `w02_xtau_deadband_perf` (Onda 2/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES** (só `m52_advanced.{h,cpp}`, espelhados)
**Base:** commit `9b86964` (Onda 1 `xtau_dfco_hook`). Todos os invariantes **I1–I11** de `docs/specs/xtau_dfco_hook.md` continuam obrigatórios.
**Fluxo:** `avr-coder` → `triage` → `gate-runner` (Gates 1–4) → `sil-eng` → `red-team` → commit (`coordinator`).

---

## 1. Achados de auditoria (`firmware/m52_advanced.cpp` ≡ `speeduino-m52-adv/speeduino/m52_advanced.cpp`)

| ID | Linha | Severidade | Achado |
|---|---|---|---|
| **F5** | 333 | **Alta** (mistura) | `dM = ((deposited_us − evap_us) · dtMs) / cycleMs` trunca em direção a zero. Sempre que `|dep − evap| · dt < cycleMs` o filme **congela** (banda morta inteira). Ex.: 900 RPM → `cycleMs = 133`; com `dt = 1 ms` qualquer desequilíbrio `< 133 µs` nunca é integrado → resíduo **permanente** de evaporação → correção estacionária errada: medido pelo `sil-eng` (#13) **+6,6 %** rico pós-DFCO em marcha lenta (2132 vs 2000 µs), +3,3 % com `dt = 2 ms`, simétrico −6,5 % pobre pós tip-out. Erro depende da taxa de loop (dt), não da física. Com a Onda 1 todo DFCO termina com filme 0 → todo retorno a marcha lenta deixa resíduo rico. |
| **F1** | 260 | **Média** (PW instável) | `if (dtMs == 0U) { return basePw_us; }` — em loops dentro do mesmo ms a função devolve a base **sem correção X-Tau**. Com loop ≈ 0,8–1,5 ms, uma fração dos loops agenda PW sem a correção de filme → PW alterna corrigido/não-corrigido (jitter de mistura de até `±maxAdd/maxCut`). |
| F2 | 290–302 | Baixa (aceito, sem mudança) | Ramo seco com `firstStart` (gap > 500 ms) decai filme obsoleto só por 20 ms. Inalcançável em operação normal (stall → cranking `RPM < 400` já faz reset). Registrado; **não** alterar. |
| T14 | `test_m52_perf.cpp` | Lacuna de gate | Gate 4 não mede `m52XTauFuelHook` (abastecido / seco), exigido pela spec da Onda 1 §7.3. |

Demais linhas de `m52ApplyXTau` auditadas sem defeito: faixas `int32` (L315 `P·cycleMs ≤ 1,8·10⁹`; L320 `|base−evap|·100 ≤ 10⁸`; L325/326 em `uint32`), `denom ≥ 20`, `tauMs ≥ 30`, `cycleMs ∈ [15, 300]` (pois `rpm ≥ 400`), `corrPct` com `base > 0`.

---

## 2. Solução

- **M1 (F5):** integrador com **resto acumulado** (`int16_t xtauRemNum`) → integração de Euler **exata** em inteiros, sem banda morta, independente de `dt`.
- **M2 (F1):** com `dt == 0` a correção é **calculada** a partir do filme atual, mas o estado do filme (puddle, resto, timestamp) **não é integrado**.
- **T14:** 3 benchmarks novos no Gate 4 + teto em `perf_baseline.json`.

Sem `float`, sem alocação, sem tabela nova, sem alteração de ABI Page 15 / LiveData / `.ini`.

---

## 3. Mudanças de código exatas

### 3.1 `m52_advanced.h` (as DUAS cópias, byte-idênticas) — lane `avr-coder`

1. Linha 6: `21 bytes SRAM` → `22 bytes SRAM`; linha 93: `(21 bytes total SRAM)` → `(22 bytes total SRAM on AVR)`.
2. Acrescentar **no FINAL** de `struct m52_adv_state_t` (depois de `revHardLatched`; nunca no meio — preserva offsets usados pelo harness):
```c
  int16_t  xtauRemNum;         // X-Tau integrator remainder (us*ms, |rem| < cycleMs <= 300)
```
`sizeof(m52_adv_state_t)`: AVR **20 → 22 B** (sem padding); host x86-64 20 → 24 B (alinhamento 4).

### 3.2 `m52_advanced.cpp` (as DUAS cópias, byte-idênticas) — lane `avr-coder`

Linhas referem-se ao HEAD `9b86964`.

**(a) `m52AdvInit()` L22–33:** adicionar `m52State.xtauRemNum = 0;`.

**(b) Bypass L250–254:** adicionar `m52State.xtauRemNum = 0;`.

**(c) L260 (F1):** **remover** `if (dtMs == 0U) { return basePw_us; }`. (`firstStart` implica `dtMs = 20`, logo `dtMs == 0 ⇒ !firstStart`.)

**(d) X/τ inválidos L273–278:** adicionar `m52State.xtauRemNum = 0;`.

**(e) Ramo seco L290–302:** substituir a condição e zerar o resto:
```c
  if (basePw_us == 0U) {
    // DFCO / overrun fuel cut: decay residual wall puddle cleanly toward zero
    if ((dtMs != 0U) && (m52State.xtauPuddle_us > 0)) {
      ... (corpo uint32 da Onda 1 inalterado: clamp 6e6, puddleU, dryEvap, piso 1) ...
    }
    m52State.xtauRemNum      = 0;
    m52State.xtauLastCorrPct = 0;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_XTAU_ACTIVE);
    return 0U;
  }
```
Com `dt == 0` o filme não decai (sem dupla secagem no mesmo ms); retorno continua `0` (I2).

**(f) `firstStart` L307–312:** adicionar `m52State.xtauRemNum = 0;` junto da re-inicialização do puddle.

**(g) Integrador L332–336 (F5 + M2):** substituir por:
```c
  if (dtMs != 0U) {
    int32_t deposited_us = (reqInj * (int32_t)xPct) / 100L;
    int32_t num = ((deposited_us - evap_us) * (int32_t)dtMs) + (int32_t)m52State.xtauRemNum;
    int32_t dM  = num / (int32_t)cycleMs;
    m52State.xtauRemNum = (int16_t)(num - (dM * (int32_t)cycleMs));   // |rem| < cycleMs <= 300
    m52State.xtauPuddle_us += dM;
    if (m52State.xtauPuddle_us < 0)        { m52State.xtauPuddle_us = 0;        m52State.xtauRemNum = 0; }
    if (m52State.xtauPuddle_us > 6000000L) { m52State.xtauPuddle_us = 6000000L; m52State.xtauRemNum = 0; }
  }
```
Linhas L338–345 (`corrPct`, flag ACTIVE, clamp 65000, return) **inalteradas** — executam também com `dt == 0`.

**Nada mais muda.** `m52XTauFuelHook`, `speeduino.ino`, `globals.h`, `.ini`, `copilot/`, `engineProtection.cpp`, `corrections.cpp` intocados.

### 3.3 Edições de espelho em lockstep (obrigatórias NO MESMO estágio `code`, lane `avr-coder`)

Sem elas os Gates 3/4 do `gate-runner` quebram antes do estágio `sil`:

| Arquivo | Edição | Motivo |
|---|---|---|
| `speeduino-m52-adv/test/test_m52_perf/test_m52_perf.cpp:74` | `TEST_ASSERT_EQUAL_UINT(20, …)` → `22` | assert de layout no simavr (Gate 4) |
| `scripts/gates/gate3_sil_replay.py` `M52AdvStateC._fields_` | acrescentar **por último** `("xtauRemNum", ctypes.c_int16),` | `sil_get_state()` faz `*out = m52State`; buffer `ctypes` menor que o struct host (24 B) ⇒ **escrita fora do buffer** (corrupção de heap silenciosa) |

Exceção explícita à regra "gates só pelo `sil-eng`": é espelho mecânico de layout, sem mudança de lógica/limiar. **@red-team deve auditar este diff de gate.**

---

## 4. Matemática de ponto fixo

### 4.1 Integrador exato (M1)
Por chamada com `dt > 0` e `rpm` constante (`cycleMs = C`):
```
num_k     = (dep_k − evap_k) · dt_k + r_k
dM_k      = trunc(num_k / C)                 (C99: truncamento em direção a 0)
r_{k+1}   = num_k − dM_k · C                 (mesmo sinal de num_k, |r| < C)
P_{k+1}   = P_k + dM_k
```
Identidade de conservação (sem clamps): `(P_K − P_0)·C + (r_K − r_0) = Σ (dep_k − evap_k)·dt_k` **exatamente**. Nenhuma fração de µs é descartada → banda morta eliminada; erro do filme `< 1 µs`. Se `rpm` muda entre chamadas, o resto (`|r| < C_antigo ≤ 300`) é reinterpretado em `C_novo`: erro ≤ 1 µs por mudança, sem acúmulo.

Faixas (pior caso):
- `deposited ≤ reqInj·80/100`, `reqInj ≤ upperLim ≤ 65000·355/100 = 230 750` → `dep ≤ 184 600`; `evap ∈ [0, 10⁶]`.
- `(dep − evap)·dt ∈ [−5,0·10⁸, +9,3·10⁷]` (`dt ≤ 500`); `+ r` (`|r| < 300`) → cabe em `int32` (±2,147·10⁹).
- `|dM·C| ≤ |num|` → sem overflow; cast `(int16_t)` seguro porque `|r| < C ≤ 300`.
- Nenhum produto em `int` 16-bit: todos os operandos já `int32_t`.

### 4.2 Convergência estacionária (verificação analítica)
Malha fechada: `dP/dt = −P / τ'` + const, com `τ' = τ · (100 − X)/100`. Ex.: CLT 85 °C (X = 36, τ₁₀ = 42), 900 RPM (`rpmMult = 119` na cfg de bench, interp inteira) → `τ = 499 ms`, `τ' ≈ 319 ms`; base 2000 µs → `P* = dep·τ/C = 720·499/133 ≈ 2701 µs`, correção estacionária → **0 %**. Após 5τ' ≈ 1,6 s, `|corr| ≤ 1 %` para qualquer `dt ∈ {1,2,5,10} ms` (antes: +6,6 % / +3,3 % dependentes de dt).

### 4.3 `dt == 0` (M2)
`evap = P·C/τ` e `reqInj` calculados do filme atual; integrador pulado; `P`, `r`, `xtauLastMs` inalterados; `xtauLastCorrPct`/`ACTIVE` atualizados normalmente; retorno ∈ `[lowerLim, upperLim]`. Chamadas repetidas com as mesmas entradas no mesmo ms são **idempotentes**.

---

## 5. Invariantes (adicionais a I1–I11)

- **W2-I1** `|xtauRemNum| ≤ 299` sempre; `xtauRemNum == 0` após `m52AdvInit`, bypass, X/τ inválidos, ramo seco, `firstStart` e qualquer clamp do puddle.
- **W2-I2** `dt == 0` ⇒ `xtauPuddle_us`, `xtauRemNum`, `xtauLastMs` inalterados no ramo abastecido; `xtauPuddle_us` e `xtauLastMs` inalterados no ramo seco.
- **W2-I3** Ramo abastecido com `dt == 0` retorna valor ∈ `[lowerLim, upperLim]` (nunca a base "crua" quando a correção ≠ 0).
- **W2-I4** Conservação exata §4.1 com rpm constante e sem clamps.
- **W2-I5** Bypass (0x00/0xFF/NULL/flag off/bins inválidos/RPM<400) continua bit-idêntico (I5) e zera `xtauRemNum`.
- **W2-I6** `m52XTauFuelHook` e `PW()` com contrato da Onda 1 inalterado (I1–I3): DFCO ⇒ 0, máscara ⇒ base sem correção, injeção bloqueada por `fuelChannelsOn`.
- Segurança do motor inalterada: `Fuel Only`, Soft 6650 / Hard 6800 / Hyst 120, TPS failsafe, `pinCoil1..6` 6+3, `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, `-O2`, `-DM52_DISABLE_SERIAL3=1`.

---

## 6. Orçamento de recursos

| Recurso | Δ esperado | Limite |
|---|---|---|
| SRAM estática | **+2 B** (`m52State` 20 → 22 B; total 7 490 → 7 492 B; livre 700 B) | ≤ 7 520 B; ≥ 672 B livres; warn > +8 B; `m52State ≤ 32 B` |
| Flash | +40…+100 B | ≤ 228 556 B |
| `m52ApplyXTau` (abastecido, dt > 0) | +1 mul 32-bit + sub (~50 ciclos ≈ +3 µs); mesmo nº de divisões (a de `dM` é reaproveitada) | ≤ 650 µs; regressão ≤ 15 % |
| `m52ApplyXTau` (dt == 0) | passa de early-return (~5 µs) a cálculo completo **sem** a divisão de `dM` (≤ custo abastecido) | pior caso de loop **não aumenta** (já orçado pelo caminho abastecido) |
| ABI Page 15 / LiveData / `.ini` | **0** (estado é só RAM; LiveData 130..133 lê campos por nome em `logger.cpp:178–181`) | Gate 2 sem diff |

---

## 7. Testes obrigatórios (lista fechada)

### 7.1 `sil-eng` — `tests/test_m52_advanced.cpp` (host, UBSan fatal)
| ID | Cenário | Critério |
|---|---|---|
| W2-T1 | cfg default, CLT 85, 900 RPM, `base = 2000`, após DFCO até `P = 0`; 3 s abastecido com `dt = 1` e `dt = 2` | `|xtauLastCorrPct| ≤ 1` ao final (antes do fix: +6/+3) |
| W2-T2 | Tip-out sem DFCO: equilíbrio em `base = 6000` → `base = 2000` por 3 s, `dt = 1` | `|corr| ≤ 1` ao final; nunca abaixo de `−maxCut` |
| W2-T3 | Conservação: 2500 RPM, 500 chamadas `dt ∈ {1..3}`, sem clamps, base variando | identidade §4.1 exata a cada passo (white-box recomputando `evap/reqInj/dep`) |
| W2-T4 | Independência de dt: mesmo perfil de 3 s com `dt ∈ {1,2,5,10}` | `|corr_final| ≤ 1` em todos; `|P_final(dt) − P_final(1)| ≤ 1 % de P_final(1)` |
| W2-T5 | F1: após 100 chamadas abastecidas com `|corr| ≥ 2 %`, chamada com `dt = 0` | retorno ≠ base crua, ∈ clamps; `P/rem/lastMs` inalterados; 2ª chamada `dt = 0` idêntica (idempotente) |
| W2-T6 | Ramo seco com `dt = 0` | retorna 0; `P` e `lastMs` inalterados; `rem == 0` |
| W2-T7 | `rem` reset: init, bypass (0x00, 0xFF, NULL, flag off, bins inválidos, RPM<400), X/τ inválido, seco, `firstStart`, clamp 0 e 6e6 | `rem == 0` |
| W2-T8 | Fuzz 120k da Onda 1 estendido: assert `|rem| ≤ 299` + W2-I2 em toda chamada `sameMs` | 0 falhas, 0 UBSan |
| W2-T9 | Regressão: suíte completa da Onda 1 (T1–T13 + fuzz + source guard) | verde; atualizar `xtauStateEqual` para incluir `xtauRemNum` |
| W2-T10 | Gate 3 replay nos 5 `.mlg` | PASS; mediana de `|corr|` em regime ≤ valor do HEAD `9b86964` (reportar ambos) |

### 7.2 `sil-eng` — T14 em `speeduino-m52-adv/test/test_m52_perf/test_m52_perf.cpp` (simavr 16 MHz, Gate 4)
Mesma `s_cfg` de bench; `ITERS = 100`; acumular saída em `acc` (evitar DCE):
| Métrica `M52_PERF` | Preparação | Laço cronometrado |
|---|---|---|
| `m52XTauFuelHook` | `m52AdvInit()`; `nowMs = 9000` | `nowMs += 20`; base alterna 3100/6200; `rpm = 1200 + i·40`; `allFuelOff = false`; CLT 85 |
| `m52XTauFuelHook_dry` | 100 chamadas abastecidas (base 4500, 3200 RPM, `nowMs += 20`) | `nowMs += 2`; base 0; `allFuelOff = false`; 3200 RPM; após o laço `TEST_ASSERT(m52State.xtauPuddle_us > 0)` (garante que a divisão de secagem executou) |
| `m52XTauFuelHook_dt0` | idem prefill | `nowMs` **constante**; base 4500; 3200 RPM |

Asserção relacional determinística (simavr é cycle-accurate): `total_dry_us < total_fuelled_us`.

### 7.3 `sil-eng` — `scripts/gates/perf_baseline.json` (sinalizar **@red-team**)
Adicionar em `hard_max_us_per_call`: `"m52XTauFuelHook": 660.0`, `"m52XTauFuelHook_dry": 450.0`, `"m52XTauFuelHook_dt0": 660.0`. **Não** afrouxar nenhum teto existente. `baseline_us_per_call` só via `--update-baseline` após Gate 4 verde.

### 7.4 Gates
`gate1` (Δ SRAM = +2 B esperado, sem warn), `gate2` (sem diff ABI), `gate3`, `gate4` — todos PASS; espelhos `firmware/` ≡ `speeduino-m52-adv/speeduino/` byte a byte. Validação final apenas em bancada (Ardu-Stim/JimStim + TunerStudio), nunca no veículo.

---

## 8. Fora de escopo (não implementar)
- F2 (seco + `firstStart`) — aceito, ver §1.
- Rolling cut parcial com modelo de filme único (F3 da Onda 1).
- Recalibração de AE vs X-Tau (F4 da Onda 1) — documentação de acerto.
- Regeneração de `patches/speeduino_202501.7_m52_v3.patch` e `dist/*.hex` — onda de release.
