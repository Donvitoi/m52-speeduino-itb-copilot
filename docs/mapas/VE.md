<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Tabela VE (Eficiência Volumétrica)

Traduz o ar real que entra em cada ponto de RPM e carga ITB (%Load) em combustível base. Não é botão de gosto: ajuste mistura no Lambda e resposta no AE.

**Menu no TunerStudio:** `Tuning → VE Table (ou M52 Acerto → 2.1 Tabela VE (Combustivel))`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** A tabela VE não deve ser suavizada à força na zona dos ITBs (44–58 %Load): os degraus ali refletem a transição física de restrição das 6 borboletas. Mistura desejada vai em Lambda; resposta de pedal vai em AE.

![Mapa visual — Tabela VE (Eficiência Volumétrica)](../img/mapas/ve.svg)

## 1. Regiões do mapa

| # | Região | Valores hoje | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Queda para a lenta** | `37–50%` | estabilidade, dirigibilidade | Baixa carga e baixo giro recebem pouco ar, mas a velocidade do fluxo cai muito; valores mais altos que o cruzeiro evitam que o motor morra ao descer o giro. | Mistura mais rica ao cair para a lenta; pode cheirar etanol ou sujar o escape se passar do ponto. | Mistura pobre ao desacelerar devagar; pode dar balanço de RPM ou apagar. | Erro médio <= 2.0% quando houver amostras estáveis; evitar degrau brusco para a lenta. |
| 2 | **Desaceleração** | `25–56%` | dirigibilidade, economia, proteção | Em borboleta fechada e giro alto o vácuo é forte; a VE acompanha o ar residual antes do DFCO zerar o pulso. | Mistura mais rica antes do corte; aumenta chance de pipoco e aquece o catalisador. | Desaceleração mais pobre e limpa, mas baixo demais pode dar falha na retomada fora do DFCO. | Sem excesso de combustível no catalisador; não usar para tentar simular DFCO. |
| 3 | **Lenta** | `52–86%` | estabilidade, economia | É onde o M52 quente fica parado (cerca de 683 RPM no log de 28/12, alvo 750 RPM). A VE precisa entregar ar real para manter Lambda 1.00. | Lenta mais rica; pode escurecer vela e consumir mais parado. | Lenta mais pobre; pode ficar áspera, tremer e esquentar mais. | Alvo 1.00 λ (erro <= 0.024 λ), com motor >= 75 °C e < 100 °C. |
| 4 | **Cruzeiro** | `35–75%` | economia, dirigibilidade | Concentra a maior parte do tempo de uso diário em zona controlada por pressão (MAP). Precisa refletir com exatidão o enchimento sob vácuo. | Cruzeiro rico; desperdiça etanol e força mais trabalho do EGO. | Cruzeiro pobre; pode dar hesitação leve e aquecimento. | Erro médio <= 2.0% contra Lambda alvo 1.00. |
| 5 | **Cruzeiro em giro alto** | `34–65%` | dirigibilidade, economia | Mantém combustível coerente se o motorista cruzar com pouca carga a partir de 4200 RPM. | Mistura mais rica em carga leve alta; aumenta consumo. | Mistura mais pobre; risco de falha seca ou pico de temperatura ao religar o pé. | Evitar degraus abruptos em relação a 3700 RPM e à linha 44. |
| 6 | **Virada MAP→TPS** | `47–96%` | dirigibilidade, estabilidade | Nos ITBs S54 o MAP satura perto de 90% do Baro com pouco pedal (50 %Load). A linha 44 substituiu a linha 46 no v3.1 para dar mais resolução exatamente antes dessa virada. | Aceleração progressiva fica mais rica ao cruzar 50 %Load. | Buraco pobre e engasgo bem na hora que você começa a empurrar o pé. | Degraus aqui podem ser reais dos ITBs; não force suavização cega. |
| 7 | **Saída e baixo giro com pé** | `82–103%` | dirigibilidade, estabilidade | Em giro muito baixo com borboleta aberta a pressão sobe logo para perto da atmosférica e a pulsação entre cilindros cresce; a VE precisa cobrir esse ar sem empobrecer. | Arrancada mais rica e gorda; pode pesar a resposta se exagerar. | Falta de força e engasgo na saída ou ao subir rampa em giro baixo. | Nunca empobrecer sem evidência sólida; região mais sensível à falta de AE. |
| 8 | **Carga parcial** | `70–103%` | dirigibilidade, potência | Já está na zona Alpha-N (controlada por TPS). No Stage A antigo em MAP havia um vale pobre aqui (60–66 kPa); no ITB Blended a carga fica muito mais estável. | Meio-pedal mais rico e seguro, com leve perda de resposta/consumo se exagerar. | Risco de mistura pobre em ultrapassagem e temperatura de escape alta. | Conferir contra Lambda alvo (0.88–0.86 λ); sem vales entre 54 e 76 %Load. |
| 9 | **Pé embaixo médio** | `90–105%` | potência, proteção | Plena carga onde o VANOS está ligado (1000–4000 RPM), aumentando enchimento de ar e torque. | WOT mais rico; resfria a câmara, mas excesso reduz torque. | Risco de detonação e dano térmico; o EGO está travado desligado a partir de 85% de carga. | Só empobrecer células com muitas amostras estáveis (regra do v3.1). |
| 10 | **Pé embaixo alto** | `97–106%` | potência, proteção | Pico de enchimento do M52 com ITBs S54 (cerca de 5400 RPM) e onde os bicos Bosch 052 encostam no limite de 85% duty. | Mistura mais rica até o teto de dutyLim = 85%; acima disso o pulso não cresce mais. | Mistura pobre em potência máxima: risco grave de detonação e derretimento. | Não reduzir sem >= 100 amostras estáveis em 5000–6500 RPM; respeitar teto de giro no frio e ao nível do mar. |

