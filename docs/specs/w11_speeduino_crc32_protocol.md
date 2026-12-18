# Spec — `w11_speeduino_crc32_protocol` (Onda 11/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES**
- Firmware: `speeduino-m52-adv/speeduino/comms.cpp`, `utilities.cpp` (tudo sob `#if defined(M52_ADV_FORK)`; upstream intacto no `#else`).
- Co-Pilot: `copilot/speeduino_protocol.py` (principal) e `copilot/web_app.py` (só os 4 pontos de §4.3).
**Base:** HEAD `ca7403d` (Onda 10). Herda N2 da Onda 9 (`'p'`/`'M'`) e o achado `sil-eng` #115 (`utilities.cpp:267`).
**Invariantes de campanha:** `auto_burn = False`; nenhum Burn sem confirmação explícita e `freeRAM ≥ 250 B`; nunca abrir porta serial física sem pedido do usuário.

---

## 1. Achados — firmware (`comms.cpp`, protocolo CRC32 `202501.7`)

`serialPayload` no AVR = **264 B** (`SERIAL_BUFFER_SIZE = 256+7+1`).

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **F1** | `comms.cpp:501–518` (recepção) | **Crítica** | `serialPayloadLength` (uint16 do cabeçalho) **não é comparado** com `SERIAL_BUFFER_SIZE`; o laço `serialPayload[serialBytesRxTx++] = read()` grava até 65 535 B **antes** de qualquer verificação de CRC. Qualquer host com bug, terminal serial digitado por engano ou ruído/desync após o lock-out do legado (1º byte não-legado vira byte alto do comprimento, p.ex. `'r'` = 0x72 ⇒ ~29 000 B) **corrompe toda a RAM** ⇒ ECU trava com injetor/bobina possivelmente acionados. `length = 0` ⇒ CRC de payload vazio (0x00000000) **reexecuta o último comando** com `serialPayload[0]` antigo (ex.: `'M'`/`'b'`). |
| **F2** | `comms.cpp:721–734` (`'p'`) | **Crítica** | `length` do host sem limite ⇒ `loadPageValuesToBuffer(…, &serialPayload[1], length)` escreve além dos 264 B (mesma classe do G2 da Onda 9). Página inválida também não é rejeitada. |
| **F3** | `comms.cpp:678–696` + `updatePageValues` L322–335 (`'M'`) | **Alta** | (a) `offset + length` em `uint16` → promovido a `int` **16-bit** no AVR: overflow/UB permite contornar `≤ getPageSize()`; (b) não verifica que `7 + length ≤ serialPayloadLength` ⇒ com `length` maior que os dados recebidos, grava na tabela bytes **remanescentes de pacotes anteriores** (ou além do buffer quando `length > 257`) ⇒ VE/ignição corrompidas em RAM com o motor rodando. |
| **F4** | `comms.cpp:902–915` + `loadO2CalibrationChunk` L384–405 (`'t'` O2) | **Alta** | `offset`/`calibrationLength` do host sem limite: lê `serialPayload[x+7]` além do buffer e **escreve** `o2Calibration_values[offset/32]` / `o2Calibration_bins[offset/32]` fora do array de 32 posições. (IAT/CLT já exigem `calibrationLength == 64`, mas não verificam `7+64 ≤ serialPayloadLength`.) |
| **F5** | `comms.cpp:932–946` (`'U'`) | Média | Com reset control habilitado, `while (primarySerial.available() == 0) { }` **bloqueia o loop principal** até chegar outro byte ⇒ sem novos agendamentos de injeção/ignição ⇒ motor morre se `'U'` chegar com o motor girando. |
| **F6** | `utilities.cpp:267` | Baixa | `word(getTSLogEntry(index+1), getTSLogEntry(index))`: ordem de avaliação não especificada; com a Onda 9 (case 29 reutiliza a amostra do case 28) uma saída programável sobre `freeRAM` pode combinar high byte antigo com low byte novo. |

