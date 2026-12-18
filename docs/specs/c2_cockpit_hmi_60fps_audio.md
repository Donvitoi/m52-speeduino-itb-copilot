# Spec — `c2_cockpit_hmi_60fps_audio` (Onda Consolidada C2: W16 + W16b + W16c + W16d, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `hmi-designer` · **PRODUCTION_CODE_CHANGE: YES (somente frontend em `copilot/static/`)**
- **Build paralelo 3x em arquivos estritamente disjuntos:**
  1. `hmi-designer` (`code_hmi`): `copilot/static/index.html`, `copilot/static/cockpit.css`, `copilot/static/layout_manager.js`
  2. `motion-eng` (`code_motion`): `copilot/static/telemetry_motion.js`
  3. `voice-audio-eng` (`code_audio`): `copilot/static/race_engineer_audio.js`
- **Fora de escopo na etapa de código C2 (NÃO tocar):** `firmware/`, `speeduino-m52-adv/`, `dist/`, `tunerstudio/`, `copilot/*.py`, `scripts/gates/`. (`sil-eng` adiciona testes em `tests/test_copilot_suite.py` na etapa `sil:c2_cockpit_hmi_60fps_audio`.)
- **Base:** Onda C1 (`2194416`) — backend v6 completo (`/api/status`, `/ws/telemetry`, `/api/missions/*`, `/api/ai-tuner/*`, travas estritas de segurança).

---

## 1. Objetivo & Princípios de Design Automotivo

Transformar o Co-Pilot em um **cockpit digital automotivo de última geração**, 100% offline, legível tanto sob sol forte no para-brisa quanto à noite, responsivo para tablets e telas multimídia (`768 px` a `2560 px`), com telemetria a **60 fps**, **4 temas autênticos de corrida** selecionáveis ao vivo em 1 clique, **mapas reorganizáveis e redimensionáveis** com spotlight da célula ativa, **drawer inline de Debug & AI Master Tuner**, e **engenheiro de pista sintetizado (Web Audio + Web Speech PT-BR)**.

### Regras Invioláveis Globais (para todos os 3 agentes)
1. **100% Offline — Zero CDNs:** nenhuma tag `<script src="http...">`, `<link href="http...">`, `@import url("http...")`, fonte remota ou áudio externo.
2. **XSS-Safe Absoluto:** proibido `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval`, `new Function` e handlers inline (`onclick=`, `onchange=`) em qualquer arquivo novo/modificado. Construir e atualizar DOM exclusivamente via `document.createElement`, `textContent`, `setAttribute`, `classList`, `dataset` e `replaceChildren`.
3. **Zero Trust (`scripts/git_stage_commit.py`):** **NENHUM** arquivo (HTML, CSS, JS ou spec) pode conter qualquer token/identificador que case com o regex `m52_[A-Za-z0-9_-]{24,}`. Use sempre prefixos `cockpit:`, `cockpit.`, `ck-`, `hud-`, `motion-`, `audio-`, `mission-`, `ai-`, `burn-` (apenas chaves curtas do JSON do backend como `m52_itb_load`, `m52_charge_temp`, `m52_xtau_corr_pct`, `m52_status_flags`, `m52_adv_flags` são referenciadas).
4. **Scripts Clássicos IIFE (`node --check`):** todos os 3 arquivos `.js` devem ser scripts clássicos envoltos em `(function () { "use strict"; ... })();` (sem `import`/`export` ESM) para compatibilidade garantida com `node --check copilot/static/*.js` e carregamento `<script defer>`.
5. **Segurança de Motor & Burn:**
   - `auto_burn = False` sempre.
   - Burn EEPROM **somente** via modal explícito `#burn-modal-backdrop` com checagem ao vivo `connected && mode === 2 && Number.isFinite(free_ram_bytes) && free_ram_bytes >= 250`, checkbox obrigatório e payload estrito `{ confirm: true, ... }`.
   - `#fw-alert-banner` visível alertando em `2025.01.6` / `!page15_writable` e bloqueando edições Page 15.
   - Validação inline de limites antes de enviar `POST /api/tables/edit-cell` (VE `[1..255]` + aviso `±8%`, Ignição `[6..28°]` em carga `>= 85%` / `[6..42°]` abaixo, VANOS `[0..100%]` passo `0.5`, Page 15 min/max exatos, e bloqueio visual quando `connected && !ign_loaded` / `!vvt_loaded`).
   - Chaves API do AI Tuner (`#ai-key-input`) **NUNCA** gravadas em `localStorage`/`sessionStorage` — apenas enviadas em RAM via `POST /api/ai-tuner/config` e limpas do input após envio.

---

## 2. Arquitetura de Carregamento, Namespace & Barramento de Eventos

### 2.1 Ordem de Inclusão em `copilot/static/index.html`
- `<head>`: `<link rel="stylesheet" href="/static/cockpit.css" />`
- Final de `<body>`:
  ```html
  <script src="/static/telemetry_motion.js" defer></script>
  <script src="/static/race_engineer_audio.js" defer></script>
  <script src="/static/layout_manager.js" defer></script>
  ```
- Cada módulo inicializa no `DOMContentLoaded` (ou imediatamente se `document.readyState !== "loading"`) e protege toda chamada externa com verificações defensivas (zero `ReferenceError` mesmo se carregado isoladamente).

### 2.2 Namespace Compartilhado (`window.M52Cockpit`)
Cada módulo cria/estende `window.M52Cockpit = window.M52Cockpit || {};`:

