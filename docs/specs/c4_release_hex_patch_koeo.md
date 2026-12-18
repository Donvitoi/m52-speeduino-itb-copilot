# Spec — `c4_release_hex_patch_koeo` (Onda Consolidada C4: W19 + W20, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `game-designer` · **PRODUCTION_CODE_CHANGE: YES** (release artifacts, preflight script, Zero-Trust allowlist, baseline & KOEO runbook; **nenhuma alteração em código-fonte C/C++ do firmware ou `.ini`**).
- **Regenerados / atualizados:**
  - `patches/speeduino_202501.7_m52_v3.patch` (regenerado e testado bit-a-bit em temp dir)
  - `dist/speeduino_m52_202501.7_pazi88.hex` (SHA-256 idêntico ao build atual do Gate 1)
  - `dist/RELEASE_SHA256.txt` (novo manifesto canônico SHA-256 dos artefatos de distribuição)
  - `scripts/gates/memory_baseline.json` (atualização apenas de `baseline` e `top_sram_symbols`; **`limits` invioláveis mantidos**)
  - `scripts/git_stage_commit.py` (allowlist exata e fechada para nomes oficiais de ambiente PlatformIO no scanner `m52_*`)
  - `AGENT_CONTINUATION_HANDOFF.md` (atualizar SHA-256, métricas SRAM/Flash e referência ao `preflight_car_check.py` + `KOEO_ZERO_STIM_CHECKLIST.md`)
- **Novos:**
  - `scripts/preflight_car_check.py` (gatekeeper automatizado de pré-voo, stdlib-only, 100% read-only, zero serial/rede)
  - `docs/KOEO_ZERO_STIM_CHECKLIST.md` (protocolo operacional de bring-up no carro sem simulador de bancada)
- **Firmware C/C++, `.ini`, `copilot/`, `scripts/gates/gate1..4_*.py`:** **NENHUMA alteração** nesta onda.
- **Base:** HEAD pós-commit de C3 (`feat/m52-20wave-safety-hardening`; inspecionado sobre `2194416`).
- **Invariantes de campanha:** teto SRAM `<= 7.520 B` (`>= 672 B` livres, `m52State <= 32 B`); `engineProtectType = "Fuel Only"`, Soft `6650 RPM`, Hard `6800 RPM`, histerese `120 RPM`; `auto_burn = False`; nunca abrir porta serial física sem pedido explícito; Zero Trust sem segredos no repo.

---

## 1. Auditoria do Estado Atual de Release (Achados)

| ID | Arquivo | Sev. | Achado |
|---|---|---|---|
| **C4-F1** | `dist/speeduino_m52_202501.7_pazi88.hex` | **Crítica (binário obsoleto)** | O `.hex` distribuído em `dist/` (`SHA-256: af979553733342a11fcd8e768bb34e115d4cab0994605c20f834406e2f1a2b27`, de 16/12/2026) **não contém as Ondas 1–11** (dry-out X-Tau DFCO, failsafe TPS/Baro, matemática 16-bit ITB Load, Charge Temp WOT, Rev Limiter Fuel-Only, EGO Delay, polaridade de bobinas Pazi88 6+3 no boot, bounds guard de `comms.cpp` e leitura atômica de `freeRAM`). O build atual do Gate 1 produz `d3cfbf5e325915aeb7cc084829d61171540a64648f1e932fb2b7640111551ba1` (`Flash 215.078 B`, `SRAM 7.492 B`, `700 B livres`, `m52State 22 B`). |
| **C4-F2** | `patches/speeduino_202501.7_m52_v3.patch` | **Alta (obsoleto + corrompido)** | (a) Linha 7 corrompida (`-build_type = debug+build_type = debug`, sem `\ No newline at end of file`) impede `patch` limpo em `platformio.ini`; (b) datado de 14/12/2026, omitindo todas as alterações W1–W11 e **3 arquivos upstream adicionais** alterados no fork (`speeduino/board_avr2560.cpp`, `speeduino/comms.cpp`, `speeduino/utilities.cpp`) além de `[env:m52_pazi88_mega2560_sim_unittest]` em `platformio.ini`. |
| **C4-F3** | `scripts/gates/memory_baseline.json` | **Média (drift de baseline)** | `baseline` ainda aponta para `7490 B SRAM / 213324 B Flash / 20 B m52State / af979553...`. Deve ser reancorado via `gate1_avr_memory.py --update-baseline` **sem alterar** nenhum teto em `limits` (`max_sram_bytes: 7520`, `min_free_sram_bytes: 672`, `max_m52_state_bytes: 32`). |
| **C4-F4** | `scripts/git_stage_commit.py:51` | **Alta (falso positivo Zero Trust)** | `re.compile(rb"m52_[A-Za-z0-9_-]{24,}")` dispara falso positivo sobre o nome oficial de ambiente PlatformIO `m52_pazi88_mega2560_sim_unittest` (28 chars após `m52_`), presente em `platformio.ini`, `gate4_simavr_cycles.py`, `perf_baseline.json`, testes e no novo `.patch`. |
| **C4-F5** | Bring-up físico sem bancada | **Crítica (segurança física)** | O carro real atingiu `108 °C` de CLT (`fanEnable = "Off"`) e o usuário gravará `202501.7` diretamente no BMW E36 **sem Ardu-Stim/JimStim**. Sem script de pré-voo unificado e protocolo KOEO com isolamento obrigatório de bobinas/bomba, há risco de queima de bobinas COP, alagamento do catalisador ou superaquecimento na primeira partida. |

