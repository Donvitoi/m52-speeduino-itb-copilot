# Spec — `w08_pazi88_hw_init_sram` (Onda 8/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES** (`speeduino-m52-adv/speeduino/init.cpp`, `board_avr2560.{h,cpp}`, `speeduino.ino`; **nenhuma** mudança em `m52_advanced.*`, `platformio.ini` ou ABI)
**Base:** HEAD `eff7615` (Onda 7). Invariantes das Ondas 1–7 continuam obrigatórios.

---

## 1. Contexto real

- Build `env:m52_pazi88_mega2560` (`platformio.ini:194–201`): `build_unflags=-Os`, `-O2`, `-DINJ_CHANNELS=6 -DIGN_CHANNELS=3 -DM52_ADV_FORK=1 -DM52_DISABLE_SERIAL3=1`, `-fshort-enums`. ✔ conforme `AGENTS.md`.
- Tunes: `pinLayout="BMW PnP"` (ID **31**, `init.cpp:1873`), `sparkMode="Wasted COP"`, `nCylinders=6`, `IgInv="Going Low"` (repouso LOW / carga HIGH), `injLayout=Semi-Sequential`, `dwellcrank=6,0 ms`, `dwellrun=2,0 ms`, `enable_secondarySerial=Disable`.
- Mapa BMW PnP AVR (`init.cpp:1877–1924`): injetores 8,9,10,11,12,**50**; bobinas **40,38,52,48,36,34** (1..6); bomba 45; VANOS 4/26; tacho 49.
- Sequência de boot (`init.cpp:97–238`): `loadConfig` → `initBoard` → `initialiseTimers` → `Serial.begin` → `setPinMapping()` (**`pinMode(pinCoilX, OUTPUT)` em `:2836–2855`**) → `endCoil1..6Charge()` (`:202–211`) → `closeInjector1..6()` (`:220–227`) → `initialiseSchedulers()` (`:238`). Wasted COP 6 cil. com `IGN_CHANNELS=3`: schedules 1..3 → `beginCoil1and4/2and5/3and6Charge` (`:1078–1095`); `pinMode(pinCoil5/6)` e `endCoil6Charge()` condicionados a `WASTEDCOP && nCylinders ≥ 6` ✔.
- Memória (Gate 1, HEAD): `.data+.bss` **7 492 B**, livre **700 B** para pilha (sem heap: zero `malloc`), `m52State` 22 B. `freeRam()` AVR (`board_avr2560.cpp:100–114`) mede `&v − heap` **no instante da chamada** (chamado em `logger.cpp:60` e `comms_legacy.cpp:208`, ambos no topo do loop ⇒ pilha rasa) ⇒ reporta ~700 B mesmo que o pior caso real (loop profundo + ISR aninhada no pico) seja muito menor. O Co-Pilot recusa Burn com `freeRAM < 250 B` (`copilot/web_app.py:283, 519`) usando esse valor otimista.

## 2. Achados de auditoria

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **H1** | `init.cpp:2836–2855` vs `:202–211` | Média (latente, bobina) | `pinMode(pinCoilX, OUTPUT)` é executado com o registrador `PORTx` em 0 ⇒ o pino passa a dirigir **LOW** imediatamente; o nível de repouso só é imposto depois, em `endCoilXCharge()`. Com `IgInv = "Going High"` (driver invertido: LOW = carregando) as 6 bobinas ficam **em dwell** desde `setPinMapping()` até `endCoil*()` (inclui `initCAN`/`secondarySerial.begin`) e a transição para HIGH gera **centelha espúria no boot/reset** (ou dwell longo se algo atrasar). Com o tune atual ("Going Low") LOW é repouso ⇒ seguro hoje, mas um tune/driver invertido queima bobina/IGBT no power-on. |
| **H2** | `board_avr2560.cpp:100–114` | Média (observabilidade de pilha) | `freeRam()` instantâneo não mede o pior caso. Não há como verificar o invariante da campanha **freeRAM ≥ 250 B** nem dar sentido à trava de Burn do Co-Pilot. Falta high-water mark de pilha. |
| **H3** | `init.cpp:182–187` | Baixa-Média (1º boot) | EEPROM virgem (`pinMapping` 255/0) ⇒ `setPinMapping(3)` (Speeduino v0.4), cujo mapa **difere** da placa Pazi88 (ex.: pino 50 = injetor 6 na Pazi88, saída de bobina em outros mapas; bomba = pino 4 = VANOS 1 na Pazi88). Um 1º boot/cranking antes de carregar o tune pode acionar o driver errado. O fork só suporta a Pazi88 BMW PnP. |
| H4 | tunes | Info (Onda de tunes) | `dwellcrank = 6,0 ms` é alto para bobinas COP BMW (aquecimento em cranking longo); revisar `dwellcrank`/`dwellLimit`. |

