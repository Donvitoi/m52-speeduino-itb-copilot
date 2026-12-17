# Spec — `w07_ego_delay_corrections` (Onda 7/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **Rev. A1** (REJECT `sil-eng` #90: rearmar `AFRnextCycle` durante bloqueios) · **PRODUCTION_CODE_CHANGE: YES** (`m52_advanced.{h,cpp}` espelhados + `speeduino-m52-adv/speeduino/corrections.cpp`)
**Base:** HEAD `c73bf9c` (Onda 6). Invariantes das Ondas 1–6 continuam obrigatórios.

---

## 1. Contexto real

- Tunes: `egoType="Wide Band"`, `egoAlgorithm="PID"` (KP 30 / KI 50 / KD 1), `egoLimit` **16 %** (StageA) / 10 % (CurrentTune), `egoTPSMax` **100 %** (StageA) / 70 %, `egoMAPMax` **106 kPa**, `egoMAPMin` 26, `ego_min/max_afr` 9,0/19,0 (StageA) e 10,2/16,5, `ego_sdelay` 40 s, `egoTemp` 70 °C, `egoCount` 6/8, `incorporateAFR=Yes`. `m52EgoDelayEnable=Enabled`, `egoDelayRpmBins` 800..6500, `egoDelayMs` 480,320,220,160,120,100.
- Upstream (`corrections.cpp:636–706`): com `egoType>0` e sem DFCO, a cada `egoCount` ignições, se todas as condições valem roda Simple/PID; senão `AFRValue = 100` (o integrador do PID **congela**, não zera). Em DFCO a correção volta a 100. Hook M52 (`:651–657`): `m52EgoStepAllowed()` impõe período mínimo entre passos = atraso de transporte(RPM).

