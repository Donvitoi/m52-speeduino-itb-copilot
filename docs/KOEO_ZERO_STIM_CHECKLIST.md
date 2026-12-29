# Checklist KOEO Zero-Stim — Bring-Up Seguro no Carro (BMW E36 328i M52B28 ITB)

Protocolo operacional sequencial para gravar **`Speeduino 2025.01.7 M52 v3`** (`202501.7`) na placa **Pazi88 MS41 rev 1.3** (`ATmega2560`, Wasted COP `6+3`, escape **com catalisador**) diretamente no veículo **sem simulador de bancada** (Ardu-Stim/JimStim).

> **Regra de ouro:** execute as **7 fases em ordem** (`FASE 0` → `FASE 6`). Cada item possui critério binário **PASSA / ABORTA**. Se qualquer item resultar em **ABORTA**, **PARE imediatamente**, desligue a chave e resolva a causa raiz antes de avançar. **Nunca** habilite gravação automática de EEPROM (`auto_burn = False` sempre).

---

## Referência de Release Auditada

| Artefato / Métrica | Valor Canônico |
| :--- | :--- |
| **Firmware `.hex`** | `dist/speeduino_m52_202501.7_pazi88.hex` |
| **SHA-256 (`.hex`)** | `137309df8a6ab309c355641dbd5439e56a394fa5e527e438fb8d33f9b6ff16c8` |
| **Definição INI** | `dist/speeduino_m52_adv.ini` (`signature = "speeduino 202501"`, `ochBlockSize = 134`, `blockingFactor = 121`, `tableBlockingFactor = 64`, `m52FwTarget` PcVariable) |
| **Flash / SRAM / `m52State`** | `216.426 / 253.952 B` (`85.2%`) · `7.457 / 8.192 B` (`91.0%`, `735 B` livres, `-35 B` vs v3.0; teto `<= 7.520 B`) · `22 B` (`<= 32 B`) · `M52_STACK = 94 B` |
| **Corte de giro (catalisador)** | `engineProtectType = "Fuel Only"`, `hardCutType = "Full"`, Soft `6650 RPM` (`6600+50`, `SoftLimMax = 0.4 s` escala para corte duro em FW v3.1 inclusive sob `Coolant based`), Hard `6800 RPM` (`Coolant based`: `102 °C -> 4500`, `106 °C -> 3000`), Histerese `120 RPM` |
| **Tune fallback (Stage A v3.0)** | `dist/M52_StageA_ReadyToRun.msq` (FW v3.1 `M52v3.1-LTPS-AVR`, `reqFuel = 13.4 ms`, `advTable2 = 0`/`spark2Mode = Off`, `ADCFILTER_TPS = 8`, `ADCFILTER_BARO = 48`, `afrProtectEnabled = Table mode`, `CrankAng = 11°`, `primePulse = [8,5,2.5,1] ms`, `MSDROID_COMPAT` off) |
| **Tune ITB (Stage B v3.1)** | `dist/M52_StageB_ITB_Blended.msq` (FW v3.1 `M52v3.1-LTPS-AVR`, `reqFuel = 13.4 ms`, eixos `load 44` / `rpm 1500,2100`, VE `28.414` frames `CV wRMSE = 3,71%`, `CV wMAE = 2,67%`, `MAE in-sample = 1,95%`, `cw >= 8 / >= 20`, rampa Lambda, ignição cruzeiro `WOT <= 28°`, AE/DFCO e partida/lenta; rollback em `tunes/M52_StageB_2026-12-29_usuario.msq`) |
| **Plugin Co-Pilot v2.4.1** | `tunerstudio/M52-CoPilot.jar` (`VERSION = 2.4.1`, botão manual `Gravar na ECU (Burn)` com `burnPending`, folha `Ajustes` `103/106 °C`, aviso `100 °C`, `Fluidez` `Economia 8 fps (carro)` / `15` / `30 fps`, dirty-check visual, pausa minimizada, `StateStore` coalescido, backup `ve_good_<fp>.bin`, logs `[DROP]/[RECONNECT]/[PERF]`, kill-switch `ESPAÇO`) |

