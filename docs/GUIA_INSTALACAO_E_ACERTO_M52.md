# Fork M52B28 ITB Advanced v3 — Speeduino 202501.7 (Pazi88 MS41 rev 1.3 — Escape com Catalisador)

Pacote de desenvolvimento **v3** pré-configurado para a sua BMW E36 328i (`M52B28`, ITBs E46 M3, etanol, **escape com catalisador**, Pazi88 MS41 rev 1.3 + Arduino Mega 2560 com 6 drivers físicos de ignição e injeção), 100% portátil para a futura migração ao STM32F407 + 6+6 sequencial.

---

## 1. Tudo o que já está pré-configurado neste pacote

1. **Corte de Giro Seguro para Catalisador (`tunes/M52_StageA_All_Settings.msqpart` + `scripts/patch_current_tune_msq.py` + módulo C++ v3):**
   - **`engineProtectType = "Fuel Only"`** (nunca usa `"Spark Only"` com catalisador, evitando etanol cru na colmeia).
   - **`hardCutType = "Full"`**
   - **Soft Limit exato = `6650 RPM`** (`SoftRevLim = 6600 RPM` + `m52SoftLimFineRpm = +50 RPM` via Bit 7), `SoftLimRetard = 6°`, `SoftLimMax = 1.0 s`.
   - **Hard Limit = `6800 RPM`** com **Histerese de `120 RPM`** (`m52RevLimHystRpm = 120 RPM`, faixa 100–150 RPM — libera a injeção limpa em `<= 6680 RPM`).
2. **Sensores e Malha Fechada:**
   - `ADCFILTER_TPS = 8%` (estava `0%` no mapa original).
   - `egoCount = 6` pareado ao módulo **EGO Transport Delay** (`480 ms` lenta → `100 ms` alta).
   - **TPS Plausibility Failsafe** calibrado para o TPS BMW invertido (`tpsMin = 240`, `tpsMax = 45` → janela válida `[20..250]`, fallback automático para Speed Density por Baro).
   - **Charge Temp Blending** pré-calibrado para neutralizar o *heat soak* do IAT no cofre (`40% CLT` na lenta → `0%` em WOT).
3. **Curvas Pré-Preenchidas (Page 15, offsets `106..199`, 94 bytes — 56 bytes livres):**
   - **Non-Linear TPS**, **ITB Blended Load** (com **Opção B**: chave separada Bit 6 `m52ItbIgnVvtEnable` para Ignição + VANOS) e **Wall-Wetting X-Tau** já preenchidos. **Não ligue a carga ITB na ignição e no VANOS com os eixos atuais em kPa**: na mesma carga o ponto sobe até 9°. E não há ganho em converter os eixos: o avanço em MAP já acompanha o enchimento e a altitude. X-Tau e a tabela de aceleração não devem ficar ligados juntos.
4. **Preset VEAL (`tunerstudio/veal_m52_preset.json`):**
   - Filtros customizados, tabela *Lambda Delay* para 6 cilindros e travas de resistência/autoridade com limite de `6650 RPM` (abaixo do Soft Limit).

---

## 2. Mapa de Memória Page 15 (94 bytes — Zero deslocamento do seu mapa)

| Bytes (Page 15) | Módulo | Status na Etapa A (`StageA`) |
| :--- | :--- | :--- |
| `106` | Master Flags (Bits `0..7`) | Failsafe, Charge Temp, EGO Delay e Rev Hyst **ON** |
| `107..122` | TPS Não-Linear (8×2) | Curva preenchida (ativa na Etapa B) |
| `123..142` | Modo ITB Blended + Opção B Ign/VANOS | Curvas preenchidas (ativa na Etapa B) |
| `143..160` | Charge Temp Blending (IAT/CLT) | **ATIVO** |
| `161..182` | Wall-Wetting X-Tau Etanol | Curvas preenchidas (ativa na Etapa C ao zerar `taeRates`) |
| `183..194` | EGO Transport Delay | **ATIVO** |
| `195..197` | TPS Plausibility Failsafe `[20..250]` | **ATIVO** |
| `198..199` | Rev Limiter Fine Soft (`+50`) + Hyst (`120`) | **ATIVO** (`6650 Soft` / `6800 Hard Fuel Cut` / `120 Hyst`) |
| `200..255` | Livre | **56 bytes reservados** |

---

## 3. Fluxo Rápido de Aplicação no Carro

1. **No Mac (via Antigravity):** compila a base `202501.7` com os 6 hooks, audita os 6 drivers de bobina (`pinCoil1..6` em `Wasted COP`), gera o `.hex` + `speeduino_m52_adv.ini` em `dist/` e roda `python3 scripts/patch_current_tune_msq.py CurrentTune.msq dist/` para gerar seus mapas completos `M52_StageA_ReadyToRun.msq` e `M52_StageB_ITB_Blended.msq`.
2. **Teste rápido de 10 s do Baro dedicado (`MPXH6115A6U` na U5, pino `A5`):** chave ligada, motor desligado → mude `useExtBaro = Yes` → se `Barometer` cravar em ~`92 kPa` em SP e se mantiver em `92 kPa` após a partida, mantenha ativado!
3. **Acerto:** use o plugin do TunerStudio, em [CO_PILOT.md](CO_PILOT.md).
