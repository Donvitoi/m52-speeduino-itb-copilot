<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Guia dos Mapas e Configurações — BMW E36 328i M52B28 ITB

Os valores numéricos e eixos exibidos nas páginas são lidos diretamente do arquivo .msq pelo script scripts/build_map_docs.py. O arquivo docs/mapas/mapas.json guarda apenas explicações, regiões, limites e histórico de decisões. O mapa Stage B v3.1 ainda não foi rodado no carro.

**Mapa lido:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

## 1. Índice dos mapas

| Página | Mapa / Bloco | Resumo |
| :--- | :--- | :--- |
| [VE.md](VE.md) | **Tabela VE (Eficiência Volumétrica)** | Traduz o ar real que entra em cada ponto de RPM e carga ITB (%Load) em combustível base. Não é botão de gosto: ajuste mistura no Lambda e resposta no AE. |
| [LAMBDA.md](LAMBDA.md) | **Tabela Alvo de Lambda (Mistura Ar/Combustível)** | Define a mistura desejada (em λ) em cada regime. Com incorporateAFR = Yes, mudar o alvo aqui altera diretamente o combustível pedido sem mexer na VE. |
| [IGNICAO.md](IGNICAO.md) | **Tabela de Ignição (advTable1)** | Define o avanço base em graus BTDC usando MAP (kPa), e NÃO %Load ITB (m52ItbIgnVvtEnable = Disabled). O avanço final soma correções e, em lenta, é substituído por idleAdvValues. |
| [VANOS.md](VANOS.md) | **Tabela VANOS (VVT On/Off)** | Controla a solenoide do Single VANOS em modo On/Off usando MAP (kPa), independente do ITB %Load (m52ItbIgnVvtEnable = Disabled). |
| [ACELERADOR.md](ACELERADOR.md) | **Curva de Pedal (NL-TPS) e Virada ITB** | Controla como a abertura real das borboletas vira o eixo %Load da VE e Lambda. O cabo do acelerador é mecânico: a curva muda o cálculo interno da ECU, não o movimento físico da borboleta. |
| [TRANSIENTES.md](TRANSIENTES.md) | **Transientes: AE, DFCO e X-Tau** | Controla o combustível nas mudanças rápidas do acelerador (pisada e alívio). Sempre acerte a VE antes de mexer aqui. |
| [PARTIDA_E_LENTA.md](PARTIDA_E_LENTA.md) | **Partida, Aquecimento (WUE) e Marcha Lenta** | Agrupa os parâmetros que fazem o motor pegar bem, aquecer sem falhar e estabilizar na marcha lenta. |
| [MALHA_FECHADA.md](MALHA_FECHADA.md) | **Malha Fechada Wideband (EGO) e Atraso** | Usa a sonda wideband para corrigir pequenos desvios do dia a dia sobre uma VE já correta. Para acertar a tabela de VE, prefira malha aberta primeiro. |
| [PROTECOES.md](PROTECOES.md) | **Proteções, Bicos, Sensores e Barômetro** | Regras que mantêm catalisador, bloco de alumínio e injetores seguros. Inclui o comportamento real de altitude (serra e praia). |

## 2. Quero mudar X → mexa aqui → não mexa ali