## 2. Achados — Co-Pilot (`copilot/speeduino_protocol.py`, `web_app.py`)

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **P1** | `send_command` L497–516 | **Alta** | Sem validação do **formato** da resposta por comando e sem número de sequência no protocolo: após um timeout, a resposta atrasada do comando anterior (CRC válido) pode chegar depois do `reset_input_buffer()` e ser aceita como resposta do comando atual (ex.: um `RC_OK` de `'M'` aceito como leitura `'p'` de 1 byte). Nenhuma ressincronização após erro. |
| **P2** | `read_page_raw` L559–571 | **Alta** | Não confere `len(resp) == ln + 1`; resposta curta/longa desalinha o buffer silenciosamente ⇒ `read_m52_page15()` decodifica lixo ⇒ Co-Pilot pode reescrever Page 15 a partir de lixo. |
| **P3** | `write_page_ram_raw` L573–588 | **Alta** | Sem **read-back** pós-escrita; um `RC_OK` não prova que a RAM da ECU contém os bytes (F3, chunk perdido, resposta mal atribuída — P1). |
| **P4** | `burn_page_manual` L590–595; `web_app.py:280, 516, 649` | **Alta** | Gate de Burn só na camada web e **fail-open**: `0 < free_ram < min` deixa passar `free_ram == 0` (canal com falha, high-water esgotado) e **ausência** de amostra (`last_s is None`) ou amostra velha. Protocolo não exige confirmação nem `freeRAM`. |
| **P5** | `write_m52_page15_ram` L665–666 | Média | Trava de assinatura `2025.01.7` só na camada web (`page15_writable`); o driver escreve Page 15 em qualquer ECU. |
| **P6** | `send_command`; `web_app.py:433–448` | **Alta (recuperação)** | Exceções de porta (`serial.SerialException`, `OSError` ao desconectar o USB) não fecham a porta nem mudam `is_connected` (continua `True`); no `_poll_loop` há **dois** `except Exception` — o primeiro zera `last_error`, engolindo a falha (o segundo é inalcançável) ⇒ UI mostra "conectado" com ECU morta, auto-apply continua tentando escrever. |
| P7 | `open()` L464–474 | Info | Abrir a porta com DTR ativo reseta a Mega2560 (auto-reset) — risco de apagar o motor se conectar com ele girando. Mitigação é de hardware/tune (Reset Control "Prevent when running") + aviso de UI → Onda 13 (alertas). Sem mudança aqui. |

Auditado **sem defeito**: envelope `>H len + payload + >I crc32` (`zlib.crc32` = CRC32 IEEE do `FastCRC32`), rejeição de `len == 0` e `> 4096`, timeouts por leitura, `reset_input_buffer()` antes de cada comando, retries do `Q` após reset do bootloader, empacotamento `'p'/'M'/'b'` (página `>H` com o byte baixo em `serialPayload[2]` como o firmware lê), fallback 134→130 em `RANGE_ERR`, `auto_burn: False` exposto em `get_status()`.

---

## 3. Mudanças — firmware (`avr-coder`)

### 3.1 F1 — `comms.cpp` recepção (L502–507)
```c
      serialPayloadLength = readSerialIntegralTimeout<uint16_t>();
      if (!isRxTimeout()) 
      {
#if defined(M52_ADV_FORK)
        if ((serialPayloadLength == 0U) || (serialPayloadLength > SERIAL_BUFFER_SIZE))
        {
          // M52: empty/oversize frame header (host bug, typing in a terminal, line noise, desync):
          // never write past serialPayload and never replay the previous command.
          flushRXbuffer();
          sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);
        }
        else
#endif
        {
          serialBytesRxTx = 0U;
          serialStatusFlag = SERIAL_RECEIVE_INPROGRESS; //Flag the serial receive as being in progress
        }
      }
```

