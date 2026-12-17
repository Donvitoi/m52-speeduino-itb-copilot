# BMW E36 328i M52B28 ITB — Speeduino 202501.7 M52 v3 Firmware & Virtual Tuner Co-Pilot v5

Repositório completo e autocontido do projeto de engenharia de injeção eletrônica para **BMW E36 328i (1996) M52B28 aspirado com ITBs de E46 M3 (S54B32)** rodando em **Etanol** com **escape catalisado**, baseado em **Pazi88 Speeduino v0.4.3 for MS41 rev 1.3 (ATmega2560, Wasted COP 6+3)**.

> **Para continuidade em outro ambiente agêntico:** leia primeiro [`AGENT_CONTINUATION_HANDOFF.md`](AGENT_CONTINUATION_HANDOFF.md) e [`CHANGELOG_AND_ITERATIONS.md`](CHANGELOG_AND_ITERATIONS.md).

---

## 1. Especificação do Veículo e Hardware

| Item | Especificação Verificada |
| :--- | :--- |
| **Veículo / Motor** | 1996 BMW E36 328i — `M52B28` (bloco de ferro), aspirado |
| **Admissão** | ITBs de BMW E46 M3 (`S54B32`) com flauta comum de vácuo (MAP) |
| **Injetores / Combustível** | Bosch `0 280 156 052` @ 5 bar — **Etanol** (escala gasolina `14.7` lenta/cruzeiro, `12.5` WOT) |
| **Escapamento** | Coletor 6-em-1 **com catalisador** (corte de giro estritamente `Fuel Only`) |
| **ECU** | **Pazi88 Speeduino MS41 rev 1.3** + **Arduino Mega 2560** (`pinLayout = "BMW PnP"`, case 55) |
| **Ignição / Injeção** | `INJ_CHANNELS=6` (Semi-Sequential), `IGN_CHANNELS=3` com `pinCoil1..6` pareados (`Wasted COP` 6+3) |
| **Baro Dedicado** | `MPXH6115A6U` (U5, pino `A5`, `baroMin=10`, `baroMax=121`, leitura real em SP ~`92 kPa`) |
| **TPS** | Sensor BMW invertido (`tpsMin=240` fechado, `tpsMax=45` WOT), janela failsafe `[20..250]` |
| **Wideband** | Bosch LSU 4.2 + ODG Dakar (`0.2 V = 8.6 AFR`, `4.8 V = 17.3 AFR`), EGO PID com atraso por RPM |
| **Atuadores** | VANOS simples (`On/Off`) e válvula ICV controlados pela Speeduino |
| **Limites de Giro (Catalisador)** | `engineProtectType = "Fuel Only"`, Soft **`6650 RPM`** (`6600 + 50`), Hard **`6800 RPM`** (histerese **`120 RPM`**, libera em `<= 6680 RPM`) |

---

## 2. Estado Atual do Firmware Compilado (`dist/`)

- **Arquivo oficial pronto para gravar:** [`dist/speeduino_m52_202501.7_pazi88.hex`](dist/speeduino_m52_202501.7_pazi88.hex)
- **SHA-256:** `af979553733342a11fcd8e768bb34e115d4cab0994605c20f834406e2f1a2b27`
- **Definição TunerStudio (.ini):** [`dist/speeduino_m52_adv.ini`](dist/speeduino_m52_adv.ini) (`ochBlockSize = 134`)
- **Uso de Memória ATmega2560 (`-O2`, `-DM52_DISABLE_SERIAL3=1`):**
  - **Flash (Program):** `213.324 bytes` (**`81.4%`** de 256 KB)
  - **SRAM Estática (Data):** `7.490 bytes` (**`91.4%`** de 8.192 B → **`~702 B` livres** para stack/heap, superior aos `525 B` medidos ao vivo na `2025.01.6` stock do carro)
- **6 Hooks Integrados na Base Speeduino `202501.7`:**
  1. `setup()` (`speeduino.ino`): `m52AdvInit()` + macro `M52_CFG` na Page 15 (offsets `106..199`, 94 bytes).
  2. `readTPS()` (`sensors.cpp`): `m52ProcessTPS()` — Failsafe ADC `[20..250]` + Curva Non-Linear TPS (8 pts).
  3. `fuelLoad` / `ignLoad` / `vvtLoad` (`speeduino.ino`): `m52CalcITBLoad()` — Blending SD ↔ Alpha-N normalizado por Baro, com Bit 6 (Opção B) para estender ITB Load a Ignição e VANOS.
  4. `correctionIATDensity()` (`corrections.cpp`): `m52CalcChargeTemp()` — Charge Temp Blending (IAT/CLT vs RPM/Carga) contra *heat-soak*.
  5. `speeduino.ino` & `corrections.cpp`: `m52ApplyXTau()` (modelo de filme de parede X-Tau 32-bit para etanol com decaimento limpo em DFCO) e `m52EgoStepAllowed()` (EGO Transport Delay variável por RPM).
  6. `corrections.cpp` / `engineProtection.cpp`: `m52GetEffectiveSoftRevLim()` (`6650 RPM`) e `m52EvalHardRevCut()` (`6800 RPM` com histerese de `120 RPM`, `BIT_STATUS2_HRDLIM` garantido).
  - **4 Canais de Telemetria Adicionados (`liveData` bytes `130..133`):** `m52ItbLoad`, `m52ChargeTemp`, `m52XTauCorrPct`, `m52StatusFlags`.

