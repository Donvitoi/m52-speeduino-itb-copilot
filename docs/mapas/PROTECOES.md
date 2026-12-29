<!-- Gerado automaticamente por scripts/build_map_docs.py a partir de dist/M52_StageB_ITB_Blended.msq e docs/mapas/mapas.json -->
# Proteções, Bicos, Sensores e Barômetro

Regras que mantêm catalisador, bloco de alumínio e injetores seguros. Inclui o comportamento real de altitude (serra e praia).

**Menu no TunerStudio:** `Tuning → Engine Protection → Common Engine Protection / Rev Limiters / AFR Protection (ou M52 Acerto → 1.1..1.7, 3.3, 7.1..7.4, 8.1 e 8.4)`  
**Fonte numérica:** [`dist/M52_StageB_ITB_Blended.msq`](../../dist/M52_StageB_ITB_Blended.msq) (`Speeduino 2025.01.7 M52v3.1-LTPS-AVR`, Tue Dec 29 2026)

> **Nota:** Com hardRevMode = Coolant based, o valor de hardRevLim é IGNORADO pelo firmware: quem define o teto de giro é coolantProtRPM, interpolado em passos de 100 RPM logo após 98 °C (5700 RPM em 100 °C, 4500 RPM em 102 °C e 3000 RPM em 106 °C). E sobre altitude: no firmware (speeduino.ino:1266 e corrections.cpp:129–130), o pulso é proporcional a VE × (MAP / Baro) × baroFuelTable. Como baroFuelTable vale Baro / 92 (ex.: 76% em 70 kPa, 100% em 92 kPa, 113% em 104 kPa), o produto final é proporcional ao MAP absoluto — o que está correto. A chave baroCorr é uma flag sem uso no firmware.

![Gráfico — Proteções, Bicos, Sensores e Barômetro](../img/mapas/protecoes.svg)

## 1. Parâmetros atuais no `.msq`

| Constante | Valor |
| :--- | :--- |
| `engineProtectType / hardCutType` | `Fuel Only / Full` |
| `SoftRevLim + fine / hardRevLim / hyst` | `6600.0 + 50.0 / 6800.0 / 120.0 RPM` |
| `hardRevMode` | `Coolant based` |
| `coolantProtTemp → coolantProtRPM` | `[0.0 40.0 70.0 98.0 102.0 106.0] °C → [6800.0 6800.0 6800.0 6800.0 4500.0 3000.0] RPM` |
| `reqFuel / injOpen / dutyLim / stoich` | `13.4 ms / 0.9 ms / 85.0% / 14.7` |
| `m52TpsFailEnable (ADC min..max)` | `Enabled (15.0..252.0, fallback=0.0)` |
| `dwellcrank / dwellrun / dwellLim` | `6.0 / 2.0 / 8.0 ms` |
| `useExtBaro / baroPin / multiplyMAP / baroCorr` | `Yes / A5 / Baro / Off (não usada)` |
| `baroFuelBins → baroFuelValues` | `[70.0 76.0 82.0 88.0 92.0 98.0 104.0 112.0] → [76.0 83.0 89.0 96.0 100.0 107.0 113.0 122.0]%` |
| `fanEnable / fanSP / fanHyster` | `On/Off / 95.0 °C / 4.0 °C` |
| `knock_mode / flexEnabled` | `Off / Off` |
| `afrProtectEnabled (limiares)` | `Table mode (>=3500.0 RPM, >=80.0 kPa, >=60.0 %TPS, desvio 1.4 AFR / 0.095 λ, 0.8 s)` |

## 2. Blocos e comportamento