| Propriedade | Dono | Contrato |
|---|---|---|
| `window.M52Cockpit.currentTheme` | `layout_manager.js` | `"gt" \| "forza" \| "f1" \| "nfs"` (inicializado antes de disparar eventos) |
| `window.M52Cockpit.lastState` | `layout_manager.js` | Último payload JSON de `/api/status` ou `/ws/telemetry` (ou `null`) |
| `window.M52Cockpit.layout` | `layout_manager.js` | `{ setTheme(id), getTheme(), resetLayout(), setCompact(bool), focusCell(tableId, li, ri, openDrawer), openAiDrawer(open) }` |
| `window.M52Cockpit.motion` | `telemetry_motion.js` | `{ updateState(st), setTheme(id), resize(), getStats(), destroy() }` |
| `window.M52Cockpit.audio` | `race_engineer_audio.js` | `{ setMode(mode), setVolume(v), testSound(), speak(text, prio, key), getState(), destroy() }` |

### 2.3 Contrato de `CustomEvent` em `window`

| Evento | Emissor | Ouvintes | `event.detail` (contrato exato) |
|---|---|---|---|
| `cockpit:telemetry` | `layout_manager.js` | `telemetry_motion.js`, `race_engineer_audio.js` | `{ state: Object, prevConnected: boolean, receivedAt: number }` |
| `cockpit:theme-change` | `layout_manager.js` | `telemetry_motion.js` | `{ theme: "gt" \| "forza" \| "f1" \| "nfs" }` |
| `cockpit:layout-change` | `layout_manager.js` | `telemetry_motion.js` | `{ order: string[], sizes: Object, compact: boolean }` |
| `cockpit:mission-event` | `layout_manager.js` | `race_engineer_audio.js`, `telemetry_motion.js` | `{ kind: "sector_complete" \| "sector_change" \| "zone_enter" \| "zone_exit" \| "persistence_change" \| "ram_applied" \| "burn_done" \| "ecu_disconnect", sectorId: number, payload: Object }` |
| `cockpit:audio-config` | `race_engineer_audio.js` | `layout_manager.js` | `{ mode: "mute" \| "beeps" \| "radio", volume: number, unlocked: boolean }` |
| `cockpit:cell-focus` | `layout_manager.js` | `telemetry_motion.js` | `{ tableId: "ve" \| "ign" \| "vvt", li: number, ri: number, openDrawer: boolean }` |

### 2.4 Chaves `localStorage` (com `try/catch` obrigatório)
- `cockpit.theme.v1` → `"gt" | "forza" | "f1" | "nfs"` (default `"gt"`)
- `cockpit.layout.v1` → JSON `{ order: string[], sizes: Record<string, "sm"|"md"|"lg"|"full">, compact: boolean }`
- `cockpit.audio.v1` → JSON `{ mode: "mute"|"beeps"|"radio", volume: number (0..1) }`
- `cockpit.drawer.v1` → `"open" | "closed"`

---

## 3. Sistema Visual, CSS Variables & 4 Temas de Corrida (`copilot/static/cockpit.css`)

### 3.1 Tokens Obrigatórios em `:root` (Âncora Dark Mode Automotivo)
Todos os temas herdam o fundo escuro profundo `#0A0B0E`, acentos `#00F0FF` (ciano elétrico) e `#FF6B00` (laranja alerta), contraste de texto numérico `>= 12:1` para leitura sob sol forte e à noite, e zero roxo/violeta cliché sobre fundo escuro.

```css
:root {
  --ck-bg: #0A0B0E;
  --ck-surface: #11141B;
  --ck-surface-2: #171C26;
  --ck-surface-3: #1E2533;
  --ck-border: #253042;
  --ck-border-strong: #374761;
  --ck-text: #F2F6FC;
  --ck-text-muted: #8FA3BE;
  --ck-accent-cyan: #00F0FF;
  --ck-accent-orange: #FF6B00;
  --ck-accent-primary: #00F0FF;
  --ck-accent-secondary: #FF6B00;
  --ck-ok: #00E676;
  --ck-warn: #FF6B00;
  --ck-crit: #FF1744;
  --ck-radius: 8px;
  --ck-radius-sm: 5px;
  --ck-font-ui: "Eurostile", "DIN Alternate", "Bahnschrift", "SF Pro Display", "Segoe UI", system-ui, -apple-system, sans-serif;
  --ck-font-mono: "JetBrains Mono", "SF Mono", "Cascadia Mono", "Consolas", "Liberation Mono", ui-monospace, monospace;
  --ck-font-display: "DIN Condensed", "Bahnschrift SemiCondensed", "Arial Narrow", system-ui, sans-serif;
  /* Tokens lidos pelo telemetry_motion.js (somente no init e em cockpit:theme-change) */
  --ck-tach-track: #1B2230;
  --ck-tach-fill: #00F0FF;
  --ck-tach-mid: #38BDF8;
  --ck-tach-soft: #FF6B00;
  --ck-tach-hard: #FF1744;
  --ck-tach-needle: #F8FAFC;
  --ck-tach-ticks: #64748B;
  --ck-zone-green: #00E676;
  --ck-ring-track: #1C2533;
}
```

### 3.2 Tipografia Tabular Obrigatória
Classe utilitária `.tabular-num` aplicada em **todos** os valores numéricos de telemetria, tabelas 2D, curvas Page 15, contadores de RAM/Burn, timers e Sync Score:
```css
.tabular-num, table.ve-grid, table.curve-tbl, input[type="number"] {
  font-family: var(--ck-font-mono);
  font-variant-numeric: tabular-nums;
  font-feature-settings: "tnum" 1;
}
```

### 3.3 Os 4 Temas Autênticos (`html[data-theme="..."]`)

