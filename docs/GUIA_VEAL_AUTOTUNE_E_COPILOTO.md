# VE Analyze Live no M52 com ITB (plano B)

O caminho recomendado é o [M52 Co-Pilot](CO_PILOT.md), que roda dentro do TunerStudio. Use esta página só se preferir o **VE Analyze Live (VEAL)** do próprio TunerStudio. Nunca use os dois ao mesmo tempo.

Com ITB e etanol, o VEAL de fábrica erra em quatro pontos: atraso da sonda, transientes de pedal, lenta e picos isolados. Os ajustes abaixo reduzem isso.

### Configuração exata recomendada no VEAL (Aba *Tune Analyze Live → VE Table 1 → Advanced Settings*):

| Parâmetro no VEAL | Valor Recomendado (M52B28 ITB Etanol) | Por quê? |
| :--- | :--- | :--- |
| **Cell Change Resistance** | `Normal` (primeira passada) → `Hard` (refino) | Evita que 2 amostras ruins entortem uma célula. |
| **Min Coolant Temp** | `75 °C` | Nunca deixa o VEAL brigar com o *Warmup Enrichment (WUE)*. |
| **Min RPM** | `1100 RPM` (depois acerte a lenta manualmente ou travada) | Impede que a oscilação de ICV estrague a base do mapa. |
| **Max RPM** | `6650 RPM` | Fica abaixo do corte. |
| **Min AFR / Max AFR** | `10.5` a `18.0` | A sonda satura em 17,4. O limite antigo de 16,8 descartava essas leituras e escondia buracos pobres no mapa. |
| **Custom Filter** | copie de [`veal_m52_preset.json`](../tunerstudio/veal_m52_preset.json) | Pausa em pisada, alívio, freio-motor, corte, água a 100 °C e injetor no limite (duty acima de 78%). |
| **Max Value Change** | `±12` (primeira passada) → `±5` (refino) | Impede que uma falha de sonda empobreça demais o motor. |
| **Update Controller** | `Ligado` (com *Auto-Burn* **DESLIGADO**) | Aplica em RAM em tempo real; você revisa a superfície 3D e dá *Burn* manualmente só se estiver bonita! |

> **Linhas de 88 e 90 kPa:** meio pedal e pedal no fundo caem nas mesmas linhas, e meio pedal costuma pedir menos combustível. O VEAL faz a média e empobrece a plena carga. Não aceite redução nessas linhas sem medir com o pedal no fundo.

### Tabela de *Lambda Delay* no VEAL (crucial para coletor longo de 6 cilindros):
Clique em **Lambda Delay Table** no VEAL e preencha aproximadamente:
- **800–1200 RPM:** `480 ms` (baixa carga) / `380 ms` (alta carga)
- **2000–2500 RPM:** `260 ms` (baixa carga) / `200 ms` (alta carga)
- **4000 RPM:** `150 ms` (baixa carga) / `120 ms` (alta carga)
- **6000+ RPM:** `100 ms` (baixa carga) / `85 ms` (alta carga)
