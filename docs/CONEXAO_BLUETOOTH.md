# Conexão Bluetooth Estável no macOS — M52 Speeduino (`m52_bt_bridge`)

Guia técnico do diagnóstico e da solução definitiva para usar módulos Bluetooth Classic SPP (HC-05 / HC-06, ex.: `BMW328i`) com a **Speeduino** no **macOS** (validado em **MacBook Air 2018 Intel, macOS 14.8.9 Sonoma**, e compatível com Macs Intel e Apple Silicon) junto ao **TunerStudio MS** e ao **M52 Co-Pilot**, sem depender do cabo USB.

> **Pasta dedicada pronta para uso:** todos os arquivos e scripts de instalação/teste/desinstalação ficam reunidos em [`tools/macos_bluetooth_bridge/`](../tools/macos_bluetooth_bridge/) (veja o [`README.md`](../tools/macos_bluetooth_bridge/README.md) da pasta). Funciona tanto na **Pazi88 MS41 rev 1.3 (ATmega2560)** quanto na futura **Pazi88 3.0B (STM32)** com módulo HC-05/HC-06.

---

## 1. Causa Raiz (Provada Empiricamente no macOS 14.8.9)

O problema **não** é a ECU, nem o firmware `202501.7` (que opera Bluetooth normalmente via `Serial0` a `115200 baud`), nem o módulo HC-05/HC-06 (que funciona no celular). São **três fatores combinados no macOS Sonoma**:

1. **Bug do DriverKit `IOUserBluetoothSerialDriver.dext` (`/dev/cu.<BT>`):**
   - No macOS Sonoma, o driver virtual `/dev/cu.<dispositivo>` retorna `open()` imediatamente (`~4–18 ms`) **sem estabelecer o canal RFCOMM**, entregando um descritor "buraco negro" onde toda leitura estoura timeout com `0 bytes` (`Timeout after:2001ms, Expected bytes:3, bytes read:0`).
   - Clicar em **Esquecer Dispositivo** e parear novamente reinicia momentaneamente o DriverKit — por isso o `Detect` do TunerStudio consegue ler `speeduino 202501` por alguns segundos logo após parear, mas na primeira reabertura de porta o `jSSC` cai com `jssc.SerialPortException: Port not opened`.
   - O driver **Direct Bluetooth** embutido no TunerStudio (`bluecove-2.1.1.jar`) usa uma biblioteca nativa de **2010** (`libbluecove.jnilib`), incompatível com macOS moderno.
2. **Comportamento normal dos Ajustes do macOS (falso alarme):**
   - Para módulos Bluetooth Classic SPP (HC-05/HC-06), o macOS **sempre** mostra "Conectado" por ~2 segundos ao parear e depois volta para **"Não Conectado"**. O canal serial só é aberto sob demanda quando um aplicativo abre a conexão RFCOMM. **Não clique em "Esquecer Dispositivo" nem tente clicar em "Conectar" nos Ajustes do macOS.**
3. **Contenção de cliente único e `Serial0`:**
   - Módulos HC-05/HC-06 aceitam **apenas 1 cliente Bluetooth por vez** (desconecte o celular antes de usar o Mac).
   - Na placa Pazi88 MS41, USB e Bluetooth compartilham `Serial0`: **desplugue o cabo USB** ao usar Bluetooth.

---

## 2. A Solução: Ponte Nativa `IOBluetooth.framework` → TCP `127.0.0.1:2000`

Em vez de passar pelo driver virtual `/dev/cu.*` (DriverKit) e pelo `jSSC`, a ponte nativa [`tools/macos_bluetooth_bridge/m52_bt_bridge.m`](../tools/macos_bluetooth_bridge/m52_bt_bridge.m) usa diretamente o **`IOBluetooth.framework`** da Apple (`openRFCOMMChannelSync` no canal RFCOMM SPP) e expõe um socket loopback local em **`127.0.0.1:2000`** para o driver nativo **`TCP/IP - WiFi driver`** do TunerStudio MS.

