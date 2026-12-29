<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Transientes: AE, DFCO e X-Tau

Controla o combustível nas mudanças rápidas do acelerador (pisada e alívio). Sempre acerte a VE antes de mexer aqui.

**Menu no TunerStudio:** `Tuning → Acceleration Enrichment (ou M52 Acerto → 4.1 Aceleracao (AE) e DFCO)`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** X-Tau (Wall-Wetting) permanece DESLIGADO no carro (m52XTauEnable = Disabled). Nunca ligue X-Tau com taeRates ativo nem antes de validação completa em bancada.

![Gráfico — Transientes: AE, DFCO e X-Tau](../img/mapas/transientes.svg)

## 1. Parâmetros atuais no `.msq`

| Constante | Valor |
| :--- | :--- |
| `taeBins (%/s)` | `10.0 260.0 480.0 850.0` |
| `taeRates (%)` | `6.0 75.0 110.0 125.0` |
| `aeTime / taeThresh / taeMinChange` | `120.0 ms / 20.0 %/s / 0.5%` |
| `aeColdPct (taper)` | `130.0% (-10.0..60.0 °C)` |
| `aeTaper (RPM)` | `1000.0..5000.0` |
| `dfcoEnabled / RPM / Hyster` | `On / 1500.0 / 200.0` |
| `dfcoTPSThresh / Delay / MinCLT` | `1.0% / 0.5 s / 55.0 °C` |
| `dfcoTaper` | `On (0.5 s, fuel=0.0, adv=0.0)` |
| `m52XTauEnable` | `Disabled` |

## 2. Blocos e comportamento

| # | Bloco | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Enriquecimento de aceleração (AE)** | dirigibilidade, potência | Quando a borboleta abre rápido, parte do etanol gruda na parede do duto. No log de 28/12, abaixo de 2500 RPM havia pico pobre por mediana 0.27 s; o v3.1 subiu aeTime 80→120 ms e ajustou taeRates. | Corta o buraco pobre ao pisar, mas excesso dá engasgada rica e cheiro de etanol. | Buraco pobre e hesitação em pisadas rápidas. | Testar em pisadas limpas onde a VE antes/depois já esteja no alvo. |
| 2 | **Corte na desaceleração (DFCO)** | economia, dirigibilidade, proteção | Com dfcoDelay = 2.0 s sobravam milhares de leituras ricas (0.89 λ) ao tirar o pé. O v3.1 baixou para 0.5 s e ligou dfcoTaper (0.5 s, fuel=0, adv=0). Entra acima de dfcoRPM+dfcoHyster (1700 RPM) e solta até 1500 RPM. | Aumentar dfcoDelay deixa a desaceleração rica e desperdiça combustível; aumentar dfcoRPM tira economia. | Delay muito curto pode dar tranco em trocas de marcha lentas. | dfcoMinCLT >= 55 °C e dfcoTaperAdvance = 0 para não mexer no ponto durante o corte. |
| 3 | **X-Tau (Wall-Wetting) — desligado** | proteção, estabilidade | Na ATmega2560 o modelo X-Tau completo consumia ~590 µs/chamada. Existe uma versão otimizada isolada em outra branch (~198 µs/chamada), mas ainda sem revisão final nem teste de bancada. | Não ligar diretamente no carro. | Já desligado. | Manter Disabled até validação em bancada ou migração para STM32. |

## 3. Como medir / confiança

| # | Bloco | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Enriquecimento de aceleração (AE) | Resposta instantânea ao pisar rápido, sem engasgo ou buraco pobre. | Fazer 6+ pisadas rápidas abaixo e acima de 2500 RPM; meta pico pobre <= 0.15 s. | `baixa` | Stage B v3.1 (aeTime 120 ms, taeRates [6,75,110,125]) ainda não rodado. |
| 2 | Corte na desaceleração (DFCO) | Economia ao descer serra/tirar o pé e retorno suave sem tranco. | Tirar o pé acima de 2500 RPM e ver tempo até PW=0 e suavidade no retorno. | `baixa` | v3.1 (delay 0.5 s, taper 0.5 s) ainda não testado. |
| 3 | X-Tau (Wall-Wetting) — desligado | Sem efeito hoje; o transiente depende exclusivamente do AE tradicional. | Não aplicável no carro enquanto estiver desligado. | `alta` | Desligado por segurança. |

## 4. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-29 | Stage B v3.1: aeTime 80→120 ms, taeRates [6,75,110,125], dfcoDelay 2.0→0.5 s, dfcoTaper On (0.5 s, fuel=0, adv=0). | Encurtar pico pobre < 2500 RPM e eliminar 4.167 leituras ricas na desaceleração. | [`scripts/build_stage_b_v31.py`](../../scripts/build_stage_b_v31.py) | Carregar tunes/M52_StageB_2026-12-29_usuario.msq. |

## 5. Em aberto

- Validar 6+ pisadas rápidas abaixo de 2500 RPM com o v3.1.
- Validar entrada e saída do DFCO com delay 0.5 s e taper 0.5 s.
- Lembrar: se um dia ligar Flex Fuel e voltar reqFuel para 8.5 ms, multiplicar taeRates por 1.57.

---
Voltar ao [índice dos mapas](README.md).
