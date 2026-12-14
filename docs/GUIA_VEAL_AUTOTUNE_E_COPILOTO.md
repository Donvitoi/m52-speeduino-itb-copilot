# Guia Definitivo: VEAL (AutoTune) Turbinado + M52 Virtual Tuner Co-Pilot

Você tem dois caminhos complementares para acertar a E36 M52B28 sozinho na rua com qualidade de dinamômetro:
1. **Curto Prazo (Hoje):** Ajustar o seu **VE Analyze Live (VEAL)** pago do TunerStudio com filtros cirúrgicos para ITBs + Etanol (o padrão de fábrica estraga mapas de ITB).
2. **Nível Pro (com Antigravity no Mac):** Rodar o **`M52 Virtual Tuner Co-Pilot`** em paralelo ao TunerStudio via **Proxy TCP/Serial**, guiando sua direção por voz em português e calibrando **VE + ITB Switchpoint + X-Tau + Charge Temp + VANOS**.

---

## 1. Como Turbinar o AutoTune (VEAL) do TunerStudio para M52B28 ITB

O VEAL padrão comete 4 erros graves em motores com ITBs no etanol:
1. **Tabela de Lambda Delay descalibrada:** ele atribui o erro da sonda à célula *atual* e não à célula de 200–500 ms atrás, criando "ondas" no mapa.
2. **Acerta durante transientes de borboleta e alívio:** bagunça a tabela VE tentando compensar erro de `TAE` / `X-Tau`.
3. **Destrói a marcha lenta:** o vácuo oscila com a ICV e o VEAL fica criando "buracos" nas células de lenta.
4. **Cria picos isolados:** sem travar resistência e autoridade, células vizinhas ficam com degraus bruscos.

### Configuração exata recomendada no VEAL (Aba *Tune Analyze Live → VE Table 1 → Advanced Settings*):

| Parâmetro no VEAL | Valor Recomendado (M52B28 ITB Etanol) | Por quê? |
| :--- | :--- | :--- |
| **Cell Change Resistance** | `Normal` (primeira passada) → `Hard` (refino) | Evita que 2 amostras ruins entortem uma célula. |
| **Min Coolant Temp** | `75 °C` | Nunca deixa o VEAL brigar com o *Warmup Enrichment (WUE)*. |
| **Min RPM** | `1100 RPM` (depois acerte a lenta manualmente ou travada) | Impede que a oscilação de ICV estrague a base do mapa. |
| **Max RPM** | `6800 RPM` | Cobre toda a faixa útil do M52B28. |
| **Min AFR / Max AFR** | `10.5` a `16.8` (escala gasolina ODG) | Descarta cortes de combustível (DFCO) e leituras inválidas. |
| **Custom Filter** | `(abs(tpsDOT) > 12) \|\| (abs(mapDOT) > 30) \|\| (accelEnrich > 102) \|\| (afr < 10.5)` | **O filtro mais importante!** Pausa o VEAL instantaneamente em qualquer pisada, alívio ou enriquecimento transitório. |
| **Max Value Change** | `±12` (primeira passada) → `±5` (refino) | Impede que uma falha de sonda empobreça demais o motor. |
| **Update Controller** | `Ligado` (com *Auto-Burn* **DESLIGADO**) | Aplica em RAM em tempo real; você revisa a superfície 3D e dá *Burn* manualmente só se estiver bonita! |

### Tabela de *Lambda Delay* no VEAL (crucial para coletor longo de 6 cilindros):
Clique em **Lambda Delay Table** no VEAL e preencha aproximadamente:
- **800–1200 RPM:** `480 ms` (baixa carga) / `380 ms` (alta carga)
- **2000–2500 RPM:** `260 ms` (baixa carga) / `200 ms` (alta carga)
- **4000 RPM:** `150 ms` (baixa carga) / `120 ms` (alta carga)
- **6000+ RPM:** `100 ms` (baixa carga) / `85 ms` (alta carga)

---

## 2. Como Funciona o `M52 Virtual Tuner Co-Pilot` (Seu "Tuner no Banco do Passageiro")

Enquanto o VEAL só enxerga a tabela VE e espera você adivinhar por onde dirigir, o **Co-Piloto** (que o Antigravity vai finalizar no seu Mac) faz 3 coisas que o TunerStudio não faz:

### Arquitetura sem conflito de porta USB no macOS
```text
[Speeduino Mega2560 USB]
   (/dev/cu.usbmodem*)
           │
           ▼
[M52 Virtual Tuner Co-Pilot (Python no Mac)]
   ├──► Proxy TCP transparente (127.0.0.1:2000) ──► [TunerStudio MS + VEAL]
   ├──► Co-Piloto de Voz PT-BR (macOS `say` offline no Bluetooth/som do carro)
   ├──► Matriz de Cobertura 16×16 em Tempo Real (mostra células faltantes)
   └──► Super-AutoTune Multi-Sistema (VE Suavizado 2D + ITB Switchpoint + X-Tau + Charge Temp + VANOS)
```

### As 6 Fases Guiadas por Voz (sozinho na rua com segurança)
1. **Fase 1 — Pré-check e Aquecimento:** monitora `CLT`, `Baro`, `TPS` e tensão de bateria; avisa quando atingir `75 °C`.
2. **Fase 2 — Marcha Lenta e ICV:** pede 15s parado sem tocar no acelerador; mede estabilidade de RPM e fecha o bloco `700–1100 RPM`.
3. **Fase 3 — Neutro em Giros Fixos:** orienta segurar `2000 RPM` e `3000 RPM` por 5s cada para limpar a zona de transição leve.
4. **Fase 4 — Cruzeiro & Auto-Switchpoint ITB:** na rua (3ª marcha suave), detecta em cada RPM o `%TPS` exato onde o MAP bate `90% do Baro` e já calcula sua curva `itbSwitchTps[6]`.
5. **Fase 5 — Carga Média e Alta (Subidas):** pede puxadas progressivas em 3ª marcha para preencher `60%–100% Load`, com **alerta de voz imediato** se a wideband indicar mistura pobre perigosa.
6. **Fase 6 — Transientes (X-Tau):** pede 3 pisadas rápidas curtas e 3 alívios para medir o erro pós-delay da sonda e calcular os ajustes exatos de `X` (adesão) e `Tau` (evaporação) no etanol.