### 3.2 F2 — `'p'` (L721–734)
```c
    case 'p':
    {
      uint16_t length = word(serialPayload[6], serialPayload[5]);
#if defined(M52_ADV_FORK)
      const uint16_t m52Offset = word(serialPayload[4], serialPayload[3]);
      if ( (serialPayloadLength < 7U) || (serialPayload[2] >= getPageCount()) ||
           (((uint32_t)m52Offset + (uint32_t)length) > (uint32_t)getPageSize(serialPayload[2])) ||
           (((uint32_t)length + 1U) > (uint32_t)SERIAL_BUFFER_SIZE) )
      {
        sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);
        break;
      }
#endif
      //Setup the transmit buffer
      … (inalterado) …
```
(TS lê páginas em blocos ≤ `BLOCKING_FACTOR`/`TABLE_BLOCKING_FACTOR` anunciados no `'f'`, e o Co-Pilot em blocos de 64 B ⇒ nenhum cliente legítimo é afetado.)

### 3.3 F3 — `'M'` (L678–696) e `updatePageValues` (L324)
No início do `case 'M': {`:
```c
#if defined(M52_ADV_FORK)
      const uint16_t m52Len = word(serialPayload[6], serialPayload[5]);
      if ( (serialPayloadLength < 7U) || (serialPayload[2] >= getPageCount()) ||
           (((uint32_t)m52Len + 7U) > (uint32_t)serialPayloadLength) )
      {
        sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);   // header length larger than the data actually received
        break;
      }
#endif
```
Em `updatePageValues`:
```c
#if defined(M52_ADV_FORK)
  if ( ((uint32_t)offset + (uint32_t)length) <= (uint32_t)getPageSize(pageNum) )
#else
  if ( (offset + length) <= getPageSize(pageNum) )
#endif
```

### 3.4 F4 — `'t'` (L902–915)
Após ler `offset`/`calibrationLength`:
```c
#if defined(M52_ADV_FORK)
      if ( (serialPayloadLength < 7U) || (((uint32_t)calibrationLength + 7U) > (uint32_t)serialPayloadLength) ||
           ((cmd == O2_CALIBRATION_PAGE) && (((uint32_t)offset + (uint32_t)calibrationLength) > 1024UL)) )
      {
        sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);
        break;
      }
#endif
```
(TS envia O2 em 4 blocos de 256 B com offsets 0/256/512/768 ⇒ `offset + len ≤ 1024`; `offset/32 ≤ 31` garante o índice dos arrays de 32. Se o `case 't'` não tiver chaves que permitam `break` antes do fim, o `avr-coder` deve usar `if/else` equivalente sem mudar a lógica upstream.)

### 3.5 F5 — `'U'` (L932)
```c
    case 'U': //User wants to reset the Arduino (probably for FW update)
#if defined(M52_ADV_FORK)
      if (currentStatus.RPM > 0U)
      {
        sendReturnCodeMsg(SERIAL_RC_BUSY_ERR);   // M52: never block the main loop / reset with the engine turning
        break;
      }
#endif
      if (resetControl != RESET_CONTROL_DISABLED)
```
(`SERIAL_RC_BUSY_ERR = 0x85` já existe em `comms.cpp`.)

### 3.6 F6 — `utilities.cpp:267`
```c
    if(is2ByteEntry(index))
    {
#if defined(M52_ADV_FORK)
      const uint8_t m52Lo = getTSLogEntry(index);       // low byte first (samples e.g. freeRAM once)
      const uint8_t m52Hi = getTSLogEntry(index + 1U);
      result = word(m52Hi, m52Lo);
#else
      result = word(getTSLogEntry(index+1), getTSLogEntry(index));
#endif
    }
```

---

## 4. Mudanças — Co-Pilot (`avr-coder`)

