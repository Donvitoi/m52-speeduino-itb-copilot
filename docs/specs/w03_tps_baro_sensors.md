# Spec — `w03_tps_baro_sensors` (Onda 3/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **Rev. A2** (A1: S5 removido após REJECT `sil-eng` #37; A2: baro valida ADC bruto antes do filtro após REJECT `red-team` #44) · **PRODUCTION_CODE_CHANGE: YES** (`m52_advanced.{h,cpp}` espelhados + `speeduino-m52-adv/speeduino/sensors.cpp`)
**Base:** HEAD `2abc3bd` (Onda 2). Invariantes I1–I11 (Onda 1) e W2-I1..I6 (Onda 2) continuam obrigatórios.
**Regra AVR §6:** esta onda altera o TPS failsafe ⇒ testes de regressão explícitos nos **Gates 3 e 4** são obrigatórios (§7).

---

## 1. Contexto real (tunes `dist/*.msq`, `logs_and_tunes/.../CurrentTune.msq`)

| Parâmetro | Valor | Observação |
|---|---|---|
| `tpsMin` / `tpsMax` | **240 / 45** ADC | TPS invertido → `readTPS()` ramo reverso: `tempADC = 255 − adc`, faixa `15..210` → `0..200` |
| `m52TpsFailEnable` | Enabled | janela `tpsFailMinAdc/MaxAdc` = 15/252 (`dist`) ou 20/250 (`CurrentTune`); `tpsFailFallbackPct = 0` ("auto") |
| `m52NlTpsEnable` | Enabled (StageB/CurrentTune) | bins `0, 2, 5 %…` → out `0, 8, 18 %…` ⇒ **ganho 4×** perto de 0 % |
| `ADCFILTER_TPS` | **8** (ini recomenda 50) | filtro quase transparente (peso 8/256 no valor anterior) |
| AE | `aeMode=TPS`, `taeThresh=20 %/s`, `taeMinChange=0,5 %` (1 cnt) | `tpsDOT = 30·ΔTPS/2` |
| DFCO / flood | `dfcoTPSThresh=1 %` (2 cnt), `tpsflood=80 %` (160 cnt) | |
| Baro | `multiplyMAP="Baro"`, `useExtBaro=Yes` (StageB/CurrentTune), `baroPin=A5`, `baroMin/Max=10/121` | PW: `iMAP = (MAP<<7)/baro` |
| Board | `pinLayout="BMW PnP"` → `pinTPS=A2`, `pinMAP=A3`, `pinBaro=A5`, `pinCTPS=A6 (placeholder)` (`init.cpp:1874–1924`) | sem TPS2 |

---

