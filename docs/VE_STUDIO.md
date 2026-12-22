# M52 Co-Pilot | Roteiro de acerto

## Primeiro uso no Mac

1. Extraia o ZIP inteiro em uma pasta sua. Use Python 3.10–3.13 e internet na primeira abertura para instalar o Qt.
2. Abra **start_ve_studio.command**. É o Co-Pilot nativo. Não abra o painel web nem uma segunda conexão USB. No Windows, use **start_ve_studio.bat**.
3. Clique em **Treinar as 6 fases**. Não precisa do carro nem de arquivos. O simulador alimenta os mesmos filtros com dados fictícios acelerados. Use **Pausar**, **Continuar** ou **Avançar dados**. Acelerar o treino não pula verificações.
4. Confira o cartão da esquerda. Clique em uma linha para ver a explicação. **Ver pendência** volta à próxima verificação. Clique no mapa para abrir os detalhes; volte por **Roteiro**. **Confirmar fase** nunca envia nada à ECU. Na sexta fase há uma confirmação extra da conversão offline. O treino termina em **6 de 6**, sem gerar mapa.
5. Para ver um caso em que há propostas de mudança, na tela inicial escolha **Exemplo de proposta VE**. São duas simulações diferentes: uma mostra o procedimento completo e a outra inclui erros deliberados.

## Com o TunerStudio

**Apenas leitura.** O TunerStudio controla a USB. Este aplicativo acompanha o arquivo, não o motor diretamente. Ele calcula uma VE virtual no computador e, se houver dados suficientes, oferece uma cópia para revisão. Não altera nem a RAM nem a memória permanente da ECU. Não faz Burn. Não é um monitor de segurança. Nunca siga a tela dirigindo. Use bancada para validação e dinamômetro com profissional e instrumentação independente para carga e potência.

- **Ver λ:** se a opção existir no seu projeto, use **Project → Project Properties → Settings → EGO Display → Lambda**. Confira a escala com a wideband. Mudar a apresentação não muda a calibração. Não altere `stoich` para contornar um bloqueio. O aplicativo aceita λ ou o par de canais equivalentes na escala de indicação 14,7 dos MSQ M52 deste projeto. Se as duas representações divergirem, interrompe a leitura.
- **Acompanhar:** abra uma cópia do **MSQ efetivamente usado**. Selecione **Próximo MLG**, indique `DataLogs` e inicie a gravação no TunerStudio. Se o arquivo já estiver crescendo, escolha **Ao vivo por log**. O topo mostra o último registro, não uma leitura instantânea. Sem novos dados por cerca de quatro segundos ou com um registro incompleto, o roteiro oculta a telemetria e suspende a voz.
- **Revisar:** encerre a gravação no TunerStudio. Clique em **Encerrar leitura** e, com o veículo parado, confira **Roteiro** e **Plano de acerto**. O relatório **Salvar plano TXT** inclui as confirmações desta janela, evidências, medições e pendências. As confirmações não são restauradas ao fechar. Guarde o relatório, os MSQ e os logs originais para reavaliar depois.
- **Mudar de fase:** você pode consultar qualquer fase sem desbloqueá-la. Os dados reais exigem MLG com o MSQ incorporado correspondente. Para somar sessões, selecione juntas as gravações da mesma calibração em **Analisar logs**. As comparações offline das fases 3 e 6 usam apenas o MSQ, sem log. O roteiro rejeita mudanças fora da fase. **Reiniciar** apaga as confirmações desta janela, não os arquivos. Abrir um MSQ real após o treino começa do zero.
- **Já está em ITB?** Não volte para MAP só para completar o roteiro. Inspecione as fases 3 e 4 e abra o plano. O roteiro completo começa pela base MAP e não concede crédito retroativo a um MSQ avançado. Configuração encontrada é diferente de validação medida. O glossário localiza os campos pelo nome técnico ou pelo rótulo da interface.
- **Voz:** começa desligada. O botão ativa mensagens locais curtas no macOS ou Linux com serviço de fala disponível. Não há voz automática em replay, prévia ou tela sem dados. As falas normais respeitam um intervalo de 25 s. Mesmo os alertas podem chegar tarde; nunca dependa deles para proteger o motor.

