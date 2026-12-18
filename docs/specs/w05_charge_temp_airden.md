# Spec — `w05_charge_temp_airden` (Onda 5/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES** (`m52_advanced.{h,cpp}` espelhados + `speeduino-m52-adv/speeduino/corrections.cpp`)
**Base:** HEAD `92b6487` (Onda 4). Invariantes das Ondas 1–4 continuam obrigatórios.

---

## 1. Contexto real

- Tunes (StageA/StageB/CurrentTune): `m52ChargeTempEnable=Enabled`; `ctRpmBins` 800,1400,2200,3200,4500,6500; `ctCltWeightLow` 40,32,24,15,8,4; `ctCltWeightHigh` 15,10,6,3,2,0; `airDen` (−40→126 %, 20→100, 60→88, 90→81, 120→78) ⇒ ≈ **−0,23 %/°C** perto de 60–90 °C. StageA: ITB **off** ⇒ `fuelLoad = MAP` em **kPa**; StageB/CurrentTune: ITB on ⇒ `fuelLoad` em **%**.
- Hook: `corrections.cpp:489–500` `correctionIATDensity()` chamado por `correctionsFuel()` a cada loop, depois de `getVE1()` (mesmo loop) ⇒ `fuelLoad` atualizado.
- Direção física: `chargeTemp > IAT` ⇒ menor densidade ⇒ **menos combustível**. Toda elevação de temperatura de carga empobrece em relação ao IAT puro (upstream).
- Heat-soak medido: CLT 108 °C, IAT 66 °C ⇒ marcha lenta 800 rpm, carga ≤ 25 %: elevação `42·40/100 = 16 °C` ⇒ CT 82 °C ⇒ ≈ −3,5 % de combustível (intencional).

## 2. Achados de auditoria (`firmware/m52_advanced.cpp` L238–272 ≡ espelho; `corrections.cpp:493–495`)

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **C1** | `m52CalcChargeTemp` L258–266 | **Alta (pobre em WOT quente)** | Em carga ≥ 85 % o peso de CLT é `wHigh` (até 100 por `.ini`); qualquer `wHigh > 0` com CLT > IAT eleva CT e **empobrece em WOT**. Nada garante "nunca mais pobre que o IAT puro" em plena carga. Ex.: 1500 rpm WOT em heat-soak (`wHigh ≈ 10`): +4 °C ⇒ −1 %; com `wHigh` mal calibrado (100): CT = CLT ⇒ +42 °C ⇒ ≈ −10 % em WOT. |
| **C2** | `corrections.cpp:493` | **Alta (pobre em WOT, altitude / StageA)** | `m52LoadPct = clamp(fuelLoad, 0, 100)` mistura unidades: com ITB off, `fuelLoad` = MAP **kPa**. Em altitude (baro 80 kPa ⇒ WOT ≈ 78 kPa) a "carga" fica 78 < 85 ⇒ peso interpolado **acima** de `wHigh` ⇒ CT maior ⇒ **pobre em WOT**. Com `fuelAlgorithm=TPS`, `fuelLoad = TPS·2` (0..200) satura em 100 já em 50 % de TPS. |
| **C3** | L265–266 | Média (sensor) | CLT em curto/calibração errada (até 215 °C pela tabela de calibração) entra no blend sem limite: IAT 30, `w = 40` ⇒ CT ≈ 104 °C ⇒ ≈ −17 % de combustível — **novo modo de falha pobre** introduzido pelo blend (o upstream não usa CLT na densidade). Elevação não tem teto. |
| **C4** | L265–266 | Média (UB) | `(int32_t)(cltC - iatC)`: a subtração ocorre em `int` 16-bit **antes** do cast ⇒ overflow UB para entradas `int16` extremas (fuzz host); `iatC + (int16_t)(delta/100)` pode estourar `int16` antes do clamp. Com sensores reais (−40..215) não ocorre, mas viola a regra AVR §1 (cast antes de operar). |
| **C5** | L242 | Baixa | `ctRpmBins` só valida `[5] > [0]`; bins internos não-monotônicos ⇒ degrau de peso vs RPM ⇒ degrau de CT (até `CLT − IAT`). Mesmo padrão do L3 da Onda 4. |

Auditado **sem defeito**: divisões por constantes (`/60`, `/100`) sem div/0; `m52InterpU8` seguro; clamp final `[-40,150]` ⇒ índice do `airDen` `ct + 40 ∈ [0,190]` e LiveData 131 `(byte)(ct+40)` sem wrap; bypass 0x00/0xFF/NULL/flag off ⇒ `ct = IAT` (bit-idêntico ao upstream); sensor IAT aberto (−40 °C) ⇒ CT < real ⇒ rico (lado seguro); CLT aberto (−40 °C) ⇒ CT < IAT ⇒ rico (lado seguro).

