# Revisão Geral e Auditoria Independente — 22/12/2026

Revisores independentes examinaram o plugin **M52 Co-Pilot**, os antigos apps (painel web e VE Studio), o firmware ATmega2560 e todos os arquivos de mapa (`.msq` / `.table`). Os números abaixo vêm dos cinco logs reais de 21 e 22/12/2026, salvo quando explicitamente indicado como simulado.

## 1. Prioridades físicas no carro (por ordem de risco)

| # | Achado | O que fazer |
| :-- | :--- | :--- |
| 1 | **Água a 104 °C.** Ficou 6 min 38 s a `100 °C` ou mais, 3 min 7 s a `103 °C` ou mais, e nada no mapa reage. A ventoinha da ECU está em `Off` e a saída dela fica fora do chicote original. | Resolver ventoinha, termostática e sangria antes de qualquer puxada. Acima de `100 °C` o M52 Co-Pilot pausa o aprendizado; aos `103 °C` emite alerta de parada. |
| 2 | **A ECU reiniciou com o motor a 2.785 RPM**, quando o TunerStudio reabriu a porta USB (~0,9 s sem faísca nem injeção, simulado). | Conecte o TunerStudio **antes** da partida e nunca reconecte andando. Para resolver em hardware: conferir fio `D43 → RESET` na placa e usar `Reset Control = Serial Command`. |
| 3 | **Injetores no limite acima de 6.000 RPM.** O pulso é cortado em `80%` de duty; a mistura só ficou no alvo porque o ar estava quente. Com ar a `20 °C`, a previsão é `λ 0,91–0,93` entre 6.300 e 6.500 RPM (para alvo `0,85`). | Medir pressão de combustível e confirmar o código/vazão dos injetores. Até lá, evitar WOT acima de 6.000 RPM em dia frio. |
| 4 | **Mapa em kPa só vale perto de São Paulo** (`Baro 91–95 kPa`). Na serra (`88 kPa`), WOT cai numa linha mais pobre (`λ ~ 1,0`). Ao nível do mar fica ~9% pobre. | Na serra, evitar pé no fundo. Antes de descer ao litoral, usar **Ajustar altitude** na Fase 1 do Co-Pilot. O Stage B novo resolve os dois casos. |
| 5 | **Marcha lenta quente com 3° de avanço.** A `Spark Table 2` (`Added` por TPS) retira `10°` com o pedal solto, esquentando o motor. | Testar lenta com `8–12°` e observar temperatura e estabilidade. |
| 6 | **Transientes de aceleração (`Accel Time = 40 ms`).** `40 ms` é menos que um ciclo de 4 tempos abaixo de 3.000 RPM. Em 22/12, 18 das 21 pisadas que pareceram pobres já vinham pobres do buraco de VE em 60–66 kPa; nas 6 que começaram e terminaram no alvo, só 2 passaram de `0,15 s` (mediana `0,13 s`). Sem AE nenhum (21/12), a mediana limpa foi `0,33–0,40 s`. | Acerte a VE primeiro com o **Stage A v2**. Só depois faça quatro pisadas rápidas na Fase 6 do Co-Pilot (ela descarta pisadas com VE fora do alvo) para ver se `40 ms` ainda falta neste motor. |

## 2. Erros anteriores que identificamos e corrigimos

- **Vale pobre em 60–66 kPa:** já existia no mapa de novembro, foi copiado para o preset e ficou invisível porque filtros de "AFR válido" (incluindo VEAL) descartavam leituras no limite pobre da sonda. Entre 1.400 e 2.200 RPM a sonda ficou travada em `λ 1,18` em 97% do tempo estável nessa faixa. O **Stage A v2** fecha esse vale ([ver análise detalhada](VE_STAGE_A_V2.md)).
- **Fase 2 nos logs de 22/12:** havia dados suficientes para extrair a curva de virada (tabela abaixo).
- **Stage B anterior com unidade errada:** gravava pedal linear em `itbSwitchTps` com `Non-Linear TPS` ligado (enriquecia 40–80% em pedal leve). **Apague qualquer `M52_StageB_ITB_Blended.msq` anterior a 22/12/2026.** O novo entrega 97%–100% do combustível do Stage A na mediana de cada faixa de pedal.
- **`Reset Control`:** havia sido trocado para `Prevent When Running`, que entra em loop de reset se o fio D43→RESET existir. Voltou para `Serial Command`.
- **Painel web e VE Studio:** o painel web gravava linha errada da VE, movia eixo e sobrescrevia Undo (aposentado em [`archive/legacy_web_copilot/`](../archive/legacy_web_copilot/) sem acesso à serial); o VE Studio recusava 100% dos logs reais (removido).
- **Ignição em carga ITB com eixo em kPa:** somava até `+9°` em carga alta (e chegou a `+4°` no log de 21/12). Ignição e VANOS permanecem em MAP.

