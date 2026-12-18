# Spec — `w06_rev_limiter_catalyst` (Onda 6/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES** (`m52_advanced.h` espelhado, `engineProtection.cpp`, `speeduino.ino`; `m52_advanced.cpp` **inalterado**)
**Base:** HEAD `8b61102` (Onda 5). Invariantes das Ondas 1–5 continuam obrigatórios.
**Regra AVR §6:** esta onda toca `engineProtection.cpp` e o caminho do rev limiter ⇒ testes de regressão explícitos nos **Gates 3 e 4** obrigatórios (§7). Os limites **não mudam**: Soft 6650 / Hard 6800 / Hyst 120 (libera ≤ 6680), `Fuel Only`.

> Nota de nomenclatura: o "Módulo 6" não tem função `m52RevLimitCheck`; ele é composto por `m52RevHystEnabled()`, `m52GetEffectiveSoftRevLim()` e `m52EvalHardRevCut()` (`m52_advanced.cpp:148–153, 447–479`) + hooks em `engineProtection.cpp:checkRevLimit()`, `corrections.cpp:correctionSoftRevLimit()` e `speeduino.ino:799–920`.

---

## 1. Contexto real (todos os tunes)

`engineProtectType="Fuel Only"`, `hardCutType="Full"`, `hardRevMode="Fixed"`, `SoftRevLim=6600`, `m52SoftLimFineRpm=50` (⇒ 6650), `hardRevLim=6800`, `m52RevLimHystRpm=120`, `SoftLimMax=1,0 s` (10 ticks @ 10 Hz), `SoftLimitMode=Relative`, `SoftLimRetard=6°`, `crankRPM=400`, DFCO 1500/200 rpm; proteções óleo/AFR/boost **Off**; `engineProtectMaxRPM=1600`.

Fluxo por loop (dentro de `hasSync && RPM > 0`): `RPMdiv100 = div100(RPM)` (`:158`) → … → `PW()` (lê `fuelChannelsOn` do loop anterior, Onda 1) → `checkRevLimit()` (`:799`) → `maxAllowedRPM` (protect/launch/flat-shift) → corte `Full` (`:806–836`) ou `Rolling` (`:837–909`) ou liberação (`:910–920`) → agendamento só com `BIT_CHECK(fuelChannelsOn, …)` (`:924+`).

## 2. Achados de auditoria

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **R1** | `speeduino.ino:813, 856` | **Alta (catalisador)** | Nada impede `engineProtectType = "Spark Only"` (TS, Co-Pilot ou EEPROM): no corte `Full` vira `ignitionChannelsOn = 0` com combustível **ainda injetado** ⇒ mistura crua queimando no catalisador (derretimento). O mesmo caminho serve rev limiter, limite por CLT, launch, flat-shift e proteções óleo/AFR/boost. "Fuel Only" e "Both" são seguros (sem combustível não queimado); só "Spark Only" é destrutivo. |
| **R2** | `engineProtection.cpp:37`/`35`, `speeduino.ino:807` | Média (bypass não transparente) | Com o módulo M52 **desabilitado** (flag Bit 7 off, EEPROM Page 15 0x00/0xFF/NULL) o caminho `M52_ADV_FORK` não reproduz o upstream: (a) temporizador do soft limit usa `SoftLimMax > 0 && softLimitTime >= SoftLimMax` (upstream: `softLimitTime > SoftLimMax`, que nunca é verdadeiro porque `correctionSoftRevLimit` para de incrementar em `SoftLimMax`), e o `|| HRDLIM` em `:807` transforma esse indicador em **corte efetivo** — ativa um corte que o upstream não faz; (b) `HARD_REV_COOLANT`: `m52EvalHardRevCut(…, L·100)` em bypass devolve `RPM ≥ L·100`, upstream é `RPMdiv100 > L` (⇔ `RPM ≥ (L+1)·100`) ⇒ corta **100 rpm mais cedo**. Viola a regra AVR §6 (bypass 100 % transparente). |
| R3 | `engineProtection.cpp:35` | Info (aceito) | Corte por timeout do soft limit (≥ 6650 após 1 s) não tem histerese: alterna corte/retomada a cada loop em torno de 6650. Só combustível, corte `Full` completo por canal (sem pulso truncado) ⇒ inofensivo para catalisador/mistura. Mantido (já validado nas ondas v3). |
| R4 | `m52EvalHardRevCut` | Info (aceito) | Latch não é reavaliado quando `engineProtectType = Off` ou modo de rev ≠ Fixed/Coolant; `HRDLIM` é limpo no início de `checkRevLimit()` ⇒ sem corte; latch obsoleto se reabilitado acima de 6680 causa no máximo um corte até ≤ 6680. Sem ação. |

