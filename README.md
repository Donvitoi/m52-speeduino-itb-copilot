# M52 Co-Pilot & Speeduino M52 v3

[![Firmware](https://img.shields.io/badge/Speeduino-202501.7%20M52%20v3.1-blue)](#1-downloads-prontos-para-o-carro)
[![MCU](https://img.shields.io/badge/ATmega2560-Flash%2085.2%25%20%7C%20SRAM%20735B%20free-informational)](#4-especifica%C3%A7%C3%A3o-do-ve%C3%ADculo-e-hardware)
[![Plugin](https://img.shields.io/badge/TunerStudio%20Plugin-M52%20Co--Pilot%20v2.4.1%20(Java%208)-brightgreen)](#2-m52-co-pilot-acerto-ao-vivo-no-tunerstudio)
[![Safety](https://img.shields.io/badge/Catalyst%20Cut-Fuel%20Only%206650%2F6800%20RPM-orange)](#3-seguran%C3%A7a-o-que-foi-testado-vs-n%C3%A3o-testado)
[![Hard Gates](https://img.shields.io/badge/Hard%20Gates-4%2F4%20PASS%20%7C%20Preflight%208%2F8-success)](#6-valida%C3%A7%C3%A3o-de-engenharia-e-build)

Plataforma unificada de **firmware ATmega2560**, **mapas medidos em rua (Stage A v2 / Stage B ITB)** e **plugin nativo do TunerStudio (`M52 Co-Pilot`)** para um **BMW E36 328i (1996) M52B28 aspirado com 6 ITBs de E46 M3**, em **Etanol (E100)**, **com catalisador**, rodando em **Pazi88 Speeduino MS41 rev 1.3 (Wasted COP 6+3)**.

![M52 Co-Pilot rodando dentro do TunerStudio](docs/img/co_pilot.png)

---

## 1. Downloads Prontos para o Carro

Baixe direto no Mac ou PC dedicado ao carro:

| Artefato | Arquivo | Descrição |
| :--- | :--- | :--- |
| **Plugin M52 Co-Pilot** | [`tunerstudio/M52-CoPilot.jar`](tunerstudio/M52-CoPilot.jar) | Plugin oficial **v2.4.1** para TunerStudio MS registrado (3.3+). Acerto ao vivo em RAM, botão manual **`Gravar na ECU (Burn)`**, folha **`Ajustes`** (`103/106 °C`), **`Fluidez`** (`8/15/30 fps` em Retina nativo, dirty-check visual, pausa minimizada e `StateStore` coalescido), recuperação pós-reboot (`ve_good_<fp>.bin`) e logs `[DROP]/[RECONNECT]/[PERF]`. |
| **Dashboard Eco (opcional)** | [`tunerstudio/dashboards/M52_Eco.dash`](tunerstudio/dashboards/M52_Eco.dash) | 11 `Basic Readout` digitais ultraleves (`antiAliasing="false"`, zero imagens/ponteiros) para reduzir CPU no MacBook Air. *(Ainda não aberto no TunerStudio.)* |
| **Mapa Stage A v3 (fallback MAP)** | [`dist/M52_StageA_ReadyToRun.msq`](dist/M52_StageA_ReadyToRun.msq) | `FW v3.1`, `reqFuel = 13.4 ms` (VE física `27–106%`), `rpmBins = 600..6800`, eixo Y `16..90 kPa`, compensação barométrica `70..112 kPa`. |
| **Apenas tabela VE Stage A v2** | [`tunes/M52_StageA_v2_VE.table`](tunes/M52_StageA_v2_VE.table) | Arquivo histórico (`reqFuel = 6.7 ms`); backup anterior em [`tunes/M52_StageA_anterior_VE.table`](tunes/M52_StageA_anterior_VE.table). |
| **Mapa Stage B v3.1 (ITB Blended)** | [`dist/M52_StageB_ITB_Blended.msq`](dist/M52_StageB_ITB_Blended.msq) | `FW v3.1` (`M52v3.1-LTPS-AVR`), `reqFuel = 13.4 ms`, VE ajustada em `28.414` frames de 28–29/12 (`load 44`, `rpm 1500/2100`, `cw >= 8 / >= 20`, `CV wRMSE = 3,71%`, `CV wMAE = 2,67%`, `MAE in-sample = 1,95%`), rampa Lambda, ignição de cruzeiro (`WOT <= 28°`), AE/DFCO e partida/lenta. Peças modulares em [`tunes/stage_b_v31_parts/`](tunes/stage_b_v31_parts/) e rollback em [`tunes/M52_StageB_2026-12-29_usuario.msq`](tunes/M52_StageB_2026-12-29_usuario.msq). |
| **Definição TunerStudio (`.ini`)** | [`dist/speeduino_m52_adv.ini`](dist/speeduino_m52_adv.ini) | `signature = "speeduino 202501"`, `ochBlockSize = 134`, canais M52 (`130..133`), menu **`M52 Acerto`** (37 itens), eixo Y **`Carga (kPa ou %ITB): `** e preset `ODG Dakar`. |
| **Firmware `.hex` de produção** | [`dist/speeduino_m52_202501.7_pazi88.hex`](dist/speeduino_m52_202501.7_pazi88.hex) | `M52v3.1-LTPS-AVR` · `SHA-256: 137309df8a6ab309c355641dbd5439e56a394fa5e527e438fb8d33f9b6ff16c8` (verificado em [`dist/RELEASE_SHA256.txt`](dist/RELEASE_SHA256.txt)). |

> **Antes de carregar o Stage B v3:** como a assinatura base continua `"speeduino 202501"`, confirme **`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`** na barra de título do TunerStudio após gravar o `.hex`, clique em **Burn** com o motor **parado**, faça **power-cycle (chave OFF 5–10 s → ON)** e confirme **`Required Fuel = 13.4 ms`** e **`m52FwTarget = M52v3.1-LTPS-AVR`**.
>
> **Injetores (`Bosch 0 280 156 052 @ 5 bar`, E100, `dutyLim = 85%`):** seguro até `6.800 RPM` em SP quente (`92 kPa, 28 °C`) e Campos (`83 kPa`); em **SP frio (`<= 15 °C`)** o teto de `85%` atua a partir de `~5.900 RPM` (podendo acionar `afrProtect` em `6.400–6.800 RPM`) — **abaixo de ~15 °C em SP, não passe de `5.900 RPM` em WOT**. **Ao nível do mar / praia (`~101,3 kPa`), limite WOT a `<= 5.500 RPM` (`25 °C`) ou `<= 5.200–5.300 RPM` (`15 °C`)** — reduza as **4 primeiras células de `coolantProtRPM`** (`0–98 °C`) e `SoftRevLim` (`HardRevLim` é ignorado em `Coolant based`) e **nunca** suba `dutyLim > 85%`. *(Evite WOT nos primeiros `40 s` após a partida: `afrProtect` aguarda `ego_sdelay = 40 s`.)*
>
> **Flex Fuel futuro (`flexEnabled = "Off"`):** `flexAdvAdj` já foi **zerado (`0°`)** e `fuelTempTable` **neutralizada (`100%`, bins `[0..100 °C]`)** nos `.msq`. Ao ativar `flexEnabled` no futuro, volte `reqFuel` de `13.4` para `8.5 ms` (mantendo a VE intacta) **e multiplique `taeRates` por `1,57`** (AE escala com `reqFuel`).

### Guias Essenciais
- **[Mapa de Progresso do Acerto (`docs/MAPA_DE_PROGRESSO.md`)](docs/MAPA_DE_PROGRESSO.md)** — maturidade `0–5` por área (wideband, VE, lambda, ignição, AE, DFCO, partida, warm-up, lenta, EGO, arrefecimento, USB, X-Tau, STM32).
- **[Desempenho no Mac (`docs/DESEMPENHO_MAC.md`)](docs/DESEMPENHO_MAC.md)** — otimizações da `v2.4.1`, dashboard [`M52_Eco.dash`](tunerstudio/dashboards/M52_Eco.dash), `Data Rate 15/s`, avaliação JDK 17/21 + Metal e script [`tools/benchmark_mac.command`](tools/benchmark_mac.command).
- **[Conexão USB e Reset DTR (`docs/CONEXAO_USB.md`)](docs/CONEXAO_USB.md)** — diagnóstico das 3 quedas de 28–29/12, correção `D43→RESET` / cap `10 µF` e coletor `tools/diagnostico_conexao_mac.command`.
- **[Instalar e usar o M52 Co-Pilot (`docs/CO_PILOT.md`)](docs/CO_PILOT.md)** — passo a passo completo, primeiro teste parado e solução de problemas.
- **[Análise visual da VE Stage A v2 (`docs/VE_STAGE_A_V2.md`)](docs/VE_STAGE_A_V2.md)** — por que cada região da tabela mudou e como o erro caiu pela metade.
- **[Auditoria independente de 22/12/2026 (`docs/REVISAO_22DEZ_2026.md`)](docs/REVISAO_22DEZ_2026.md)** — prioridades físicas no carro (água 104 °C, USB, injetores 80% duty, lenta a 3°), erros anteriores corrigidos e parecer do revisor.
- **[Guia simples de gravação e partida (`docs/GUIA_SIMPLES_FLASH_E_ACERTO.md`)](docs/GUIA_SIMPLES_FLASH_E_ACERTO.md)** e **[Checklist técnico KOEO (`docs/KOEO_ZERO_STIM_CHECKLIST.md`)](docs/KOEO_ZERO_STIM_CHECKLIST.md)**.

---

## 2. M52 Co-Pilot: Acerto ao Vivo no TunerStudio

Um único programa dentro do TunerStudio — sem navegador, sem Python e sem disputar a porta USB com a ECU.

### Instalação rápida (Mac / Windows)
1. Abra o projeto no **TunerStudio MS registrado** (`3.3.01+`) usando `dist/speeduino_m52_adv.ini`.
2. Vá em **Tools → TunerStudio Plugins → Add or Update a Plugin** e selecione [`tunerstudio/M52-CoPilot.jar`](tunerstudio/M52-CoPilot.jar).
3. Feche e reabra o TunerStudio.
4. Abra **Tools → M52 Co-Pilot** (use **Treinar** offline para conhecer o fluxo no carro virtual antes de conectar na ECU).

### Roteiro de 6 fases dentro do plugin
| Fase | Objetivo | Ação do M52 Co-Pilot |
| :--- | :--- | :--- |
| **1. Base MAP** | Conferir `VE1`, sensores KOEO, corte `Fuel Only`, CLT, altitude, reinícios e lenta | Valida orientação da tabela em 25 pontos reais e bloqueia escrita até bater com a ECU |
| **2. Virada ITB** | Medir com quanto pedal o MAP atinge 90% do Baro por faixa de RPM | Extrai os pontos de virada dirigindo normalmente e converte para a curva NL-TPS |
| **3. Montar ITB** | Converter o seu Stage A medido em Stage B (`10..100 %Load`) | Aplicação atômica em RAM (motor parado/KOEO), com lista prévia e **Desfazer** completo |
| **4. VE ao vivo** | Acertar a superfície VE em tempo real (kPa ou ITB) | Passos limitados a **±8% por base** (máx. 3% a cada 2 s), compensação de atraso da sonda e proteção de carga alta |
| **5. Malha fechada** | Ajustar e validar EGO PID (`±10%`, 8 eventos, delay por RPM) | Verifica se o EGO atua dentro de `95%–105%` sem oscilar a lenta |
| **6. Transientes** | Refinar AE (`aeTime` / `taeRates`) ou testar X-Tau | Mede 4 pisadas rápidas limpas (descartando pisadas com VE fora do alvo) e propõe 1 passo por vez |

> **Mudança de mapa VE (Stage A v1 → Stage A v2):** erro médio nos 5 logs reais caiu de **`5,16% → 2,61%`** (fora da amostra: `2,97%`) e tempo `> 5%` pobre caiu de **`27,9% → 3,1%`**, fechando a cratera de `60–66 kPa` (`+22%` a `+54%`) e triplicando a resolução no topo (`70, 76, 80, 84, 88, 90 kPa`). Veja a explicação completa em [`docs/VE_STAGE_A_V2.md`](docs/VE_STAGE_A_V2.md).

![Stage A v2 — VE nova e variação sobre o mapa anterior](docs/img/stage_a_v2_ve.png)

---

## 3. Segurança: O que Foi Testado vs. NÃO Testado

| Proteção / Escopo | Status | Evidência |
| :--- | :--- | :--- |
| **Limites de acerto ao vivo** | **Testado** | `±8%` inteiro por base, `<= 3%/2 s`, carga alta na rua nunca empobrece (`Modo pista` OFF), pausa configurável em **Ajustes** (default `103 °C`, STOP `106 °C`, libera `100 °C`, aviso `coolantProtRPM` a partir de `98 °C`), desarme em sonda travada/pobre, **`Gravar na ECU (Burn)`** estritamente manual (lenta/parado `2 s`, fila cancelável por `ESPAÇO`, `burnPending`). |
| **Revisão independente do plugin** | **GO (v2.4.1)** | Red-Team independente **`GO`** (`84930b1`, incl. `StateStore` lazy com flush imediato em `sleep()`/`30 s`, buffer `281.168 B` sem dobra, `WindowStateListener` na cadeia `getOwner()` e proteção de rotação de `fingerprint`), `EngineTest` `156/156`, `HostTest` `67/67`, `test_eco_dash` `4/4`, screenshots `1x`/`2x` e validação contra `TunerStudioPluginAPI.jar`. |
| **Firmware & ABI (Hard Gates 1–6)** | **PASS** | Flash `216.426 / 253.952 B` (`85,2%`), SRAM `7.457 / 8.192 B` (`735 B` livres, `m52State = 22 B`, `M52_STACK = 94 B`), `simavr` ATmega2560 `11/11`, C++ UBSan + SIL + caos `45/45`. |
| **TunerStudio 3.3.01 real, Mac e carro** | **NÃO testado** | **Obrigatório** executar o teste parado em marcha lenta (confirmar `Tabela da ECU conferida`, movimentação pequena na VE Table e `Desfazer`) antes de sair para a rua. |
| **Detonação e partida `< 28 °C`** | **NÃO testado** | O plugin nunca altera ignição (permanece em MAP) e não lê sensor de detonação. |

---

## 4. Especificação do Veículo e Hardware

| Item | Especificação Verificada |
| :--- | :--- |
| **Veículo / Motor** | 1996 BMW E36 328i — `M52B28` aspirado com ITBs de BMW E46 M3 (`S54B32`) |
| **Combustível / Injetores** | Etanol (escala gasolina `14.7` lenta/cruzeiro, `12.5` WOT) · Bosch `0 280 156 052` @ 5 bar |
| **ECU / Ignição** | **Pazi88 Speeduino MS41 rev 1.3** (ATmega2560, `BMW PnP` case 55) · `INJ_CHANNELS=6`, `IGN_CHANNELS=3` (`Wasted COP 6+3`) |
| **Sensores** | Baro externo `MPXH6115A6U` (`A5`, SP ~`91–92 kPa`), TPS BMW invertido (`240 → 45`, failsafe `[15..252]`), Wideband Bosch LSU 4.2 + ODG Dakar |
| **Proteção de Catalisador** | `engineProtectType = "Fuel Only"`, `hardCutType = "Full"`, Soft **`6650 RPM`** (`6600 + 50`), Hard **`6800 RPM`** (histerese `120 RPM`) |

---

## 5. Estrutura do Repositório

```text
.
├── README.md                    # Visão geral, downloads rápidos e status de validação
├── CHANGELOG.md                 # Histórico cronológico de versões e entregas
├── dist/                        # Artefatos auditados de release (.hex, .ini, Stage A/B .msq, SHA-256)
├── tunerstudio/
│   ├── M52-CoPilot.jar          # Plugin compilado pronto para instalar no TunerStudio
│   ├── plugin/                  # Código-fonte Java 8, testes (EngineTest/HostTest) e build.sh
│   ├── m52_advanced_ini_snippet.ini
│   └── veal_m52_preset.json     # Preset VEAL atualizado para escala Lambda
├── tunes/                       # Tabelas VE avulsas (Stage A v2 + backup) e .msqpart
├── docs/
│   ├── CO_PILOT.md              # Manual do plugin M52 Co-Pilot
│   ├── VE_STAGE_A_V2.md         # Análise profunda da VE Stage A v2 por região
│   ├── REVISAO_22DEZ_2026.md    # Relatório completo da auditoria independente
│   ├── GUIA_SIMPLES_FLASH_E_ACERTO.md
│   ├── KOEO_ZERO_STIM_CHECKLIST.md
│   ├── img/                     # Capturas do plugin e heatmap da VE v2
│   └── specs/                   # Especificações de engenharia do firmware (w02..w12, c3, c4)
├── firmware/                    # Módulo C++ isolado M52 v3 (m52_advanced.{h,cpp})
├── speeduino-m52-adv/           # Código-fonte completo do firmware Speeduino 202501.7 M52 v3
├── patches/                     # Patch unificado reprodutível (16 arquivos)
├── scripts/                     # 4 Hard Gates (gate1..4), preflight_car_check.py e validadores MSQ
├── tests/                       # Testes C++ UBSan, testes do plugin Java e regressão de protocolo
├── logs_and_tunes/              # Datalogs históricos e backups usados no Gate 3 (SIL)
└── archive/                     # Conteúdo aposentado (legacy_web_copilot/, colab/, docs/, handoffs/, sessions/)
```

---

## 6. Validação de Engenharia e Build

### Recompilar o plugin `M52-CoPilot.jar`
Requer JDK 17+ (gera bytecode Java 8) e o `TunerStudioPluginAPI.jar` da pasta `lib/` do seu TunerStudio (proprietário da EFI Analytics, nunca versionado neste repositório):

```bash
./tunerstudio/plugin/build.sh /Applications/TunerStudioMS.app/Contents/Java/lib/TunerStudioPluginAPI.jar
```

### Rodar os 4 Hard Gates, suíte de testes e pré-voo completo

```bash
python3 scripts/gates/gate1_avr_memory.py
python3 scripts/gates/gate2_ini_struct_sync.py
python3 scripts/gates/gate3_sil_replay.py
python3 scripts/gates/gate4_simavr_cycles.py
python3 scripts/preflight_car_check.py --no-checklist
shasum -a 256 -c dist/RELEASE_SHA256.txt
```

### Zero Trust & Segurança de Repositório
- Chaves privadas (`*.pem`, `*.key`), tokens, `.env.colab`, `TunerStudioPluginAPI.jar` e logs pessoais não públicos são bloqueados pelos scanners em [`scripts/git_stage_commit.py`](scripts/git_stage_commit.py) e [`scripts/preflight_car_check.py`](scripts/preflight_car_check.py).
- O conteúdo aposentado (antigo painel web `copilot/`, offload `colab/`, guias antigos e notas de handoff) está organizado em [`archive/`](archive/README.md).
