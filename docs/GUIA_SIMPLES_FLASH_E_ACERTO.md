# Guia Simples — Atualização da ECU na Mesa, Primeira Partida e Acerto (M52B28 ITB)

Guia direto ao ponto, sem jargões técnicos, para **baixar o projeto em qualquer notebook (Windows, Mac ou Linux)**, atualizar a ECU **Pazi88 MS41 rev 1.3** para **`Speeduino 2025.01.7 M52 v3`** e dar a primeira partida com segurança. O acerto do mapa está em **[CO_PILOT.md](CO_PILOT.md)**.

> **Nota:** Todas as validações automáticas de firmware, memória (`735 B` livres de SRAM), silício (`simavr`), segurança do catalisador (`Fuel Only 6650/6800 RPM`), `.msq`/`.ini` e Co-Pilot `v2.4.1` são executadas antes da publicação via `python3 scripts/preflight_car_check.py`. No notebook da oficina (Mac/Windows/Linux), confirme a integridade dos arquivos baixados com `shasum -a 256 -c SHA256SUMS.txt` (do pacote de release) ou `shasum -a 256 -c dist/RELEASE_SHA256.txt` (no repositório completo) antes de carregar na ECU.  
> *(Para a referência técnica completa de engenharia, consulte [KOEO_ZERO_STIM_CHECKLIST.md](KOEO_ZERO_STIM_CHECKLIST.md).)*

---

## Parte 1 — Como baixar no notebook da oficina (Windows, Mac ou Linux)

### Opção A — Baixar o pacote pronto `M52-Kit.zip` (mais fácil)
1. Acesse no navegador: **`https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest`**
2. Baixe **`M52-Kit.zip`** (já traz o plugin, `.ini`, mapas, firmware, dashboard leve, scripts do Mac e guias organizados em pastas).
3. Extraia o arquivo `.zip` em uma pasta simples (ex.: `Área de Trabalho/M52-Kit`).
4. Abra o **`LEIA-ME.txt`** dentro da pasta extraída. *(Vindo da `v4.3.0`, atualize apenas `.jar`, `.ini` e Stage B — não precisa regravar o `.hex`.)*

### Opção B — Com Git instalado
```bash
git clone https://github.com/Donvitoi/m52-speeduino-itb-copilot.git
cd m52-speeduino-itb-copilot
```

### Os 5 arquivos prontos que você vai usar
Guarde uma cópia de backup do seu projeto/mapa atual do TunerStudio antes de começar. Você vai usar estes arquivos prontos no repositório:

| Arquivo | Para que serve |
| :--- | :--- |
| **`dist/speeduino_m52_202501.7_pazi88.hex`** | Firmware **FW v3.1 (`M52v3.1-LTPS-AVR`)** para gravar na ECU via SpeedyLoader (`SHA-256: 137309df...`) — **obrigatório regravar para usar Stage B v3 e `ADCFILTER_TPS = 8`** |
| **`dist/speeduino_m52_adv.ini`** | Definição atualizada do projeto no TunerStudio (Page 15 M52, `m52FwTarget`, preset 1-clique `ODG Dakar (0.2-4.8V = 8.6-17.3 AFR)` e `blockingFactor = 121` / `tableBlockingFactor = 64`) |
| **`dist/M52_StageA_ReadyToRun.msq`** | **Mapa fallback Stage A v3.0 (MAP)** — `reqFuel = 13.4 ms`, VE física (`27–106%`), `NEW_R2` (`600..6800 RPM`), baro unificado `70..112 kPa` e `afrProtect` ativo |
| **`tunerstudio/M52-CoPilot.jar`** | **Plugin M52 Co-Pilot v2.4.1** para o TunerStudio (acerto ao vivo em RAM, botão manual `Gravar na ECU (Burn)`, folha `Ajustes` `103/106 °C`, `Fluidez` `Economia 8 fps (carro)` / `15` / `30 fps`, otimizado para MacBook Air, backup `ve_good_<fp>.bin` e kill-switch `ESPAÇO`) |
| **`dist/M52_StageB_ITB_Blended.msq`** | **Mapa ITB Stage B v3.1 (MAP + TPS)** — `reqFuel = 13.4 ms`, novos eixos (`load 44`, `rpm 1500/2100`), VE ajustada em 28–29/12 (`cw >= 8 / >= 20`, `CV wRMSE = 3,71%`, `CV wMAE = 2,67%`, `MAE in-sample = 1,95%`), rampa Lambda, ignição de cruzeiro (`WOT <= 28°`), AE/DFCO e partida/lenta. Partes individuais em `tunes/stage_b_v31_parts/` e rollback em `tunes/M52_StageB_2026-12-29_usuario.msq`. |