## 3. Auditoria independente do M52 Co-Pilot (`tunerstudio/M52-CoPilot.jar`)

Duas rodadas de revisão adversarial encontraram **14 falhas comprovadas** antes da entrega (12 na 1ª rodada + 2 na 2ª rodada). Todas foram corrigidas com testes de regressão próprios (`118/118` em `EngineTest` + 5 logs reais, `43/43` em `HostTest`).

A revisão independente final em `snap7` emitiu **GO condicional** (condicionado ao primeiro teste parado no TunerStudio MS 3.3.01 / Mac antes de dirigir). Cinco proteções críticas reforçadas na auditoria:

1. Bloqueio de troca da curva de virada quando o modo ITB já está ligado (sem refazer a VE).
2. Exigência de prova de orientação `VE1` em 25 pontos distintos (4 layouts possíveis) antes de montar Stage B ou gravar VE em RAM.
3. Desarme e bloqueio de religação com sonda parada (3 s) ou presa no limite pobre (20 s), sem deixar avisos secundários esconderem o `STOP`.
4. Proteção da linha de 50% de carga em ITB (= 90% do Baro) como carga alta, proibindo retirada de combustível na rua.
5. Descarte de pisadas na Fase 6 quando a VE já estava fora do alvo antes ou depois da abertura, mais teto de `30%` no bin lento de `taeRates[0]`.

**Ressalvas não-bloqueantes:** se a sonda falhar presa no limite pobre por mais de 20 s, pare e verifique o sensor em vez de continuar rodando esperando normalizar (o plugin bloqueia todas as gravações, mas o aprendiz segue acumulando amostras ricas em memória até o reinício da sessão); e o alerta de ponto em carga alta no modo MAP verifica a partir de 85 kPa (o plugin nunca altera ignição).

## 4. Fase 2 — Pontos de virada extraídos dos logs

| RPM | Pedal linear (MAP = 90% Baro) | Valor mapeado (c/ NL-TPS) | Confiança |
| :--- | :--- | :--- | :--- |
| 800 | 8,5% | 26,5% | Fraca (4 passagens) |
| 1.500 | **11,0%** | **32,0%** | Firme |
| 2.500 | **14,5%** | **38,0%** | Firme |
| 4.000 | 18,0% | 44,5% | Média |
| 5.500 | 20,5% | 48,5% | Estimativa |
| 7.000 | 23,0% | 51,5% | Estimativa (acima do corte) |

O **M52 Co-Pilot** faz a conversão entre pedal linear e valor mapeado automaticamente ao montar o Stage B.

## 5. Firmware ATmega2560

O firmware em produção no carro (`dist/speeduino_m52_202501.7_pazi88.hex`, `SHA-256: d3cfbf5e...`) não tem defeito que impeça o uso do Stage A v2. Identificamos três melhorias para uma versão futura (`fix/firmware-v3.1`, commit `9bcec38`, **não mesclada**):

- Byte corrompido na serial pode pausar injeção/faísca por até 0,39 s (simulado; nunca observado nos logs).
- Em falha de TPS com modo ITB ligado, o fallback de carga sai na escala errada e enriquece ~45%.
- O canal `M52 ITB Load` fica retido em 50 após desligar o ITB.

**Não grave `fix/firmware-v3.1` ainda:** a correção final após a rejeição da 1ª versão ainda aguarda nova rodada de revisão independente e validação em bancada.

## 6. O que foi conferido vs. o que NÃO foi testado

- **Conferido:** eixos, alvos de mistura do Stage A, cortes de giro (`Fuel Only` 6650/6800 RPM), dwell, layout da Page 15, sentido do EGO e fórmula exata Q8 da VE (bate com o `VE1` da ECU em todos os **19.802 registros** dos 5 logs).
- **NÃO testado:** execução dentro do **TunerStudio MS 3.3.01 real**, no **Mac** e no **carro real**; detecção de detonação; partida a frio abaixo de `28 °C`; causa raiz da queda de USB que precedeu o reinício.