---

## FASE 0 — Pré-Voo no Computador (Gatekeeper Obrigatório)

1. Executar o pré-voo completo (**sem** `--fast`, `--skip-simavr` ou `--skip-gates`):
   ```bash
   python3 scripts/preflight_car_check.py
   ```
   - **PASSA:** exit code `0` e selo `=== LIBERADO PARA FLASH NO CARRO (PROSSIGA PARA O CHECKLIST KOEO) ===`.
   - **ABORTA:** qualquer check `FAIL`, exit code `!= 0` ou `release_ready = False`.
2. Verificar o manifesto SHA-256 canônico dos 8 artefatos (incluindo `tunerstudio/M52-CoPilot.jar`):
   ```bash
   shasum -a 256 -c dist/RELEASE_SHA256.txt
   ```
   *(No Linux: `sha256sum -c dist/RELEASE_SHA256.txt`.)*
   - **PASSA:** `8/8 OK`.
   - **ABORTA:** qualquer divergência de hash ou arquivo ausente.
3. Conferir preparação física e backup:
   - Backup intacto do `CurrentTune.msq` anterior (`logs_and_tunes/`).
   - Bateria do carro `>= 12.2 V` (se possível com carregador/mantenedor estável durante flash).
   - Extintor de incêndio (ABC/BC), multímetro, termômetro infravermelho e lanterna à mão.
   - **PASSA:** todos confirmados. · **ABORTA:** bateria `< 12.0 V` ou ausência de backup/extintor.

---

## FASE 1 — Isolamento Físico de Segurança ANTES de Ligar USB/Flash (Chave OFF)

> **OBRIGATÓRIO:** execute com a ignição totalmente **DESLIGADA (chave OFF)** antes de conectar o cabo USB à ECU.

1. Estacionar em ambiente aberto/ventilado, câmbio em **Neutro**, freio de mão puxado e **rodas calçadas**.
2. **Isolamento das bobinas COP:** desconectar fisicamente os conectores das **6 bobinas COP** (ou remover o fusível/relé de `+12 V` das bobinas na E36) — elimina risco de superaquecimento/derretimento de bobinas ou disparo espúrio durante o bootloader do ATmega2560.
3. **Isolamento da bomba de combustível:** **remover o fusível `#18` (15 A) da bomba de combustível** (ou o relé da bomba) — elimina risco de injeção de etanol cru nos cilindros e no catalisador durante flash e testes KOEO.
   - **PASSA:** 6 bobinas COP isoladas **e** fusível `#18` removido, chave OFF.
   - **ABORTA:** qualquer incerteza sobre isolamento físico de bobinas ou bomba.

---

## FASE 2 — Flash `Speeduino 2025.01.7 M52 v3` + Carga de `Stage A` (KOEO)

1. Conectar o cabo USB (`/dev/cu.usbserial-XXXXXXXX` @ `115200 baud` no macOS) e girar a chave para a posição **II (KOEO — NÃO dar partida)**.
2. Gravar `dist/speeduino_m52_202501.7_pazi88.hex` (SpeedyLoader ou `avrdude`) com **verificação pós-gravação ativa**.
   - **PASSA:** gravação e leitura de verificação `100% OK`. · **ABORTA:** erro de sync/verificação (regravar antes de reconectar qualquer atuador).
