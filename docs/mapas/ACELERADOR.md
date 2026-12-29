<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Curva de Pedal (NL-TPS) e Virada ITB

Controla como a abertura real das borboletas vira o eixo %Load da VE e Lambda. O cabo do acelerador é mecânico: a curva muda o cálculo interno da ECU, não o movimento físico da borboleta.

**Menu no TunerStudio:** `M52 Advanced → Non-Linear TPS Curve / ITB Blended Load Settings / ITB Switchpoint Curve (TPS vs RPM) / ITB Switch Load Curve (%Load vs RPM) (ou M52 Acerto → 8.2 / 8.3)`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** Atenção: itbSwitchTps é comparado contra o TPS APÓS a curva NL-TPS (não contra o pedal linear bruto). Erros aqui enriquecem ou empobrecem toda a transição de pedal leve.

![Gráfico — Curva de Pedal (NL-TPS) e Virada ITB](../img/mapas/acelerador.svg)

## 1. Parâmetros atuais no `.msq`

| Constante | Valor |
| :--- | :--- |
| `m52NlTpsEnable / m52ItbLoadEnable` | `Enabled / Enabled` |
| `nlTpsRawBins (%)` | `0 2 5 10 20 40 70 100` |
| `nlTpsOutVals (%)` | `0 8 18 30 48 70 88 100` |
| `itbRpmBins (RPM)` | `800 1500 2500 4000 5500 7000` |
| `itbSwitchTps pós-NL (%)` | `27.5 32 38 45.5 51 54` |
| `Eq. pedal linear (calculado)` | `9 11.1 14.4 18.6 22.7 25.5` |
| `itbSwitchLoad (%)` | `50.0 50.0 50.0 50.0 50.0 50.0` |
| `itbBaroSwitchPct / itbBlendBand` | `90.0% / ±2.0%` |

## 2. Blocos e comportamento

| # | Bloco | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Curva Não-Linear de TPS (NL-TPS)** | dirigibilidade, estabilidade | Nos ITBs S54 o motor recebe muito ar já com poucos graus de borboleta. A curva expande 0–10% físico para 0–30% interno. | Mais resolução no início do pedal, mas também multiplica ruído (1 passo vira 4 passos perto do zero). | Resposta mais próxima da leitura linear bruta, com menos resolução no início. | Sempre ajustar itbSwitchTps junto caso mude esta curva; manter sempre crescente. |
| 2 | **Curva de virada ITB (itbSwitchTps)** | dirigibilidade, estabilidade | Quanto maior o RPM, mais ar o motor suga e maior a abertura de TPS necessária para o MAP bater 90% do Baro. | Atrasa a entrada no modo Alpha-N; se passar do ponto real, deixa a carga achatada e pode empobrecer a subida. | Entra em Alpha-N cedo demais; pode dar degrau rico ou sensibilidade exagerada perto da lenta. | itbRpmBins deve ser estritamente crescente (senão o firmware ignora a curva e usa só MAP/Baro). |
| 3 | **Limiar de Baro, Load de virada e banda** | estabilidade, dirigibilidade | 90% do Baro marca saturação do coletor (~82 kPa em SP). 50% de Load posiciona a virada no meio da tabela. Banda de ±2.0% TPS suaviza a troca. | Banda maior deixa a transição mais longa; em excesso o firmware limita para garantir 100% Alpha-N em WOT. | Banda < 1.0% é travada em 1.0% pelo firmware para impedir chaveamento seco. | itbBlendBand >= 1.0% TPS; itbSwitchLoad entre 10 e 90%. |

## 3. Como medir / confiança

| # | Bloco | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Curva Não-Linear de TPS (NL-TPS) | Início do pedal mais previsível e maior resolução na faixa de 0 a 20% de abertura. | Conferir se o pedal de 0 a 100% sobe suave sem degraus em logs de rua. | `média` | Em uso no Stage B; ganho 4× perto do zero exige atenção a ruído. |
| 2 | Curva de virada ITB (itbSwitchTps) | Define exatamente em que abertura do pé o cálculo sai de MAP (vácuo) para TPS (Alpha-N). | Comparar no log onde MAP cruza 90% do Baro em cada faixa de RPM e converter pela curva NL-TPS. | `média` | Valores convertidos para pós-NL; revisar só se sentir degrau em 44–54 %Load. |
| 3 | Limiar de Baro, Load de virada e banda | Evita degrau súbito quando o cálculo mistura MAP e TPS. | Conferir canal M52 ITB Load ao atravessar devagar a faixa 44–54 %Load. | `alta` | Travado por proteções no firmware. |

## 4. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-22 | Corrigida unidade de itbSwitchTps para pós-NL-TPS. | O Stage B anterior usava pedal linear com NL ligado, enriquecendo 40–80% em pedal leve. | [`docs/REVISAO_22DEZ_2026.md`](../../docs/REVISAO_22DEZ_2026.md) | Não usar nenhum Stage B anterior a 22/12/2026. |

## 5. Em aberto

- Confirmar em rua no v3.1 se há degrau ao cruzar 50 %Load.
- Avaliar ADCFILTER_TPS (atual 8 vs recomendação >= 50) se aparecer oscilação de TPS em lenta.

---
Voltar ao [índice dos mapas](README.md).
