# Spec — `xtau_dfco_hook` (Onda 1, branch `feat/xtau-dfco-fix`)

**Autor:** `architect` · **Status:** pronta para `avr-coder` · **Revisão obrigatória:** `triage` → `gate-runner` (Gates 1–4) → `sil-eng` → `red-team`
**Escopo:** firmware M52 v3 (`202501.7`), Pazi88 MS41 rev 1.3, ATmega2560 16 MHz, Wasted COP 6+3, escape com catalisador (`Fuel Only`).

---

## 1. Problema

`speeduino-m52-adv/speeduino/speeduino.ino`, `PW()` linhas 1276–1298:

```c
if (intermediate != 0) {
#if defined(M52_ADV_FORK)
  uint16_t baseFuelPw = (intermediate > 65000UL) ? 65000U : (uint16_t)intermediate;
  intermediate = m52ApplyXTau(M52_CFG, baseFuelPw, ...);
#endif
  intermediate += injOpen; ...
}
```

`m52ApplyXTau()` já possui o ramo de secagem (`basePw_us == 0` → decaimento do filme, retorna `0`), mas **nunca é chamado com 0**, porque o hook está dentro do `if (intermediate != 0)`. Há duas falhas distintas:

| # | Evento | Como o corte acontece hoje | Erro do modelo X-Tau |
|---|---|---|---|
| B1 | **DFCO** (`correctionDFCOfuel()==0` → `corrections=0` → `intermediate=0`) | `PW()` retorna 0 | Modelo congelado. DFCO < 500 ms: na saída o filme "molhado" obsoleto credita `evap_us` grande → `reqInj` **empobrece** exatamente quando a parede está seca → spike pobre/misfire → HC cru no catalisador. DFCO > 500 ms: `dtMs>500` → `firstStart` re-inicializa filme em regime → **sem enriquecimento de re-molhamento** no tip-in. |
| B2 | **Hard Fuel Cut / Rev Cut `Fuel Only`** (`fuelChannelsOn = 0`, linhas 807–836; também protect/launch/flat-shift) | `PW()` continua **≠ 0**; a injeção é bloqueada só pela máscara `fuelChannelsOn` (linha 924) | Modelo deposita combustível **fantasma** durante o corte → na liberação (6680 RPM) credita evaporação inexistente → empobrecimento na retomada. |

## 2. Solução (resumo)

1. Novo helper puro **`m52XTauFuelHook()`** em `m52_advanced.{h,cpp}` (espelhado), que alimenta o modelo com o combustível **efetivamente entregue** no loop.
2. Em `PW()`, o hook passa para **antes** do `if (intermediate != 0)`, recebendo um booleano "todas as saídas de combustível desligadas" derivado de `fuelChannelsOn` (estado do loop anterior).
3. Endurecimento obrigatório do ramo de secagem de `m52ApplyXTau()` contra overflow `int32` (latente, passa a ser exercitado com frequência).

Zero alteração de ABI, zero SRAM estática nova.

---

## 3. Mudanças de código (exatas)

### M1 — `m52_advanced.h` (ambas as cópias, idênticas)

Adicionar logo após a declaração de `m52ApplyXTau`:

```c
// X-Tau hook for PW(): feeds the wall-film model with the fuel ACTUALLY delivered this loop.
//  baseIntermediate_us : PW() 'intermediate' before injOpen/AE (us, uint32)
//  allFuelChannelsOff  : true when every active injector output is masked (hard fuel cut,
//                        engine protect, launch/flat-shift full cut) -- fuelChannelsOn of last loop
// Returns the wall-corrected base PW in us (WITHOUT injOpen), clamped to 65000.
//  - base == 0 (DFCO / full fuel cut)   -> film dries, returns 0 (caller must NOT add injOpen)
//  - allFuelChannelsOff && base > 0     -> film dries, returns base UNCORRECTED (injection is
//                                          blocked by fuelChannelsOn; upstream PW semantics kept)
//  - otherwise                          -> m52ApplyXTau(base)
uint16_t m52XTauFuelHook(const struct m52_adv_config_t *cfg, uint32_t baseIntermediate_us,
                         bool allFuelChannelsOff, int16_t cltC, uint16_t rpm, uint32_t nowMs);
```

