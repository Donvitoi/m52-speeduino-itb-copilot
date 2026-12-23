# Análise Profunda da Tabela VE — Stage A v1 → Stage A v2

Este documento explica **o que mudou na tabela de VE**, **por que o eixo de carga foi redesenhado** e **qual a evidência medida nos logs reais de 21 e 22/12/2026** (452 segundos efetivos em regime permanente + passagens transitórias descontando o filme de parede) para cada região do mapa.

![Heatmap comparativo da VE Stage A v2](img/stage_a_v2_ve.png)

> **Arquivos prontos:** [`dist/M52_StageA_ReadyToRun.msq`](../dist/M52_StageA_ReadyToRun.msq) (tune completo) · [`tunes/M52_StageA_v2_VE.table`](../tunes/M52_StageA_v2_VE.table) (apenas a tabela VE nova) · [`tunes/M52_StageA_anterior_VE.table`](../tunes/M52_StageA_anterior_VE.table) (backup da tabela anterior).

---

## 1. Redesenho do Eixo Y (`fuelLoadBins`, em kPa)

| Eixo | 16 linhas de pressão (kPa) |
| :--- | :--- |
| **Anterior (Stage A v1)** | `16, 20, 26, 30, 36, 40, 46, 50, 56, 60, 66, 70, 80, 90, 100, 106` |
| **Novo (Stage A v2)** | `16, 20, 26, 30, 36, 40, 46, 50, 56, 62, 70, 76, 80, 84, 88, 90` |

**Por que essa mudança importa tanto em um M52 aspirado com 6 ITBs em São Paulo (`Baro ≈ 91–92 kPa`):**

1. **Fim das linhas mortas (`100` e `106 kPa`):** um motor aspirado a 760 m de altitude nunca atinge 100 ou 106 kPa. Eram 2 das 16 linhas (12,5% da tabela) completamente inutilizadas.
2. **Triplicamos a resolução na zona crítica de saturação dos ITBs (`70 → 90 kPa`):** em ITBs, o coletor satura perto de 82–90 kPa muito antes de o pedal chegar a 100%. Antes havia apenas três linhas grossas (`70`, `80`, `90`), misturando meio-pedal forte (`84–88 kPa`) com plena carga real (`90–92 kPa`). Agora são **seis linhas (`70, 76, 80, 84, 88, 90`)**, com passos de `4 kPa` e `2 kPa` no topo.
3. **Unificação de `60` e `66` em `62 kPa`:** liberou a terceira linha necessária para o topo sem perder controle do cruzeiro médio.

---

## 2. Resultado Medido por Região (5 logs reais, 452 s efetivos)

Comparação usando o lookup exato **Q8 do firmware ATmega2560** sobre todas as amostras válidas em regime permanente:

| Região | Tempo útil (no limite λ ≥ 1,17) | Erro médio (MAE) | Mediana do erro | Tempo `> 5%` pobre |
| :--- | :---: | :---: | :---: | :---: |
| **1. Marcha Lenta** (`400–1.100 RPM · 20–46 kPa`) | 162,4 s (0,0 s) | `2,61% → 2,04%` | `+1,0% → +0,2%` | **`11,5% → 0,6%`** |
| **2. Desaceleração / Baixo MAP** (`16–26 kPa`) | 35,7 s (3,6 s) | `11,56% → 3,20%` | `+11,0% → +0,6%` | **`90,6% → 8,2%`** |
| **3. Cruzeiro Leve** (`1.100–4.300 RPM · 28–56 kPa`) | 76,3 s (0,0 s) | `5,81% → 2,60%` | `+4,4% → +0,2%` | **`45,3% → 4,0%`** |
| **4. O Vale Pobre** (`1.400–4.300 RPM · 57–69 kPa`) | 16,0 s (**15,7 s**) | **`18,39% → 0,13%`** | **`+18,3% → 0,0%`** | **`100,0% → 0,4%`** |
| **5. Carga Média / Pré-WOT** (`70–85 kPa`) | 64,8 s (2,0 s) | `4,12% → 3,01%` | `-2,0% → -0,6%` | `6,8% → 7,2%` |
| **6. Plena Carga / WOT** (`86–92 kPa · TPS > 70%`) | 61,0 s (0,0 s) | `4,30% → 2,56%` | `+1,4% → -1,7%` | **`24,2% → 2,1%`** |
| **Mapa Inteiro** *(validação cruzada 6-fold: `2,97%`)* | **452,0 s** (21,4 s) | **`5,16% → 2,61%`** | `+1,8% → -0,2%` | **`27,9% → 3,1%`** |

---

## 3. O Porquê de Cada Mudança por Região

### Região 1 — Marcha Lenta (`400–1.100 RPM · 20–46 kPa`)
- **O que mudou:** ajustes cirúrgicos de `+1% a +6%` em `800–1.100 RPM / 36–46 kPa` (ex.: `800 RPM / 36 kPa`: `90 → 95`; `1.100 RPM / 40 kPa`: `100 → 108`), e `-5%` em `600 RPM / 30 kPa` (`87 → 83`).
- **Por quê:** com o motor quente, a lenta operava levemente pobre (+1% a +5%) quando a carga subia por ventoinha/alternador ou na saída em 1ª marcha. O ajuste zerou o tempo `> 5%` pobre de `11,5%` para `0,6%`.

### Região 2 — Desaceleração e Baixo MAP (`16–26 kPa`)
- **O que mudou:** acréscimo consistente de **`+5% a +15%`** em `800–2.700 RPM / 20–26 kPa` (ex.: `2.000 RPM / 26 kPa`: `61 → 70`, `+15%`; `1.400 RPM / 26 kPa`: `70 → 79`, `+13%`).
- **Por quê:** nos logs, `90,6%` do tempo estável abaixo de 28 kPa (antes do DFCO cortar ou ao retomar o acelerador suavemente) rodava mais de 5% pobre (mediana `+11%` faltando combustível). Isso gerava hesitação e tranco ao encostar o pé saindo de freio-motor.

