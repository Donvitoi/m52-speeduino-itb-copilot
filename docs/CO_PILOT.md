# M52 Co-Pilot v2.0 no TunerStudio

Um programa só, dentro do TunerStudio (`tunerstudio/M52-CoPilot.jar`, **v2.0.0**). Ele mede a VE enquanto você dirige usando filtro estatístico Bierman `UDU^T` com kernel Matérn-3/2, barreiras de Schur (`88↔90 kPa`, `50% ITB` e VANOS), regressão robusta Huber e censura Tobit no teto da sonda ODG (`1.10 λ` / `16.17 AFR`), corrige a tabela apenas na RAM da ECU em tempo real e mostra qual é o próximo ponto do mapa que falta. Não abre navegador, não disputa a porta USB e não precisa de Python para rodar no carro.

![Tela do Co-Pilot no treino, com o carro virtual](img/co_pilot.png)

> **O que já foi validado:** compilação Java 8 estrita (`-Werror`), `EngineTest` + `HostTest` (`0` falhas), validação cruzada offline (5-fold LOLO-CV) nos 5 logs reais de dezembro (`53.001` frames em `logs_and_tunes/` e `19.801` nos 5 logs de 21–22/dez, `0` erros de checksum MLG v2) e Hard Gates 1–6. **O que falta:** validar a primeira sessão ao vivo no seu TunerStudio (Mac) com a ECU **Rev 1.3 (ATmega2560)** rodando **Stage A v2.2**.

## Compatibilidade de Firmware (Rev 1.3 hoje vs. Futuro)

O Co-Pilot v2.0 executa um **handshake de capacidade de firmware (`FirmwareCaps`)** ao conectar:

- **Hoje — Rev 1.3 (ATmega2560) com FW `Speeduino 2025.01.7 M52 v3.0`:**
  - **Stage A v2.2 (`dist/M52_StageA_ReadyToRun.msq`, MAP / Speed Density):** 100% liberado para acerto ao vivo hoje, sem regravar o firmware. Inclui correção do ponto na lenta quente (`advTable2 = 0` / `spark2Mode = Off`, eliminando o bug de `3°`), `ADCFILTER_TPS = 0` (evita travamento do TPS invertido em ADC 239), `afrProtectEnabled = Off` (evita deadlock de corte de combustível), `CrankAng = 11°`, `primePulse = [8, 5, 2.5, 1] ms`, proteção térmica `hardRevMode = Coolant based` (`102 °C → 4500 RPM`, `106 °C → 3000 RPM`) e curva barométrica unificada (`[70..112] → [76..122]`).
  - **Stage B (ITB Blended / NL-TPS) e X-Tau:** bloqueados automaticamente pelo Co-Pilot v2.0 enquanto a ECU rodar FW `v3.0` (o Stage B será liberado no FW `v3.1` com domínio linear de TPS; o X-Tau fica reservado à Fase 2 em STM32 Rev 3.0).
- **Atenção no TunerStudio (obrigatório antes de conectar):**
  1. Atualize a definição do projeto para **`dist/speeduino_m52_adv.ini`** (corrige `blockingFactor = 121` e `tableBlockingFactor = 64` para AVR/STM32, evitando falhas de escrita e leitura USB).
  2. Em **Project → Project Properties → Settings**, confirme **`MSDROID_COMPAT` = Desativado** (para manter o enquadramento CRC-32 `msEnvelope_1.0` ativo).

## Instalar

Precisa do TunerStudio registrado (o seu log mostra a versão 3.3.01) e do projeto aberto com `dist/speeduino_m52_adv.ini` (com `MSDROID_COMPAT` desativado).

1. Baixe [`tunerstudio/M52-CoPilot.jar`](../tunerstudio/M52-CoPilot.jar) e confira o SHA-256 em [`dist/RELEASE_SHA256.txt`](../dist/RELEASE_SHA256.txt).
2. No TunerStudio: **Tools → TunerStudio Plugins → Add or Update a Plugin** e escolha o arquivo.
3. Feche e abra o TunerStudio.
4. Abra **Tools → M52 Co-Pilot**.

Para atualizar depois, repita o passo 2.

## Conhecer sem o carro

Toque em **Treinar**. Um carro virtual obedece às instruções da tela e você vê o mapa ficar verde. Nada disso toca na sua ECU. **Ritmo** muda a velocidade.

## Primeira vez no carro, parado

