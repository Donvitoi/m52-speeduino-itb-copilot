# Spec — `w12_serial_tcp_proxy` (Onda 12/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES** — `copilot/serial_tcp_proxy.py` (principal) e `copilot/web_app.py` (só o callback de falha, §3.3). Firmware: nenhum.
**Base:** HEAD `a34eb5a` (Onda 11). Invariantes de campanha: `auto_burn = False`; Modo 1 é **passivo** (o Co-Pilot não escreve); proxy só em `127.0.0.1`.

---

## 1. Contexto
Modo 1 = proxy TCP `127.0.0.1:2000` ↔ serial da ECU para o **TunerStudio** (incl. VE Analyze Live / preset VEAL, `tunerstudio/veal_m52_preset.json`) — um único cliente TS —, com o Co-Pilot farejando passivamente os quadros CRC32 de LiveData. O protocolo Speeduino é **requisição/resposta sem número de sequência**: quem lê a próxima resposta da serial a recebe.

## 2. Achados (`copilot/serial_tcp_proxy.py`)

| ID | Linha | Sev. | Achado |
|---|---|---|---|
| **X1** | `start()` L106–111, `_handle_client` L124–186 | **Crítica (RAM/EEPROM)** | `asyncio.start_server` aceita **N clientes simultâneos**; cada um cria seu próprio `pump_serial_to_tcp` lendo a **mesma** porta serial. Respostas da ECU são entregues a quem ler primeiro (bytes até divididos entre clientes) e quadros de clientes diferentes são intercalados na serial. Uma resposta de `'p'` entregue ao cliente errado pode virar `'M'` de volta com dados alheios e depois `'b'` ⇒ **corrupção de RAM/EEPROM da ECU**. |
| **X2** | `_handle_client` L128–143 | Alta | Bytes que chegaram da ECU **sem cliente conectado** (resposta atrasada do último comando do TS que caiu) ficam no buffer do SO e são entregues ao **próximo** cliente como se fossem resposta do seu 1º comando. |
| **X3** | `stop()` L113–122 | **Alta (deadlock)** | Fecha o servidor e a serial mas não fecha/cancela os handlers ativos; `Server.wait_closed()` (Python ≥ 3.12) espera todas as conexões ⇒ `disconnect()`/`set_mode()` do `web_app` (sob `_op_lock`) **trava** enquanto o TS estiver conectado. Se não travar, o handler fica vivo: lê do TS e descarta (serial `None`), o pump gira em `sleep(0.02)` para sempre. |
| **X4** | `_read_avail` L132–136, `_write_ser` L165–169 | Alta | Queda do USB: `SerialException` mata o pump silenciosamente (exceção engolida no `finally`), o TS fica sem respostas, `is_running` continua `True`, o `web_app` segue "conectado". `assert self._ser is not None` na thread falha se `stop()` correr em paralelo. |
| **X5** | `_CRCSniffer.feed_*` L36–74 | Média | Em CRC inválido descarta o quadro **inteiro** (`del buf[:total]`) em vez de deslizar 1 byte ⇒ pode engolir quadros válidos que começam dentro do lixo (perde sincronismo). Sem teto explícito de buffer. |
| **X6** | `feed_ecu_rx` L60–74 | Média | Pareamento FIFO requisição→resposta sem checagem de comprimento: qualquer resposta `RC_OK` ≥ 131 B pareada com um `'A'`/`'r'` é decodificada como LiveData (p.ex. após uma requisição sem resposta, um bloco `'p'` vira "telemetria") ⇒ amostras-lixo no motor de análise do Co-Pilot. |
| X7 | `_handle_client` | Baixa | Sem `TCP_NODELAY` no loopback: Nagle + ACK atrasado podem somar ~40 ms por troca curta (TS mais lento, timeouts marginais). |

Auditado **sem defeito**: bind padrão `127.0.0.1` (não exposto à LAN); repasse **byte a byte sem alteração** do fluxo TS↔ECU (o sniffer só lê cópias); `_ser_lock` serializa leitura/escrita na mesma porta; caminho `sim://` processa quadros parciais no simulador; Modo 1 × Modo 2 são mutuamente exclusivos no `web_app` (`set_mode`/`connect` chamam `disconnect()` sob `_op_lock`; todos os endpoints de escrita exigem `mode == 2`). Reset por DTR ao abrir a serial: ver P7 da Onda 11 (Onda 13).

