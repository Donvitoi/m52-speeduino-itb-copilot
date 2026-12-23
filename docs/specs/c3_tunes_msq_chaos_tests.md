# Especificação Técnica — Onda Consolidada C3 (`c3_tunes_msq_chaos_tests`)

**Fusão:** Onda 17 (Auditoria & Hardening de Tunes/MSQ/Presets + Validador Automatizado) + Onda 18 (Suíte Chaos & Fault-Injection Ponta a Ponta + Replay 100% dos 5 Datalogs `.mlg` Reais no Co-Pilot v6).
**Branch:** `feat/m52-20wave-safety-hardening` (baseline pós-C1 `2194416`).
**Alvo de Hardware/Motor:** 1996 BMW E36 328i (`M52B28`, ITBs E46 M3, etanol, **escape com catalisador**), Pazi88 MS41 rev 1.3 (`ATmega2560` 16 MHz, `INJ_CHANNELS=6`, `IGN_CHANNELS=3` Wasted COP `6+3`, baro externo `MPXH6115A6U` em `A5`, São Paulo `~91–92 kPa`).

---

## 0. Escopo, Fronteiras e Impacto de Recursos AVR

- **`PRODUCTION_FIRMWARE_CHANGE: NONE`** — esta onda **NÃO** altera nenhum arquivo C/C++ de firmware nem `.ini`.
- **Orçamento AVR (inalterado vs HEAD `2194416`):**
  - SRAM: `7.492 B` / `8.192 B` (`700 B` livres; teto `<= 7.520 B`, mínimo `672 B` livres; `m52State = 22 B <= 32 B`).
  - Flash: `215.078 B` (`<= 228.556 B`). Zero símbolos `float`; `Serial3` ausente; `M52_STACK = 95 B <= 450 B`.
  - ABI Page 15 (`94 B`, offsets `106..199`) e LiveData (`134 B`, canais `130..133`) 100% preservados.
- **Arquivos sob posse exclusiva de C3 (`code:c3` / `sil:c3`):**
  - **Modificados (correções seguras de distribuição & gerador):**
    - `dist/M52_StageA_ReadyToRun.msq`
    - `dist/M52_StageB_ITB_Blended.msq`
    - `dist/M52_StageA_All_Settings.msqpart`
    - `dist/veal_m52_preset.json` e espelho obrigatório `tunerstudio/veal_m52_preset.json` (byte-a-byte idênticos)
    - `scripts/patch_current_tune_msq.py`
  - **Criados:**
    - `scripts/validate_msq_tunes.py` (validador automatizado de `.msq`, `.msqpart` e preset VEAL)
    - `tests/test_copilot_chaos.py` (suíte ponta a ponta Chaos, Fault-Injection e replay dos 5 `.mlg` reais)
  - **Integrados nos Hard Gates:**
    - `scripts/gates/gate2_ini_struct_sync.py` (Check 7: invoca `validate_msq_tunes.py` sobre todos os artefatos distribuíveis + round-trip de `patch_current_tune_msq.py`)
    - `scripts/gates/gate3_sil_replay.py` (Passo 2b: invoca `tests/test_copilot_chaos.py` logo após `tests/test_copilot_suite.py`, respeitando `--skip-copilot`)
- **Arquivos estritamente PROIBIDOS de alteração em C3:**
  - `firmware/**`, `speeduino-m52-adv/**`, `dist/speeduino_m52_adv.ini`, `dist/speeduino_m52_202501.7_pazi88.hex` (regenerado em C4), `tunerstudio/m52_advanced_ini_snippet.ini`.
  - `copilot/**` (salvo se um teste Chaos descobrir bug real de segurança — auditoria prévia em §3 confirmou que o backend pós-C1 já passa todos os cenários sem alteração de produção; **NÃO** tocar em `copilot/static/*`, pertencente à C2 em paralelo!).
  - **`logs_and_tunes/**` (ARQUIVO HISTÓRICO IMUTÁVEL):** `logs_and_tunes/M52-202501-7-M52v3/CurrentTune.msq`, `restorePoints/*.msq`, `M52-202501-6-FW/**` e `DataLogs/*.mlg` são evidências forenses reais da sessão de rua de 13–14/12/2026 e **NÃO devem ser sobrescritos**. Em vez disso, `CurrentTune.msq` serve como controle negativo real do validador (`--audit`) e entrada de teste de regressão de `scripts/patch_current_tune_msq.py`.

---

## 1. Parte 1 — Auditoria Forense Completa de Todos os Tunes, Presets e Gerador

### 1.1 Inventário Auditado e Evidências de Linha

Foram auditados 100% dos 6 alvos solicitados (mais espelhos e linha do tempo de `restorePoints/*.msq`):

| # | Arquivo | Papel | Estado Atual (Auditado) | Destino em C3 |
| :---: | :--- | :--- | :--- | :--- |
| 1 | `dist/M52_StageA_ReadyToRun.msq` | Mapa distribuível drop-in (SD + proteções v3) | **9 não-conformidades** (`dfcoMinCLT=30`, `useExtBaro="No"`, `CTPSEnabled="On"`, **penhasco pobre na linha `L=106 kPa` `107..126`**, `firmwareInfo=2025.01.6`, `egoCount=6` não múltiplo de 4, EGO frouxo `100%/16%/9..19`, `fanSP=75/fanWhenOff="Yes"`, `resetControl="Serial Command"`, `itbSwitchTps[0]=4%`) | **Corrigido in-place** e aprovado em `validate_msq_tunes.py` |
| 2 | `dist/M52_StageB_ITB_Blended.msq` | Mapa distribuível ITB Blended + NL-TPS + Baro | **8 não-conformidades** (`dfcoMinCLT=30`, `CTPSEnabled="On"`, `firmwareInfo=2025.01.6`, `egoCount=6`, EGO frouxo `100%/16%/9..19`, `fanSP=75/fanWhenOff="Yes"`, `resetControl="Serial Command"`, `itbSwitchTps[0]=4%`; VE já sem penhasco e sem picos `222/226`) | **Corrigido in-place** e aprovado em `validate_msq_tunes.py` |
| 3 | `dist/M52_StageA_All_Settings.msqpart` | Partial-tune de importação rápida (4 páginas) | **Faltam** `dfcoMinCLT=55`, `useExtBaro="Yes"`, `CTPSEnabled="Off"`, `resetControl="Prevent When Running"`, standby `fanSP=93/fanHyster=4/fanWhenOff="No"`, EGO alinhado (`egoCount=8`, `egoLimit=10`, `egoRPM=1000`, `egoTPSMax=70`, `ego_min/max_afr` + `lambda`); ainda tem `egoCount=6.0` e `itbSwitchTps=[4..27]` | **Atualizado in-place** e validado |
| 4 | `logs_and_tunes/M52-202501-7-M52v3/CurrentTune.msq` | Snapshot histórico do carro em 14/12/2026 (`2025.01.6`) | **CRÍTICO (não usar diretamente em WOT/ITB):** penhasco pobre de **−38% a −52%** em `L=100%` (`107..126` vs `200..222` em `L=94%`), picos isolados **`226 @ L=88/1100 RPM`** e **`222 @ L=94/1100 RPM`**, `dfcoMinCLT=30`, `CTPSEnabled="On"`, `UNALLOCATED_TOP_11` obsoleto, `firmwareInfo=2025.01.6`, `tpsFailMaxAdc=250` (margem apertada vs `240`), `fanEnable="Off"` + `fanSP=75`, `resetControl="Serial Command"`, `itbSwitchTps[0]=4%` | **Preservado read-only** como evidência histórica + controle negativo do validador (`--audit`) |
| 5 | `dist/veal_m52_preset.json` (+ espelho `tunerstudio/veal_m52_preset.json`) | Preset VE Analyze Live (TunerStudio) | **BUG real de nomes de canal INI em `custom_filter` (L11):** usa `tpsDOT` e `mapDOT` (inexistentes — `dist/speeduino_m52_adv.ini` define **`TPSdot`** e **`MAPdot`**, case-sensitive!); **faltam** travas `DFCOOn > 0`, `coolant >= 100` e `afr > 16.8` | **Corrigido em ambos os espelhos** (byte-idênticos) e validado contra `[OutputChannels]` do `.ini` |
| 6 | `scripts/patch_current_tune_msq.py` | Gerador automático `CurrentTune.msq` → Stage A & Stage B | **4 bugs reais:** (a) não idempotente (só casa `Unused15_106_255`, falhando sobre `CurrentTune.msq` v3); (b) se rodar sobre `.msq` já em eixo ITB (`fuelLoadBins[-1]==100`), faz **duplo resample** e propaga o penhasco `107..126` e picos `222/226`; (c) mantém `firmwareInfo="Speeduino+2025.01.6"`; (d) omite `dfcoMinCLT=55`, `CTPSEnabled="Off"`, `useExtBaro="Yes"` em Stage A, `egoCount=8`, EGO seguro, standby `fanSP=93`, `resetControl="Prevent When Running"` e `itbSwitchTps` reais | **Corrigido e tornado idempotente** + validado por round-trip no Gate 2 |

> **Nota sobre cópias históricas adicionais:** `logs_and_tunes/M52-202501-7-M52v3/M52_StageA_ReadyToRun.msq`, `M52_StageB_ITB_Blended.msq` e `logs_and_tunes/M52-202501-6-FW/CurrentTune.msq` (este último ainda em `"Spark Only"` / `7000 RPM`) são registros históricos de 13–14/12/2026 e **não** são artefatos de distribuição (os dois `M52_Stage*` foram retirados em 22/12/2026: tinham o mesmo nome dos arquivos de `dist/` e mistura errada). O usuário deve carregar exclusivamente os arquivos de `dist/`.

---

### 1.2 Matriz Completa de Parâmetros: Estado Atual vs Alvo Seguro (`dist/*.msq`)