3. Abrir o TunerStudio MS com a definição `dist/speeduino_m52_adv.ini`:
   - Confirmar em **Project → Project Properties → Settings** que **`MSDROID_COMPAT` está desativado** (mantém CRC-32 `msEnvelope_1.0` ativo) e que `blockingFactor = 121` / `tableBlockingFactor = 64` vêm do `.ini` atualizado.
   - Confirmar `signature = "speeduino 202501"` e, **na barra de título do TunerStudio**, a string exata **`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`** com **0 avisos** de constante/assinatura *(como `signature` foi mantida igual, a barra de título é a única confirmação visual de que o FW v3.1 está gravado antes de carregar o Stage B)*.
   - Carregar `dist/M52_StageB_ITB_Blended.msq` (Stage B v3.1 — ou o fallback `dist/M52_StageA_ReadyToRun.msq` Stage A v3.0) e executar **Burn manual** inicial (motor desligado).
   - **OBRIGATÓRIO (`reqFuel = 13.4 ms`, `init.cpp:281`):** Speeduino só relê `reqFuel` no **boot**. Carregue o `.msq` **sempre com o motor parado (KOEO)**, clique em **Burn**, **desligue a chave (OFF → aguarde 5 s → ON)**, e confirme em *Settings → Engine Constants* que **`Required Fuel = 13.4 ms`** (e **`m52FwTarget = M52v3.1-LTPS-AVR`**) antes de dar partida. **ABORTA:** nunca dê partida nem carregue este mapa com o motor ligado sem power-cycle (rodar VE metade com `reqFuel = 6.7 ms` antigo corta o combustível pela metade!).
   - Conferir `dfcoMinCLT >= 55 °C` (`55.0 °C`), `CTPSEnabled = "Off"`, `egoCount = 8`, `egoKD = 0`, `spark2Mode = "Off"` (`advTable2 = 0`), `ADCFILTER_TPS = 8` (FW v3.1), `ADCFILTER_BARO = 48`, `afrProtectEnabled = "Table mode"` (FW v3.1), `CrankAng = 11°`, `resetControl = "Serial Command"` e confirmar controle físico da ventoinha (`fanEnable = "On/Off"` com `fanSP = 95 °C`, `fanHyster = 4 °C`, `fanWhenOff = "No"` em `pinFan = 47` — **não** manter `fanEnable = "On/Off"` sem confirmar fisicamente o relé de eletroventilador em `pinFan = 47`).
4. **Power-Cycle de retenção EEPROM:** desligar a chave (OFF) por **10 segundos** → voltar para KOEO → reconectar TunerStudio e confirmar que Page 15 permanece intacta (`0` diferenças).
   - **PASSA:** assinatura `2025.01.7` OK, `0` erros e Page 15 retida após power-cycle.
   - **ABORTA:** mismatch de assinatura, perda da Page 15 ou erro de comunicação.

---

## FASE 3 — Auditoria KOEO de 10 Pontos (Bomba e Bobinas AINDA Desconectadas)

Verifique todos os 10 pontos com a chave em **KOEO** e bomba (`#18`) + bobinas ainda desconectadas:

