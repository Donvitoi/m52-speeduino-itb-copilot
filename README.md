# BMW E36 328i M52B28 ITB — Speeduino 202501.7 M52 v3 Firmware & Virtual Tuner Co-Pilot v6.2

Repositório completo, auditado e autocontido de engenharia de injeção eletrônica para **BMW E36 328i (1996) M52B28 aspirado com ITBs de E46 M3 (S54B32)** rodando em **Etanol** com **escape catalisado**, baseado em **Pazi88 Speeduino v0.4.3 for MS41 rev 1.3 (ATmega2560, Wasted COP 6+3)**.

## M52 Co-Pilot | Roteiro de acerto sem navegador

**Para experimentar sem o carro:** abra o iniciador abaixo e selecione **Treinar as 6 fases**. O roteiro acompanha a base MAP, os cruzamentos de pressão, a transição ITB, a cobertura da VE, a estabilidade do EGO e a análise de X-Tau, DFCO, ignição e VANOS. Clique nas verificações para ver a evidência e o caminho do TunerStudio. Cada fase espera uma confirmação. Voz local opcional, inicialmente desligada.

**Para acompanhar o ensaio:** abra um MSQ e use **Próximo MLG**. O roteiro trabalha sobre o arquivo gravado pelo TunerStudio, com atraso de gravação, não na porta da ECU. Não é um limitador de segurança nem um Auto-Apply. Não tente cumprir missões ou operar a tela dirigindo. [Primeiros passos e critérios](docs/VE_STUDIO.md).

**Para analisar gravações existentes:** arraste juntos o mapa MSQ e os logs. O **Plano de acerto** abre automaticamente com a próxima ação: revisar uma cópia, adicionar medições do mesmo mapa ou investigar os bloqueios. **Salvar plano TXT** também funciona quando a análise não gera alterações. O painel web antigo não é necessário. Antes de iniciar o datalog, use **Próximo MLG** e escolha a pasta de gravação. Para um log já aberto, escolha **Ao vivo por log**. A VE virtual existe apenas no notebook, sem acesso à ECU.

**[Guia de uso e limites](docs/VE_STUDIO.md)** · [Windows](start_ve_studio.bat) · [macOS/Linux](start_ve_studio.command) · [Dependência Qt](requirements-studio.txt)

**Resolução e degraus:** compare o tempo em RPM × MAP físico com o tempo em RPM × carga da VE. Investigue erros entre os pontos e confira os dois lados de picos e vales protegidos. A análise não desloca os eixos.

O TunerStudio mantém a conexão USB. A nova janela lê um log em gravação ou vários logs do mesmo mapa, estima correções de VE e mostra a evidência em cada região. Revise com o carro parado. A exportação cria apenas uma cópia do MSQ para comparação offline e validação em bancada. Não abre a serial, não faz Burn e não requer atualizar o firmware. O cockpit web v6.2 continua disponível separadamente; não rode outros afinadores na mesma coleta.

> ### 🚀 Vai consultar a documentação da ECU em outro PC/Mac?
> **Comece direto pelo guia simplificado (sem jargões e passo a passo):**  
> 👉 **[`docs/GUIA_SIMPLES_FLASH_E_ACERTO.md`](docs/GUIA_SIMPLES_FLASH_E_ACERTO.md)**
>
> - **Checklist técnico completo KOEO (referência de bancada/oficina):** [`docs/KOEO_ZERO_STIM_CHECKLIST.md`](docs/KOEO_ZERO_STIM_CHECKLIST.md)
> - **Continuidade em ambiente agêntico:** [`AGENT_CONTINUATION_HANDOFF.md`](AGENT_CONTINUATION_HANDOFF.md) e [`CHANGELOG_AND_ITERATIONS.md`](CHANGELOG_AND_ITERATIONS.md)

---

## 1. Arquivos Prontos para Download (`dist/`)

Todos os artefatos abaixo foram verificados nos **4 Hard Gates** (compilação AVR `-O2`, ABI `Page 15`/INI/MSQ, C++ UBSan + suítes Co-Pilot/Chaos + replay SIL em 5 `.mlg` reais, e simulação em silício ATmega2560 `simavr`):

