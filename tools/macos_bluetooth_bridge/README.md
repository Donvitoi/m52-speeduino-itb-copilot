# Bluetooth Speeduino no macOS (`m52_bt_bridge`)

Solução nativa e definitiva para conectar **TunerStudio MS** (e plugins como o **M52 Co-Pilot**) à **Speeduino** via **Bluetooth Classic SPP (HC-05 / HC-06)** no **macOS** (testada no **MacBook Air 2018 Intel, macOS 14.8.9 Sonoma**, e compatível com Macs Intel e Apple Silicon com Xcode Command Line Tools).

Funciona com qualquer Speeduino que use módulo Bluetooth SPP (HC-05/HC-06 a `115200 baud`), incluindo:
- **Pazi88 BMW MS41 rev 1.3 (ATmega2560)** — testado ao vivo no carro
- **Pazi88 3.0B (STM32)** — mesma arquitetura RFCOMM/SPP e mesmo protocolo CRC32 do TunerStudio *(veja nota sobre STM32 abaixo)*
- Demais placas Speeduino (v0.4, UA4C, NO2C, etc.) com HC-05 / HC-06

---

## Por que o Bluetooth trava no macOS Sonoma sem esta ponte?

No macOS 12–15+, a Apple trocou o driver serial Bluetooth de kernel pelo DriverKit **`IOUserBluetoothSerialDriver.dext`** (`/dev/cu.<dispositivo>`):
1. Abrir `/dev/cu.<BT>` no TunerStudio (`jSSC`) ou em Python (`pyserial`) devolve um descritor "buraco negro" sem levantar o canal RFCOMM — toda leitura estoura timeout com `0 bytes`.
2. Esquecer e re-parear o dispositivo reinicia o DriverKit por alguns segundos (o `Detect` até encontra `speeduino 202501`), mas na reconexão seguinte o `jSSC` cai com `Port not opened`.
3. O driver "Direct Bluetooth" embutido no TunerStudio (`bluecove-2.1.1.jar`) usa uma biblioteca nativa de 2010 incompatível com macOS moderno.
4. **Falso alarme dos Ajustes do macOS:** módulos Classic SPP (HC-05/HC-06) sempre aparecem como *"Não Conectado"* nos Ajustes do Sistema quando nenhum app abriu o RFCOMM. **Não clique em "Esquecer Dispositivo"** por causa disso.

### Como o `m52_bt_bridge` resolve de vez

Em vez de usar `/dev/cu.*` ou `jSSC`, o `m52_bt_bridge.m` abre o canal **RFCOMM** diretamente via **`IOBluetooth.framework`** nativo da Apple e expõe um socket loopback local em **`127.0.0.1:2000`** para o driver **`TCP/IP - WiFi driver`** do TunerStudio:

- **Ultra leve:** binário Objective-C nativo (`~35 KB`), **`0,0% CPU` e `~2,8 MB` RAM** em espera.
- **100% automático:** instalado como `LaunchAgent` do usuário (`com.m52.btbridge`), inicia sozinho ao ligar o Mac.
- **Sob demanda:** com o TunerStudio fechado, mantém o Bluetooth fechado (economiza bateria e deixa seu celular conectar normalmente na ECU); ao abrir o TunerStudio, abre o RFCOMM automaticamente e libera `12 s` após fechar.
- **Zero reset da ECU:** sem linha DTR — o ATmega2560/STM32 não reinicia se houver oscilação momentânea de sinal.
- **Somente loopback (`127.0.0.1`) e transparente:** nunca sintetiza escrita nem `Burn`.

---

## Conteúdo desta pasta

| Arquivo | Função |
| :--- | :--- |
| [`m52_bt_bridge.m`](m52_bt_bridge.m) | Código-fonte nativo Objective-C (`IOBluetooth.framework` RFCOMM ↔ `127.0.0.1:2000`). |
| [`instalar_bluetooth_mac.command`](instalar_bluetooth_mac.command) | Compila e instala o serviço automático (`LaunchAgent`) no macOS. |
| [`status_bluetooth_m52.command`](status_bluetooth_m52.command) | Mostra o status do serviço e executa um teste **somente leitura** (`Q`, `S` e 20 frames CRC32) contra a ECU. |
| [`desinstalar_bluetooth_mac.command`](desinstalar_bluetooth_mac.command) | Para e remove o `LaunchAgent` e o binário instalado (sem apagar o código do repositório). |