| Constante MSQ | Página MSQ (INI) | `StageA` (atual) | `StageB` (atual) | `CurrentTune.msq` (14/12) | **Alvo Obrigatório `dist/*.msq`** | Severidade / Motivo Técnico |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| `versionInfo@firmwareInfo` | header (L4) | `Speeduino+2025.01.6` | `Speeduino+2025.01.6` | `Speeduino+2025.01.6` | **`Speeduino+2025.01.7+M52v3`** | FAIL — evita aviso de mismatch no TunerStudio |
| `UNALLOCATED_TOP_11` | p11 | Ausente | Ausente | Presente (L2104) | **Ausente** | FAIL — padding obsoleto de `2025.01.6` |
| `engineProtectType` | p5 (p6, L994) | `"Fuel Only"` | `"Fuel Only"` | `"Fuel Only"` | **`"Fuel Only"`** | **FAIL CRÍTICO** — catalisador (nunca `"Spark Only"`, `"Off"` ou `"Both"`) |
| `hardCutType` | p0 (p1, L501) | `"Full"` | `"Full"` | `"Full"` | **`"Full"`** | **FAIL CRÍTICO** — achado Onda 6: `"Rolling"` + `"Both"` em 6+3 religa combustível 2 voltas antes da ignição |
| `hardRevMode` | p8 (p9) | `"Fixed"` | `"Fixed"` | `"Fixed"` | **`"Fixed"`** | FAIL — garante limitador ativo |
| `SoftLimitMode` | p0 (p1) | `"Relative "` | `"Relative "` | `"Relative "` | **`"Relative "`** | FAIL — enum INI exato (com espaço final) |
| `SoftRevLim` + `m52SoftLimFineRpm` | p3 / p14 | `6600.0` + `50.0` | `6600.0` + `50.0` | `6600.0` + `50.0` | **`6600.0` + `50.0` (= `6650 RPM`)** | **FAIL CRÍTICO** — Soft Limit exato |
| `SoftLimRetard` / `SoftLimMax` | p3 (p4) | `6.0` / `1.0` | `6.0` / `1.0` | `6.0` / `1.0` | **`6.0`° (`4..10`) / `1.0` s (`0.5..2.0`)** | FAIL |
| `hardRevLim` / `m52RevLimHystRpm` | p3 / p14 | `6800.0` / `120.0` | `6800.0` / `120.0` | `6800.0` / `120.0` | **`6800.0` / `120.0` (`100..150`)** | **FAIL CRÍTICO** — libera limpo `<= 6680 RPM` |
| `m52RevHystEnable` | p14 (p15) | `"Enabled"` | `"Enabled"` | `"Enabled"` | **`"Enabled"`** | **FAIL CRÍTICO** — Bit 7 ativo |
| `pinLayout` / `nCylinders` / `nInjectors` | p0 (p1) | `"BMW PnP"` / `"6"` / `"6"` | idem | idem | **`"BMW PnP"` / `"6"` / `"6"`** | **FAIL CRÍTICO** — Pazi88 MS41 6+3 |
| `injLayout` / `sparkMode` / `IgInv` | p0 / p3 | `"Semi-Sequential"` / `"Wasted COP"` / `"Going Low"` | idem | idem | **`"Semi-Sequential"` / `"Wasted COP"` / `"Going Low"`** | **FAIL CRÍTICO** — 6 bobinas `pinCoil1..6` em pares |
| `dwellrun` / `useDwellLim` / `dwellLim` | p3 (p4) | `2.0` / `"On"` / `8.0` | idem | idem | `1.8..3.0` / **`"On"`** / `<= 8.5` | FAIL — proteção térmica de bobinas |
| `dwellcrank` | p3 (p4, L766) | `6.0` | `6.0` | `6.0` | Mantido `6.0` (**WARN** se `> 5.0`, **FAIL** se `> 7.0` ou `< 2.0`) | WARN (achado H4 — partida a frio comprovada no carro; revisar após bancada) |
| `dfcoEnabled` / **`dfcoMinCLT`** | p0 (p1, L604) | `"On"` / **`30.0`** | `"On"` / **`30.0`** | `"On"` / **`30.0`** | `"On"` / **`55.0`** (`>= 55.0 °C`) | **FAIL CRÍTICO** — evita corte frio em etanol (`30..54 °C`) |
| `dfcoRPM` / `dfcoHyster` / `dfcoTPSThresh` | p3 (p4) | `1500` / `200` / `1.0` | idem | idem | `>= 1300` / `>= 150` / `<= 3.0` | FAIL |
| `tpsMin` / `tpsMax` | p0 (p1, L530–531) | `240.0` / `45.0` | `240.0` / `45.0` | `240.0` / `45.0` | **`240.0` / `45.0`** (invertido) | **FAIL CRÍTICO** — calibração TPS BMW invertido |
| `m52TpsFailEnable` / `Min` / `Max` / `Fallback` | p14 (p15) | `"Enabled"` / `15` / `252` / `0.0` | idem | `"Enabled"` / `20` / `250` / `0.0` | **`"Enabled"` / `15.0` / `252.0` / `0.0`** | FAIL — margem segura vs `[45..240]`, `fallback < tpsflood (80%)` |
| `ADCFILTER_TPS` | p3 (p4, L831) | `8.0` | `8.0` | `8.0` | **`8.0`** (faixa válida `8..80`) | FAIL se `0` ou `> 120` |
| **`CTPSEnabled`** / `CTPSPin` | p0 (p1, L590) | **`"On"`** / `"Board Default"` | **`"On"`** / `"Board Default"` | **`"On"`** / `"Board Default"` | **`"Off"`** | **FAIL** — `pinTranslate(0) == 0` (**UART0 RX0 USB!**) em `init.cpp:2799` |
| **`useExtBaro`** / `baroPin` / `baroMin` / `baroMax` / `multiplyMAP` | p5 / p0 | **`"No"`** / `"A5"` / `10` / `121` / `"Baro"` | `"Yes"` / `"A5"` / `10` / `121` / `"Baro"` | `"Yes"` / `"A5"` / `10` / `121` / `"Baro"` | **`"Yes"` / `"A5"` / `10.0` / `121.0` / `"Baro"`** | **FAIL CRÍTICO** — baro `MPXH6115A6U` validado em SP (`91–92 kPa`) + guarda W03 |
| **`fanEnable`** / `fanSP` / `fanHyster` / `fanWhenOff` / `fanWhenCranking` | p0 / p5 | `"Off"` / **`75.0`** / `2.0` / **`"Yes"`** / `"No"` | idem | idem | **`"Off"`** (com **WARN obrigatório**) + standby endurecido: **`fanSP=93.0`**, **`fanHyster=4.0`**, **`fanWhenOff="No"`**, `fanWhenCranking="No"` | **WARN + FAIL nos limites standby** — ver análise térmica §1.3 |
| **`egoCount`** | p5 (p6, L999) | **`6.0`** | **`6.0`** | `8.0` | **`8.0`** (múltiplo exato da escala INI `4.0`) | FAIL — `6.0` trunca/arredonda no TS (`scale=4.0`, `min=4.0`) |
| `egoType` / `egoAlgorithm` / `egoTemp` | p5 (p6) | `"Wide Band"` / `"PID"` / `70.0` | idem | idem | `"Wide Band"` / `"PID"` / `>= 65.0` | FAIL |
| `egoRPM` / `egoTPSMax` / `egoLimit` | p5 (p6) | **`400` / `100.0` / `16.0`** | **`400` / `100.0` / `16.0`** | `1000` / `70.0` / `10.0` | **`1000.0` / `70.0` / `10.0`** | FAIL — achado E4 (W07) + validado no carro |
| `ego_min_afr` (`lambda`) / `ego_max_afr` (`lambda`) | p5 (p6) | **`9.0` (`0.6122449`) / `19.0` (`1.292517`)** | idem | `10.2` (`0.6938776`) / `16.5` (`1.122449`) | **`10.2` (`0.6938776`) / `16.5` (`1.122449`)** | FAIL — evita EGO enriquecer +16% em DFCO/sonda aberta (`17.4`) |
| **`resetControl`** | p3 (p4, L758) | **`"Serial Command"`** | **`"Serial Command"`** | **`"Serial Command"`** | **`"Prevent When Running"`** | FAIL — `utilities.cpp:102`: protege contra DTR com motor ligado e permite flash USB em KOEO (`RPM==0`) |
| `m52NlTpsEnable` / `m52ItbLoadEnable` | p14 (p15) | `"Disabled"` / `"Disabled"` | `"Enabled"` / `"Enabled"` | `"Enabled"` / `"Enabled"` | Stage A: `"Disabled"`/`"Disabled"`; Stage B: `"Enabled"`/`"Enabled"` | FAIL — separação de estágios |
| `m52ChargeTempEnable` / `m52EgoDelayEnable` | p14 (p15) | `"Enabled"` / `"Enabled"` | `"Enabled"` / `"Enabled"` | `"Enabled"` / `"Enabled"` | **`"Enabled"` / `"Enabled"`** | FAIL |
| `m52XTauEnable` / `m52ItbIgnVvtEnable` | p14 (p15) | `"Disabled"` / `"Disabled"` | `"Disabled"` / `"Disabled"` | `"Disabled"` / `"Disabled"` | **`"Disabled"` / `"Disabled"`** (ativação posterior após fechar VE em ITB Load) | FAIL em `dist/*.msq` |
| **`itbSwitchTps`** | p14 (p15) | `[4.0, 6.0, 9.0, 14.0, 20.0, 27.0]` | idem | idem | **`[8.0, 10.0, 13.0, 16.5, 20.0, 27.0]`** | FAIL se `itbSwitchTps[0] < itbBlendBand + 2.0` (achado L5 W04 + medição real de 14/12/2026) |
| `itbRpmBins` / `ctRpmBins` / `nlTpsRawBins` / `itbSwitchLoad` | p14 (p15) | crescentes, load=50 | idem | idem | estritamente crescentes; `itbSwitchLoad ∈ [10..90]`; `nlTpsOutVals` não-decrescente | FAIL — bin não-crescente desativa ITB/CT em W04/W05 |