### M2 — `m52_advanced.cpp` (ambas as cópias, idênticas): implementação

```c
uint16_t m52XTauFuelHook(const struct m52_adv_config_t *cfg, uint32_t baseIntermediate_us,
                         bool allFuelChannelsOff, int16_t cltC, uint16_t rpm, uint32_t nowMs) {
  uint16_t base = (baseIntermediate_us > 65000UL) ? 65000U : (uint16_t)baseIntermediate_us;
  if ((base == 0U) || allFuelChannelsOff) {
    (void)m52ApplyXTau(cfg, 0U, cltC, rpm, nowMs);   // dry decay (or transparent bypass reset)
    return base;                                     // 0 on DFCO; uncorrected on masked cut
  }
  return m52ApplyXTau(cfg, base, cltC, rpm, nowMs);
}
```

Requisitos: **não-inline** (o harness SIL do Gate 3 carrega via `ctypes` e precisa do símbolo exportado); sem `static` locais; sem `float`.

### M3 — `m52_advanced.cpp`: endurecimento do ramo de secagem (linhas 290–302)

Hoje: `int32_t dryEvap = (m52State.xtauPuddle_us * (int32_t)dtMs) / (int32_t)tauMs;`
Pior caso: `6 000 000 × 500 = 3,0·10⁹ > INT32_MAX (2,147·10⁹)` → **UB de overflow com sinal** (alcançável com `dtMs ∈ (357, 500]`, ex.: perda de sync breve e retomada em DFCO).

Substituir o corpo de `if (m52State.xtauPuddle_us > 0) { ... }` por aritmética `uint32` (puddle > 0 garantido no ramo):

```c
if (m52State.xtauPuddle_us > 6000000L) { m52State.xtauPuddle_us = 6000000L; }
uint32_t puddleU = (uint32_t)m52State.xtauPuddle_us;            // 1..6e6
uint32_t dryEvap = (puddleU * dtMs) / tauMs;                     // <= 6e6*500 = 3.0e9 < 2^32
if (dryEvap < 1UL) { dryEvap = 1UL; }
m52State.xtauPuddle_us = (dryEvap >= puddleU) ? 0L : (int32_t)(puddleU - dryEvap);
```

`dtMs` ≤ 500 é garantido pelo reset existente (`dtMs > 500 → dtMs = 20`); `tauMs ≥ 30` garantido (sem div/0). Demais linhas do ramo (`xtauLastCorrPct = 0`, limpar `M52_STAT_XTAU_ACTIVE`, `return 0U`) inalteradas.

### M4 — `speeduino-m52-adv/speeduino/speeduino.ino`, `PW()` (linhas 1276–1299)

Substituir o bloco por:

```c
#if defined(M52_ADV_FORK)
  {
    const uint8_t m52InjMask = (maxInjOutputs >= 8U) ? 0xFFU
                             : (uint8_t)((1U << maxInjOutputs) - 1U);
    const bool m52AllFuelOff = ((fuelChannelsOn & m52InjMask) == 0U);
    intermediate = m52XTauFuelHook(M52_CFG, intermediate, m52AllFuelOff,
                                   currentStatus.coolant, currentStatus.RPM, millis());
  }
#endif
  if (intermediate != 0)
  {
    //If intermediate is not 0, we need to add the opening time (0 typically indicates that one of the full fuel cuts is active)
    intermediate += injOpen; //Add the injector opening time
    //AE calculation only when ACC is active.
    if ( BIT_CHECK(currentStatus.engine, BIT_ENGINE_ACC) )
    {
      //AE Adds % of req_fuel
      if ( configPage2.aeApplyMode == AE_MODE_ADDER )
        {
          intermediate += div100(((uint32_t)REQ_FUEL) * (currentStatus.AEamount - 100U));
        }
    }

    if ( intermediate > UINT16_MAX)
    {
      intermediate = UINT16_MAX;  //Make sure this won't overflow when we convert to uInt. This means the maximum pulsewidth possible is 65.535mS
    }
  }
  return (unsigned int)(intermediate);
```