---

## 3. Estrutura do Repositório

```text
.
├── README.md                          # Este guia geral
├── AGENT_CONTINUATION_HANDOFF.md      # Handoff técnico para outro ambiente agêntico
├── CHANGELOG_AND_ITERATIONS.md        # Histórico completo de todas as fases e iterações
├── ANTIGRAVITY_HANDOFF.md             # Especificação original v3 do kit
├── firmware/                          # Módulo C++ isolado M52 v3 (m52_advanced.h/.cpp)
├── speeduino-m52-adv/                 # Código-fonte completo do firmware Speeduino 202501.7 M52 v3
├── patches/                           # Patch unificado speeduino_202501.7_m52_v3.patch
├── dist/                              # Artefatos finais (.hex único validado, .ini, Stage A/B .msq, preset VEAL)
├── copilot/                           # M52 Virtual Tuner Co-Pilot v5 (FastAPI + WebSocket + CRC32 + UI única)
│   ├── m52_copilot_engine.py          # Motor de telemetria, Super-AutoTune VE ±8%, tutorial 6 fases, voz PT-BR
│   ├── m52_multitable_optimizer.py    # Otimizador adaptativo de 7 tabelas (Ign, VANOS + 5 curvas Page 15) + ABI 94B
│   ├── speeduino_protocol.py          # Driver CRC32 202501.7, serial anti-reset (HUPCL OFF), simulador offline
│   ├── serial_tcp_proxy.py            # Modo 1: Proxy Serial-TCP transparente (127.0.0.1:2000)
│   ├── web_app.py                     # API REST/WebSocket, Auto-Apply RAM ao vivo, edições inline, Burn manual
│   └── static/index.html              # Painel único escuro com todas as 8 tabelas + flags editáveis em tempo real
├── colab/                             # Ponte Zero Trust Tailscale + Colab GPU Worker (MCP/CLI, sem segredos)
├── scripts/                           # Scripts de patch do fork, patch de .msq, git helper Zero Trust (dulwich)
├── tests/                             # Testes C++ (firmware) e suíte Python completa (9 suítes, incluindo 72k samples)
├── tunes/                             # Partial tune M52_StageA_All_Settings.msqpart
├── tunerstudio/                       # Snippet INI + preset VEAL (veal_m52_preset.json)
├── docs/                              # Guias de instalação, acerto e uso do VEAL/Co-Pilot
├── logs_and_tunes/                    # Logs reais (.mlg), restorePoints (.msq), CurrentTune e logs do Co-Pilot
└── start_copilot.command              # Launcher macOS 1-clique (com caffeinate anti-sleep)
```

---

## 4. Como Compilar, Testar e Executar

### Ambiente Python (macOS / Linux)
```bash
python3 -m venv .venv
.venv/bin/pip install pyserial fastapi uvicorn httpx mcp platformio dulwich
```

### Testes Automatizados do Co-Pilot v5 (9 suítes)
```bash
.venv/bin/python copilot/m52_copilot_engine.py --demo > /dev/null
.venv/bin/python tests/test_copilot_suite.py
```

### Testes Unitários C++ do Módulo M52 v3
```bash
g++ -std=c++11 -Wall -Wextra -Werror firmware/m52_advanced.cpp tests/test_m52_advanced.cpp -o /tmp/test_m52 && /tmp/test_m52
```

### Compilar o Firmware ATmega2560 (PlatformIO)
```bash
cd speeduino-m52-adv && ../.venv/bin/pio run -e m52_pazi88_mega2560
```

### Abrir o M52 Virtual Tuner Co-Pilot v5
```bash
./start_copilot.command
# ou diretamente:
.venv/bin/uvicorn copilot.web_app:app --host 127.0.0.1 --port 8080
# Interface web: http://127.0.0.1:8080
```

---

## 5. Segurança & Zero Trust

- `.env.colab`, chaves privadas (`*.pem`, `*.key`), tokens (`*.token`, `ghp_*`, `tskey-auth-*`) e `.tailscale_state/` são estritamente ignorados em `.gitignore` e bloqueados pelo scanner Zero Trust de [`scripts/git_stage_commit.py`](scripts/git_stage_commit.py).
- **EEPROM Burn é estritamente manual (`auto_burn = False`):** nenhuma operação do Co-Pilot (incluindo `Auto-Apply RAM ao Vivo`) grava na EEPROM sem confirmação explícita do usuário e verificação de `freeRAM >= 250 B`.
- **Gating automático de firmware:** se a ECU ainda estiver rodando `Speeduino 2025.01.6`, a escrita da `Page 15` é bloqueada automaticamente (`HTTP 409`) enquanto `VE (Page 2)`, `Ignição (Page 3)` e `VANOS (Page 7)` seguem operacionais.