| `data-theme` | Nome na UI | Identidade Visual (CSS + Canvas `telemetry_motion.js`) |
|---|---|---|
| `gt` | **Gran Turismo** *(padrão)* | Precisão limpa estilo Polyphony: painéis `#11141B`, bordas metálicas finas `1px #253042`, raio `8px`, filete superior sutil de alumínio escovado, faixa BMW M discreta (`#0066B1` / `#1D4ED8` / `#E21C2A`). No Canvas: tacômetro analógico-digital de alta clareza com marcações finas a cada 250 RPM, ponteiro branco-ciano preciso, arco de preenchimento ciano `#00F0FF` e faixa redline limpa `6650–6800 RPM`. |
| `forza` | **Forza Motorsport** | Broadcast de telemetria em pista: painéis carbono `#13161D`, bordas titânio `#2E3544`, raio `4px`, barra lateral de acento `3px solid var(--ck-accent-primary)` nos cabeçalhos, badges retangulares de alto contraste, acentos `#00F0FF` + `#FF6B00` + `#10B981`. No Canvas: tacômetro de blocos/segmentos grossos estilo Forza com bloco central de RPM/Marcha em alto destaque e marcadores de zona alvo em colchetes. |
| `f1` | **F1 Pit Wall** | Centro de engenharia FIA de altíssima densidade: preto fosco `#0F1117`, bordas técnicas `1px #262C3A`, raio `2px`, cabeçalhos monoespaçados uppercase com prefixo técnico, blocos de setores estilo cronometragem FIA (S0..S7), verde DRS `#00FF66`, amarelo setor `#FFD600`, vermelho bandeira `#FF1E38`. No Canvas: barra superior de 15 LEDs shift-lights FIA (5 verdes → 5 laranjas → 5 ciano/vermelhos piscando em 6650/6800) + arco técnico com grade de engenharia. |
| `nfs` | **Need For Speed** | Telemetria street de alto impacto: asfalto noturno `#0A0B0E`, painéis chanfrados `#10141E`, raio `3px` com chanfro inferior-direito sutil nos cards principais, numerais condensados levemente inclinados (`font-style: italic` apenas nos títulos/combos grandes, mantendo células de tabela retas e legíveis!), ciano elétrico `#00F0FF` + laranja nitro `#FF6B00` + coral `#FF2E54`. No Canvas: arco varrido agressivo com rastro luminoso na agulha, redline intenso e destaque forte no multiplicador de combo (`x1.5`..`x3.0`). |

### 3.4 Responsividade (Tablet / Telas Multimídia Automotivas)
- **Desktop (`>= 1280 px`):** cockpit hero 2 colunas (`telemetry-motion` à esquerda + `mission-hud` & feed à direita); workspace de mapas em CSS Grid 12 colunas (`sm` = 4 cols, `md` = 6 cols, `lg` = 8 cols, `full` = 12 cols); drawer AI/Debug lateral ou painel retrátil à direita (`380 px`).
- **Tablet / Multimídia (`768 px .. 1279 px`):** cockpit hero empilhado limpo (tacômetro + zona alvo sempre no topo acima da dobra); mapas em grade 6/12 colunas (`md` e `lg` viram largura total se necessário para zero corte); botões com altura mínima `36 px` (alvos de toque confortáveis no carro); barra de controle compacta sem overflow horizontal.
- **Telas pequenas (`< 768 px`):** coluna única fluida, tabelas com `overflow-x: auto` interno sem causar scroll horizontal na página.

---

## 4. Contrato Exato de IDs DOM (`copilot/static/index.html`)

### 4.1 IDs Legados Obrigatórios (100% Preservados para Compatibilidade com `tests/test_copilot_suite.py`)
Todos os IDs abaixo **DEVEM existir** exatamente com estes nomes em `copilot/static/index.html`:
- Tabelas & Page 15: `ve-table`, `ign-table`, `vvt-table`, `p15-itb-table`, `p15-nltps-table`, `p15-ct-table`, `p15-xtau-table`, `p15-ego-table`, `p15-flags-grid`, `p15-scalars-grid`, `p15-flags-hex`
- Controles principais & segurança: `fw-alert-banner`, `btn-mode-1`, `btn-mode-2`, `btn-mode-3`, `port-select`, `btn-connect`, `btn-voice`, `ws-badge`, `ecu-sig-badge`, `freeram-badge`, `err-badge`, `cutoff-badge`, `alert-badges`, `btn-live-auto`, `auto-chk-ve`, `auto-chk-ign`, `auto-chk-vvt`, `auto-chk-p15`, `ram-counters`, `mt-p15-badge`, `mt-dirty-badge`, `btn-mt-burn`, `btn-burn`, `btn-apply-ram`, `btn-undo`, `btn-mt-all`, `btn-apply-ign`, `btn-apply-vvt`, `btn-apply-itb`, `btn-apply-nltps`, `btn-apply-ct`, `btn-apply-xtau`, `btn-apply-ego`
- Feed, Proxy, CSV & Edição rápida: `live-changes-box`, `feed-count-badge`, `transcript-box`, `proxy-card`, `proxy-stats`, `csv-card`, `csv-file`, `csv-report`, `btn-colab-csv`, `view-ve`, `view-cnt`, `snap-info`, `cov-badge`, `active-coords-badge`, `itb-switch-box`
- Barras de edição rápida: `ve-edit-bar`, `ve-sel-lbl`, `ve-sel-val`, `ve-btn-minus`, `ve-btn-plus`, `ve-btn-set`, `ign-edit-bar`, `ign-sel-lbl`, `ign-sel-val`, `ign-btn-minus`, `ign-btn-plus`, `ign-btn-set`, `ign-conf-badge`, `ign-summary`, `vvt-edit-bar`, `vvt-sel-lbl`, `vvt-sel-val`, `vvt-btn-toggle`, `vvt-btn-set`, `vvt-conf-badge`, `vvt-summary`
- Telemetria numérica (`.tabular-num`): `g-rpm`, `g-afr`, `g-afr-tgt`, `g-map`, `g-baro`, `g-clt`, `g-ct`, `g-batt`, `g-pw`, `g-itb`, `g-load`, `g-adv`, `g-knock`, `g-xtau`, `g-flags-txt`
- Chips/sumários Page 15: `p15-itb-conf`, `p15-itb-sum`, `p15-nltps-conf`, `p15-nltps-sum`, `p15-ct-conf`, `p15-ct-sum`, `p15-xtau-conf`, `p15-xtau-sum`, `p15-ego-conf`, `p15-ego-sum`