### 4.1 `copilot/speeduino_protocol.py`
1. **Exceções e constantes** (topo do módulo):
```python
MIN_FREE_RAM_BYTES = 250            # campaign invariant (never configurable below)
AUTO_BURN = False                   # invariant: the driver never burns on its own
SAMPLE_MAX_AGE_S = 2.0
PAGE_SIZES = {1: 128, 2: 288, 3: 288, 4: 128, 5: 288, 6: 128, 7: 240, 8: 384, 9: 192,
              10: 192, 11: 288, 12: 192, 13: 128, 14: 288, 15: 256}   # == ini_page_sizes (pages.cpp:27)

class SpeeduinoProtocolError(RuntimeError): ...
class SpeeduinoDisconnected(ConnectionError): ...
class WriteVerifyError(SpeeduinoProtocolError): ...
class BurnRefused(PermissionError): ...
```
2. **`send_command(payload, expect_len=None, retries=0)`** (P1/P6):
   - `serial.SerialException`/`OSError` em `write/flush/read` ⇒ `self.close()` e `raise SpeeduinoDisconnected("ECU desconectada: …")`.
   - `TimeoutError`/`ValueError` (frame/CRC) ⇒ `self._resync()` (`time.sleep(0.15)`; `reset_input_buffer()`), tentar de novo até `retries`; esgotado ⇒ `raise SpeeduinoProtocolError(msg)`.
   - Se `expect_len` informado e `resp[0] == SERIAL_RC_OK` e `len(resp) != expect_len` ⇒ `_resync()` e tratar como erro de frame (mesma política de retry).
   - Retries: leituras (`'Q'`, `'S'`, `'r'`, `'p'`) e `'M'` (idempotente) com `retries=1`; **`'b'` com `retries=0`**.
   - O simulador (`sim://`) segue o mesmo caminho de validação.
3. **Formatos esperados:** `'r'/0x30` ⇒ `1 + length`; `'p'` ⇒ `1 + ln`; `'M'` ⇒ `1` (`RC_OK`); `'b'` ⇒ `1` (`0x04`); `'Q'` ⇒ `1 + len("speeduino 202501")`; `'S'` ⇒ `1 + len(prod)` (comprimento livre, ≤ 64).
4. **`ping_signature()`** grava `self.signature`, `self.product` e `self.is_m52_v3 = (self.signature == "speeduino 202501") and ("2025.01.7" in self.product)`.
5. **`read_live_data()`**: após sucesso com 134 B, `self.och_m52_ok = True`; fallback para 130 ⇒ `self.och_m52_ok = False`.
6. **`read_page_raw(page, offset, length)`** (P2): valida `page in PAGE_SIZES` e `0 ≤ offset`, `offset + length ≤ PAGE_SIZES[page]` antes de enviar; cada bloco com `expect_len = ln + 1`.
7. **`write_page_ram_raw(page, offset, data, verify=True)`** (P3): mesma validação de limites; escreve em blocos de 64 (`expect_len = 1`); depois, se `verify`, `read_page_raw(page, offset, len(data))` e compara; divergência ⇒ `raise WriteVerifyError(f"page {page} offset {offset+i}: wrote 0x.. read 0x..")`. Todos os `write_*_ram` passam por aqui com `verify=True`.
8. **`write_m52_page15_ram(cfg)`** (P5): `if not (self.is_m52_v3 and self.och_m52_ok): raise BurnRefused("Page 15 locked: firmware 2025.01.7 M52 v3 not confirmed")` antes de qualquer byte.
9. **`burn_page_manual(page, *, confirm, free_ram_bytes, sample_age_s)`** (P4) — assinatura **somente-keyword**, sem defaults:
```python
    if AUTO_BURN:                                   # defensive: must stay False
        raise BurnRefused("auto_burn must be False")
    if confirm is not True:
        raise BurnRefused("Burn requires explicit confirm=True")
    if free_ram_bytes is None or sample_age_s is None or sample_age_s > SAMPLE_MAX_AGE_S:
        raise BurnRefused("Burn requires a fresh liveData sample (<= 2 s)")
    if int(free_ram_bytes) < MIN_FREE_RAM_BYTES:
        raise BurnRefused(f"ECU freeRAM {free_ram_bytes} B < {MIN_FREE_RAM_BYTES} B")
    if page == M52_PAGE_NUM and not (self.is_m52_v3 and self.och_m52_ok):
        raise BurnRefused("Page 15 burn locked: firmware 2025.01.7 M52 v3 not confirmed")
    resp = self.send_command(b"b" + struct.pack(">H", page), expect_len=1, retries=0)
    if resp[0] != SERIAL_RC_BURN_OK: raise SpeeduinoProtocolError(...)
```
   `burn_ve_page_manual(**kw)` repassa os mesmos argumentos.