Notas:
- `1U << maxInjOutputs` com `maxInjOutputs ≤ 7` → máx. `128` em `unsigned int` 16-bit, sem overflow; `≥ 8` tratado explicitamente.
- Máscara por `maxInjOutputs` é necessária: o rolling cut a 100% limpa só os bits `x < max(maxIgnOutputs, maxInjOutputs)`, deixando bits altos em 1 (ex.: `0xC0`).
- `fuelChannelsOn` (`uint8_t`, definido em `speeduino.ino:57`, fora do guard `UNIT_TEST`) é escrito apenas no loop principal; leitura de 1 byte é atômica no AVR → **não** requer `ATOMIC_BLOCK`.
- `fuelChannelsOn` reflete a decisão do **loop anterior** (o check de rev limit, linhas 799–920, roda depois de `PW()`). Atraso de 1 loop (≤ ~1 ms) no modelo: aceito (ver §6).

### Arquivos que NÃO podem ser tocados nesta onda

`globals.h`, `dist/speeduino_m52_adv.ini`, `reference/speeduino_m52_adv.ini`, `copilot/*`, `engineProtection.cpp`, `corrections.cpp`, `init.cpp`, qualquer `pinCoil*`, `INJ_CHANNELS/IGN_CHANNELS`, flags de build, lógica de rev limit/`Fuel Only`/histerese.

---

## 4. Matemática de ponto fixo

Unidades: puddle `P` em µs-equivalentes de PW (`int32`, faixa `[0, 6·10⁶]`), `dt` em ms (`uint32`, `1..500`), `τ` em ms (`uint32`, `30..6502`).

### 4.1 Secagem (corte total, B1 e B2)
```
dryEvap_k = max(1, floor(P_k · dt_k / τ))        (uint32; P·dt ≤ 3,0·10⁹ < 2³²)
P_{k+1}   = max(0, P_k − dryEvap_k)
retorno   = 0  (m52ApplyXTau)  → hook retorna base (0 em DFCO; base sem correção em corte por máscara)
```
Discretização de Euler explícita de `dP/dt = −P/τ`. Estável porque `dt ≪ τ` (dt típico 0–2 ms; τ ≥ 30 ms). Para `dt ≥ τ`, `dryEvap ≥ P` → `P = 0` (sem undershoot). O piso de 1 µs/chamada garante convergência a 0 em tempo finito.

Exemplo (CLT 85 °C, τ = 300 ms, P₀ = 12 000 µs, dt = 1 ms): `dryEvap₀ = 40` → após 300 ms `P ≈ 4 400` (e⁻¹), após 1,5 s `P ≈ 80`, depois decai linearmente a 1 µs/ms → 0.

`dt == 0` (mesmo ms): retorno antecipado já existente (`return basePw_us` = 0), estado intacto.

### 4.2 Retorno pós-DFCO (tip-in com parede seca)
Primeira chamada abastecida com `P ≈ 0`, `firstStart = false` (modelo foi atualizado a cada loop durante o corte):
```
evap   = P · cycleMs / τ ≈ 0
reqInj = (base − evap) · 100 / (100 − X)          ≈ base · 100/(100−X)
reqInj = clamp(reqInj, base·(100−min(maxCut,95))/100, base·(100+maxAdd)/100)
```
Ex.: X = 30 % → `+42,8 %`, limitado por `xtauMaxAddPct` (default 60 se 0). O enriquecimento decai à medida que `P` re-enche (`dM = (dep − evap)·dt/cycleMs`). Faixas `int32` já verificadas: `|base − evap|·100 ≤ 1,0·10⁸`; `|dep − evap|·dt ≤ 5,0·10⁸`; `P·cycleMs ≤ 6·10⁶·300 = 1,8·10⁹ < 2³¹`.

### 4.3 Overflow de 16-bit
Todos os produtos já usam cast explícito para `uint32_t`/`int32_t` antes de multiplicar. M4 introduz apenas `1U << maxInjOutputs` (≤ 128) e comparações de `uint8_t`.

---

## 5. Semântica de retorno de `PW()` (contrato)