---

## 2. Pilar 1 — Regeneração e Verificação Bit-a-Bit de Release (ex-W19)

### 2.1 Regeneração Determinística de `patches/speeduino_202501.7_m52_v3.patch`
Escopo exato dos **14 arquivos upstream modificados** em `speeduino-m52-adv/` (ordem alfabética `LC_ALL=C`):
1. `speeduino-m52-adv/platformio.ini`
2. `speeduino-m52-adv/speeduino/auxiliaries.cpp`
3. `speeduino-m52-adv/speeduino/board_avr2560.cpp`
4. `speeduino-m52-adv/speeduino/board_avr2560.h`
5. `speeduino-m52-adv/speeduino/comms.cpp`
6. `speeduino-m52-adv/speeduino/corrections.cpp`
7. `speeduino-m52-adv/speeduino/engineProtection.cpp`
8. `speeduino-m52-adv/speeduino/globals.h`
9. `speeduino-m52-adv/speeduino/init.cpp`
10. `speeduino-m52-adv/speeduino/logger.cpp`
11. `speeduino-m52-adv/speeduino/logger.h`
12. `speeduino-m52-adv/speeduino/sensors.cpp`
13. `speeduino-m52-adv/speeduino/speeduino.ino`
14. `speeduino-m52-adv/speeduino/utilities.cpp`

*(Arquivos novos do fork `m52_advanced.{h,cpp}` são copiados de `firmware/`; `reference/speeduino_m52_adv.ini` é mantido espelhado em `dist/speeduino_m52_adv.ini` e validado pelo Gate 2.)*

**Procedimento exato para `avr-coder`:**
1. Em diretório temporário (`tempfile.TemporaryDirectory()` — **nunca** deixar arquivos temporários no repo):
   - Extrair de `git show f0bb32a:speeduino-m52-adv/<rel>` os 11 arquivos originalmente patcheados e reverter o patch antigo de `f0bb32a` (`patch -p0 -R --batch --fuzz=0`, após corrigir em memória a linha 7 `-build_type = debug+build_type = debug` para `-build_type = debug\n\ No newline at end of file\n+build_type = debug\n`) → obtém a base upstream exata de `202501.7` (já verificado: `rc=0`, `--fuzz=0`, 11/11 limpos!).
   - Extrair de `git show f0bb32a:speeduino-m52-adv/<rel>` os 3 arquivos intocados em `f0bb32a` (`board_avr2560.cpp`, `comms.cpp`, `utilities.cpp` — 0 ocorrências de `M52_ADV_FORK`).
2. Gerar `patches/speeduino_202501.7_m52_v3.patch` concatenando `LC_ALL=C diff -u --label speeduino-m52-adv/<rel>.orig --label speeduino-m52-adv/<rel> <orig> <current>` para os 14 arquivos.
3. **Verificação bit-a-bit obrigatória em diretório temporário limpo:**
   - Copiar os 14 arquivos base upstream para `tmp_apply/speeduino-m52-adv/`.
   - Executar `patch -p0 --batch --forward --fuzz=0 -i <repo>/patches/speeduino_202501.7_m52_v3.patch` em `tmp_apply/`.
   - Exigir `returncode == 0`, zero arquivos `*.rej`, zero `*.orig` de conflito e **14/14 arquivos com SHA-256 100% idêntico** aos arquivos atuais em `speeduino-m52-adv/`.
   - Testar também reversão limpa (`patch -p0 -R --dry-run --fuzz=0`) sobre cópia de `speeduino-m52-adv/`.

