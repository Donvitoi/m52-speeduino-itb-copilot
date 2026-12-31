# Diagnóstico e Estabilização da Conexão USB / Serial

## 1. O que aconteceu nas 3 quedas de 28–29/12/2026

No log [`2026-12-28_23.12.28.mlg`](../logs_and_tunes/M52-Speeduino-v3/DataLogs/2026-12-28_23.12.28.mlg) (65,9 min com motor ligado, `FW Speeduino 2025.01.7 M52v3.1-LTPS-AVR`), ocorreram **3 quedas com o carro andando**:

| Queda | Tempo no log | Horário aprox. (BRT) | Duração do corte | Antes da queda | Primeiro frame pós-reconexão |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | `t = 2943.3 s` | `00:01:31` | `29.5 s` | `13.6–14.0 V`, `851–956 loops/s`, `Sync Loss` estável | `SecL = 0`, `Loops/s = 0`, `Gammae ≈ 120%` (ASE) |
| **2** | `t = 3245.2 s` | `00:06:33` | `41.7 s` | `13.6–14.0 V`, `851–956 loops/s`, `Sync Loss` estável | `SecL = 0`, `Loops/s = 0`, `Gammae ≈ 120%` (ASE) |
| **3** | `t = 4453.9 s` | `00:26:42` | `59.7 s` | `13.6–14.0 V`, `851–956 loops/s`, `Sync Loss` estável | `SecL = 0`, `Loops/s = 0`, `Gammae ≈ 120%` (ASE) |

**Conclusão:** não foi queda de tensão (*brownout*) nem travamento de firmware. Existem **dois problemas distintos**:

1. **Queda do link USB durante o uso:** a porta serial morreu com o motor ligado (causa ainda desconhecida até coletarmos o log USB do macOS — pode ser cabo, hub, EMI, economia de energia do Mac ou chip USB-serial). A mesma assinatura já havia ocorrido em 24/12 com FW v3.0 (`38.6 s`), porém a taxa subiu (`1/~230 min` → `3/66 min`).
2. **Reabrir a porta USB reinicia a ECU via linha DTR:** no primeiro frame após cada reconexão, `SecL = 0` e `ASE` ativo provam que o ATmega2560 reiniciou `< ~1 s` antes. Isso corta o motor brevemente e **apaga alterações de VE ainda não gravadas com Burn**.

## 2. Auditoria de Recuperação Serial no Firmware (`M52_ADV_FORK`)

O modelo **em Python do código-fonte** (não do binário compilado) da máquina de estados de [`speeduino-m52-adv/speeduino/comms.cpp`](../speeduino-m52-adv/speeduino/comms.cpp) (`serialReceive()`) foi auditado em [`tests/test_serial_recovery.py`](../tests/test_serial_recovery.py):

- **Modo CRC32 (`msEnvelope_1.0`, ativo após o primeiro pacote CRC32 válido):** remover, duplicar ou inserir 1 byte em **qualquer** posição de requisições `r`, `p`, `M` ou `b` nunca trava o parser. O firmware descarta via `RANGE_ERR`, `CRC_ERR` ou `SERIAL_TIMEOUT = 400 ms`, limpa o buffer RX e volta a aceitar requisições válidas em **`<= 1 s`**.
- **Limitação conhecida (janela pré-CRC32, logo após boot / reset DTR):** enquanto `allow_legacy` ainda está ativo (`BIT_STATUS4_ALLOW_LEGACY_COMMS`), [`comms_legacy.cpp:58`](../speeduino-m52-adv/speeduino/comms_legacy.cpp) reinicia `serialReceiveStartTime = millis()` a cada chamada e **não possui timeout** para bytes `a`, `d`, `E`, `p` ou `r` (que aguardam `2` ou `6` bytes para concluir). O teste em `tests/test_serial_recovery.py` documenta esse comportamento para um firmware futuro (o `.hex` de produção permanece congelado). **Importante:** essa janela **não explica** as 3 quedas com o carro andando, pois o modo legado já havia sido bloqueado após o handshake inicial.

