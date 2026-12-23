# BMW E36 328i M52B28 ITB — firmware Speeduino 202501.7 M52 v3 e M52 Co-Pilot

Firmware, mapas e programa de acerto para um **BMW E36 328i (1996), M52B28 aspirado com ITBs de E46 M3**, em **etanol**, com **catalisador**, na placa **Pazi88 Speeduino MS41 rev 1.3 (ATmega2560, Wasted COP 6+3)**.

## M52 Co-Pilot: acerto ao vivo dentro do TunerStudio

Um plugin só. Ele mede a VE enquanto o carro anda, corrige a tabela na RAM em passos pequenos, mostra no mapa o que falta e guia pelas seis fases do acerto. Também lê logs já gravados e tem um treino com carro virtual.

1. Baixe [`tunerstudio/M52-CoPilot.jar`](tunerstudio/M52-CoPilot.jar).
2. No TunerStudio: **Tools → TunerStudio Plugins → Add or Update a Plugin**.
3. Reinicie o TunerStudio e abra **Tools → M52 Co-Pilot**.

**[Como instalar, usar e o que ele não faz](docs/CO_PILOT.md)**. Testado com ECU simulada e com logs reais; ainda não foi usado no carro.

Ele substitui o painel web e o VE Studio, que foram retirados: a revisão de 22/12/2026 mostrou que o painel gravava a linha errada da VE e que o VE Studio recusava todos os logs reais.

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
| **Mapa Inicial (Stage A)** | [`dist/M52_StageA_ReadyToRun.msq`](dist/M52_StageA_ReadyToRun.msq) | VE v2 medida nos logs de 21–22/12/2026, sem o vale pobre em 60–66 kPa. Para Baro de 91 a 95 kPa: mais alto que isso, sem pé no fundo; ao nível do mar fica cerca de 9% pobre |
| **Mapa ITB (Stage B)** | [`dist/M52_StageB_ITB_Blended.msq`](dist/M52_StageB_ITB_Blended.msq) | Conversão do Stage A com a virada medida e na unidade certa. **Não use o Stage B anterior a 22/12/2026**: ele enriquecia 40–80% em pedal leve |
| **Manifesto SHA-256** | [`dist/RELEASE_SHA256.txt`](dist/RELEASE_SHA256.txt) | Hashes canônicos dos 7 artefatos de release |

- **Uso de Memória ATmega2560 (`-O2`, `-DM52_DISABLE_SERIAL3=1`):**
  - **Flash (Program):** `215.078 / 253.952 B` (**`84,7%`**)
  - **SRAM Estática (Data):** `7.492 / 8.192 B` (**`91,5%`** → **`700 B` livres**; teto de política `<= 7.520 B`, `m52State = 22 B`, pilha `M52_STACK = 95 B` medida em `simavr`)

---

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
| **Atuadores** | VANOS simples (`On/Off`, pela tabela: de 1000 a cerca de 4000 RPM a partir de 70 kPa) e válvula ICV controlados pela Speeduino |
| **Limites de Giro (Catalisador)** | `engineProtectType = "Fuel Only"`, Soft **`6650 RPM`** (`6600 + 50`), Hard **`6800 RPM`** (histerese **`120 RPM`**, libera em `<= 6680 RPM`) |

---

## 4. Estrutura do Repositório

```text
.
├── README.md                          # Visão geral e links rápidos
├── requirements.txt                   # Dependências dos testes em Python
├── docs/
│   ├── CO_PILOT.md                    # Como instalar e usar o Co-Pilot no TunerStudio
│   ├── GUIA_SIMPLES_FLASH_E_ACERTO.md # Gravar a ECU e dar a primeira partida
│   ├── KOEO_ZERO_STIM_CHECKLIST.md    # Checklist técnico completo de 7 fases (sem simulador)
│   ├── GUIA_INSTALACAO_E_ACERTO_M52.md
│   └── GUIA_VEAL_AUTOTUNE_E_COPILOTO.md
├── dist/                              # Artefatos finais auditados (.hex, .ini, Stage A/B .msq, SHA-256)
├── firmware/                          # Módulo C++ isolado M52 v3 (m52_advanced.h/.cpp)
├── speeduino-m52-adv/                 # Código-fonte completo do firmware Speeduino 202501.7 M52 v3
├── patches/                           # Patch unificado speeduino_202501.7_m52_v3.patch (14 arquivos)
├── copilot/                           # Painel web aposentado: só simulador e testes de protocolo, não abre a porta da ECU
├── scripts/                           # Hard Gates (gate1..4), preflight_car_check.py, patchers e Zero Trust
├── tests/                             # Testes C++ UBSan, suítes Co-Pilot (C1/C2/C4/V6.2) e Chaos (C3)
├── tunes/                             # Partial tune M52_StageA_All_Settings.msqpart
├── tunerstudio/                       # M52-CoPilot.jar, código do plugin (plugin/), snippet INI e preset VEAL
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
- **Burn só pelo dono, no TunerStudio:** o Co-Pilot escreve apenas na RAM e nunca envia Burn.
- **Gating automático de firmware (`Page 15`):** se a ECU ainda estiver rodando `Speeduino 2025.01.6`, a escrita da `Page 15` é bloqueada automaticamente (`HTTP 409`).