| Artefato | Caminho | Detalhe / Verificação |
| :--- | :--- | :--- |
| **Firmware `.hex` único** | [`dist/speeduino_m52_202501.7_pazi88.hex`](dist/speeduino_m52_202501.7_pazi88.hex) | `SHA-256: d3cfbf5e325915aeb7cc084829d61171540a64648f1e932fb2b7640111551ba1` |
| **Definição TunerStudio** | [`dist/speeduino_m52_adv.ini`](dist/speeduino_m52_adv.ini) | `signature = "speeduino 202501"`, `ochBlockSize = 134`, 4 canais M52 (`130..133`) |
| **Mapa Inicial (Stage A)** | [`dist/M52_StageA_ReadyToRun.msq`](dist/M52_StageA_ReadyToRun.msq) | Mapa endurecido para 1ª partida segura (sem picos VE, `dfcoMinCLT=55°C`, `Fuel Only`) |
| **Mapa ITB (Stage B)** | [`dist/M52_StageB_ITB_Blended.msq`](dist/M52_StageB_ITB_Blended.msq) | Ativa `ITB Load Blended` + `Non-Linear TPS` (carregar somente após validar Stage A) |
| **Manifesto SHA-256** | [`dist/RELEASE_SHA256.txt`](dist/RELEASE_SHA256.txt) | Hashes canônicos dos 7 artefatos de release |

- **Uso de Memória ATmega2560 (`-O2`, `-DM52_DISABLE_SERIAL3=1`):**
  - **Flash (Program):** `215.078 / 253.952 B` (**`84,7%`**)
  - **SRAM Estática (Data):** `7.492 / 8.192 B` (**`91,5%`** → **`700 B` livres**; teto de política `<= 7.520 B`, `m52State = 22 B`, pilha `M52_STACK = 95 B` medida em `simavr`)

---

## 2. Como Rodar o Co-Pilot v6.2 em Qualquer PC / Mac / Linux

Requisito único: **Python 3.10+** instalado.

### Windows
1. Baixe o repositório (**`<> Code` → `Download ZIP`** e extraia, ou `git clone`).
2. Dê **duplo clique em [`start_copilot.bat`](start_copilot.bat)**.
   - Na 1ª execução ele cria `.venv`, instala [`requirements.txt`](requirements.txt) e abre **`http://127.0.0.1:8080`** automaticamente.

### macOS e Linux
```bash
git clone https://github.com/Donvitoi/m52-speeduino-itb-copilot.git
cd m52-speeduino-itb-copilot
./start_copilot.command
```
*(No macOS também funciona dando duplo clique em `start_copilot.command` — usa `caffeinate` para evitar hibernação durante o acerto.)*

### Destaques do Co-Pilot v6.2
- **Início seguro em Modo Monitor (`Auto-Tuner OFF`):** conectar na ECU nunca altera mapas automaticamente até você ligar o Auto-Tuner e selecionar o escopo de tabelas.
- **Metodologia profissional HP Academy (7 etapas sequenciais):** KOEO → Aquecimento WUE → Marcha Lenta Malha Aberta → Mapa VE & ITB Switchpoint (Malha Aberta) → Malha Fechada Wideband (PID EGO + Delay) → Transientes X-Tau & DFCO → VANOS, Ignição & WOT → Auditoria Global & Burn Manual.
- **Cobertura Total da Região + Auditor de Coerência + Confirmação Manual:** exige cobertura real da ROI (75%–100%), audita suavidade 2D, monotonicidade, WOT `<= 28°` e janela do VANOS, e só avança para a próxima etapa após sua confirmação.
- **HMI Automotivo 60 fps Offline (4 temas: `GT7`, `Forza`, `F1 Wall`, `Touge`):** seletor de visão, áudio padrão calmo em `Tons Suaves` (voz `Rádio` opcional), simuladores `sim://m52-guided` e `sim://m52-guided-fast` para testar tudo em casa.
- **Burn EEPROM estritamente manual (`auto_burn = False`):** sempre exige confirmação explícita e `freeRAM >= 250 B`.

---

## 3. Especificação do Veículo e Hardware

