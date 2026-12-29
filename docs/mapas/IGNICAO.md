<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Tabela de Ignição (advTable1)

Define o avanço base em graus BTDC usando MAP (kPa), e NÃO %Load ITB (m52ItbIgnVvtEnable = Disabled). O avanço final soma correções e, em lenta, é substituído por idleAdvValues.

**Menu no TunerStudio:** `Spark → Spark Table (ou M52 Acerto → 3.2 Tabela de Ignicao (advTable1))`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** Eixo Y é MAP em kPa (não ITB %Load). Perto de pé embaixo os ITBs saturam cedo e concentram tudo nas linhas do topo. Não há sensor de detonação ativo (knock_mode = Off). Fórmula real no firmware (corrections.cpp:754–774): base + flex + WMI − iatRetard + cltAdvance; em lenta com idleAdvEnabled = Switched, idleAdvValues SUBSTITUI esse resultado (depois entram softRevLimit, nitrous, launch, flatShift, knock, DFCO e fixed/cranking).

![Mapa visual — Tabela de Ignição (advTable1)](../img/mapas/ignicao.svg)

## 1. Regiões do mapa

| # | Região | Valores hoje | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Lenta** | `16–17°` | estabilidade, economia | 16–17° na tabela base dá margem para sair da lenta sem falhar; quando entra em idleAdvEnabled = Switched, 10° no alvo (750 RPM) e mais avanço se o giro cair seguram o motor. | Lenta mais viva e menor calor no escape, mas avanço demais aumenta oscilação. | Lenta mais mansa e menor giro, porém aquece mais o motor/coletor (como ocorreu a 3° no passado). | Conferir se idleAdvValues não causa oscilação; evitar lenta quente em 3°. |
| 2 | **Saída** | `16–17°` | dirigibilidade, proteção | Com carga alta em giro muito baixo o tempo de combustão favorece detonação; 16° mantém torque inicial seguro. | Resposta mais pronta, mas sobe rapidamente o risco de batida de pino ao sair em subida. | Saída mais segura contra detonação, porém mais fraca na arrancada. | Manter conservador (16–17°) em >= 52 kPa até 1200 RPM. |
| 3 | **Desaceleração** | `17–36°` | dirigibilidade, economia | Vácuo muito alto dilui a mistura com gases residuais e exige mais avanço para queimar. Há um salto conhecido de 17° → 28° entre 1500 e 1800 RPM (listado em aberto). | Motor segura menos na desaceleração e tende a reduzir pipocos; excesso pode dar solavanco ao encostar no pedal. | Mais freio-motor e temperatura mais alta no escape antes do DFCO cortar. | Evitar degraus abruptos entre 1500 e 1800 RPM; validar suavidade no pé. |
| 4 | **Cruzeiro** | `20–40°` | economia, dirigibilidade | Em carga baixa a queima é mais lenta; o Stage B v3.1 avançou +2° a +4° (até 40°) e corrigiu a inversão que existia em 28 kPa. | Mais eficiência até o ponto ideal de torque; acima dele perde suavidade, aquece mais e não economiza. | Consumo sobe e o motor responde mais fraco em velocidade constante. | Teto de 40–42° em cruzeiro leve; sem aspereza nem batida. |
| 5 | **Subida de carga** | `18–38°` | dirigibilidade, potência | Faz a ponte gradual entre cruzeiro (36–40°) e plena carga (teto 28°), evitando queda súbita de ponto. | Mais resposta de meio-pedal, mas aproxima do limite de detonação quando a carga sobe rápido. | Mais margem segura, porém carro fica mais preguiçoso ao acelerar. | A partir de 34 kPa, o avanço nunca deve subir quando o MAP aumenta (regra do build_stage_b_v31.py). Abaixo de 34 kPa há subida gradual em 22→28→34 kPa. |
| 6 | **Pé embaixo baixo/médio (knock)** | `17–28°` | proteção, potência | É a faixa de maior pressão de cilindro e maior risco de detonação; o teto de 28° é mantido sem sensor de detonação. | Risco alto de detonação (ainda mais sem knock sensor ativo e com CLT alto). | Menos torque em médio giro, mais segurança contra batida de pino. | Teto inviolável <= 28° em >= 70 kPa (verificado automaticamente). |
| 7 | **Pé embaixo alto** | `23–28°` | potência, proteção | Mantém margem conservadora (25–28°) até o corte; nas linhas 98–104 kPa recua 1–2° frente a 92 kPa (ou até 3° frente a 88 kPa em 6800 RPM) para compensar maior densidade ao nível do mar. | Só faz sentido se provar ganho real em dinamômetro/virtual_dyno sem detonação. | Protege mais o motor, mas reduz potência e sobe temperatura do escapamento. | Teto inviolável <= 28° em >= 70 kPa; CLT < 96 °C antes de puxadas. |

