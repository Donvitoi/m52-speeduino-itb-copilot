# Histórico de Versões e Iterações — M52 Co-Pilot & Speeduino M52 v3

Registro cronológico das fases, decisões técnicas, auditorias independentes, testes reais no carro e entregas.

---

## Não lançado

- **Documentação visual e técnica por mapa (`docs/mapas/`):** adicionada fonte única `docs/mapas/mapas.json`, gerador stdlib `scripts/build_map_docs.py`, 9 SVGs com leitura direta do `.msq` (`docs/img/mapas/`), páginas para VE, Lambda, ignição, VANOS, acelerador/ITB, transientes, partida/lenta, malha fechada e proteções, índice com tabela de sintomas e regras para IA, além de `tests/test_map_docs.py` no CI. Nenhum mapa, firmware, `.ini` ou plugin foi alterado.

---

## v4.4.1 (29/12/2026) — M52 Co-Pilot v2.4.1 (Desempenho no Mac), Dashboard Eco e Benchmark

- **M52 Co-Pilot v2.4.1 (`tunerstudio/M52-CoPilot.jar`):**
  - Dirty-checking visual completo em `Cockpit.tick()` (com rede de segurança de `1 s`) e cache da grade de mapa limitado a `2×/s` para mudanças apenas de cor.
  - Pausa completa de pintura quando a janela ou qualquer owner está minimizado (`ICONIFIED`), mantendo `Session`, aprendizado, proteções fail-closed e voz ativos, com restauração imediata ao desminimizar.
  - Correção da serialização excessiva no `StateStore`: marca sujo de forma barata e serializa os `~274 KiB` (buffer pré-dimensionado sem cópia dupla) apenas no vencimento do ciclo de `30 s` (na thread `m52-copilot`, passando bytes para `m52-io`), no `sleep` e no `stop()` não-bloqueante.
  - Migração automática de `renderQuality=0` legado (sem chave `fluency`) para **`Economia 8 fps (carro)`** e log periódico **`[PERF]`** a cada `60 s`.
  - **Upgrade real medido em Linux (`Xvfb`, carro virtual, 3× alternadas):** `v2.3.1 (renderQuality=0) → v2.4.1 (Economia 8 fps)` em cruzeiro: CPU `5,860 → 3,870 s` (`-34,0%`), alocação `21,81 → 2,01 MB/s` (`-90,8%`), redesenhos do mapa `182 → 92` *(não inclui TunerStudio, serial nem `WindowServer`; não é previsão para o MacBook Air)*.
- **Dashboard Eco & Benchmark Mac:**
  - Novo [`tunerstudio/dashboards/M52_Eco.dash`](tunerstudio/dashboards/M52_Eco.dash) (`scripts/build_eco_dash.py` + `tests/test_eco_dash.py`): 11 `Basic Readout` digitais ultraleves com `antiAliasing="false"` no cluster e em todos os componentes.
  - Novo [`tools/benchmark_mac.command`](tools/benchmark_mac.command) (somente leitura, sem `sudo`, `5 min` padrão) e guia [`docs/DESEMPENHO_MAC.md`](docs/DESEMPENHO_MAC.md) (incluindo avaliação JDK 17/21 + Metal e recomendação `Data Rate = 15/s`).
- **Firmware, `.ini` e mapas intactos:** `.hex` permanece `137309df8a6ab309c355641dbd5439e56a394fa5e527e438fb8d33f9b6ff16c8`.
- **Histórico:** histórico do repositório reorganizado; clones antigos precisam ser baixados novamente.

---

## v4.4.0 (29/12/2026) — Stage B v3.1, M52 Co-Pilot v2.4.0, Menu `M52 Acerto` e Diagnóstico USB

> *Não publicada como GitHub Release separada; incorporada na `v4.4.1`.*

