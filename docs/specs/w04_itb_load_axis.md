# Spec — `w04_itb_load_axis` (Onda 4/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES** (só `m52_advanced.cpp` + `m52_advanced.h`, espelhados; **0** mudança em `speeduino.ino`/`auxiliaries.cpp`)
**Base:** HEAD `7555fd8` (Onda 3). Invariantes das Ondas 1–3 continuam obrigatórios.

---

## 1. Contexto real

- Tunes StageB/CurrentTune: `m52ItbLoadEnable=Enabled`, `m52ItbIgnVvtEnable=Disabled`, `algorithm=ignAlgorithm=MAP`, `multiplyMAP=Baro`, `fuelLoadBins` 16..100 (calibrados em **% de carga ITB**), `itbRpmBins` 800..7000, `itbSwitchTps` 4..27 %, `itbSwitchLoad` 50 %, `itbBaroSwitchPct` 90, `itbBlendBand` 2,0 % (4 cnt), `tpsFailFallbackPct` 0.
- Fluxo por loop (`speeduino.ino:420–424`): `getVE1()` → `m52CalcITBLoad()` grava `fuelLoad` e `m52State.itbLoad` → `getAdvance1()` usa `m52State.itbLoad` se Bit 6 → `vvtControl()` (`speeduino.ino:233`, loop principal a 30 Hz, **não** ISR) idem. `calculateAfrTarget()` usa `fuelLoad` depois (`:463`). Sem corrida de ISR em `m52State.statusFlags` (todos os escritores no loop principal).
- Ranges `.ini` (L1565–1569): `itbSwitchTps` 1..95 %, `itbSwitchLoad` 10..90, `itbBaroSwitchPct` 50..100, `itbBlendBand` 0..20 % (0..40 cnt).

## 2. Achados de auditoria (`firmware/m52_advanced.cpp` ≡ espelho, HEAD `7555fd8`)

