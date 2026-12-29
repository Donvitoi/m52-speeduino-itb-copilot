# M52 Co-Pilot v2.4.1 no TunerStudio

Um programa só, dentro do TunerStudio (`tunerstudio/M52-CoPilot.jar`, **v2.4.1**). Ele mede a VE enquanto você dirige usando filtro estatístico Bierman `UDU^T` com kernel Matérn-3/2, barreiras de Schur (`88↔90 kPa`, `50% ITB` e VANOS), regressão robusta Huber e censura Tobit no teto da sonda ODG (`1.10 λ` / `16.17 AFR`), corrige a tabela apenas na RAM da ECU em tempo real e mostra qual é o próximo ponto do mapa que falta. Não abre navegador, não disputa a porta USB e não precisa de Python para rodar no carro.

### Novidades da v2.4.1 (Desempenho no Mac)
- **Dirty-check visual completo + rede de segurança de `1 s`:** só repinta quando algo realmente visível muda (header, Coach, dot/trail em passos de `2 px`, grade, metas, alertas, Burn/restore ou folhas).
- **Janela minimizada não gasta GPU:** quando minimizada (`ICONIFIED`), para totalmente a pintura e desacelera o timer, mantendo `Session`, aprendizado, proteções fail-closed e alertas de voz ativos (restauração imediata ao desminimizar).
- **`StateStore` coalescido:** serializa apenas ao vencer o ciclo de `30 s`, ao hibernar (`sleep`) e ao encerrar (`stop()` não-bloqueante), evitando gerar lixo de `~274 KiB` por frame.
- **Migração `renderQuality=0` → `Economia 8 fps (carro)`** e linha **`[PERF]`** a cada `60 s` em `~/.m52copilot/copilot_session.log`. Veja **[DESEMPENHO_MAC.md](DESEMPENHO_MAC.md)** e o dashboard opcional **[`M52_Eco.dash`](../tunerstudio/dashboards/M52_Eco.dash)**.

### Novidades da v2.4.0
- **Botão real `"Gravar na ECU (Burn)"` (substitui `"Aceitar base"`):** diálogo único de confirmação (células alteradas + avisos). Envia `sendBurnCommand` na EDT somente com motor parado/lenta (`RPM < 1200`, `TPS < 2%`) por `2 s` e `battery >= 10.8 V` (bloqueado em replay); se clicado dirigindo, **enfileira** até a próxima lenta (cancelável por botão ou `ESPAÇO`, expira em `10 min`). Quando `burnPending` ativa e limpa (gravações maiores), marca **`"Gravado"`** e aceita a nova base automaticamente. Com poucas células (`<= 15` em lenta ou `<= ~144` desligado), a ECU grava em um único passe sem levantar a flag: após `3 s` estáveis e saudáveis, o plugin mostra aviso informativo e exibe o botão explícito **`"Usar como nova base"`** (reseta `±8%` só quando você clicar; `Desfazer` continua ativo até lá). Se houver queda, reboot, queda de tensão ou erro, mostra **`"Burn não confirmado, repita."`** sem esse botão. **Nunca faz Burn automático.**
- **Recuperação pós-queda / pós-reboot:** backup atômico da última VE boa em `~/.m52copilot/ve_good_<fp>.bin` (a cada `<= 2 s`, com data/hora e CRC-32 v2). Após **reboot na mesma sessão**, oferece `"Restaurar N células"` em 1 clique com conferência por leitura. Ao reabrir com backup de **sessão anterior (disco)**, exige motor parado/lenta e confirmação exibindo a data/hora do backup (com opção `"Dispensar backup"`). Gaps `> 1.5 s` **sem reboot** podem rearmar automaticamente (configurável); **após reboot, nunca rearma sozinho**. Logs **`[DROP]` / `[RECONNECT]`** gravados em `~/.m52copilot/copilot_session.log`.
- **Folha `"Ajustes"` (persistida):** pausa de aprendizado (`98–104 °C`, padrão **`103 °C`** — aprende até `102 °C`), temperatura crítica STOP (`pausa + 2 .. 106 °C`, padrão **`106 °C`**), liberação derivada (`pausa - 3 °C`), CLT mínima (`60–85 °C`, padrão `75 °C`), auto re-arm pós-gap e **`Fluidez`**. *Aviso explícito na tela: a própria ECU reduz o limite de giro progressivamente a partir de `98 °C` (`coolantProtRPM`).*
- **Display Retina, `Fluidez` e Mac mais leve:** sempre renderiza no `deviceScale` nativo (sem modos `Turbo/Normal/Retina`). **`Fluidez`**: `Economia 8 / Normal 15 (padrão) / Suave 30 fps`, repaint inteligente (`5 fps` sem foco) e slider de resolução até a área útil real + botão **`"Preencher tela"`**.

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
- Pare o carro para usar **Gravar na ECU (Burn)**, **Desfazer** ou mudar ajustes. (Clicar em **Gravar na ECU (Burn)** andando apenas enfileira o Burn até parar/lenta por 2 s; **`ESPAÇO`** cancela.)
- O VE Analyze Live precisa estar parado: só uma ferramenta pode mexer na VE.