### 4.2 Novos IDs — Seletor de Temas, Layout & Spotlight (`hmi-designer`)
- `#theme-switcher` (`role="radiogroup"`, `aria-label="Tema do Cockpit"`):
  - `#btn-theme-gt` (`data-theme-choice="gt"`)
  - `#btn-theme-forza` (`data-theme-choice="forza"`)
  - `#btn-theme-f1` (`data-theme-choice="f1"`)
  - `#btn-theme-nfs` (`data-theme-choice="nfs"`)
- `#layout-toolbar`:
  - `#btn-layout-compact` (alterna modo compacto tablet/multimídia)
  - `#btn-layout-reset` (restaura ordem e tamanhos padrão dos mapas)
  - `#btn-snapshot` (aciona `POST /api/ve/snapshot`)
  - `#btn-undo-all` (aciona `POST /api/tables/undo`)
  - `#btn-ai-drawer-toggle` (abre/fecha `#ai-debug-drawer`)
- `#maps-workspace` (contêiner reorganizável/redimensionável com 9 painéis `.map-panel`):
  - `#panel-map-ve` (`data-panel-id="ve"`, padrão `md`)
  - `#panel-map-ign` (`data-panel-id="ign"`, padrão `md`)
  - `#panel-map-vvt` (`data-panel-id="vvt"`, padrão `md`)
  - `#panel-map-itb` (`data-panel-id="itb_switch"`, padrão `md`)
  - `#panel-map-nltps` (`data-panel-id="nl_tps"`, padrão `md`)
  - `#panel-map-ct` (`data-panel-id="charge_temp"`, padrão `md`)
  - `#panel-map-xtau` (`data-panel-id="xtau"`, padrão `md`)
  - `#panel-map-ego` (`data-panel-id="ego_delay"`, padrão `md`)
  - `#panel-map-flags` (`data-panel-id="p15_flags"`, padrão `md`)
  - Cada `.map-panel` contém:
    - `.panel-drag-handle` (`draggable="true"` + botões acessíveis de mover `↑`/`↓` para touch/tablet)
    - `.panel-size-controls` com botões `data-resize="sm"|"md"|"lg"|"full"`
    - `.panel-resize-grip` (arraste horizontal de ponteiro para trocar tamanho suavemente)
- Spotlight de Célula Ativa & Validação Inline:
  - `#active-cell-spotlight` (mostra célula ativa, célula alvo, status de convergência e botão `#btn-spotlight-debug`)
  - `#ve-edit-err`, `#ign-edit-err`, `#vvt-edit-err`, `#p15-edit-err` (mensagens inline de erro de bounds / `loaded=false` / `±8%`)
  - Classes de destaque nas células `<td>`: `.active-cell` (cursor ECU vivo), `.target-cell` (alvo do setor), `.stuck-cell` (célula travada em `insisting`/`debug_active` — clique abre drawer), `.sector-region-cell` (retângulo do setor atual), `.wot-cap` (teto `<= 28°` em carga `>= 85%`), `.selected-cell` (célula selecionada para edição).

### 4.3 Novos IDs — Modal Explícito de Burn Manual (`hmi-designer`)
- `#burn-modal-backdrop` (classe `.hidden` por padrão, `role="dialog"`, `aria-modal="true"`, `aria-labelledby="burn-modal-title"`)
- `#burn-modal-title`
- `#burn-modal-pages` (lista exata de páginas a gravar, ex.: `Pages [2, 3]`)
- `#burn-modal-ram-status` (checagem ao vivo `freeRAM >= 250 B`; mostra bloqueio vermelho se `< 250 B`, `0`, `NaN` ou amostra ausente)
- `#burn-modal-rpm-warn` (aviso se `RPM > 1500`, `TPS > 15%` ou `CLT >= 100 °C`)
- `#burn-modal-chk` (`<input type="checkbox">` — confirmação explícita do operador)
- `#burn-modal-err` (erro retornado pelo servidor caso HTTP 400/409)
- `#btn-burn-cancel` (fecha modal sem gravar)
- `#btn-burn-confirm` (**desabilitado** se `!checked || !connected || mode !== 2 || freeRAM < 250 || !Number.isFinite(freeRAM)` — ao clicar, envia `{ confirm: true }` ou `{ confirm: true, pages }` com booleano estrito `true`)

### 4.4 Novos IDs — HUD de 7 Setores Gamificados & Drawer Inline Debug/AI Master Tuner (`hmi-designer`)
- `#mission-hud`:
  - `#mission-sectors-bar` (contêiner com 8 botões `data-sector-id="0".."7"`; clique em `0..6` chama `POST /api/missions/select-sector`)
  - `#mission-sector-title`, `#mission-sector-gear`, `#mission-instruction`
  - `#mission-sync-score`, `#mission-streak`, `#mission-combo`, `#mission-points`
  - `#mission-persistence-badge` (`TRACKING` / `INSISTINDO` / `DEBUG ATIVO`)
  - `#mission-koeo-bar` (visível no Setor 0: lista de checks de sensores `#mission-koeo-checks` + botão `#btn-koeo-ack`)
  - `#mission-criteria-grid` (chips de critérios do setor atual)
  - `#btn-mission-reset-sector`, `#btn-mission-reset-all`