### 2.2 Regeneração de `dist/speeduino_m52_202501.7_pazi88.hex`, Espelhos & `memory_baseline.json`
1. Executar build de produção via Gate 1:
   ```bash
   python3 scripts/gates/gate1_avr_memory.py
   ```
2. Copiar `speeduino-m52-adv/.pio/build/m52_pazi88_mega2560/firmware.hex` → `dist/speeduino_m52_202501.7_pazi88.hex`.
3. Garantir existência de **exatamente um** `.hex` em `dist/` (`dist/speeduino_m52_202501.7_pazi88.hex`).
4. Confirmar paridade byte-a-byte de todos os espelhos:
   - `firmware/m52_advanced.{h,cpp}` == `speeduino-m52-adv/speeduino/m52_advanced.{h,cpp}`
   - `dist/speeduino_m52_adv.ini` == `speeduino-m52-adv/reference/speeduino_m52_adv.ini`
   - `dist/veal_m52_preset.json` == `tunerstudio/veal_m52_preset.json`
   - `dist/M52_StageA_All_Settings.msqpart` == `tunes/M52_StageA_All_Settings.msqpart`
5. Atualizar `scripts/gates/memory_baseline.json` executando:
   ```bash
   python3 scripts/gates/gate1_avr_memory.py --update-baseline
   ```
   **Trava inviolável sobre `memory_baseline.json`:**
   - `limits.max_sram_bytes == 7520` (NÃO aumentar!)
   - `limits.min_free_sram_bytes == 672` (NÃO reduzir!)
   - `limits.max_m52_state_bytes == 32` (NÃO aumentar!)
   - `limits.max_flash_bytes == 228556`
   - `baseline.sram_bytes <= 7520` (esperado `7492`), `baseline.free_sram_bytes >= 672` (esperado `700`), `baseline.m52_state_bytes <= 32` (esperado `22`), `baseline.hex_sha256 == sha256(dist/speeduino_m52_202501.7_pazi88.hex)`.
6. Gerar `dist/RELEASE_SHA256.txt` no formato canônico `shasum -a 256` (`<64-hex>  <relative-path>\n`, ordenado por caminho) cobrindo:
   - `dist/speeduino_m52_202501.7_pazi88.hex`
   - `dist/speeduino_m52_adv.ini`
   - `dist/M52_StageA_ReadyToRun.msq`
   - `dist/M52_StageB_ITB_Blended.msq`
   - `dist/M52_StageA_All_Settings.msqpart`
   - `dist/veal_m52_preset.json`
   - `patches/speeduino_202501.7_m52_v3.patch`
7. Atualizar `AGENT_CONTINUATION_HANDOFF.md` refletindo o novo SHA-256 do `.hex`, `Flash 215.078 B / SRAM 7.492 B (700 B livres) / m52State 22 B`, e apontando para `scripts/preflight_car_check.py` + `docs/KOEO_ZERO_STIM_CHECKLIST.md`.

### 2.3 Allowlist Zero-Trust Limpa para Nomes de Env PlatformIO (`scripts/git_stage_commit.py`)
Em `scripts/git_stage_commit.py`:
- Adicionar constante fechada:
  ```python
  ALLOWLISTED_IDENTIFIERS = {
      b"m52_pazi88_mega2560_sim_unittest",
      b"m52_pazi88_stm32f407_future",
  }
  ```
- Adicionar padrões de chave de API de LLM aos `SECRET_PATTERNS` (alinhado ao Pilar 4B da Onda C1):
  - `re.compile(rb"AIza[0-9A-Za-z_-]{35}")`
  - `re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}")`
- Em `_scan_for_secrets(rel_path, abs_path)`: iterar `for m in pat.finditer(data):` e ignorar **somente** se `m.group(0) in ALLOWLISTED_IDENTIFIERS` (comparação exata do token inteiro — qualquer sufixo/token extra como `"m52_pazi88_mega2560_sim_unittest" + "_secret"` continua **bloqueado**!).

---

## 3. Pilar 2 — Script Automatizado de Pré-Voo (`scripts/preflight_car_check.py`) (ex-W20)

Script Python 3 **100% stdlib** (executa tanto em `/usr/bin/python3` quanto no venv `~/.venvs/speeduino-pio/bin/python`), **100% read-only** (nunca modifica arquivos no repo; testes de patch rodam em `tempfile.TemporaryDirectory()`), **zero porta serial física**, **zero chamadas de rede**.