- **Stage B v3.1 (`scripts/build_stage_b_v31.py` + 5 `.msqpart` em `tunes/stage_b_v31_parts/`):** gerado a partir de `tunes/M52_StageB_2026-12-29_usuario.msq` (rollback exato do `CurrentTune.msq` de 29/12).
  - **VE & eixos:** `load 46 → 44` e `rpm 1600→1500, +2100, -6400`; ajuste LSQ regularizado em `28.414` frames com regra estrita de suporte (`cw >= 8` altera, `cw >= 20` empobrece, nos folds CV e no fit final) e arredondamento inteiro estritamente dentro dos limites vs *prior* float: `CV wRMSE 3.798% → 3.708%`, `CV wMAE 2.728% → 2.672%`, `MAE in-sample 1.988% → 1.952%`, `93` células alteradas (`48` mais pobres, `45` mais ricas, máx `±5`), zero violações de arredondamento, zero hits `R19`.
  - **Lambda/AFR:** rampa suave `40=1.00 → 44=0.97 → 50=0.93 → 54=0.90 → 58=0.88 → 62=0.87 → 68=0.86 → >=76=0.85` com teto por RPM a partir de `4200 RPM`.
  - **Ignição (`advTable1`):** remove linha `126 kPa`, corrige inversão em `28 kPa`, avança cruzeiro (`+2°..+4°`, teto `40–42°`) e preserva `WOT <= 28°` (`>= 70 kPa`).
  - **Transientes & Partida/Lenta:** `aeTime = 120 ms`, `taeRates = [6,75,110,125]`, `dfcoDelay = 0.5 s`, `dfcoTaper = On (0.5 s, fuel=0, adv=0)`, `wueRates = 100` em `55 °C+` (valores `< 55 °C` preservados — sem dado a frio no mapa atual; logs 26–27/12 pediram ~107–109% em 40–45 °C), `iacCrankDuty = [60,52,42,34]`, `idleTaperTime = 5.0 s`, `iacOLPWMVal 75/80/90 °C → 24/23/22`.
- **M52 Co-Pilot v2.4.0 (`tunerstudio/M52-CoPilot.jar`):**
  - Substitui `"Aceitar base"` por botão real manual **`"Gravar na ECU (Burn)"`** (`ControllerAccess.sendBurnCommand(config)` na EDT, fila cancelável por `ESPAÇO` se clicado dirigindo, expiração `10 min`, confirmação via `burnPending` e, em Burns pequenos sem flag por `3 s` saudáveis, aviso informativo + botão explícito **`"Usar como nova base"`** sem rebase automático).
  - Backup atômico da última VE boa em `~/.m52copilot/ve_good_<fp>.bin`, restauração 1-clique `"Restaurar N células"` pós-reboot (ou parada/lenta para backup de sessão anterior), auto re-arm pós-gap `> 1.5 s` sem reboot (bloqueado após reboot) e logs `[DROP]` / `[RECONNECT]`.
  - Folha **`"Ajustes"`** (defaults: pausa `103 °C`, crítica `106 °C`, libera `100 °C`, CLT mín. `75 °C`, aviso `100 °C`, aviso `coolantProtRPM` desde `98 °C`).
  - Display sempre em `deviceScale` nativo (Retina), **`Fluidez`** (`8 / 15 / 30 fps`, `5 fps` sem foco, repaint inteligente) e slider de resolução até a área útil real + `"Preencher tela"`.
  - `EngineTest 152/152`, `HostTest 59/59`; CPU steady-state Xvfb Linux (`60 s` warm-up + `60 s`): `7.880s → 4.960s` (`-37,06%` CPU total; frio inicial `60 s`: `12.880s → 9.470s`, `-26,5%`).
- **INI, Ferramentas & Auditoria:** menu **`"M52 Acerto"`** (37 itens), eixo Y **`"Carga (kPa ou %ITB): "`**, [`scripts/virtual_dyno.py`](scripts/virtual_dyno.py), [`tools/diagnostico_conexao_mac.command`](tools/diagnostico_conexao_mac.command), [`tests/test_serial_recovery.py`](tests/test_serial_recovery.py), [`docs/CONEXAO_USB.md`](docs/CONEXAO_USB.md) e [`docs/MAPA_DE_PROGRESSO.md`](docs/MAPA_DE_PROGRESSO.md).
- **Firmware de produção preservado:** `dist/speeduino_m52_202501.7_pazi88.hex` mantém exatamente `SHA-256 137309df8a6ab309c355641dbd5439e56a394fa5e527e438fb8d33f9b6ff16c8`.