- `#ai-debug-drawer` (painel inline lateral/inferior retrátil):
  - `#btn-ai-drawer-close`
  - `#ai-drawer-status-badge` (`SAFE` | `CAUTION` | `BLOCKED`)
  - `#ai-stuck-summary` (resumo da célula travada `stuck_cell` + `apply_cycles`)
  - `#ai-root-causes-list` (lista estruturada de `missions.root_causes` ordenada por severidade)
  - `#ai-cfg-form` (configuração opcional em RAM):
    - `#ai-provider-select` (`offline`, `ollama`, `gemini`, `openai`)
    - `#ai-model-input`
    - `#ai-url-input`
    - `#ai-key-input` (`type="password"`, `autocomplete="off"`)
    - `#btn-ai-save-cfg`, `#ai-cfg-badge`
  - `#ai-question-input`, `#btn-ai-advise`
  - `#ai-advisory-box`: `#ai-advisory-summary`, `#ai-advisory-instruction`, `#ai-advisory-warnings`, `#ai-actions-list`, `#ai-advisory-err`

### 4.5 Novos IDs — Mounts do Motor 60fps (`motion-eng` → `copilot/static/telemetry_motion.js`)
O `index.html` declara exatamente os seguintes elementos `<canvas>` e wrappers (com dimensões CSS estáveis no `cockpit.css`):

| ID | Tag | Dimensão lógica base | Responsabilidade exclusiva de `telemetry_motion.js` |
|---|---|---|---|
| `#motion-tach-wrap` | `div` | `min-height: 270px` | Contêiner observado por `ResizeObserver` |
| `#motion-tach-canvas` | `canvas` | `460 × 280` | Tacômetro circular 60fps interpolado (`0..7500 RPM`), barra de Shift-Lights (`5800` verde → `6300` laranja → `6650` Soft Limit → `6800` Hard Fuel Cut strobe + histerese `120 RPM`), marcha alvo e estilo adaptativo aos 4 temas (`gt`, `forza`, `f1`, `nfs`). |
| `#motion-gauges-wrap` | `div` | `min-height: 150px` | Contêiner observado por `ResizeObserver` |
| `#motion-gauges-canvas` | `canvas` | `540 × 156` | 3 gauges radiais 60fps: (1) **AFR vs Alvo** (`10..18`, marcador de alvo e faixa crítica lean), (2) **MAP / ITB Load** (`0..105`, tick de switchpoint `~90% Baro`), (3) **TPS %** (`0..100%`, arco da janela alvo `tps_min..tps_max`). |
| `#motion-target-wrap` | `div` | `min-height: 164px` | Contêiner da zona alvo + anel de progresso |
| `#motion-target-bar-canvas` | `canvas` | `540 × 96` | **Barra de Zona Alvo** (3 faixas sincronizadas: RPM, TPS e Load com janela verde `min..max`, ponteiro suave interpolado e seta direcional `SUBA` / `SEGURE` / `ALIVIE`). |
| `#motion-progress-ring-canvas` | `canvas` | `164 × 164` | **Anel de Progresso Circular pulsante**: preenche suavemente (`0..100%` de `hold_progress_sec / hold_seconds` ou `progress_pct`) enquanto `in_target_zone === true && sync_score >= 70`, pulsa em verde quando travado na zona, muda para laranja em `insisting` e vermelho pulsante em `debug_active` / alerta crítico; exibe `Sync Score`, `Combo` e `Hold s` no centro. |

### 4.6 Novos IDs — Controles do Engenheiro de Pista & Áudio (`voice-audio-eng` → `copilot/static/race_engineer_audio.js`)
O `index.html` declara exatamente a barra `#audio-control-bar`:

| ID | Tag / Atributos | Responsabilidade exclusiva de `race_engineer_audio.js` |
|---|---|---|
| `#audio-control-bar` | `div` | Contêiner da barra de áudio no cabeçalho/faixa operacional |
| `#audio-mode-group` | `div` (`role="radiogroup"`) | Agrupa os 3 botões de modo |
| `#btn-audio-mute` | `button[data-audio-mode="mute"]` | Modo **Mudo** (silencia sintetizador e fala; exibe alerta visual explícito se houver emergência ativa) |
| `#btn-audio-beeps` | `button[data-audio-mode="beeps"]` | Modo **Só Bips** (somente Web Audio API: lock-in, sonar, saída, acorde de setor, klaxon crítico) |
| `#btn-audio-radio` | `button[data-audio-mode="radio"]` | Modo **Rádio + Bips** (Web Audio + Web Speech API PT-BR engenheiro de pista) |
| `#audio-volume-slider` | `input[type="range"][min="0"][max="100"][step="5"]` | Volume mestre (`0..100%` → ganho `0.0..1.0` e `utterance.volume`) |
| `#audio-volume-val` | `span.tabular-num` | Leitura numérica do volume (`75%`) |
| `#btn-audio-test` | `button` | Desbloqueia `AudioContext` em gesto do usuário e executa teste sonoro (+ frase curta se modo `radio`) |
| `#audio-status-badge` | `span.badge` | Estado do motor de áudio (`"Áudio: Pronto"`, `"Áudio: Toque p/ ativar"`, `"Áudio: Mudo"`) |
| `#audio-safety-override-badge` | `span.badge.crit.hidden` | Visível e pulsante sempre que o modo for `"mute"` durante alerta crítico ativo (`overheat_critical`, `lean_danger`, `low_ram`, desconexão); clique reativa modo `"beeps"` imediatamente |
| `#audio-radio-caption` | `div[aria-live="polite"]` | Legenda em tempo real da última chamada do engenheiro de pista / motivo de klaxon (acessibilidade + cabine barulhenta) |