### 3.1 Interface CLI & Códigos de Saída
```
python3 scripts/preflight_car_check.py [--fast] [--skip-simavr] [--skip-gates] [--json] [--no-checklist] [--print-koeo-only]
```
- **Sem flags (modo oficial de liberação):** executa todos os 8 checks (incluindo Gates 1–4 completos com build + simavr). Somente neste modo e com **0 falhas** emite `release_ready = True` e o selo `=== LIBERADO PARA FLASH NO CARRO (PROSSIGA PARA O CHECKLIST KOEO) ===`.
- `--fast`: roda Gate 1 com `--skip-build` e pula Gate 4 (`release_ready = False`, aviso `MODO FAST`).
- `--skip-simavr`: pula apenas Gate 4 (`release_ready = False`).
- `--skip-gates`: pula subprocessos de Gates 1–4 e suíte extra (mantém Checks 1, 2, 3, 4, 7, 8 — permite testar o próprio `preflight_car_check.py` de dentro do Gate 3 sem recursão infinita! `release_ready = False`).
- `--json`: emite relatório JSON estruturado em stdout (`ok`, `release_ready`, `mode`, `hex_sha256`, `sram_bytes`, `free_sram_bytes`, `m52_state_bytes`, `checks[]`, `warnings[]`, `errors[]`).
- `--no-checklist`: omite impressão do texto do checklist KOEO.
- `--print-koeo-only`: imprime apenas o checklist KOEO passo-a-passo e sai `0`.
- **Exit code:** `0` se `ok is True` (zero checks com falha), `1` caso contrário.

### 3.2 Os 8 Checks Obrigatórios (Fail-Closed)