| Cenário | `intermediate` pré-hook | `fuelChannelsOn & mask` | Modelo X-Tau | `PW()` retorna | Injeta? |
|---|---|---|---|---|---|
| Normal (idle, cruise, WOT) | > 0 | ≠ 0 | atualiza (deposita/evapora) | `xtau(base) + injOpen (+AE adder)`, clamp 65535 | sim |
| DFCO pleno | 0 | qualquer | **seca** | **0** (sem `injOpen`, sem AE, sem resíduo) | não |
| DFCO taper (`dfcoTaperFuel` > 0) | > 0 pequeno | ≠ 0 | atualiza; `reqInj ≥ lowerLim` | `xtau(base) + injOpen` | sim (reduzido) |
| Hard Cut `Fuel Only`/`Both`, protect, launch/flat-shift pleno | > 0 | 0 | **seca** | `base + injOpen (+AE)` **sem correção X-Tau** (idêntico ao upstream) | **não** — bloqueado pela máscara (linha 924) |
| Hard Cut `Spark Only` (proibido pela política, mas suportado) | > 0 | ≠ 0 | atualiza (combustível é injetado) | `xtau(base) + injOpen` | sim |
| Rolling cut parcial | > 0 | ≠ 0 (parcial) | atualiza como abastecido (aproximação §6) | `xtau(base) + injOpen` | parcial |
| X-Tau ativo zera base pequena (`base < 20 µs` com `maxCut=95`) | > 0 | ≠ 0 | deposita 0 | **0** (sem `injOpen`) — coerente com `reqInj=0` no modelo | não |
| Bypass (EEPROM 0x00/0xFF, flag off, bins inválidos, RPM < 400) | qualquer | qualquer | reset de estado | **bit-idêntico ao fork atual** | igual ao atual |

**Invariante de catalisador:** em corte total o injetor **nunca** abre: em DFCO `PW()==0` (linha 924 exige `PW1 ≥ inj_opentime_uS`); em corte por máscara a autoridade é `fuelChannelsOn`, que o hook **não** altera. `PW()` não escreve `fuelChannelsOn`/`ignitionChannelsOn`.

Observação: o adder de nitro (linhas 469–482) soma a `PW1` mesmo com `PW()==0` — comportamento upstream, nitro desabilitado neste projeto; fora de escopo.

---

## 6. Casos de borda

| Caso | Comportamento esperado |
|---|---|
| **DFCO** entrada | 1º loop com `corrections=0` → hook seca; `xtauLastCorrPct=0`; `M52_STAT_XTAU_ACTIVE` limpo. |
| **DFCO** longo (> 500 ms) | Modelo é chamado a cada loop → `dt` pequeno, **sem** `firstStart` espúrio na saída; `P → 0`. |
| **Retorno pós-DFCO / tip-in** | Enriquecimento de re-molhamento positivo, ≤ `xtauMaxAddPct`; **nunca** empobrecimento por filme obsoleto (corrige B1). Atenção de calibração: soma com AE (TPS-dot) — reduzir AE quando X-Tau ativo; X-Tau limitado pelo clamp. |
| **0 % TPS** sem DFCO (idle, CLT < `dfcoMinCLT`, RPM < `dfcoRPM`) | Caminho abastecido inalterado. |
| **WOT** (base até 20 ms, 6500 RPM) | Caminho abastecido idêntico ao atual (mesmos valores bit a bit para sequências sem corte). |
| **Rev Cut 6800 / release 6680 (`Fuel Only`, hyst 120)** | Durante latch: `fuelChannelsOn=0` → seca; na liberação o filme reflete a parede real. 1º loop pós-liberação: hook ainda vê máscara 0 (seca 1 loop a mais), PW sem correção — injeção daquele loop já é decidida pela máscara nova (0xFF); erro do modelo ≤ 1 loop. |
| **Soft limit 6650** | Retardo de ignição apenas; sem impacto no hook. |
| **Rolling cut parcial** | Modelo único (média dos cilindros) trata como abastecido → superestima depósito. Aceito: tunes `.msq` do projeto usam `hardCutType="Full"` + `engineProtectType="Fuel Only"` (verificado); registrar como limitação. |
| **Cranking** | `RPM < 400` → bypass/reset (inalterado). `startRevolutions < StgCycles` mantém `fuelChannelsOn=0`: hook seca (P permanece 0) e retorna base sem correção — a injeção já é bloqueada pela máscara; na transição crank→run o 1º depósito parte de parede seca (fisicamente correto). |
| **Perda de sync / stall** | `PW()` não é chamado (`RPM=0`); retomada com `dt > 500` → `firstStart`/reset existente. Caso `dt ∈ (357, 500]` em DFCO agora sem UB (M3). |
| **EEPROM 0x00** | `m52AdvFlags=0` → bit XTAU off → bypass: retorno do hook = `min(intermediate, 65000)` → `PW()` bit-idêntico ao fork atual (e ao `test_PW` existente). |
| **EEPROM 0xFF** | `m52CfgInvalidOrErased()` → bypass. 0xFF parcial com bit XTAU: `xtauCltBins[3] <= xtauCltBins[0]` → bypass. |
| **`cfg == NULL`** | Bypass via `m52CfgInvalidOrErased`. |
| **`maxInjOutputs` 0 (não deve ocorrer; init garante ≥ 1)** | Máscara 0 → `allFuelOff = true` → modelo seca, PW sem correção = comportamento de bypass; seguro. |
| **`millis()` wrap (49,7 dias)** | Subtração `uint32` modular já correta. |

