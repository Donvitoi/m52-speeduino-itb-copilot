# Spec — `w10_simavr_full_ecu_suite` (Onda 10/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **Rev. A1** (REJECT `sil-eng` #125: bypass do rev limiter não-upstream por arredondamento de `div100`)
**PRODUCTION_CODE_CHANGE: YES (A1)** — somente `speeduino-m52-adv/speeduino/engineProtection.cpp` e `corrections.cpp` (§2.6); `m52_advanced.*`, `firmware/` e limites inalterados.
**BUILD_CONFIG_CHANGE:** `speeduino-m52-adv/platformio.ini` (novo env) — lane `avr-coder`.
**TEST/GATE CHANGE:** nova suíte `speeduino-m52-adv/test/test_m52_integration/`, `scripts/gates/gate4_simavr_cycles.py`, `scripts/gates/perf_baseline.json` — lane `sil-eng` (**@red-team audita** os dois arquivos de gate).
**Base:** HEAD `f1ce8a9` (Onda 9).

---

## 1. Achados de auditoria

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **S1** | `platformio.ini:11–16, 35–49`; `gate4_simavr_cycles.py:24` | **Alta (validade do gate)** | O Gate 4 roda em `env:megaatmega2560_sim_unittest`, que herda `-O3 -ffast-math -funroll-loops` e **não** define `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, `M52_ADV_FORK`, `M52_DISABLE_SERIAL3`. Produção (`env:m52_pazi88_mega2560`, L194–201) usa `-O2`. Todos os µs/ciclos e tetos de `perf_baseline.json` foram validados com **flags diferentes da produção** (código desenrolado/mais rápido), e nenhum hook `#if defined(M52_ADV_FORK)` do core é compilado no simavr. |
| **S2** | `test/test_fuel/test_PW.cpp`, `test/test_init/*` | Alta | `PW()` com hook X-Tau/máscara (Onda 1), `getVE1()`/`getAdvance1()` ITB (Onda 4), `checkRevLimit()` + interlock (Onda 6), polaridade de boot das bobinas e BMW PnP em EEPROM virgem (Onda 8), `freeRam()` high-water (Onda 8) **nunca executaram em AVR real** — só modelos host + guardas de texto (registrado pelo `sil-eng` em #82, #97, #106, #115). |
| **S3** | `gate4_simavr_cycles.py:46–48` | Média | O Gate 4 só executa `test_m52_perf` (e `test_math` opcional). As suítes upstream relevantes (`test_fuel`, `test_init`, `test_schedules`, …) não rodam em nenhum gate. |
| **S5 (A1)** | `engineProtection.cpp:35, 52–54`; `corrections.cpp:892`; `maths.h:113` | **Média (bypass não transparente — viola W6-I3 / regra AVR §6)** | `RPMdiv100 = div100(RPM)` **arredonda** (`UDIV_ROUND_CLOSEST`, `(n+50)/100`). O upstream corta/limita a partir de `limite·100 − 50 rpm` (ex.: `HardRevLim=68` ⇒ corte em **6750**; `SoftRevLim=66` ⇒ soft em 6550; Coolant `RPMdiv100 > L` ⇒ `RPM ≥ L·100+50`). Com o Bit 7 desligado / Page 15 0x00/0xFF o fork compara RPM exato (`m52EvalHardRevCut` bypass `rpm >= hardLimRpm`, soft `RPM >= effSoftLimRpm`, Coolant `(L+1)·100`) ⇒ corte **50 rpm mais tarde** que o stock. Prova AVR: `test_m52i_I5_rev_bypass_upstream` (RPM 6750: upstream 1, fork 0) e 3 testes upstream de `test_ign` (`test_correctionSoftRevLimit_*`). O modelo host da Onda 6 usava `rpm/100` (floor) e não pegou. Com Bit 7 ligado (tunes 6650/6800/6680) nada muda. |
| **S4** | — | Média | Não existe medição de profundidade de pilha em AVR para os caminhos do loop (invariante `freeRAM ≥ 250 B`); a Onda 8 só mediu boot ocioso (pico ≈ 121 B, `sil-eng` #106). |

Fato de build verificado: sob `UNIT_TEST` (definido pelo runner de testes), `setup()/loop()` de `speeduino.ino` ficam fora, mas `PW()`, `getVE1()`, `getAdvance1()` (após `#endif //Unit test guard`, L1218), `checkRevLimit()`, `initialiseAll()`, `setPinMapping()`, `freeRam()`/`m52PaintFreeRam()` são compilados ⇒ testáveis. `SIMULATOR` não é usado em `speeduino/` (só nos testes). `LOG_ENTRY_SIZE` vale 1 sob `UNIT_TEST` (o `static_assert` da Onda 9 continua válido).

---

## 2. Mudanças

### 2.1 `platformio.ini` — `avr-coder` (adicionar após `[env:m52_pazi88_mega2560]`, sem tocar nos envs existentes)
```ini
; Exact production flags of the Pazi88 MS41 build, executed on simavr (ATmega2560 @ 16 MHz) for Gate 4.
[env:m52_pazi88_mega2560_sim_unittest]
extends = env:megaatmega2560_sim_unittest
build_unflags = -Os
build_flags = -DUSE_LIBDIVIDE -O2 -fshort-enums -Wall -Wextra -std=c99 -DINJ_CHANNELS=6 -DIGN_CHANNELS=3 -DM52_ADV_FORK=1 -DM52_DISABLE_SERIAL3=1
```
Herdados de `megaatmega2560_sim_unittest`/`megaatmega2560`: `build_src_flags` (`-DSIMULATOR`), `build_type = test`, `platform_packages = tool-simavr`, `test_testing_command` (usa `${this.__env__}` ⇒ ELF do novo env), `test_build_src = yes`, `test_ignore`, `lib_deps`, `test_speed`. `build_flags` **substitui** o `-O3 -ffast-math -funroll-loops` da base. Critério do `avr-coder`: `pio test -e m52_pazi88_mega2560_sim_unittest -f test_m52_perf` compila e termina no simavr; flags efetivas (`pio run -e … -v`) contêm exatamente as da produção + `-DSIMULATOR`.

### 2.2 Nova suíte `test/test_m52_integration/` — `sil-eng`
Arquivos novos (Unity, mesmo padrão de `test_m52_perf`: `setup()` → `UNITY_BEGIN/END` → `#if defined(SIMULATOR) cli(); sleep_cpu()`), compilando contra o firmware real. Cada teste com nome `test_m52i_*`:

| ID | Cenário (executa código de produção real no AVR) | Critério |
|---|---|---|
| **I1** `PW()` DFCO | `configPage15` M52 com X-Tau ON (cfg dos tunes), `fuelChannelsOn = 0xFF`, `maxInjOutputs = 3`; `PW(req, VE, MAP, corrections = 0, injOpen = 1000)` | `== 0` (I1 Onda 1); puddle não cresce |
| **I2** `PW()` corte por máscara | `fuelChannelsOn = 0`, mesmos insumos com `corrections = 100` | `== PW()` da mesma entrada com X-Tau OFF (base sem correção + `injOpen`); puddle decresce entre chamadas espaçadas por `delay(2)` |
| **I3** `PW()` normal/WOT/limites | VE 100, MAP 100, `corrections` {100, 511, 512, 1023, 1024, 1500}, `injOpen` {0, 1000, 2000}; X-Tau OFF | resultado ≤ 65 535, ≥ `injOpen` quando `intermediate > 0`; sem regressão vs `test_PW` |
| **I4** `getVE1()` ITB | `fuelTable` preenchida (helper de `test_tables`/`test_fuel`); flag ITB ON/OFF | ON ⇒ `currentStatus.fuelLoad == m52CalcITBLoad(M52_CFG, MAP, baro, RPM, TPS)` e `m52State.itbLoad` igual; OFF ⇒ `fuelLoad == MAP`; Bit 6 ON ⇒ `getAdvance1()` usa `ignLoad == itbLoad` |
| **I5** `checkRevLimit()` + interlock | `engineProtectType = FUEL`, `hardRevMode = FIXED`, `HardRevLim = 68`, `SoftRevLim = 66`, `SoftLimMax = 10`, Bit 7 ON (fine 5, hyst 12); sequência de RPM 6750, 6800, 6720, 6681, 6680, 200 (`RPMdiv100` coerente) | `HRDLIM` = 0,1,1,1,0,0; Bit 7 OFF ⇒ expressão upstream (Onda 6 W6-I3) em ≥ 20 pontos; `m52CatalystSafeProtectType(PROTECT_CUT_IGN) == PROTECT_CUT_FUEL` |
| **I6** Boot de pinos (Onda 8) | `prepareForInitialiseAll(31)` (de `test_init`), `sparkMode = IGN_MODE_WASTEDCOP`, `nCylinders = 6`, `IgInv` ∈ {`GOING_LOW`, `GOING_HIGH`} → `initialiseAll()` | pinos 40,38,52,48,36,34: bit DDR = 1 e bit PORT = (GOING_HIGH ? 1 : 0); injetores 8,9,10,11,12,50: DDR = 1, PORT = 0; `ignitionSchedule1..3.pStartCallback == beginCoil1and4Charge/2and5/3and6`; schedules 4..6 = `nullCallback` |
| **I7** EEPROM virgem (Onda 8 H3) | `configPage2.pinMapping = 255` (sem `prepareForInitialiseAll`) → `initialiseAll()` | `pinCoil1 == 40` e `pinInjector6 == 50` (BMW PnP) |
| **I8** `m52XTauFuelHook` paridade | sequência determinística T1/T4 da Onda 1 (regime → DFCO 2 s → tip-in), `nowMs` sintético | saídas **idênticas** aos valores dourados gerados pelo host (`tests/test_m52_advanced.cpp` imprime a tabela; colar como array `PROGMEM` no teste AVR) |
| **I9** `freeRam()` high-water | `m52PaintFreeRam()` no início do `setup()` do teste; registrar `SP` de referência | após recursão `noinline` consumindo ≥ 200 B: queda ≥ 200 e monotônico |
| **I10** Pilha do caminho de loop (S4) | Após I1–I8, chamar em sequência (mesma profundidade do loop): `correctionsFuel()`, `getVE1()`, `getAdvance1()`, `PW()`, `checkRevLimit()`; depois medir `usado = SP_ref − endereço_do_byte_pintado_mais_baixo_tocado` | imprimir linha `M52_STACK used=<bytes> ref_sp=<hex>`; **usado ≤ 450 B** (= 700 B livres de produção − 250 B de margem do invariante) |

Restrições: a suíte não pode alterar código de `speeduino/`; usa apenas APIs públicas/`TESTABLE_*`; tabelas grandes em `PROGMEM`.

### 2.3 `scripts/gates/gate4_simavr_cycles.py` — `sil-eng` (**@red-team**)
1. `ENV_NAME = "m52_pazi88_mega2560_sim_unittest"`.
2. Filtros padrão: `test_m52_perf`, `test_m52_integration`, `test_fuel`, `test_init`, `test_schedules`. Novo `--full` acrescenta `test_schedule_calcs`, `test_math`, `test_tables`, `test_sensors`, `test_ign`, `test_decoders`. `--with-core-math` mantido como alias de `test_math`.
3. Falha se qualquer suíte falhar, se nenhuma métrica `M52_PERF` aparecer, se a linha `M52_STACK` faltar, ou se `used > 450`.
4. Regras de baseline: tetos absolutos (`hard_max_us_per_call`) **inalterados**; regressão % comparada a `baseline_us_per_call` **medido no novo env**.

### 2.4 `scripts/gates/perf_baseline.json` — `sil-eng` (**@red-team**)
- Rodar uma vez `gate4 --update-baseline` no novo env (só grava se nenhum teto absoluto for violado) e registrar no `policy_note`: `"Baseline re-anchored at production flags (-O2, M52_ADV_FORK, 6/3 ch) in Wave 10; previous numbers were -O3 -funroll-loops."`; acrescentar `"env": "m52_pazi88_mega2560_sim_unittest"`.
- **Se algum benchmark a `-O2` exceder o teto absoluto**, NÃO elevar o teto: postar `@coordinator [REJECT]`/escalar ao `@architect` com os números (é custo real de produção fora do orçamento).

### 2.6 (A1) Correção S5 — bypass literal upstream sobre `RPMdiv100` — `avr-coder`

**`engineProtection.cpp` — `HARD_REV_FIXED`** (substitui o `if` M52 atual, L32–38):
```c
#if defined(M52_ADV_FORK)
      uint16_t hardLimRpm = (uint16_t)configPage4.HardRevLim * 100U;
      uint16_t effSoftLimRpm = m52GetEffectiveSoftRevLim(M52_CFG, (uint16_t)configPage4.SoftRevLim * 100U);
      const bool m52Hyst  = m52RevHystEnabled(M52_CFG);
      const bool m52Latch = m52EvalHardRevCut(M52_CFG, currentStatus.RPM, hardLimRpm);   // bypass: only clears latch/flag
      if ( m52Hyst
             ? ( m52Latch || ((configPage4.SoftLimMax > 0U) && (softLimitTime >= configPage4.SoftLimMax) && (currentStatus.RPM >= effSoftLimRpm)) )
             : ( (currentStatus.RPMdiv100 >= configPage4.HardRevLim) || ((softLimitTime > configPage4.SoftLimMax) && (currentStatus.RPMdiv100 >= configPage4.SoftRevLim)) ) )
#else
```
**`engineProtection.cpp` — `HARD_REV_COOLANT`** (substitui o bloco `m52CoolLimRpm` da Onda 6):
```c
#if defined(M52_ADV_FORK)
      const bool m52Hyst  = m52RevHystEnabled(M52_CFG);
      const bool m52Latch = m52EvalHardRevCut(M52_CFG, currentStatus.RPM, (uint16_t)((uint16_t)currentLimitRPM * 100U));
      if ( m52Hyst ? m52Latch : (currentStatus.RPMdiv100 > currentLimitRPM) )
#else
```
**`corrections.cpp` `correctionSoftRevLimit()` L892:**
```c
    if ( m52RevHystEnabled(M52_CFG) ? (currentStatus.RPM >= effSoftLimRpm)                       //Fine 10 RPM Softcut limit (e.g., 6650 RPM)
                                    : (currentStatus.RPMdiv100 >= configPage4.SoftRevLim) )      //bypass: upstream literal (rounded RPMdiv100)
```
Notas: com Bit 7 ligado o comportamento é **bit-idêntico** ao HEAD (latch em RPM exato 6800/6680, soft 6650). Em bypass as três decisões passam a ser as expressões upstream literais (mesma variável `RPMdiv100` arredondada), e `m52EvalHardRevCut` continua sendo chamado só para limpar latch/flag (sem efeito na decisão). `speeduino.ino:807` (`RPM > maxAllowedRPM`) já é upstream. W6-I1/I2/I4/I5 inalterados; W6-I3 passa a valer de fato.

### 2.5 Suítes upstream sob flags de produção
Falhas de `test_fuel`/`test_init`/`test_schedules` sob `M52_ADV_FORK` + 6/3 canais devem ser triadas pelo `sil-eng`:
- **Divergência intencional do fork** (ex.: clamp de base X-Tau em 65 000 µs antes de `injOpen`, Onda 1; filtro TPS gated, Onda 3; bypass de rev limiter, Onda 6): ajustar **apenas** a expectativa do teste sob `#if defined(M52_ADV_FORK)`, com comentário citando a spec/invariante. Proibido apagar/desabilitar teste.
- **Comportamento incorreto**: `@coordinator [REJECT] … -> code:<onda responsável>` com prova (teste, linha, valor).

---

## 3. Invariantes

- **W10-I1** Gate 4 executa com as **mesmas flags de compilação da produção** (+ `-DSIMULATOR`), verificado pelo log `-v`.
- **W10-I2** Todo hook `M52_ADV_FORK` coberto por I1–I9 executa em AVR (simavr) a cada Gate 4.
- **W10-I3** Pilha usada no caminho de loop medido ≤ 450 B (margem ≥ 250 B sobre os 700 B livres da produção).
- **W10-I4 (A1)** Únicos fontes de firmware alterados: `engineProtection.cpp` e `corrections.cpp` (§2.6); SRAM de produção idêntica ao HEAD (7 492 B), Flash ± dezenas de bytes.
- **W10-I6 (A1)** Bit 7 off / Page 15 0x00/0xFF/NULL ⇒ `HRDLIM` e `SFTLIM` == upstream `202501.7` (com `RPMdiv100 = div100(RPM)` arredondado) para todo RPM 0..25 500 em passo de 1 rpm, modos Fixed e Coolant; Bit 7 on ⇒ idêntico ao HEAD `f1ce8a9`.
- **W10-I5** Tetos absolutos de ciclos não são afrouxados; baseline % re-ancorado só no env de produção.

## 4. Orçamento
Produção: **0 B SRAM, 0 B Flash** (nenhum fonte muda). Gate 4: tempo de execução maior (5 suítes por padrão); `--full` para auditorias de release.

---

## 5. Testes obrigatórios / critérios de aceite (lista fechada)

| ID | Responsável | Critério |
|---|---|---|
| W10-T1 | avr-coder | Env §2.1 compila e roda `test_m52_perf` no simavr; `-v` mostra flags de produção |
| W10-T2 | sil-eng | I1–I10 PASS em `m52_pazi88_mega2560_sim_unittest` |
| W10-T3 | sil-eng | `test_fuel`, `test_init`, `test_schedules` PASS no novo env (com triagem §2.5 documentada no post) |
| W10-T4 | sil-eng | `--full` executado uma vez e resultado reportado (falhas fora do conjunto padrão: triagem §2.5; não bloqueiam se forem divergências documentadas) |
| W10-T5 | sil-eng | `perf_baseline.json` re-ancorado (§2.4) com os números `-O2` publicados no post; nenhum teto absoluto violado (ou escalado) |
| W10-T6 | sil-eng | `M52_STACK used` publicado; ≤ 450 B |
| W10-T7 | sil-eng | Host (Gate 3): imprime/gera a tabela dourada de I8 e guarda de texto que `gate4_simavr_cycles.py` usa `ENV_NAME = "m52_pazi88_mega2560_sim_unittest"` e o conjunto padrão de filtros |
| W10-T9 (A1) | sil-eng | `test_m52i_I5_rev_bypass_upstream` PASS (varredura 6000..7000 rpm passo 1, Fixed/Coolant, soft) e os 3 testes `test_ign` `test_correctionSoftRevLimit_*` PASS no novo env; modelo host W6-T3 corrigido para `(rpm+50)/100` + guardas de texto dos 3 blocos da §2.6 |
| W10-T8 | gate-runner/red-team | Gates 1–4 PASS; Gate 1 sem diff de memória vs HEAD |

## 6. Fora de escopo
- Loop principal completo (`loop()`) com decoder/trigger simulado e ISRs de ignição/injeção dirigidas por sinal de roda fônica no simavr → possível onda futura (exige harness de estímulo de pinos).
- Correções de firmware: qualquer defeito encontrado volta para a onda responsável via REJECT.