### Região 3 — Cruzeiro Leve (`1.100–4.300 RPM · 30–56 kPa`)
- **O que mudou:** enriquecimento progressivo de **`+3% a +15%`** entre `1.400` e `3.500 RPM` nas linhas `40–56 kPa` (ex.: `2.700 RPM / 46 kPa`: `73 → 84`, `+15%`; `3.500 RPM / 56 kPa`: `66 → 75`, `+14%`).
- **Por quê:** os logs mostraram erro mediano de `+4,4%` pobre nessa faixa de rua — quase metade do cruzeiro (`45,3%`) ficava mais de 5% abaixo do alvo de `1,00 λ`. Corrigir essa base também melhora a resposta de pedal sem depender de AE exagerado.

### Região 4 — O Vale Pobre (`1.400–4.300 RPM · 57–69 kPa` → linha `62 kPa`)
- **O que mudou:** a maior correção do mapa: **`+22% a +54%`** em `62 kPa` de `1.400` a `4.300 RPM`:
  - `1.400 RPM / 62 kPa`: `85,7 → 108` (`+26%`)
  - `2.000 RPM / 62 kPa`: `74,7 → 92` (`+23%`)
  - `2.700 RPM / 62 kPa`: `54,0 → 83` (**`+54%`**)
  - `3.500 RPM / 62 kPa`: `57,3 → 77` (**`+34%`**)
  - `4.300 RPM / 62 kPa`: `62,3 → 76` (`+22%`)
- **Por quê:** o mapa antigo herdado de novembro tinha uma "cratera" artificial em `60–66 kPa` (em `2.700 RPM`, a VE despencava de `75` em 56 kPa para **`53`** em 60 kPa e subia de volta para `85` em 70 kPa!). Em **98% do tempo estável** nessa faixa (`15,7` de `16,0 s`), a wideband batia no fim de escala pobre (`λ ≥ 1,17`), e todos os filtros automáticos (inclusive VEAL) descartavam esses dados por parecerem "sonda inválida". Também causava a falsa impressão de falta de AE em 18 de 21 pisadas do log de 22/12.

### Região 5 — Carga Média / Pré-WOT (`70–84 kPa`)
- **O que mudou:** refinamento moderado (`-7% a +8%`): acréscimo pontual em `3.500 RPM / 70 kPa` (`77 → 83`, `+8%`) e `2.000 RPM / 80 kPa` (`120 → 126`, `+5%`), e retirada controlada de `-2% a -7%` em `2.700–4.300 RPM / 76–84 kPa` onde a mistura rodava comprovadamente rica.
- **Por quê:** a nova grade (`70, 76, 80, 84`) separou o início da transição ITB da rampa de WOT; onde não havia evidência suficiente para retirar combustível, a regra conservadora manteve o valor atual intacto (zero empobrecimento especulativo).

### Região 6 — Plena Carga / WOT (`88` e `90 kPa`) e Zona Acima do Corte (`7.000–7.500 RPM`)
- **Separação crítica `88 kPa` vs `90 kPa`:**
  - Em **`88 kPa`** (carga alta de meio-pedal / pré-WOT): o mapa antigo puxava a curva do WOT e ficava rico entre `2.000` e `5.600 RPM` → ajuste fino de **`-2% a -9%`** com boa amostragem. Em `6.200 RPM / 88 kPa`, a revisão independente vetou retirar combustível por falta de prova, mantendo `182`.
  - Em **`90 kPa`** (WOT real em São Paulo, pois acima de 90 kPa o firmware fixa na última linha): o mapa antigo deixava `24,2%` do WOT mais de 5% pobre! A v2 acrescenta **`+3% a +15%`** de `1.100` a `5.600 RPM` (ex.: `3.500 RPM / 90 kPa`: `159 → 183`, **`+15%`**; `2.000 RPM / 90 kPa`: `156 → 175`, `+12%`; `4.300 RPM / 90 kPa`: `167 → 184`, `+10%`), derrubando o tempo `> 5%` pobre em WOT de **`24,2%` para `2,1%`** com mediana levemente rica (`-1,7%`, lado seguro).
- **Eliminação do precipício em `7.000–7.500 RPM`:** no mapa antigo, `90 kPa` despencava de `231` (`7.000 RPM`) para **`140`** (`7.500 RPM`), e em `100 kPa` caía para `112`. Na v2, as colunas acima do corte (`7.000–7.500 RPM`, `>= 62 kPa`) seguem a última coluna medida (`6.500 RPM`) com `+1%` por passo (`187 → 189 → 191` em `90 kPa`), garantindo proteção em caso de sobregiro acidental.

---

## 4. Limites de Validade do Stage A v2

- **Altitude:** válido para **Baro `91–95 kPa`** (região de São Paulo). Em altitudes maiores (`<= 88 kPa`, serra), evite WOT; antes de descer ao litoral (`~101 kPa`), acione **Ajustar altitude** na Fase 1 do M52 Co-Pilot — ou migre ao **Stage B** (`dist/M52_StageB_ITB_Blended.msq`).
- **Teto de injetores:** acima de `6.000 RPM` em ar frio (`~20 °C`), os injetores atuais batem o limite de `80%` de duty. Meça pressão de combustível antes de WOT sustentado acima de 6.000 RPM no frio.
- **Refino fino ao vivo:** carregue o Stage A v2 e deixe o **M52 Co-Pilot** fechar os últimos `~2%` em tempo real nas células menos visitadas dos logs de 21–22/12.