**Sobre a causa das quedas:** pode estar no lado físico USB (cabo, hub, EMI), no sistema operacional/energia do Mac **ou no próprio TunerStudio**. Os logs do macOS e do TunerStudio coletados abaixo ajudam a separar essas causas.

## 3. Como Resolver o Reset por DTR (Hardware)

O parâmetro `resetControl = "Serial Command"` no TunerStudio **só impede o reset** se existir a ligação física entre **`D43`** do Mega e o pino **`RESET`**. Escolha uma das duas opções:

- **Opção A (definitiva):** instalar o jumper/fio `D43 → RESET` conforme documentação do Speeduino / Pazi88.
- **Opção B (simples e reversível):** colocar um capacitor eletrolítico de **`10 µF`** entre **`RESET (+)` e `GND (-)`** na placa/Mega enquanto usa o carro.
  - **Importante:** **remova** o capacitor `10 µF` quando for gravar novo firmware (`.hex`), pois o gravador precisa do pulso de reset.

## 4. Boas Práticas Físicas de Cabo e Mac

- **Cabo USB curto e blindado** com núcleo de **ferrite** nas duas pontas.
- **Direto na porta do Mac**, **sem hub USB** e sem adaptadores em cascata (evitar compartilhar com carregadores automotivos ruidosos).
- Afastar o cabo USB de bobinas, cabos de vela e chicote principal.
- No macOS, desativar repouso de tela/USB durante o acerto (ou rodar com carregador conectado).

> **Alternativa sem cabo no macOS (sem reset DTR):** se quiser eliminar o cabo USB no carro usando o módulo Bluetooth HC-05/HC-06 da placa (Pazi88 MS41 ou 3.0B STM32), use a ponte nativa em [`tools/macos_bluetooth_bridge/`](../tools/macos_bluetooth_bridge/) — veja o guia completo em [`CONEXAO_BLUETOOTH.md`](CONEXAO_BLUETOOTH.md).

## 5. Como Coletar o Diagnóstico no Mac (Somente Leitura)

> **Atenção:** o arquivo ZIP de diagnóstico contém o nome do computador e o identificador da porta serial USB — não publique esse arquivo.

Antes de trocar o cabo ou após uma nova queda, execute no Terminal do Mac dentro da pasta do repositório:

```bash
chmod +x tools/diagnostico_conexao_mac.command
./tools/diagnostico_conexao_mac.command "2026-12-28 23:10:00" "2026-12-29 00:40:00"
```

O script **não altera nada** no Mac nem na ECU. Ele salva um `.zip` na Mesa (`~/Desktop/m52_diagnostico_usb_*.zip`) contendo:
- portas `/dev/cu.*` e `/dev/tty.*`;
- árvore USB (`ioreg -p IOUSB`);
- logs de sistema macOS (`log show`) filtrando USB/Serial/FTDI/CH340/CDC na janela escolhida;
- estado/log de energia (`pmset -g log`);
- `~/.m52copilot/copilot_session.log` (agora com linhas `[DROP]` e `[RECONNECT]` no Co-Pilot v2.4.0);
- cauda dos logs `TunerStudioAppDebug*`.

Se ocorrer uma queda nova, passe a janela de horário dela como argumentos (`"AAAA-MM-DD HH:MM:SS" "AAAA-MM-DD HH:MM:SS"`).

## 6. O que o M52 Co-Pilot v2.4.0 Faz Agora

- Registra linhas **`[DROP]`** e **`[RECONNECT]`** em `~/.m52copilot/copilot_session.log` com horário, duração, `SecL` antes/depois, flag de reboot, `RPM`, tensão `V` e segundos desde a última escrita.
- Salva a última VE boa em `~/.m52copilot/` atomicamente (a cada `<= 2 s`) e, se a ECU reiniciar ou perder RAM, oferece restauração em 1 clique (**`"Restaurar N células"`**) com leitura de conferência.
- Em gaps `> 1.5 s` **sem reboot**, pode rearmar o aprendizado após reconferir a tabela (configurável em **Ajustes**). **Após reboot, nunca rearma sozinho.**