> **ATENÇÃO (`reqFuel = 13.4 ms`):** a ECU só aplica o novo `reqFuel` depois de **reiniciar (desligar a chave)**. Sempre carregue o mapa **com o motor parado**, clique em **Burn**, **desligue a chave por 5 segundos e ligue novamente**, e confirme **`Required Fuel = 13.4 ms`** e **`m52FwTarget = M52v3.1-LTPS-AVR`** antes de dar partida (nunca carregue em cima do mapa antigo com o motor ligado — a VE foi dividida por 2!).
>
> **ATENÇÃO — Viagem à praia / nível do mar (`~101 kPa`):** com os bicos atuais (`Bosch 0 280 156 052 @ 5 bar`, `dutyLim = 85%`) no E100, **São Paulo quente (`92 kPa, 28 °C`) é seguro até `6.800 RPM`** *(abaixo de ~15 °C em SP, `dutyLim = 85%` já atua acima de `~5.900 RPM` — não passe de `5.900 RPM` em WOT)*, mas **no nível do mar** mantenha o pé embaixo (WOT) em **no máximo `5.500 RPM` (`25 °C`)** ou **`5.200–5.300 RPM` (`15 °C`)**. Como o corte está em modo **`Coolant based`** (que ignora `HardRevLim`), antes de viajar reduza os **4 primeiros valores de `coolantProtRPM`** (`0–98 °C`) de `6800` para **`5500`** (`5300` no frio) **e** `SoftRevLim` para **`5300`** (`5100` no frio; `+50 RPM` fino) e clique em **Burn**. **Nunca** suba `dutyLim` acima de `85%`.
>
> **Nota futura (sensor Flex Fuel):** `flexEnabled` está **`"Off"`**; `flexFuelAdj` (`[100, 108, 117, 128, 141, 157]`), `flexAdvAdj` (**zerado em `0°`** para não somar `+10°` sobre o ponto de E100) e `fuelTempTable` (**neutralizada em `100%`** com bins `[0..100 °C]`) já foram saneados nos `.msq`. Quando instalar e ligar o sensor Flex no futuro: (1) volte **`reqFuel` de `13.4` para `8.5 ms`** (base E0, a VE não muda), (2) **multiplique `taeRates` por `1,57`** (o AE tradicional escala com `reqFuel`), e (3) confirme `flexAdvAdj` / `fuelTempTable` antes de puxar forte.

---

## Parte 2 — Passo a Passo da Atualização e Primeira Partida

### PASSO 1 — Atualizar a ECU na mesa (só no cabo USB)
1. Deixe a ECU **totalmente solta do carro**: chicote principal desconectado **e** conector da wideband desconectado.
   - *Por quê?* Evita retorno de tensão (*back-powering*) ou diferença de terra entre a wideband e os `5 V` da USB, além de não aquecer a sonda lambda à toa.
2. Plugue **apenas o cabo USB** da ECU no notebook.
3. Abra o **SpeedyLoader**:
   - Clique em carregar arquivo local (**Choose local file**).
   - Selecione **`dist/speeduino_m52_202501.7_pazi88.hex`**.
   - Selecione a porta USB da ECU e clique para gravar, aguardando terminar **100%** sem erros.
4. Feche o SpeedyLoader e abra o **TunerStudio**.
5. Atualize o arquivo INI do projeto (*Project* → *Project Properties* → *ECU Definition* → *Other*) selecionando **`dist/speeduino_m52_adv.ini`**, e em *Project Properties* → *Settings* confirme que **`MSDROID_COMPAT` está desativado** (mantém CRC-32 na USB).
6. Conecte na ECU e confirme **no topo (barra de título) do TunerStudio** que aparece **`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`** *(como a assinatura base continua `"speeduino 202501"`, só carregue o Stage B depois de ver `M52v3.1-LTPS-AVR` na barra de título!)*.
   - *(Na mesa, sem `12 V` do carro, é normal bateria e sensores aparecerem zerados ou oscilando — ignore isso nesta etapa.)*
