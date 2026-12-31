# M52 Co-Pilot & Speeduino M52 v3

[![Release](https://img.shields.io/github/v/release/Donvitoi/m52-speeduino-itb-copilot)](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest)
[![CI](https://github.com/Donvitoi/m52-speeduino-itb-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Donvitoi/m52-speeduino-itb-copilot/actions/workflows/ci.yml)
[![Plataforma](https://img.shields.io/badge/ATmega2560%20%7C%20Java%208-blue)](#estrutura-do-repositório)
[![Segurança](https://img.shields.io/badge/Fuel%20Only-6650%2F6800%20RPM-orange)](#segurança)

Firmware ATmega2560, mapas Stage A/B e plugin nativo do TunerStudio (`M52 Co-Pilot`) para um **BMW E36 328i (1996) M52B28 aspirado com 6 ITBs de E46 M3**, etanol (E100), com catalisador, em **Pazi88 Speeduino MS41 rev 1.3 (Wasted COP 6+3)**.

![M52 Co-Pilot em modo treino com o carro virtual](docs/img/co_pilot.png)
*Captura do M52 Co-Pilot `v2.4.1` em modo treino com o carro virtual.*

---

## Baixar

**[Baixar a última versão](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest)** — recomendado: **[`M52-Kit.zip`](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/M52-Kit.zip)** (tudo organizado em pastas, ferramentas do Mac e guias).

### Qual arquivo eu preciso?

| Arquivo | Download direto | Quando usar |
| :--- | :--- | :--- |
| **`M52-Kit.zip`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/M52-Kit.zip) | **Recomendado.** Pacote completo com `LEIA-ME.txt`, plugin, `.ini`, mapas, firmware, dashboard, scripts do Mac e guias. |
| **`M52-CoPilot.jar`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/M52-CoPilot.jar) | Atualizar apenas o plugin no TunerStudio (`v2.4.1`). |
| **`speeduino_m52_adv.ini`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/speeduino_m52_adv.ini) | Definição do projeto no TunerStudio (inclui menu `M52 Acerto` e preset `ODG Dakar`). |
| **`M52_StageB_ITB_Blended.msq`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/M52_StageB_ITB_Blended.msq) | Mapa principal ITB Blended (`Stage B v3.1`, `reqFuel = 13.4 ms`). |
| **`M52_StageA_ReadyToRun.msq`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/M52_StageA_ReadyToRun.msq) | Mapa fallback apenas MAP (`Stage A v3.0`, `reqFuel = 13.4 ms`). |
| **`M52_Eco.dash`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/M52_Eco.dash) | Dashboard digital leve opcional para reduzir CPU no MacBook Air. *(Ainda não aberto no TunerStudio.)* |
| **`speeduino_m52_202501.7_pazi88.hex`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/speeduino_m52_202501.7_pazi88.hex) | Firmware `M52v3.1-LTPS-AVR`. **Só regrave se a barra de título do TunerStudio NÃO mostrar `M52v3.1-LTPS-AVR`.** |
| **`SHA256SUMS.txt`** | [Baixar](https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest/download/SHA256SUMS.txt) | Conferência de integridade dos arquivos baixados. |

---

## Instalar em 4 passos

1. **Backup e firmware (se necessário):** salve seu projeto/mapa atual. Grave `speeduino_m52_202501.7_pazi88.hex` via SpeedyLoader **somente** se o TunerStudio não mostrar `M52v3.1-LTPS-AVR` na barra de título.
2. **Definição `.ini`:** no TunerStudio, vá em **Project → Project Properties → ECU Definition → Other** e aponte para `speeduino_m52_adv.ini`.
3. **Plugin:** vá em **Tools → TunerStudio Plugins → Add or Update a Plugin**, escolha `M52-CoPilot.jar`, reinicie o TunerStudio e abra **Tools → M52 Co-Pilot**.
4. **Mapa:** com o **motor parado**, carregue `M52_StageB_ITB_Blended.msq` (ou `M52_StageA_ReadyToRun.msq`), clique em **Burn**, desligue a chave por `5–10 s`, religue e confirme **`Required Fuel = 13.4 ms`** e **`m52FwTarget = M52v3.1-LTPS-AVR`**.

---

## O que foi testado vs. NÃO testado

| Escopo | Status | Observação |
| :--- | :--- | :--- |
| **Plugin `M52-CoPilot.jar` `v2.4.1`** | Testado (offline) | Limites `±8%` por base, `<= 3%/2 s`, proteção de carga alta, pausa `103 °C` / `STOP 106 °C`, **Burn estritamente manual**, kill-switch `ESPAÇO`, backup `ve_good_<fp>.bin`, testes Java e validação contra `TunerStudioPluginAPI.jar`. |
| **Firmware & ABI** | Testado (offline) | Flash `216.426 / 253.952 B` (`85,2%`), SRAM `7.457 / 8.192 B` (`735 B` livres), Hard Gates e simulação `simavr` ATmega2560 + testes C++ UBSan e replay SIL. |
| **Integridade de mapas e kit** | Testado (CI) | `SHA-256` em `dist/RELEASE_SHA256.txt`, validação `stage_a`/`stage_b` e testes unitários em Linux e macOS. |
| **TunerStudio 3.3.01 real, MacBook Air e carro** | **NÃO testado** | Obrigatório fazer o teste parado em marcha lenta (conferência da tabela, pequeno ajuste e `Desfazer`) antes de sair para a rua. |
| **`M52_Eco.dash`** | **NÃO testado** | Ainda não foi aberto dentro do TunerStudio. |
| **Detonação e partida `< 28 °C`** | **NÃO testado** | O plugin nunca altera ignição e não lê sensor de detonação. |

---

## Segurança

> - **Carregar mapa:** sempre com o **motor parado**. Clique em **Burn**, faça **power-cycle (chave OFF `5–10 s` → ON)** e confirme **`Required Fuel = 13.4 ms`** e **`m52FwTarget = M52v3.1-LTPS-AVR`** antes da partida.
> - **Catalisador e corte:** `engineProtectType = "Fuel Only"`, `hardCutType = "Full"`, Soft **`6650 RPM`**, Hard **`6800 RPM`** (histerese `120 RPM`). Mantenha Auto-Burn desativado e **`X-Tau` desligado**.
> - **Injetores (`Bosch 0 280 156 052 @ 5 bar`, E100, `dutyLim = 85%`):** seguro até `6.800 RPM` em SP quente (`92 kPa, 28 °C`) e Campos (`83 kPa`). Em **SP frio (`<= 15 °C`)**, não passe de **`5.900 RPM`** em WOT (`afrProtect` pode atuar em `6.400–6.800 RPM`). **Ao nível do mar / praia (`~101,3 kPa`)**, limite WOT a **`<= 5.500 RPM` (`25 °C`)** ou **`<= 5.200–5.300 RPM` (`15 °C`)**: reduza as **4 primeiras células de `coolantProtRPM` (`0–98 °C`)** e **`SoftRevLim`** (`HardRevLim` é ignorado em `Coolant based`). **Nunca** suba `dutyLim > 85%` e evite WOT nos primeiros **`40 s`** após a partida (`ego_sdelay = 40 s`).
> - **Flex Fuel (`flexEnabled = Off`):** `flexAdvAdj` está zerado (`0°`) e `fuelTempTable` neutralizada (`100%`, bins `[0..100 °C]`). Ao ativar no futuro, volte `reqFuel` de `13.4` para `8.5 ms` (mantendo a VE) e **multiplique `taeRates` por `1,57`**.

---

## Guias

Veja o índice completo em **[`docs/README.md`](docs/README.md)**. Destaques:

- [`docs/mapas/README.md`](docs/mapas/README.md) — guia visual de cada mapa (VE, Lambda, ignição, VANOS, acelerador, transientes, lenta, EGO e proteções) e o porquê de cada região.
- [`docs/GUIA_SIMPLES_FLASH_E_ACERTO.md`](docs/GUIA_SIMPLES_FLASH_E_ACERTO.md) — gravação, primeira partida e protocolo de emergência.
- [`docs/CO_PILOT.md`](docs/CO_PILOT.md) — uso completo do M52 Co-Pilot no TunerStudio.
- [`docs/DESEMPENHO_MAC.md`](docs/DESEMPENHO_MAC.md) — otimizações da `v2.4.1`, `M52_Eco.dash` e benchmark no Mac.
- [`docs/CONEXAO_BLUETOOTH.md`](docs/CONEXAO_BLUETOOTH.md) e [`tools/macos_bluetooth_bridge/`](tools/macos_bluetooth_bridge/) — **correção definitiva de Bluetooth no macOS (Sonoma/Intel/Apple Silicon)** para módulos HC-05/HC-06 (Speeduino Pazi88 MS41 e 3.0B STM32) via ponte nativa `IOBluetooth` → TCP `127.0.0.1:2000`.
- [`docs/CONEXAO_USB.md`](docs/CONEXAO_USB.md) — estabilidade USB, reset DTR e coletor de diagnóstico.
- [`docs/MAPA_DE_PROGRESSO.md`](docs/MAPA_DE_PROGRESSO.md) — status `0–5` por frente do acerto.
- [`docs/KOEO_ZERO_STIM_CHECKLIST.md`](docs/KOEO_ZERO_STIM_CHECKLIST.md) — checklist técnico de bring-up sem simulador.

---

## Estrutura do Repositório

```text
.
├── dist/                 # Artefatos verificados (.hex, .ini, Stage A/B .msq, RELEASE_SHA256.txt)
├── tunerstudio/          # M52-CoPilot.jar, código Java 8 (plugin/) e dashboards/M52_Eco.dash
├── tunes/                # Rollback do mapa Stage B, peças modulares e tabelas avulsas
├── tools/                # Ferramentas macOS (.command) e ponte nativa Bluetooth (macos_bluetooth_bridge/)
├── docs/                 # Guias, notas de versão (releases/), imagens e specs/
├── firmware/             # Módulo C++ M52 v3 (m52_advanced.{h,cpp})
├── speeduino-m52-adv/    # Código-fonte Speeduino 202501.7 M52 v3 (LICENSE GPL-2.0)
├── patches/              # Patch unificado reprodutível
├── scripts/              # Hard Gates, validadores MSQ e build_release_kit.py
├── tests/                # Testes unitários Python e C++
├── logs_and_tunes/       # Datalogs históricos e backups para replay
└── archive/              # Material aposentado
```

---

## Build e Validação

### Recompilar `M52-CoPilot.jar`
Requer JDK 17+ (gera bytecode Java 8) e o `TunerStudioPluginAPI.jar` da sua instalação do TunerStudio (proprietário da EFI Analytics, nunca versionado aqui):

```bash
./tunerstudio/plugin/build.sh /Applications/TunerStudio_MS.app/Contents/Java/lib/TunerStudioPluginAPI.jar
```

### Verificar integridade, testes e kit de release

```bash
shasum -a 256 -c dist/RELEASE_SHA256.txt
python3 -m unittest tests/test_eco_dash.py tests/test_virtual_dyno.py tests/test_serial_recovery.py tests/test_benchmark_mac.py tests/test_release_kit.py
python3 scripts/build_release_kit.py --root . --tag local --out build/kit
```

### Hard Gates de firmware e pré-voo

```bash
python3 scripts/gates/gate1_avr_memory.py
python3 scripts/gates/gate2_ini_struct_sync.py
python3 scripts/gates/gate3_sil_replay.py
python3 scripts/gates/gate4_simavr_cycles.py
python3 scripts/preflight_car_check.py --no-checklist
```

---

## Versionamento

Tags `v*` publicam automaticamente as GitHub Releases via GitHub Actions (`.github/workflows/release.yml`), gerando `M52-Kit.zip`, os arquivos avulsos e `SHA256SUMS.txt`. Tags anteriores permanecem no repositório como histórico.

## Licença

O firmware em `speeduino-m52-adv/` deriva do Speeduino e está licenciado sob **GPL-2.0** (veja [`speeduino-m52-adv/LICENSE`](speeduino-m52-adv/LICENSE)). Os demais arquivos (plugin, mapas, scripts e documentação) ainda não têm licença escolhida.