| # | Check ID | O que valida | Critério de FAIL (`exit 1`) |
|---|---|---|---|
| **1** | `release_artifacts` | (a) Exatamente 1 `.hex` em `dist/` (`speeduino_m52_202501.7_pazi88.hex`); (b) SHA-256 do `dist/*.hex` == `speeduino-m52-adv/.pio/build/m52_pazi88_mega2560/firmware.hex` (quando presente; obrigatório sem `--skip-gates`) == `memory_baseline.json.baseline.hex_sha256`; (c) `memory_baseline.json` respeita `max_sram_bytes <= 7520`, `min_free_sram_bytes >= 672`, `max_m52_state_bytes <= 32` e `baseline` dentro dos tetos; (d) espelhos byte-a-byte (`firmware/m52_advanced.{h,cpp}`, `dist/speeduino_m52_adv.ini`, `dist/veal_m52_preset.json`, `dist/M52_StageA_All_Settings.msqpart`); (e) `dist/RELEASE_SHA256.txt` existe e 100% dos hashes batem com o disco. | Qualquer divergência de SHA-256, `.hex` extra/ausente, violação de teto SRAM ou drift de espelho. |
| **2** | `patch_roundtrip` | `patches/speeduino_202501.7_m52_v3.patch` existe, cobre exatamente os 14 arquivos upstream (§2.1), sem linhas corrompidas. Em `tempfile.TemporaryDirectory()`: copia os 14 arquivos atuais → aplica `patch -p0 -R --batch --fuzz=0` → reaplica `patch -p0 --batch --forward --fuzz=0` → compara SHA-256 dos 14 arquivos finais contra `speeduino-m52-adv/`. | Patch ausente, arquivo faltando, erro/fuzz em `-R` ou forward, presença de `*.rej`, ou 1 byte divergente. |
| **3** | `ini_signature_abi` | `dist/speeduino_m52_adv.ini` contém `signature = "speeduino 202501"`, `queryCommand = "Q"`, `versionInfo = "S"`, `ochBlockSize = 134`, canais `130..133` (`m52ItbLoad`, `m52ChargeTemp`, `m52XTauCorrPct`, `m52StatusFlags`); `speeduino-m52-adv/speeduino/comms_legacy.cpp` contém `"speeduino 202501"` e `"Speeduino 2025.01.7"`. | Qualquer assinatura/canal ausente ou divergente. |
| **4** | `msq_safety_audit` | Parseia XML estrito de `dist/M52_StageA_ReadyToRun.msq`, `dist/M52_StageB_ITB_Blended.msq`, `dist/M52_StageA_All_Settings.msqpart` e `tunes/M52_StageA_All_Settings.msqpart`. Valida em cada `.msq` de distribuição: (a) `signature == "speeduino 202501"`; (b) `engineProtectType == "Fuel Only"`, `hardCutType == "Full"`; (c) `SoftRevLim == 6600` + `m52SoftLimFineRpm == 50` (= `6650`), `hardRevLim == 6800`, `m52RevHystEnable == "Enabled"`, `100 <= m52RevLimHystRpm <= 150`; (d) `m52TpsFailEnable == "Enabled"`, `tpsMin == 240`, `tpsMax == 45`, `5 <= tpsFailMinAdc < tpsFailMaxAdc <= 254`; (e) `m52ChargeTempEnable == "Enabled"`, `m52EgoDelayEnable == "Enabled"`, `m52XTauEnable == "Disabled"`, `m52ItbIgnVvtEnable == "Disabled"`; (f) Stage A: ITB/NL-TPS `"Disabled"`; Stage B: ITB/NL-TPS `"Enabled"` e `useExtBaro == "Yes"`; (g) `advTable1`: 256 valores em `[6°..42°]` e **todos `<= 28°` em linhas com `ignLoadBins >= 85%`**; (h) `veTable` 256 valores em `[1..255]`, `afrTable` 256 valores em `[10.5..16.0]`, zero `UNALLOCATED_TOP_11`; (i) `dfcoMinCLT < 30` ou `> 95` ⇒ FAIL (`30 <= dfcoMinCLT < 55` ⇒ WARN explícito); (j) `fanEnable == "Off"` ⇒ WARN térmico obrigatório (referência pico real `108 °C`). | XML inválido ou violação de qualquer trava de motor/catalisador/ignição/TPS. |
| **5** | `hard_gates_1_to_4` | Executa em ordem (respeitando `--fast` / `--skip-simavr` / `--skip-gates`): `gate1_avr_memory.py`, `gate2_ini_struct_sync.py`, `gate3_sil_replay.py` (incl. C++ UBSan + `test_copilot_suite.py` + SIL `.mlg`/`.csv`), `gate4_simavr_cycles.py`. Usa venv `~/.venvs/speeduino-pio/bin/python` quando presente. | Qualquer gate retornar `returncode != 0`. |
| **6** | `extra_chaos_tests` | Auto-descobre quaisquer suítes extras em `tests/test_*chaos*.py` ou `tests/test_*msq*.py` (ex.: introduzidas na Onda C3) fora de `test_copilot_suite.py` e executa-as com o Python do venv (pulado apenas com `--skip-gates`). | Qualquer suíte retornar `returncode != 0`. |
| **7** | `zero_trust_secrets` | (a) Varre todos os arquivos rastreáveis do repo + `git ls-files` para confirmar que nenhum arquivo proibido (`.env`, `.env.colab`, `.github_token`, `*.pem`, `*.key`, `*.p12`, `*.crt`, `*.token`) está rastreado ou presente em caminhos rastreáveis; (b) aplica todos os padrões de segredo (`m52_[A-Za-z0-9_-]{24,}` com **allowlist exata** `{"m52_pazi88_mega2560_sim_unittest", "m52_pazi88_stm32f407_future"}`, `tskey-auth-*`, `ghp_*`, `github_pat_*`, `gho_*`, `AIza*`, `\bsk-*`, `BEGIN * PRIVATE KEY`), ignorando apenas `.env.colab.example` e arquivos binários. Nunca imprime segredos em claro. | Qualquer arquivo negado rastreado ou padrão de segredo fora da allowlist exata. |
| **8** | `koeo_checklist_doc` | Verifica existência de `docs/KOEO_ZERO_STIM_CHECKLIST.md` e presença de todas as seções obrigatórias (Isolamento Bobinas/Bomba, Flash `202501.7`, Verificação KOEO 10 pontos, Cranking a seco 60-2, Auditoria Térmica `100/103 °C`, Critérios de Abortar). | Documento ausente ou seção crítica faltando. |

---

## 4. Pilar 3 — Protocolo de Bring-Up no Carro Sem Simulador (`docs/KOEO_ZERO_STIM_CHECKLIST.md`) (ex-W20)

Documento operacional enxuto e objetivo em português, estruturado em **7 Fases sequenciais com critérios binários PASSA / ABORTA**:

1. **FASE 0 — Pré-Voo no Computador (Gatekeeper Obrigatório):**
   - Rodar `python3 scripts/preflight_car_check.py` (sem `--fast`), exigir selo `LIBERADO PARA FLASH NO CARRO`.
   - Verificar `shasum -a 256 -c dist/RELEASE_SHA256.txt`.
   - Confirmar backup do `CurrentTune.msq` original, bateria `>= 12.2 V`, extintor, multímetro e termômetro à mão.