---

## 3. Mudanças de código exatas — `avr-coder`

### 3.1 `m52_advanced.h` (DUAS cópias)
Após `M52_ITB_MIN_BAND`:
```c
#define M52_CT_CLT_MAX_C       130        // CLT plausibility ceiling used by the charge-temp blend (deg C)
#define M52_CT_MAX_RISE_C      30         // max charge-temp rise above IAT (deg C) at load <= 70 %
```
Declarar após `m52CalcChargeTemp`:
```c
// Load proxy (0..100 %) for the charge-temp blend: ITB load when ITB fuel is active, else MAP/baro.
uint8_t m52ChargeTempLoadPct(bool itbFuelActive, int16_t fuelLoad, uint16_t mapKpa, uint8_t baroKpa);
```

### 3.2 `m52_advanced.cpp` (DUAS cópias)

**(a) Novo `m52ChargeTempLoadPct()`** (C2):
```c
uint8_t m52ChargeTempLoadPct(bool itbFuelActive, int16_t fuelLoad, uint16_t mapKpa, uint8_t baroKpa) {
  if (itbFuelActive) {
    if (fuelLoad <= 0)  { return 0U; }
    if (fuelLoad >= 100) { return 100U; }
    return (uint8_t)fuelLoad;
  }
  if (baroKpa < 50U)  { baroKpa = 100U; }
  if (mapKpa > 255U)  { mapKpa = 255U; }
  uint16_t pct = (uint16_t)(((uint16_t)mapKpa * 100U) / (uint16_t)baroKpa);   // <= 25500 / 50
  return (pct > 100U) ? 100U : (uint8_t)pct;
}
```

**(b) `m52CalcChargeTemp()` L238–272** — substituir o corpo inteiro:
```c
int16_t m52CalcChargeTemp(const struct m52_adv_config_t *cfg, int16_t iatC, int16_t cltC,
                          uint16_t rpm, uint8_t loadPct) {
  bool binsOk = !m52CfgInvalidOrErased(cfg) && ((cfg->m52AdvFlags & M52_FLAG_CHARGE_TEMP) != 0U);
  if (binsOk) {                                                    // C5: strictly increasing RPM axis
    for (uint8_t i = 0U; i < 5U; i++) {
      if (cfg->ctRpmBins[i + 1U] <= cfg->ctRpmBins[i]) { binsOk = false; break; }
    }
  }
  if (!binsOk) {
    m52State.chargeTempC = iatC;
    return iatC;
  }

  uint8_t rpm100 = (rpm >= 25500U) ? 255U : (uint8_t)(rpm / 100U);
  uint8_t wLow   = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightLow, 6U);
  uint8_t wHigh  = m52InterpU8(rpm100, cfg->ctRpmBins, cfg->ctCltWeightHigh, 6U);

  if (wLow > 100U)  { wLow = 100U; }
  if (wHigh > 100U) { wHigh = 100U; }
  if (loadPct > 100U) { loadPct = 100U; }

  int16_t cltWeight;
  if (loadPct <= 25U) {
    cltWeight = (int16_t)wLow;
  } else if (loadPct >= 85U) {
    cltWeight = (int16_t)wHigh;
  } else {
    int32_t diff = (int32_t)wHigh - (int32_t)wLow;
    cltWeight = (int16_t)wLow + (int16_t)((diff * (int32_t)(loadPct - 25U)) / 60L);
  }

  // C3: CLT plausibility ceiling for the blend only (upstream CLT consumers untouched).
  int32_t cltB = (int32_t)cltC;
  if (cltB > (int32_t)M52_CT_CLT_MAX_C) { cltB = (int32_t)M52_CT_CLT_MAX_C; }
  if (cltB < -40L) { cltB = -40L; }

  // C4: all arithmetic in int32 before any narrowing.
  int32_t iat32 = (int32_t)iatC;
  int32_t rise  = ((cltB - iat32) * (int32_t)cltWeight) / 100L;   // <0 when engine colder than air (richer)

  // C1/C3: cap the enleaning rise; taper the cap to 0 between 70 % and 85 % load (never leaner than IAT at WOT).
  int32_t maxRise;
  if (loadPct >= 85U)      { maxRise = 0L; }
  else if (loadPct > 70U)  { maxRise = 2L * (int32_t)(85U - loadPct); }   // 70 -> 30, 84 -> 2
  else                     { maxRise = (int32_t)M52_CT_MAX_RISE_C; }
  if (rise > maxRise) { rise = maxRise; }

  int32_t ct = iat32 + rise;
  if (ct < -40L) { ct = -40L; }
  if (ct > 150L) { ct = 150L; }
  m52State.chargeTempC = (int16_t)ct;
  return (int16_t)ct;
}
```
Notas: `2·(85 − load)` em 70 < load < 85 é contínuo com 30 em 70 e → 0 em 85 (sem divisão nova). Elevação **negativa** (CLT < IAT) não é limitada (lado rico). `iatC` acima de 150 °C ⇒ clamp final (mesmo efeito do upstream: fim da tabela `airDen`).

