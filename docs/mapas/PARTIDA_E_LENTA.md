<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Partida, Aquecimento (WUE) e Marcha Lenta

Agrupa os parâmetros que fazem o motor pegar bem, aquecer sem falhar e estabilizar na marcha lenta.

**Menu no TunerStudio:** `Startup/Idle → Cranking Settings / Priming Pulsewidth / Warmup Enrichment / Afterstart Enrichment (ASE) / Idle Control / Idle - RPM targets / Idle Advance Settings (ou M52 Acerto → 5.1..5.8)`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** Atenção: em idleAdvEnabled = Switched, o valor de idleAdvValues SUBSTITUI a tabela de ignição quando o carro entra em lenta. No eixo idleAdvBins, valor positivo significa RPM ABAIXO do alvo (adianta mais para segurar o motor).

![Gráfico — Partida, Aquecimento (WUE) e Marcha Lenta](../img/mapas/partida_e_lenta.svg)

## 1. Parâmetros atuais no `.msq`

| Constante | Valor |
| :--- | :--- |
| `primeBins (°C) → primePulse (ms)` | `[-30.0 0.0 40.0 100.0] → [8.0 5.0 2.5 1.0]` |
| `crankingEnrichBins → Values (%)` | `[-30.0 0.0 30.0 90.0] → [255.0 200.0 170.0 160.0] (taper 2.0 s)` |
| `crankRPM / CrankAng` | `400.0 RPM / 11.0°` |
| `aseBins → asePct / aseCount` | `[-30.0 0.0 40.0 100.0] → [30.0 15.0 7.0 5.0]% / [30.0 10.0 5.0 3.0] (taper 6.1 s)` |
| `wueBins (°C) → wueRates (%)` | `[0.0 10.0 15.0 20.0 30.0 40.0 45.0 55.0 60.0 70.0] → [135.0 120.0 118.0 112.0 108.0 105.0 104.0 100.0 100.0 100.0]` |
| `iacAlgorithm / idleFreq / Dir` | `PWM Open loop / 120.0 Hz / Reverse` |
| `iacBins (°C) → iacOLPWMVal (%)` | `[0.0 20.0 30.0 40.0 50.0 60.0 70.0 75.0 80.0 90.0] → [57.0 51.0 47.0 41.0 37.0 32.0 26.0 24.0 23.0 22.0]` |
| `iacBins (°C) → iacCLValues (alvo RPM)` | `[0.0 20.0 30.0 40.0 50.0 60.0 70.0 75.0 80.0 90.0] → [1000.0 1000.0 1000.0 1000.0 1000.0 950.0 900.0 850.0 800.0 750.0]` |
| `iacCrankBins → iacCrankDuty (%)` | `[-28.0 6.0 44.0 90.0] → [60.0 52.0 42.0 34.0] (taper 5.0 s)` |
| `idleAdvEnabled / Alg / RPM / TPS` | `Switched / TPS / <1000.0 / <1.0%` |
| `idleAdvBins → idleAdvValues (°)` | `[-200.0 -100.0 0.0 100.0 200.0 300.0] → [6.0 8.0 10.0 12.0 15.0 25.0]` |

## 2. Blocos e comportamento

| # | Bloco | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Prime, Cranking e ASE** | dirigibilidade, estabilidade | Prime molha os dutos antes de girar; Cranking alimenta durante a partida (< 400 RPM); ASE segura combustível extra nos primeiros segundos após pegar. | Ajuda no frio extremo, mas excesso afoga e gera mistura muito rica (AFR ~10) na partida quente. | Partida demorada ou apaga segundos após pegar. | Ajustar por faixa de temperatura (CLT) após logar partidas frias e quentes. |
| 2 | **Aquecimento (WUE)** | dirigibilidade, economia | Com cabeçote frio o etanol condensa nas paredes. Acima de 55 °C o log de 28/12 estava rico (0.94–0.95 λ), então o v3.1 zerou o extra em 55 °C+ (100%) e preservou 40–45 °C (105/104). | Motor frio anda mais cheio, mas quente fica rico e gasta mais. | Motor frio engasga ou falha até atingir temperatura de trabalho. | Sempre 100% em temperatura de trabalho (>= 70 °C). |
| 3 | **Válvula de lenta (IAC PWM)** | estabilidade | Opera em PWM Open loop a 120 Hz. O v3.1 baixou iacCrankDuty ([60,52,42,34]) e idleTaperTime (15.9 → 5.0 s) para cortar o pico de 1863 RPM, e subiu iacOLPWMVal quente (24/23/22) porque a lenta estava em 683 RPM. | Mais ar em lenta e giro mais alto (útil se a ventoinha derrubar o RPM). | Lenta mais baixa; pode apagar ao ligar carga elétrica. | Manter idleFreq = 120 Hz. |
| 4 | **Avanço de lenta (idleAdv)** | estabilidade | Em modo Switched substitui a spark table abaixo de 1000 RPM e TPS < 1%. Positivo no eixo X = abaixo do alvo (+300 RPM abaixo → 25°); negativo = acima (−200 → 6°); no alvo = 10°. | Reage mais forte contra queda de giro; excesso gera oscilação. | Lenta mais mansa e quente; pode morrer com carga súbita. | Manter próximo de 10° no alvo (0 RPM delta). |

## 3. Como medir / confiança

| # | Bloco | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Prime, Cranking e ASE | Motor pega rápido no primeiro giro de chave sem afogar nem apagar logo depois. | Logar partidas < 40 °C e quentes (>= 55 °C), verificando pico de giro e AFR. | `baixa` | Sem partida fria < 40 °C no mapa atual. |
| 2 | Aquecimento (WUE) | Motor anda redondo enquanto esquenta de frio até 70 °C. | Gravar um aquecimento completo de < 40 °C até 90 °C; meta λ/alvo entre 0.97 e 1.03. | `média` | 55 °C+ ajustado no v3.1; < 55 °C aguarda log frio. |
| 3 | Válvula de lenta (IAC PWM) | Giro parado próximo de 750 RPM sem disparar alto após a partida. | Logar lenta quente com ventoinha ligada e partida a 55 °C (meta pico <= 1400 RPM e lenta 730–770 RPM). | `média` | Ajustado no v3.1; aguarda teste real. |
| 4 | Avanço de lenta (idleAdv) | Segura a rotação quando o motor ameaça cair (ex. ao ligar a ventoinha) e acalma quando sobe. | Observar Spark Advance e oscilação de RPM em lenta quente. | `média` | Funcionamento confirmado no código. |

## 4. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-29 | Stage B v3.1: wueRates 55 °C+ → 100%, iacCrankDuty [60,52,42,34], idleTaperTime 15.9 → 5.0 s, iacOLPWMVal 75/80/90 °C → 24/23/22. | Reduzir pico de 1863 RPM na partida, excesso rico em 50–70 °C e lenta baixa de 683 RPM. | [`scripts/build_stage_b_v31.py`](../../scripts/build_stage_b_v31.py) | Carregar tunes/M52_StageB_2026-12-29_usuario.msq. |

## 5. Em aberto

- Gravar uma partida e aquecimento frio completo (< 40 °C → 90 °C) no Stage B v3.1.
- Testar lenta quente com ventoinha ligada e faróis acesos.

---
Voltar ao [índice dos mapas](README.md).
