# AGENT CONTINUATION HANDOFF — M52B28 ITB Speeduino 202501.7 M52 v3 + Co-Pilot v5

Este documento foi escrito especificamente para que **qualquer outro ambiente agêntico** (Claude Code, Codex, Cursor, Antigravity, etc.) possa assumir este repositório imediatamente com **100% de contexto técnico**, sem repetir trabalho já feito e sem violar nenhuma trava de segurança do motor.

---

## 1. Snapshot do Estado Atual (2026-12-16)

### O que JÁ está pronto, compilado e testado
- **Firmware `Speeduino 202501.7 M52 v3`** completo em [`speeduino-m52-adv/`](speeduino-m52-adv/) e binário auditado único em [`dist/speeduino_m52_202501.7_pazi88.hex`](dist/speeduino_m52_202501.7_pazi88.hex) (`SHA-256: af979553733342a11fcd8e768bb34e115d4cab0994605c20f834406e2f1a2b27`).
  - Flash: `213.324 B` (`81.4%`) | Data SRAM: `7.490 B` (`91.4%`, ~`702 B` livres) — ATmega2560 com `-O2` e `-DM52_DISABLE_SERIAL3=1`.
  - Testes C++ do módulo (`firmware/m52_advanced.cpp` + `tests/test_m52_advanced.cpp`) passando com `-Wall -Wextra -Werror`.
- **M52 Virtual Tuner Co-Pilot v5.1** completo em [`copilot/`](copilot/) com painel único ao vivo (`127.0.0.1:8080`), edição inline de todas as 8 tabelas + 8 flags + 9 escalares, `Auto-Apply RAM ao Vivo` (sem efeito elástico e sem runaway), feed em tempo real, Undo multi-página, Burn estritamente manual e banner de verificação de firmware (`#fw-alert-banner`).
  - Todas as **9 suítes** em [`tests/test_copilot_suite.py`](tests/test_copilot_suite.py) passando (`exit 0`).
- **Logs reais de rua e tunes arquivados** em [`logs_and_tunes/`](logs_and_tunes/) (incluindo os 4 `.mlg` de 14/12/2026, o `.mlg` baseline de 13/12/2026, todos os `restorePoints/*.msq`, o `CurrentTune.msq` mais recente e os logs da sessão de rua do Co-Pilot).

### ⚠️ O que AINDA falta fazer fisicamente no carro (Ponto Exato de Continuidade!)
1. **A ECU física do carro ainda está rodando `Speeduino 2025.01.6`!**
   - O usuário ainda não gravou o `.hex` `dist/speeduino_m52_202501.7_pazi88.hex` na placa Pazi88.
   - Assim que gravar (via SpeedyLoader ou TunerStudio MS, motor desligado, bobinas/bomba protegidas) e recarregar o `CurrentTune.msq`, o firmware passará a reportar `Speeduino 2025.01.7`, os 4 canais M52 (`130..133`) ganharão vida e o Co-Pilot destravará automaticamente a gravação em RAM das **5 tabelas da Page 15**.
2. **Revisar arrefecimento do motor antes de novas puxadas:**
   - Nos logs reais de 14/12/2026 (`logs_and_tunes/M52-202501-7-M52v3/DataLogs/2026-12-14_21.32.12.mlg`), `CLT` ficou `>= 100 °C` em **77,6%** do log (pico `107 °C` no TunerStudio e `108 °C` no Co-Pilot; `IAT` chegou a `66 °C`).
   - Em `CurrentTune.msq`, `fanEnable = "Off"`. Confirmar com o usuário se a ventoinha é controlada pela Speeduino ou mecânica/viscosa.
3. **Ajustes recomendados no `CurrentTune.msq` logo após gravar `202501.7`:**
   - Ajustar `dfcoMinCLT` de `30 °C` para **`55 °C`**.
   - Atualizar `itbSwitchTps` de `[4, 6, 9, 14, 20, 27]` para os switchpoints reais medidos no carro em 14/12/2026 (`[8.0, 10.0, 13.0, 16.5, 20.0, 27.0]%`) — ou deixar o Co-Pilot v5.1 aplicá-los automaticamente em RAM após o flash.
   - Avaliar limpeza dos picos de VE criados pelo VEAL rodando em Speed Density puro (`94 kPa @ 1100 RPM = 222`, `88 kPa @ 1100 RPM = 226`) antes ou durante o primeiro passe com ITB Load ativo de verdade.
   - Manter `m52XTauEnable = Disabled` e `m52ItbIgnVvtEnable = Disabled` até estabilizar o mapa VE em ITB Load; depois ativar X-Tau (calibrando com Fase 6 do Co-Pilot) e avaliar ativação do Bit 6 (`m52ItbIgnVvtEnable`).

---

## 2. Parâmetros Reais Medidos no Carro (14/12/2026)