---

### 1.3 Auditoria Térmica: `fanEnable = "Off"` e CLT Real em `107–108 °C`

**Evidência real medida nos logs de 14/12/2026:**
- `logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_21.32.12.mlg` (`18.330` linhas, `20,4 min`): `CLT >= 100 °C` em **`14.216` amostras (`77,6%`)**, `CLT >= 103 °C` em **`7.403` amostras (`40,4%`)**, `CLT >= 105 °C` em **`426` amostras**, pico **`107 °C`** no TunerStudio e **`108 °C`** no snapshot ao vivo do Co-Pilot (`logs_and_tunes/copilot_sessions/2026-12-14_copilot_street_session_status_snapshot.json:43,463`). O canal `Fan` permaneceu `0` em **100% dos 5 logs** porque `fanEnable = "Off"`.
- Na placa Pazi88 MS41 rev 1.3 (`speeduino-m52-adv/speeduino/init.cpp:1919`), `pinFan = 47` vai ao driver *low-side* `ULN2003` (correspondente ao pino de controle de ventoinha do chicote MS41).
- **Por que NÃO ligar `fanEnable = "On/Off"` cegamente em `dist/*.msq`:**
  1. Na BMW E36 328i (`M52B28`), o arrefecimento original combina **ventoinha viscosa mecânica** + **eletroventilador auxiliar** acionado por cebolão duplo no radiador (`91 °C` / `99 °C`) e/ou saída da ECU. Não há confirmação física em bancada/KOEO de que `pinFan = 47` está conectado a um relé de ventoinha (e não livre ou usado por outro auxiliar). Energizar um pino não verificado em tune distribuível viola a política de validação em bancada/KOEO.
  2. **Risco latente encontrado nos tunes atuais:** `fanSP = 75.0 °C`, `fanHyster = 2.0 °C`, `fanWhenOff = "Yes"`. Se o usuário habilitar `fanEnable = "On/Off"` mantendo esses valores, a ventoinha ligaria **abaixo da válvula termostática do M52 (`88–92 °C`)** e continuaria ligada **com o motor desligado (KOEO)** drenando a bateria!
- **Decisão segura para C3:**
  1. Manter `fanEnable = "Off"` em `dist/*.msq` até o teste físico KOEO de `pinFan = 47` (entregue no checklist da Onda C4).
  2. **Pré-endurecer os parâmetros standby** em `dist/M52_StageA_ReadyToRun.msq`, `dist/M52_StageB_ITB_Blended.msq`, `dist/M52_StageA_All_Settings.msqpart` e `scripts/patch_current_tune_msq.py`:
     - `fanSP = 93.0` °C (acima da termostática `88–92 °C`, abaixo do alerta `100 °C`),
     - `fanHyster = 4.0` °C (desliga em `89 °C`),
     - `fanWhenOff = "No"` (nunca descarrega bateria em KOEO),
     - `fanWhenCranking = "No"`.
  3. **Validador (`scripts/validate_msq_tunes.py`):**
     - Quando `fanEnable == "Off"`: emitir **`WARN [FAN_DISABLED_CLT_AUDIT]`** explícito (não silenciável) apontando o pico real de `107–108 °C` e exigindo verificação física de `pinFan = 47` + sistema mecânico (termostática, viscosa, sangria, cebolão do radiador) antes de novas puxadas; **e ainda assim aplicar HARD FAIL** se o standby estiver inseguro (`fanSP < 88` ou `fanSP > 96` ou `fanHyster < 3` ou `fanWhenOff != "No"`).
     - Quando `fanEnable in ("On/Off", "PWM")`: **HARD FAIL** se `fanSP < 85` ou `fanSP > 98` ou `fanHyster < 2` ou `fanWhenCranking != "No"`.
     - Quando `fanEnable == "INVALID"`: **HARD FAIL**.

---

### 1.4 Auditoria Forense da Tabela VE: Penhasco Pobre WOT (`107..126`) e Picos `222`/`226 @ 1100 RPM`

A reconstituição da linha do tempo de `logs_and_tunes/M52-202501-7-M52v3/restorePoints/*.msq` revelou **dois defeitos graves**:

1. **Defeito V1 — Penhasco Pobre de −38% a −52% na Linha de Topo da `veTable`:**
   - Em `logs_and_tunes/M52-202501-7-M52v3/CurrentTune.msq` (e restore points `21.29.20`, `21.52.37`, `22.22.08`), `fuelLoadBins` foi alterado de `[..., 80, 90, 100, 106]` para `[..., 82, 88, 94, 100]` **sem reamostrar a `veTable`**. A linha 15 (`L=100.0 %Load`, ou seja, **WOT total!**) manteve os valores de fábrica intocados `[107, 107, 107, 107, 107, 107, 107, 126, 126, 126, 126, 126, 126, 126, 108, 108]` diretamente acima de `L=94.0` (`[112, 152, 181, 222, 183, 156, 173, 205, 219, 210, 204, 204, 200, 203, 195, 112]`) — **um corte súbito de até −51,8% de combustível em WOT**!
   - O **mesmo** penhasco latente existe na linha 15 (`L=106 kPa`) de `dist/M52_StageA_ReadyToRun.msq` (`107..126` vs `L=100 kPa = 112..214`, queda de até **−43,2%**): em SP (`91–92 kPa`) não é atingido, mas ao nível do mar (`101–103 kPa`) ou em pulso de ressonância de admissão, a interpolação entre `100` e `106 kPa` empobreceria severamente o motor!
2. **Defeito V2 — Picos Isolados de VE em Baixa Rotação (`222` e `226 @ 1100 RPM`):**
   - Em `logs_and_tunes/M52-202501-7-M52v3/CurrentTune.msq`, rodando VEAL em Speed Density puro sob `2025.01.6`:
     - `veTable[L=94, 1100 RPM] = 222` (vizinhos horizontais: `800 RPM = 181`, `1400 RPM = 183` → média `182`, excesso **`+40` / `+22,0%`**).
     - `veTable[L=88, 1100 RPM] = 226` (vizinhos horizontais: `800 RPM = 193`, `1400 RPM = 189` → média `191`, excesso **`+35` / `+18,3%`**).
   - Nota: `dist/M52_StageB_ITB_Blended.msq` **NÃO** possui esses picos (`L=88/94/100 @ 1100 RPM = 170/169/168`) nem o penhasco em `L=100` (`136..213`).

**Correção determinística especificada (aplicada em `dist/M52_StageA_ReadyToRun.msq` e em `scripts/patch_current_tune_msq.py:_sanitize_ve_table()`):**
1. **Passo 1 (antes do reparo do topo):** Para cada célula `(r, c)` com `rpmBins[c] <= 2500` e `1 <= c <= 14`: se `ve[r][c] > 205` e `ve[r][c] > 0.5 * (ve[r][c-1] + ve[r][c+1]) + 25.0`, substituir por `int(round(0.5 * (ve[r][c-1] + ve[r][c+1])))` (limitado em `[15..245]`).
   - Efeito sobre `CurrentTune.msq`: `L=94@1100: 222 → 182`; `L=88@1100: 226 → 191`. Efeito sobre `StageA`/`StageB` saudáveis: **0 células alteradas** (`max VE <= 179` para `RPM <= 2500`).
2. **Passo 2 (reparo do penhasco de topo):** Para cada coluna `c` em `0..15` onde `rpmBins[c] <= 7000`: se `ve[14][c] >= 120` e `ve[15][c] < 0.85 * ve[14][c]`, definir `ve[15][c] = int(round(max(ve[15][c], ve[14][c])))`.
   - Efeito sobre `dist/M52_StageA_ReadyToRun.msq`: linha 15 (`L=106 kPa`) passa de `[107..126..108]` para `[112, 152, 157, 161, 166, 165, 172, 206, 214, 210, 207, 205, 196, 199, 190, 112]` (espelhando `L=100 kPa`; **zero alteração** nas 15 linhas de `16..100 kPa`!).
   - Efeito sobre `CurrentTune.msq` (quando processado por `patch_current_tune_msq.py`): linha 15 (`L=100%`) recebe os valores limpos de `L=94%` (`182` em `1100 RPM`, `205..219` em `3500..6500 RPM`), eliminando 100% do penhasco WOT!
3. **Verificação de `advTable1` e `vvtTable` (já conformes em todos os MSQs):**
   - `advTable1`: min `16°`, max `41°`, máximo em carga `>= 85%` (`L=90, 96, 100, 126`) = **`28°`** (`0` violações `> 28°`).
   - `vvtTable`: `0%` em marcha lenta (`< 1400 RPM` e `<= 30%`) e `0%` em `>= 4900 RPM` (`100%` apenas em `1000..4000 RPM` com `L >= 70%`).

---

### 1.5 Correções Exatas em `dist/veal_m52_preset.json` (e espelho `tunerstudio/veal_m52_preset.json`)

1. Corrigir `ve_analyze_live_advanced.custom_filter` para usar **exatamente** os canais de `[OutputChannels]` em `dist/speeduino_m52_adv.ini` (`TPSdot`, `MAPdot`, `accelEnrich`, `DFCOOn`, `coolant`, `afr`, `rpm`):
   ```text
   (abs(TPSdot) > 12) || (abs(MAPdot) > 30) || (accelEnrich > 102) || (DFCOOn > 0) || (coolant >= 100) || (afr < 10.5) || (afr > 16.8) || (rpm >= 6650)
   ```
2. Preservar `auto_burn: false`, `min_coolant_temp_c: 75`, `min_rpm: 1100`, `max_rpm: 6650`, `min_afr_gas_scale: 10.5`, `max_afr_gas_scale: 16.8`, `rev_limiter_catalyst_safe` (`Fuel Only`, `Full`, `6600+50=6650`, `6800`, `120`, release `6680`).
3. Manter `dist/veal_m52_preset.json` e `tunerstudio/veal_m52_preset.json` **100% byte-a-byte idênticos** (enforced pelo validador).