## O que conta em cada fase

As referências abaixo pertencem a este projeto, não são calibrações universais. O roteiro compara **o que está no arquivo** com a referência. Não copie valores ou tabelas sem verificar a aplicação.

| Fase | Evidência procurada | Se não fechar |
| --- | --- | --- |
| 1 · Base MAP | Corte Fuel Only / Full, 6.650 suave, 6.800 fixo, histerese 120 RPM. MAP, TPS linear, ignição/VANOS separados, X-Tau desligado; Charge Temp, delay, proteção TPS e histerese ligados. Autoridade EGO 0. Com motor desligado: MAP e Baro a até 5 kPa, TPS 0→100→0. Depois, 10 s na janela térmica e 15 s de lenta estável em 1,000 ± 0,024 λ. | Confira o **MSQ salvo**. Os dois presets distribuídos têm autoridade EGO 10%, não 0. Não confunda preset com malha aberta. |
| 2 · Virada ITB | Com TPS linear, compara MAP com 90% do Baro atual, não com 82 kPa fixos. Três cruzamentos ascendentes por faixa, em ±100 RPM de 800, 1.500, 2.500, 4.000 e 5.500, dispersão máxima de 2 pontos de TPS. | Uma mudança de pressão com pedal fixo não conta. A demanda de ar tende a subir com a rotação, mas a curva deve ser medida. **7.000 RPM é uma âncora acima do corte, nunca objetivo de ensaio.** |
| 3 · Carga híbrida | Abra uma cópia offline. Compara os pontos da fase 2, limiar 90%, meia-banda 2%, linha de transição 50 e eixos de carga VE e λ coincidentes de 16 a 100. Com TPS não linear, converte uma vez para a escala do MSQ. | Verifique **Raw TPS % / Mapped TPS %**. O TPS registrado em ITB já pode estar remapeado. A grade Stage B é referência; uma grade personalizada coerente não é substituída. |
| 4 · VE aberta | Três visitas por nó. Cada visita com pelo menos 10 amostras em 1,2 s; média do erro absoluto até 0,024 λ em cada uma das três últimas. Exige 100% do recorte de lenta, ≥80% por zona intermediária e 100% do recorte de alta sob avaliação externa. Pontos elegíveis precisam também passar no filtro de convergência da VE. | Revise **cada** zona, não só a média global. As faixas de 46–56% formam a transição e as linhas entre 56 e 62% são contabilizadas à parte se existirem. Uma proposta não conta como acerto. Não persiga nós inviáveis: a etapa pode permanecer incompleta. |
| 5 · EGO | PID, 8 eventos, autoridade 10%, limites em torno de 0,690–1,120 λ, 1.000 RPM, TPS 70%, curva de 480 a 100 ms. Exige 600 s contínuos de cruzeiro estável, 95–105% de correção, atividade por minuto e sem oscilação excessiva. | Um valor congelado em 100% não prova regulação. Não aumente a autoridade para esconder erro da VE. A revisão manual inclui a estabilidade da lenta. |
| 6 · Transientes e eixos | **Primeiro**, compare sem log a cópia offline reescalonada, com ignição/VANOS ITB ainda desligado. Confira as tabelas, X-Tau/Added e DFCO. **Depois**, só com validação independente de bancada, compare o MSQ e o log do ensaio. São procurados três eventos de cada sentido com resposta X-Tau, corte com pulso zero e retorno de combustível, comando VANOS dentro e fora da janela. | Não zere o enriquecimento sem alternativa validada. Não troque só os rótulos da ignição. A auditoria inclui interpolação Q8 da tabela base, não garante avanço real. Comando de VANOS não prova atuação; valide torque, detonação, retorno de corte e RAM livre ≥250 B externamente. |