### 3.3 `corrections.cpp:493` — substituir a linha do `m52LoadPct`:
```c
  uint8_t m52LoadPct = m52ChargeTempLoadPct(m52UseItbForFuel(M52_CFG), currentStatus.fuelLoad, currentStatus.MAP, currentStatus.baro);
```
L494–495 inalteradas.

### 3.4 Não tocar
`speeduino.ino`, `sensors.cpp`, `globals.h`, `.ini`, `copilot/`, `m52CalcITBLoad`, TPS, X-Tau, rev limiter, tabela `airDen`, upstream `correctionIATDensity` (`#else`).

---

## 4. Efeito numérico (tunes atuais, `airDen` ≈ −0,23 %/°C)

| Caso | HEAD | Depois |
|---|---|---|
| Heat-soak marcha lenta (CLT 108, IAT 66, 800 rpm, carga 20 %) | CT 82 | **82 (idêntico)** |
| Cruzeiro 2500 rpm, carga 50 % ITB, CLT 90, IAT 35 | CT 43 | idêntico (`w = 16`, `rise 8 ≤ 30`) |
| Heat-soak 1500 rpm, carga 84 % | CT ≈ 70 | 68 (cap 2) → +0,5 % rico |
| Heat-soak WOT (≥ 85 %), 1500 rpm | CT ≈ 70 (`wHigh ≈ 10`) | **66 = IAT** → +1 % rico (C1) |
| StageA altitude baro 80, WOT MAP 78 | carga "78" → peso interpolado → CT > IAT | carga 97 % → CT = IAT (C2) |
| CLT em curto (215), IAT 30, carga 20 %, `w=40` | CT 104 (−17 %) | CT 60 (cap 30 → ≈ −9 %) (C3) |
| `wHigh = 100` mal calibrado, WOT | CT = CLT | CT = IAT |

Toda diferença em relação ao HEAD é no sentido **rico** (CT menor).

---

## 5. Invariantes

- **W5-I1 (WOT)** `loadPct ≥ 85` ⇒ `ct ≤ max(iatC, −40)` clampado a `[-40,150]` ⇒ correção de densidade **nunca** mais pobre que o upstream (IAT puro) em plena carga.
- **W5-I2** `ct − iatC ≤ maxRise(load)` com `maxRise = 30` (≤ 70 %), `2·(85 − load)` (70..85), `0` (≥ 85) — ignorando o clamp final.
- **W5-I3** Continuidade em carga: para IAT/CLT/RPM fixos, `|ct(load+1) − ct(load)| ≤ ceil(|CLT−IAT|·|wHigh−wLow| / 6000) + 3`.
- **W5-I4** `ct ∈ [-40,150]`, sem UB para **qualquer** `int16` em `iatC`/`cltC` e qualquer `uint16` em `rpm`.
- **W5-I5** Bypass 0x00/0xFF/NULL/flag off/bins não estritamente crescentes ⇒ `ct == iatC` (upstream).
- **W5-I6** `m52ChargeTempLoadPct`: ITB ativo ⇒ `clamp(fuelLoad,0,100)`; senão `min(100, min(MAP,255)·100/baro')` com `baro' = (baro < 50) ? 100 : baro`; nunca div/0.
- **W5-I7** Zero SRAM nova (`m52State` 22 B), zero float, sem tabela nova, espelhos idênticos; demais invariantes de segurança do motor inalterados.

---

## 6. Orçamento

| Recurso | Δ | Limite |
|---|---|---|
| SRAM | **0 B** | ≤ 7 520 B |
| Flash | +80…+200 B | ≤ 228 556 B |
| `m52CalcChargeTemp` (simavr) | estimativa +5…+20 µs (loop de 5 comparações + clamps; nenhuma divisão nova). **Atenção:** Gate 4 reprova regressão > 15 % vs baseline 181,84 µs ⇒ teto efetivo **209 µs**; se exceder, o `avr-coder` pode otimizar sem mudar a semântica (ex.: `/60L` → aritmética 16-bit, pois `|diff|·60 ≤ 6000`) | 220 µs absoluto |
| `correctionIATDensity` | +1 divisão 16-bit (~15 µs) quando ITB off; fora do benchmark | — |
| ABI Page 15 / LiveData / `.ini` | 0 | Gate 2 sem diff |