---

## 5. Especificação Detalhada dos 3 Módulos Paralelos

### 5.1 Módulo 1 — `hmi-designer` (`index.html`, `cockpit.css`, `layout_manager.js`)
1. **Gestão de Estado & Conexão:**
   - Carrega `/api/ports`, `/api/status`, `/api/ai-tuner/config`, e conecta `WS /ws/telemetry` com backoff/reconexão (`1500 ms`) e zero auto-conexão serial (nunca chama `/api/connect` sem clique do usuário).
   - Em cada frame de `/api/status` ou WS: atualiza `window.M52Cockpit.lastState`, atualiza DOM com patch-in-place **100% XSS-safe** (zero `innerHTML`), detecta transições (`connected: true → false`, mudança de setor, conclusão de setor, entrada/saída de zona, mudança de persistência) e dispara `cockpit:telemetry` + `cockpit:mission-event`.
2. **Temas 1-Clique:**
   - Ao clicar em `#btn-theme-{gt|forza|f1|nfs}`: atualiza `document.documentElement.dataset.theme`, classe `.active` + `aria-checked`, salva em `cockpit.theme.v1`, e dispara `cockpit:theme-change`.
3. **Mapas Reorganizáveis & Redimensionáveis:**
   - Drag-and-drop HTML5 via `.panel-drag-handle` com indicador visual de alvo `.drop-target` + botões `↑`/`↓` para uso em tablet/touch.
   - Redimensionamento suave entre `sm` (4 cols), `md` (6 cols), `lg` (8 cols) e `full` (12 cols) via botões `.panel-resize-btn` e arraste horizontal em `.panel-resize-grip`.
   - Persistência em `cockpit.layout.v1` + botão `#btn-layout-reset` que restaura ordem e tamanhos default.
4. **Destaque Visual da Célula/Região Ativa + Validação Inline:**
   - Em VE (`16×16`), Ignição (`16×16`) e VANOS (`8×8`): aplica `.active-cell` (ECU viva), `.target-cell` (`missions.target_zone.target_cell`), `.stuck-cell` (`missions.persistence.stuck_cell` quando `insisting`/`debug_active`) e `.sector-region-cell` (faixa Load/RPM do setor atual).
   - Clicar em uma célula `.stuck-cell` ou no botão `#btn-spotlight-debug` abre `#ai-debug-drawer` focado na causa raiz da célula.
   - Validação inline antes de `POST /api/tables/edit-cell`:
     - Rejeita `NaN`, vazio ou fora do range (`VE 1..255`, `Ign 6..28°` em `load >= 85%` ou `6..42°`, `VVT 0..100%` passo `0.5`, `Page 15` conforme `min..max`) exibindo mensagem inline em `#*-edit-err` sem disparar requisição inválida.
     - Em VE, exibe dica inline se o novo valor exceder `±8%` da `base_ve_table[li][ri]`.
     - Bloqueia edição/apply de Ignição se `st.connected && !st.multitable.ign_loaded`, de VANOS se `st.connected && !st.multitable.vvt_loaded`, e de Page 15 se `st.connected && !st.multitable.page15_writable`.
5. **Modal Explícito de Burn Manual:**
   - `#btn-burn` (Page 2 VE) e `#btn-mt-burn` (páginas alteradas `dirty_pages`) abrem `#burn-modal-backdrop` com lista de páginas, estado ao vivo de `freeRAM >= 250 B`, aviso de RPM/TPS/CLT e checkbox `#burn-modal-chk`.
   - `#btn-burn-confirm` permanece `disabled` enquanto qualquer condição falhar e envia estritamente `{ confirm: true }` (VE) ou `{ confirm: true, pages }` (multi-tabela).
   - Atualiza dinamicamente o modal se `freeRAM` cair abaixo de `250 B` ou a ECU desconectar enquanto o modal estiver aberto!
6. **HUD 7 Setores + Drawer Debug/AI Tuner:**
   - Renderiza `st.missions` (8 setores `0..7`, botão `Confirmar Sensores KOEO` no Setor 0, critérios ao vivo, `sync_score`, `streak_sec`, `combo_multiplier`, `precision_points`, `persistence.status`).
   - Drawer `#ai-debug-drawer`: exibe `root_causes`, permite configurar provedor (`offline`/`ollama`/`gemini`/`openai`) via `POST /api/ai-tuner/config` (limpando `#ai-key-input` após envio, nunca salvando chave em storage), consultar `POST /api/ai-tuner/advise` e aprovar individualmente ações com `safety_checked === true && !rejected` via `POST /api/ai-tuner/apply-action` com `{ action_id, confirm: true }` (nunca renderiza botão de execução para ações rejeitadas ou de tipo não-executável).

### 5.2 Módulo 2 — `motion-eng` (`copilot/static/telemetry_motion.js`)
1. **Arquitetura 60fps Zero-Layout-Thrash:**
   - Um único loop `requestAnimationFrame(tick)` gerencia os 4 canvases (`#motion-tach-canvas`, `#motion-gauges-canvas`, `#motion-target-bar-canvas`, `#motion-progress-ring-canvas`).
   - **Zero** `getBoundingClientRect()` e **zero** `getComputedStyle()` dentro de `tick()`.
   - `ResizeObserver` nos wrappers `#motion-tach-wrap`, `#motion-gauges-wrap`, `#motion-target-wrap` redimensiona os buffers backing (`canvas.width = Math.round(w * dpr)`) com `dpr = Math.min(window.devicePixelRatio || 1, 2)` apenas quando o layout muda.
   - Cache de paleta `themeColors` lido de `:root` somente na inicialização e ao receber `cockpit:theme-change`.
   - Pausa o `rAF` quando `document.hidden === true` (`visibilitychange`) e retoma suavemente resetando `lastTs` para evitar saltos de `dt`.