1. Salve o tune atual em arquivo (**File → Save Tune As**). Se ainda não usa a VE nova, carregue `dist/M52_StageA_ReadyToRun.msq` com o motor desligado e faça Burn.
2. Conecte o TunerStudio **antes** de dar partida. Abrir a porta USB pode reiniciar a ECU.
3. Ligue o motor e abra o Co-Pilot. Em **Base MAP**, espere **Tabela da ECU conferida** ficar verde; se ele pedir *"varie um pouco o giro"*, dê uma leve acelerada até perto de 2.000 RPM e solte. Em movimento nos seus logs isso leva de 3 a 13 segundos; em lenta fixa pode levar até um minuto. Se não ficar verde, toque em **Copiar resumo** e me mande o texto.
4. Com o motor quente (água abaixo de 100 °C — acima disso o aprendizado pausa sozinho), em marcha lenta, toque em **Ligar acerto** e deixe um minuto. Se a lenta já estiver no alvo, a célula fica verde e nada precisa mudar.
5. Abra a VE Table do TunerStudio e veja se as células de lenta mudaram poucos por cento (caso houvesse erro). Toque em **Desfazer** e veja se voltaram.

Deu certo? Pode andar.

## Andando

- **Quem dirige não opera o notebook.** Ligue o acerto parado e deixe um passageiro olhar a tela.
- Dirija normalmente e varie giro e carga com calma. Cada segundo de pedal estável conta. A moldura laranja mostra a próxima célula; não é obrigação.
- Pare o carro para usar **Aceitar base**, **Desfazer** ou mudar ajustes.
- O VE Analyze Live precisa estar parado: só uma ferramenta pode mexer na VE.

| Na tela | Significado |
| :--- | :--- |
| Azul | Falta combustível naquela célula |
| Rosa | Sobra combustível |
| Verde com ponto | Medida e no alvo |
| Faixa azul na borda da célula | A sonda bateu no limite pobre ali: buraco no mapa |
| **Em pausa** | O motivo está escrito logo ao lado; volta sozinho |
| **Aceitar base (n no limite)** | n células pedem mais que 8%. Pare, confira o mapa e aceite para continuar dali |

## As seis fases

1. **Base MAP** confere tabela, sensores, corte seguro, temperatura, altitude, reinícios e lenta.
2. **Virada ITB** mede com quanto pedal o MAP chega a 90% do Baro. Basta andar com pedal estável; não precisa de varredura perfeita.
3. **Montar ITB** converte o seu Stage A medido em Stage B, com a virada na unidade certa. O botão aparece depois que o motor já funcionou uma vez com o Co-Pilot aberto; aplique com o motor desligado, vendo a lista de mudanças antes.
4. **VE ao vivo** é o acerto em si. Pode ficar ligado desde a fase 1.
5. **Malha fechada** ajusta e confere a correção da sonda.
6. **Transientes** mede quatro pisadas rápidas e propõe um passo por vez no enriquecimento de aceleração, até a mistura não ficar mais de 0,15 s pobre. Pisadas em que a mistura já estava fora do alvo antes de acelerar ou depois de assentar são descartadas para não mascarar erro de VE. Confere também o corte e o ponto; no ponto ele só avisa.

A ignição e o VANOS ficam em MAP de propósito: o avanço segue o enchimento do cilindro, que segue o MAP, inclusive com a altitude. Passar para % ITB não traz ganho neste carro.

A ordem que ele sugere: fase 1, depois a **VE ainda em kPa** (a virada é medida junto, sem você fazer nada), **Montar ITB**, VE de novo já em carga híbrida, e então 5 e 6. A palavra **agora** marca onde você está.

## Limites que ele respeita (v2.0)

- Muda só a VE durante o acerto: até **±8% por base**, em passos de até 3% a cada 2 segundos.
- **Atalho de emergência `ESPAÇO`:** desarma o acerto ao vivo imediatamente de qualquer tela/aba (inclusive com `Sheet` aberto).
- **Persistência automática (`StateStore`):** grava o estado estatístico (`UDU^T`) em arquivo binário com CRC-32 a cada 30 s vinculado ao `ConfigFingerprint` (SHA-256 da configuração), evitando perda de aprendizado se a sessão for interrompida — faz rebase exato em ajustes manuais da VE sob a mesma configuração e reinicia automaticamente para um novo arquivo de estado se Required Fuel, eixos, curva barométrica ou curva ITB mudarem.
- Para acrescentar combustível basta meio segundo de medida boa (inclusive caminho limitado de enriquecimento Tobit em buracos pobres que batem no teto `1.10 λ` da sonda ODG, sem nunca autorizar retirada nem marcar célula como concluída a partir de leitura saturada). Para retirar, 2 segundos em duas passagens ou 4 seguidos.
- Em carga alta (Stage A `>= 78 kPa`; Stage B WOT `>= 70%`, mantendo carga parcial `50..66%` separada), na rua, só acrescenta. Retirar exige o **modo pista**.
- Não grava nada se a VE que a ECU usa não bater com a tabela do TunerStudio.
- Pausa com água a `100 °C`, tensão fora da faixa, perda de sincronismo, leitura flatline (`1,2–1,8 s`) ou dados interrompidos. Desarma imediatamente em reinício da ECU, alteração externa na VE, queda de comunicação USB `> 1,5 s`, falha de sensor reportada pela ECU (`TPS_FAULT` na FW v3.0; `BARO_FAULT` e `WBO_FAULT` já suportados para FW v3.1+), sonda travada (`<= 0,11 AFR` por `>= 4 s` com motor variando) ou célula presa no limite pobre (`pinned` com rollback automático para `prePinnedSnap` em `<= 8 s` em carga / `<= 15 s` em cruzeiro).
- Não aprende nada durante aquecimento, pós-partida, aceleração, corte ou troca do VANOS.
- Ajustes de configuração (fases 1, 2, 3, 5 e 6) só com o motor parado e a chave ligada. Ou entram todos, ou nenhum. **Desfazer** devolve o que havia antes.
- **Nunca faz Burn.** Quando gostar do mapa, salve o tune e faça Burn parado. Desative Auto-Burn / Burn on Close no TunerStudio; para descartar alterações em RAM, use **Desfazer** antes de fechar.
- Ele não mede detonação e não mexe na ignição.