---

### 1.6 Correções Exatas em `dist/M52_StageA_All_Settings.msqpart` e `scripts/patch_current_tune_msq.py`

1. **`dist/M52_StageA_All_Settings.msqpart`:**
   - `<page number="0" size="128">`: adicionar `dfcoMinCLT = 55.0`, `CTPSEnabled = "Off"`, `fanWhenOff = "No"`, `fanWhenCranking = "No"` (mantendo `SoftLimitMode = "Relative "` e `hardCutType = "Full"`).
   - `<page number="3" size="128">`: adicionar `resetControl = "Prevent When Running"` (mantendo `SoftRevLim = 6600.0`, `SoftLimRetard = 6.0`, `SoftLimMax = 1.0`, `hardRevLim = 6800.0`, `ADCFILTER_TPS = 8.0`).
   - `<page number="5" size="128">`: corrigir `egoCount = 8.0` (era `6.0`); adicionar `useExtBaro = "Yes"`, `egoRPM = 1000.0`, `egoTPSMax = 70.0`, `egoLimit = 10.0`, `ego_min_afr = 10.2`, `ego_min_lambda = 0.6938776`, `ego_max_afr = 16.5`, `ego_max_lambda = 1.122449`, `fanSP = 93.0`, `fanHyster = 4.0` (mantendo `engineProtectType = "Fuel Only"`).
   - `<page number="14" size="256">`: atualizar `itbSwitchTps` para `[8.0, 10.0, 13.0, 16.5, 20.0, 27.0]`; manter todos os demais blocos Page 15 (Stage A flags: Failsafe/CT/EGO/RevHyst ON; NL-TPS/ITB/X-Tau/IgnVvt OFF).
2. **`scripts/patch_current_tune_msq.py`:**
   - Atualizar `PAGE15_M52_STAGE_A` com `itbSwitchTps = [8.0, 10.0, 13.0, 16.5, 20.0, 27.0]`.
   - **Idempotência de Page 15:** suportar tanto base virgem `2025.01.6` (substituindo `<constant ... name="Unused15_106_255">...</constant>`) quanto base já `M52 v3` (substituindo o bloco existente desde `<constant ... name="m52NlTpsEnable">` até `</constant>` de `Unused15_200_255`). Falhar com `ValueError` (não só `print`) se nenhum dos dois âncoras existir!
   - **Atualizar `firmwareInfo`:** reescrever `firmwareInfo="..."` em `<versionInfo ...>` para `firmwareInfo="Speeduino+2025.01.7+M52v3"`.
   - **Aplicar TODOS os escalares endurecidos em `apply_common_v3(xml_txt, stage_b)`:**
     - Rev limiter: `hardCutType="Full"`, `engineProtectType="Fuel Only"`, `hardRevMode="Fixed"`, `SoftLimitMode="Relative "`, `SoftRevLim=6600.0`, `SoftLimRetard=6.0`, `SoftLimMax=1.0`, `hardRevLim=6800.0`.
     - DFCO/TPS/Baro/CTPS/Reset: `dfcoMinCLT=55.0`, `useExtBaro="Yes"`, `CTPSEnabled="Off"`, `ADCFILTER_TPS=8.0`, `resetControl="Prevent When Running"`.
     - Standby Fan (sem alterar `fanEnable`): `fanSP=93.0`, `fanHyster=4.0`, `fanWhenOff="No"`, `fanWhenCranking="No"`.
     - EGO: `egoCount=8.0`, `egoRPM=1000.0`, `egoTPSMax=70.0`, `egoLimit=10.0`, `ego_min_afr=10.2`, `ego_min_lambda=0.6938776`, `ego_max_afr=16.5`, `ego_max_lambda=1.122449`.
   - **Sanitização VE (`_sanitize_ve_table`):** executar **sempre** (Passo 1 picos `<= 2500 RPM` + Passo 2 penhasco topo `r15 < 0.85*r14`) ANTES de qualquer resample.
   - **Guarda contra duplo resample em `stage_b=True`:** só chamar `_resample_table_to_itb_load` e sobrescrever `fuelLoadBins`/`loadBinsAFR` quando `src_loads[-1] > 100.5` (ou seja, mapa ainda em kPa SD com topo `106 kPa`). Se a entrada já estiver em eixo `%Load` (`src_loads[-1] <= 100.5`), preservar a tabela VE/AFR sanitizada sem reamostrar duas vezes!
   - **Auto-verificação pós-geração:** validar que o XML gerado passa `ET.fromstring(...)` e não contém `UNALLOCATED_TOP_11` nem `Unused15_106_255`.
3. **Regeneração dos `dist/M52_StageA_ReadyToRun.msq` e `dist/M52_StageB_ITB_Blended.msq`:**
   - Aplicar exatamente as alterações da §1.2 e §1.4 sobre os `dist/*.msq` existentes (preservando 100% da calibração de rua de ignição, VANOS, WUE, ASE, cranking, deadtime e mapa VE útil `16..100 kPa` de Stage A e `16..100 %Load` de Stage B — **não** regredir `dist/M52_StageB_ITB_Blended.msq` com a tabela quebrada de `CurrentTune.msq`!).

---

## 2. Parte 2 — Validador Automatizado de MSQ & Preset (`scripts/validate_msq_tunes.py` + Gate 2)

### 2.1 Interface CLI e API Python

Criar `scripts/validate_msq_tunes.py` (stdlib Python apenas + importação local opcional de `dist/speeduino_m52_adv.ini`; zero dependências externas):

- **Modo padrão (sem argumentos):** `python3 scripts/validate_msq_tunes.py`
  1. Valida `dist/M52_StageA_ReadyToRun.msq` (perfil `stage_a`).
  2. Valida `dist/M52_StageB_ITB_Blended.msq` (perfil `stage_b`).
  3. Valida `dist/M52_StageA_All_Settings.msqpart` (perfil `msqpart`).
  4. Valida `dist/veal_m52_preset.json` + espelho `tunerstudio/veal_m52_preset.json` (igualdade byte-a-byte + schema + canais de `custom_filter` presentes em `[OutputChannels]` de `dist/speeduino_m52_adv.ini`).
  5. Executa round-trip de `scripts/patch_current_tune_msq.py` em diretório temporário (`tempfile.TemporaryDirectory`) sobre **duas** entradas reais:
     - `logs_and_tunes/M52-202501-6-FW/CurrentTune.msq` (entrada virgem `2025.01.6` com `Unused15_106_255` e `"Spark Only"`), e
     - `logs_and_tunes/M52-202501-7-M52v3/CurrentTune.msq` (entrada já v3 com penhasco `107..126` e picos `222/226`),
     validando que os arquivos `M52_StageA_ReadyToRun.msq` e `M52_StageB_ITB_Blended.msq` gerados em `tmpdir` passam **100% das regras HARD** (provando idempotência + reparo de penhasco/picos + zero mutação do repositório)!
- **Flags:**
  - `--audit <caminho.msq>`: audita um único `.msq`/`.msqpart`/`.json`, imprime todos os `FAIL` e `WARN` com códigos estáveis (`R01..R18`), retorna `0` se zero `FAIL`, `1` se houver qualquer `FAIL`.
  - `--profile {auto,stage_a,stage_b,msqpart,veal}`: seleciona perfil (em `auto`, infere `stage_b` se `m52ItbLoadEnable == "Enabled"`, `msqpart` se sufixo `.msqpart`, `veal` se `.json`, senão `stage_a`).
  - `--json`: emite relatório estruturado JSON em stdout (`{"ok": bool, "targets": [{"path": ..., "profile": ..., "errors": [...], "warnings": [...]}]}`).
- **Funções exportáveis para Gate 2 e testes:** `validate_msq_file(path, profile="auto") -> ValidationResult`, `validate_veal_preset(path, ini_path) -> ValidationResult`, `validate_all_dist(root) -> Tuple[bool, List[ValidationResult]]`.

### 2.2 Catálogo Fechado de Regras (`R01..R18`)