10. **`SimulatedSpeeduinoECU`**: espelhar F1–F4 (RANGE_ERR para `'p'`/`'M'` fora de limites ou `len(data) != length`, frames vazios/oversize) para os testes.

### 4.2 Fronteiras
Não alterar o decoder de LiveData (offsets), o simulador de cenários de telemetria, `serial_tcp_proxy.py` (Onda 12), o otimizador (Onda 14).

### 4.3 `copilot/web_app.py` (mínimo necessário para P4/P6)
1. Registrar `self._last_sample_mono = time.monotonic()` a cada amostra válida do `_poll_loop`.
2. `burn_manual` e `burn_tables_manual`: **fail-closed** — exigir `last_s is not None`, idade ≤ 2 s e `last_s.free_ram_bytes ≥ max(250, cfg.min_free_ram_bytes)`; chamar `client.burn_page_manual(pg, confirm=True, free_ram_bytes=last_s.free_ram_bytes, sample_age_s=age)` (a confirmação HTTP `confirm` continua obrigatória antes). `BurnRefused` ⇒ HTTP 409 com a mensagem.
3. `_run_live_auto_apply_tick` (L649): mesmo critério fail-closed (amostra ausente/velha/`free_ram < 250` ⇒ não escreve).
4. `_poll_loop` (L433–448): remover o `except` duplicado; `SpeeduinoDisconnected` ⇒ `connected = False`, `live_auto_apply = False`, `last_error = "ECU desconectada"`, fechar cliente, `broadcast()` e sair do laço; demais exceções ⇒ `last_error = str(exc)`; **5 falhas consecutivas** ⇒ tratar como desconectada.

---

## 5. Invariantes

- **W11-I1** Nenhum quadro recebido pelo firmware escreve fora de `serialPayload[0..263]`; comprimento 0 ou > 264 ⇒ `0x84`, RX descartado, último comando não é reexecutado.
- **W11-I2** `'p'`, `'M'`, `'t'` com faixas inválidas (incl. somas que estourariam 16 bits) ⇒ `0x84` sem tocar páginas, arrays de calibração ou buffer.
- **W11-I3** `'U'` com `RPM > 0` ⇒ `0x85`, sem bloquear o loop.
- **W11-I4** Co-Pilot: toda resposta aceita tem o formato esperado do comando; após qualquer erro de frame há ressincronização antes do próximo comando.
- **W11-I5** Toda escrita em RAM de página é verificada por read-back; divergência ⇒ `WriteVerifyError` e nenhuma atualização do estado local do Co-Pilot.
- **W11-I6** Burn só com `confirm is True`, amostra ≤ 2 s e `freeRAM ≥ 250 B` (0/ausente ⇒ recusa); Page 15 (escrita e Burn) só com `speeduino 202501` + `2025.01.7` + LiveData 134 confirmados; `AUTO_BURN == False`; nenhum caminho de código chama `burn_*` sem passar pelos dois gates (web + driver).
- **W11-I7** Desconexão física ⇒ porta fechada, `is_connected == False`, UI desconectada em ≤ 1 ciclo de polling, sem auto-apply.
- **W11-I8** Firmware: SRAM Δ 0 B, zero float, ABI inalterada; com cliente legítimo (TS/Co-Pilot) o comportamento é idêntico.

## 6. Orçamento
Firmware: SRAM **0 B**, Flash +100…+250 B (comparações; `comms.cpp` já compila com `-Os` local). Co-Pilot: +1 leitura de verificação por escrita (VE 256 B ≈ +40 ms a 115 200 bps).

---

## 7. Testes obrigatórios — `sil-eng` (lista fechada)