---

## v4.3.0 (28/12/2026) — Firmware `M52v3.1-LTPS-AVR`, Stage B/A v3.0 e M52 Co-Pilot v2.3.1

- Tag: `v4.3.0-m52-fw-v3.1-stageb-v3`
- **Firmware `M52v3.1-LTPS-AVR`:** Flash `216.426/253.952 B` (`85,2%`), SRAM `7.457/8.192 B` (`735 B` livres, `-35 B` vs `v3.0`), `m52State = 22 B`, `M52_STACK = 94 B`, `SHA-256: 137309df8a6ab309c355641dbd5439e56a394fa5e527e438fb8d33f9b6ff16c8`.
- **Stage B/A `v3.0`:** `reqFuel = 13.4 ms`, VE WOT `29–106%` / `27–106%`, compensação de `ChargeTemp`, eixos pares `fuelLoadBins [10..100]`, `rpmBins [600..6800]`, `itbSwitchTps [27.5, 32.0, 38.0, 45.5, 51.0, 54.0]`, `flexAdvAdj = 0` e `fuelTempTable = 100%`.
- **M52-CoPilot `v2.3.1`:** suporte a bins pares do Stage B (`28/34`), `TsEcu.caps()` dinâmico (`128/128` `EngineTest`, `49/49` `HostTest`).

---

## v4.2.2 (25/12/2026) — M52 Co-Pilot v2.3.0 (Escala, Resolução e Renderizador em Cache)

- Tag: `v4.2.2-m52-copilot-v2.3`
- Controles interativos de **UI Scale (`70%–150%`)**, **resolução de janela** e **qualidade de renderização** com persistência em `~/.m52copilot/ui.properties`.
- Cache offscreen HiDPI da grade `16×16` e caches de `Font`/`BasicStroke` reduzindo travamentos na interface (`3,10 ms/frame` medidos em ambiente de teste).

---

## v4.2.1 (24/12/2026) — M52 Co-Pilot v2.2.0 (Seleção Auto/Manual e Foco por Faixa)

- Tag: `v4.2.1-m52-copilot-v2.2`
- Alternância **`AUTO / MANUAL`** das etapas do guia (mantendo travas técnicas obrigatórias) e barra **`Faixa-alvo`** (`Todas`, `Lenta`, `Cruzeiro`, `Carga parcial`, `Carga alta`) mantendo proteção de carga alta.

---

## v4.2.0 (24/12/2026) — M52 Co-Pilot v2.1.0, Stage A/B v2.3 e Preset `ODG Dakar`

- Tag: `v4.2.0-m52-copilot-v2.1`
- Preset de 1 clique **`ODG Dakar (0.2-4.8V = 8.6-17.3 AFR)`** no `.ini` (`dist/` e espelho).
- Refinamento de **50 células** no Stage A `v2.3` (com regeneração do Stage B e `.msqpart`) com base nos logs de 23–24/12/2026.
- Log automático em `~/.m52copilot/copilot_session.log` (rotação `2 MiB`) e aprendizado de rua mais rápido mantendo os limites de segurança.

---

## v4.1.0 (24/12/2026) — M52 Co-Pilot v2.0.0 e Stage A v2.2

- Tag: `v4.1.0-m52-copilot-v2`
- `M52-CoPilot v2.0.0` (Java 8, Bierman `UDU^T` + Matérn-3/2, Huber IRLS, Tobit/Mills, handshake `FirmwareCaps`, kill-switch `ESPAÇO`, `StateStore` CRC-32, `OfflineRunner` e `scripts/offline_lolo_cv.py`).
- `Stage A v2.2` / `Stage B v2.2` / `.msqpart` e `.ini` (`blockingFactor = 121`, `tableBlockingFactor = 64`), remoção de `MSDROID_COMPAT`, curva barométrica unificada e `hardRevMode = Coolant based`.