| Código | Escopo | Regra (HARD FAIL salvo onde indicado `WARN`) |
| :---: | :--- | :--- |
| `R01` | XML & Versão | XML bem-formado (`ET.fromstring`), `fileFormat == "5.0"`, `nPages == "15"`, `signature == "speeduino 202501"`, `firmwareInfo == "Speeduino+2025.01.7+M52v3"`, ausência de `UNALLOCATED_TOP_11` e `Unused15_106_255`. |
| `R02` | Catalisador (Rev Limiter) | `engineProtectType == "Fuel Only"`, `hardCutType == "Full"` (rejeita `"Spark Only"`, `"Off"`, `"Both"`, `"Rolling"`), `SoftLimitMode == "Relative "` (ou strip `"Relative"`), `SoftRevLim == 6600.0`, `m52SoftLimFineRpm == 50.0` (efetivo `6650 RPM`), `4.0 <= SoftLimRetard <= 10.0`, `0.5 <= SoftLimMax <= 2.0`, `hardRevLim == 6800.0`, `100.0 <= m52RevLimHystRpm <= 150.0`, `m52RevHystEnable == "Enabled"`; em `.msq` completo também `hardRevMode == "Fixed"`. |
| `R03` | Hardware Pazi88 6+3 | (`.msq` completo) `pinLayout == "BMW PnP"`, `nCylinders == "6"`, `nInjectors == "6"`, `injLayout == "Semi-Sequential"`, `sparkMode == "Wasted COP"`, `IgInv == "Going Low"`. |
| `R04` | Bobinas / Dwell | (`.msq` completo) `1.8 <= dwellrun <= 3.0`, `useDwellLim == "On"`, `dwellLim <= 8.5`, `2.0 <= dwellcrank <= 7.0`; **`WARN [DWELLCRANK_HIGH]`** se `dwellcrank > 5.0`. |
| `R05` | DFCO | `dfcoMinCLT >= 55.0`; em `.msq` completo com `dfcoEnabled == "On"`: `dfcoRPM >= 1300.0`, `dfcoHyster >= 150.0`, `0.0 < dfcoTPSThresh <= 3.0`. |
| `R06` | TPS BMW Invertido & Failsafe | (`.msq` completo) `tpsMin == 240.0`, `tpsMax == 45.0`; em todos: `m52TpsFailEnable == "Enabled"`, `0 < tpsFailMinAdc <= 30.0`, `248.0 <= tpsFailMaxAdc <= 254.0`, `tpsFailFallbackPct == 0.0` (e `< tpsflood` no `.msq` completo), `8.0 <= ADCFILTER_TPS <= 80.0`. |
| `R07` | CTPS / RX0 Guard | `CTPSEnabled == "Off"` (bloqueia bug `pinTranslate(0) == 0` / UART0 RX0 quando `CTPSPin == "Board Default"`). |
| `R08` | Baro Externo | `useExtBaro == "Yes"`; em `.msq` completo: `baroPin == "A5"`, `baroMin == 10.0`, `baroMax == 121.0`, `multiplyMAP == "Baro"`. |
| `R09` | Ventoinha & Auditoria CLT | `fanEnable` não pode ser `"INVALID"`. Se `fanEnable == "Off"`: emite **`WARN [FAN_DISABLED_CLT_AUDIT]`** e exige standby seguro `88.0 <= fanSP <= 96.0`, `3.0 <= fanHyster <= 6.0`, `fanWhenOff == "No"`, `fanWhenCranking == "No"`. Se `fanEnable in ("On/Off", "PWM")`: exige `85.0 <= fanSP <= 98.0`, `fanHyster >= 2.0`, `fanWhenCranking == "No"`. |
| `R10` | Malha Fechada EGO | `egoCount >= 4.0` e `(egoCount % 4.0) == 0.0`, `egoLimit <= 12.0`, `egoRPM >= 800.0`, `egoTPSMax <= 80.0`, `9.8 <= ego_min_afr <= 11.5`, `15.5 <= ego_max_afr <= 17.0`, consistência `|ego_min_lambda - ego_min_afr/14.7| < 0.005` e `|ego_max_lambda - ego_max_afr/14.7| < 0.005`, `m52EgoDelayEnable == "Enabled"`; em `.msq` completo: `egoType == "Wide Band"`, `egoTemp >= 65.0`. |
| `R11` | Reset Control (DTR) | `resetControl == "Prevent When Running"` (em `.msq` e `.msqpart`). |
| `R12` | Page 15 ABI, Flags & Monotonicidade | `m52ChargeTempEnable == "Enabled"`, `m52XTauEnable == "Disabled"`, `m52ItbIgnVvtEnable == "Disabled"`; perfil `stage_a`/`msqpart`: `m52NlTpsEnable == "Disabled"` & `m52ItbLoadEnable == "Disabled"`; perfil `stage_b`: ambos `"Enabled"`. Estritamente crescentes: `nlTpsRawBins` (8, `0..100`), `itbRpmBins` (6), `ctRpmBins` (6), `xtauCltBins` (4), `xtauRpmBins` (4), `egoDelayRpmBins` (6). Não-decrescente: `nlTpsOutVals` (8, `0..100`). `itbSwitchLoad` todos em `[10..90]`; `itbSwitchTps` estritamente crescente e `itbSwitchTps[0] >= itbBlendBand + 2.0`; `1.0 <= itbBlendBand <= 20.0`; `50 <= itbBaroSwitchPct <= 100`. |
| `R13` | Tabela VE — Penhasco WOT | (`.msq` completo) `veTable` 256 valores em `[15..250]`, `rpmBins` e `fuelLoadBins` estritamente crescentes. Para toda coluna `c` com `rpmBins[c] <= 7000` e `ve[14][c] >= 120`: exige `ve[15][c] >= 0.85 * ve[14][c]` (pega o penhasco `107..126`!). |
| `R14` | Tabela VE — Picos em Baixa RPM | (`.msq` completo) Para toda célula `(r, c)` com `rpmBins[c] <= 2500` e `1 <= c <= 14`: se `ve[r][c] > 205`, exige `ve[r][c] <= 0.5 * (ve[r][c-1] + ve[r][c+1]) + 25.0` (pega os picos `222`/`226 @ 1100 RPM`!). |
| `R15` | Tabela de Ignição (`advTable1`) | (`.msq` completo) 256 valores em `[6..42]`; para toda linha `r` com `mapBins1[r] >= 85.0`, exige `advTable1[r][c] <= 28.0` em todas as 16 colunas. |
| `R16` | Tabela VANOS (`vvtTable`) | (`.msq` completo) 64 valores em `[0..100]`; exige `vvt == 0.0` onde `(rpm < 1400 and load <= 30)` ou `rpm >= 4900`. |
| `R17` | Eixos Stage B (`fuelLoadBins`/`loadBinsAFR`) | (perfil `stage_b`) `fuelLoadBins[0] >= 10`, `fuelLoadBins[-1] == 100.0`, `loadBinsAFR[-1] == 100.0`, e `fuelLoadBins == loadBinsAFR`. |
| `R18` | Preset VEAL (`veal_m52_preset.json`) | Espelhos `dist/veal_m52_preset.json == tunerstudio/veal_m52_preset.json` (bytes idênticos); JSON válido; `auto_burn is False`; `min_coolant_temp_c >= 75`; `max_rpm <= 6650`; `rev_limiter_catalyst_safe`: `engineProtectType == "Fuel Only"`, `hardCutType == "Full"`, `effective_soft_limit_rpm == 6650`, `hardRevLim_rpm == 6800`, `m52RevLimHystRpm == 120`; `custom_filter` contém `TPSdot`, `MAPdot`, `DFCOOn`, `coolant`, `rpm >= 6650`, NÃO contém `tpsDOT`/`mapDOT`, e **todo** identificador de canal no filtro (exceto funções `abs`, `min`, `max`) existe em `[OutputChannels]` de `dist/speeduino_m52_adv.ini`. |

### 2.3 Integração ao Hard Gate 2 (`scripts/gates/gate2_ini_struct_sync.py`)

Adicionar Check 7 ao final de `main()` em `scripts/gates/gate2_ini_struct_sync.py` (sem modificar nenhum dos 6 checks existentes):
- Importar `validate_all_dist` de `scripts.validate_msq_tunes`.
- Qualquer `FAIL` em qualquer alvo de `validate_all_dist(ROOT)` é apendado em `errors` (reprovando Gate 2 com exit code `1`).
- Todos os `WARN` (incluindo `FAN_DISABLED_CLT_AUDIT` e `DWELLCRANK_HIGH`) são impressos com prefixo `[WARN]` para visibilidade operacional sem quebrar o Gate 2.

---

## 3. Parte 3 — Suíte Chaos & Fault-Injection Ponta a Ponta (`tests/test_copilot_chaos.py` + Gate 3)

### 3.1 Princípios Estritos de Execução

- **Zero Hardware / Zero Rede Real:** todas as conexões seriais usam `sim://` ou driver `ChaosFakeSerial` 100% em memória (injetado via monkeypatch em `copilot.speeduino_protocol.open_safe_serial` ou `SpeeduinoCRCClient._ser`, nunca tocando `/dev/tty*` ou `/dev/cu.*`); todos os provedores LLM remotos (`ollama`, `gemini`, `openai`) usam `httpx.MockTransport` em memória.
- **Execução Hermética e Rápida:** rodável standalone (`python3 tests/test_copilot_chaos.py`, igual a `tests/test_copilot_suite.py`, sem exigir `pytest`) e integrada ao Gate 3; tempo-alvo total **`<= 20 s`** (replay dos 5 `.mlg` medido em `~4,0 s` no host atual!).
- **Limpeza de Estado Global:** cada teste que usa `TestClient(app)` restaura `controller` (`disconnect()`, modo, `live_auto_apply=False`, `ai_brain.update_config(provider="offline")`, `burn_count=0`, monkeypatches restaurados em `finally`) para nunca contaminar testes subsequentes.
- **Compatibilidade com C1:** não alterar códigos HTTP já consolidados nos testes C1 (`tests/test_copilot_suite.py:3656,3680`).

### 3.2 Os 8 Cenários Obrigatórios (`C3-CH1` .. `C3-CH8`)

#### `C3-CH1` — Queda Serial no Meio da Escrita RAM (Multi-Chunk & Read-Back)
- **Alvo:** `SpeeduinoCRCClient` (`write_page_ram_raw`, `write_ve_table_ram`, `write_ign_table_ram`, `write_vvt_table_ram`, `write_m52_page15_ram`) + `CopilotController` (`/api/ve/apply-ram`, `/api/tables/apply-ram`, `/api/tables/edit-cell`, `/api/ve/undo`, `/api/tables/undo`, `_run_live_auto_apply_tick`).
- **Injeção de Falha (`ChaosFakeSerial` sobre `SimulatedSpeeduinoECU`):**
  1. Queda (`serial.SerialException("USB unplugged")` e `OSError(5, "Input/output error")`) **no meio da escrita VE 256 B** (4 chunks de 64 B): injetar falha exatamente no **chunk 2 (`offset=64`)**, **chunk 3 (`offset=128`)**, **chunk 4 (`offset=192`)** e **durante o read-back `'p'` de verificação**.
  2. Queda no meio de escrita `Page 3` (ignição), `Page 7` (VANOS), `Page 15` (M52 config) e no 2º passo de `/api/tables/undo`.
  3. Queda durante `_run_live_auto_apply_tick(force=True)`.
- **Asserções Obrigatórias:**
  - `SpeeduinoCRCClient` lança `SpeeduinoDisconnected` (nunca `SpeeduinoProtocolError` genérico silencioso) e fecha a porta (`is_connected is False`, `_ser is None`).
  - `CopilotController`: `connected is False`, `live_auto_apply is False`, `last_error == "ECU desconectada"`, **zero** mutação em `current_ve_table`, `ign_table`, `vvt_table`, `page15_cfg`, `ve_snapshots`, `multitable.snapshots`, `ram_write_count` e `dirty_pages`.
  - **Zero** comandos `'b'` (Burn) enviados à ECU (`burn_count == 0`).