| Item | Especificação Verificada |
| :--- | :--- |
| **Veículo / Motor** | 1996 BMW E36 328i — `M52B28` (bloco de ferro), aspirado |
| **Admissão** | ITBs de BMW E46 M3 (`S54B32`) com flauta comum de vácuo (MAP) |
| **Injetores / Combustível** | Bosch `0 280 156 052` @ 5 bar — **Etanol** (escala gasolina `14.7` lenta/cruzeiro, `12.5` WOT) |
| **Escapamento** | Coletor 6-em-1 **com catalisador** (corte de giro estritamente `Fuel Only`) |
| **ECU** | **Pazi88 Speeduino MS41 rev 1.3** + **Arduino Mega 2560** (`pinLayout = "BMW PnP"`, case 55) |
| **Ignição / Injeção** | `INJ_CHANNELS=6` (Semi-Sequential), `IGN_CHANNELS=3` com `pinCoil1..6` pareados (`Wasted COP` 6+3) |
| **Baro Dedicado** | `MPXH6115A6U` (U5, pino `A5`, `baroMin=10`, `baroMax=121`, leitura real em SP ~`91–92 kPa`) |
| **TPS** | Sensor BMW invertido (`tpsMin=240` fechado, `tpsMax=45` WOT), validação bruta + failsafe `[20..250]` |
| **Wideband** | Bosch LSU 4.2 + ODG Dakar (`0.2 V = 8.6 AFR`, `4.8 V = 17.3 AFR`), EGO PID com atraso por RPM |
| **Atuadores** | VANOS simples (`On/Off`, janela `1500–4800 RPM`) e válvula ICV controlados pela Speeduino |
| **Limites de Giro (Catalisador)** | `engineProtectType = "Fuel Only"`, Soft **`6650 RPM`** (`6600 + 50`), Hard **`6800 RPM`** (histerese **`120 RPM`**, libera em `<= 6680 RPM`) |

---

## 4. Estrutura do Repositório

```text
.
├── README.md                          # Visão geral e links rápidos
├── requirements.txt                   # Dependências mínimas do Co-Pilot v6.2 (PC / Mac / Linux)
├── start_copilot.bat                  # Launcher 1-clique Windows (instala .venv automático)
├── start_copilot.command              # Launcher 1-clique macOS / Linux (instala .venv automático)
├── docs/
│   ├── GUIA_SIMPLES_FLASH_E_ACERTO.md # Guia simplificado passo a passo (comece por aqui)
│   ├── KOEO_ZERO_STIM_CHECKLIST.md    # Checklist técnico completo de 7 fases (sem simulador)
│   ├── GUIA_INSTALACAO_E_ACERTO_M52.md
│   └── GUIA_VEAL_AUTOTUNE_E_COPILOTO.md
├── dist/                              # Artefatos finais auditados (.hex, .ini, Stage A/B .msq, SHA-256)
├── firmware/                          # Módulo C++ isolado M52 v3 (m52_advanced.h/.cpp)
├── speeduino-m52-adv/                 # Código-fonte completo do firmware Speeduino 202501.7 M52 v3
├── patches/                           # Patch unificado speeduino_202501.7_m52_v3.patch (14 arquivos)
├── copilot/                           # M52 Virtual Tuner Co-Pilot v6.2 (FastAPI, HMI 60fps, AI Brain, Áudio)
├── scripts/                           # Hard Gates (gate1..4), preflight_car_check.py, patchers e Zero Trust
├── tests/                             # Testes C++ UBSan, suítes Co-Pilot (C1/C2/C4/V6.2) e Chaos (C3)
├── tunes/                             # Partial tune M52_StageA_All_Settings.msqpart
├── tunerstudio/                       # Snippet INI + preset VEAL (veal_m52_preset.json)
└── logs_and_tunes/                    # Datalogs reais (.mlg) e backups de tunes (.msq)
```

---

## 5. Validação de Engenharia (4 Hard Gates + Pré-Voo)

Para desenvolvedores que quiserem recompilar ou auditar toda a pilha localmente:

```bash
python3 scripts/gates/gate1_avr_memory.py
python3 scripts/gates/gate2_ini_struct_sync.py
python3 scripts/gates/gate3_sil_replay.py
python3 scripts/gates/gate4_simavr_cycles.py
python3 scripts/preflight_car_check.py
```

---

## 6. Segurança & Zero Trust

- `.env.colab`, chaves privadas (`*.pem`, `*.key`), tokens (`*.token`, `ghp_*`, `tskey-auth-*`) e `.tailscale_state/` são estritamente ignorados em `.gitignore` e bloqueados pelos scanners Zero Trust em [`scripts/git_stage_commit.py`](scripts/git_stage_commit.py) e [`scripts/preflight_car_check.py`](scripts/preflight_car_check.py).
- **EEPROM Burn estritamente manual (`auto_burn = False`):** nenhuma operação do Co-Pilot grava EEPROM sem confirmação explícita do usuário e verificação de `freeRAM >= 250 B`.
- **Gating automático de firmware (`Page 15`):** se a ECU ainda estiver rodando `Speeduino 2025.01.6`, a escrita da `Page 15` é bloqueada automaticamente (`HTTP 409`).
