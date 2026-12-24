# Guia Simples — Atualização da ECU na Mesa, Primeira Partida e Acerto (M52B28 ITB)

Guia direto ao ponto, sem jargões técnicos, para **baixar o projeto em qualquer notebook (Windows, Mac ou Linux)**, atualizar a ECU **Pazi88 MS41 rev 1.3** para **`Speeduino 2025.01.7 M52 v3`** e dar a primeira partida com segurança. O acerto do mapa está em **[CO_PILOT.md](CO_PILOT.md)**.

> **Nota:** Todas as validações automáticas de firmware, memória (`700 B` livres de SRAM), silício (`simavr`), segurança do catalisador (`Fuel Only 6650/6800 RPM`), `.msq`/`.ini` e Co-Pilot v2.0 (Hard Gates 1–6) são executadas antes da publicação via `python3 scripts/preflight_car_check.py`. No notebook da oficina (Mac/Windows/Linux), confirme a integridade dos 8 arquivos baixados com `shasum -a 256 -c dist/RELEASE_SHA256.txt` (`8/8 OK`) antes de carregar na ECU.  
> *(Para a referência técnica completa de engenharia, consulte [KOEO_ZERO_STIM_CHECKLIST.md](KOEO_ZERO_STIM_CHECKLIST.md).)*

---

## Parte 1 — Como baixar no notebook da oficina (Windows, Mac ou Linux)

### Opção A — Sem instalar Git (mais fácil)
1. Acesse no navegador: **`https://github.com/Donvitoi/m52-speeduino-itb-copilot`**
2. Clique no botão verde **`<> Code`** → **`Download ZIP`**.
3. Extraia o arquivo `.zip` em uma pasta simples (ex.: `Área de Trabalho/m52-speeduino-itb-copilot`).

### Opção B — Com Git instalado
```bash
git clone https://github.com/Donvitoi/m52-speeduino-itb-copilot.git
cd m52-speeduino-itb-copilot
```

### Os 5 arquivos prontos que você vai usar
Guarde uma cópia de backup do seu projeto/mapa atual do TunerStudio antes de começar. Você vai usar estes arquivos prontos no repositório:

| Arquivo | Para que serve |
| :--- | :--- |
| **`dist/speeduino_m52_202501.7_pazi88.hex`** | Firmware validado para gravar na ECU via SpeedyLoader (`SHA-256: d3cfbf5e...`) — **não precisa regravar se a ECU já estiver na 2025.01.7 M52 v3** |
| **`dist/speeduino_m52_adv.ini`** | Definição atualizada do projeto no TunerStudio (libera Page 15 M52 e corrige `blockingFactor = 121` / `tableBlockingFactor = 64` para estabilidade USB) |
| **`dist/M52_StageA_ReadyToRun.msq`** | **Mapa inicial seguro Stage A v2.2 (MAP)** — carregue este para rodar hoje na Rev 1.3 (corrige lenta de 3°, prime de partida, baro unificado e limites térmicos) |
| **`tunerstudio/M52-CoPilot.jar`** | **Plugin M52 Co-Pilot v2.0.0** para o TunerStudio (acerto ao vivo em RAM + CLI offline, kill-switch `ESPAÇO`) |
| **`dist/M52_StageB_ITB_Blended.msq`** | **Mapa ITB Stage B v2.2** — reservado para a atualização futura do firmware (FW v3.1 linear-TPS) |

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
6. Conecte na ECU e confirme no topo do TunerStudio que aparece **`Speeduino 2025.01.7`**.
   - *(Na mesa, sem `12 V` do carro, é normal bateria e sensores aparecerem zerados ou oscilando — ignore isso nesta etapa.)*
7. Carregue o mapa inicial seguro: *File* → *Load Tune (MSQ)* → selecione **`dist/M52_StageA_ReadyToRun.msq`** → clique em **Burn**.
8. **Teste rápido de memória:** desconecte o cabo USB, conte **10 segundos**, conecte de novo e abra o TunerStudio. Confirme que continuou **`Speeduino 2025.01.7`** sem mensagens de erro.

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
   - **Bateu `100 °C`:** alerta — não acelere e verifique se a ventoinha armou.
   - **Bateu `103 °C`:** **DESLIGUE O MOTOR NA HORA!** *(No log real anterior o motor chegou a `108 °C`; valide termostática, sangria e ventoinha antes de ir para a rua.)*

---

### PASSO 7 — Acertar o mapa
Daqui em diante o acerto é feito dentro do TunerStudio com o **M52 Co-Pilot v2.0** (`tunerstudio/M52-CoPilot.jar`): ele corrige a VE do Stage A v2.2 em RAM enquanto você dirige e registra a virada das borboletas. Passo a passo em **[CO_PILOT.md](CO_PILOT.md)**.

- Primeiro deixe a lenta estável e a água abaixo de **`96 °C`** no Stage A v2.2.
- Se já tem um `M52_StageB_ITB_Blended.msq` baixado antes de 22/12/2026, **apague-o**. O Stage B v2.2 só entra após a futura atualização de firmware (FW v3.1); o Co-Pilot v2.0 protege automaticamente contra o uso acidental antes da hora.
- Mantenha **`X-Tau` desligado** na Rev 1.3 (ATmega2560).

---

## Protocolo de Emergência — Piloto Solo

Regras obrigatórias ao rodar sem passageiro na BMW E36 (M52B28 ITB):

1. **Desarme imediato com `ESPAÇO`:** a barra de espaço desarma o acerto ao vivo do Co-Pilot instantaneamente em qualquer aba ou janela de ajuste (`Sheet` aberto), sem precisar usar o mouse.
2. **Burn estritamente manual:** mantenha **Auto-Burn** e **Burn on Close** desativados no TunerStudio (`auto_burn = False`). Nunca faça Burn com o carro em movimento; grave apenas parado, em marcha lenta estável ou KOEO com `freeRAM >= 250 B`.
3. **Arrefecimento ramificado a `103 °C` (alerta em `100 °C`):**
   - **`CLT >= 100 °C`:** o Co-Pilot pausa o aprendizado automaticamente. Alivie o acelerador, ligue o aquecedor da cabine no máximo (ventilador no talo) e prepare uma parada segura.
   - **`CLT >= 103 °C` com recuo seguro imediato:** pare o carro em local seguro; mantenha em lenta por `10–20 s` somente se a temperatura estiver caindo com a ventoinha atuando. Se continuar subindo ou não cair, **desligue o motor imediatamente** e **nunca abra a tampa do reservatório quente**.
   - **`CLT >= 103 °C` sem recuo imediato (trânsito/rodovia):** alivie a carga (marcha alta, pé leve, aquecedor no máximo), alcance o primeiro recuo seguro e só então desligue — **jamais gire a chave para OFF com o carro em movimento** (na E36 a trava mecânica de direção pode travar o volante, além de perder servo-freio e direção hidráulica).
4. **Reversão segura (`Desfazer` / `Ctrl+Z` ou recarga do mapa base):** só execute reversões de mapa ou recarga de `.msq` com o carro completamente parado (preferencialmente com motor desligado em `0 RPM` / KOEO).