| Na tela | Significado |
| :--- | :--- |
| Azul | Falta combustível naquela célula |
| Rosa | Sobra combustível |
| Verde com ponto | Medida e no alvo |
| Faixa azul na borda da célula | A sonda bateu no limite pobre ali: buraco no mapa |
| **Em pausa** | O motivo está escrito logo ao lado; volta sozinho |
| **Gravar na ECU (Burn)** | Botão manual (nunca automático) que envia Burn para a EEPROM quando em lenta/parado (`2 s`, `>= 10.8 V`) e então aceita a nova base. Quando células chegam ao teto de **`±8%`**, o aviso mostra quantas estão no limite: pare, confira o mapa e grave para seguir acertando a partir da nova base |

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
- Aviso de temperatura a partir de `100 °C`; pausa configurável em **Ajustes** (padrão `103 °C`, libera em `100 °C`; alarme crítico `STOP` em `106 °C`). A própria ECU já reduz o corte progressivamente a partir de `98 °C` via `coolantProtRPM`.
- Também pausa automaticamente com tensão fora da faixa, perda de sincronismo, leitura flatline (`1,2–1,8 s`) ou dados interrompidos. Desarma imediatamente em reinício da ECU, alteração externa na VE, queda de comunicação USB `> 1,5 s` (com log `[DROP]/[RECONNECT]`), falha de sensor reportada pela ECU (`TPS_FAULT`, `BARO_FAULT` ou `WBO_FAULT`), sonda travada (`<= 0,11 AFR` por `>= 4 s` com motor variando) ou célula presa no limite pobre (`pinned` com rollback automático para `prePinnedSnap` em `<= 8 s` em carga / `<= 15 s` em cruzeiro).
- Não aprende nada durante aquecimento, pós-partida, aceleração, corte ou troca do VANOS.
- Ajustes de configuração (fases 1, 2, 3, 5 e 6) só com o motor parado e a chave ligada. Ou entram todos, ou nenhum. **Desfazer** devolve o que havia antes.
- **Burn estritamente manual:** o botão **Gravar na ECU (Burn)** exige confirmação explícita, `battery >= 10.8 V` e `2 s` em lenta/parado (clicando andando, fica em fila cancelável por `ESPAÇO`). Mantenha Auto-Burn / Burn on Close desativados no TunerStudio.
- Ele não mede detonação e não mexe na ignição.

## Protocolo de Emergência — Piloto Solo

Regras obrigatórias ao rodar sem passageiro na BMW E36 (M52B28 ITB):

1. **Desarme imediato com `ESPAÇO`:** a barra de espaço desarma o acerto ao vivo do Co-Pilot instantaneamente em qualquer aba ou janela de ajuste (`Sheet` aberto), sem precisar usar o mouse.
2. **Burn estritamente manual:** mantenha **Auto-Burn** e **Burn on Close** desativados no TunerStudio (`auto_burn = False`). Nunca faça Burn com o carro em movimento; grave apenas parado, em marcha lenta estável ou KOEO (confira `freeRAM >= 250 B` no próprio TunerStudio; o plugin não monitora `freeRAM`).
3. **Arrefecimento ramificado (aviso em `100 °C`, pausa em `103 °C`, alarme crítico `STOP` em `106 °C`):**
   - **`CLT >= 100 °C`:** aviso imediato na tela. Alivie o acelerador e fique atento (a própria ECU já reduz o corte a partir de `98 °C` via `coolantProtRPM`).
   - **`CLT >= 103 °C` (padrão de pausa do Co-Pilot, configurável em **Ajustes**):** o aprendizado pausa automaticamente. Ligue o aquecedor da cabine no máximo (ventilador no talo) e prepare uma parada segura; mantenha em lenta por `10–20 s` somente se estiver caindo com a ventoinha atuando, caso contrário desligue o motor (**nunca abra a tampa do reservatório quente**).
   - **`CLT >= 106 °C` (`STOP` crítico):** alivie a carga, alcance o primeiro recuo seguro e desligue o motor imediatamente — **jamais gire a chave para OFF com o carro em movimento** (na E36 a trava mecânica de direção pode travar o volante, além de perder servo-freio e direção hidráulica).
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