## 2. Como medir / confiança

| # | Região | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Lenta | Suavidade na lenta e na descida de giro até parar. Em lenta fechada (TPS < 1%, RPM < 1000), a tabela é substituída por idleAdvValues (6–25°). | Observar Spark Advance real em lenta quente no TunerStudio (deve vir de idleAdvValues). | `média` | Em lenta quente a tabela é substituída por idleAdvValues (Switched). |
| 2 | Saída | Resposta na hora de soltar a embreagem sem bater pino. | Ouvir o motor saindo de rampa em 1ª/2ª marcha com carga. | `média` | Conservador e seguro; v3.1 ainda não rodado. |
| 3 | Desaceleração | Quanto o motor freia ao tirar o pé e suavidade na retomada antes do DFCO. | Desacelerar engatado entre 2500 e 1400 RPM e sentir passagem pelos 1800–1500 RPM. | `baixa` | Item em aberto: salto 17°→28° entre 1500 e 1800 RPM em 16–22 kPa. |
| 4 | Cruzeiro | Leveza ao manter velocidade e menor consumo na estrada. | Sentir suavidade em estrada constante e comparar consumo/PW no mesmo trecho. | `média` | Avançado no v3.1; aguarda validação em rua. |
| 5 | Subida de carga | Linearidade quando o pé afunda e o vácuo cai rápido nos ITBs. | Acelerações de meio-pedal em 3ª marcha observando suavidade e ausência de ruídos. | `média` | Gerado com transição gradual no v3.1; aguarda teste. |
| 6 | Pé embaixo baixo/médio (knock) | Torque cheio nas retomadas sem batida de pino. | Só ajustar com dinamômetro ou puxadas A/B no scripts/virtual_dyno.py e motor frio (<= 96 °C). | `média` | Limitado a <= 28°; linhas 98 e 104 só são alcançadas perto do nível do mar. |
| 7 | Pé embaixo alto | Entrega de potência em alta rotação até o corte de giro. | Puxadas A/B na mesma marcha com scripts/virtual_dyno.py ou dinamômetro. | `baixa` | Não há validação em dinamômetro nem sensor de detonação ativo. |

## 3. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-22 | Mantida ignição em MAP (m52ItbIgnVvtEnable = Disabled) e corrigido diagnóstico de lenta em 3°. | Ligar carga ITB no eixo antigo em kPa somava até +9° em carga alta; a Spark Table 2 antiga tirava 10° na lenta. | [`docs/REVISAO_22DEZ_2026.md`](../../docs/REVISAO_22DEZ_2026.md) | Não reativar m52ItbIgnVvtEnable sem reescalonar todo o eixo Y. |
| 2026-12-29 | Stage B v3.1 remove linha morta 126 kPa, corrige inversão em 28 kPa (até +6°) e avança cruzeiro +2° a +4° (teto 40°), mantendo WOT <= 28°. | Melhor eficiência em cruzeiro e transição gradual com carga sem perder margem em WOT. | [`scripts/build_stage_b_v31.py`](../../scripts/build_stage_b_v31.py) | Carregar tunes/M52_StageB_2026-12-29_usuario.msq. |

## 4. Em aberto

- Em 16 e 22 kPa há um salto de 17° (1500 RPM) para 28° (1800 RPM) — revisar em ajuste futuro (não alterado aqui).
- Linhas 98 e 104 kPa não são atingidas em São Paulo (Baro ~91–92 kPa); só atuam perto do nível do mar.
- Não há sensor de detonação ativo (knock_mode = Off).
- Avanço de WOT nunca foi otimizado em dinamômetro.

---
Voltar ao [índice dos mapas](README.md).
