<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Tabela Alvo de Lambda (Mistura Ar/Combustível)

Define a mistura desejada (em λ) em cada regime. Com incorporateAFR = Yes, mudar o alvo aqui altera diretamente o combustível pedido sem mexer na VE.

**Menu no TunerStudio:** `Tuning → Lambda Target Table (ou M52 Acerto → 2.3 Tabela Alvo Lambda)`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** Menor λ = mais rico (mais combustível). 1.00 λ = estequiométrico (14.7 na escala gasolina do TunerStudio). No E100, 0.85 λ dá potência segura em plena carga. A tabela espelhada afrTable deve permanecer sincronizada.

![Mapa visual — Tabela Alvo de Lambda (Mistura Ar/Combustível)](../img/mapas/lambda.svg)

## 1. Regiões do mapa

| # | Região | Valores hoje | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Lenta e cruzeiro** | `1.00λ` | economia, estabilidade, proteção | 1.00 λ é o ponto ideal para o catalisador trabalhar e para menor consumo em uso leve. | Mais pobre (> 1.00 λ): pode economizar um pouco, mas reduz margem de estabilidade e aquece mais. | Mais rico (< 1.00 λ): gasta mais e reduz eficiência do catalisador em cruzeiro. | Manter 1.00 λ (0.98–1.02 λ no uso real). |
| 2 | **Giro alto com pouca carga** | `0.92–0.99λ` | proteção, dirigibilidade | Mesmo com carga baixa, girar a partir de 4200 RPM gera mais calor interno; a rampa suave (0.99 → 0.92 λ) resfria e evita pico pobre na retomada. | Menos margem térmica em alta rotação com acelerador parcial. | Mais consumo e leve perda de limpeza em uso esportivo leve. | Não subir acima de 1.00 λ a partir de 4200 RPM. |
| 3 | **Rampa de entrada de carga** | `0.90–0.97λ` | dirigibilidade, economia | Evita um salto brusco de 1.00 para 0.85 λ bem na virada dos ITBs (44=0.97, 50=0.93, 54=0.90). | Transição mais econômica, porém com menos margem contra hesitação e calor. | Mais resposta e segurança ao entrar carga, mas o consumo urbano sobe. | Manter rampa contínua (nunca ficar mais pobre ao subir carga). |
| 4 | **Carga parcial forte** | `0.86–0.88λ` | potência, proteção | Em carga alta o ar já está denso e o risco de detonação sobe; 0.88–0.86 λ resfria a câmara e aproxima do torque máximo. | Aumenta risco de detonação e temperatura de escape em subida longa. | Mistura mais fria e segura, mas perde um pouco de economia e limpeza. | Não passar de 0.90 λ em 68 %Load. |
| 5 | **Pé embaixo (WOT)** | `0.85λ` | potência, proteção | 0.85 λ (equivalente a 12.5 AFR na escala gasolina) é a faixa clássica de potência segura em motor aspirado sem sensor de detonação ativo. | Mais pobre em plena carga: perigo real de detonação no bloco de alumínio. | Mais seguro termicamente, porém consome mais duty dos bicos Bosch 052 (já no limite de 85%). | Manter <= 0.85 λ em >= 76 %Load; nunca empobrecer para economizar duty cycle. |

## 2. Como medir / confiança

| # | Região | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Lenta e cruzeiro | Marcha lenta limpa e cruzeiro econômico sem cheiro excessivo de etanol. | Comparar wideband com 1.00 λ em lenta e cruzeiro estável. | `alta` | Padrão estequiométrico consolidado. |
| 2 | Giro alto com pouca carga | Segurança ao aliviar o pé em alta rotação ou andar em marcha curta. | Conferir logs de alívio/cruzeiro curto a partir de 4200 RPM. | `média` | Teto por RPM inserido no Stage B v3.1; ainda não rodado. |
| 3 | Rampa de entrada de carga | Passagem suave de carro de rua para aceleração forte, sem solavanco nem buraco. | Avaliar suavidade da aceleração progressiva entre 40 e 58 %Load. | `média` | Rampa suavizada no v3.1; aguarda teste em rua. |
| 4 | Carga parcial forte | Retomada firme e segura em ultrapassagens sem usar o curso todo do pedal. | Conferir Lambda real em acelerações de meio-pedal em 3ª marcha. | `média` | Definido no Stage B v3.1; aguarda teste em rua. |
| 5 | Pé embaixo (WOT) | Força cheia até alta rotação com câmara refrigerada pelo etanol. | Puxada em 3ª marcha monitorando Lambda real e duty cycle dos injetores. | `alta` | Alvo padrão seguro; validação > 5000 RPM pendente. |

## 3. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-29 | Rampa suavizada: 40=1.00, 44=0.97, 50=0.93, 54=0.90, 58=0.88, 62=0.87, 68=0.86, >=76=0.85, mais teto por RPM a partir de 4200 RPM. | Eliminar degrau brusco na entrada de carga mantendo 0.85 λ em WOT e 1.00 λ em cruzeiro. | [`scripts/build_stage_b_v31.py`](../../scripts/build_stage_b_v31.py) | Carregar tunes/M52_StageB_2026-12-29_usuario.msq. |

## 4. Em aberto

- Conferir mostrador físico da ODG Dakar contra leitura no TunerStudio (divergência <= 0.1 AFR).
- Confirmar em rua se a transição 44–54 %Load está suave sem consumo excessivo.

---
Voltar ao [índice dos mapas](README.md).
