<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Tabela VANOS (VVT On/Off)

Controla a solenoide do Single VANOS em modo On/Off usando MAP (kPa), independente do ITB %Load (m52ItbIgnVvtEnable = Disabled).

**Menu no TunerStudio:** `Accessories → VVT Target/Duty (ou M52 Acerto → 3.7 Tabela VANOS (VVT))`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** Na solenoide simples do M52, 0 = desligado (atrasado) e 100 = ligado (comando adiantado). Regra real do firmware (auxiliaries.cpp:816): em modo On/Off, qualquer valor interpolado abaixo de 100% vira 0% (desligado). Ou seja, o VANOS só liga exatamente dentro da área 100% (70–100 kPa e 1000–4000 RPM) — nas bordas 60↔70 kPa, 900↔1000 e 4000↔4100 RPM ele permanece desligado.

![Mapa visual — Tabela VANOS (VVT On/Off)](../img/mapas/vanos.svg)

## 1. Regiões do mapa

| # | Região | Valores hoje | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Baixa carga (desligado)** | `0%` | estabilidade, economia | Em carga baixa o motor precisa de vácuo e queima estável; manter desligado evita engasgo e perda de vácuo. | Ligar em carga baixa reduz vácuo, atrapalha a lenta e pode piorar consumo. | Já está em 0% (desligado). | Manter 0% abaixo de 70 kPa. |
| 2 | **Abaixo de 1000 RPM (desligado)** | `0%` | estabilidade | Abaixo de 1000 RPM a pressão de óleo e o fluxo são baixos; manter desligado preserva estabilidade. | Pode causar balanço ao sair com pouca rotação. | Já está em 0%. | Manter 0% até 900 RPM. |
| 3 | **Janela ligada (100%)** | `100%` | potência, dirigibilidade | Adiantar o comando de admissão entre 1000 e 4000 RPM melhora o enchimento do M52B28 em médio giro. Pelo firmware, liga só quando atinge exatamente 100% (interno = 200). | Já está em 100% (solenoide totalmente ligada). | Desligar tira torque sensível nas retomadas entre 1500 e 3500 RPM. | Manter na faixa segura de 1000–4000 RPM; conferir se o acionamento não gera degrau de AFR. |
| 4 | **Acima de 4000 RPM (desligado)** | `0%` | potência | Em giro alto o comando atrasado aproveita melhor a inércia do ar nos dutos individuais (ITBs). | Manter ligado em giro alto mata potência de topo. | Já está em 0%. | Manter desligado acima de 4100 RPM até eventual teste em dinamômetro. |

## 2. Como medir / confiança

| # | Região | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Baixa carga (desligado) | Lenta estável e cruzeiro macio sem sobreposição excessiva de válvulas. | Observar MAP em lenta e cruzeiro leve no log. | `alta` | Padrão OEM coerente para M52 Single VANOS. |
| 2 | Abaixo de 1000 RPM (desligado) | Arrancada sem tranco e lenta sem risco de ficar oscilando com comando adiantado. | Conferir se o VANOS não aciona durante partida ou lenta. | `alta` | Estável. |
| 3 | Janela ligada (100%) | Mais torque em baixas e médias rotações ao pisar fundo. | Puxada em 3ª marcha observando o momento em que o VANOS liga (1000) e desliga (logo acima de 4000 RPM) no Lambda. | `média` | Janela funcional; checar degrau exato de AFR ao desligar logo após 4000 RPM. |
| 4 | Acima de 4000 RPM (desligado) | Motor continua respirando e subindo giro livre até o corte. | Comparar puxadas em 3ª acima de 4000 RPM no virtual_dyno ou dinamômetro se mexer no ponto de desligamento. | `média` | Ponto de corte 4000→4100 RPM ainda não otimizado em dinamômetro. |

## 3. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-22 | VANOS mantido em MAP (vvtLoadSource = MAP, m52ItbIgnVvtEnable = Disabled). | Isola o acerto de combustível (ITB) do comando de válvulas. | [`docs/MAPA_DE_PROGRESSO.md`](../../docs/MAPA_DE_PROGRESSO.md) | Não reativar m52ItbIgnVvtEnable sem refazer eixo e tabela. |

## 4. Em aberto

- Validar em dinamômetro ou virtual_dyno se o desligamento ótimo nos ITBs S54 fica em 4000 RPM ou um pouco acima (ex. 4500–4800 RPM).

---
Voltar ao [índice dos mapas](README.md).