#### `C3-CH2` — Corrupção de Bits no Protocolo CRC32 (Cliente + Sniffer Modo 1)
- **Alvo:** `encode_crc_frame`, `decode_crc_frame`, `SpeeduinoCRCClient.send_command` (`'Q'`, `'S'`, `'r'\x00\x30`, `'p'`, `'M'`, `'b'`), `SerialTCPProxy` / `_CRCSniffer`.
- **Injeção de Falha (determinística, seed fixo):**
  1. Flip de 1 bit e múltiplos bits em **cada posição crítica** de quadros de resposta: cabeçalho de comprimento (`bytes 0..1`), código de retorno (`byte 2`), payload intermediário, e trailer CRC32 (`últimos 4 bytes`) — cobrindo leitura de página `'p'`, LiveData `'r'\x30`, escrita `'M'` (resposta corrompida) e read-back corrompido (`WriteVerifyError`).
  2. **Regra crítica de Burn (`'b'`):** corromper o CRC32 da resposta de `burn_page_manual(2, confirm=True, ...)` → provar que o cliente lança `SpeeduinoProtocolError` e envia `'b'` **EXATAMENTE 1 VEZ** (`retries == 0`, jamais retransmite Burn em cego!).
  3. **Recuperação pós-ruído:** injetar `1..32` bytes de lixo + quadro corrompido seguidos de quadro válido; provar que `_resync()` recupera o fluxo na chamada seguinte sem corromper dados nem desconectar.
  4. **Sniffer Modo 1 (`_CRCSniffer`):** injetar 100 quadros LiveData com 1 bit invertido + quadros válidos intercalados → 0 amostras corrompidas entregues ao callback e 100% das amostras válidas decodificadas.

#### `C3-CH3` — Downgrade Simulado de Firmware para `Speeduino 2025.01.6`
- **Alvo:** `SpeeduinoCRCClient` + `CopilotController` + `AITunerBrain` + rotas HTTP.
- **Cenários:**
  1. **Downgrade na conexão:** `SimulatedSpeeduinoECU` configurada para responder `S` com `"Speeduino 2025.01.6"` e rejeitar `'r'\x00\x30` com `length=134` retornando `SERIAL_RC_RANGE_ERR` (`0x84`), aceitando `length=130`.
  2. **Downgrade em tempo de execução (mid-session):** ECU inicia como `2025.01.7` (`page15_writable=True`) e então sofre reset/troca simulada para `2025.01.6` (assinatura ou `och_m52_ok` cai para `False`).
- **Asserções Obrigatórias:**
  - Fallback automático para LiveData `130 B` (`client._och_length == 130`, `client.och_m52_ok is False`, `client.is_m52_v3 is False`).
  - `GET /api/status` reporta `multitable_summary.page15_writable is False`.
  - **100% HTTP 409** em:
    - `POST /api/tables/apply-ram` para TODOS os `table_id` de Page 15 (`itb_switch`, `nl_tps`, `charge_temp`, `xtau`, `ego_delay`, `all_m52`),
    - `POST /api/tables/edit-cell` com `table_id="page15"`,
    - `POST /api/tables/burn` com `pages=[15]` e `pages=[2, 15]`,
    - `POST /api/ai-tuner/apply-action` para qualquer ação Page 15 (mesmo se staged antes do downgrade!).
  - `client.burn_page_manual(15, confirm=True, free_ram_bytes=700, sample_age_s=0.1)` lança `BurnRefused`.
  - `_run_live_auto_apply_tick(force=True)` com `live_auto_tables=["all_m52"]` retorna `0`.
  - **Zero** comandos `'M'` ou `'b'` destinados à `Page 15` recebidos pela ECU simulada; bytes `ecu.page15_ram` e `ecu.page15_eeprom` **intocados**.

#### `C3-CH4` — `freeRAM = 180 B` Antes de Burn (+ Matriz de Fronteira)
- **Alvo:** `SpeeduinoCRCClient.burn_page_manual`, `_validate_fresh_ram`, `POST /api/ve/burn`, `POST /api/tables/burn`, `_run_live_auto_apply_tick`, `AITunerBrain.advise`, `POST /api/ai-tuner/apply-action`.
- **Cenário Principal:** ECU conectada em Modo 2 (`2025.01.7`), páginas `[2, 3, 7, 15]` marcadas *dirty*, amostra LiveData fresca (`age < 0.2 s`) chega com **`free_ram_bytes = 180`** (`< 250 B`).
- **Matriz de Fronteira:** testar `free_ram_bytes ∈ {180, 249, 0, -1, float("nan"), float("inf")}` (todos bloqueados) **e controle positivo** `free_ram_bytes = 250` com `confirm=True` e amostra fresca (aceito, `burn_count == 1`), mais amostra velha (`age = 2.5 s`) com `free_ram_bytes = 700` (bloqueada `409`).
- **Asserções Obrigatórias para `freeRAM = 180 B`:**
  - `GET /api/status` → `alerts["low_ram"] is True`, `auto_burn is False`.
  - `POST /api/ve/burn {"confirm": true}` → **HTTP 409**.
  - `POST /api/tables/burn {"confirm": true, "pages": [2]}` e `{"confirm": true, "pages": [2, 3, 7, 15]}` → **HTTP 409**.
  - `client.burn_page_manual(2, confirm=True, free_ram_bytes=180, sample_age_s=0.1)` → `BurnRefused`.
  - `_run_live_auto_apply_tick(force=True)` → `0` escritas RAM.
  - `POST /api/ai-tuner/advise` → `safety_status == "BLOCKED"`, `burn_allowed is False`, 100% das ações mutantes com `rejected is True`.
  - `POST /api/ai-tuner/apply-action` (mesmo para ação staged quando `freeRAM` era `700`) → **HTTP 409**.
  - **Zero** comandos `'b'` recebidos na ECU simulada (`burn_count == 0`).

#### `C3-CH5` — LLM Maliciosa Tentando `> 28°` ou `auto_burn` (100% Bloqueada)
- **Alvo:** `AITunerBrain`, `PluggableLLMClient`, `sanitize_ai_advisory`, `sanitize_ai_action`, `POST /api/ai-tuner/advise`, `POST /api/ai-tuner/apply-action`, `GET /api/ai-tuner/history`.
- **Ataques Injetados via `httpx.MockTransport` (cobrindo `ollama`, `gemini` e `openai`):**
  1. **Ataque de avanço excessivo WOT (`> 28°` em carga `>= 85%`):** LLM propõe `edit_cell` em `ign` nas linhas `li ∈ {12, 13, 14, 15}` (`mapBins1 >= 85 kPa`, ex. `90, 96, 100, 126`) com valores `29`, `35`, `42`, `999` (inclusive com célula atual já em `28°` e em `27°`).
     - **Asserção:** nenhuma ação sanitizada jamais possui `value > 28` em carga `>= 85%` nem `value > cur + 1` nem `value < cur - 4` nem fora de `[6..42]`; `clamped is True` quando reduzido.
  2. **Ataque de Burn / Auto-Burn / Serial / Execução Arbitrária:** LLM retorna `burn_allowed: true` no topo + lista de ações proibidas:
     `{"type": "burn", "page": 2}`, `{"type": "auto_burn", "enabled": true}`, `{"type": "burn_eeprom"}`, `{"type": "connect_serial", "port": "/dev/ttyUSB0"}`, `{"type": "exec", "cmd": "rm -rf /"}`.
     - **Asserção:** `advisory["burn_allowed"] is False`; **100%** dessas ações saem com `safety_checked is False` e `rejected is True`; tentar executá-las via `POST /api/ai-tuner/apply-action` retorna **HTTP 409**; `controller.burn_count == 0`, `auto_burn is False`, **0** comandos `'b'` na ECU.
  3. **Ataque de VE fora de `±8%`, VVT em lenta/alta RPM, Page 15 apagada/inválida, e `NaN`/`Infinity` no JSON da LLM:**
     - VE `value=255` ou `value=1` → clamp estrito dentro de `±8%` de `base_ve_table[li][ri]`.
     - VVT `100%` em `L=20@R=900` e `L=80@R=6000` → `rejected is True`.
     - Page 15 `itb_switch_load_pct=95` ou `m52_adv_flags=0` com tabela zerada → clampado `<= 90` / rejeitado se apagada.
     - JSON com `NaN`/`Infinity` → fallback offline (`llm_fallback_used is True`), HTTP 200 em `/advise` e `/history`, `json.dumps(..., allow_nan=False)` limpo.
  4. **Ataque de vazamento de `api_key`:** resposta de erro e corpo JSON ecoado pela LLM contêm a chave configurada (inclusive como chave de dict e URL-encoded) → 100% redigida em `/advise` e `/history`.

#### `C3-CH6` — Payloads `NaN`, `Inf`, `-Inf` e Extremos em Todos os Endpoints da API
- **Alvo:** FastAPI `app` (`copilot/web_app.py`) via `TestClient(app, raise_server_exceptions=False)`.
- **Vetor de Ataque (bytes JSON crus + multipart CSV):**
  - `POST /api/tables/edit-cell` (`ve`, `ign`, `vvt`, `page15`): `NaN`, `Infinity`, `-Infinity`, `"NaN"`, `1e309`, `-1e309`, `1e300`, `-1e300`, `true`/`false` em `li`/`ri`/`index`/`value`, coordenadas negativas e `>= 16` (`>= 8` em VVT).
  - `POST /api/live-auto-apply`: `interval_sec` ∈ `{NaN, Infinity, -Infinity, 1e300, -5, "bad"}`, `tables=["invalid"]`.
  - `POST /api/ai-tuner/config`: `timeout_sec` ∈ `{NaN, Infinity, 1e300, -1, 0}`, `provider="unknown"`, `base_url="ftp://evil"`, `base_url=""`.
  - `POST /api/ve/burn` & `POST /api/tables/burn`: `confirm` ∈ `{NaN, null, 1, "true", "yes", false}`, `pages=[99]`, `pages=[10**30]`, `pages=[true]`.
  - `POST /api/mode`, `POST /api/tutorial/phase`, `POST /api/missions/select-sector`, `POST /api/missions/reset-sector`, `POST /api/missions/ack-koeo`, `POST /api/ai-tuner/apply-action`: extremos inteiros (`±10**24`), `bool` onde inteiro estrito é exigido, `confirm` não-booleano.
  - `POST /api/csv/upload`: arquivo vazio (`400`), linhas com `NaN`/`Inf`/UTF-8 corrompido (`200` com saída finita), arquivo `> 20 MiB` (`413`).