---

## 3. Mudanças exatas — `avr-coder`

### 3.1 `SerialTCPProxy`
1. **Estado novo** em `__init__`: `self._client_writer: Optional[asyncio.StreamWriter] = None`, `self._client_task: Optional[asyncio.Task] = None`, `self._stopping = False`, `self.rejected_clients = 0`, `self.last_error: Optional[str] = None`, parâmetro `on_error: Optional[Callable[[str], None]] = None`.
2. **Bind**: recusar `host` diferente de `"127.0.0.1"`/`"localhost"` (`ValueError`) — invariante de exposição.
3. **X1 — cliente exclusivo** no início de `_handle_client`:
```python
        if self._stopping or self._client_writer is not None:
            self.rejected_clients += 1
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
            return
        self._client_writer = writer
        self._client_task = asyncio.current_task()
        self.active_clients = 1
```
   (`active_clients` passa a ser 0/1; no `finally`: zerar `_client_writer`, `_client_task`, `active_clients = 0`.)
4. **X7** logo após aceitar: `sock = writer.get_extra_info("socket"); if sock is not None: sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)` (em `try`).
5. **X2** antes de iniciar o pump (porta real): sob `_ser_lock`, `self._ser.reset_input_buffer()`; simulador: `self.sim_ecu._rx_buf.clear()` via método público novo `SimulatedSpeeduinoECU.reset_rx()` (adicionar em `speeduino_protocol.py`, 2 linhas, sob o lock do simulador).
6. **X4 — falha de porta**: `_read_avail`/`_write_ser` retornam/abortam limpo se `self._ser is None` ou `self._stopping` (sem `assert`); `serial.SerialException`/`OSError` (exceto `TimeoutError`) em qualquer um ⇒ `self._on_serial_fault(exc)`:
```python
    def _on_serial_fault(self, exc: BaseException) -> None:
        self.last_error = f"ECU serial lost: {type(exc).__name__}: {exc}"
        if self.on_error is not None:
            try: self.on_error(self.last_error)
            except Exception: pass
```
   e encerrar a sessão do cliente (`stop_evt.set()`); o pump deve capturar a exceção (não morrer silenciosamente).
7. **X3 — `stop()` ordenado e com prazo**:
```python
    async def stop(self) -> None:
        self._stopping = True
        if self._server is not None:
            self._server.close()                       # stop accepting
        task, writer = self._client_task, self._client_writer
        if writer is not None:
            try: writer.close()
            except Exception: pass
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.wait({task}, timeout=2.0)
        if self._server is not None:
            try: await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            except (asyncio.TimeoutError, Exception): pass
            self._server = None
        with self._ser_lock:
            if self._ser is not None:
                try: self._ser.close()
                finally: self._ser = None
```
   (`start()` zera `_stopping`.) `stop()` deve retornar em ≤ 5 s em qualquer estado.

### 3.2 `_CRCSniffer`
1. **X5**: em CRC inválido, `del buf[:1]` e `continue` (deslizar), nos dois sentidos; teto `MAX_SNIFF_BUF = 16384` — se excedido, manter só os últimos `4102` bytes.
2. **X6**: guardar o pedido completo relevante (`payload[:7]`) e decodificar LiveData **somente** se:
   - pedido `'A'` e `len(payload) in (131, 135)`; **ou**
   - pedido `'r'` com `cmd[2] == 0x30`, `offset == 0` (`<H` em `cmd[3:5]`), `length in (130, 134)` (`<H` em `cmd[5:7]`) e `len(payload) == 1 + length`.
   Qualquer outra combinação ⇒ não decodifica. Resposta sem pedido pendente ⇒ não decodifica. O fluxo repassado ao TS **não** depende do sniffer.

### 3.3 `copilot/web_app.py` (mínimo)
- Ao criar o proxy (L455–460) passar `on_error=self._on_proxy_error`.
- `_on_proxy_error(msg)`: `self.last_error = msg`; `self.connected = False`; agendar `broadcast()` (`asyncio.get_running_loop().call_soon(...)`/`create_task` — o callback roda no loop do proxy). Não reabre a porta automaticamente (invariante: só abrir serial por pedido do usuário).
- `get_status()["tcp_proxy"]` acrescenta `rejected_clients` e `last_error`.