### Características de Segurança e Desempenho
- **Bypass completo:** zero `IOUserBluetoothSerialDriver.dext`, zero `/dev/cu.*`, zero `jSSC`/`RXTX`/`BlueCove`.
- **Zero reset da ECU:** Bluetooth não possui linha DTR — mesmo em quedas momentâneas de sinal, o ATmega2560 **nunca reinicia** e o carro não corta.
- **100% transparente e somente loopback:** escuta exclusivamente em `127.0.0.1:2000` e repassa bytes puros sem jamais gerar escrita ou `Burn`.
- **Sob demanda (economia de bateria + convivência com celular):** enquanto o TunerStudio está fechado, a ponte fica **100% ociosa (`0.0% CPU`, ~`3 MB RAM`, Bluetooth fechado)** — seu celular pode conectar normalmente. Ao abrir o TunerStudio, abre o RFCOMM automaticamente; ao fechar o TunerStudio, libera o Bluetooth após `12 s`.
- **Compatível com M52 Co-Pilot (`v2.4.1`):** o plugin usa a `ControllerAccess` API interna do TunerStudio, funcionando exatamente igual sobre TCP/IP ou USB.

### Medição Real na ECU (macOS 14.8.9, `BMW328i`, RSSI `-74 dBm`)
- Abertura RFCOMM direta (`IOBluetooth.framework`, canal `1`, MTU `650 B`): `~2,5 s`
- Handshake `Q`: `speeduino 202501` | `S`: `Speeduino 2025.01.7 M52v3.1-LTPS-AVR`
- Telemetria CRC32 `liveData` (`134 B`): **`50/50` pacotes OK (`100%`), `19,3 Hz`, latência média `51,9 ms`, `0` erros de CRC**

---

## 3. Instalação (1 vez só)

Deixe o módulo Bluetooth pareado nos **Ajustes do Sistema → Bluetooth** (PIN padrão `1234`) — **não precisa estar exibindo "Conectado"** lá. Depois rode:

```bash
./tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command BMW328i 2000
```

Isso compila `m52_bt_bridge` localmente (em `~/Library/Application Support/M52BluetoothBridge/`), grava `~/.m52_bt_bridge.conf` (fora do git) e ativa o `LaunchAgent` `com.m52.btbridge`, que inicia automaticamente sempre que você liga o Mac.

---

## 4. Configuração no TunerStudio MS (1 vez só)

1. Abra o projeto `M52-Speeduino-v3` no **TunerStudio MS**.
2. Vá em **`Communications` → `Settings`** (não use *Detect*).
3. Configure:
   - **Connection Type:** `TCP/IP - WiFi driver`
   - **IP Address:** `127.0.0.1`
   - **Port (`TCP IP Port`):** `2000`
4. Clique em **`Accept`**.
   - *Primeira conexão com a chave ligada:* leva `~2,5 s` para o rádio Bluetooth acordar; se o primeiro `Test Port` expirar em `2 s`, clique novamente ou apenas clique **`Accept`** (o canal já fica aberto por `12 s` e o TunerStudio conecta instantaneamente).
5. Em **`Communications` → `Data Rate`**, deixe em **`15 reads/sec`** (folga confortável dentro dos `~19 Hz` do Bluetooth e ideal para o MacBook Air).

> **Para voltar ao cabo USB temporariamente** (ou usar um gravador para atualizar `.hex`): basta trocar `Connection Type` de volta para `RS232 Serial Interface` (para gravar `.hex` via `avrdude`, nem precisa abrir o TunerStudio).

---

## 5. Diagnóstico e Status

Para testar o serviço e a comunicação CRC32 (somente leitura) a qualquer momento:

```bash
./tools/macos_bluetooth_bridge/status_bluetooth_m52.command
```

Logs e estado em tempo real:
- Log do serviço: `~/.m52copilot/bt_bridge.log`
- Status JSON: `~/.m52copilot/bt_bridge_status.json`
- Configuração local: `~/.m52_bt_bridge.conf`

Para desativar/remover o serviço automático se desejar:
```bash
./tools/macos_bluetooth_bridge/desinstalar_bluetooth_mac.command
```

---

## 6. Compatibilidade com Pazi88 3.0B (STM32) e Outros Macs

- **Pazi88 3.0B / `STM32_mega` com HC-05 / HC-06:** usa exatamente a mesma ponte no Mac (protocolo SPP/RFCOMM + Speeduino CRC32 `115200 baud`). Em placas STM32 com chave física/DIP switch entre USB nativo e FTDI/Serial (`Serial0`), mantenha a chave na posição que roteia o módulo Bluetooth para a UART; se o novo módulo Bluetooth tiver outro nome de pareamento, basta rodar `./tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command <NOVO_NOME> 2000`.
- **Outros Macs (Intel ou Apple Silicon, macOS 12–15+):** basta ter o Xcode Command Line Tools (`xcode-select --install`), parear o módulo HC-05/HC-06 uma vez nos Ajustes do macOS e rodar `instalar_bluetooth_mac.command`.