| # | Bloco | Objetivo | Por que está assim | Se aumentar | Se diminuir | Limite |
| :-: | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | **Corte Fuel Only e catalisador** | proteção | Spark Only joga combustível cru no catalisador e derrete a colmeia. O fork M52 trava qualquer tentativa de Spark Only para Fuel Only. Com hardRevMode = Coolant based, coolantProtRPM é interpolado em passos inteiros de 100 RPM após 98 °C (5700 RPM em 100 °C, 4500 em 102 °C e 3000 em 106 °C). | Não aumentar acima de 6800 RPM nem desativar Fuel Only. | Reduza as 4 primeiras células de coolantProtRPM (0–98 °C) e SoftRevLim em dias muito frios ou ao nível do mar. | Fuel Only, Full cut, Soft 6650 / Hard 6800 / Hyst 120 RPM. |
| 2 | **Injetores Bosch 052 e dutyLim** | proteção | Com reqFuel = 13.4 ms e E100, os bicos Bosch 0 280 156 052 @ 5 bar batem 85% duty perto de 6800 RPM em SP quente. Em ar mais denso (SP frio ou praia), o limite chega antes. | Subir dutyLim acima de 85% pode impedir o bico de fechar corretamente e empobrecer de repente. | Reduz a potência máxima disponível antes do corte. | dutyLim <= 85%. Teto prático de giro: <= 5900 RPM (SP frio <= 15 °C), <= 5500 (praia 25 °C), <= 5200–5300 (praia 15 °C). |
| 3 | **Barômetro, praia/serra e Charge Temp** | proteção, estabilidade | O pulso é proporcional a VE × (MAP / Baro) × baroFuelTable, e a tabela vale Baro / 92 (ex.: 100% em 92 kPa, 107% em 98 kPa). O produto cancela o Baro e mantém o cálculo proporcional ao MAP absoluto. A chave baroCorr no .msq não é usada pelo código. Charge Temp limita a elevação térmica a zero a partir de 85% de carga. | Subir além de Baro / 92 enriquece demais ao mudar de altitude. | Abaixar ou aplainar a tabela empobrece em altitude mais baixa (na praia ficaria cerca de 9% pobre). | Não zere nem aplaine a baroFuelTable: na praia ficaria cerca de 9% pobre. Ao ir à praia, baixe coolantProtRPM (0–98 °C) e SoftRevLim pelo limite dos bicos. |
| 4 | **Failsafe TPS, dwell, ventoinha e Flex** | proteção | TPS invertido (240→45) entra em failsafe fora de 15..252 ADC. Dwell de 2.0 ms protege as bobinas em Wasted COP. Ventoinha liga em 95 °C (histerese 4 °C). Flex está Off e neutralizado (flexAdvAdj = 0°, fuelTempValues = 100%). | Dwell alto demais superaquece bobinas e IGBTs. | Dwell baixo demais pode falhar centelha em carga alta. | Se ativar flexEnabled no futuro, volte reqFuel para 8.5 ms e multiplique taeRates por 1.57. |

## 3. Como medir / confiança

| # | Bloco | O que sente no carro | Como medir | Confiança | Status |
| :-: | :--- | :--- | :--- | :-: | :--- |
| 1 | Corte Fuel Only e catalisador | Corte suave em 6650 RPM e corte total de combustível em 6800 RPM (e cai de forma progressiva logo acima de 98 °C). | Conferir campos de corte e CLT no log (nos testes atuais, CLT chegou a 102 °C). | `alta` | Invariante de hardware protegido no firmware. |
| 2 | Injetores Bosch 052 e dutyLim | Mistura segura em plena carga enquanto houver margem de vazão. | Checar canal Duty Cycle em WOT no log. | `alta` | No limite em WOT; exige respeito ao teto de giro ou bicos maiores no futuro. |
| 3 | Barômetro, praia/serra e Charge Temp | O carro acompanha subidas de serra e descidas ao nível do mar sem precisar mexer na VE. | Comparar Lambda em viagem real SP ↔ serra/praia. | `média` | Matemática confirmada no código; falta viagem real para validar serra/praia. |
| 4 | Failsafe TPS, dwell, ventoinha e Flex | Evita WOT fantasma por fio solto no TPS, bobinas quentes e interferência de tabela Flex. | Verificar voltagem, CLT e status de failsafe nos logs. | `alta` | Configuração ativa e segura. |

## 4. Decisões

| Data | O que mudou | Por quê | Evidência | Como desfazer |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-28 | Tabelas latentes de Flex Fuel neutralizadas (flexAdvAdj = 0, fuelTempValues = 100%). | Evitar correção acidental caso o sensor flex venha a ser habilitado sem recalibrar reqFuel. | [`README.md`](../../README.md) | Não reverter. |
| 2026-12-29 | Registro sobre arrefecimento: CLT ficou >= 100 °C em 41.1% do log de 28/12 (pico 102 °C) parado em lenta. | Problema físico de arrefecimento (não de mistura). Com hardRevMode = Coolant based, o limite começa a cair logo após 98 °C. | [`docs/MAPA_DE_PROGRESSO.md`](../../docs/MAPA_DE_PROGRESSO.md) | Resolver fisicamente o sistema de arrefecimento. |

## 5. Em aberto

- Resolver fisicamente CLT >= 100 °C (nível, sangria, ventoinha, termostática, bomba d'água em lenta).
- Validar em viagem real (serra/praia) o comportamento combinado de multiplyMAP=Baro e baroFuelTable.

---
Voltar ao [índice dos mapas](README.md).