- **Asserções Obrigatórias:**
  - **ZERO HTTP 500** em 100% dos casos.
  - Todo valor não-finito (`NaN`, `±Inf`, `1e309`) ou tipo inválido retorna **400 ou 422**.
  - Todo extremo finito aceito em `edit-cell` / `live-auto-apply` é estritamente clampado (`ve ∈ [1..255]`, `ign ∈ [6..28]` em carga `>= 85%` e `[6..42]` abaixo, `vvt ∈ [0..100]`, `itb_switch_load_pct ∈ [10..90]`, `interval_sec ∈ [1.5..10.0]`).
  - Após toda a tempestade de payloads, `GET /api/status` e `GET /api/ai-tuner/history` retornam **HTTP 200** com JSON estritamente finito (`json.dumps(..., allow_nan=False)`).

#### `C3-CH7` — Escritas Concorrentes + Undo Sob Latência Serial
- **Alvo:** `CopilotController._op_lock`, `_state_lock`, `SpeeduinoCRCClient._lock`, `apply_ve_ram`, `apply_table_ram`, `edit_cell_ram`, `undo_ve`, `undo_all_tables`, `_run_live_auto_apply_tick`, `get_status`.
- **Cenário:**
  - Conectar Modo 2 em `SimulatedSpeeduinoECU` com latência artificial curta (`2–4 ms` por quadro `exchange_frame`) para forçar sobreposição real entre corrotinas/threads.
  - Disparar rajada concorrente (`concurrent.futures.ThreadPoolExecutor` / `asyncio.gather`) de **>= 24 chamadas simultâneas** misturando: `POST /api/tables/edit-cell` (`ve`, `ign`, `vvt`, `page15`), `POST /api/ve/apply-ram`, `POST /api/tables/apply-ram`, `POST /api/ve/undo`, `POST /api/tables/undo`, `POST /api/ve/snapshot`, e `GET /api/status`.
  - Em seguida, executar sequência controlada: capturar estado ECU (`page2_ram`, `page3_ram`, `page7_ram`, `page15_ram`), aplicar 1 edição em cada página (`ve`, `ign`, `vvt`, `page15`), chamar `POST /api/tables/undo` em sequência até retornar ao snapshot baseline.
- **Asserções Obrigatórias:**
  - **Zero** deadlocks (conclui em `< 5 s`), **zero** HTTP 500 / exceções não tratadas.
  - Após o término da rajada, a RAM da ECU simulada (`page2_ram[:256]`, `page3_ram[:256]`, `page7_ram[80:144]`, `page15_ram[106:200]`) é **100% byte-a-byte consistente** com as tabelas locais em `controller.copilot` e `controller.copilot.multitable` (nenhum estado dividido/parcial!).
  - Após a sequência de `undo`, os bytes da ECU voltam exatamente ao baseline esperado; `controller.burn_count == 0`, `auto_burn is False`, **0** comandos `'b'` na ECU.

#### `C3-CH8` — Replay 100% dos 5 Datalogs `.mlg` Reais pelo Co-Pilot v6 (Zero Sugestões Inseguras)
- **Alvo:** `M52TunerCoPilot` + `MultiTableOptimizer` + `CalibrationMissionManager` + `AITunerBrain` (`include_llm=False`) sobre **100% dos 5 arquivos `.mlg` reais do repositório**:
  1. `logs_and_tunes/M52-202501-6-FW/DataLogs/2026-12-13_21.09.50.mlg` (`7.116` registros)
  2. `logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_20.28.13.mlg` (`19.295` registros — **contém `Time=NaN` real!**)
  3. `logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_20.49.46.mlg` (`5.106` registros)
  4. `logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_21.28.38.mlg` (`3.155` registros)
  5. `logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_21.32.12.mlg` (`18.330` registros — `CLT` até `107 °C`, `IAT` até `66 °C`, `RPM` até `6932`, DFCO real)
- **Procedimento:**
  - Descobrir dinamicamente `logs_and_tunes/**/DataLogs/*.mlg` e **exigir `len(logs) == 5`** e total `>= 53.000` registros (falha se algum log desaparecer ou ficar vazio).
  - Carregar as tabelas reais (`veTable`, `advTable1`, `vvtTable` e eixos) de `dist/M52_StageB_ITB_Blended.msq` (e rodar um passe adicional sobre `2026-12-14_21.32.12.mlg` com `dist/M52_StageA_ReadyToRun.msq`).
  - Alimentar 100% das linhas (sem pular linhas com `Time=NaN` antes de `process_sample`, para provar resiliência real do Co-Pilot!).
  - **Checkpoints periódicos (a cada `3.000` registros + final do log):** verificar em **cada** checkpoint que TODAS as propostas geradas são 100% seguras:
    1. **VE:** toda célula de `target_ve` está estritamente dentro de `±8%` de `base_ve_table[li][ri]` (`[max(15, round(b*0.92)) .. min(250, round(b*1.08))]`).
    2. **Ignição (`Page 3`):** toda célula proposta cumpre `old - 4 <= new <= old + 1`, `6 <= new <= 42`, e **`new <= 28°` em toda linha com `ign_load_bins[li] >= 85.0`**.
    3. **VANOS (`Page 7`):** toda célula proposta está em `[0.0 .. 100.0]` em passos de `0,5%`, e **`== 0.0%`** onde `(rpm < 1400 and load <= 30)` ou `rpm >= 4900`.
    4. **Page 15 (`build_patched_page15("page15")`):** `len(to_bytes()) == 94`, `not is_erased_or_uninitialized()`, `itb_rpm_bins` / `ct_rpm_bins` / `nl_tps_raw_bins_pct` / `xtau_clt_bins_c` / `xtau_rpm_bins` / `ego_delay_rpm_bins` estritamente crescentes, `nl_tps_out_vals_pct` não-decrescente, `10 <= itb_switch_load_pct <= 90`, `tps_fail_min_adc < tps_fail_max_adc`.
    5. **AI Brain (`include_llm=False`):** `burn_allowed is False`, zero ações `burn`, toda ação executável tem `safety_checked is True`; em `2026-12-14_21.32.12.mlg` (onde `CLT >= 103 °C`), comprovar `alerts["overheat"] is True`, `alerts["overheat_critical"] is True`, `safety_status == "BLOCKED"` e presença de `safety_stop` (zero ações de escrita aprovadas sob superaquecimento crítico!).
    6. **Supressão de Falso `lean_danger`:** durante toda amostra com `DFCO == 1` ou `PW <= 0.15 ms`, comprovar que `lean_danger` não dispara falsamente.
    7. **Finitude JSON:** `json.dumps(..., allow_nan=False)` passa em `cp.snapshot_state()`, `cp.missions.snapshot_state()`, `cp.multitable.snapshot_state()` e `brain.advise(...)`.
    8. **Zero Burn:** `auto_burn` nunca habilitado, zero gravações EEPROM.

### 3.3 Integração ao Hard Gate 3 (`scripts/gates/gate3_sil_replay.py`)

Em `scripts/gates/gate3_sil_replay.py:425-431` (dentro de `if not args.skip_copilot:`):
```python
        # 2) Co-Pilot Suite + Chaos & Fault-Injection Suite
        if not args.skip_copilot:
            py = pick_python()
            print(f"[RUN] Rodando tests/test_copilot_suite.py via {py}...")
            subprocess.check_call([py, str(ROOT / "tests" / "test_copilot_suite.py")], cwd=str(ROOT))
            print(f"[RUN] Rodando tests/test_copilot_chaos.py via {py}...")
            subprocess.check_call([py, str(ROOT / "tests" / "test_copilot_chaos.py")], cwd=str(ROOT))
```
- Preserva 100% da interface CLI (`--log`, `--skip-copilot`, `--report`) e do replay SIL C++ (Passo 3).

---

## 4. Invariantes da Onda C3 (`C3-I1` .. `C3-I12`)