---

## 7. Orçamento de recursos

### 7.1 SRAM (Gate 1)
| Item | Δ |
|---|---|
| Globais/estáticas novas | **0 B** |
| `m52State` | **20 B** (inalterado; limite 32 B) |
| `.data/.bss` total | **0 B** esperado (baseline 7 490 B; limite 7 520 B; livre ≥ 672 B) |
| Pilha transitória no caminho `PW()` | +~5–8 B (frame extra `m52XTauFuelHook`: PC 3 B + regs salvos), não-estática; não entra em `avr-size` |

Critério: Gate 1 com Δ SRAM = 0 B (qualquer Δ > 0 é regressão a justificar; > +8 B warn; > +30 B bloqueia).

### 7.2 Flash
Estimativa +60…+120 B (novo helper + máscara + reestruturação; M3 troca divisão `int32` por `uint32`, ~neutro). Baseline 213 324 B, limite 228 556 B.

### 7.3 Ciclos (Gate 4, simavr 16 MHz)
| Caminho | Antes | Depois (estimativa; medir) |
|---|---|---|
| Abastecido | `m52ApplyXTau` 573 µs | +≤ 3 µs (call/ret + clamp + máscara ≈ 30–50 ciclos) |
| DFCO / corte | ~0 (hook pulado) | ramo de secagem: 3 interp + 2 div 32-bit ≈ 150–250 µs, **sempre < caminho abastecido** |
Requisitos: `m52ApplyXTau` ≤ 650 µs (hard), `m52FullLoopHook` ≤ 1 100 µs, regressão ≤ 15 %. Novo benchmark `m52XTauFuelHook_dry` deve ser ≤ benchmark abastecido. Pior caso de tempo de loop **não aumenta** (DFCO passa a custar menos que o estado abastecido já orçado).

### 7.4 ABI / `configPage` / `.ini`
**Zero alteração.** Page 15 (94 B, offsets 106..199) intacta; LiveData 134 B / canais 130..133 intactos (`xtauLastCorrPct` e `statusFlags` já existentes; em corte reportam `0` e bit XTAU_ACTIVE limpo). Gate 2 deve passar sem diff em `globals.h`, `.ini` e `copilot/m52_multitable_optimizer.py`.

---

## 8. Invariantes de segurança (verificáveis pelo red-team)