---

## v4.0.0 (23/12/2026) — M52 Co-Pilot nativo no TunerStudio, VE Stage A v2 e reorganização do repositório

- **Aplicação unificada (`tunerstudio/M52-CoPilot.jar`):** plugin nativo do TunerStudio com acerto de VE ao vivo em RAM (`±8%` por base, `0` Burn automático), roteiro guiado de 6 fases, treino em carro virtual e leitura de `.mlg`. Passou por duas rodadas independentes de auditoria de segurança (14 defeitos corrigidos, **GO condicional** ao primeiro teste parado no TunerStudio 3.3.01 / Mac).
- **Reforços finais de segurança (`snap7`):** bloqueio de religação enquanto a sonda permanecer presa no limite pobre (`>= 20 s`), preservação do alerta `STOP`, descarte de pisadas na Fase 6 quando a VE já estiver fora do alvo antes ou depois da abertura, teto de `30%` em `taeRates[0]`, e limpeza da fila de orientação ao editar VE durante conferência.
- **Mapas medidos nos logs de 21–22/12/2026:** VE **Stage A v2** fecha o vale pobre de 60–66 kPa (`+22%` a `+54%`) e redesenha o eixo Y (`16..90 kPa`, triplicando a resolução em `70..90 kPa`), derrubando o erro médio de `5,16% → 2,61%` e tempo `> 5%` pobre de `27,9% → 3,1%`. **Stage B** reconstruído com `itbSwitchTps` na unidade mapeada da curva NL-TPS.
- **Reanálise de transientes (`aeTime = 40 ms`):** 18 das 21 pisadas pobres de 22/12 vinham do vale de VE em 60–66 kPa; nas 6 aberturas limpas (no alvo antes e depois), a mediana foi `0,13 s` (vs `0,33–0,40 s` sem AE em 21/12). Recomendação atualizada: acertar a VE primeiro com o Stage A v2 antes de ajustar AE na Fase 6.
- **Organização profissional do repositório:** página inicial reescrita (`README.md`), documentação dedicada da VE ([`docs/VE_STAGE_A_V2.md`](docs/VE_STAGE_A_V2.md)) e da auditoria ([`docs/REVISAO_22DEZ_2026.md`](docs/REVISAO_22DEZ_2026.md)), tabelas avulsas em `tunes/`, e todo conteúdo obsoleto (antigo painel web `copilot/`, experimento `colab/`, guias antigos, specs v6.2, handoffs e sessões) movido para [`archive/`](archive/README.md) mantendo os 4 Hard Gates + 65 testes Python 100% verdes.
- **Corrigido nos tunes/validadores:** `lambdaTable` sincronizada com `afrTable`, `resetControl` restaurado para `Serial Command`, filtro VEAL ajustado para não ocultar leituras no limite pobre, e novas regras R12/R19/R20 no validador de `.msq`.

---

## Fase 0 — Infraestrutura Base & Ponte Zero Trust Mac ↔ Colab GPU

- **Commit `5ca81870`** — Inicialização do repositório local (`dulwich` pure-Python sem depender de Homebrew/Xcode CLT), `.venv` isolado e `.gitignore` Zero Trust (bloqueio de `.env.colab`, chaves privadas, tokens e estado Tailscale).
- **Commit `9322bbfb`** — Implementação da ponte de offload para GPU no Colab ([`colab/offload_client.py`](colab/offload_client.py), [`colab/colab_offload_mcp.py`](colab/colab_offload_mcp.py), [`colab/test_bridge.py`](colab/test_bridge.py)) compatível com API OpenAI `/v1/chat/completions` atrás de Auth Proxy 256-bit com validação de `HTTP 401` sem Bearer e `HTTP 200` com Bearer.
- **Commit `93f6b21a`** — Implementação do modo terminal-only userspace `tailscaled` no macOS (contornando travamentos de sign-in do app GUI) com roteamento automático via proxy local para o worker Colab (`gemma4:12b`).

---