| Quero mudar / sintoma | Mexa aqui | Não mexa aqui |
| :--- | :--- | :--- |
| **Acelerar mais forte em pé embaixo** | IGNICAO.md (só com virtual_dyno/dinamômetro e <= 28°) e VANOS.md (faixa útil) | VE.md (só deve refletir ar real) e LAMBDA.md (não passe de 0,85 λ — mais pobre — em plena carga) |
| **Retomada fraca em giro baixo/médio** | VE.md (saída e virada), ACELERADOR.md (itbSwitchTps) e VANOS.md (ligação >= 70 kPa) | Proteções (dutyLim) ou avanço acima do limite em carga alta |
| **Tranco ao soltar o pé** | TRANSIENTES.md (dfcoDelay, dfcoTaperTime, dfcoRPM/Hyster) e VE.md (desaceleração) | LAMBDA.md (o DFCO corta combustível independente do alvo) |
| **Desacelerar mais solto ou mais preso** | TRANSIENTES.md (DFCO e taper) e IGNICAO.md (desaceleração 16–22 kPa; mais avanço costuma segurar menos) | VE.md (se o DFCO estiver ativo, o pulso é zero) |
| **Marcha lenta instável** | PARTIDA_E_LENTA.md (IAC e idleAdvValues), depois VE.md (região lenta) | MALHA_FECHADA.md (o EGO não atua abaixo de 1000 RPM) |
| **Partida difícil (fria ou quente)** | PARTIDA_E_LENTA.md (primePulse, crankingEnrich, ASE, WUE e iacCrankDuty) | VE.md (fora de lenta/partida) ou EGO (ego_sdelay = 40 s) |
| **Consumo alto em uso diário** | LAMBDA.md (manter 1.00 λ em cruzeiro), IGNICAO.md (cruzeiro eficiente) e TRANSIENTES.md (DFCO curto) | VE.md (não empobreça a VE para forçar mistura) |
| **Motor quente / CLT >= 100 °C** | Sistema físico de arrefecimento (nível, sangria, ventoinha, termostática, bomba d'água) e PROTECOES.md (coolantProtRPM) | VE.md ou LAMBDA.md (nos logs de 28/12, CLT quente veio parado em lenta com ventoinha ligada) |
| **Buraco ou engasgo ao pisar rápido** | VE.md primeiro (eliminar buraco na virada), depois TRANSIENTES.md (taeRates e aeTime) | Ligar X-Tau com AE ligado ou sem validação em bancada |
| **Ir à praia (nível do mar) ou serra** | PROTECOES.md (na praia/nível do mar ou SP frio, baixar coolantProtRPM e SoftRevLim pelo limite dos bicos Bosch 052 @ 85% duty; na serra o ar é menos denso e não exige reduzir o corte) | Subir dutyLim acima de 85%, aplainar baroFuelTable ou alterar a VE (multiplyMAP=Baro e baroFuelTable compensam o ar juntos) |

## 3. Ordem de acerto e dependências

| Passo | Documento | Foco | Por que nesta ordem |
| :-: | :--- | :--- | :--- |
| 1 | [PROTECOES.md](PROTECOES.md) | **Proteções, bicos, sensores e barômetro** | Define os limites de segurança (Fuel Only, 6650/6800 RPM, duty 85%, failsafe TPS) e calibra a referência de ar (barômetro e temperatura de carga) antes de ajustar qualquer tabela. |
| 2 | [ACELERADOR.md](ACELERADOR.md) | **Curva de pedal (NL-TPS) e ponto de virada ITB** | Define como o eixo de carga %Load traduz pedal e MAP. Se a virada estiver errada, a VE acaba compensando o erro no lugar errado. |
| 3 | [PARTIDA_E_LENTA.md](PARTIDA_E_LENTA.md) | **Partida, aquecimento (WUE) e marcha lenta (IAC)** | Estabiliza o motor frio e quente em lenta. Sem lenta repetível, toda a base da VE e do avanço fica imprecisa. |
| 4 | [VE.md](VE.md) | **Eficiência volumétrica (VE) em malha aberta** | Ensina a ECU quanto ar entra de fato em cada ponto. É feita primeiro com a correção da sonda (EGO) desligada para não mascarar erros reais. |
| 5 | [LAMBDA.md](LAMBDA.md) | **Alvo de mistura (Lambda)** | Com a VE real pronta, define a mistura desejada por regime (1.00 λ em cruzeiro, 0.85 λ em pé embaixo). Não corrige erro de ar. |
| 6 | [IGNICAO.md](IGNICAO.md) | **Avanço de ignição (advTable1)** | Ajustado depois que a mistura está estável, para evitar confundir mistura pobre com detonação. Permanece em MAP. |
| 7 | [VANOS.md](VANOS.md) | **Acionamento do VANOS (VVT)** | Muda o enchimento de ar entre 1000 e 4000 RPM em carga alta; permanece em MAP e exige revisão da VE se a janela mudar. |
| 8 | [MALHA_FECHADA.md](MALHA_FECHADA.md) | **Correção por sonda (EGO)** | Corrige apenas pequenas variações do dia a dia (±10% hoje, meta ±5%) sobre uma VE já correta. |
| 9 | [TRANSIENTES.md](TRANSIENTES.md) | **Aceleração rápida (AE), DFCO e X-Tau** | Acerta pisadas rápidas e cortes na desaceleração por último, porque buracos de VE em regime estável parecem falta de AE. |

## 4. Regras para uma IA

- Leia sempre docs/mapas/mapas.json junto com o arquivo .msq atual: o .msq é a única fonte de verdade dos números.
- Não invente valores no JSON e nunca grave números de tabela à mão na documentação; altere o .msq e rode scripts/build_map_docs.py.
- Respeite os limites invioláveis: Fuel Only, 6650/6800 RPM (histerese 120), dutyLim <= 85%, avanço <= 28° em >= 70 kPa, X-Tau desligado.
- Mude apenas um mapa ou bloco por vez para isolar o efeito no log.
- Registre cada alteração no campo decisoes do mapa correspondente (data, o que mudou, por quê, evidência e como desfazer).
- Se um valor do .msq parecer inseguro ou fora do esperado, não corrija silenciosamente: aponte em aberto e peça revisão.
- Depois de editar mapas.json ou o .msq, execute python3 scripts/build_map_docs.py e python3 -m unittest tests/test_map_docs.py.

## 5. Atualizar com outro `.msq`

```bash
python3 scripts/build_map_docs.py
python3 scripts/build_map_docs.py --msq caminho/para/outro_mapa.msq
python3 scripts/build_map_docs.py --check
```

Se o outro `.msq` usar eixos diferentes dos do Stage B v3.1, atualize também as regiões correspondentes em `docs/mapas/mapas.json`.
