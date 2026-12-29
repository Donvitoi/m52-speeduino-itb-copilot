# Desempenho no Mac (MacBook Air 2018) — M52 Co-Pilot v2.4.1

Guia objetivo do que já estava otimizado na **v2.4.0**, do que foi corrigido na **v2.4.1**, do dashboard ultraleve [`M52_Eco.dash`](../tunerstudio/dashboards/M52_Eco.dash) e do procedimento de medição antes/depois no seu **MacBook Air 13" 2018** (`MacBookAir8,1`, i5-8210Y 2c/4t TDP 7 W, Intel UHD 617, macOS 14.8.9, TunerStudio MS 3.3.01 / JRE 1.8.0_91).

> **Transparência:** nada abaixo foi medido no seu MacBook Air. Os números de CPU/alocação do plugin foram medidos em Linux (`Xvfb`) e servem como validação comparativa entre `v2.4.0` e `v2.4.1`. Use [`tools/benchmark_mac.command`](../tools/benchmark_mac.command) para medir no carro/garagem.

---

## 1. Diagnóstico e Veredito por Item

| Item avaliado | Veredito | Motivo / Referência |
| :--- | :--- | :--- |
| Reduzir FPS / modo Eco (`8 fps`) / `5 fps` sem foco | **Já estava na v2.4.0** | Atualizar da `v2.3.1` (cópia de `main`) já traz `Economia 8 / Normal 15 / Suave 30 fps` e `5 fps` sem foco em `Settings.java` / `Cockpit.java`. Na `v2.4.1`, `renderQuality=0` legado sem chave `fluency` migra para `Economia 8 fps (carro)`. |
| Cache de `Font`, `BasicStroke`, cores e grades | **Já estava na v2.4.0** | `Ink.java` já faz cache de fontes, traços e `mix()`. Na `v2.4.1`, a grade do mapa também só reconstrói até `2×/s` quando muda apenas a cor (tinte), mantendo rebuild imediato em valor VE, célula estabilizada, modo, hover, tema ou tamanho. |
| Dirty-checking real do que é desenhado | **Feito na v2.4.1** | `Cockpit.tick()` antes comparava apenas referência de `View` e repintava a janela inteira a cada frame da ECU. Agora compara assinatura visual completa (header, Coach, dot/trail em passos de `2 px`, grade/metas, alertas, Burn/restore, folhas) + rede de segurança de `1 s`. |
| Pausar pintura com janela minimizada (`ICONIFIED`) | **Feito na v2.4.1** | `isShowing()` permanece `true` quando a janela está minimizada. Agora pula repaint e desacelera o timer enquanto minimizada, **mantendo** `Session`, aprendizado, proteções fail-closed e alertas de voz ativos; restaura e repinta imediatamente ao desminimizar. *(Atalho de teclado `ESPAÇO` só funciona com a janela focada.)* |
| Serialização repetida do `StateStore` | **Corrigido na v2.4.1** | Defeito real: `Session.loop()` marcava `StateStore` sujo a cada nova observação, serializando `~274 KiB` (`280.928 B`, com múltiplas dobras `32 KB → 512 KB` no buffer — acima do limite humongous do G1GC) até ~`15×/s` embora só gravasse `1×/30 s` em disco. Agora serializa com buffer pré-dimensionado (`281.168 B`, zero dobra) apenas quando o save de `30 s` vence, ao entrar em `sleep` e ao sair em `stop()` (sem bloquear a EDT). |
| `TsEcu`, loop de `40 ms`, `copilot_session.log`, `Voice` | **Mantido como está** | Volume pequeno (callbacks curtos, lock rápido, log anexado `<= 1×/s` em thread própria, `Voice` daemon). Sem evidência de que atrasem datalogs. |
| Reconstruir `hits` só ao mudar layout | **Recusado** | Botões aparecem/desaparecem conforme o estado; cachear `hits` cria risco de botão fantasma com custo irrelevante. |
| Dashboard ultraleve (`M52_Eco.dash`) | **Criado** | [`tunerstudio/dashboards/M52_Eco.dash`](../tunerstudio/dashboards/M52_Eco.dash) gerado por `scripts/build_eco_dash.py` com **11 `Basic Readout` digitais**, zero imagens, zero ponteiros analógicos e `antiAliasing="false"` no cluster e em todos os componentes. *(Ainda não foi aberto dentro do TunerStudio.)* |
| Taxa `Data Rate` (`15` vs `20` reads/s) | **Manter `15/s`** | No log real `2026-12-28_23.12.28.mlg`, a mediana é `dt = 0,0664 s` (`~15/s`). `20/s` adiciona ~`33%` de tráfego USB/UI sem ganho real; `10/s` fica grosso demais para o filtro de transiente de `0,15 s`. |
| Migração para JDK 17/21 + Apple Metal | **Avaliado (não aplicar agora)** | Ver Seção 4 abaixo. |