**Como ler a grade:** contorno branco = leitura mais próxima; linha realçada = zona em revisão; número = visitas; ✓ = leitura dentro dos critérios. A célula em laranja pede revisão, não acelerador. O alvo é o do log, não um valor universal de plena carga. Se λ estiver acima do alvo há uma leitura relativamente pobre; abaixo, relativamente rica. Confira sonda, atraso, combustível, temperatura, TPS e VANOS antes de atribuir o erro à VE. Não elimine degraus de ITB só por aparência.

**Temperatura:** para o roteiro, a janela é de 75 a menos de 96 °C. A partir de 96 °C, a sessão fica bloqueada para avanço e proposta. A partir de 100 °C, interrompa o ensaio. Se a CLT atingir 103 °C em operação, pare em segurança e desligue o motor. Verifique o arrefecimento antes de retomar. Um bloqueio não desaparece pelo simples fato de a leitura seguinte estar mais baixa.

## Já tenho um mapa e um log. E agora?

1. Arraste para a janela **o MSQ e o log juntos**. Ou clique em **Abrir mapa MSQ** e depois em **Analisar logs**. Dê preferência ao MLG original.
2. Aguarde o **Plano de acerto** abrir sozinho. A primeira linha mostra o ponto prioritário. Cada linha tem RPM, carga, VE atual, visitas, erro com EGO e resultado. Selecione a linha e clique em **Localizar no mapa** para ver onde ela fica. Volte ao plano pelo botão **Plano de acerto**.
3. Use o botão verde conforme a situação:

| O que apareceu | O que fazer |
| --- | --- |
| **Revisar e criar cópia MSQ** | Confira cada alteração e só confirme com o carro parado. Salve com outro nome e compare no TunerStudio offline. É uma proposta para validação, não uma alteração na ECU. |
| **Adicionar logs** | A leitura foi útil, mas não se repetiu o suficiente. Adicione outros logs independentes do mesmo mapa. Não duplique nem divida uma mesma gravação para atingir o mínimo. |
| **Ver bloqueios e soluções** ou **Ver descartes e soluções** | Leia os motivos e as quantidades. O aplicativo não libera uma cópia quando não pode justificar o ajuste. Resolva a causa em vez de desligar proteções. |
| **Inspecionar ponto** | As passagens discordaram ou a correção pioraria outro ponto. Confira o histórico do mapa, a sonda e a região vizinha. |
| **Ver cobertura** | Confira o que foi medido e o que falta. Nenhuma mudança justificada não significa que o mapa inteiro esteja acertado. |
| **Escolher outros logs** | A leitura falhou. A tela informa o arquivo, o erro e como corrigir. O programa não exporta um resultado parcial. |

4. **Salvar plano TXT** guarda o diagnóstico, os motivos de descarte e os próximos passos por ponto, mesmo com zero propostas. Isso não altera o mapa. **Dados CSV** guarda as 256 células para análise detalhada.

**Para que serve:** analisar a mistura com a calibração que está no carro. O TunerStudio continua conectado à ECU e grava o log. O Studio abre uma janela própria, lê o arquivo e calcula uma proposta de VE. Não precisa de navegador, servidor, plug-in Java, IA externa ou outra conexão USB.

**O que não faz:** não controla o carro, não grava na ECU (nem em RAM), não faz Burn, não muda a curva de TPS nem o ponto de ignição. Não é um monitor de segurança. O arquivo pode demorar a atualizar. Não use a tela enquanto dirige nem tente completar o mapa na rua. Use bancada para validar alterações e dinamômetro instrumentado com profissional para carga alta e potência.

## 1. Abra o exemplo, sem conectar a ECU