| # | Verificação | Critério PASSA | Critério ABORTA |
| :---: | :--- | :--- | :--- |
| **1** | Versão, ABI & RAM | `Speeduino 2025.01.7`, `ochBlockSize = 134`, `freeRAM >= 650 B` (piso `250 B`), `m52StatusFlags != 0` | Versão `2025.01.6`, `ochBlockSize != 134`, `freeRAM < 250 B` ou flags `0` |
| **2** | Proteção de reset DTR | `resetControl = "Serial Command"`. Com o fio `D43` → `RESET` instalado, desconecte e reconecte o TunerStudio: `SecL` não pode voltar a zero | `resetControl = "Prevent When Running"` (com o fio, a placa reinicia sem parar) ou `SecL` zerando ao reconectar |
| **3** | Tensão da bateria | `12.0–12.8 V` (estável) | `< 11.8 V` (recarregar bateria) |
| **4** | `CLT`, `IAT` & Charge Temp | Coerentes com ambiente (`15–35 °C` a frio, nunca `-40 °C`); `M52 Charge Temp` entre `IAT` e `CLT` | `-40 °C`, `> 50 °C` a frio ou desvio `> 10 °C` entre `CLT`/`IAT` |
| **5** | `MAP` vs `Baro` externo | `MAP ≈ Baro` (`\|MAP - Baro\| <= 5 kPa`), **`Baro 91/92`** kPa (`91–92 kPa` em SP); `useExtBaro = Yes` (`A5` / U5) | Diferença `> 5 kPa` ou leitura fora de `85–102 kPa` |
| **6** | Sweep TPS invertido | **`TPS 240/45`**: `0%` (`tps_adc ≈ 240`) → `100%` (`tps_adc ≈ 45`) → `0%`, suave, sem `TPS_FAILSAFE` | Leitura travada, invertida incorretamente ou `TPS_FAILSAFE` ativo |
| **7** | Repouso dos 6 drivers de bobina | Tensão/estado inativo nos 6 pinos (`pinCoil1..6`, polaridade `Going Low` validada na W8), sem sinal contínuo de carga | Qualquer driver energizando bobina continuamente em KOEO |
| **8** | Saídas paradas | `PW = 0.0 ms`, `RPM = 0`, injetores silenciosos | Pulso de `PW > 0` ou ruído de injetor parado |
| **9** | M52 Co-Pilot no TunerStudio | Abre em Tools, mostra os canais e, com o motor funcionando, **Tabela da ECU conferida**; acerto desligado até você ligar | Canal ausente ou tabela que não confere |
| **10** | Travas de catalisador & ignição | `engineProtectType = "Fuel Only"`, `hardCutType = "Full"`, Soft `6650 RPM`, Hard `6800 RPM`, Hyst `120 RPM`, `advTable1 <= 28°` em carga `>= 85%` | Qualquer valor `"Spark Only"`, `"Rolling"`, `"Both"`, limite acima ou `advTable1 > 28°` @ `>= 85%` |

*(Nota opcional em KOEO: conferir que o Custom Filter do VEAL em `dist/veal_m52_preset.json` — `TPSdot`, `MAPdot`, `DFCOOn`, `coolant`, `dutyCycle > 84`, `rpm >= 5900` — carrega sem erro de expressão.)*

---

## FASE 4 — Cranking a Seco (Sem Combustível, Sem Bobinas — Teste 60-2)

Com **bobinas COP desconectadas** e **fusível `#18` removido**, iniciar gravação de log e acionar o motor de arranque por **`3–5 s`**:

- **PASSA:** `RPM` estável em `180–260 RPM`, `has_sync = True`, `syncLossCounter = 0`, `battery_v >= 9.5 V`, `secl` contínuo (sem reset da ECU), `freeRAM >= 500 B`, e `reset_prevent_active` ativo durante rotação.
- **ABORTA:** qualquer perda de sincronismo (`syncLossCounter > 0`), `has_sync = False`, reset de `secl` ou queda de `battery_v < 9.5 V`. (Corrigir sensor VR/filtro 60-2 ou aterramento antes de reconectar bobinas/bomba.)

---

## FASE 5 — Reconexão Segura, Teste Térmico de Bobinas & Primeira Partida (Stage A)

1. **Reconexão e teste térmico das 6 bobinas COP:**
   - Girar chave para **OFF** → reconectar as 6 bobinas COP (fusível `#18` ainda **fora**).
   - Ligar **KOEO por 30 segundos** e verificar ao toque / termômetro IR que **nenhuma bobina aquece**.
   - **PASSA:** todas as 6 bobinas à temperatura ambiente. · **ABORTA:** **qualquer bobina aquecendo ⇒ CHAVE OFF IMEDIATO!**
2. **Reconexão da bomba e inspeção de vazamentos:**
   - Girar chave para **OFF** → recolocar o **fusível `#18` (15 A)** da bomba de combustível.
   - Ligar **KOEO** (prime de `~2 s`) e inspecionar visualmente e pelo olfato **zero vazamentos de etanol** na flauta, regulador e bicos.
   - **PASSA:** estanque. · **ABORTA:** qualquer vazamento ⇒ **CHAVE OFF IMEDIATO!**