### 3.4 Não tocar
Firmware, `speeduino_protocol.py` (exceto `reset_rx()` do simulador), decoder de LiveData, motor/otimizador, endpoints de escrita (já exigem Modo 2).

---

## 4. Invariantes

- **W12-I1 (transparência)** Para o cliente conectado, a sequência de bytes TS→ECU e ECU→TS é entregue **íntegra, sem perda, sem reordenação e sem inserção**, para qualquer fragmentação TCP/serial (o proxy não reenquadra nem filtra).
- **W12-I2 (exclusividade)** No máximo **um** cliente TCP ativo; conexões adicionais são fechadas imediatamente sem tocar a serial (`rejected_clients++`). Nunca há dois leitores/escritores da porta.
- **W12-I3** Ao iniciar uma sessão de cliente, nenhum byte recebido da ECU antes da conexão é entregue a ele.
- **W12-I4** `stop()` termina em ≤ 5 s com cliente conectado, ocioso, travado (sem ler) ou com a serial já caída; nenhuma task/threads órfã escreve na serial depois.
- **W12-I5** Falha física da serial ⇒ sessão do cliente encerrada, `last_error` preenchido, `web_app.connected = False`; sem reabertura automática.
- **W12-I6** O sniffer só emite amostras para respostas de LiveData com pedido e comprimento compatíveis; nunca bloqueia nem altera o repasse; buffers ≤ 16 KiB.
- **W12-I7** Bind só em loopback; Modo 1 nunca escreve na ECU por iniciativa do Co-Pilot (escritas só do TS do usuário).

## 5. Orçamento
Sem impacto em firmware. Python: O(1) por chunk; latência reduzida com `TCP_NODELAY`.

---

## 6. Testes obrigatórios — `sil-eng` (lista fechada, `tests/test_copilot_suite.py`, Gate 3)
Usar `FakeSerial` em memória (nenhuma porta física) injetada via monkeypatch de `open_safe_serial`, servidor em `tcp_port=0`.

| ID | Cenário | Critério |
|---|---|---|
| W12-T1 | Transparência: 200 sessões com fluxos aleatórios (bytes de quadro e lixo, 1..5000 B) fragmentados aleatoriamente nos dois sentidos | bytes recebidos == enviados (W12-I1), inclusive com sniffer ativo |
| W12-T2 | Segundo cliente conecta durante sessão ativa | fechado imediatamente; nenhum byte dele chega à serial; 1º cliente intacto; `rejected_clients == 1` |
| W12-T3 | Bytes "atrasados" injetados na FakeSerial entre sessões | 2º cliente não os recebe (W12-I3) |
| W12-T4 | `stop()` com cliente conectado ativo, ocioso, que não lê (buffer TCP cheio) e com serial já caída | retorna ≤ 5 s; task do cliente encerrada; serial fechada; nenhuma escrita posterior |
| W12-T5 | `SerialException` no meio de leitura e de escrita | sessão encerrada, `last_error` preenchido, `on_error` chamado 1×; `web_app` (Modo 1) com `connected False` |
| W12-T6 | Sniffer: lixo + quadro com CRC ruim contendo um quadro válido dentro; respostas sem pedido; `'p'` ≥ 131 B pareado após pedido sem resposta; `'r'` com offset ≠ 0 ou length ≠ 130/134 | só os LiveData legítimos geram amostra; buffers ≤ 16 KiB sob 10 MB de lixo |
| W12-T7 | Bind com `host="0.0.0.0"` | `ValueError` |
| W12-T8 | Modo 1 conectado: todos os endpoints de escrita/burn do `web_app` | HTTP 400/409; contador de escritas da ECU simulada inalterado |
| W12-T9 | Regressão Co-Pilot + Ondas 1–11 | verde |

### Bancada
TS conectado via `127.0.0.1:2000` à ECU real com Ardu-Stim: abrir 2ª instância do TS ⇒ recusada, 1ª segue normal; desligar o TS no meio de uma leitura de página e reconectar ⇒ handshake limpo; desconectar o USB ⇒ UI do Co-Pilot "desconectado" e `stop()` imediato.

## 7. Fora de escopo
- Arbitragem multi-cliente por quadro (fila de transações) — desnecessária para um único TS; reavaliar só se surgir 2º cliente legítimo.
- Reset por DTR (P7 da Onda 11) → Onda 13.