1. Extraia o ZIP **inteiro** em uma pasta com permissão de escrita. Não abra o aplicativo dentro do ZIP. Se estiver usando o repositório, use a pasta que contém este projeto.
2. Instale o Python 3.10 a 3.13 de 64 bits. A primeira abertura requer internet para instalar a interface Qt. Depois a análise funciona offline.
3. **Windows:** abra `start_ve_studio.bat`. **Mac:** abra `start_ve_studio.command`. **Linux:** use `bash start_ve_studio.command` na pasta extraída. Se o sistema bloquear a execução, respeite a política do computador. Não é necessário alterar permissões de segurança nem usar administrador.
4. Para testar sem seus arquivos, clique em **Exemplo de proposta VE**. Selecione uma linha e clique em **Localizar no mapa**. O exemplo não gera MSQ. Para sair, clique em **Abrir meu mapa**.

Se o iniciador não funcionar, confira a versão do Python, a instalação do `venv` e a internet. Para usuários técnicos: em um ambiente virtual com as dependências de `requirements-studio.txt`, rode `python -m copilot.ve_studio` na pasta extraída. A janela foi testada em Linux com Qt, não em Windows/macOS físicos.

## 2. Use os dados certos

- [ ] No TunerStudio, com o carro parado, salve uma **cópia completa do mapa atual** (`.msq`). Use a versão que corresponde à gravação, não um preset de fábrica nem um arquivo parcial.
- [ ] Confirme que a wideband funciona, que a leitura coincide com o controlador e que leitura e alvo usam a mesma escala. Etanol com indicação de AFR equivalente à gasolina não é a mesma coisa que AFR real de etanol. Não misture AFR e lambda.
- [ ] Cheque arrefecimento, sincronismo, alimentação, pressão de combustível, vazamentos no escape e calibrações dos sensores. Não compense defeito mecânico na tabela. Se houver alerta, interrompa o ensaio e investigue.
- [ ] Use um mapa fixo por sessão. **Não rode VE Analyze Live, Auto-Apply, outro afinador ou edições simultâneas.** Não mude TPS, VANOS, alvo, injetores, combustível ou carga ITB entre os logs. O Studio verifica compatibilidade, mas o log não identifica de forma inequívoca todas as configurações da ECU.
- [ ] Clique em **1 Abrir mapa MSQ**. Confira o nome e o eixo: **MAP kPa** ou **ITB %**. Se estiver errado, pare. Não converta a pressão de admissão em porcentagem por conta própria.

## 3. Grave ou reproduza

**Sem importar depois:** com o notebook parado, abra a cópia exata do MSQ ativo. Clique em **Próximo MLG** e selecione a pasta `DataLogs` do projeto antes de iniciar o log. Aguarde a mensagem para começar a gravação no TunerStudio. O Studio seleciona o primeiro MLG novo (ignora antigos; se encontrar dois novos juntos, exige escolha manual) e acompanha esse único arquivo até você encerrar. Para uma nova sessão, selecione a pasta novamente. Se o arquivo já existir, use **Ao vivo por log**.

**VE virtual** é uma tabela de trabalho na memória do notebook. Durante a leitura, o Studio reavalia as propostas sobre o MSQ original, sem somar a mesma correção duas vezes. A projeção fica suspensa se faltar parte do registro ou houver dados por ler, e volta à base se surgir um bloqueio. Ao encerrar, a tabela virtual é descartada; o relatório final continua disponível. Isso **não** é Auto-Apply: não abre a serial e não escreve na ECU. Os valores podem atrasar por causa do buffer de gravação do TunerStudio. Feche a gravação antes de encerrar a análise. Somente o teste automatizado utiliza o simulador de ECU para verificar escrita e reversão em RAM.

**Compatibilidade e diagnóstico:** para MLG, a análise compara as constantes do MSQ incorporado pelo TunerStudio ao iniciar a gravação com as do mapa escolhido. MLG sem esse registro, com versões divergentes ou com parâmetros diferentes não libera proposta. O registro inicial não prova que não houve edição durante a coleta. Um MSL/CSV não oferece a mesma identificação; só combine arquivos do mesmo ajuste. Em **Ver bloqueios e soluções** ou **Salvar plano TXT**, procure *Trechos para investigar*. Os intervalos marcados como brutos descrevem leituras simultâneas; os regionais usam a aproximação de atraso de sonda. Nenhum desses resumos dá votos extras a uma célula. Nunca use o diagnóstico como autorização para fazer uma puxada.