---

## 7. Testes obrigatórios — `sil-eng` (lista fechada)

### 7.1 Host `tests/test_m52_advanced.cpp` (Gate 3, UBSan fatal)
| ID | Cenário | Critério |
|---|---|---|
| W5-T1 | Grade: IAT −40..150, CLT −40..215, RPM {0, 800..7000/100, 25 500, 65 535}, carga 0..70 com cfg default/tunes | **idêntico** ao HEAD `92b6487` sempre que `CLT ≤ 130` e `rise ≤ 30` (regime não afetado) |
| W5-T2 | W5-I1: carga 85..100 × toda a grade | `ct ≤ iatC` (ou −40 se `iatC < −40`) |
| W5-T3 | W5-I2 e taper 70..85 | igualdade com a fórmula; continuidade W5-I3 |
| W5-T4 | Heat-soak real CLT 108 / IAT 66 em 800, 1500, 3200, 6500 rpm × carga 20/50/84/90/100 | tabela de valores esperados calculada pela fórmula da spec; 800 rpm/20 % ⇒ 82 |
| W5-T5 | CLT 215 / 150 / 131 / 130 (C3) | `cltB = 130`; rise ≤ 30 |
| W5-T6 | Fuzz 500k com `iatC`, `cltC` em **todo** o `int16`, `rpm` em todo o `uint16`, `loadPct` 0..255, cfg aleatória | W5-I4, W5-I1, W5-I2; 0 UBSan |
| W5-T7 | C5: bins com repetição / inversão interna / `[5] ≤ [0]` | `ct == iatC` |
| W5-T8 | Bypass 0x00 / 0xFF / NULL / flag off | `ct == iatC`; asserts existentes (`(55,90,800,22) == 69`, `(35,90,6500,98) == 35`, ffCfg 42) verdes |
| W5-T9 | `m52ChargeTempLoadPct` (W5-I6): ITB on com `fuelLoad` −1/0/50/100/150/32767; ITB off com MAP 0/78/92/255/1000 × baro 0/49/50/80/92/108/255 | valores exatos; baro 80 + MAP 78 ⇒ 97 |
| W5-T10 | Guarda de fonte | `corrections.cpp` chama `m52ChargeTempLoadPct(m52UseItbForFuel(M52_CFG), currentStatus.fuelLoad, currentStatus.MAP, currentStatus.baro)` dentro de `#if defined(M52_ADV_FORK)`; ramo `#else` upstream intacto; espelhos idênticos |
| W5-T11 | Regressão completa Ondas 1–4 | verde |
| W5-T12 | Gate 3 replay 5 `.mlg` | PASS; reportar nº de amostras com `ct` ≠ HEAD e confirmar que **todas** têm `ct_novo ≤ ct_HEAD` (só lado rico) |

### 7.2 simavr `test_m52_perf.cpp` (Gate 4)
- **W5-T13** em `test_m52_avr_functional_sanity`: asserts existentes L81 (`69`) mantidos; adicionar `m52CalcChargeTemp(&s_cfg, 66, 108, 800, 20) == 82`, `(66, 108, 1500, 90) == 66`, `(30, 215, 800, 20) == 60`, `m52ChargeTempLoadPct(false, 0, 78, 80) == 97`. Paridade AVR × host.
- `m52CalcChargeTemp` ≤ 209 µs (regressão ≤ 15 %) e ≤ 220 µs absoluto.

### 7.3 Gates / bancada
Gates 1–4 PASS (Δ SRAM 0 B). Bancada (JimStim + TunerStudio): forçar CLT 108 / IAT 66 com resistores e confirmar canal 131 (`chargeTempC`) = 82 em marcha lenta e = 66 com MAP ≥ 85 % baro; CLT em curto (215) ⇒ 131 ≤ IAT + 30.

---

## 8. Fora de escopo
- Retardo de ignição por IAT (upstream usa IAT, não CT) — inalterado.
- Recalibração de `ctCltWeightHigh` (tunes já usam 0..15) — Onda de tunes.
- Slew-rate de baro externo (resíduo apontado pelo `sil-eng` na Onda 3, #51) — candidata a onda de sensores futura.
