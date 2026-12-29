<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Malha Fechada Wideband (EGO) e Atraso

Usa a sonda wideband para corrigir pequenos desvios do dia a dia sobre uma VE já correta. Para acertar a tabela de VE, prefira malha aberta primeiro.

**Menu no TunerStudio:** `Tuning → AFR/O2 e M52 Advanced → EGO Transport Delay (ms vs RPM) (ou M52 Acerto → 6.1 e 6.2)`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** Estado real do arquivo .msq hoje: egoAlgorithm = Simple (NÃO PID) e egoLimit = 10%. O firmware M52 também trava o EGO em malha aberta a partir de 85% de carga (libera <= 80%) para proteger contra sonda ruim em WOT.

![Gráfico — Malha Fechada Wideband (EGO) e Atraso](../img/mapas/malha_fechada.svg)

## 1. Parâmetros atuais no `.msq`

| Constante | Valor |
| :--- | :--- |
| `egoType / egoAlgorithm` | `Wide Band / Simple` |
| `egoLimit / egoCount` | `±10.0% / 8.0 ign.` |
| `egoTemp / egoRPM / egoTPSMax` | `70.0 °C / 1000.0 RPM / 70.0%` |
| `egoMAPMin..egoMAPMax` | `26.0..78.0 kPa` |
| `ego_min_lambda..ego_max_lambda` | `0.735..1.075` |
| `ego_sdelay` | `40.0 s` |
| `m52EgoDelayEnable` | `Enabled` |
| `egoDelayRpmBins → egoDelayMs` | `[800.0 1500.0 2500.0 3500.0 5000.0 6500.0] → [480.0 320.0 220.0 160.0 120.0 100.0] ms` |

## 2. Blocos e comportamento

| # | Bloco | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Algoritmo e autoridade EGO** | estabilidade, economia, proteção | Simple com ±10% e 8 ignições por passo é estável e previsível enquanto a VE ainda está sendo refinada. Quando a VE estiver fechada, pode-se avaliar PID com KD=0 e meta de oscilação ±5%. | Mais autoridade mascara erros grandes de VE e aumenta risco se a sonda falhar. | Menos capacidade de corrigir mudanças de tempo/combustível, porém mais seguro. | Manter 10% (não aumentar) e nunca usar EGO em WOT. |
| 2 | **Janelas de atuação e trava de alta carga** | proteção, estabilidade | Só atua com CLT > 70 °C, RPM > 1000, TPS <= 70%, MAP 26–78 kPa, após 40 s da partida (ego_sdelay), e o firmware trava em malha aberta >= 85% de carga. | Permitir EGO em WOT ou com sonda fria pode empobrecer o motor sob carga. | Reduz a faixa onde há correção automática. | Manter trava em alta carga (>= 85% load) e ego_sdelay = 40 s. |
| 3 | **Atraso de transporte (egoDelayMs)** | estabilidade | Os gases levam mais tempo para ir da válvula até a sonda em giro baixo (480 ms a 800 RPM) do que em giro alto (100 ms a 6500 RPM). O firmware também reinicia essa espera ao sair de DFCO/WOT. | Resposta mais lenta, porém sem oscilação. | Resposta rápida demais faz a mistura ficar indo e voltando sem parar. | Curva decrescente com o RPM. |

## 3. Como medir / confiança

| # | Bloco | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Algoritmo e autoridade EGO | Correção fina em cruzeiro mantendo a mistura grudada no alvo. | Observar canal EGO Correction em cruzeiro; meta 95–105% (±5%). | `média` | Ativo em Simple ±10%. |
| 2 | Janelas de atuação e trava de alta carga | Impede a sonda de bagunçar a lenta, motor frio ou plena carga. | Confirmar no log que EGO Correction fica em 100% em DFCO, WOT e primeiros 40 s. | `alta` | Garantido por código e configuração. |
| 3 | Atraso de transporte (egoDelayMs) | Evita que a malha fechada fique oscilando entre rico e pobre. | Ver se EGO Correction fica estável sem oscilar em cruzeiro constante. | `média` | Ativo. |

## 4. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-22 | Inibição automática de EGO em >= 85% load (libera <= 80%) e espera pós-DFCO adicionados no firmware. | Protege contra sonda travada em plena carga e evita overshoot rico após DFCO. | [`docs/specs/w07_ego_delay_corrections.md`](../../docs/specs/w07_ego_delay_corrections.md) | Comportamento de proteção do firmware M52 v3. |

## 5. Em aberto

- Confirmar calibração física da sonda ODG Dakar (0.2 V = 8.6 AFR / 4.8 V = 17.3 AFR no .ini; checar divergência com mostrador).
- Avaliar passagem de Simple para PID (KD=0) somente após validar a VE do v3.1.

---
Voltar ao [índice dos mapas](README.md).