### Sobre o aviso `Warning: Data Log write time seems to be taking an unusually long amount of time`
O M52 Co-Pilot escreve pouco em disco (log `<= 1×/s` e `StateStore` a cada `30 s`), então **CPU, GC (pela serialização antiga de `~274 KiB` com dobras de buffer até `512 KB`) e throttling térmico** são causas mais prováveis para o aviso — mas isso ainda **não está provado** sem medir no seu MacBook Air antes e depois.

---

## 2. Como Instalar o `M52_Eco.dash` (Sem Sobrescrever Seu Dashboard)

1. Faça backup do seu dashboard atual no TunerStudio:
   - Na aba do dashboard, clique com o botão direito no fundo → **Designer Mode** → **Load / Save** → **Save Dashboard** e salve com um nome de backup (ex.: `dashboard_backup.dash`).
2. Carregue o dashboard leve:
   - Ainda com **Designer Mode** ativo → **Load / Save** → **Load Dashboard** → escolha [`tunerstudio/dashboards/M52_Eco.dash`](../tunerstudio/dashboards/M52_Eco.dash).
   - Clique com o botão direito no fundo e desmarque **Designer Mode**.
3. O dashboard inclui 11 leituras digitais (`RPM`, `Lambda`, `AFR`, `CLT` com alerta **`100 °C`** / crítico **`103 °C`**, `IAT`, `MAP`, `TPS`, `ITB Load`, `Bateria`, `EGO Corr`, `Avanço`), compatível com `signature = "speeduino 202501"`.
   - **Importante:** este arquivo foi validado por teste XML/INI (`tests/test_eco_dash.py`), mas **não foi aberto dentro do TunerStudio** neste ambiente — confira visualmente a posição e o tamanho das fontes ao carregar.

---

## 3. Procedimento de Benchmark Antes / Depois no Mac

Use o script somente-leitura (sem `sudo`):

```bash
./tools/benchmark_mac.command 300
```

Para uma comparação justa, faça **3 rodadas de 5 minutos cada** nas **mesmas condições** (mesma tela visível, mesmo brilho, motor em marcha lenta aquecido, **na bateria**, sem outros apps pesados abertos):

1. **Rodada 1 — `v2.3.1` (baseline atual):** dashboard original + `M52-CoPilot.jar` v2.3.1. *(A v2.3.1 não emite `[PERF]`; anote manualmente o `ms` e `fps` mostrados na tela.)*
2. **Rodada 2 — `v2.4.1`:** dashboard original + `M52-CoPilot.jar` v2.4.1 com `Fluidez = Economia 8 fps (carro)`.
3. **Rodada 3 — `v2.4.1` + `M52_Eco.dash`:** mesmo setup com o dashboard leve e `Data Rate = 15 reads/sec`.

Cada rodada salva em `~/Desktop/`:
- `m52_bench_<data>.csv` — série com intervalo-alvo de `5 s` (no macOS pode levar `~5–6 s` por causa do `top -l 2 -s 1`; `ts_cpu_pct`, `ws_cpu_pct`, `cpu_speed_limit_pct`, `power_src`, `amperage_mA`, `voltage_mV`, `power_W`).
- `m52_bench_<data>_resumo.txt` — médias/picos, linhas novas de `[PERF]` / `[DROP]` / `[RECONNECT]` de `~/.m52copilot/copilot_session.log` e novos avisos `"Data Log write time"` em `TunerStudioAppDebug.txt`.

> **Critério prático de sucesso:** queda clara de `%CPU` (Java e `WindowServer`) e potência média na bateria, `cpu_speed_limit_pct` próximo de `100%` (sem throttling térmico), zero novos avisos `"Data Log write time"` e zero `[DROP]` de USB.

---

## 4. Avaliação: JDK 17/21 + Apple Metal (`-Dsun.java2d.metal=true`)

- **O que mudaria:** o pipeline Metal (JEP 382, experimental no JDK 17 e padrão no JDK 19+) substitui o OpenGL legado da JRE 1.8.0_91 no macOS 10.14+, incluindo a Intel UHD 617. Em tese reduz CPU/energia do `WindowServer` e do processo Java.
- **Por que NÃO criar lançador paralelo agora:**
  1. O driver serial RS232 proprietário do TunerStudio MS (`jSSC`/RXTX nativo x86_64 no macOS) **não pode ser testado** neste ambiente e pode falhar ou exigir `--add-opens` em JDK 17/21.
  2. Trocar a JVM agora **misturaria variáveis** enquanto investigamos as 3 quedas USB de 28–29/12 ([`CONEXAO_USB.md`](CONEXAO_USB.md)).