| Parâmetro | Valor Real Medido | Fonte |
| :--- | :--- | :--- |
| **Baro local (SP)** | `91–92 kPa` (`useExtBaro = Yes`, `baroPin = A5`) | `2026-12-14_21.32.12.mlg` & Co-Pilot |
| **TPS invertido** | `tpsMin = 240` (0%), `tpsMax = 45` (100%) | `CurrentTune.msq` & `tps_adc` ao vivo |
| **ITB Switchpoints reais (~90% Baro)** | `800 RPM → 8.2%`, `1500 → 12.2%`, `2500 → 13.6%`, `4000 → 18.3%` | `2026-12-14_copilot_street_session_status_snapshot.json` |
| **Charge Temp (heat-soak IAT → 66 °C)** | Co-Pilot propôs: `Low@800: 40→42%`, `Low@1400: 32→35%`, `Low@2200: 24→30%` | `2026-12-14_copilot_street_session_status_snapshot.json` |
| **X-Tau (159 transientes)** | Co-Pilot propôs: `X@90°C: 20→18%`, `Tau@90°C: 180→210ms` | `2026-12-14_copilot_street_session_status_snapshot.json` |
| **EGO Delay (616 amostras)** | Malha EGO estável sem *hunting* (`egoLimit=10%`, `egoRPM=1000`) | `2026-12-14_copilot_street_session_status_snapshot.json` |
| **Knock sensor** | `knock_mode = "Off"` no `CurrentTune.msq` | `CurrentTune.msq` |
| **Porta Serial macOS (BlackBoard Mega)** | `/dev/cu.usbserial-RCBBM_3D1D9J` @ `115200 baud` | Sessão real Co-Pilot |

---

## 3. Regras Invioláveis de Segurança (NÃO QUEBRAR!)

Qualquer agente continuando este projeto **DEVE** preservar integralmente:

1. **Escape com Catalisador:**
   - `engineProtectType = "Fuel Only"` (NUNCA `"Spark Only"`).
   - Soft Limit **`6650 RPM`**, Hard Limit **`6800 RPM`** com histerese **`120 RPM`**.
   - Alertas de mistura pobre (`> 65% Load`) devem sempre suprimir Cutoff/DFCO/Soft-Hard Cut (`>= 6650 RPM`, `PW <= 0.15 ms`, `TPS < 2% && RPM > 1300`, `TPSdot < -25%/s`, holdoff `650 ms`).
2. **Hardware Pazi88 MS41 rev 1.3 (Wasted COP 6+3):**
   - Manter `INJ_CHANNELS=6`, `IGN_CHANNELS=3` e `pinCoil1..6` inicializados e disparados em pares (`init.cpp` + `board_avr2560.h`).
   - Manter `-DM52_DISABLE_SERIAL3=1` e `-O2` no `platformio.ini` — nunca estourar SRAM do ATmega2560 (`freeRAM` em execução deve ficar `>= 250 B`, ideal `~700 B`).
3. **Co-Pilot & Escritas na ECU:**
   - **`auto_burn = False` SEMPRE:** EEPROM Burn só com confirmação explícita do usuário e `freeRAM >= 250 B`.
   - **Nunca conectar ou gravar na porta serial física automaticamente** sem pedido explícito do usuário.
   - **Trava de VE:** `±8%` máximo a partir da `base_ve_table` da sessão; sempre referenciar amostras ao `current_ve_table / base_ve_table` (sem efeito elástico).
   - **Trava de Ignição (`Page 3`):** janela `[-4°, +1°]`, teto rígido **`<= 28°`** em carga `>= 85%`, limites globais `[6°..42°]`.
   - **Trava de Page 15:** bloquear escrita (`HTTP 409`) se assinatura não contiver `"2025.01.7"` ou se `M52Page15Config.is_erased_or_uninitialized()` for verdadeiro (`0x00`/`0xFF`).
   - **Sempre chamar `clear_observations(table_id)`** após aplicar otimizações multi-tabela em RAM para impedir runaway em `Auto-Apply RAM`.
4. **ABI Binária da Page 15 (94 bytes — offsets `106..199`):**
   - `firmware/m52_advanced.h` (`struct m52_adv_config_t`), `dist/speeduino_m52_adv.ini` e `copilot/m52_multitable_optimizer.py` (`M52Page15Config.from_bytes/to_bytes`) **devem permanecer 100% idênticos byte-a-byte** (validado por `test_page15_binary_roundtrip()`).
5. **Zero Trust:**
   - Nunca commitar `.env.colab`, chaves SSH/PEM, tokens GitHub (`ghp_*`, `github_pat_*`) ou `tskey-auth-*`.

---

## 4. Backlog Sugerido para a Próxima Etapa (Após Flash da `202501.7`)

1. **Validação pós-flash com o carro ligado:** capturar novo `.mlg` + snapshot do Co-Pilot confirmando `Speeduino 2025.01.7`, `M52 ITB Load` ativo, `M52 Charge Temp` real, `M52 Status Flags != 0` e `freeRAM ~700 B`.
2. **Acerto fino Stage B completo (Fases 1–6 do Co-Pilot v5.1):**
   - Rodar Co-Pilot v5.1 com `Auto-Apply RAM` (VE + Ignição + VANOS + Page 15) agora sem efeito elástico e sem trava na Fase 2.
   - Após fechar o VE com erro `<= 0.35 AFR`, habilitar **`m52XTauEnable`** (Bit 3) e calibrar tip-in/tip-out na Fase 6.
   - Avaliar habilitação do **Bit 6 (`m52ItbIgnVvtEnable`)** para migrar eixos de Ignição e VANOS para ITB Load.
3. **Revisão térmica e proteção de detonação:**
   - Investigar e resolver o motivo de `CLT` chegar a `107–108 °C` nos logs de rua.
   - Avaliar instalação/habilitação futura de sensor de detonação (`knock_mode`) para que o otimizador de Ignição (`Page 3`) possa atuar preventivamente em tempo real.
4. **Futuro upgrade de hardware (já preparado em `platformio.ini`):**
   - Ambiente `[env:m52_pazi88_stm32f407_future]` pronto para eventual migração para STM32F407 com folga massiva de SRAM/Flash e CAN-BUS.