- **I1** `intermediate == 0` ⇒ `PW() == 0` exatamente (sem `injOpen`, sem AE, sem resíduo X-Tau).
- **I2** `m52ApplyXTau(cfg, 0, …) == 0` para todo estado/config.
- **I3** O hook nunca escreve `fuelChannelsOn`/`ignitionChannelsOn` nem contorna a máscara.
- **I4** `0 ≤ xtauPuddle_us ≤ 6·10⁶` sempre; monotônico não-crescente enquanto em corte.
- **I5** Bypass (0x00/0xFF/NULL/flag off/bins inválidos/RPM<400) ⇒ `PW()` bit-idêntico ao fork atual.
- **I6** Sem corte e com X-Tau ativo ⇒ saída idêntica ao fork atual para a mesma sequência de entradas (regressão em replay).
- **I7** `xtauLastCorrPct` ∈ `[−(maxCut), +maxAdd]` (já checado pelo Gate 3 ± 2).
- **I8** Zero `float`/`double`, `malloc/new`, `String`; zero SRAM estática nova; nenhuma tabela nova (logo nenhum `PROGMEM` novo).
- **I9** Nenhuma mudança em `engineProtection.cpp`, `Fuel Only`, `Soft 6650 / Hard 6800 / Hyst 120`, TPS failsafe, `pinCoil1..6`, `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, `-O2`, `-DM52_DISABLE_SERIAL3=1`.
- **I10** `firmware/m52_advanced.{h,cpp}` ≡ `speeduino-m52-adv/speeduino/m52_advanced.{h,cpp}` byte a byte.
- **I11** Nenhum signed-overflow sob UBSan nos testes de host (inclui M3 com `P=6·10⁶, dt=499, τ=30`).

---

## 9. Plano de verificação (lane `sil-eng` / Gates)

Testes de host com UBSan (Gate 3) e no simavr (Gate 4, `test_m52_perf`). Arquivos de teste pertencem ao `sil-eng`; wrapper `sil_xtau_fuel_hook` no harness do Gate 3.

| ID | Cenário | Esperado |
|---|---|---|
| T1 | Regime 2500 RPM/80 °C por 2 s, depois `base=0` por 2 s | retorno 0 em toda a fase de corte; `P` não-crescente → 0; flag XTAU limpa; corr 0 |
| T2 | `hook(cfg, 0, false, …)` | retorna 0 |
| T3 | `hook(cfg, 5000, true, …)` com `P>0` | retorna 5000; `P` decresce |
| T4 | T1 + retomada `base=3000` | corr > 0 e ≤ `maxAdd`; nunca < 0 nos primeiros `τ` ms |
| T5 | Regressão B1: DFCO 300 ms com parede molhada, retomada | corr pós-retomada ≥ 0 (antes do fix: negativa) |
| T6 | Bypass: cfg zerada, cfg 0xFF, NULL, bins inválidos; todas combinações de `allFuelOff` | `hook == min(base,65000)`; estado zerado |
| T7 | Overflow M3: `P=6e6`, `dt=499`, `τ=30` | sem UB; `P=0` |
| T8 | DFCO com `rpm<400` | bypass/reset |
| T9 | DFCO com `dt==0` | retorna 0; estado intacto |
| T10 | Replay de logs reais sem corte: fork antigo vs novo | saídas idênticas (I6) |
| T11 | Sequência rev cut: 6800 → máscara 0 por 200 ms → 6680 | `P` decai durante corte; corr na liberação ≥ 0 e ≤ maxAdd |
| T12 | Cranking 250 RPM → 900 RPM | bypass < 400; 1º depósito sem picos fora do clamp |
| T13 | `test_fuel/test_PW` existente (cfg zerada, `fuelChannelsOn=0`) | inalterado/verde |
| T14 | Perf simavr: `m52XTauFuelHook` abastecido e seco | dentro de §7.3 |

Gates 1–4 verdes + aprovação `red-team` são pré-requisito para bancada (Ardu-Stim/JimStim + TunerStudio). **Nunca** testar direto no veículo.

---

## 10. Achados fora de escopo (recomendar ondas futuras; NÃO implementar aqui)

- **F1 (relevante):** `m52ApplyXTau` com `dtMs == 0` retorna `basePw_us` **sem correção**. Como o loop roda a > 1 kHz, a correção X-Tau é aplicada só nos loops em que `millis()` incrementa → PW alterna corrigido/não corrigido. Proposta de onda `xtau_dt0_hold`: reaplicar a última correção (ex.: via `xtauLastCorrPct`, 0 B SRAM nova — atenção ao clamp de +127 % vs `maxAdd` até 255).
- **F2:** no ramo de secagem, `firstStart` (stall > 500 ms seguido de DFCO) não zera o filme obsoleto; impacto pequeno (decai com τ).
- **F3:** modelo de filme único não distingue cilindros em rolling cut parcial.
- **F4:** soma X-Tau + AE no tip-in pós-DFCO exige recalibração de AE (doc de acerto).