2. **FASE 1 — Isolamento Físico de Segurança ANTES de Ligar USB/Flash (Chave OFF):**
   - Câmbio em **Neutro**, freio de mão puxado, rodas calçadas, ambiente ventilado.
   - **Desconectar fisicamente as 6 bobinas COP** (ou remover fusível/relé de `+12 V` das bobinas na E36) — elimina risco de derretimento de bobinas/disparo espúrio durante bootloader ATmega2560.
   - **Remover o fusível #18 (15 A) da bomba de combustível** (ou relé da bomba) — elimina risco de injeção de etanol cru nos cilindros/catalisador durante flash e testes KOEO.
3. **FASE 2 — Flash `Speeduino 202501.7 M52 v3` + Carga de `Stage A` (KOEO):**
   - Conectar USB (`/dev/cu.usbserial-RCBBM_3D1D9J` no macOS), girar chave para posição **II (KOEO — NÃO dar partida)**.
   - Gravar `dist/speeduino_m52_202501.7_pazi88.hex` com verificação pós-gravação ativa.
   - Abrir TunerStudio com `dist/speeduino_m52_adv.ini`, confirmar `speeduino 202501` / `Speeduino 2025.01.7`, carregar `dist/M52_StageA_ReadyToRun.msq` e executar Burn manual inicial (motor desligado).
   - Conferir `dfcoMinCLT >= 55 °C` e confirmar controle físico da ventoinha (`fanEnable` vs viscosa/termostato).
   - Fazer Power-Cycle (chave OFF 10 s → KOEO) para validar retenção da Page 15 em EEPROM.
4. **FASE 3 — Auditoria KOEO de 10 Pontos (Bomba e Bobinas AINDA Desconectadas):**
   1. Assinatura `Speeduino 2025.01.7`, `ochBlockSize = 134`, `freeRAM >= 650 B` (piso `250 B`), `m52StatusFlags != 0`.
   2. `reset_prevent_active == True` (`Prevent when running`).
   3. Bateria `12.0–12.8 V` (abortar se `< 11.8 V`).
   4. `CLT` e `IAT` coerentes com temperatura ambiente (`15–35 °C` a frio; nunca `-40 °C`); `M52 Charge Temp` entre `IAT` e `CLT`.
   5. `MAP ≈ Baro` (`|MAP - Baro| <= 5 kPa`, ~`91–92 kPa` em SP); validar `useExtBaro = Yes` (pino `A5` / U5).
   6. Sweep completo do pedal TPS invertido: `0%` (`tps_adc ≈ 240`) → `100%` (`tps_adc ≈ 45`) → `0%`, sem falhas nem bit `TPS_FAILSAFE`.
   7. Checagem de repouso inativo nos 6 drivers de bobina (sem tensão contínua de carga; polaridade `GOING LOW`/`GOING HIGH` validada na W8).
   8. `PW = 0.0 ms`, `RPM = 0`, injetores silenciosos.
   9. Co-Pilot conectado manualmente (`auto_burn = False`, `page15_writable = True`) com **Setor 0 (KOEO/Sensores) = VERDE**.
   10. Travas de catalisador confirmadas (`Fuel Only`, Soft `6650`, Hard `6800`, Hyst `120`, `advTable1 <= 28° @ >= 85%`).
5. **FASE 4 — Cranking a Seco (Sem Combustível, Sem Bobinas — Teste 60-2):**
   - Arranque curto de `3–5 s`: exigir `RPM 180–260`, `has_sync = True`, `syncLossCounter = 0`, `battery_v >= 9.5 V`, `secl` contínuo sem reset, `freeRAM >= 500 B`. Qualquer perda de sync ou reset ⇒ **ABORTAR**.
6. **FASE 5 — Reconexão Segura, Teste Térmico de Bobinas & Primeira Partida (Stage A):**
   - Chave OFF → reconectar 6 bobinas COP → ligar KOEO por 30 s e conferir ao toque que **nenhuma bobina aquece** (se aquecer ⇒ **CHAVE OFF IMEDIATO**!).
   - Chave OFF → recolocar fusível #18 da bomba → ligar KOEO (prime 2 s) e inspecionar visualmente/olfativamente vazamentos de etanol.
   - Dar partida com Co-Pilot gravando (`Setor 1 — WUE & Aquecimento`): confirmar luz de óleo apagada imediatamente, 6 cilindros pares (`1-6/2-5/3-4`), `battery_v 13.4–14.3 V`, `Barometer ~91–92 kPa` fixo com `MAP 30–40 kPa`, `freeRAM >= 500 B`.
   - **Auditoria Térmica Obrigatória (pico real histórico `108 °C`):** observar aquecimento até abertura da termostática (`~85–90 °C`) e acionamento efetivo da ventoinha (`<= 96 °C`). **Se `CLT >= 100 °C` ⇒ alerta imediato; se `CLT >= 103 °C` ⇒ DESLIGAR MOTOR IMEDIATAMENTE!**