- **Quando revisitar:** somente depois de **60+ minutos sem quedas USB** em `v2.4.1` + `M52_Eco.dash` na JRE 1.8.0_91 original, e primeiro com o **motor desligado (KOEO)**.

---

## 5. Benchmarks Comparativos em Linux (`Xvfb`) — Não Medido no Mac

Medido em Linux (`Xvfb 1680×1050×24`, `60 s` warm-up + `60 s` medição), **3 repetições alternadas por par** (sequenciais), com estes JARs verificados:
- `v2.3.1` (`1d7641c`): `caf461418a0f3399dc4e01816a5cea82d397aef7f1d5d7b1453897f6969ba760`
- `v2.4.0` (`82c5df1`): `92db30d5cf6fe297ce774a8255bc1d86b5dad996379614fe79392992efea603b`
- `v2.4.1` final (`84930b1`): `19934e974b11d64a6aebfad1ec284b672825a69d06df57775b52029c280167ae`

Valores em **mediana (mín–máx)**:

| Cenário | Versão | CPU (s) | %CPU | Aloc. (MB/s) | Repaints | Skipped | Redesenho mapa | State Ser. |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Upgrade real — Cruzeiro + `StateStore` ON** | v2.3.1 (`renderQuality=0`) | 5,860 (5,820–5,910) | 9,77% (9,70–9,85%) | 21,81 (21,81–21,81) | N/A | N/A | 182 (182–182) | N/A |
| **Upgrade real — Cruzeiro + `StateStore` ON** | **v2.4.1 (`Economia 8 fps`)** | **3,870** (3,810–3,980) **`-34,0%`** | **6,45%** (6,35–6,63%) | **2,01** (2,01–2,02) **`-90,8%`** | 480 | 0 | **92** (90–92) | 2 |
| **Cruzeiro + `StateStore` ON** | v2.4.0 | 5,440 (5,410–5,500) | 9,07% (9,02–9,17%) | 19,38 (19,36–19,39) | N/A | N/A | 172 (172–173) | N/A |
| **Cruzeiro + `StateStore` ON** | **v2.4.1 (padrão `15 fps`)** | **4,740** (4,690–5,020) **`-12,9%`** | **7,90%** (7,82–8,37%) | **2,29** (2,29–2,29) **`-88,2%`** | 893 | 0 | **91** (91–92) | 2 |
| **Tela pausada (simulação parada)** | v2.4.0 | 0,910 (0,890–0,940) | 1,52% (1,48–1,57%) | 0,18 (0,18–0,18) | N/A | N/A | 0 (0–0) | N/A |
| **Tela pausada (simulação parada)** | v2.4.1 | 1,010 (0,970–1,020) **`+11,0%`** | 1,68% (1,62–1,70%) | 0,20 (0,20–0,20) | 60 | 834 (833–834) | 0 (0–0) | 0 |
| **Minimizada** *(1 rodada, build inicial)* | v2.4.0 | 1,700 | 2,83% | 1,60 | N/A | N/A | 0 | N/A |
| **Minimizada** *(1 rodada, build inicial)* | v2.4.1 (`e91ab91`) | 1,640 | 2,73% | 1,60 | **0** | 120 | 0 | 0 |

**Leitura honesta dos números:**
- **Sem sobreposição de faixas** entre os pares de CPU e alocação nas 18 rodadas alternadas.
- **Em cruzeiro (dirigindo), o dirty-check pulou `0` repaints** (`893` em `60 s` a `15 fps`, `480` a `8 fps`), porque os dados mudam o tempo todo. O ganho real vem de eliminar a serialização contínua do `StateStore` (`2` vezes em `60 s`), reduzir redesenhos do mapa (`182 → 92`) e usar **`Economia 8 fps (carro)`**.
- **Tela pausada piorou ligeiramente de forma reproduzível** (`0,910 → 1,010 s`, `1,52% → 1,68%`, `+0,02 MB/s`): a causa provável é comparar o conteúdo da tela a cada tick mais `1` repaint de segurança por segundo. Esse cenário é uma **simulação pausada** com tela fixa, não um motor real em marcha lenta.
- **Minimizada:** números mantidos da rodada única no primeiro build da `v2.4.1` (`e91ab91`), com o estado minimizado forçado pelo teste porque o `Xvfb` sem gerenciador de janelas não reflete `Frame.ICONIFIED` sozinho.
- **Escopo da medição:** mede apenas o plugin com carro virtual em Linux. **Não inclui** o TunerStudio, a porta serial USB nem o `WindowServer` do macOS — portanto **`-34%` não é previsão para o consumo total do MacBook Air**.
- `v2.3.1` e `v2.4.0` não expõem contadores internos de `repaints`/`skipped`/`stateSerializations` (`N/A`).