## Fase 1 — Firmware Speeduino `202501.7` M52 v3 (Pazi88 MS41 rev 1.3)

- **Commit `cf529aeb`** — Construção completa do fork Speeduino `202501.7` em [`speeduino-m52-adv/`](speeduino-m52-adv/):
  - **Auditoria crítica `pinCoil1..6` (Wasted COP 6+3, Issue #1245):** correção em `init.cpp` e validação em `board_avr2560.h` (`BMW PnP`, case 55) garantindo `pinMode(..., OUTPUT)` e disparo pareado nos 6 drivers físicos com `INJ_CHANNELS=6` e `IGN_CHANNELS=3`.
  - **Integração dos 6 Hooks M52 v3:**
    1. `m52AdvInit()` em `speeduino.ino` (`configPage15` offsets `106..199`, 94 bytes).
    2. `m52ProcessTPS()` em `sensors.cpp` (Failsafe ADC `[20..250]` + curva Non-Linear TPS 8 pts).
    3. `m52CalcITBLoad()` em `speeduino.ino` (ITB Blending SD ↔ Alpha-N + Bit 6 Opção B para Ignição/VANOS).
    4. `m52CalcChargeTemp()` em `corrections.cpp` (Charge Temp Blending contra *heat-soak*).
    5. `m52ApplyXTau()` e `m52EgoStepAllowed()` em `speeduino.ino` / `corrections.cpp`.
    6. `m52GetEffectiveSoftRevLim()` (`6650 RPM`) e `m52EvalHardRevCut()` (`6800 RPM` `Fuel Only`, histerese `120 RPM`).
  - **Telemetria estendida (`LOG_ENTRY_SIZE = 134`, `ochBlockSize = 134`):** adição dos 4 canais `m52ItbLoad`, `m52ChargeTemp`, `m52XTauCorrPct`, `m52StatusFlags` no `liveData` e em `speeduino_m52_adv.ini`.
  - **Otimização de SRAM no ATmega2560:** desabilitação de `Serial3` (`-DM52_DISABLE_SERIAL3=1`) e troca segura de `-O3` para `-O2`, atingindo **`213.324 B` Flash (`81.4%`)** e **`7.490 B` Data (`91.4%`, ~`702 B` livres)**.
  - **Geração dos tunes a partir do `CurrentTune.msq` real:** criação de `M52_StageA_ReadyToRun.msq` e `M52_StageB_ITB_Blended.msq` via [`scripts/patch_current_tune_msq.py`](scripts/patch_current_tune_msq.py).

---

## Fase 2 — App Local M52 Virtual Tuner Co-Pilot v3 (macOS)

- **Commit `da98ecc8`** — Construção do app web local escuro (`127.0.0.1:8080`) com voz PT-BR (`say -v Luciana`), launcher `start_copilot.command` e 3 modos:
  - **Modo 2 (Padrão):** Standalone Super-AutoTune via protocolo binário CRC32 `202501.7` escrevendo apenas em RAM (trava `±8%`, regularização 2D, Snapshot/Undo 1-clique, Burn estritamente manual).
  - **Modo 1:** Proxy Serial-TCP transparente (`127.0.0.1:2000`) para comparação lado a lado com TunerStudio + VEAL.
  - **Modo 3:** Upload e análise offline de `.csv` do MegaLogViewer (+ offload opcional para GPU Colab).
  - Monitoramento contínuo de `freeRAM` da ECU, `CLT > 100 °C`, bateria `< 12.2 V` e mistura pobre `> 65% Load` com supressão total em Cutoff/DFCO/Soft-Hard Cut.

---

## Fase 3 — Auditorias Profundas de Segurança, Viagem e Norma ISO 26262 / MISRA

- **Commit `5e48d73e`** — **Auditoria #1:**
  - Garantido set de `BIT_STATUS2_HRDLIM` no caminho `HARD_CUT_FULL` para telemetria consistente de corte de giro.
  - Corrigido escalonamento `x2` de `fuelLoadBins` na leitura da Page 2 (`SpeeduinoCRCClient`).
  - Endurecido `start_copilot.command` e criado atalho no Desktop (`/Users/usuario/Desktop/M52 Co-Pilot.command`).
- **Commit `a18bf3c0`** — **Auditoria de Viagem (Road-Trip Hardening):**
  - Promoção da aritmética de filme de parede X-Tau para 32-bit sem overflow.
  - Correção de `SoftLimMax = 1.0 s` (evitando sobreaquecimento de catalisador em retardo prolongado).
  - Serial macOS anti-reset (`HUPCL` desabilitado) + `caffeinate -dis` no launcher para prevenir desligamento da ECU/TS em segundo plano.
- **Commit `585a2b02`** — **Auditoria ISO 26262 / MISRA + Simulação de 2 Horas:**
  - Failsafe de EEPROM apagada (`0x00` / `0xFF`) em `m52_advanced.cpp` (`m52CfgInvalidOrErased()`).
  - Decaimento limpo da poça de etanol X-Tau durante DFCO (`basePw_us == 0`).
  - Leitura `r\x00\x30` CRC32 de `liveData` com fallback automático `134 → 130 bytes`.
  - Desbloqueio do diálogo `revDialog` no `.ini` e compilação final do `.hex` oficial (`SHA-256: af979553...`).
  - Adição de simulação de viagem de 2 horas (**72.000 amostras**) validando **0 falsos alarmes** e uso de memória estritamente limitado (`deque` bounded) + fuzzing C++ com UBSan.

---

## Fase 4 — Testes Reais no Carro, Estabilização Serial & Stage B + Tutorial v4

- **Commit `64b635e3`** — Retry automático no handshake `Q`/`S` para contornar ruído de framing/bootloader do ATmega2560 e exibição clara de erros seriais na UI.
- **Commit `750972ab`** — Abertura serial compatível com BlackBoard Mega (DTR/RTS padrão na abertura + espera de `2.2 s` do bootloader + `HUPCL OFF` para não resetar ao fechar).
- **Commit `210c139e`** — Correção de um bloqueio em marcha lenta: o gate de cutoff (`tps < 2%`) estava descartando amostras de marcha lenta (`800 RPM`); corrigido para exigir `RPM > 1300` quando `TPS < 2%`.
- **Commit `e6392bc9`** — **Stage B & Co-Pilot v4 (Tutorial Guiado Estrito):**
  - Reamostragem inteligente das tabelas VE e AFR do `M52_StageB_ITB_Blended.msq` para o eixo de ITB Load (`16..100%`).
  - Evolução do Co-Pilot para tutorial guiado de 6 fases com validação por convergência real (tempo mínimo na janela + células preenchidas + erro médio `<= 0.35 AFR` + `ΔVE <= 2.5%`).

---

## Fase 5 — Co-Pilot v5 (Otimizador Multi-Tabela de 8 Tabelas + Painel Único Ao Vivo)

- **Commit `782832e9`** — **Otimizador Multi-Tabela Adaptativo (`copilot/m52_multitable_optimizer.py`):**
  - Adicionados 7 novos otimizadores físicos além do VE (`Page 2`):
    - **Ignição 16×16 (`Page 3`):** atraso automático `-2°` na célula de knock e `-1°` nas vizinhas, suavização de picos isolados `>= 4°`, janela `[-4°, +1°]`, teto rígido **`<= 28°` em WOT (`>= 85%` carga)**.
    - **VANOS / VVT 8×8 (`Page 7`):** desliga (`0%`) acionamento indesejado em lenta (`< 1400 RPM`, `TPS < 4%`) ou alta (`>= 4900 RPM`).
    - **Page 15 M52 v3 (94 bytes binários verificados 1-para-1, offsets `106..199`):** `itb_switch`, `nl_tps`, `charge_temp`, `xtau` e `ego_delay`, com bloqueio automático (`HTTP 409`) em firmware não-v3 ou EEPROM apagada.
  - Snapshot/Undo unificado across Pages `2/3/7/15` + Burn manual multi-página com trava `freeRAM < 250 B`.
- **Commit `6d68d163`** — **Painel Único Ao Vivo (Single-Page Live Editor & Auto-Apply RAM):**
  - Todas as 8 tabelas + 8 flags + 9 escalares visíveis e editáveis na mesma página (`http://127.0.0.1:8080`), com DOM *build-once / patch-in-place* (nunca rouba foco de `<input>` a 10 Hz), cursor ativo simultâneo em todas as tabelas, flash visual em tempo real em cada célula modificada, botão **`Auto-Apply RAM ao Vivo`** (padrão `OFF`, sempre `auto_burn = False`), `POST /api/tables/edit-cell` e feed ao vivo de alterações (`#live-changes-box`).

---

## Fase 6 — Forense dos Logs Reais de Rua (14/12/2026) & Correções v5.1

- **Descobertas forenses nos logs reais ([`logs_and_tunes/`](logs_and_tunes/)):**
  1. **ECU física ainda rodava `Speeduino 2025.01.6`:** comprovado pela assinatura nos 4 logs `.mlg` + Co-Pilot, `FuelLoad == MAP` em `18.330/18.330` linhas, e canais M52 zerados (`M52 ITB Load = 0`, `M52 Status Flags = 0x00`). O TunerStudio gravou os 94 bytes da Page 15 na EEPROM, mas o firmware `.6` não os executa — e a trava do Co-Pilot bloqueou corretamente a escrita da Page 15.
  2. **Comparativo real VEAL vs Co-Pilot no carro:**
     - TunerStudio VEAL (`21.29.20 → 21.52.37`): alterou `118/256` células (MAE caiu de `0.64 → 0.35 AFR`), mas sem ITB Blend ativo criou picos extremos (`94@1100: 161→222`, `88@1100: 167→226`).
     - Co-Pilot v5 (`21.52.37 → CurrentTune.msq`, `108` RAM writes, `1` Burn): alterou `51/256` células, desfazendo exageros do VEAL (`-15`, `-14`, `-13`) e enriquecendo cruzeiro pobre (`+6` a `+9`), derrubando o erro de lenta de `0.65 → 0.26 AFR`.
     - Mesmo em modo leitura na Page 15, o Co-Pilot mediu os **switchpoints reais das ITBs do carro** (`800 RPM: 8.2%`, `1500: 12.2%`, `2500: 13.6%`, `4000: 18.3%`), detectou *heat-soak* (`IAT` até `66 °C`) e propôs ajustes em `itb_switch`, `nl_tps`, `charge_temp` e `xtau`.
  3. **Alerta térmico nos logs:** `CLT >= 100 °C` em `77.6%` do log `21.32.12.mlg` (pico `107 °C` no TS e `108 °C` no Co-Pilot) com `fanEnable = "Off"` no `CurrentTune.msq`.
- **Commit `3b220257`** — **Correções da Auditoria v5.1:**
  1. Corrigido efeito "elástico" no `Auto-Apply RAM` (amostras agora ponderadas por `ve_mult * (cur_v / base_v)` com decaimento exponencial suave em `weight_sum >= 30.0`).
  2. Corrigida trava da Fase 2 (`_region_max_delta_pct` agora mede o delta residual vs `current_ve_table`, destravando progressão automática Fase 2 → 6).
  3. Adicionado `clear_observations(table_id)` após aplicação em RAM para eliminar runaway em ticks repetidos de `Auto-Apply RAM` nas 7 tabelas multi-tabela.
  4. Corrigido sinal físico invertido em `xtau_rpm_mult` (`+mean_r * 3.0` verificado contra `m52ApplyXTau()` em `m52_advanced.cpp`).
  5. Fallback limpo de `m52_charge_temp` para `IAT` em `2025.01.6` + banner visual `#fw-alert-banner` no topo do Co-Pilot + remoção do `.hex` duplicado pré-auditoria em `dist/`.
  6. Adicionada 9ª suíte de regressão em `tests/test_copilot_suite.py` — todas as 9 suítes passando (`ALL PHASE 2+ MULTI-TABLE CO-PILOT SUITE TESTS PASSED!`).