2. **Interpolação Suave (10 Hz → 60 fps):**
   - `dt = Math.min(0.05, Math.max(0.001, (now - lastTs) / 1000))`.
   - Constantes de suavização exponencial (`alpha = 1 - Math.exp(-k * dt)`): RPM `k = 18`, AFR/MAP/TPS `k = 14`, Progress Ring `k = 10`, Sync Score `k = 12`.
   - Proteção `Number.isFinite`: qualquer campo ausente/`NaN` cai para valor seguro (`0` / `--`) sem quebrar renderização.
3. **Elementos Visuais Obrigatórios:**
   - **Tacômetro + Shift-Lights:** escala `0..7500 RPM`, zona de atenção `5800..6649`, **Soft Limit `6650 RPM`** (alerta laranja `#FF6B00`), **Hard Fuel Cut `6800 RPM`** (strobe vermelho `#FF1744`), marcação da histerese `6530 RPM`, marcha alvo (`missions.target_zone.target_gear`) e renderização distinta por tema (`gt`, `forza`, `f1`, `nfs`).
   - **3 Gauges (AFR, MAP/ITB, TPS):** AFR com marcador do alvo `afr_target` e faixa crítica se `alerts.lean_danger`; MAP/ITB Load com tick de switchpoint `0.90 * baro_kpa`; TPS com faixa verde da janela `tps_min..tps_max`.
   - **Barra de Zona Alvo:** 3 pistas limpas (`RPM`, `TPS`, `LOAD`) mostrando intervalo verde `[min..max]`, alvo central, cursor interpolado e texto direcional curto (`NO ALVO`, `SUBA RPM`, `ALIVIE TPS`, etc.).
   - **Anel de Progresso Circular Pulsante:** preenche de `0%` a `100%` conforme `hold_progress_sec / hold_seconds` (fallback `missions.progress_pct`), halo pulsante suave (`sin(t * 5)`) quando `in_target_zone && sync_score >= 70`, muda cor para laranja em `insisting` e vermelho em `debug_active` / alerta crítico (`overheat_critical` / `lean_danger` / `low_ram`).

### 5.3 Módulo 3 — `voice-audio-eng` (`copilot/static/race_engineer_audio.js`)
1. **Motor Web Audio API 100% Offline:**
   - Inicialização preguiçosa (`AudioContext || webkitAudioContext`) em gesto do usuário (`pointerdown`/`keydown` em qualquer botão ou `#btn-audio-test`), nunca falhando se bloqueado por política de autoplay ou ausente em ambiente headless.
   - `MasterGainNode` conectado ao destino com rampa suave (`linearRampToValueAtTime`, zero clicks/pops) controlada por `#audio-volume-slider`.
   - 5 padrões sintetizados distintos (todos com `osc.stop()` + desconexão garantida — zero vazamento de nós):
     1. **Lock-In Chime:** subida harmônica (`587 Hz → 880 Hz`, 180 ms) ao entrar na zona alvo (histerese `1.2 s`).
     2. **Sonar na Zona Verde:** ping curto suave a cada `1.5 s` enquanto `in_target_zone && sync_score >= 70`, altura variando de `660 Hz` a `988 Hz` proporcional ao progresso do anel.
     3. **Blip de Saída de Zona:** descida discreta (`440 Hz → 310 Hz`, 140 ms) ao sair após permanência `>= 0.8 s`.
     4. **Acorde de Setor Concluído:** arpejo maior (`523 / 659 / 784 / 1047 Hz`, 460 ms) ao concluir setor (`completed_sectors` cresce ou `sector_complete`).
     5. **Klaxon Crítico:** duplo tom urgente filtrado (`880 Hz ↔ 620 Hz`, 520 ms, cooldown `4.0 s`/chave) para `overheat_critical` (`CLT >= 103 °C`), `lean_danger`, `low_ram` (`< 250 B`), `ecu_disconnect` e `knock_active`.
2. **Rádio Engenheiro de Pista PT-BR (`window.speechSynthesis`):**
   - Ativo apenas quando modo === `"radio"`.
   - Seleciona voz `pt-BR` local (`voiceschanged` + fallback imediato sem lançar erro se `speechSynthesis` não existir).
   - **Fila com 4 níveis de prioridade (`P0 > P1 > P2 > P3`) e anti-spam:**
     - `P0` (Crítico: CLT `>= 103 °C`, mistura pobre sob carga, freeRAM `< 250 B`, ECU desconectada): cancela fala inferior imediatamente, cooldown `8 s`.
     - `P1` (Segurança/Setor: CLT `>= 100 °C`, bateria baixa/alta, setor concluído): interrompe `P3`, cooldown `12 s`.
     - `P2` (Persistência/Debug: entrada em `debug_active` com top causa raiz): cooldown `15 s`.
     - `P3` (Coaching: orientação do setor, marco de streak `10 s` / `15 s`): nunca interrompe `P0..P2`, fila limitada (`max 3`), intervalo mínimo global `4.0 s` e cooldown por chave `18 s`.
   - **Regra de Segurança Red Team (não-silenciamento acidental):**
     - Mudo só ocorre por escolha explícita do usuário em `#btn-audio-mute` (ou persistido explicitamente pelo usuário).
     - Se modo === `"mute"` e houver alerta crítico ativo, `#audio-safety-override-badge` fica visível e pulsante com 1 clique para reativar `"beeps"`, e `#audio-radio-caption` exibe sempre a mensagem crítica em texto.
   - Estruturas com teto fixo (`cooldowns` `<= 64` entradas, `queue` `<= 4` itens) — zero memory leak em sessões longas.