| ID | Linha | Sev. | Achado |
|---|---|---|---|
| **L1** | `m52CalcITBLoad` L138 | **Alta (pobre em WOT)** | Com falha de TPS travada e `tpsFailFallbackPct > 0`, a carga ITB continua usando o TPS de fallback (ex.: 10 % = 20 cnt). Em WOT real (MAP ≈ baro) com `swTps` 9 % → `anLoad ≈ 50` em vez de 100 ⇒ **VE da linha 50 % em plena carga → mistura muito pobre**. Só o modo "auto" (0) cai para carga via MAP. O TPS de fallback é um valor sintético para consumidores auxiliares (DFCO/flood/idle), nunca uma medida de carga. |
| **L2** | `m52CalcITBLoad` L179–202 | **Alta (pobre em WOT, config)** | Banda de blend não limitada por `200 − swTps`. Ex.: `swTps` 190 (clamp do firmware) + banda 40 (máx. `.ini`): em TPS 200 `alpha = 160/256` → carga = 0,375·`sdLoad` + 0,625·100 ≤ **81** em WOT (VE da linha 81 % em vez de 100 %). Qualquer `swTps + band > 200` impede o blend de completar em WOT. |
| **L3** | `m52UseItbForFuel` L100–106 + `m52CalcITBLoad` L148–153 | Média | Validação de `itbRpmBins` só compara `[5] > [0]`. (a) Bins internos não-monotônicos (ex.: 8,15,12,25…) geram **degraus** em `swTps/swLoad` vs RPM (`m52InterpU8` salta de segmento) ⇒ degrau de carga. (b) Quando os bins são inválidos com a flag ligada, `m52UseItbForFuel()` devolve `false` e o core usa **MAP em kPa** numa tabela calibrada em **% ITB** (unidade trocada: idle 33 kPa → linha 33 em vez de ~20 %; WOT 90 kPa → linha 90 em vez de 100 %) e o Bit 6 desliga silenciosamente. (c) O ramo inválido interno não limpa `M52_STAT_ITB_AN_ZONE` (telemetria presa). |
| **L4** | `m52CalcITBLoad` L182–189 | Média | `itbBlendBand = 0` ⇒ chaveamento duro SD→AN: degrau de `swLoad − sdLoad` (ex.: 50 − 20 = 30 pontos de carga) em 1 contagem de TPS, também ao atravessar `swTps(rpm)` variando a rotação. |
| L5 | — | Info (calibração) | Sensibilidade de carga em marcha lenta: `swTps(800 rpm)=4 %` com banda ±2 % faz a marcha lenta (TPS NL 2–8 %) cair **dentro** do blend → ±1 cnt de TPS ≈ ±7 pontos de carga (confirmado pelo replay do `sil-eng` #37). Correção é de tune (subir `itbSwitchTps` em 800 rpm acima do TPS de marcha lenta) → Onda de tunes. |
| L6 | upstream `speeduino.ino:1370` | Info (fora de escopo) | `getAdvance1()` testa `configPage2.fuelAlgorithm == LOAD_SOURCE_IMAPEMAP` (deveria ser `ignAlgorithm`) e divide por `EMAP` sem guarda. Não usado pelos tunes (MAP). Upstream; não tocar. |
| L7 | `copilot/m52_multitable_optimizer.py:121` | Info (Onda Co-Pilot) | Co-Pilot clampa `itb_switch_load_pct` em 10..**95** (firmware/.ini: 10..90) e não garante `itbRpmBins` estritamente crescentes (após L3 isso desativa o blend → SD-only). |

Auditado **sem defeito**:
- `baro = 0` / `< 50` → 100 (L128) e Onda 3 garante `baro ∈ [65,108]`; `MAP > baro`: `sdLoad` limitado a `swLoad`, SD-only limitado a 100; `mapSwitchKpa ≥ 20` (sem div/0); `width ≥ 1` no blend (sem div/0).
- RPM 0 → `rpm100 = 0` (clampa no 1º bin); RPM ≥ 25 500 → 255; `tpsPct2 > 200` → `anLoad` clampado a 100.
- **Monotonicidade:** para MAP fixo a carga é não-decrescente em TPS (`sdLoad ≤ swLoad ≤ anLoad`, blend convexo); para TPS fixo, não-decrescente em MAP ⇒ abrir o acelerador nunca reduz a carga (sem pico pobre por desenho), desde que L2/L4 corrigidos.
- Faixas inteiras: `mapKpa·swLoad ≤ 65535·90` e `sd·(256−α)+an·α ≤ 100·256` em `uint32`.
- Bit 6 / VVT: `itbLoad` é `uint8_t` lido no mesmo loop após `getVE1()`; nenhum acesso de ISR.

---

## 3. Mudanças de código exatas (as DUAS cópias de cada arquivo, byte-idênticas) — `avr-coder`

### 3.1 `m52_advanced.h`
Após `M52_TPS_LIMP_PCT2`:
```c
#define M52_ITB_MIN_BAND       2U         // min blend half-band (1.0 % TPS): no hard SD<->AN step
```

### 3.2 `m52_advanced.cpp`

**(a)** Novo helper `static` (antes de `m52UseItbForFuel`):
```c
// ITB RPM axis must be strictly increasing; otherwise switchpoints are discontinuous.
static bool m52ItbBinsValid(const struct m52_adv_config_t *cfg) {
  for (uint8_t i = 0U; i < 5U; i++) {
    if (cfg->itbRpmBins[i + 1U] <= cfg->itbRpmBins[i]) { return false; }
  }
  return true;
}
```

**(b) L3 — `m52UseItbForFuel()` L100–106:** a decisão passa a depender só da flag (com cfg válida); a validade dos bins é tratada dentro de `m52CalcITBLoad()` (SD-only % na mesma unidade da tabela):
```c
bool m52UseItbForFuel(const struct m52_adv_config_t *cfg) {
  if (m52CfgInvalidOrErased(cfg)) {
    return false;
  }
  return ((cfg->m52AdvFlags & M52_FLAG_ITB_LOAD) != 0U);
}
```
(`m52UseItbForIgnAndVvt()` inalterado — herda: Bit 6 continua ativo com bins inválidos, usando a mesma carga SD-only %.)

**(c) `m52CalcITBLoad()`** — substituir as linhas L138–153 (dois ramos de fallback) por um único ramo:
```c
  // L1: any latched TPS fault -> MAP-derived load (never a synthetic fallback TPS as load).
  // L3: non-strictly-increasing ITB RPM axis -> same MAP-derived load (unit-consistent with the % table).
  if (((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U) || !m52ItbBinsValid(cfg)) {
    uint32_t sdOnly = ((uint32_t)mapKpa * 100U) / (uint32_t)baroKpa;
    if (sdOnly > 100U) { sdOnly = 100U; }
    m52State.statusFlags &= (uint8_t)(~M52_STAT_ITB_AN_ZONE);
    m52State.itbLoad = (uint8_t)sdOnly;
    return m52State.itbLoad;
  }

  uint8_t rpm100 = (rpm >= 25500U) ? 255U : (uint8_t)(rpm / 100U);
```
(`rpm100` passa a ser calculado depois do ramo; o restante até a L177 inalterado.)

**(d) L2 + L4 — banda efetiva** — substituir a L179 `uint8_t band = cfg->itbBlendBand;` por:
```c
  uint8_t band = cfg->itbBlendBand;
  if (band < M52_ITB_MIN_BAND) { band = M52_ITB_MIN_BAND; }                        // L4: no hard switch
  if (((uint16_t)swTps + (uint16_t)band) > 200U) { band = (uint8_t)(200U - swTps); } // L2: full AN at WOT
```
Garantias: `swTps ∈ [2,190]` ⇒ `band ∈ [2, 198]` após o 1º clamp e `swTps + band ≤ 200` após o 2º; como `swTps ≤ 190`, `200 − swTps ≥ 10 ≥ M52_ITB_MIN_BAND` (os dois clamps nunca conflitam). A expressão `(band == 0U) ||` no `if` seguinte fica morta mas **pode permanecer** (não remover para manter o diff mínimo).

Nada mais muda (SD/AN/blend, `baroSw`, clamps de `swLoad/swTps`, `mapSwitchKpa`).

### 3.3 Não tocar
`speeduino.ino` (`getVE1`, `getAdvance1`), `auxiliaries.cpp` (VVT), `sensors.cpp`, `globals.h`, `.ini`, `copilot/`, `engineProtection.cpp`, `m52ProcessTPS`, X-Tau, rev limiter, tunes.

---

## 4. Análise de transições e semântica

| Situação | Antes | Depois |
|---|---|---|
| Normal, tunes atuais (banda 4, `swTps ≤ 54`, bins crescentes) | — | **bit-idêntico** (nenhum clamp ativo) |
| Falha TPS, fallback 0 ("auto") | SD-only % | idêntico |
| Falha TPS, fallback fixo `f > 0` | carga ITB usa `f` como TPS → **pobre em WOT** | SD-only % (≈ 98–100 em WOT); o TPS sintético `f` continua só para DFCO/flood/idle |
| Bins inválidos, flag ON | core usa MAP kPa na tabela % (unidade trocada); Bit 6 desligado | SD-only % na tabela %; Bit 6 usa a mesma carga; flag AN limpa |
| Bins não-monotônicos internos | degraus de `swTps/swLoad` | SD-only % (contínuo) |
| `itbBlendBand = 0` | degrau `swLoad − sdLoad` | blend mínimo ±1 % TPS (contínuo) |
| `swTps + band > 200` | WOT nunca chega a 100 % AN | banda reduzida; WOT = `anLoad(200) = 100` |

Natureza do fallback SD-only `map·100/baro`: para `swLoad < baroSw` (sempre, pois `swLoad ≤ 90` e tipicamente 50 vs 90) ele é **≥** a carga calibrada no regime SD e ≈ igual em WOT ⇒ fallback **com viés rico** (preferível a pobre). A troca normal↔fallback é um degrau (fault onset); é aceito por ser evento de falha e sempre no sentido rico; com Bit 6 o degrau é no sentido de **menos** avanço.

---

## 5. Invariantes

- **W4-I1** `itbLoad ≤ 100` sempre; `fuelLoad == itbLoad` quando a flag ITB está ligada (cfg válida).
- **W4-I2** Com MAP ≥ `baroSw%·baro` e TPS = 200 ⇒ carga = 100 (WOT sempre atinge AN pleno), para qualquer cfg dentro dos ranges do `.ini` e também com `itbBlendBand`/`itbSwitchTps` fora deles (EEPROM arbitrária).
- **W4-I3** Monotonicidade: para MAP/RPM fixos, carga não-decrescente em TPS; para TPS/RPM fixos, não-decrescente em MAP.
- **W4-I4** Continuidade (MAP/RPM fixos, passo de 1 cnt de TPS `t → t+1`): `|carga(t+1) − carga(t)| ≤ ceil((anLoad(t+1) − sdLoad) / width) + ceil((100 − swLoad) / (200 − swTps)) + 1`, onde `width = swTps + band_eff − max(0, swTps − band_eff)` (≥ 2). Fora da banda: região SD ⇒ 0; região AN ⇒ `≤ ceil((100 − swLoad)/(200 − swTps)) + 1`. Nunca existe degrau "duro" de `swLoad − sdLoad` em 1 contagem.
- **W4-I5** `TPS_FAULT` travada ⇒ `itbLoad == min(100, map·100/baro)` independentemente de `tpsFailFallbackPct`.
- **W4-I6** Bins não estritamente crescentes ⇒ `itbLoad == min(100, map·100/baro)` e `M52_STAT_ITB_AN_ZONE` limpo.
- **W4-I7** Bypass (0x00/0xFF/NULL/flag off) ⇒ `m52UseItbForFuel == false`, core inalterado (bit-idêntico).
- **W4-I8** Zero SRAM nova (`m52State` 22 B), zero float, sem tabela nova, espelhos idênticos; `Fuel Only` 6650/6800/120, 6+3 e flags de build inalterados.

---

## 6. Orçamento

| Recurso | Δ | Limite |
|---|---|---|
| SRAM | **0 B** | ≤ 7 520 B |
| Flash | +40…+100 B | ≤ 228 556 B |
| `m52CalcITBLoad` (simavr) | +5 comparações (~+3 µs) | teto 260 µs (baseline 214 µs) |
| ABI Page 15 / LiveData / `.ini` | 0 | Gate 2 sem diff |

---

## 7. Testes obrigatórios — `sil-eng` (lista fechada)

### 7.1 Host `tests/test_m52_advanced.cpp` (Gate 3, UBSan fatal)
| ID | Cenário | Critério |
|---|---|---|
| W4-T1 | Grade completa cfg default/tunes: MAP 10..120 kPa × baro 65..108 × RPM {0, 400, 800..7000 passo 100, 25 500, 65 535} × TPS 0..200 | saída **idêntica** ao HEAD `7555fd8` (nenhum clamp ativo para banda 4 e bins crescentes) |
| W4-T2 | L1: TPS_FAULT travada (via `m52ProcessTPS` real) com fallback ∈ {0, 20, 100, 200} | `itbLoad == min(100, map·100/baro)`; em MAP = baro ⇒ 100 |
| W4-T3 | L2: `swTps` 190 (e 150, 180) × banda {0, 4, 10, 20, 40, 255} | TPS 200 + MAP ≥ mapSwitch ⇒ 100 (W4-I2); `band_eff ∈ [2, 200 − swTps]` |
| W4-T4 | L3: bins com repetição, inversão interna (8,15,12,25,40,70), `[5] ≤ [0]`, todos iguais | W4-I6; `m52UseItbForFuel == true` com flag ON e cfg válida; `m52UseItbForIgnAndVvt` segue Bit 6 |
| W4-T5 | L4: banda 0 ⇒ comportamento == banda 2 | igualdade exata em toda a grade de TPS/MAP |
| W4-T6 | Monotonicidade (W4-I3) em fuzz 200k (cfg aleatória dentro e fora dos ranges `.ini`) | 0 violações |
| W4-T7 | Continuidade (W4-I4) na mesma grade/fuzz | 0 violações |
| W4-T8 | Bypass 0x00/0xFF/NULL/flag off | `m52UseItbForFuel == false`; asserts existentes (L2343–2393) verdes |
| W4-T9 | baro `< 50` e `0` (entrada direta) / MAP > baro / RPM 0 e 65 535 | sem UB, `≤ 100`, sem div/0 |
| W4-T10 | Regressão completa Ondas 1–3 | verde |
| W4-T11 | Gate 3 replay 5 `.mlg` | PASS; contagem zona AN e `itb_load` **idênticas** ao HEAD (tunes não ativam nenhum clamp) |

### 7.2 simavr `test_m52_perf.cpp` (Gate 4)
- **W4-T12** em `test_m52_avr_functional_sanity`: (a) asserts existentes L78–80 inalterados; (b) cópia local de `s_cfg` com `itbSwitchTps[*] = 190`, `itbBlendBand = 40` ⇒ `m52CalcITBLoad(&c, 92, 92, 5500, 200) == 100`; (c) cópia com bins `{8,15,12,25,40,70}` ⇒ `m52CalcITBLoad(&c, 46, 92, 2500, 30) == 50`. Paridade AVR × host.
- `m52CalcITBLoad` ≤ 260 µs.

### 7.3 Gates / bancada
Gates 1–4 PASS (Δ SRAM 0 B). Bancada (JimStim + TunerStudio): varrer TPS 0→100 % a MAP fixo e RPM fixo e confirmar `M52 ITB Load` (canal 130) contínuo e monotônico; injetar falha de TPS com `tpsFailFallbackPct = 10 %` e confirmar carga = MAP·100/baro.

---

## 8. Fora de escopo
- L5 (sensibilidade de carga em marcha lenta) → Onda de tunes (`itbSwitchTps` em 800 rpm > TPS de marcha lenta + margem da banda).
- L6 (bug upstream IMAP/EMAP em `getAdvance1`) → não usado.
- L7 (validação Co-Pilot de `itbSwitchLoad ≤ 90` e bins crescentes) → Onda Co-Pilot/optimizer.
- Clamp de avanço por carga no firmware (Bit 6 com tabela de ignição em kPa) → calibração; trava `≤ 28° @ ≥ 85 %` é do Co-Pilot.