## 2. Como medir / confiança

| # | Região | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Queda para a lenta | Suavidade quando o giro desce até a lenta ao tirar o pé ou parar no farol. | Logar paradas suaves em ponto morto e checar Lambda entre 600 e 1000 RPM com carga <= 18. | `baixa` | Pouca amostra em 10–14 %Load no Stage B v3.1 (ainda não rodado). |
| 2 | Desaceleração | Comportamento nos instantes antes do DFCO cortar o combustível e logo ao religar na descida de giro. | Desacelerar com marcha engatada acima de 2000 RPM e ver Lambda antes/depois do DFCO. | `baixa` | Poucas amostras fora de DFCO; v3.1 ainda não testado. |
| 3 | Lenta | Marcha lenta lisa, giro firme com ventoinha e faróis ligados. | Ficar parado em lenta quente e observar média/oscilação de Lambda e RPM (meta 730–770 RPM). | `média` | Stage B v3.1 ainda não rodado; lenta no log 28/12 ficou em 683 RPM. |
| 4 | Cruzeiro | Andar suave em velocidade constante na cidade e estrada sem soluços. | Rodar em velocidade constante em 3ª/4ª marcha com EGO desligado ou checando correção EGO ±5%. | `alta` | Região com maior quantidade de dados no log de 28/12; v3.1 pendente de teste no carro. |
| 5 | Cruzeiro em giro alto | Manter velocidade em marcha curta ou aliviar levemente o pé em giro alto. | Manter acelerador leve em 2ª/3ª a partir de 4200 RPM por alguns segundos e conferir Lambda. | `baixa` | Menos amostras em giro alto com carga baixa; v3.1 não rodado. |
| 6 | Virada MAP→TPS | Transição contínua quando o pé passa do cruzeiro para a aceleração real, sem buraco nem tranco. | Atravessar lentamente 44–54 %Load em 3ª marcha observando se Lambda cruza o alvo sem pico. | `média` | Nova linha 44 adicionada no Stage B v3.1; aguarda validação em rua. |
| 7 | Saída e baixo giro com pé | Arrancada de semáforo e retomada de marcha alta sem engasgar nem hesitar. | Fazer saídas progressivas em 1ª/2ª e retomadas suaves em 1000–1300 RPM. | `baixa` | Pouco tempo em regime estável; costuma misturar efeito de AE. |
| 8 | Carga parcial | Ultrapassagens com meio pedal e aceleração linear até quase pé embaixo. | Acelerações constantes de meio pedal em 3ª marcha mantendo TPS estável. | `média` | Bem melhorado frente ao Stage A antigo; v3.1 ainda não testado. |
| 9 | Pé embaixo médio | Empurrão firme nas retomadas de pé embaixo em médio giro. | Puxada progressiva em 3ª marcha (1500–4000 RPM) conferindo Lambda real = 0.85 λ. | `média` | Regra conservadora aplicada no v3.1; aguarda log em rua. |
| 10 | Pé embaixo alto | Potência máxima limpa até o corte sem falhar nem perder rendimento. | Puxada em 3ª marcha até 6000–6500 RPM (só com CLT < 96 °C) conferindo duty e Lambda = 0.85 λ. | `baixa` | Poucas amostras estáveis acima de 5000 RPM no log de 28/12. |

## 3. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-22 | Stage A v2 fechou o vale pobre em 60–66 kPa e aumentou resolução entre 70 e 90 kPa. | No log de 21–22/12 a sonda batia no teto pobre (1.18 λ) nesse vale. | [`docs/VE_STAGE_A_V2.md`](../../docs/VE_STAGE_A_V2.md) | Restaurar tunes/M52_StageA_anterior_VE.table. |
| 2026-12-28 | reqFuel corrigido de 6.7 para 13.4 ms e VE reescalonada para valores físicos (~29–106% no Stage B v3.0; 25–106% no v3.1). | O cálculo de meio-ciclo fazia a VE anterior parecer irreal (até 249% em WOT no CurrentTune de 27/12; até 193% no Stage B v4.2.2). | [`CHANGELOG.md`](../../CHANGELOG.md) | Carregar release v4.2.2 (não recomendado) ou voltar mapa e reqFuel juntos. |
| 2026-12-29 | Stage B v3.1: novos eixos (linha 44 no lugar de 46; RPM 1500 e 2100 no lugar de 1600 e 6400) e ajuste matemático em 93 células. | Erro em validação cruzada caiu de 3.798% para 3.708% (média 2.728% → 2.672%) usando só células com boas amostras para alterar ou empobrecer. | [`scripts/build_stage_b_v31.py`](../../scripts/build_stage_b_v31.py) | Carregar tunes/M52_StageB_2026-12-29_usuario.msq. |

## 4. Em aberto

- Stage B v3.1 ainda não foi rodado no carro.
- Coletar >= 100 amostras estáveis em WOT entre 5000 e 6500 RPM (com CLT < 96 °C).
- Refinar linhas de desaceleração/lenta baixa (10–14 %Load) e 28–40 %Load com mais dados.
- Confirmar fisicamente a calibração da wideband ODG Dakar (mostrador vs TunerStudio).

---
Voltar ao [índice dos mapas](README.md).