Auditado **sem defeito**:
- **Soft/Hard/Hyst:** `effSoft = 6600 + min(5·10, 90) = 6650`; trip `RPM ≥ 6800` (latch) **ou** `RPM > 6800` (`maxAllowedRPM`); liberação `RPM ≤ 6800 − min(12·10, 500) = 6680`; `uint16` sem overflow (`255·100 + 90`).
- **Stall/cranking:** latch só é avaliado com `sync && RPM > 0`; a 1ª avaliação após partida (RPM ≤ 400 ≤ 6680) zera o latch ⇒ nenhum corte residual no cranking; `HRDLIM` recalculado a cada loop; bloco de stall (`:175–190`) zera `fuelChannelsOn/ignitionChannelsOn`.
- **Fuel Only Full:** `fuelChannelsOn = 0`, ignição intocada (`:824–826`); liberação religa ambos após `StgCycles` (`:914–919`); X-Tau seca o filme durante o corte (Onda 1).
- **DFCO:** independente (TPS < 1 %, RPM > 1500); se ambos ativos, `PW()=0` e máscara 0 — sem conflito.
- **Soft limit** (`corrections.cpp:855–878`): com `Fuel Only` + Bit 7 aplica retardo relativo de 6° por até 1 s acima de 6650 (sem combustível cru; EGT sobe brevemente) — mantido.
- Proteções óleo/AFR/boost/CLT reduzem `maxAllowedRPM` e usam o mesmo `switch` (cobertas por R1).

---

## 3. Mudanças de código exatas — `avr-coder`

### 3.1 `m52_advanced.h` (DUAS cópias, byte-idênticas)
Após `M52_CT_MAX_RISE_C`:
```c
// Catalyst interlock: "Spark Only" (fuel still injected, burns in the catalyst) is never executed by this fork.
#define M52_PROTECT_CUT_IGN    1U         // must equal PROTECT_CUT_IGN  (globals.h)
#define M52_PROTECT_CUT_FUEL   2U         // must equal PROTECT_CUT_FUEL (globals.h)
static inline uint8_t m52CatalystSafeProtectType(uint8_t protectType) {
  return (protectType == M52_PROTECT_CUT_IGN) ? (uint8_t)M52_PROTECT_CUT_FUEL : protectType;
}
```
(Off/Fuel/Both passam inalterados. `m52_advanced.cpp` não muda.)

### 3.2 `speeduino.ino`

**(a) `setup()` L67–70** — ao lado do `static_assert` existente:
```c
  static_assert((PROTECT_CUT_IGN == M52_PROTECT_CUT_IGN) && (PROTECT_CUT_FUEL == M52_PROTECT_CUT_FUEL), "M52 catalyst interlock constants out of sync");
```

**(b) R2 — L806–810:**
```c
#if defined(M52_ADV_FORK)
      if( (configPage2.hardCutType == HARD_CUT_FULL) && ((currentStatus.RPM > maxAllowedRPM) || (m52RevHystEnabled(M52_CFG) && BIT_CHECK(currentStatus.status2, BIT_STATUS2_HRDLIM))) )
#else
```

**(c) R1 — L813** (`switch` do corte `Full`) e **L856** (`switch` do corte `Rolling`):
```c
#if defined(M52_ADV_FORK)
        switch(m52CatalystSafeProtectType(configPage6.engineProtectType))
#else
        switch(configPage6.engineProtectType)
#endif
```
(Indentação de cada local preservada. L890 compara com `PROTECT_CUT_BOTH`, que o interlock não altera — sem mudança.)

### 3.3 `engineProtection.cpp` — R2 (bypass transparente; com Bit 7 ligado a semântica M52 atual é **idêntica**)

**(a) `HARD_REV_FIXED`, L35** — substituir a condição `#if defined(M52_ADV_FORK)`:
```c
      if ( m52EvalHardRevCut(M52_CFG, currentStatus.RPM, hardLimRpm) ||
           ( m52RevHystEnabled(M52_CFG)
               ? ((configPage4.SoftLimMax > 0U) && (softLimitTime >= configPage4.SoftLimMax) && (currentStatus.RPM >= effSoftLimRpm))
               : ((softLimitTime > configPage4.SoftLimMax) && (currentStatus.RPMdiv100 >= configPage4.SoftRevLim)) ) )
```
(Em bypass `m52EvalHardRevCut` já devolve `RPM ≥ HardRevLim·100` ⇔ `RPMdiv100 ≥ HardRevLim` = upstream.)