3. **Primeira partida (Stage A) com datalog do TunerStudio gravando:**
   - Dar partida e confirmar imediatamente:
     - Luz de pressão de óleo apagada em `< 2 s`.
     - 6 cilindros disparando em pares (`1-6 / 2-5 / 3-4`), marcha lenta sem falhas metálicas ou cheiro forte de combustível cru.
     - `battery_v` entre `13.4–14.3 V`, `Barometer` fixo em `91–92 kPa` com `MAP` em `30–40 kPa`, `freeRAM >= 500 B`.
     - `syncLossCounter = 0` e sem alarmes críticos.
4. **Auditoria Térmica Obrigatória (referência: pico real histórico de `107–108 °C` em 14/12/2026):**
   - Acompanhar o aquecimento contínuo até abertura da válvula termostática (`~85–90 °C`) e acionamento efetivo da ventoinha (viscosa + eletroventilador auxiliar / `pinFan = 47`) em **`<= 96 °C`**.
   - **PASSA:** `CLT` estabiliza `<= 96 °C` com arrefecimento atuando e mangueira inferior aquecendo.
   - **ABORTA (Critérios de Parada Térmica):**
     - **`CLT >= 100 °C`:** alerta/aviso imediato — manter sem carga, inspecionar ventoinha e fluxo de arrefecimento.
     - **`CLT >= 103 °C`:** aprendizado do Co-Pilot pausa (configurável em **Ajustes**) — **parar em local seguro**; se não cair em lenta em `10–20 s`, desligar o motor.
     - **`CLT >= 106 °C`:** alarme crítico `STOP` — **DESLIGAR O MOTOR IMEDIATAMENTE** em parada segura (jamais desligue a chave andando!).

---

## FASE 6 — Critério de Saída para Rua & Progressão Stage A → Stage B

1. **Critério de saída (Stage A):** só circular na rua após:
   - Fase **Base MAP** do Co-Pilot completa.
   - **`CLT <= 96 °C`** estável em marcha lenta prolongada (sem tendência de subida).
   - Zero vazamentos, `syncLossCounter = 0`, `freeRAM >= 500 B`, `auto_burn = False`.
2. **Progressão para Stage B (`ITB Blended`):**
   - Arquivar o `.mlg` pós-flash `2025.01.7` em `logs_and_tunes/` antes de trocar de mapa.
   - Carregar `dist/M52_StageB_ITB_Blended.msq` (`m52NlTpsEnable = Enabled`, `m52ItbLoadEnable = Enabled`, `useExtBaro = Yes`, `itbSwitchTps = [27.5, 32.0, 38.0, 45.5, 51.0, 54.0]`).
   - Manter `m52XTauEnable = Disabled` e `m52ItbIgnVvtEnable = Disabled` até fechar o erro médio de VE em **`<= 0.35 AFR`**.
   - Executar **Burn EEPROM estritamente manual** (com confirmação explícita, `freeRAM >= 250 B` e preferencialmente em marcha lenta estável ou KOEO).
3. **Limite físico dos injetores (`Bosch 0 280 156 052 @ 5 bar`, E100, `dutyLim = 85%`):**
   - **São Paulo (`~92 kPa`, `28 °C`):** seguro até `6800 RPM` (`87,3%` bruto em `6650 RPM` → `12,89 AFR / 0,877 λ` limitado a `85%`). Em **noite fria em SP (`15 °C`, Stage A)**, o teto de `85%` começa a atuar a partir de `~5.900 RPM` (chegando a `14,1–14,6 AFR` em `6.400–6.800 RPM`, podendo acionar `afrProtect` em `13,9`) — **abaixo de ~15 °C em SP, não passe de `5.900 RPM` em WOT**. **Campos (`83 kPa`, `18 °C`):** `82,1%` (`12,50 AFR`).
   - **Nível do mar / praia (`~101,3 kPa`):** **NÃO ultrapasse `5.500 RPM` em WOT (`25 °C`)** ou **`5.200–5.300 RPM` em WOT (`15 °C`)** — a `6400 RPM` a demanda chega a `95,6%–98,6%` e o corte de `dutyLim = 85%` empobrece para `14,3–14,8 AFR`! **IMPORTANTE:** como o modo é `hardRevMode = "Coolant based"`, a ECU **ignora `HardRevLim`** — para viagens à praia, reduza as **4 primeiras células de `coolantProtRPM`** (`0, 40, 70, 98 °C`: de `6800` para **`5500`**, ou **`5300`** com ar frio `15 °C`, mantendo `102 °C = 4500` e `106 °C = 3000`) **e** `SoftRevLim` para **`5300`** (`5100` no frio; `+50 RPM` de offset fino), depois clique em **Burn**. **Nunca** suba `dutyLim > 85%` sem validar vazão real.
   - **Aquecimento da sonda (`ego_sdelay = 40 s`):** em FW v3.1, o `afrProtect` permanece inativo nos primeiros `40 s` após a partida (enquanto a sonda aquece); evite WOT nessa janela.