Auditado **sem defeito**: flags de build e `-O2`; `USE_SERIAL3`/`secondarySerial_AVAILABLE` desligados por `M52_DISABLE_SERIAL3` (`board_avr2560.h:47, 161`; `board_avr2560.cpp:27–29`); `INJ_CHANNELS=6` (injetores 1..6 em OUTPUT e fechados no boot, ativos-HIGH ⇒ `pinMode` LOW = fechado); bobinas 1..6 em OUTPUT e encerradas no boot para Wasted COP 6 cil.; pareamento 1&4/2&5/3&6; schedulers inicializados após o encerramento das bobinas; ISRs de ignição só agem com schedule `RUNNING/PENDING` (estado `.bss` = OFF); `pinResetControl` com nível pré-carregado (upstream); sem `malloc`/`String`.

---

## 3. Mudanças de código exatas — `avr-coder`

### 3.1 H1 — `init.cpp` `setPinMapping()`, dentro de `if(ignitionOutputControl == OUTPUT_CONTROL_DIRECT)` (L2834), **antes** de `pinMode(pinCoil1, OUTPUT);`:
```c
#if defined(M52_ADV_FORK)
    // M52: pre-load the idle (non-charging) level into PORT before the pin becomes an output, so an inverted
    // ("Going High") coil driver never sees a LOW (= charging) glitch at power-on/reset -> no stray dwell/spark.
    const uint8_t m52CoilIdle = (configPage4.IgInv == GOING_HIGH) ? HIGH : LOW;
    digitalWrite(pinCoil1, m52CoilIdle);
    digitalWrite(pinCoil2, m52CoilIdle);
    digitalWrite(pinCoil3, m52CoilIdle);
    digitalWrite(pinCoil4, m52CoilIdle);
    digitalWrite(pinCoil5, m52CoilIdle);
    digitalWrite(pinCoil6, m52CoilIdle);
#endif
```
Notas: em pino ainda em INPUT, `digitalWrite(HIGH)` liga o pull-up interno (nível de repouso do driver invertido; inócuo) e `LOW` não altera nada; o `pinMode(OUTPUT)` seguinte já sai no nível de repouso. Bobinas 5/6 não configuradas como saída (modo ≠ Wasted COP 6 cil.) ficam em repouso pelo pull-up/pull-down. `configPage4.IgInv` já foi carregado por `loadConfig()` (`:148`). `endCoil*()` em `:202–211` permanece (redundante e inofensivo).

### 3.2 H3 — `init.cpp:186`:
```c
#if defined(M52_ADV_FORK)
      setPinMapping(31); //M52 fork: force BMW PnP (Pazi88 MS41) on a blank EEPROM - the only supported board
#else
      setPinMapping(3); //Force board to v0.4
#endif
```

### 3.3 H2 — high-water mark de pilha (0 B SRAM)

**`board_avr2560.h`** (junto de `uint16_t freeRam(void);`, L33):
```c
  #if defined(M52_ADV_FORK)
  void m52PaintFreeRam(void);   // paint the free heap/stack gap at boot (stack high-water mark)
  #endif
```