## Protocolo de Emergência — Piloto Solo

Regras obrigatórias ao rodar sem passageiro na BMW E36 (M52B28 ITB):

1. **Desarme imediato com `ESPAÇO`:** a barra de espaço desarma o acerto ao vivo do Co-Pilot instantaneamente em qualquer aba ou janela de ajuste (`Sheet` aberto), sem precisar usar o mouse.
2. **Burn estritamente manual:** mantenha **Auto-Burn** e **Burn on Close** desativados no TunerStudio (`auto_burn = False`). Nunca faça Burn com o carro em movimento; grave apenas parado, em marcha lenta estável ou KOEO com `freeRAM >= 250 B`.
3. **Arrefecimento ramificado a `103 °C` (alerta em `100 °C`):**
   - **`CLT >= 100 °C`:** o Co-Pilot pausa o aprendizado automaticamente. Alivie o acelerador, ligue o aquecedor da cabine no máximo (ventilador no talo) e prepare uma parada segura.
   - **`CLT >= 103 °C` com recuo seguro imediato:** pare o carro em local seguro; mantenha em lenta por `10–20 s` somente se a temperatura estiver caindo com a ventoinha atuando. Se continuar subindo ou não cair, **desligue o motor imediatamente** e **nunca abra a tampa do reservatório quente**.
   - **`CLT >= 103 °C` sem recuo imediato (trânsito/rodovia):** alivie a carga (marcha alta, pé leve, aquecedor no máximo), alcance o primeiro recuo seguro e só então desligue — **jamais gire a chave para OFF com o carro em movimento** (na E36 a trava mecânica de direção pode travar o volante, além de perder servo-freio e direção hidráulica).
4. **Reversão segura (`Desfazer` / `Ctrl+Z` ou recarga do mapa base):** só execute reversões de mapa ou recarga de `.msq` com o carro completamente parado (preferencialmente com motor desligado em `0 RPM` / KOEO).

## Usar logs já gravados e CLI Offline (Opção A)

- **Na interface do TunerStudio:** **Abrir log** lê um `.mlg` (validando o checksum MLG v2) ou um `SPD_*.csv` com `.msq` sidecar e mostra o que falta e sobra. **Usar no acerto ao vivo** soma essas medidas ao mapa do carro quando o `ConfigFingerprint` é compatível. **Exportar VE** salva um `.table` para importar na VE Table.
- **No terminal (zero porta serial, mesmo motor do plugin):**
  ```bash
  java -cp tunerstudio/M52-CoPilot.jar m52copilot.OfflineRunner \
    --tune dist/M52_StageA_ReadyToRun.msq \
    --logs caminho/para/log1.mlg caminho/para/log2.mlg \
    --out-json /tmp/ve_analise.json --out-table /tmp/ve_sugerida.table
  ```
- **Validação cruzada Leave-One-Log-Out (LOLO-CV):**
  ```bash
  python3 scripts/offline_lolo_cv.py \
    --tune dist/M52_StageA_ReadyToRun.msq \
    --logs caminho/para/*.mlg
  ```

## Se algo não funcionar

| Sintoma | O que fazer |
| :--- | :--- |
| Não aparece em Tools | Reinicie o TunerStudio. Plugins exigem a versão registrada |
| "Sem dados da ECU" | Conecte pelo TunerStudio; o Co-Pilot usa a conexão dele |
| "A VE da ECU não confere" | Recarregue o tune na ECU pelo TunerStudio. Enquanto isso nada é gravado |
| "O projeto não publica o canal…" | O projeto não está com `speeduino_m52_adv.ini` |
| "O TunerStudio não enviou: …" | O canal existe mas não chegou. Toque em **Copiar resumo** e me mande |
| "A sonda está parada…" | Confira o sensor e o cabo. Só ligue o acerto de novo quando a leitura voltar a variar |
| "FICOU PELA METADE" | Não dê partida. Reenvie o tune salvo ou use **Desfazer** |
| Qualquer outra coisa | **Copiar resumo** e me mande o texto |

Para compilar: [`tunerstudio/plugin/build.sh`](../tunerstudio/plugin/build.sh).