---

## Resumo Rápido — Critérios de Abortar Imediato

| Condição | Ação Imediata |
| :--- | :--- |
| Bobina COP aquecendo em KOEO | **CHAVE OFF IMEDIATO** — não dar partida |
| Vazamento de etanol | **CHAVE OFF IMEDIATO** — ventilar e eliminar antes de religar |
| Luz de óleo não apaga (`> 2 s`) | **DESLIGAR MOTOR IMEDIATAMENTE** |
| **`CLT >= 103 °C`** (alerta em **`100 °C`**) | **DESLIGAR MOTOR IMEDIATAMENTE** em parada segura — auditar arrefecimento |
| `syncLossCounter > 0` ou reset de `secl` | **ABORTAR** — não ir para a rua |
| `freeRAM < 250 B` ou assinatura `!= 2025.01.7` | **BLOQUEAR** qualquer escrita Page 15 / Burn EEPROM |
| Qualquer alteração para `"Spark Only"` ou `advTable1 > 28°` @ `>= 70 kPa` | **ABORTAR** — risco ao catalisador / detonação |

---

## Protocolo de Emergência — Piloto Solo

Regras obrigatórias ao rodar sem passageiro na BMW E36 (M52B28 ITB):

1. **Desarme imediato com `ESPAÇO`:** a barra de espaço desarma o acerto ao vivo do Co-Pilot instantaneamente em qualquer aba ou janela de ajuste (`Sheet` aberto), sem precisar usar o mouse.
2. **Burn estritamente manual:** mantenha **Auto-Burn** e **Burn on Close** desativados no TunerStudio (`auto_burn = False`). Nunca faça Burn com o carro em movimento; grave apenas parado, em marcha lenta estável ou KOEO (confira `freeRAM >= 250 B` no próprio TunerStudio; o plugin não monitora `freeRAM`).
3. **Arrefecimento ramificado (aviso em `100 °C`, pausa em `103 °C`, alarme crítico `STOP` em `106 °C`):**
   - **`CLT >= 100 °C`:** aviso imediato na tela. Alivie o acelerador e fique atento à temperatura (a própria ECU já começa a reduzir o corte de giro progressivamente a partir de `98 °C` via `coolantProtRPM`).
   - **`CLT >= 103 °C` (padrão de pausa do Co-Pilot, configurável em **Ajustes**):** o aprendizado pausa automaticamente. Ligue o aquecedor da cabine no máximo (ventilador no talo) e prepare uma parada segura; mantenha em lenta por `10–20 s` somente se estiver caindo com a ventoinha atuando, caso contrário desligue o motor (**nunca abra a tampa do reservatório quente**).
   - **`CLT >= 106 °C` (`STOP` crítico):** alivie a carga, alcance o primeiro recuo seguro e desligue o motor imediatamente — **jamais gire a chave para OFF com o carro em movimento** (na E36 a trava mecânica de direção pode travar o volante, além de perder servo-freio e direção hidráulica).
4. **Reversão segura (`Desfazer` / `Ctrl+Z` ou recarga do mapa base):** só execute reversões de mapa ou recarga de `.msq` com o carro completamente parado (preferencialmente com motor desligado em `0 RPM` / KOEO).
