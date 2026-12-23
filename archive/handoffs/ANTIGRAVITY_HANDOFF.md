# ANTIGRAVITY HANDOFF v3 — BMW E36 M52B28 ITB (Speeduino 202501.7 + Pre-Configured Tunes + Virtual Tuner Co-Pilot)

> **Modo Autônomo Autorizado pelo Usuário (macOS):**
> Todas as decisões técnicas estão 100% fechadas e pré-configuradas nos arquivos deste pacote (incluindo os mapas `.msq` gerados a partir do `CurrentTune.msq` real do carro). Você está **autorizado** a criar `venv` Python, instalar dependências (`pyserial`, `fastapi`, `uvicorn`, `platformio` via brew/pipx) e inicializar Git com commits por etapa — **sem pausar**, exceto se a SRAM do ATmega2560 passar de **80%**.

---

## 1. Fonte da Verdade do Hardware e Setup (v3 — Escape com Catalisador)

- **Veículo / Motor:** 1996 BMW E36 328i — `M52B28` (bloco ferro), aspirado, **ITBs E46 M3 (`S54B32`)**, bicos Bosch `0 280 156 052` a 5 bar, rodando em **Etanol** (`stoich = 14.7` escala gasolina; alvos `14.7` lenta/cruzeiro e `12.5` WOT) e **escape COM catalisador**.
- **ECU Atual:** **Pazi88 Speeduino v0.4.3 for MS41 rev 1.3** + **Arduino Mega 2560** (6 drivers físicos de ignição + 6 de injeção, `Wasted COP` + `Semi-Sequential`, `pinLayout = "BMW PnP"`).
- **Firmware base obrigatório:** Speeduino tag **`202501.7`**.
- **⚠️ PATCH CRÍTICO OBRIGATÓRIO 6+3 WASTED COP (Issue #1245):**
  - Garantir `INJ_CHANNELS=6`, `IGN_CHANNELS=3` e auditar `init.cpp` + `board_avr2560.h` (`BMW PnP`, case 55) para garantir `pinMode(..., OUTPUT)` e disparo pareado nos **6 pinos físicos (`pinCoil1..6`)** no modo `IGN_MODE_WASTEDCOP`.
- **Corte de Giro Seguro para Catalisador (JÁ CONFIGURADO nos `.msq` e no módulo v3):**
  - **`engineProtectType = "Fuel Only"`** (JAMAIS usar `"Spark Only"` com catalisador para não jogar etanol cru na colmeia!).
  - **`hardCutType = "Full"`**
  - **Soft Limit exato = `6650 RPM`** (`SoftRevLim = 6600` + `m52SoftLimFineRpm = 50` via Bit 7 `M52_FLAG_REV_HYST`), `SoftLimRetard = 6 deg`, `SoftLimMax = 1.0 s` (aviso suave sem aquecer excessivamente o catalisador).
  - **Hard Limit = `6800 RPM`** com **Histerese de `120 RPM`** (`m52RevLimHystRpm = 120`, dentro da faixa `100–150 RPM` — libera a injeção limpa em `<= 6680 RPM`).
- **Sensores & Atuadores (já aplicados nos `.msq`):**
  - **MAP:** flauta comum nos 6 corpos (~33–34 kPa lenta).
  - **Baro Dedicado (`MPXH6115A6U` U5, pino `A5`):** `baroMin = 10`, `baroMax = 121`. Em `M52_StageA_ReadyToRun.msq`, `useExtBaro` fica `"No"` até o teste de 10 s com chave ligada (~92 kPa em SP); em `M52_StageB_ITB_Blended.msq`, já está `"Yes"`.
  - **TPS:** BMW invertido (`tpsMin = 240`, `tpsMax = 45`), `ADCFILTER_TPS = 8%`, Failsafe janela `[20..250]` com fallback automático para MAP.
  - **Wideband:** Bosch LSU 4.2 + ODG Dakar (`0.2 V = 8.6 AFR`, `4.8 V = 17.3 AFR`), `egoCount = 6` com `m52EgoDelayEnable = Enabled`.
  - **Atuadores:** VANOS simples (`On/Off`) e ICV controlados pela Speeduino.

---

## 2. Fase 1 — Firmware Speeduino `202501.7` (6 Hooks + Telemetria)

1. **Setup & Testes C++ v3:**
   ```bash
   git init
   g++ -std=c++11 -Wall -Wextra -Werror firmware/m52_advanced.cpp tests/test_m52_advanced.cpp -o /tmp/test_m52 && /tmp/test_m52
   ```
2. **Clone `202501.7` e Patch base:**
   ```bash
   git clone --branch 202501.7 --depth 1 https://github.com/speeduino/speeduino.git speeduino-m52-adv
   python3 scripts/apply_m52_fork.py ./speeduino-m52-adv
   ```
3. **Auditoria obrigatória de `pinCoil1..6` (`BMW PnP`, 6+3 Wasted COP):**
   - Conferir `init.cpp`, `globals.h` e `board_avr2560.h`. Aplicar patch se `pinCoil4..6` ficarem fora da inicialização/disparo quando `IGN_CHANNELS == 3`.
4. **Integrar os 6 Hooks no código real da `202501.7`:**
   - **Hook 1 (`speeduino.ino`):** `#include "m52_advanced.h"`, macro `#define M52_CFG ((const struct m52_adv_config_t *)&configPage15.m52AdvFlags)`, chamada `m52AdvInit()` em `setup()`.
   - **Hook 2 (`sensors.cpp` → `readTPS()`):** `currentStatus.TPS = m52ProcessTPS(M52_CFG, (uint8_t)currentStatus.tpsADC, currentStatus.TPS);`
   - **Hook 3 (`speeduino.ino` → `fuelLoad`, `ignLoad`, `vvtLoad`):**
     - `M52_FLAG_ITB_LOAD` (Bit 1): aplica `m52CalcITBLoad(...)` em `fuelLoad` (`veTable` e `afrTable`).
     - `m52UseItbForIgnAndVvt(M52_CFG)` (Bit 6 — Opção B): aplica `m52State.itbLoad` também em `ignLoad` (`advTable1`) e no cálculo de carga do `VVT/VANOS`.
   - **Hook 4 (`corrections.cpp` → `correctionIATDensity()`):** usa `m52CalcChargeTemp(...)` no lugar de `currentStatus.IAT` puro.
   - **Hook 5 (`speeduino.ino` & `corrections.cpp`):** aplica `m52ApplyXTau(...)` antes de somar `inj_opentime_uS`, e `m52EgoStepAllowed(...)` no passo PID de `correctionAFRClosedLoop()`.
   - **Hook 6 (`corrections.cpp` / `engineProtection.cpp` → `checkRevLimit()` e `correctionSoftRevLimit()`):**
     - No Soft Rev Limiter: substituir `configPage4.SoftRevLim * 100` por `m52GetEffectiveSoftRevLim(M52_CFG, (uint16_t)configPage4.SoftRevLim * 100U)` (entrega `6650 RPM` exatos!).
     - No Hard Rev Limiter: substituir a condição simples `currentStatus.RPM >= hardLim` por `m52EvalHardRevCut(M52_CFG, currentStatus.RPM, hardLim)` (garante a histerese de `120 RPM` em `Fuel Only`!).
5. **Expor os 4 Canais Novos de Telemetria (`comms.cpp` / `LOG_ENTRY_SIZE + 4` / `speeduino_m52_adv.ini`):**
   - `m52ItbLoad` (`U08`, `%`), `m52ChargeTemp` (`U08`, `chargeTempC + 40`), `m52XTauCorrPct` (`S08`, `%`), `m52StatusFlags` (`U08`, bitmask).
6. **Build & Entrega em `dist/`:**
   - `pio run -e m52_pazi88_mega2560`
   - Validar **SRAM < 80%** e **Flash < 90%**.
   - Copiar `.hex`, `speeduino_m52_adv.ini`, `tunes/M52_StageA_ReadyToRun.msq`, `tunes/M52_StageB_ITB_Blended.msq` e `tunerstudio/veal_m52_preset.json` para `dist/`.

---

## 3. Fase 2 — App Local `M52 Virtual Tuner Co-Pilot` (macOS)

Evolua `copilot/m52_copilot_engine.py` (v3) em um app web local completo no `venv` do Mac (`http://127.0.0.1:8080`, áudio nativo `say -v Luciana`, `start_copilot.command`):
- **Modo 2 (PADRÃO):** Standalone Super-AutoTune gravando direto na RAM da Speeduino (protocolo CRC32 `202501.7`, trava `±8%`, regularização 2D, Snapshot/Undo com 1 clique, **Burn estritamente manual**).
- **Modo 1 (Comparação):** Proxy Serial-para-TCP transparente (`127.0.0.1:2000`) para rodar TunerStudio + VEAL pago em paralelo.
- **Modo 3 (Offline):** Upload/análise de `.csv` do MegaLogViewer.
- **Travas de segurança confirmadas:** Soft Limit `6650 RPM` / Hard Fuel Cut `6800 RPM` (histerese `120 RPM`, catalisador protegido), alerta `CLT > 100 °C`, bateria `< 12.2 V`, alerta de mistura pobre `> 65% Load` **com supressão total em Cutoff/DFCO/Soft-Hard Cut (`>= 6650 RPM`, `PW <= 0.15 ms`, `TPS < 2%`, `TPSdot < -25%/s`, holdoff `650 ms`)**.


---

## 4. Arquivos Pré-Configurados Já Incluídos neste Kit (v3)

- **`tunes/M52_StageA_All_Settings.msqpart`**: Partial Tune nativo do TunerStudio com todas as configurações da Etapa A já preenchidas (Corte seguro para catalisador `Fuel Only`, Soft `6650 RPM`, Hard `6800 RPM`, Histerese `120 RPM`, `ADCFILTER_TPS = 8%`, `egoCount = 6` e todas as curvas M52 da Page 15).
- **`scripts/patch_current_tune_msq.py`**: Se o usuário tiver o `CurrentTune.msq` local no Mac (ou copiar da pasta do projeto TunerStudio), execute:
  ```bash
  python3 scripts/patch_current_tune_msq.py /caminho/para/CurrentTune.msq ./dist
  ```
  para gerar automaticamente `dist/M52_StageA_ReadyToRun.msq` e `dist/M52_StageB_ITB_Blended.msq` preservando 100% das calibrações existentes.
- **`tunerstudio/veal_m52_preset.json`**: Preset completo do VEAL (filtros customizados com trava `rpm >= 6650`, tabela Lambda Delay 6 cilindros e parâmetros de segurança).