7. **FASE 6 — Critério de Saída para Rua & Progressão Stage A → Stage B:**
   - Só rodar na rua com Setores `0, 1, 2` verdes e `CLT <= 96 °C` estável em lenta prolongada.
   - Arquivar `.mlg` pós-flash `202501.7` antes de migrar para `Stage B` (`M52_StageB_ITB_Blended.msq`), ativar `m52XTauEnable` somente após VE fechado (`<= 0.35 AFR`), e executar Burn EEPROM **estritamente manual**.

---

## 5. Invariantes da Onda C4

- **C4-I1 (Bit-a-bit `.hex`):** `dist/speeduino_m52_202501.7_pazi88.hex` é o único `.hex` em `dist/` e seu SHA-256 é **100% idêntico** ao `firmware.hex` compilado pelo Gate 1 e ao `memory_baseline.json.baseline.hex_sha256`.
- **C4-I2 (Patch limpo em temp dir):** `patches/speeduino_202501.7_m52_v3.patch` cobre todos os 14 arquivos upstream modificados, aplica e reverte com `--fuzz=0`, zero `.rej`, e reproduz byte-a-byte os 14 arquivos de `speeduino-m52-adv/`.
- **C4-I3 (Espelhos & manifesto):** todos os espelhos (`firmware/`, `dist/*.ini`, `veal_m52_preset.json`, `M52_StageA_All_Settings.msqpart`) e `dist/RELEASE_SHA256.txt` são 100% consistentes byte-a-byte.
- **C4-I4 (Política SRAM Opção A intacta):** `memory_baseline.json` mantém `max_sram_bytes <= 7520`, `min_free_sram_bytes >= 672`, `max_m52_state_bytes <= 32` e `baseline` medido dentro desses tetos (`7492 B` / `700 B livres` / `22 B`).
- **C4-I5 (Zero Trust estrito + allowlist limpa):** `git_stage_commit.py` e `preflight_car_check.py` permitem **exatamente** `m52_pazi88_mega2560_sim_unittest` e `m52_pazi88_stm32f407_future`, e continuam bloqueando qualquer token `m52_<24+>` fora dessa lista, tokens GitHub/Tailscale/Gemini/OpenAI, chaves privadas e arquivos `.env`/`.pem`/`.key`.
- **C4-I6 (Preflight fail-closed, read-only e zero-serial):** `scripts/preflight_car_check.py` usa apenas stdlib, nunca abre serial, nunca acessa rede, nunca altera arquivos do repo, falha (`exit 1`) em qualquer check vermelho, e só emite `release_ready=True` no modo completo sem skips.
- **C4-I7 (Checklist KOEO completo):** `docs/KOEO_ZERO_STIM_CHECKLIST.md` cobre explicitamente isolamento físico de bobinas e bomba (#18), flash `202501.7`, 10 pontos KOEO, cranking a seco 60-2, auditoria térmica `100/103 °C` e burn estritamente manual.
- **C4-I8 (4 Hard Gates verdes):** Gates 1, 2, 3 e 4 (simavr) passam 100% sem modificação de código C/C++ ou `.ini`.

---

## 6. Orçamento & Fronteiras

- **Firmware ATmega2560:** Δ SRAM `0 B`, Δ Flash `0 B`, Δ ciclos `0` em relação ao build atual já validado nas Ondas 1–11 (`Flash 215.078 B`, `SRAM 7.492 B`, `700 B livres`, `m52State 22 B`, `M52_STACK = 95 B`).
- **Python (`preflight_car_check.py`):** stdlib apenas; modo `--skip-gates` executa em `< 2 s`.
- **Não tocar:** `firmware/`, `speeduino-m52-adv/`, `dist/speeduino_m52_adv.ini`, `tunerstudio/`, `copilot/`, `scripts/gates/gate1..4_*.py`.

---

## 7. Testes Obrigatórios — `sil-eng` (lista fechada, `tests/test_copilot_suite.py`, Gate 3)

*(Nota anti-recursão: dentro de `tests/test_copilot_suite.py`, invocar `scripts/preflight_car_check.py` com `--skip-gates` ou testar funções internas diretamente; a execução completa sem flags é validada pelo `gate-runner` e `sil-eng` no terminal!)*

| ID | Cenário & Critério de Aceite |
|---|---|
| **C4-T1** | **Paridade `.hex`, manifesto & baseline SRAM:** `dist/speeduino_m52_202501.7_pazi88.hex` é o único `.hex` em `dist/`; SHA-256 == `memory_baseline.json.baseline.hex_sha256` == `dist/RELEASE_SHA256.txt` (e == `firmware.hex` se presente em `.pio/build`); `limits.max_sram_bytes == 7520`, `limits.min_free_sram_bytes == 672`, `limits.max_m52_state_bytes == 32`, `baseline.sram_bytes <= 7520`, `baseline.free_sram_bytes >= 672`, `baseline.m52_state_bytes <= 32`. |
| **C4-T2** | **Round-trip do patch em diretório temporário:** `patches/speeduino_202501.7_m52_v3.patch` lista exatamente os 14 arquivos upstream, reverte (`patch -p0 -R --fuzz=0`) e reaplica (`patch -p0 --forward --fuzz=0`) em temp dir produzindo **14/14 arquivos idênticos em SHA-256** a `speeduino-m52-adv/` (0 `.rej`, 0 mutação no repo). |
| **C4-T3** | **Preflight CLI positivo (`--skip-gates --no-checklist --json` & `--print-koeo-only`):** `returncode == 0`, `ok is True`, `release_ready is False` (pois gates foram pulados!), todos os checks executados (`release_artifacts`, `patch_roundtrip`, `ini_signature_abi`, `msq_safety_audit`, `zero_trust_secrets`, `koeo_checklist_doc`) com status `PASS`; `--print-koeo-only` imprime checklist contendo isolamento de bobinas, fusível #18 e limites `100/103 °C`. |
| **C4-T4** | **Preflight fail-closed (testes negativos em temp dir / injeção):** validar que as funções de auditoria do `preflight_car_check.py` **REPROVAM** (`FAIL`) cada caso: (a) `.msq` com `engineProtectType="Spark Only"`; (b) `.msq` com `advTable1` contendo `31°` em linha `>= 85%`; (c) `.msq` com `SoftRevLim=7000`; (d) `dist/RELEASE_SHA256.txt` com 1 dígito adulterado; (e) `memory_baseline.json` com `max_sram_bytes=8000` ou `sram_bytes=7600`. |
| **C4-T5** | **Zero-Trust scanner allowlist exata (`git_stage_commit.py` + `preflight_car_check.py`):** (a) `m52_pazi88_mega2560_sim_unittest` e `m52_pazi88_stm32f407_future` passam limpos; (b) concatenações sintéticas geradas em runtime (`"m52_pazi88_mega2560_sim_unittest" + "_leak"`, `"m52_" + "x"*28`, `"ghp_" + "a"*24`, `"tskey-auth-" + "tok"`, `"AIza" + "A"*35`, `"sk-" + "a"*24`, e cabeçalho de chave privada montado por partes) são **todos bloqueados** sem vazar o segredo completo na mensagem de erro. |
| **C4-T6** | **Integridade do `docs/KOEO_ZERO_STIM_CHECKLIST.md`:** existe e contém obrigatoriamente todas as 7 fases, isolamento físico de bobinas e bomba (`#18`), `2025.01.7`, `ochBlockSize = 134`, `TPS 240/45`, `Baro 91/92`, cranking a seco `60-2`, `100 °C` / `103 °C` e `auto_burn = False`. |
| **C4-T7** | **Execução terminal completa (fora do Gate 3 — `gate-runner` & `sil-eng`):** `python3 scripts/preflight_car_check.py --no-checklist` executa todos os 8 checks incluindo Gates 1, 2, 3 e 4 (simavr) e retorna `exit 0` com `LIBERADO PARA FLASH NO CARRO` e `git status` limpo de arquivos temporários. |

---

## 8. Fora de Escopo
- Gravação física do `.hex` na placa Pazi88 do carro e execução das Fases 1–6 do checklist KOEO (ação manual do usuário após revisão final do branch).
- Alterações de firmware C/C++, `.ini`, Co-Pilot backend ou Cockpit frontend (concluídos em W1–W12, C1, C2 e C3).