**Já tenho gravações:** clique em **2 Analisar logs** e selecione de uma só vez os registros do mesmo mapa. Eles são lidos por ordem alfabética do nome, idealmente com data e hora. **Analisar logs** inicia uma seleção nova. **Adicionar logs** relê os anteriores junto com os novos. Se a adição falhar, o plano anterior é mantido. Guarde os arquivos originais: para continuar outro dia, abra todos os logs da mesma calibração.

**Quero acompanhar uma gravação:** ainda estacionado, inicie o datalog no TunerStudio (preferencialmente MLG v2). No VE Studio, clique em **Ao vivo por log** e selecione o arquivo que está crescendo, normalmente em `DataLogs`. Confirme que o total de registros aumenta. Deixe o computador preso, sem operar a tela em movimento. Se o TunerStudio só liberar o arquivo ao terminar, use a análise de logs encerrados. Não abra uma segunda conexão com a ECU.

**Quando terminar:** com o carro parado, encerre primeiro a gravação no TunerStudio. Depois clique em **Encerrar leitura** no Studio. Os valores durante a leitura são do último registro do arquivo. Se o arquivo parar de crescer por 4 segundos, o Studio oculta os números para não parecer que continuam ao vivo. Se faltar o fim do último registro, o diagnóstico fica disponível, mas a cópia MSQ é bloqueada: reabra o log finalizado.

## 4. Leia o mapa sem tentar pintar tudo de verde

Abra **Mapa e detalhes → Sessão** para ver os descartes e a próxima região a revisar. Comece pela lenta quente, depois transição, cruzeiro e carga parcial. O filtro de região só destaca a área: a proposta e a revisão final continuam sendo do conjunto completo.

| Estado | Interpretação e próxima ação |
| --- | --- |
| Sem dados | Não há observação suficiente. O valor original permanece. |
| Coletando | Houve passagem, mas faltam períodos estáveis repetidos. Clique para ver o motivo local dos descartes. |
| Na meta | Os registros satisfazem as tolerâncias. A contagem não inclui células apenas propostas. |
| Proposta | O cálculo sugere ajuste e prevê melhora em uma passagem separada. **Ainda não é melhora medida.** |
| Revisar | Divergência de dados, erro elevado, efeito de arredondamento ou piora na vizinhança. Não force o ajuste. |
| Reservado | Registro para diagnóstico, não para correção. Inclui bordas, partida, alta carga e alta rotação. |

**Registros brutos** mostra a presença nas 256 células dentro dos eixos, inclusive dados descartados. **Visitas estáveis** não é contagem de linhas: ficar no mesmo ponto por muito tempo não equivale a várias passagens. No mapa Stage B do repositório, 72 de 256 nós podem receber propostas nesta versão. Nem todos são alcançáveis. Não há recompensa por completar a grade.

Se quase nada foi aceito, veja a aba **Sessão**. Temperatura, enriquecimento, sinal de sincronia, corte, movimentos rápidos, dados divergentes e instabilidade descartam amostras. Zero proposta não significa necessariamente que o motor está acertado.

## 5. Confira a resolução e preserve o formato das ITBs

Clique em **Resolução e degraus**, com o carro parado. Funciona também só com o MSQ, sem log: nesse caso você vê a geometria do mapa, não uma recomendação de mudança.