---

## Instalação rápida (1 vez só)

### 1. Pré-requisitos no Mac
- Xcode Command Line Tools (`clang`): se ainda não tiver, rode `xcode-select --install`.
- Módulo Bluetooth da ECU **pareado uma única vez** em **Ajustes do Sistema → Bluetooth** (PIN padrão `1234` ou `0000`).
  - *Lembrete:* depois de pareado, é normal aparecer **"Não Conectado"** nos Ajustes. Não precisa clicar em "Conectar" lá.

### 2. Instalar a ponte automática
No Terminal (ou com duplo clique em `instalar_bluetooth_mac.command`, que usa `BMW328i` e porta `2000` por padrão):

```bash
./tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command BMW328i 2000
```

> **Outro nome de módulo Bluetooth?** Troque `BMW328i` pelo nome exato que aparece nos Ajustes de Bluetooth do Mac (ex.: `./tools/macos_bluetooth_bridge/instalar_bluetooth_mac.command HC-05 2000`). O nome e a porta ficam salvos em `~/.m52_bt_bridge.conf` (fora do git).

### 3. Configurar o TunerStudio MS (1 vez só)
1. Abra o projeto no **TunerStudio MS**.
2. Vá em **`Communications` → `Settings`** *(não use Detect)*.
3. Selecione **`Connection Type` → `TCP/IP - WiFi driver`**:
   - **`IP Address`:** `127.0.0.1`
   - **`Port` (`TCP IP Port`):** `2000`
4. Clique em **`Accept`**.
5. Em **`Communications` → `Data Rate`**, deixe em **`15 reads/sec`** (estável em Bluetooth e leve para o MacBook Air).

---

## Uso no dia a dia

1. **Desplugue o cabo USB** da ECU (USB e Bluetooth compartilham a serial na placa).
2. **Desconecte o celular** do Bluetooth da ECU (HC-05/HC-06 aceita apenas 1 cliente por vez).
3. Vire a chave do carro e abra o **TunerStudio MS** — ele conecta automaticamente via `127.0.0.1:2000`.
4. Para testar ou ver a qualidade do sinal (`RSSI`, taxa em `Hz` e latência):
   ```bash
   ./tools/macos_bluetooth_bridge/status_bluetooth_m52.command
   ```

---

## Nota para placa Pazi88 3.0B (STM32)

Esta mesma ponte funciona sem nenhuma alteração de software no Mac com a placa **Pazi88 3.0B / `STM32_mega`** usando HC-05/HC-06:
- Certifique-se de que o módulo HC-05/HC-06 esteja configurado em **`115200 baud`** (padrão Speeduino).
- Nas placas STM32 da Pazi88 que possuem chave/DIP switch entre **USB nativo** e **FTDI/Serial (`Serial0`)**, a chave precisa estar na posição que habilita a UART do módulo Bluetooth (FTDI/Serial), conforme a documentação da placa Pazi88.
- Se o novo módulo Bluetooth tiver outro nome de pareamento, basta rodar novamente `instalar_bluetooth_mac.command <NOVO_NOME> 2000`.

---

## Logs, diagnóstico e desinstalação

- Log do serviço: `~/.m52copilot/bt_bridge.log`
- Status JSON em tempo real: `~/.m52copilot/bt_bridge_status.json`
- Configuração local: `~/.m52_bt_bridge.conf`
- Guia técnico detalhado: [`docs/CONEXAO_BLUETOOTH.md`](../../docs/CONEXAO_BLUETOOTH.md)
- Para remover o serviço automático do Mac:
  ```bash
  ./tools/macos_bluetooth_bridge/desinstalar_bluetooth_mac.command
  ```
