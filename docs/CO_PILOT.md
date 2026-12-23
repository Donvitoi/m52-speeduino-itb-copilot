# M52 Co-Pilot no TunerStudio

Um programa só, dentro do TunerStudio. Ele mede a VE enquanto você dirige, corrige a tabela na RAM da ECU em tempo real e diz qual é o próximo ponto do mapa que falta. Não abre navegador, não usa outra porta USB e não precisa de Python.

![Tela do Co-Pilot no treino, com o carro virtual](img/co_pilot.png)

> **O que já foi testado:** o programa inteiro contra uma ECU simulada e contra os seus logs reais de dezembro, com revisão independente. **O que falta:** rodar no seu TunerStudio, no Mac e no carro. Faça o primeiro uso com o carro parado, como está abaixo.

## Instalar

Precisa do TunerStudio registrado (o seu log mostra a versão 3.3.01) e do projeto aberto com `dist/speeduino_m52_adv.ini`.

1. Baixe [`tunerstudio/M52-CoPilot.jar`](../tunerstudio/M52-CoPilot.jar).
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

## Limites que ele respeita

- Muda só a VE durante o acerto: até **±8% por base**, em passos de até 3% a cada 2 segundos.
- Para acrescentar combustível basta meio segundo de medida boa. Para retirar, 2 segundos em duas passagens ou 4 seguidos.
- Em carga alta, na rua, só acrescenta. Retirar exige o **modo pista**.
- Não grava nada se a VE que a ECU usa não bater com a tabela do TunerStudio.
- Para com água a 100 °C, tensão estranha, perda de sincronismo ou dados interrompidos. Desliga se a ECU reiniciar, se outra ferramenta mexer na VE, se a leitura da sonda parar de variar por 3 segundos ou se ela ficar 20 segundos no limite pobre (e mantém as gravações bloqueadas até a leitura voltar para a faixa).
- Não aprende nada durante aquecimento, pós-partida, aceleração, corte ou troca do VANOS.
- Ajustes de configuração (fases 1, 2, 3, 5 e 6) só com o motor parado e a chave ligada. Ou entram todos, ou nenhum. **Desfazer** devolve o que havia antes.
- **Nunca faz Burn.** Quando gostar do mapa, salve o tune e faça Burn parado. O próprio TunerStudio pode gravar sozinho ao fechar janelas, conforme as opções dele; para descartar, use **Desfazer** antes de fechar.
- Ele não mede detonação e não mexe na ignição.

## Usar logs já gravados

**Abrir log** lê um `.mlg` do TunerStudio com o mapa que está dentro dele e mostra o que falta e sobra. **Usar no acerto ao vivo** soma essas medidas ao mapa do carro, mesmo que o log tenha sido feito com outra VE. Se o log veio de outro Required Fuel ou, no modo ITB, de outra curva de virada ou de pedal, ele aproveita só a virada e diz por quê. **Exportar VE** salva um `.table` para importar na VE Table.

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