7. Recalibre a sonda wideband em *Tools* → *Calibrate AFR Table* usando o preset 1-clique **`ODG Dakar (0.2-4.8V = 8.6-17.3 AFR)`** → clique em **Write to Controller**.
8. Carregue o mapa: *File* → *Load Tune (MSQ)* → selecione **`dist/M52_StageB_ITB_Blended.msq`** (ou o fallback **`dist/M52_StageA_ReadyToRun.msq`**) → clique em **Burn**.
9. **Teste rápido de memória (e carga do `reqFuel = 13.4 ms`):** desconecte o cabo USB (ou desligue a chave no carro), conte **10 segundos**, conecte de novo e abra o TunerStudio. Confirme que continuou **`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`** e **`Required Fuel = 13.4 ms`** sem mensagens de erro.

> **Deu erro na gravação ou não apareceu `2025.01.7`?** Repita o item 3 antes de levar a ECU para o carro.

---

### PASSO 2 — Preparar o carro com segurança (CHAVE DESLIGADA)
Com a **chave fora do contato**:
1. Carro em local ventilado, câmbio em **Neutro**, freio de mão puxado, bateria boa (`>= 12,2 V`) e extintor por perto.
2. **Desplugue as 6 bobinas** (ou tire o fusível/relé de alimentação das bobinas).
   - *Motivo:* impede queimar alguma bobina se houver qualquer anomalia elétrica na primeira ligação.
3. **Retire o fusível `#18` (15 A) da bomba de combustível.**
   - *Motivo:* impede encharcar cilindros e catalisador de etanol enquanto conferimos os sensores.
4. Agora **plugue o chicote principal na ECU e o conector da wideband**.

---

### PASSO 3 — Conferir os sensores com a chave ligada (NÃO dê partida)
Gire a chave até acender o painel (estágio II), conecte o TunerStudio e cheque estes **6 pontos**:
- [ ] **Versão:** aparece **`Speeduino 2025.01.7`** sem avisos de incompatibilidade.
- [ ] **Bateria:** entre **`12,0 V` e `12,8 V`**.
- [ ] **Água (`CLT`) e Ar (`IAT`):** próximos da temperatura ambiente (ex.: `20–35 °C`, nunca `-40 °C`).
- [ ] **Pressão (`MAP` e `Baro`):** os dois marcando quase igual (**~`91–92 kPa`** em SP, diferença máxima de `5 kPa`).
- [ ] **Acelerador (`TPS`):** solto = **`0%`**, pé no fundo = **`100%`**, subindo e descendo liso.
- [ ] **Motor parado:** `RPM = 0` e tempo de injeção (`PW`) = **`0,0 ms`** (bicos totalmente quietos).

> **Algum item ficou errado?** Desligue a chave e resolva antes de avançar.

---

### PASSO 4 — Teste rápido de arranque "a seco" (3 segundos)
Ainda **sem bobinas** e **sem o fusível `#18` da bomba**:
1. Dê partida por **3 a 5 segundos** olhando o TunerStudio.
2. **Precisa acontecer:** o RPM sobe para **`~180–260 RPM`**, a luz de **Sync** fica verde e o contador de perda de sinal (`Sync Loss`) permanece em **`0`**.

> **Não marcou RPM ou subiu `Sync Loss`?** Pare aqui e verifique o sensor de rotação antes de religar bobinas/bomba.

---

### PASSO 5 — Religar bobinas (teste de calor) e bomba (teste de vazamento)
1. **Desligue a chave.**
2. **Plugue as 6 bobinas** (mantenha o fusível `#18` da bomba **ainda fora**).
3. Ligue a chave (sem dar partida) por **30 segundos** e coloque a mão nas 6 bobinas:
   - **Alguma bobina esquentou?** **DESLIGUE A CHAVE NA HORA!**
   - **Todas frias?** Perfeito — desligue a chave.
4. **Recoloque o fusível `#18` (15 A) da bomba.**
5. Ligue a chave (a bomba vai pressurizar por ~2 s) e confira visualmente e pelo cheiro na flauta e bicos: **zero vazamento de combustível**.

---