### 7.1 Firmware
| ID | Critério |
|---|---|
| W11-T1 | Guardas de texto (Gate 3): os 6 blocos §3.1–3.6 presentes sob `M52_ADV_FORK`, ramos upstream intactos, casts `(uint32_t)` presentes |
| W11-T2 | Modelo host literal da recepção + `'p'`/`'M'`/`'t'` com buffer de 264 B + canários: comprimentos {0,1,7,263,264,265,1000,0x7200,65535}; `'p'` (page, offset, len) incl. página 16/255, `offset+len` = tamanho e tamanho+1, `len` 263/264, `offset 0xFFFF + len 2`; `'M'` com `len` > dados recebidos; `'t'` O2 com `offset` 0/768/769/2047 e `len` 256/257 ⇒ só os válidos passam; canários intactos |
| W11-T3 | simavr (`test_m52_integration`): se `comms.cpp` expuser alguma função testável sem alterar produção, exercitar F2/F3 via `updatePageValues`/`getPageSize`; caso contrário documentar e cobrir por W11-T2 + bancada (não tornar funções públicas só para teste) |

### 7.2 Co-Pilot (`tests/test_copilot_suite.py`, Gate 3)
Porta serial falsa em memória (`FakeSerial`) com injeção de: atraso, frame parcial, CRC errado, byte extra, resposta atrasada do comando anterior, `SerialException` no meio, e ECU simulada com as regras F1–F4.
| ID | Critério |
|---|---|
| W11-T4 | Resposta atrasada do comando anterior chegando após o `reset_input_buffer` ⇒ rejeitada por formato (`expect_len`) e recuperada com `_resync` + retry; nunca aceita |
| W11-T5 | `read_page_raw`: resposta curta/longa ⇒ `SpeeduinoProtocolError`; limites de página validados localmente antes de enviar |
| W11-T6 | `write_page_ram_raw`: ECU falsa que "esquece" 1 byte ⇒ `WriteVerifyError` com offset correto; estado local do Co-Pilot **não** atualizado (via `web_app` `apply_*`) |
| W11-T7 | `burn_page_manual`: matriz `confirm` ∈ {True, False, 1, "true", None} × `free_ram` ∈ {None, 0, 249, 250, 760} × idade ∈ {None, 0.5, 2.0, 2.01} × page ∈ {2, 15} × `is_m52_v3`/`och_m52_ok` ⇒ só `confirm is True`, `free ≥ 250`, idade ≤ 2 e (page≠15 ou v3+134) enviam `'b'`; contador de burns do simulador confere; `AUTO_BURN is False` |
| W11-T8 | `write_m52_page15_ram` recusado sem v3/134 (nenhum byte enviado) |
| W11-T9 | `SerialException` em `read`/`write` ⇒ `SpeeduinoDisconnected`, porta fechada, `is_connected False`; `web_app._poll_loop` marca desconectado, desliga auto-apply e sai (incl. 5 falhas consecutivas genéricas) |
| W11-T10 | Endpoints `/api/ve/burn` e `/api/tables/burn`: sem amostra / amostra velha / `free_ram = 0` ⇒ 409; com amostra fresca ≥ 250 e `confirm=true` ⇒ OK |
| W11-T11 | Regressão completa da suíte Co-Pilot + Ondas 1–10 verde |

### 7.3 Bancada (obrigatória)
Script serial contra a ECU real (Ardu-Stim girando a 3000 rpm): quadros com comprimento 0, 600, 0x7200; `'p'` com `len` 300; `'M'` com `len` maior que os dados; `'t'` O2 com `offset` 2000; `'U'` com motor girando ⇒ respostas `0x84`/`0x85`, `secl` não zera, sem perda de sync, tabelas intactas (CRC `'d'` antes/depois). Desconectar o USB com o Co-Pilot em polling ⇒ UI mostra "ECU desconectada" e auto-apply desligado.

## 8. Fora de escopo
- P7 (reset por DTR ao conectar) → Onda 13 (alertas/UX) + recomendação de Reset Control no tune.
- Comandos legados (`comms_legacy.cpp`) — ficam bloqueados após o 1º comando CRC; auditoria dedicada se o coordinator quiser.
- Proxy TCP (`serial_tcp_proxy.py`) → Onda 12.