## 2. Achados de auditoria

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **S1** | `sensors.cpp:641,618–623,656–660` | **Crítica** | Baro externo **sem plausibilidade**. Fio aberto / curto a GND → ADC 0 → `baro = baroMin = 10 kPa` → em `multiplyMAP=Baro` (`speeduino.ino:1247`) `iMAP` ×9,2 ⇒ **sobre-injeção ~9×** (afogamento, catalisador destruído). Curto a 5 V → 121 kPa → **−24 % de combustível** em toda a faixa (pobre em carga alta → detonação). Com `baroMin ≤ 0` (S08 permite −100) e ADC 0 → `baro = 0` ⇒ **divisão por zero** em `PW()`. Na inicialização com sensor morto, `currentStatus.baro` fica implausível desde o 1º ciclo. O caminho via MAP (`setBaroFromMAP`) já valida com `isValidBaro()` 65..108; o externo não. |
| **S2** | `m52_advanced.cpp:65–83` + `sensors.cpp:575` | **Alta** | Failsafe usa o ADC **filtrado** e só atua após 5 leituras: as 4 primeiras amostras ruins **passam** para `currentStatus.TPS`. TPS invertido em curto a GND (ou fio aberto com pull-down) ⇒ `tempADC=255` → clamp → **TPS = 100 % (WOT fantasma)** por ≥ 133 ms: ITB Alpha-N em 100 % de carga na marcha lenta, AE disparado (`tpsDOT ≈ 3000 %/s`). Com filtro mais pesado, o ADC filtrado ainda **varre faixas válidas** (rampa de TPS fantasma) antes de sair da janela. |
| **S3** | `m52_advanced.cpp:75` | **Alta** | Com falha travada e `tpsFailFallbackPct == 0` ("auto"), `tpsOut = linearTpsPct2` — o TPS **continua com o valor falho** (100 % no curto a GND do sensor invertido). Consumidores de `currentStatus.TPS`: flood clear (`corrections.cpp:467`, ≥ 80 % ⇒ **corte de combustível no cranking: o motor não religa**), DFCO (`:556/561`), AE, launch (`lnchCtrlTPS=70 %`), idle. Curto a 5 V ⇒ TPS 0 % ⇒ DFCO pode cortar em cruzeiro (motor "soluçando"). "Auto" só protege a carga ITB (SD-only em `m52CalcITBLoad:138`). |
| **S4** | `sensors.cpp:550` | Média | Após um único spike fora da janela, a memória do filtro contamina a amostra seguinte (ex.: α=8: TPS fantasma ≈ 4 % → `ΔTPS=8` → AE falso; α=50: ≈ 19 % e depois 4 %). |
| **S5** | `m52_advanced.cpp:89–93` | Média — **DIFERIDO (Rev. A1)** | Curva NL com ganho 4× perto de 0 %: **jitter de 1 contagem** do TPS linear vira 4 contagens (2 %) ⇒ `ΔTPS=4 > taeMinChange` ⇒ **AE falso em marcha lenta** e DFCO intermitente (limiar 2 cnt) → liga/desliga de combustível na desaceleração. Sem NL o core já tolera 1 cnt (`|ΔTPS| ≤ taeMinChange`). **Rev. A1:** a histerese de entrada de 2 cnt proposta na rev. 0 foi reprovada pelo `sil-eng` (#37): qualquer histerese pura deixa viés **persistente** de até 1 cnt linear × ganho NL 4× (replay real: 78 s de marcha lenta com carga ITB 34,9 vs 19,7, +77 %); a variante convergente só troca viés por atraso e não ataca a causa (ganho NL × sensibilidade do blend ITB em marcha lenta = calibração). Nenhuma mudança de firmware para S5 nesta onda; ver §8. |
| **S6** | `m52_advanced.cpp:70` | Baixa | Se a janela ficar inválida (`max ≤ min`, ex.: edição ao vivo) com a falha travada, contador e flag **nunca são limpos** (ITB preso em SD-only / fallback). |
| N1 | — | N/A | Dual-TPS / TPS2: hardware M52 ITB tem um TPS; `202501.7` BMW PnP não tem canal TPS2. Sem código. |
| N2 | tunes | fora de escopo (Onda de tunes) | `ADCFILTER_TPS=8` (recomendado ≥ 50); `CTPSEnabled=On` com `pinCTPS=A6` placeholder + `CTPSPolarity=Inverted` (INPUT sem pull-up ⇒ flutuante; inofensivo hoje porque `idleAdvAlgorithm=TPS`); margem `tpsFailMaxAdc=250` vs fechado 240 em `CurrentTune`; garantir `tpsFailFallbackPct < tpsflood`. |

Auditado sem defeito: ramo invertido de `readTPS()` (`sensors.cpp:560–572`), clamps `0..200`, debounce 5 / histerese até 20 leituras, NL com bins não-monotônicos (`m52InterpU8` trata `x1 ≤ x0`), `m52CalcITBLoad` com `baro < 50 → 100`.

---

## 3. Mudanças de código exatas

### 3.1 `m52_advanced.h` (DUAS cópias, byte-idênticas) — `avr-coder`

1. Comentário do campo `tpsFailFallbackPct`: `// 0 = auto (ITB load from MAP; TPS channel -> M52_TPS_LIMP_PCT2); >0 = fixed TPS fallback (0.5% steps)`.
2. Após `M52_STAT_REV_HARD_LATCH`:
```c
#define M52_TPS_LIMP_PCT2      6U         // 3.0 % limp TPS on latched fault in auto mode (> DFCO thr, << flood clear)
```
3. **Rev. A1:** `struct m52_adv_state_t` **NÃO muda** (permanece 22 B AVR; sem `tpsLinHold`).
4. Declarar após `m52ProcessTPS`:
```c
// true when the raw 8-bit TPS ADC may enter the filter: cfg invalid/erased, failsafe off,
// window invalid (max <= min) or min <= raw <= max (inclusive). Pure, no state.
bool m52TpsRawPlausible(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8);
```

### 3.2 `m52_advanced.cpp` (DUAS cópias) — `avr-coder`

**(a)** `m52AdvInit()`: sem alteração (Rev. A1).

**(b)** Nova função:
```c
bool m52TpsRawPlausible(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8) {
  if (m52CfgInvalidOrErased(cfg) || ((cfg->m52AdvFlags & M52_FLAG_TPS_FAILSAFE) == 0U) ||
      (cfg->tpsFailMaxAdc <= cfg->tpsFailMinAdc)) {
    return true;
  }
  return (rawTpsAdc8 >= cfg->tpsFailMinAdc) && (rawTpsAdc8 <= cfg->tpsFailMaxAdc);
}
```

**(c)** Substituir o corpo inteiro de `m52ProcessTPS()` (L57–98). O parâmetro `rawTpsAdc8` passa a ser o ADC **bruto** (ver 3.3):
```c
uint8_t m52ProcessTPS(const struct m52_adv_config_t *cfg, uint8_t rawTpsAdc8, uint8_t linearTpsPct2) {
  uint8_t lin = (linearTpsPct2 > 200U) ? 200U : linearTpsPct2;

  if (m52CfgInvalidOrErased(cfg)) {
    m52State.tpsFaultCounter = 0U;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_TPS_FAULT);
    m52State.nlTpsPct2       = lin;
    return lin;
  }

  const uint8_t prevOut = m52State.nlTpsPct2;          // last published TPS (0 after init)
  bool sampleBad = false;

  if (((cfg->m52AdvFlags & M52_FLAG_TPS_FAILSAFE) != 0U) && (cfg->tpsFailMaxAdc > cfg->tpsFailMinAdc)) {
    if ((rawTpsAdc8 < cfg->tpsFailMinAdc) || (rawTpsAdc8 > cfg->tpsFailMaxAdc)) {
      sampleBad = true;
      if (m52State.tpsFaultCounter < 20U) { m52State.tpsFaultCounter++; }
      if (m52State.tpsFaultCounter >= 5U) { m52State.statusFlags |= M52_STAT_TPS_FAULT; }
    } else {
      if (m52State.tpsFaultCounter > 0U) { m52State.tpsFaultCounter--; }
      if (m52State.tpsFaultCounter == 0U) { m52State.statusFlags &= (uint8_t)(~M52_STAT_TPS_FAULT); }
    }
  } else {                                              // failsafe off OR invalid window (S6)
    m52State.tpsFaultCounter = 0U;
    m52State.statusFlags    &= (uint8_t)(~M52_STAT_TPS_FAULT);
  }

  uint8_t out;
  if ((m52State.statusFlags & M52_STAT_TPS_FAULT) != 0U) {          // S3: latched fault -> slew to limp/fallback
    uint8_t target = (cfg->tpsFailFallbackPct > 0U) ? cfg->tpsFailFallbackPct : M52_TPS_LIMP_PCT2;
    if (target > 200U) { target = 200U; }
    out = prevOut;
    if (out < target) { out++; } else if (out > target) { out--; }  // <= 1 count (0.5 %) per read
  } else if (sampleBad) {                                           // S2: pre-debounce sample -> hold
    out = prevOut;
  } else if (((cfg->m52AdvFlags & M52_FLAG_NL_TPS) != 0U) &&
             (cfg->nlTpsRawBins[7] > cfg->nlTpsRawBins[0])) {      // NL curve exactly as HEAD (no hysteresis, Rev. A1)
    out = m52InterpU8(lin, cfg->nlTpsRawBins, cfg->nlTpsOutVals, 8U);
  } else {
    out = lin;
  }

  if (out > 200U) { out = 200U; }
  m52State.nlTpsPct2 = out;
  return out;
}
```

### 3.3 `speeduino-m52-adv/speeduino/sensors.cpp` — `avr-coder`

**(a) `readTPS()` L547–551** (S2/S4):
```c
  uint8_t tempTPS = (uint8_t)fastMap10Bit(readAnalogSensor(pinTPS), 0U, 255U); //Get the current raw TPS ADC value and map it into a uint8_t

#if defined(M52_ADV_FORK)
  // M52: an implausible raw sample (0V/5V short, open wire) never enters the filter; after any implausible
  // sample (fault counter > 0) the filter restarts from the first plausible raw value (no filter-memory ghosts).
  if (m52TpsRawPlausible(M52_CFG, tempTPS))
  {
    if ((useFilter == true) && (m52State.tpsFaultCounter == 0U)) { currentStatus.tpsADC = (uint8_t)LOW_PASS_FILTER((uint16_t)tempTPS, configPage4.ADCFILTER_TPS, (uint16_t)currentStatus.tpsADC); }
    else { currentStatus.tpsADC = tempTPS; }
  }
#else
  //The use of the filter can be overridden if required. This is used on startup to disable priming pulse if flood clear is wanted
  if(useFilter == true) { currentStatus.tpsADC = (uint8_t)LOW_PASS_FILTER((uint16_t)tempTPS, configPage4.ADCFILTER_TPS, (uint16_t)currentStatus.tpsADC); }
  else { currentStatus.tpsADC = tempTPS; }
#endif
```
Mapeamento linear L552–572 **inalterado**.

**(b) L575:** `currentStatus.TPS = m52ProcessTPS(M52_CFG, tempTPS, currentStatus.TPS);` (bruto em vez de `currentStatus.tpsADC`).

**(c) Rev. A2 — plausibilidade do baro externo no ADC BRUTO, antes do filtro** (S1 + REJECT `red-team` #44).

Na rev. 0 a validação era feita **depois** de `LOW_PASS_FILTER` e `baroADC` recebia amostras rejeitadas. Provas do `red-team` (#44): com `ADCFILTER_BARO=64`, curto 5 V a 70 kPa → 1º tick filtrado = 108 kPa **aceito** e depois preso (−35 % em WOT); `ADCFILTER_BARO=180` curto GND → 67 kPa aceito e preso (+37 %); spike único contamina `baroADC` → +21 % na leitura seguinte; boot com sensor morto e reconexão → +29,6 %. Regra nova (0 B SRAM):

1. ADC bruto implausível ⇒ **não** entra no filtro, **não** é gravado em `currentStatus.baroADC`, `currentStatus.baro` inalterado.
2. ADC bruto plausível e `baroADC` anterior plausível ⇒ filtro normal (combinação convexa de dois ADCs plausíveis; `fastMap10Bit` é monotônico ⇒ resultado dentro de `[65,108]`).
3. ADC bruto plausível e `baroADC` anterior implausível (boot com sensor morto, `baroADC = 0`) ⇒ **re-semeia** `baroADC = raw` (sem filtro).
4. `setBaroFromSensorReading()` só grava `baroADC`/`baro` quando o valor recebido é plausível (defesa em profundidade, cobre `baroMax < baroMin` mal configurado).

Inserir logo após `isValidBaro()` (L616) e substituir `setBaroFromSensorReading()` (L618–623):
```c
#if defined(M52_ADV_FORK)
// M52: true when a 10-bit external-baro ADC value maps to a physically plausible pressure (65..108 kPa).
static inline bool m52BaroAdcPlausible(uint16_t adc)
{
  int16_t kpa = fastMap10Bit(adc, configPage2.baroMin, configPage2.baroMax);
  return (kpa >= 0) && (kpa <= (int16_t)UINT8_MAX) && isValidBaro((uint8_t)kpa);
}
#endif

static inline void setBaroFromSensorReading(uint16_t sensorReading) 
{
#if defined(M52_ADV_FORK)
  // M52: only plausible readings may update baroADC/baro (implausible -> keep last valid values).
  if (m52BaroAdcPlausible(sensorReading)) {
    currentStatus.baroADC = sensorReading;
    currentStatus.baro = (uint8_t)fastMap10Bit(sensorReading, configPage2.baroMin, configPage2.baroMax);
  }
#else
  currentStatus.baroADC = sensorReading;
  int16_t tempValue = fastMap10Bit(currentStatus.baroADC, configPage2.baroMin, configPage2.baroMax);
  currentStatus.baro = (uint8_t)max((int16_t)0, tempValue);
#endif
}
```
**(e) Rev. A2 — `readBaro()` L638–641**, ramo externo:
```c
  if ( configPage6.useExtBaro != 0U  ) 
  {
#if defined(M52_ADV_FORK)
    // M52: validate the RAW sample before filtering; never filter/store implausible samples;
    // re-seed the filter when the previous baroADC was implausible (e.g. dead sensor at boot).
    uint16_t rawBaro = readMAPSensor(pinBaro);
    if (m52BaroAdcPlausible(rawBaro)) {
      uint16_t nextBaro = m52BaroAdcPlausible(currentStatus.baroADC)
                          ? LOW_PASS_FILTER(rawBaro, configPage4.ADCFILTER_BARO, currentStatus.baroADC)
                          : rawBaro;
      setBaroFromSensorReading(nextBaro);
    }
#else
    // readings
    setBaroFromSensorReading(LOW_PASS_FILTER(readMAPSensor(pinBaro), configPage4.ADCFILTER_BARO, currentStatus.baroADC)); //Very weak filter
#endif
  // If no dedicated baro sensor is available, ...
```
(Comentários/ramos `else if`/`else` existentes inalterados.)

**(d) `initialiseMAPBaro()` L656–660** (S1, boot com sensor morto):
```c
  if ( configPage6.useExtBaro != 0U  )
  {
#if defined(M52_ADV_FORK)
    // M52: seed a plausible baro first (EEPROM last good / 100 kPa, then MAP at key-on) so a dead external
    // sensor at boot can never leave baro implausible (or 0 -> div/0 in PW() multiplyMAP=Baro).
    uint8_t lastBaro = readLastBaro();
    currentStatus.baro = isValidBaro(lastBaro) ? lastBaro : 100U;
    setBaroFromMAP();
#endif
    // Use raw unfiltered value initially
    setBaroFromSensorReading(readMAPSensor(pinBaro));
  }
```
`isValidBaro()` (65..108, L610–616) permanece a **única** fonte dos limites; não duplicar constantes. Em `initialiseMAPBaro()` a chamada `setBaroFromSensorReading(readMAPSensor(pinBaro))` com sensor morto agora não toca `baroADC` (fica 0 ⇒ implausível ⇒ re-semeadura no 1º `readBaro()` com sensor bom).

Justificativa da guarda de baro ser incondicional (sem flag de Page 15): é rejeição de dado fisicamente impossível, idêntica à que o upstream já aplica ao baro via MAP; com sensor plausível o comportamento é bit-idêntico. Não é "correção" ativada por EEPROM.

### 3.4 Espelhos em lockstep — **Rev. A1: nenhum**

Como o struct não muda, `test_m52_perf.cpp:74` permanece `22` e `M52AdvStateC` em `gate3_sil_replay.py` permanece como no HEAD `2abc3bd`. Se a rev. 0 já foi aplicada no working tree, **reverter** `tpsLinHold` (header, `m52AdvInit`, `m52ProcessTPS`), o `23` → `22` e o campo `ctypes`.

### 3.5 Não tocar
`speeduino.ino`, `corrections.cpp`, `engineProtection.cpp`, `init.cpp`, `globals.h`, `.ini`, `copilot/`, `m52CalcITBLoad`, X-Tau, rev limiter, tunes `.msq`.

---

## 4. Matemática / análise de transientes

- **Sem float.** Tudo `uint8_t`/`uint16_t`.
- **Slew em falha:** `|ΔTPS| ≤ 1` cnt/leitura ⇒ `TPS_change ≤ taeMinChange (1)` ⇒ AE pulado (`corrections.cpp:392`); mesmo com `taeMinChange=0`, `tpsDOT = 30·1/2 = 15 %/s < taeThresh 20`. Tempo de rampa: 200→6 em 194 leituras ≈ 6,5 s; 0→6 em 200 ms.
- **Limp 6 cnt (3 %):** `> dfcoTPSThresh` (2) ⇒ sem DFCO com TPS desconhecido; `< tpsflood` (160) ⇒ religa; `< lnchCtrlTPS` (140) ⇒ sem launch espúrio. Pior caso de flood clear após falha em WOT: TPS < 80 % após 40 leituras (1,3 s).
- **Hold pré-debounce:** amostra fora da janela ⇒ saída = última publicada; o filtro não é alimentado (`tpsADC` congelado) e é re-semeado com o 1º bruto válido ⇒ zero fantasma para qualquer `ADCFILTER_TPS`.
- **NL (Rev. A1):** sem histerese — amostras plausíveis sem falha produzem exatamente o mesmo TPS do HEAD.
- **Latência de detecção:** 1ª amostra ruim já segura a saída; flag de falha em 5 leituras (167 ms @ 30 Hz); limpeza após o contador voltar a 0 (≤ 20 leituras = 667 ms).
- **Baro:** com guarda, `currentStatus.baro ∈ [65,108]` sempre (semente 100 se EEPROM inválida) ⇒ `iMAP = (MAP<<7)/baro` nunca divide por 0 e erro máximo limitado à faixa plausível.

---

## 5. Invariantes (adicionais)

- **W3-I1** `m52ProcessTPS` retorna sempre `≤ 200`.
- **W3-I2** Enquanto `sampleBad || TPS_FAULT`: `|out_k − out_{k−1}| ≤ 1`.
- **W3-I3** Amostra bruta fora da janela (failsafe ativo, janela válida) **nunca** altera `currentStatus.tpsADC`.
- **W3-I4** Falha travada com fallback 0 ⇒ saída converge exatamente a `M52_TPS_LIMP_PCT2`; com fallback `f > 0` ⇒ a `min(f, 200)`.
- **W3-I5** Janela inválida ou failsafe off ⇒ `tpsFaultCounter == 0` e `TPS_FAULT` limpo.
- **W3-I6** Bypass (0x00/0xFF/NULL) ⇒ `out == min(lin,200)`; `readTPS()` bit-idêntico ao upstream (plausível = true, contador 0). Qualquer sequência só com amostras plausíveis e sem falha travada (NL on ou off) ⇒ saída **idêntica ao HEAD** `2abc3bd`.
- **W3-I7** `currentStatus.baro` nunca sai de `[65,108]` após `initialiseMAPBaro()` quando `useExtBaro != 0` (e o ramo via MAP já garante o mesmo).
- **W3-I9 (A2)** Nenhuma amostra bruta de baro implausível entra no filtro nem é gravada em `currentStatus.baroADC`; `currentStatus.baroADC`, quando escrito pelo ramo externo, é sempre plausível; após `baroADC` implausível a próxima amostra plausível re-semeia sem filtro.
- **W3-I8** `m52State` inalterado (22 B), zero float/malloc/String, nenhuma tabela nova, espelhos idênticos.
- Segurança do motor inalterada: `Fuel Only`, 6650/6800/120, `pinCoil1..6` 6+3, `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, `-O2`, `-DM52_DISABLE_SERIAL3=1`.

---

## 6. Orçamento

| Recurso | Δ | Limite |
|---|---|---|
| SRAM estática | **0 B** (Rev. A1; `m52State` 22 B; total 7 492 B) | ≤ 7 520 B; ≥ 672 B livres; warn > +8 B vs baseline |
| Flash | +150…+300 B | ≤ 228 556 B |
| `m52ProcessTPS` (simavr) | +≤ 8 µs (comparações; sem divisões novas) | teto 70 µs |
| `readTPS` / `readBaro` | +1 chamada pura + comparações; 30 Hz / 1 Hz | desprezível |
| ABI Page 15 / LiveData / `.ini` | **0** | Gate 2 sem diff |

---

## 7. Testes obrigatórios (lista fechada) — `sil-eng`

### 7.1 Host `tests/test_m52_advanced.cpp` (Gate 3, UBSan fatal)
Cfg base = `makeDefaultM52Cfg()` com failsafe ON, janela 15/252 e 20/250, NL ON e OFF. Sequências de `(raw, lin)` reproduzindo o sensor invertido (`lin = map(255−raw, 15, 210, 0, 200)`).
| ID | Cenário | Critério |
|---|---|---|
| W3-T1 | Varredura normal 0→200→0 em passos de 1 e 2 cnt + jitter 0/1, 1/2, 199/200, NL on/off | saída idêntica ao HEAD `2abc3bd` (W3-I6) |
| W3-T2 | Curto GND (raw 0, `lin` 200) a partir de marcha lenta (out 0) | out = 0 nas 4 primeiras; flag na 5ª (out 1); depois +1/leitura até 6; W3-I2 |
| W3-T3 | Curto GND a partir de WOT (out 200) | hold 200 ×4; depois −1/leitura até 6 |
| W3-T4 | Curto 5 V (raw 255, `lin` 0) a partir de 0 e de 200 | idem T2/T3 |
| W3-T5 | Spike único (1 amostra raw 0) em regime 30 % | saída inalterada no spike e na seguinte; contador volta a 0; sem flag |
| W3-T6 | (a) alternância estrita 1:1 ruim/bom desde contador 0; (b) dropout de 5 ruins + alternância 1:1 | (a) flag **não** trava (contador 1,0,1,0): hold na ruim, valor real na boa; (b) flag permanece travada (contador 5,4,5,4…), slew ≤ 1 cnt |
| W3-T7 | Recuperação após falha | flag limpa exatamente quando contador = 0; então out = NL(lin) |
| W3-T8 | Fallback fixo 40 e 255 | converge a 40 e a 200 (clamp documentado) a 1 cnt/leitura |
| W3-T9 | Janela invalidada (max ≤ min) com falha travada | contador 0, flag limpa (S6) |
| W3-T11 | Bypass 0x00 / 0xFF / NULL; failsafe off + NL off | `out == min(lin,200)`; contador 0 |
| W3-T12 | Tabela-verdade `m52TpsRawPlausible` | NULL/apagado/flag off/janela inválida ⇒ true; limites inclusivos; fora ⇒ false |
| W3-T13 | Proxy AE: todas as sequências T2–T9 | `|Δout| ≤ 1` sob falha/amostra ruim ⇒ `tpsDOT ≤ 15 %/s` |
| W3-T14 | Fuzz 120k (raw/lin/cfg aleatórios, trocas de cfg a cada 97) | W3-I1, W3-I2 (exceto no passo de troca de cfg), contador ≤ 20, `flag ⇒ contador ≥ 1`, 0 UBSan |
| W3-T15b (A2) | Modelo host **idêntico** ao bloco §3.3(c)/(e) (mesmas fórmulas `fastMap10Bit`/`LOW_PASS_FILTER_8BIT`, `baroMin=10`, `baroMax=121`) + guarda de texto que o código de `sensors.cpp` corresponde ao bloco | Os 5 cenários do `red-team` #44 (α=64 curto 5 V a 70 kPa; α=128 curto 5 V a 92 kPa; α=180 curto GND a 92 kPa; spike GND único a 92 kPa com α=64; boot com sensor morto + reconexão) ⇒ `baro` permanece no último valor válido durante a falha, nenhum valor implausível em `baroADC`, sem pico após recuperação (1ª leitura pós-falha = valor real ±1 kPa); varredura α ∈ {0,8,64,128,180,240} × alvo 65..108 × curto GND/5 V/spike ⇒ W3-I7/W3-I9 |
| W3-T15 | Guardas de fonte (texto) | `readTPS` passa `tempTPS` a `m52ProcessTPS`; filtro dentro de `if (m52TpsRawPlausible(...))`; `m52BaroAdcPlausible` (range-check + `isValidBaro`) usado em `setBaroFromSensorReading` **e** em `readBaro` antes de `LOW_PASS_FILTER`; `baroADC` só escrito dentro do `if` plausível; semente de baro em `initialiseMAPBaro` antes de `setBaroFromSensorReading`; `BARO_MIN = 65U` / `BARO_MAX = 108U` intactos; espelhos `firmware/` ≡ `speeduino-m52-adv/speeduino/` |
| W3-T16 | Regressão | suíte inteira das Ondas 1–2 verde (asserts TPS existentes L1386–1474 continuam válidos) |
| W3-T17 | Gate 3 replay (5 `.mlg`) | PASS; reportar contagem de zona AN e mediana `|corr|` vs HEAD |

### 7.2 simavr `speeduino-m52-adv/test/test_m52_perf/test_m52_perf.cpp` (Gate 4)
- **W3-T18** em `test_m52_avr_functional_sanity`: com `s_cfg` (failsafe 20/250, NL ON) — `m52AdvInit()`; 3× `(240,0)` ⇒ 0; 4× `(0,200)` ⇒ 0 (hold); 5ª ⇒ flag ON e out 1; mais 5× `(0,200)` ⇒ out 6 (contador = 10); 9× `(240,0)` ⇒ flag ainda ON, out 6; 10ª ⇒ flag OFF e out 0. Mesmos números exigidos no host (paridade AVR × x86).
- `m52ProcessTPS` continua ≤ 70 µs.

### 7.3 Gates e bancada
Gates 1–4 PASS; Δ SRAM = 0 B (Rev. A1). **Bancada obrigatória** (Ardu-Stim/JimStim + TunerStudio) antes de qualquer uso no carro: medir `tpsADC` com fio de sinal TPS **aberto** na Pazi88 MS41 (o resultado depende do pull do hardware; se ficar dentro da janela a falha é indetectável — registrar), curto GND/5 V no TPS e no baro A5, e confirmar `baro` congelado + PW estável.

---

## 8. Fora de escopo
- **S5 (Rev. A1):** jitter × ganho NL 4× em marcha lenta → (1) Onda de tunes: `ADCFILTER_TPS` ≥ 50 (recomendação do ini), suavizar a inclinação inicial de `nlTpsOutVals`, rever `taeMinChange`/`dfcoTPSThresh` e o switchpoint ITB em marcha lenta; (2) futura mudança de core: `tpsDOT` sobre TPS linear (pré-NL). Proibido reintroduzir histerese sem convergência comprovada em replay.
- N2 (higiene de tunes: `ADCFILTER_TPS`, `CTPSEnabled`, margens de janela, fallback < flood) → Onda de tunes.
- Plausibilidade cruzada TPS×MAP e baro externo × MAP no key-on → futura (risco de falso positivo em ITB).
- `tpsDOT` calculado sobre TPS linear (pré-NL) para AE → mudança no core, futura.