### PASSO 6 — Primeira partida e vigia da temperatura
1. Dê a partida e confira imediatamente:
   - **Luz do óleo** apagou em menos de **2 segundos**.
   - Motor liso nos 6 cilindros, bateria em **`13,4–14,3 V`**, sem cheiro forte de etanol cru.
2. **ATENÇÃO MÁXIMA À TEMPERATURA DA ÁGUA (`CLT`):** deixe aquecer na lenta acompanhando na tela.
   - **Normal:** estabilizar em **até `96 °C`** com a ventoinha atuando.
      - **Bateu `100 °C`:** aviso imediato na tela — não acelere e verifique se a ventoinha armou.
   - **Bateu `103 °C`:** aprendizado do Co-Pilot pausa (padrão configurável em **Ajustes**) — **pare em local seguro**; se não cair na lenta, desligue o motor!
   - **Bateu `106 °C` (`STOP` crítico):** **DESLIGUE O MOTOR IMEDIATAMENTE** em parada segura *(jamais desligue a chave andando!)*

---

### PASSO 7 — Acertar o mapa
Daqui em diante o acerto é feito dentro do TunerStudio com o **M52 Co-Pilot v2.4.1** (`tunerstudio/M52-CoPilot.jar`), usando o menu **`M52 Acerto`** no `.ini` atualizado e acompanhando a evolução em **[MAPA_DE_PROGRESSO.md](MAPA_DE_PROGRESSO.md)**. Para instabilidade USB ou quedas com reboot DTR, consulte **[CONEXAO_USB.md](CONEXAO_USB.md)**; para reduzir aquecimento e CPU no Mac (incluindo o dashboard opcional [`M52_Eco.dash`](../tunerstudio/dashboards/M52_Eco.dash)), veja **[DESEMPENHO_MAC.md](DESEMPENHO_MAC.md)**.

- Primeiro confirme lenta estável, nível de água completado/sangrado (estava ~3 dedos abaixo) e `CLT <= 96 °C`.
- Se já tem um `M52_StageB_ITB_Blended.msq` baixado antes de 29/12/2026, **apague-o** — use exclusivamente o Stage B v3.1 (`reqFuel = 13.4 ms`, eixos pares `10..100 %Load`) junto com o FW v3.1 (`M52v3.1-LTPS-AVR`).
- Mantenha **`X-Tau` desligado** na Rev 1.3 (ATmega2560).

---

## Protocolo de Emergência — Piloto Solo

Regras obrigatórias ao rodar sem passageiro na BMW E36 (M52B28 ITB):

1. **Desarme imediato com `ESPAÇO`:** a barra de espaço desarma o acerto ao vivo do Co-Pilot instantaneamente em qualquer aba ou janela de ajuste (`Sheet` aberto), sem precisar usar o mouse.
2. **Burn estritamente manual:** mantenha **Auto-Burn** e **Burn on Close** desativados no TunerStudio (`auto_burn = False`). Nunca faça Burn com o carro em movimento; grave apenas parado, em marcha lenta estável ou KOEO (confira `freeRAM >= 250 B` no próprio TunerStudio; o plugin não monitora `freeRAM`).
3. **Arrefecimento ramificado (aviso em `100 °C`, pausa em `103 °C`, alarme crítico `STOP` em `106 °C`):**
   - **`CLT >= 100 °C`:** aviso imediato na tela. Alivie o acelerador e fique atento (a própria ECU já reduz o corte a partir de `98 °C` via `coolantProtRPM`).
   - **`CLT >= 103 °C` (padrão de pausa do Co-Pilot, configurável em **Ajustes**):** o aprendizado pausa automaticamente. Ligue o aquecedor da cabine no máximo (ventilador no talo) e prepare uma parada segura; mantenha em lenta por `10–20 s` somente se estiver caindo com a ventoinha atuando, caso contrário desligue o motor (**nunca abra a tampa do reservatório quente**).
   - **`CLT >= 106 °C` (`STOP` crítico):** alivie a carga, alcance o primeiro recuo seguro e desligue o motor imediatamente — **jamais gire a chave para OFF com o carro em movimento** (na E36 a trava mecânica de direção pode travar o volante, além de perder servo-freio e direção hidráulica).
4. **Reversão segura (`Desfazer` / `Ctrl+Z` ou recarga do mapa base):** só execute reversões de mapa ou recarga de `.msq` com o carro completamente parado (preferencialmente com motor desligado em `0 RPM` / KOEO).