## 2. Achados de auditoria

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **E1** | `corrections.cpp:649` (condições) | **Alta (pobre sob carga)** | StageA tem `egoTPSMax=100 %` e `egoMAPMax=106 kPa` ⇒ EGO **ativo em WOT** com autoridade de **−16 %**. Sonda deslocada/rica-travada, sensor aquecendo com saída dentro de `[ego_min, ego_max]` ou simples divergência entre alvo e VE fazem o PID **empobrecer a plena carga** (detonação/EGT). Nada no fork impõe malha aberta em potência. |
| **E2** | `m52_advanced.cpp:425–445` + `corrections.cpp:640, 702` | Média (wind-up pós-DFCO/transiente) | `egoLastStepMs` só é atualizado quando um passo é permitido. Ao sair de DFCO (ou de qualquer janela em que as condições falharam), `now − last ≥ atraso` já é verdadeiro ⇒ o **1º passo é imediato**, enquanto a sonda ainda lê o gás pobre (ar do DFCO) que leva o próprio atraso de transporte para limpar ⇒ PID enriquece indevidamente → overshoot rico após cada DFCO; o mesmo após WOT/transientes. O módulo de atraso não cobre exatamente o caso que deveria cobrir. |
| **E5 (A1)** | `corrections.cpp:655` + ramos novos | Média (malha não reabre) | O gate `(uint16_t)(ignitionCount − AFRnextCycle) < 32768` exige que `AFRnextCycle` acompanhe o contador. Nos ramos em que o gate não é avaliado (inibição de alta carga — novo nesta onda — e DFCO/`egoType=0` — upstream), `AFRnextCycle` fica parado; após > 32 768 ignições (≈ 109 s @ 6000 rpm, 218 s @ 3000 rpm) a diferença passa da meia-faixa e a malha **só reabre quando o contador dá a volta** (prova `sil-eng` #90: 40 000 ignições → 85 s sem EGO). Não empobrece, mas viola §4. Correção: rearmar `AFRnextCycle = ignitionCount` (leitura **atômica**: `ignitionCount` é `volatile uint16_t` incrementado na ISR `scheduler.cpp:464`) nos ramos de bloqueio. |
| E3 | `m52EgoStepAllowed` L428 | Baixa (aceito) | Bins só validam `[5] > [0]`; bins internos não-monotônicos ⇒ degrau no **tempo** de espera (não na mistura). Sem ação. |
| E4 | tunes | Info (Onda de tunes) | `ego_min/max_afr` devem excluir os valores de trilho da saída analógica do wideband (0 V / 5 V e o código de erro/aquecimento do controlador); `egoTPSMax` ≤ 70 % recomendado. |

Auditado **sem defeito**:
- **Rollover de `millis()`** (49,7 dias): `(nowMs − egoLastStepMs)` em `uint32` modular ⇒ correto através do wrap; `egoLastStepMs = 0` após `m52AdvInit()` ⇒ 1º passo liberado; único efeito de um gap > 2³² ms é atrasar **um** passo em ≤ 2,55 s.
- `egoDelayMs = 0` ⇒ sem espera; `requiredMs ≤ 2550` sem overflow; `m52InterpU8` seguro.
- Passo bloqueado ⇒ `AFRValue = egoCorrection` (mantém) e `AFRnextCycle` avança — sem wind-up do Simple; o PID não é chamado (integrador congelado, `SetOutputLimits` limita o termo I).
- Stall/restart: `runSecs > ego_sdelay` (40 s) bloqueia a malha durante aquecimento da sonda após partida.
- Sonda presa num trilho igual a `ego_min`/`ego_max`: comparação estrita `>`/`<` exclui.

---

## 3. Mudanças de código exatas — `avr-coder`

### 3.1 `m52_advanced.h` (DUAS cópias)
Após `M52_STAT_REV_HARD_LATCH`:
```c
#define M52_STAT_EGO_HILOAD    (1U << 6)  // EGO inhibited at high load (state bit with 85/80 % hysteresis)
```
Após `M52_PROTECT_CUT_FUEL` (bloco da Onda 6):
```c
#define M52_EGO_HILOAD_ON_PCT  85U        // EGO open-loop (power enrichment) at load >= 85 %
#define M52_EGO_HILOAD_OFF_PCT 80U        // ...until load <= 80 %
```
Declarar após `m52EgoStepAllowed`:
```c
// E2: while closed loop is blocked (DFCO, conditions not met, high load) restart the transport-delay timer,
// so the first EGO step after re-entry waits one full delay.
// Returns true when the delay module is active (holdoff applied), false in bypass.
bool m52EgoHoldoff(const struct m52_adv_config_t *cfg, uint32_t nowMs);
// E1: true while EGO must stay open loop at high load (85 % on / 80 % off). Module off -> always false.
bool m52EgoHighLoadInhibit(const struct m52_adv_config_t *cfg, uint8_t loadPct);
```
Comentário do struct de estado: `statusFlags` deixa de ser só telemetria — bit 6 é estado funcional (como `TPS_FAULT`).

### 3.2 `m52_advanced.cpp` (DUAS cópias) — após `m52EgoStepAllowed()`:
```c
bool m52EgoHoldoff(const struct m52_adv_config_t *cfg, uint32_t nowMs) {
  if (m52CfgInvalidOrErased(cfg) ||
      ((cfg->m52AdvFlags & M52_FLAG_EGO_DELAY) == 0U) ||
      (cfg->egoDelayRpmBins[5] <= cfg->egoDelayRpmBins[0])) {
    return false;                                     // delay module off: upstream behaviour
  }
  m52State.egoLastStepMs = nowMs;
  m52State.statusFlags  &= (uint8_t)(~M52_STAT_EGO_WAITING);
  return true;
}

bool m52EgoHighLoadInhibit(const struct m52_adv_config_t *cfg, uint8_t loadPct) {
  if (m52CfgInvalidOrErased(cfg) || ((cfg->m52AdvFlags & M52_FLAG_EGO_DELAY) == 0U)) {
    m52State.statusFlags &= (uint8_t)(~M52_STAT_EGO_HILOAD);
    return false;
  }
  if (loadPct >= M52_EGO_HILOAD_ON_PCT) {
    m52State.statusFlags |= M52_STAT_EGO_HILOAD;
  } else if (loadPct <= M52_EGO_HILOAD_OFF_PCT) {
    m52State.statusFlags &= (uint8_t)(~M52_STAT_EGO_HILOAD);
  }
  return ((m52State.statusFlags & M52_STAT_EGO_HILOAD) != 0U);
}
```
`m52EgoStepAllowed()` **inalterado**. `m52AdvInit()` já zera `statusFlags` (bit 6 incluído).

### 3.3 `corrections.cpp` — `correctionAFRClosedLoop()` (L636–706)
Mudanças, todas sob `#if defined(M52_ADV_FORK)` com o upstream intacto no `#else`/fora do guard.

**(0) (A1)** No topo de `corrections.cpp`, junto dos includes:
```c
#if defined(M52_ADV_FORK)
#include <SimplyAtomic.h>   // atomic read of volatile ignitionCount (same idiom as sensors.cpp/decoders.cpp)
#endif
```

**(a)** Logo após `byte AFRValue = 100U;`:
```c
#if defined(M52_ADV_FORK)
  const uint8_t m52EgoLoad = m52ChargeTempLoadPct(m52UseItbForFuel(M52_CFG), currentStatus.fuelLoad, currentStatus.MAP, currentStatus.baro);
  const bool m52EgoHiLoad = m52EgoHighLoadInhibit(M52_CFG, m52EgoLoad);
#endif
```
(`m52ChargeTempLoadPct` da Onda 5: ITB % ou MAP/baro — mesma definição de carga do W5-I1.)

**(b)** Dentro do `if((configPage6.egoType > 0) && !DFCO)`, logo após `AFRValue = currentStatus.egoCorrection;`:
```c
#if defined(M52_ADV_FORK)
    if (m52EgoHiLoad)
    {
      AFRValue = 100U;                                 // E1: open loop at high load (PID not computed -> I frozen)
      (void)m52EgoHoldoff(M52_CFG, millis());
      ATOMIC() { AFRnextCycle = ignitionCount; }       // E5: keep the ignition gate armed (reopens right after)
    }
    else
#endif
    if(((uint16_t)(ignitionCount - AFRnextCycle)) < UINT16_HALF_RANGE) //…(linha existente)
```

**(c)** No ramo "multivariable check fails" (`else { AFRValue = 100; }`, L702):
```c
      else
      {
#if defined(M52_ADV_FORK)
        (void)m52EgoHoldoff(M52_CFG, millis());        // E2 (AFRnextCycle already advanced above)
#endif
        AFRValue = 100; // If multivariable check fails disable correction
      }
```

**(d)** Fechar o `if` externo com um `else` M52 (DFCO ativo ou `egoType == 0`):
```c
  } //egoType
#if defined(M52_ADV_FORK)
  else
  {
    if (m52EgoHoldoff(M52_CFG, millis()))              // E2: DFCO -> wait one transport delay after exit
    {
      ATOMIC() { AFRnextCycle = ignitionCount; }       // E5: only with the module active (bypass stays upstream)
    }
  }
#endif
```
Clamps finais de autoridade (L704–705) inalterados. Hook de `m52EgoStepAllowed` (L651–657) inalterado.

### 3.4 Não tocar
`m52EgoStepAllowed`, PID library, `egoLimit`/condições upstream, `speeduino.ino`, `globals.h`, `.ini` (bit 6 é exibido pelo canal inteiro `m52StatusFlags` existente; o Co-Pilot só repassa o inteiro), `copilot/`, tunes.

---

## 4. Semântica resultante

| Situação | HEAD | Depois |
|---|---|---|
| Carga ≥ 85 % (WOT) | PID corrige até ±`egoLimit` (pode **empobrecer** 16 %) | `AFRValue = 100` (malha aberta, AFR alvo da tabela); PID congelado |
| Carga cai para 81–84 % | idem | continua 100 (histerese) |
| Carga ≤ 80 % | — | malha reabre **após um atraso de transporte** (480 ms @ 800 rpm … 100 ms @ 6500 rpm), PID retoma o integrador de carga parcial |
| Saída de DFCO / condições voltando | 1º passo imediato (gás ainda pobre) | 1º passo após um atraso de transporte |
| Bit 4 off / Page 15 0x00/0xFF/NULL | upstream | **upstream exato** (holdoff e inibição inativos) |
| Rollover `millis()` | correto | correto (mesma aritmética modular) |

---

## 5. Invariantes

- **W7-I1 (WOT)** Com Bit 4 ligado, carga ≥ 85 % ⇒ `correctionAFRClosedLoop() == 100` e o PID não é computado nesse loop. Em particular, **nunca** `< 100` em carga ≥ 85 %.
- **W7-I2** Histerese: inibição liga em ≥ 85 %, desliga só em ≤ 80 %; entre 81–84 % mantém o estado anterior.
- **W7-I3** Após qualquer loop com DFCO ativo, condições falhas ou inibição de carga, o próximo passo de EGO só ocorre quando `nowMs − t_último_bloqueio ≥ atraso(RPM)` (aritmética `uint32` modular, válida no wrap de 49,7 dias).
- **W7-I4** Autoridade sempre dentro de `[100 − egoLimit, 100 + egoLimit]` (clamps upstream).
- **W7-I5** Bypass (Bit 4 off, 0x00/0xFF/NULL): `correctionAFRClosedLoop()` bit-idêntico ao upstream; bit 6 sempre limpo.
- **W7-I7 (A1)** Após o fim de qualquer bloqueio (alta carga de qualquer duração, DFCO de qualquer duração com módulo ativo) o 1º passo de EGO ocorre em `atraso(RPM)` + no máximo `egoCount` ignições — nunca dependente do wrap de `ignitionCount`. Leitura de `ignitionCount` nos ramos novos sempre dentro de `ATOMIC()`.
- **W7-I6** Zero SRAM nova (bit 6 de `statusFlags` existente; `m52State` 22 B), zero float, espelhos idênticos; demais invariantes do motor inalterados.

---

## 6. Orçamento

| Recurso | Δ |
|---|---|
| SRAM | **0 B** |
| Flash | +100…+250 B |
| Ciclos | `m52ChargeTempLoadPct` (1 divisão 16-bit ≈ 15 µs) + comparações, 1× por loop em `correctionsFuel`; funções novas sem divisões. Benchmarks `m52*` do Gate 4 inalterados. |
| ABI Page 15 / LiveData / `.ini` | 0 |

---

## 7. Testes obrigatórios — `sil-eng` (lista fechada)

### 7.1 Host `tests/test_m52_advanced.cpp` (Gate 3, UBSan fatal)
Funções reais `m52EgoStepAllowed/m52EgoHoldoff/m52EgoHighLoadInhibit/m52ChargeTempLoadPct` + modelo host **literal** de `correctionAFRClosedLoop()` (Simple e PID simplificado com integrador limitado, `ignitionCount/AFRnextCycle`, DFCO, condições), preso ao código por guarda de texto.
| ID | Cenário | Critério |
|---|---|---|
| W7-T1 | Rampa de carga 0→100→0 % com sonda pedindo empobrecer (O2 < alvo) | W7-I1 (100 em ≥ 85 %), W7-I2 (histerese 85/80) |
| W7-T2 | DFCO de 2 s em 1500 e 3500 rpm, sonda lendo pobre (O2 > alvo) até `atraso` ms após a saída | nenhum passo antes de `atraso(RPM)` após a saída (W7-I3); HEAD faria passo imediato (documentar contraste) |
| W7-T3 | Condições falhando (TPS > `egoTPSMax`, MAP fora, CLT frio) e voltando | idem W7-I3 |
| W7-T4 | Rollover: `nowMs` partindo de `0xFFFFFF00` atravessando 0 com passos de 1..50 ms; holdoff antes/depois do wrap | espera correta em ambos os lados; nenhum bloqueio > `atraso` |
| W7-T5 | Bypass: cfg 0x00/0xFF/NULL e Bit 4 off | holdoff não altera `egoLastStepMs`; inibição sempre false; bit 6 limpo; saída == modelo upstream |
| W7-T6 | Autoridade: `egoLimit` 0..255, correções iniciais fora da faixa | W7-I4 |
| W7-T7 | Fuzz 200k (carga, RPM, DFCO, condições, `nowMs` com wraps, cfg aleatória) | W7-I1..I5; 0 UBSan |
| W7-T12 (A1) | `testW7ReopenAfterLongInhibit()`: inibição de alta carga por 100 / 32 000 / 32 767 / 32 768 / 40 000 / 65 536 / 100 000 ignições a 3000 e 6000 rpm; idem DFCO com módulo ativo; DFCO longo com módulo **off** | 1º passo em `atraso(RPM)` + ≤ `egoCount` ignições após o fim do bloqueio (W7-I7); com módulo off, comportamento == upstream (inclusive o atraso por wrap — documentado) |
| W7-T8 | Guardas de fonte | 5 inserções da §3.3 (incl. `#include <SimplyAtomic.h>` e `ATOMIC() { AFRnextCycle = ignitionCount; }` nos 2 ramos) presentes sob `M52_ADV_FORK`; `#else`/upstream intactos; espelhos idênticos |
| W7-T9 | Regressão Ondas 1–6 (incl. asserts existentes de `m52EgoStepAllowed`) | verde |
| W7-T10 | Gate 3 replay 5 `.mlg` | PASS (EGO não é reproduzido no replay; registrar) |

### 7.2 simavr `test_m52_perf.cpp` (Gate 4)
- **W7-T11** em `test_m52_avr_functional_sanity` (Bit 4 ligado em `s_cfg`): `m52EgoHighLoadInhibit(&s_cfg, 84) == false`, `(85) == true`, `(82) == true`, `(80) == false`; `m52EgoHoldoff(&s_cfg, 0xFFFFFFF0UL)` seguido de `m52EgoStepAllowed(&s_cfg, 800, 0x00000100UL) == false` (272 ms < 480) e `m52EgoStepAllowed(&s_cfg, 800, 0x000001D0UL) == true` (480 ms). Paridade AVR × host.

### 7.3 Gates / bancada
Gates 1–4 PASS (Δ SRAM 0 B). Bancada (JimStim + TunerStudio + simulador de wideband 0–5 V): (1) MAP ≥ 85 % baro com sonda "rica" ⇒ `egoCorrection` = 100 e `m52StatusFlags` bit 6 = 1; (2) DFCO → saída: `egoCorrection` parado por ≈ atraso antes de variar.

---

## 8. Fora de escopo
- E3/E4 (bins de atraso, faixas `ego_min/max`, `egoTPSMax`) → Onda de tunes.
- Detecção de sonda travada por variância → futura (exige estado adicional).
- Achado da Onda 6 (`Rolling + Both` religa combustível antes da ignição, #82) → registrar na onda de tunes/Co-Pilot (bloquear `Rolling+Both`) ou onda de firmware dedicada.