1. **RPM × MAP físico (kPa)** mostra onde o motor passou tempo. Em **RPM × carga ITB (%)** você vê o eixo usado pela VE, não a pressão física. Com MAP convencional, a segunda visão usa `FuelLoad` em kPa. Na mistura ITB, posições diferentes da borboleta podem aparecer na mesma faixa de MAP. Não use diretamente um ponto em kPa como linha de carga ITB.
2. Passe o mouse para comparar segundos observados e filtrados. O Studio soma intervalos válidos de até 0,35 s com sincronia e motor a partir de 600 RPM. Repetições de tempo não somam duração. As cores são logarítmicas e relativas a cada camada. Os traços laranja indicam os pontos reais do MSQ. No gráfico MAP de um motor em ITB não se desenham linhas de carga ITB em kPa. **Só tempo filtrado** inclui amostras estáveis entre células, mesmo que não deem uma proposta de VE. Amostras descartadas por calor ainda podem aparecer no tempo bruto. Confira os avisos.
3. **Intervalos dos eixos** lista as 15 lacunas de RPM e as 15 de carga. `Maior ΔVE` é a maior diferença entre nós desse intervalo no MSQ, não um erro de mistura. Selecione uma linha para ver onde ela ocorre. O tempo é somado da borda inferior até antes da seguinte (inclui o extremo final). Intervalos de larguras diferentes não são comparáveis só pelo tempo.
4. **Avaliar divisão** é uma hipótese para revisão. Compara o centro do intervalo com as duas pontas, mantendo o outro eixo próximo do mesmo nó. Exige três visitas por faixa, modos semelhantes de VANOS (se registrado) e de carga, temperaturas comparáveis e desvio central repetido. A triagem procura leituras nos 12% próximos dos nós e na faixa central de 35–65%. Compara o desvio em pontos de VE no centro com a interpolação dos desvios nas pontas. Exige pelo menos 2,5 pontos e duas vezes a dispersão; descarta comparações com diferenças entre medianas de temperatura maiores que 8 °C no ar ou 6 °C na água. São critérios de investigação, não prova de que um eixo novo gere potência. O ponto sugerido respeita os incrementos da definição M52: 100 RPM e 2 unidades de carga. A tabela continua **16 × 16**. Incluir um ponto exige realocar outro e recalcular a superfície, com validação independente. O Studio **não move eixos**, não remove uma faixa pouco visitada nem copia uma malha de MAP para ITB.
5. **Degraus protegidos** mostra a diferença original e a proposta entre os dois lados de uma transição ITB, salto preexistente ou pico/vale. Não há suavização entre esses vizinhos. O teste de formato impede inversões e achatamento excessivo, sem dispensar os limites de segurança. Um degrau protegido não é um degrau comprovado: se o erro não se repete, investigue antes a comutação de carga, o TPS, o VANOS, o atraso da sonda e os transientes.
6. **Exportar diagnóstico CSV** gera um arquivo separado com os tempos por faixa, os intervalos e os pares protegidos. No exemplo simulado, a diferença no centro de 2.700–3.500 RPM foi criada de propósito. Não aplique o ponto da demonstração ao carro.

## 6. Revise com o carro parado

1. Salve **Dados CSV**. Uma linha por célula, incluindo contagens, motivo, erro, variação e diferença em pontos de VE. Filtre por `Revisar` e `Proposta`. A origem e a impressão digital do MSQ identificam a análise.
2. Compare **VE original**, **Δ pontos VE** e **VE proposta**. Na última visita, compare o erro observado com a estimativa. O indicador superior é a mediana nas células propostas, não é ganho de potência, nem previsão de segurança.
3. Se a origem e as medições estiverem corretas, **Revisar e criar cópia MSQ** lista todas as mudanças e pede confirmação. Salve em **uma nova pasta fora do projeto ativo**. Não substitui o original e não exporta com nome `CurrentTune.msq`. Se discordar de um ponto, cancele e investigue antes de usar o conjunto.
4. Abra a cópia em um projeto **offline** do TunerStudio. Compare com o original e confira que só a tabela VE mudou. Não importe diretamente em uma ECU conectada. A cópia herda as demais configurações e eventuais problemas do MSQ de origem. Valide em bancada e em ambiente controlado antes de qualquer uso. Para avaliar uma revisão, use novos logs dela, separados dos antigos.