**`board_avr2560.cpp`** — substituir o corpo de `freeRam()` (L100–114) por:
```c
#if defined(M52_ADV_FORK)
#define M52_STACK_PAINT   0xA5U
#define M52_PAINT_GUARD   64U     // bytes kept unpainted below the painter's own stack pointer

/* M52: fill the gap between heap end and the current stack pointer with a known pattern.
   Called once at the very start of setup(), interrupts masked so no ISR frame is overwritten. */
void m52PaintFreeRam(void)
{
    extern int __heap_start, *__brkval;
    uint8_t sreg = SREG;
    cli();
    uint8_t *p   = (uint8_t *)((__brkval == 0) ? (uintptr_t)&__heap_start : (uintptr_t)__brkval);
    uint8_t *end = (uint8_t *)(uintptr_t)(SP - M52_PAINT_GUARD);
    while (p < end) { *p++ = M52_STACK_PAINT; }
    SREG = sreg;
}

/* M52: returns the MINIMUM free RAM since boot (bytes of the painted gap never touched by the stack).
   Conservative lower bound: excludes the 64 B paint guard. */
uint16_t freeRam(void)
{
    extern int __heap_start, *__brkval;
    const uint8_t *p   = (const uint8_t *)((__brkval == 0) ? (uintptr_t)&__heap_start : (uintptr_t)__brkval);
    const uint8_t *top = (const uint8_t *)(uintptr_t)SP;
    uint16_t n = 0U;
    while ((p < top) && (*p == M52_STACK_PAINT)) { p++; n++; }
    return n;
}
#else
uint16_t freeRam(void)
{
   … corpo upstream atual inalterado …
}
#endif
```
(Incluir `<stdint.h>`/`<avr/io.h>` se ainda não incluídos; `SP`/`SREG`/`cli()` do avr-libc.)

**`speeduino.ino` `setup()`** (L63–64), primeira instrução:
```c
#if defined(M52_ADV_FORK) && defined(CORE_AVR)
  m52PaintFreeRam();
#endif
  currentStatus.initialisationComplete = false; //…(linha existente)
```

Semântica: o canal LiveData `freeRAM` (offset 28, U16, sem mudança de ABI) passa a significar "mínimo livre desde o boot" — exatamente o que a trava de Burn do Co-Pilot (≥ 250 B) pressupõe.

### 3.4 Não tocar
`platformio.ini`, flags, mapa de pinos BMW PnP, `scheduledIO.h`, schedulers, `m52_advanced.*`, `.ini`, `globals.h`, `copilot/`, tunes.

---

## 4. Análise

- **H1:** para "Going Low" (tunes) o comportamento é idêntico (PORT já 0). Para "Going High" elimina ~µs–ms de dwell em 6 bobinas e a centelha espúria no boot. Custo: 6 `digitalWrite` no boot (~30 µs).
- **H3:** só afeta EEPROM virgem; com `pinMapping` válido (tunes) nada muda.
- **H2:** painting ≈ 700 B × ~4 ciclos ≈ 0,2 ms uma vez no boot. `freeRam()` varre só a área ainda pintada (≤ ~700 iterações ≈ ≤ 0,3 ms), chamado por pacote de LiveData (canal 28) — custo no contexto de comms, fora de ISR; aceitável (o loop já tolera jitter maior, p.ex. sync de SD de 8 ms upstream). Valor reportado = limite inferior (desconta 64 B de guarda + pilha de `setup()`).
- **Corridas:** o painting roda com interrupções mascaradas e restaura `SREG`; `freeRam()` só lê memória (uma ISR concorrente que aprofunde a pilha apenas reduz o valor — direção conservadora).

---

## 5. Invariantes

- **W8-I1** Para todo `IgInv`, cada `pinCoil1..6` entra em OUTPUT já no nível de repouso (`GOING_HIGH ⇒ HIGH`, `GOING_LOW ⇒ LOW`); nenhuma borda de carga→repouso antes de `initialiseSchedulers()`.
- **W8-I2** EEPROM virgem ⇒ mapa BMW PnP (ID 31); EEPROM com `pinMapping` válido ⇒ mapa do tune (inalterado).
- **W8-I3** `freeRam()` (M52) é monotônico não-crescente ao longo da execução e ≤ ao valor instantâneo upstream no mesmo ponto; nunca escreve memória.
- **W8-I4** Build: `-O2`, `INJ_CHANNELS=6`, `IGN_CHANNELS=3`, `M52_ADV_FORK=1`, `M52_DISABLE_SERIAL3=1` presentes; `Serial3` ausente do ELF.
- **W8-I5** SRAM estática Δ = 0 B (7 492 B), zero float, zero `malloc`; ABI Page 15/LiveData/`.ini` inalterados; demais invariantes do motor inalterados.
- **W8-I6 (campanha)** Pior caso medido de `freeRAM` (high-water) ≥ 250 B em bancada.