**(b) `HARD_REV_COOLANT`, L49** — substituir:
```c
      uint16_t m52CoolLimRpm = m52RevHystEnabled(M52_CFG) ? (uint16_t)((uint16_t)currentLimitRPM * 100U)
                                                          : (uint16_t)(((uint16_t)currentLimitRPM + 1U) * 100U);   // bypass == upstream "RPMdiv100 > L"
      if(m52EvalHardRevCut(M52_CFG, currentStatus.RPM, m52CoolLimRpm))
```
(`currentLimitRPM ≤ 255` ⇒ `(255+1)·100 = 25 600 ≤ UINT16_MAX`.)

### 3.4 Não tocar
`m52_advanced.cpp` (funções do Módulo 6 inalteradas), `corrections.cpp` (soft limit), limites, `checkEngineProtect()`, `checkBoostLimit/OilPressure/AFR`, `pinCoil1..6`, `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, flags de build, `.ini`, `globals.h`, `copilot/`, tunes.

Justificativa do interlock incondicional (só depende de `M52_ADV_FORK`, não da Page 15): é intertravamento de hardware do fork (escape com catalisador, `AGENTS.md` §3), não "correção"; EEPROM 0x00 ⇒ `engineProtectType = Off`; 0xFF ⇒ `Both` — nenhum dos dois é afetado.

---

## 4. Tabela de comportamento

| Config | HEAD | Depois |
|---|---|---|
| Tunes atuais (Fuel Only, Bit 7 on) | Soft 6650 retardo ≤ 1 s → corte ≥ 6650 após 1 s; Hard ≥ 6800 latch → libera ≤ 6680 | **idêntico** |
| "Spark Only" (qualquer origem) | corta ignição, injeta combustível ⇒ catalisador | executa **Fuel Only** (ignição intocada, `fuelChannelsOn = 0`) |
| "Both" / "Off" | upstream | idêntico |
| Bit 7 off / Page 15 0x00/0xFF, modo Fixed | soft-timeout corta (não-upstream) | **upstream exato** (sem corte por timeout) |
| Bit 7 off, modo Coolant | corta em `RPM ≥ L·100` | upstream exato `RPM ≥ (L+1)·100` |
| Bit 7 on, modo Coolant | latch em `L·100` | idêntico |

---

## 5. Invariantes

- **W6-I1 (catalisador)** Em qualquer corte disparado por rev limiter/CLT/launch/flat-shift/proteções, `ignitionChannelsOn` **nunca** é zerado sem que `fuelChannelsOn` também esteja zerado no mesmo loop; com `engineProtectType ∈ {Spark Only, Fuel Only}` a ignição **nunca** é cortada pelo rev limiter.
- **W6-I2** Com Bit 7 ligado: `fuelChannelsOn == 0` ⇔ `RPM > maxAllowedRPM` ∨ latch (`≥ 6800` até `≤ 6680`) ∨ soft-timeout (`softLimitTime ≥ 10` ∧ `RPM ≥ 6650`) — exatamente o HEAD.
- **W6-I3** Com Bit 7 desligado ou Page 15 inválida: decisão de corte e `HRDLIM` **bit-idênticos** ao upstream `202501.7` para toda combinação (RPM, `softLimitTime`, `SoftLimMax`, `SoftRevLim`, `HardRevLim`, modo, `L`).
- **W6-I4** Latch zerado na 1ª avaliação com `RPM ≤ release`; nunca há corte por latch com `RPM ≤ 6680` (cranking/stall incluídos).
- **W6-I5** Limites (6650/6800/120), `Fuel Only`, soft retard, `m52_advanced.cpp` inalterados; zero SRAM nova, zero float; espelhos idênticos.

---

## 6. Orçamento

| Recurso | Δ |
|---|---|
| SRAM | **0 B** |
| Flash | +20…+80 B |
| Ciclos | +1 comparação inline por `switch` e 1 chamada `m52RevHystEnabled()` (~10 ciclos) por loop; `m52*` benchmarks inalterados (Gate 4 dentro dos tetos atuais) |
| ABI Page 15 / LiveData / `.ini` | 0 |

---

## 7. Testes obrigatórios — `sil-eng` (lista fechada)

### 7.1 Host `tests/test_m52_advanced.cpp` (Gate 3, UBSan fatal)
Modelo host **literal** de `checkRevLimit()` (Fixed/Coolant, branches M52 da §3.3) + do bloco de corte `Full`/`Rolling` de `speeduino.ino:799–920` (com `m52CatalystSafeProtectType`), alimentado pelas funções reais `m52EvalHardRevCut/m52GetEffectiveSoftRevLim/m52RevHystEnabled` e por um modelo de `softLimitTime` (incremento a 10 Hz até `SoftLimMax`, reset abaixo de 6650). Guarda de texto obriga o modelo a corresponder às linhas da §3.
| ID | Cenário | Critério |
|---|---|---|
| W6-T1 | Varredura de RPM 0→7200→0 em passos de 10 rpm, cfg dos tunes | soft retard ≥ 6650; corte após 10 ticks ≥ 6650; latch ≥ 6800; libera exatamente em 6680 (6681 ainda corta); `ignitionChannelsOn` nunca 0 |
| W6-T2 | R1: `engineProtectType` ∈ {Off, Spark, Fuel, Both} × Full/Rolling × rev/CLT/launch/flat-shift/protect | Spark ⇒ resultado **igual** a Fuel em todas as saídas; W6-I1 em todas |
| W6-T3 | R2 bypass: Bit 7 off e Page 15 0x00/0xFF/NULL; varrer RPM 0..25 500 × `softLimitTime` 0..255 × `SoftLimMax` 0..255 × `SoftRevLim/HardRevLim` {0,1,66,68,255} × Coolant `L` {0,50,68,255} | decisão de corte e `HRDLIM` == expressão upstream literal (`RPMdiv100 >= HardRevLim \|\| (softLimitTime > SoftLimMax && RPMdiv100 >= SoftRevLim)`; Coolant `RPMdiv100 > L`; `:809` `RPM > maxAllowedRPM`) |
| W6-T4 | W6-I2 com Bit 7 on: mesma grade | igual ao HEAD `8b61102` |
| W6-T5 | Stall/cranking: latch armado a 6800, perda de sync (RPM 0 sem avaliação), retorno em 200/400 rpm | 1ª avaliação libera; nenhum corte ≤ 6680 (W6-I4) |
| W6-T6 | `m52CatalystSafeProtectType(0..255)` | 1 → 2; demais inalterados |
| W6-T7 | Guardas de fonte | `static_assert` presente; `switch(m52CatalystSafeProtectType(configPage6.engineProtectType))` nos 2 locais sob `M52_ADV_FORK`; `:807` contém `m52RevHystEnabled(M52_CFG) &&`; ramos `#else` upstream intactos; `m52_advanced.cpp` sem diff; espelhos idênticos |
| W6-T8 | Regressão Ondas 1–5 (inclui testes de rev limiter existentes L373–404 e L3222–3223) | verde |