**TPS / Ignição:** o gráfico compara a curva de TPS configurada com a linha reta. O multiplicador indica o trecho mais sensível, não uma recomendação de alterar o pedal. Se houver dados no cruzamento MAP/baro, a aba compara a mediana de TPS já processado e a referência ITB por RPM. Não confunda com o sinal bruto. Mudanças na curva ITB podem deslocar o ponto lido da VE; se mudar a curva, reinicie o estudo. O limite de 28° em carga ≥ 85 é uma restrição deste projeto e não um alvo. Sem torque medido e monitoramento confiável de detonação, não se conclui qual é o melhor ponto. `Knock: Off` não significa ausência de detonação.

---

## Como o cálculo funciona

- **Entradas:** MSQ completo Speeduino 202501 com campos M52, algoritmo MAP ou ITB M52, injeção sem staging, sem tabela secundária, sonda wideband. O formato 2025.01.6 com esses campos serve apenas para diagnóstico; para propostas é necessário 2025.01.7 compatível. Log MLG v2 ou texto MSL/CSV com nomes de canais do INI M52, tempo em segundos, CLT/IAT em °C, pressão em kPa, PW em ms e AFR na escala do projeto. O Studio lê o `FuelLoad` efetivo, não presume que `MAP = carga ITB`. Não inventa dados para canais obrigatórios ausentes.
- **Filtro:** sincronismo completo, motor em regime, CLT ≥ 75 e < 100 °C para diagnóstico de amostras (sessão já bloqueada para propostas a partir de 96 °C), tensão 12,2–15,2 V, sem corte ou enriquecimento ativo, correção da sonda longe da saturação e sem variações rápidas. Atraso da wideband estimado por RPM a partir da curva `egoDelayMs` do MSQ: é uma aproximação, não uma medição da dinâmica do escape. Um intervalo inconsistente quebra o histórico. A razão estimada de combustível é `(λ medido / λ alvo do evento anterior) × (Gego do evento / 100)`.
- **Evidência:** a ECU interpola até quatro nós. O modelo usa os pesos bilineares e exige um nó predominante (≥ 55%). Cada visita requer no mínimo 10 amostras consistentes durante 1,2 s; leituras contíguas contam como uma visita. São mantidas até 16 visitas de até 240 amostras por nó. São necessárias 3 visitas com separação observada ou logs distintos. A última visita verifica a previsão e não entra na regressão. Ela participa da seleção: não é um ensaio independente no motor.
- **Ajuste:** regressão conjunta com perda robusta de Huber, penalização de correções excessivas e de diferenças entre nós adjacentes medidos. A suavização atua nas **correções**, não alisa por força a superfície original. O algoritmo rejeita inconsistências e verifica a tabela inteira quantizada com interpolação Q8 do Speeduino. Rejeita pioras superiores à tolerância nas últimas visitas vizinhas e propostas sem benefício estimado suficiente. Não extrapola para células vazias. Uma mudança pode afetar pontos intermediários não medidos.
- **Limites:** no máximo ±4% por cópia sobre o MSQ original, em pontos inteiros; não empilhe cópias. Somente nós de 600–4500 RPM e carga < 65 (na unidade do mapa), com margem nos eixos adjacentes. A análise de propostas também exclui TPS ≥ 55%, MAP/baro ≥ 85% e a faixa de comutação ITB. Alta carga fica em diagnóstico. O recorte é conservador e não substitui medições em dinamômetro.
- **Critério “Na meta”:** medianas de erro corrigido dentro de ±1,2% e desvio absoluto mediano de até aproximadamente 0,024 λ em cada visita válida. São regras de triagem desta ferramenta, não certificação do acerto, da potência nem do hardware.

**Para desenvolvimento:** `python -m unittest discover -s tests -p "test_ve_*.py" -v` na raiz do repositório com Qt instalado. O teste gráfico usa a plataforma offscreen. Os testes que leem arquivos de referência dependem do repositório completo, não do ZIP leve.