---

## 6. Invariantes & Critérios de Aceite da Onda C2

| ID | Critério | Verificador |
|---|---|---|
| **C2-I1** | Zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`eval`/`new Function`/handlers inline nos arquivos de `copilot/static/`. | `triage`, `sil-eng`, `red-team` |
| **C2-I2** | 100% offline: zero URLs `http://` ou `https://` externas em `index.html`, `cockpit.css` e `*.js` (exceto placeholder informativo de URL Ollama/OpenAI sem fetch automático). | `triage`, `sil-eng`, `red-team` |
| **C2-I3** | Todos os assets servidos via FastAPI (`GET /`, `/static/cockpit.css`, `/static/layout_manager.js`, `/static/telemetry_motion.js`, `/static/race_engineer_audio.js` → HTTP `200`). | `sil-eng` |
| **C2-I4** | Todos os 3 `.js` passam `node --check` com 0 erros de sintaxe; zero referências a IDs DOM inexistentes entre os 3 módulos. | `triage`, `red-team` |
| **C2-I5** | Dark Mode `#0A0B0E`, acentos `#00F0FF` e `#FF6B00`, `tabular-nums`, e os 4 temas (`gt`, `forza`, `f1`, `nfs`) com persistência `localStorage` presentes e funcionais. | `sil-eng`, `red-team` |
| **C2-I6** | Mapas reorganizáveis/redimensionáveis (`ve`, `ign`, `vvt`, `itb_switch`, `nl_tps`, `charge_temp`, `xtau`, `ego_delay`, `p15_flags`), destaque de célula ativa/alvo/travada e drawer Debug/AI Tuner integrado a `/api/missions/*` e `/api/ai-tuner/*`. | `sil-eng`, `red-team` |
| **C2-I7** | Modal explícito de Burn (`#burn-modal-backdrop`) exige checkbox + `connected` + `mode === 2` + `freeRAM >= 250 B` e envia `{ confirm: true }` estrito; `#fw-alert-banner` presente e funcional em `2025.01.6` vs `2025.01.7`. | `sil-eng`, `red-team` |
| **C2-I8** | Validação inline de bounds (VE/Ign WOT `<=28°`/VVT/Page 15) + bloqueio quando `ign_loaded`/`vvt_loaded`/`page15_writable` for `false`; `#ai-key-input` nunca persistido em `localStorage`. | `red-team`, `sil-eng` |
| **C2-I9** | `telemetry_motion.js`: `rAF` 60fps com pausa em `visibilitychange`, `ResizeObserver` fora do `rAF`, zero `getComputedStyle` no loop, shift-lights `6650/6800`, zona alvo e anel pulsante. | `red-team`, `sil-eng` |
| **C2-I10** | `race_engineer_audio.js`: Web Audio API offline (5 padrões) + Web Speech PT-BR com fila P0–P3, anti-spam, controles Mudo/Bips/Rádio + Volume, e alerta visual quando mudo em emergência. | `red-team`, `sil-eng` |
| **C2-I11** | Zero regressão nos Gates 1–4, zero alterações em firmware/`.ini`/backend Python durante `code_*`, e Zero Trust regex (`m52_[A-Za-z0-9_-]{24,}`) limpo. | `gate-runner`, `triage`, `sil-eng` |

---

## 7. Plano de Testes (`sil-eng` em `tests/test_copilot_suite.py`, Gate 3)

Adicionar testes automatizados (`C2-T1..C2-T6`) usando FastAPI `TestClient` + análise estática (sem abrir porta serial física nem rede):
1. **C2-T1 (Static Asset Serving & Offline):** `GET /`, `/static/cockpit.css`, `/static/layout_manager.js`, `/static/telemetry_motion.js`, `/static/race_engineer_audio.js` retornam HTTP `200`; zero tags/imports CDN externas (`https://fonts.`, `cdn.jsdelivr`, `unpkg`, etc.).
2. **C2-T2 (Contract Cross-Check DOM ↔ JS):** verificar que todos os IDs legados obrigatórios + todos os novos IDs de Temas (`btn-theme-gt/forza/f1/nfs`), Layout (`panel-map-*`), Burn Modal (`burn-modal-*`), Missions (`mission-*`), AI Drawer (`ai-*`), Motion (`motion-*-canvas`) e Audio (`btn-audio-mute/beeps/radio`, `audio-volume-slider`, `audio-safety-override-badge`) existem em `index.html` e são referenciados consistentemente pelos 3 módulos JS.
3. **C2-T3 (Design Tokens & 4 Themes):** `cockpit.css` contém `#0A0B0E`, `#00F0FF`, `#FF6B00`, `tabular-nums`, media queries responsivas e blocos `[data-theme="gt"]`, `[data-theme="forza"]`, `[data-theme="f1"]`, `[data-theme="nfs"]`.
4. **C2-T4 (Security / XSS / Burn / Zero-Trust Audit):** verificar ausência de `.innerHTML`, `.outerHTML`, `insertAdjacentHTML`, `eval(`, `new Function`, `onclick=` nos arquivos de `copilot/static/`; presença de checagem `freeRAM >= 250` no fluxo de Burn; ausência de `localStorage` gravando `api_key`; Zero Trust regex limpo.
5. **C2-T5 (JS Syntax Check):** rodar `node --check` (se `node` estiver instalado) em `layout_manager.js`, `telemetry_motion.js` e `race_engineer_audio.js`.
6. **C2-T6 (E2E Backend Compatibility):** garantir que todos os testes C1 + W1–W12 + Gates 1–4 continuam 100% verdes.