---

## 6. Orçamento

| Recurso | Δ |
|---|---|
| SRAM estática | **0 B** |
| Flash | +100…+200 B |
| Boot | +≈ 0,25 ms |
| Runtime | `freeRam()` ≤ ~0,3 ms por pacote LiveData (contexto de comms) |
| ABI | 0 |

---

## 7. Testes obrigatórios — `sil-eng` (lista fechada)

### 7.1 Host `tests/test_m52_advanced.cpp` (Gate 3) — guardas de fonte / build
| ID | Critério |
|---|---|
| W8-T1 | `platformio.ini` `[env:m52_pazi88_mega2560]` contém `build_unflags = -Os`, `-O2`, `-DINJ_CHANNELS=6`, `-DIGN_CHANNELS=3`, `-DM52_ADV_FORK=1`, `-DM52_DISABLE_SERIAL3=1`; `board_avr2560.h` mantém os dois guards `!defined(M52_DISABLE_SERIAL3)` |
| W8-T2 | Mapa BMW PnP AVR inalterado (injetores 8,9,10,11,12,50; bobinas 40,38,52,48,36,34) |
| W8-T3 | Bloco H1 presente **antes** de `pinMode(pinCoil1, OUTPUT)` dentro de `OUTPUT_CONTROL_DIRECT`, com as 6 linhas `digitalWrite(pinCoilN, m52CoilIdle)` e a expressão `(configPage4.IgInv == GOING_HIGH) ? HIGH : LOW` |
| W8-T4 | `setPinMapping(31)` sob `M52_ADV_FORK` no ramo de EEPROM virgem; `#else` upstream `setPinMapping(3)` intacto |
| W8-T5 | `m52PaintFreeRam()` é a 1ª instrução de `setup()` sob `M52_ADV_FORK && CORE_AVR`; `freeRam()` M52 não contém atribuição a memória (só leitura) e o upstream está no `#else` |
| W8-T6 | Regressão Ondas 1–7 verde |

### 7.2 Gate 1 (gate-runner)
- **W8-T7** SRAM 7 492 B (Δ 0), livre 700 B, `m52State` 22 B; `avr-nm` do ELF **sem** símbolos `Serial3`/`_ZN…Serial3`; Flash ≤ teto.

### 7.3 simavr (Gate 4) — `test_m52_perf.cpp`
- **W8-T8** Se `board_avr2560.cpp` estiver linkado no ambiente `megaatmega2560_sim_unittest` com `M52_ADV_FORK`: `m52PaintFreeRam()`; `uint16_t a = freeRam();` chamar uma função `noinline` recursiva que consome ≥ 200 B de pilha (array local `volatile`); `uint16_t b = freeRam();` ⇒ `b ≤ a − 200` e `freeRam()` subsequente ≤ `b` (monotônico). Se não estiver linkado nesse ambiente, documentar e cobrir via W8-T5 + bancada (não alterar `platformio.ini` para isso).
- Tetos de ciclos atuais mantidos.

### 7.4 Bancada (obrigatória)
- **W8-T9** Osciloscópio/analisador nos 6 pinos de bobina (40,38,52,48,36,34) durante power-on, reset por botão e reset por DTR (TunerStudio), com `IgInv` = "Going Low" **e** "Going High": nenhum pulso de carga nem borda de centelha antes do 1º evento de ignição sincronizado.
- **W8-T10** 10 min de Ardu-Stim varrendo 800–7000 rpm com TunerStudio + Co-Pilot fazendo polling: canal `freeRAM` (agora high-water) ≥ **250 B**; registrar o valor no handoff.

---

## 8. Fora de escopo
- H4 (`dwellcrank`/`dwellLimit`) → Onda de tunes.
- Medição de pilha do loop completo no simavr → Onda 10 (`w10_simavr_full_ecu_suite`).
- Achado da Onda 6 (`Rolling + Both`) segue registrado para tunes/Co-Pilot.