### 7.2 simavr `test_m52_perf.cpp` (Gate 4)
- **W6-T9** em `test_m52_avr_functional_sanity`: `m52CatalystSafeProtectType(1) == 2`, `(2) == 2`, `(3) == 3`, `(0) == 0`; sequência `m52EvalHardRevCut(&s_cfg, rpm, 6800)` para rpm 6750 → false, 6800 → true, 6720 → true, 6681 → true, 6680 → false, 200 → false (paridade AVR × host); `m52GetEffectiveSoftRevLim(&s_cfg, 6600) == 6650`.
- Tetos de ciclos atuais mantidos.

### 7.3 Gates / bancada
Gates 1–4 PASS (Δ SRAM 0 B). Bancada (Ardu-Stim + TunerStudio): varrer 6000→7000→6000 rpm com `Fuel Only` e confirmar injetores desligados ≥ 6800 até ≤ 6680, bobinas **sempre** pulsando; repetir com `Spark Only` selecionado no TS ⇒ bobinas continuam pulsando e injetores cortam (interlock); Bit 7 off ⇒ comportamento upstream. Nunca validar no veículo.

---

## 8. Fora de escopo
- R3 (histerese no corte por timeout do soft limit) e R4 (latch obsoleto ao reabilitar) — aceitos.
- Indicação na UI de que "Spark Only" foi convertido (exigiria bit novo no `.ini`) → Onda Co-Pilot/WebApp: bloquear seleção de "Spark Only" e alertar.
- Retardo do soft limit com catalisador (EGT) — calibração.