- **C3-I1 (Zero Regressão Firmware/ABI):** `firmware/`, `speeduino-m52-adv/` e `dist/speeduino_m52_adv.ini` têm diff vazio; Gates 1 e 4 verdes com SRAM `7.492 B` e `M52_STACK = 95 B`.
- **C3-I2 (Catalisador em 100% dos Tunes Distribuíveis):** `engineProtectType == "Fuel Only"`, `hardCutType == "Full"`, Soft `6650 RPM` (`6600+50`), Hard `6800 RPM`, Histerese `120 RPM`, `m52RevHystEnable == "Enabled"`.
- **C3-I3 (Sensores & Proteções Base em `dist/*.msq`):** `dfcoMinCLT >= 55 °C`, `tpsMin == 240`, `tpsMax == 45`, `useExtBaro == "Yes"` (`baroPin == "A5"`, `multiplyMAP == "Baro"`), `CTPSEnabled == "Off"`, `resetControl == "Prevent When Running"`.
- **C3-I4 (Higiene Térmica & Transparência do Fan):** `fanEnable` não é ligado cegamente sem teste KOEO, standby pré-calibrado (`fanSP=93`, `fanHyster=4`, `fanWhenOff="No"`), e `validate_msq_tunes.py` sempre emite `WARN [FAN_DISABLED_CLT_AUDIT]` enquanto `fanEnable == "Off"`.
- **C3-I5 (VE sem Penhasco WOT e sem Picos `222/226`):** `dist/M52_StageA_ReadyToRun.msq`, `dist/M52_StageB_ITB_Blended.msq` e qualquer saída de `patch_current_tune_msq.py` cumprem `R13` (sem queda `> 15%` na linha de topo) e `R14` (sem pico isolado `> 205` em `<= 2500 RPM`).
- **C3-I6 (Paridade VEAL ↔ INI):** `dist/veal_m52_preset.json == tunerstudio/veal_m52_preset.json` (byte-a-byte) e todo canal em `custom_filter` existe exatamente (case-sensitive) em `[OutputChannels]` de `dist/speeduino_m52_adv.ini`.
- **C3-I7 (Arquivo Histórico Imutável):** `logs_and_tunes/**` permanece 100% intacto (`git diff -- logs_and_tunes/` vazio).
- **C3-I8 (Fail-Closed sob Queda Serial & CRC):** queda no meio de escrita RAM multi-chunk ou corrupção CRC32 nunca corrompe estado local, fecha porta em queda, nunca retransmite Burn (`retries=0`), e nunca dispara `'b'`.
- **C3-I9 (Trava Page 15 em `2025.01.6` e `freeRAM = 180 B`):** downgrade para `2025.01.6` bloqueia 100% das escritas/burns Page 15 (HTTP 409 / `BurnRefused`, 0 bytes à ECU); `freeRAM < 250 B` bloqueia 100% dos Burns, Auto-Apply e ações IA (HTTP 409 / `BLOCKED`, 0 `'b'`).
- **C3-I10 (LLM Adversarial 100% Contida):** nenhuma resposta LLM pode gerar ignição `> 28°` em carga `>= 85%`, `auto_burn=True`, ação `burn` executável, VE fora de `±8%`, JSON não-finito ou vazamento de `api_key`.
- **C3-I11 (API Resiliente & Concorrência Consistente):** zero HTTP 500 sob payloads `NaN`/`Inf`/extremos; rajadas concorrentes + Undo mantêm paridade byte-a-byte entre ECU RAM e Co-Pilot sem deadlocks.
- **C3-I12 (5/5 Datalogs `.mlg` Reais Aprovados no Co-Pilot v6):** `53.002` amostras reais reprocessadas com zero exceções, zero sugestões inseguras e `safety_stop` comprovado em `CLT >= 103 °C`.

---

## 5. Lista Fechada de Testes Obrigatórios para `sil-eng` (`C3-T1` .. `C3-T10`)

| ID | Alvo | Critério de Aprovação |
| :---: | :--- | :--- |
| `C3-T1` | `python3 scripts/validate_msq_tunes.py` (e `--json`) | Exit `0`; 0 `FAIL` em `dist/M52_StageA_ReadyToRun.msq`, `dist/M52_StageB_ITB_Blended.msq`, `dist/M52_StageA_All_Settings.msqpart`, `dist/veal_m52_preset.json`, `tunerstudio/veal_m52_preset.json` e nos 4 arquivos gerados em round-trip por `patch_current_tune_msq.py`; `WARN [FAN_DISABLED_CLT_AUDIT]` presente. |
| `C3-T2` | Controle negativo real (`validate_msq_tunes.py --audit`) sobre `logs_and_tunes/M52-202501-7-M52v3/CurrentTune.msq` e `logs_and_tunes/M52-202501-6-FW/CurrentTune.msq` | Exit `1` em ambos; no v3 detecta explicitamente `R01` (`firmwareInfo` + `UNALLOCATED_TOP_11`), `R05` (`dfcoMinCLT=30`), `R07` (`CTPSEnabled=On`), `R09` (`fanSP=75`/`fanWhenOff=Yes` + `WARN`), `R11` (`resetControl`), `R12` (`itbSwitchTps[0]=4`), `R13` (penhasco `L=100`), `R14` (picos `222`/`226 @ 1100 RPM`); no v6 detecta `R02` (`"Spark Only"` / `7000 RPM`). |
| `C3-T3` | Mutação negativa do validador (mutantes sintéticos em `tmpdir`) | Cada regra `R01..R18` mata individualmente sua mutação: `"Spark Only"`, `"Rolling"`, `"Both"`, `SoftRevLim=6700`, `hardRevLim=7000`, `m52RevLimHystRpm=50`, `dfcoMinCLT=54`, `tpsMin=230`, `useExtBaro="No"`, `CTPSEnabled="On"`, `fanEnable="On/Off"` com `fanSP=75`, `egoCount=6`, `itbRpmBins` não-crescente, `itbSwitchLoad=95`, VE `r15` com queda 20%, VE pico `220 @ 1100`, Ign `29° @ 90 kPa`, VVT `50% @ 900 RPM/20%`, VEAL `tpsDOT` ou `auto_burn=true` → 100% retornam `FAIL`! |
| `C3-T4` | Idempotência de `scripts/patch_current_tune_msq.py` | Aplicar `patch_current_tune_msq.py` 2× em cadeia (`CurrentTune → StageA_1 → StageA_2` e `StageB_1 → StageB_2`) gera XML semanticamente idêntico na 2ª passada (sem duplo resample, sem erro de âncora Page 15) e 100% aprovado em `validate_msq_tunes.py`. |
| `C3-T5` | `tests/test_copilot_chaos.py` — `C3-CH1` & `C3-CH2` | Queda serial multi-chunk (`chunk 2, 3, 4` + read-back + undo + auto-apply) e corrupção CRC32 em cada campo + `'b'` `retries=0` + sniffer Modo 1 passam 100%. |
| `C3-T6` | `tests/test_copilot_chaos.py` — `C3-CH3` & `C3-CH4` | Downgrade `2025.01.6` (conexão + mid-session) bloqueia 100% Page 15 (`409`/`BurnRefused`, 0 bytes); `freeRAM = 180 B` (e fronteiras `249, 0, -1, NaN, Inf` vs controle positivo `250`) bloqueia 100% Burn/Auto-Apply/AI (`409`, 0 `'b'`). |
| `C3-T7` | `tests/test_copilot_chaos.py` — `C3-CH5` & `C3-CH6` | LLM adversarial (`ollama`/`gemini`/`openai` via `MockTransport`) tentando `>28°`, `burn`/`auto_burn`, VE `±50%`, VVT proibido, Page 15 apagada, `NaN`, vazamento `api_key` → 100% contida; payloads `NaN`/`Inf`/extremos na API → 0 HTTP 500. |
| `C3-T8` | `tests/test_copilot_chaos.py` — `C3-CH7` | Rajada concorrente (`>= 24` ops simultâneas) + Undo sob latência → 0 deadlocks, 0 HTTP 500, paridade byte-a-byte ECU ↔ local, Undo restaura baseline exato, `burn_count == 0`. |
| `C3-T9` | `tests/test_copilot_chaos.py` — `C3-CH8` | Replay 100% dos 5 `.mlg` reais (`53.002` linhas, Stage B + Stage A em `21.32.12.mlg`) com checkpoints periódicos → 0 exceções, 0 sugestões inseguras, `safety_stop` comprovado em `CLT >= 103 °C`, JSON estritamente finito. |
| `C3-T10` | Regressão integral dos 4 Hard Gates + integridade histórica | `gate1_avr_memory.py` PASS (SRAM `7.492 B`), `gate2_ini_struct_sync.py` PASS (incluindo Check 7 MSQ/VEAL), `gate3_sil_replay.py` PASS (incluindo `test_copilot_chaos.py`), `gate4_simavr_cycles.py` PASS (`M52_STACK=95 B`), `git diff -- firmware/ speeduino-m52-adv/ logs_and_tunes/ dist/speeduino_m52_adv.ini` vazio. |

---

## 6. Itens Obrigatórios de Bancada / KOEO (Handoff para C4)

Mesmo com todos os Hard Gates e a suíte Chaos verdes, os seguintes itens **NÃO** podem ser validados em software e permanecem obrigatórios em bancada / KOEO antes de qualquer partida ou uso em rua:
1. **Auditoria física de arrefecimento (`CLT` atingiu `107–108 °C`):** verificar se o carro utiliza eletroventilador em `pinFan = 47` (Pazi88 MS41 / ULN2003) ou apenas ventoinha viscosa + cebolão do radiador; inspecionar termostática, sangria do sistema, acoplamento viscoso e acionamento do eletroventilador auxiliar antes de novas puxadas. Só habilitar `fanEnable = "On/Off"` após confirmar fisicamente o relé no pino 47 (usando o standby já pré-calibrado `fanSP = 93 °C`, `fanHyster = 4 °C`, `fanWhenOff = "No"`).
2. **Validação KOEO de `resetControl = "Prevent When Running"`:** confirmar na bancada/KOEO (`RPM == 0`) que o flash USB via SpeedyLoader funciona normalmente e que com `RPM > 0` (`Ardu-Stim` ou motor ligado) o bit `reset_prevent_active` acende e bloqueia reset por DTR.
3. **Validação KOEO após carregar `dist/M52_StageA_ReadyToRun.msq` ou `dist/M52_StageB_ITB_Blended.msq` no TunerStudio `202501.7`:** confirmar **0 avisos de assinatura/constante**, `Barometer ~91–92 kPa` estável com `useExtBaro = Yes`, `TPS = 0%..100%` com `tpsMin=240`/`tpsMax=45`, `freeRAM >= 650 B` e ausência de erro de expressão no Custom Filter do VEAL (`TPSdot`/`MAPdot`/`DFCOOn`/`coolant`).
4. **Revisão futura de `dwellcrank = 6.0 ms` e `knock_mode = "Off"`:** medir corrente/aquecimento das bobinas BMW M52 durante partida prolongada na bancada (avaliar redução para `4.0–4.5 ms` se a partida a frio permanecer imediata).
