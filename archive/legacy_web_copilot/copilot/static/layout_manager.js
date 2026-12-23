/* ============================================================================
   M52B28 ITB Virtual Tuner Co-Pilot v6 — Cockpit Controller & Layout Manager
   Owned by: hmi-designer
   Contract: docs/specs/c2_cockpit_hmi_60fps_audio.md
   100% Offline • XSS-Safe (Zero innerHTML) • Zero Secret Persistence
   ============================================================================ */
(function () {
  "use strict";

  const THEMES = ["gt", "forza", "f1", "nfs"];
  const VALID_SIZES = ["sm", "md", "lg", "full"];
  const MIN_FREE_RAM_BYTES = 250;
  const STORAGE_THEME = "cockpit.theme.v1";
  const STORAGE_LAYOUT = "cockpit.layout.v1";
  const STORAGE_DRAWER = "cockpit.drawer.v1";

  const DEFAULT_PANEL_ORDER = [
    "ve",
    "ign",
    "vvt",
    "itb_switch",
    "nl_tps",
    "charge_temp",
    "xtau",
    "ego_delay",
    "p15_flags",
  ];
  const DEFAULT_PANEL_SIZES = {
    ve: "md",
    ign: "md",
    vvt: "md",
    itb_switch: "md",
    nl_tps: "md",
    charge_temp: "md",
    xtau: "md",
    ego_delay: "md",
    p15_flags: "full",
  };

  const SECTOR_SHORT_LABELS = [
    "S0 KOEO",
    "S1 WUE",
    "S2 Lenta",
    "S3 VE+ITB",
    "S4 EGO",
    "S5 X-Tau",
    "S6 Ign/WOT",
    "S7 Final",
  ];

  const P15_FLAGS = [
    { bit: 0, label: "Bit 0: NL-TPS Curve" },
    { bit: 1, label: "Bit 1: ITB Blend Load" },
    { bit: 2, label: "Bit 2: Charge Temp Blending" },
    { bit: 3, label: "Bit 3: Wall-Wetting X-Tau" },
    { bit: 4, label: "Bit 4: EGO Transport Delay" },
    { bit: 5, label: "Bit 5: TPS Failsafe" },
    { bit: 6, label: "Bit 6: ITB Load em Ign/VANOS" },
    { bit: 7, label: "Bit 7: Rev Histerese Catalisador" },
  ];

  const P15_SCALARS = [
    { field: "itb_baro_switch_pct", label: "ITB Baro Switch (%)", step: 1, min: 50, max: 100 },
    { field: "itb_blend_band_pct", label: "ITB Blend Band (%)", step: 0.5, min: 0, max: 20 },
    { field: "xtau_max_add_pct", label: "X-Tau Max Add (%)", step: 1, min: 0, max: 150 },
    { field: "xtau_max_cut_pct", label: "X-Tau Max Cut (%)", step: 1, min: 0, max: 60 },
    { field: "tps_fail_min_adc", label: "TPS Fail Min ADC", step: 1, min: 0, max: 255 },
    { field: "tps_fail_max_adc", label: "TPS Fail Max ADC", step: 1, min: 0, max: 255 },
    { field: "tps_fail_fallback_pct", label: "TPS Fallback (%)", step: 0.5, min: 0, max: 100 },
    { field: "rev_soft_fine_rpm", label: "Rev Soft Fino (RPM)", step: 10, min: 0, max: 90 },
    { field: "rev_hard_hyst_rpm", label: "Rev Hard Hyst (RPM)", step: 10, min: 0, max: 500 },
  ];

  const P15_CURVE_BOUNDS = {
    itb_switch_tps_pct: { min: 1, max: 90, step: 0.5 },
    itb_switch_load_pct: { min: 10, max: 95, step: 1 },
    nl_tps_raw_bins_pct: { min: 0, max: 100, step: 0.5 },
    nl_tps_out_vals_pct: { min: 0, max: 100, step: 0.5 },
    ct_clt_weight_low: { min: 0, max: 100, step: 1 },
    ct_clt_weight_high: { min: 0, max: 100, step: 1 },
    xtau_puddle_frac: { min: 0, max: 80, step: 1 },
    xtau_evap_ms: { min: 10, max: 2550, step: 10 },
    xtau_rpm_mult: { min: 20, max: 250, step: 1 },
    ego_delay_ms: { min: 50, max: 2550, step: 10 },
  };

  const KOEO_LABELS = {
    baro_ok: "Baro",
    map_baro_ok: "MAP≈Baro",
    tps_adc_ok: "TPS ADC",
    clt_iat_ok: "CLT/IAT",
    batt_ok: "Bateria",
    free_ram_ok: "freeRAM",
    no_critical_fault: "Sem Falha",
    reset_prevent_ok: "ResetPrevent",
  };

  const SCOPE_TARGET_META = [
    { target: "ve", chkId: "scope-chk-ve", badgeId: "scope-badge-ve", panelId: "ve" },
    { target: "ign", chkId: "scope-chk-ign", badgeId: "scope-badge-ign", panelId: "ign" },
    { target: "vvt", chkId: "scope-chk-vvt", badgeId: "scope-badge-vvt", panelId: "vvt" },
    { target: "itb_switch", chkId: "scope-chk-itb", badgeId: "scope-badge-itb", panelId: "itb_switch" },
    { target: "nl_tps", chkId: "scope-chk-nltps", badgeId: "scope-badge-nltps", panelId: "nl_tps" },
    { target: "charge_temp", chkId: "scope-chk-ct", badgeId: "scope-badge-ct", panelId: "charge_temp" },
    { target: "xtau", chkId: "scope-chk-xtau", badgeId: "scope-badge-xtau", panelId: "xtau" },
    { target: "ego_delay", chkId: "scope-chk-ego", badgeId: "scope-badge-ego", panelId: "ego_delay" },
  ];

  const TARGET_PRESET_MAP = {
    all: ["ve", "ign", "vvt", "itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay"],
    ve_only: ["ve"],
    ign_only: ["ign"],
    vanos_only: ["vvt"],
    itb_ct: ["itb_switch", "nl_tps", "charge_temp"],
    xtau_only: ["xtau"],
    ego_only: ["ego_delay"],
    page15_only: ["itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay"],
    monitor_only: [],
  };

  window.M52Cockpit = window.M52Cockpit || {};

  let currentTheme = "gt";
  let heatmapView = "ve";
  let lastState = null;
  let ws = null;
  let wsReconnectTimer = null;
  let prevConnected = false;
  let prevSector = null;
  let prevCompletedSet = new Set();
  let prevInZone = false;
  let prevPersistenceStatus = "tracking";
  let userDismissedDebugDrawer = false;
  let burnModalState = { open: false, kind: "multi", pages: [2] };

  const prevValues = new Map();
  const cellRenderCache = new Map();
  const renderKeys = {};
  const panelNodesById = {};
  const binColsCache = {};
  const gridBuilt = { ve: false, ign: false, vvt: false, p15Static: false, curves: false };
  const selectedCell = { ve: null, ign: null, vvt: null };
  let activeInlineEdit = null;
  let wsCoolingDown = false;
  let pendingWsState = null;
  let layoutState = {
    order: DEFAULT_PANEL_ORDER.slice(),
    sizes: Object.assign({}, DEFAULT_PANEL_SIZES),
    compact: false,
  };
  let dragSourcePanelId = null;

  function storageGet(key, fallback) {
    try {
      const val = window.localStorage.getItem(key);
      return val === null ? fallback : val;
    } catch (_) {
      return fallback;
    }
  }

  function storageSet(key, val) {
    try {
      window.localStorage.setItem(key, val);
    } catch (_) {
      /* private mode / quota */
    }
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function dispatch(name, detail) {
    try {
      window.dispatchEvent(new CustomEvent(name, { detail }));
    } catch (_) {
      /* ignore dispatch failure in minimal test DOMs */
    }
  }

  function showGlobalError(msg) {
    const badge = byId("err-badge");
    if (!badge) return;
    if (msg) {
      badge.textContent = String(msg);
      badge.classList.remove("hidden");
    } else {
      badge.textContent = "";
      badge.classList.add("hidden");
    }
  }

  function setInlineError(id, msg) {
    const box = byId(id);
    if (box) box.textContent = msg ? String(msg) : "";
  }

  async function api(url, method, body) {
    const opts = { method: method || "GET", headers: {} };
    if (body !== undefined && body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    const raw = await resp.text();
    let data = {};
    try {
      data = raw ? JSON.parse(raw) : {};
    } catch (_) {
      data = { detail: raw || ("HTTP " + resp.status) };
    }
    if (!resp.ok) {
      let errMsg = "HTTP " + resp.status;
      if (typeof data.detail === "string" && data.detail) {
        errMsg = data.detail;
      } else if (Array.isArray(data.detail)) {
        errMsg = data.detail.map((item) => {
          if (item && typeof item === "object") {
            const loc = Array.isArray(item.loc) ? item.loc.join(".") + ": " : "";
            return loc + (item.msg || JSON.stringify(item));
          }
          return String(item);
        }).join("; ");
      } else if (data.detail !== undefined && data.detail !== null) {
        errMsg = JSON.stringify(data.detail);
      } else if (raw) {
        errMsg = raw;
      }
      throw new Error(errMsg);
    }
    return data;
  }

  function flashIfChanged(node, key, newVal) {
    if (!node) return;
    // Zero forced synchronous reflow (never touch offsetWidth inside render loops!)
    prevValues.set(key, newVal);
  }

  function veThermalBg(val, diff) {
    if (diff > 0) return "#0B3322";
    if (diff < 0) return "#38131B";
    const t = Math.max(0, Math.min(1, (Number(val) - 30) / 85));
    // Perceptual WinOLS / MoTeC thermal ramp: deep slate -> midnight teal -> warm bronze -> muted amber
    if (t < 0.35) {
      const k = t / 0.35;
      const r = Math.round(14 + k * 6);
      const g = Math.round(19 + k * 21);
      const b = Math.round(28 + k * 26);
      return "rgb(" + r + "," + g + "," + b + ")";
    }
    if (t < 0.7) {
      const k = (t - 0.35) / 0.35;
      const r = Math.round(20 + k * 46);
      const g = Math.round(40 + k * 14);
      const b = Math.round(54 - k * 28);
      return "rgb(" + r + "," + g + "," + b + ")";
    }
    const k = (t - 0.7) / 0.3;
    const r = Math.round(66 + k * 42);
    const g = Math.round(54 - k * 14);
    const b = Math.round(26 - k * 10);
    return "rgb(" + r + "," + g + "," + b + ")";
  }

  function ignThermalBg(val, diff, kh) {
    if (kh > 0) return "#54101C";
    if (diff < 0) return "#3A131C";
    if (diff > 0) return "#0B3322";
    const t = Math.max(0, Math.min(1, (Number(val) - 10) / 28));
    const r = Math.round(14 + t * 34);
    const g = Math.round(22 + t * 28);
    const b = Math.round(34 + (1 - t) * 18);
    return "rgb(" + r + "," + g + "," + b + ")";
  }

  function getCachedPanel(panelId) {
    if (panelNodesById[panelId]) return panelNodesById[panelId];
    const node = document.querySelector('#maps-workspace .map-panel[data-panel-id="' + panelId + '"]');
    if (node) panelNodesById[panelId] = node;
    return node;
  }

  /* ==========================================================================
     1. 4-Theme Switcher (Gran Turismo | Forza | F1 Pit Wall | Need For Speed)
     ========================================================================== */

  function setTheme(themeId, persist) {
    const clean = THEMES.indexOf(themeId) >= 0 ? themeId : "gt";
    currentTheme = clean;
    document.documentElement.dataset.theme = clean;
    window.M52Cockpit.currentTheme = clean;
    if (persist !== false) storageSet(STORAGE_THEME, clean);

    const btns = document.querySelectorAll("#theme-switcher [data-theme-choice]");
    btns.forEach((btn) => {
      const active = btn.getAttribute("data-theme-choice") === clean;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });

    dispatch("cockpit:theme-change", { theme: clean });
  }

  function initThemeSwitcher() {
    const saved = storageGet(STORAGE_THEME, "gt");
    setTheme(saved, false);
    const switcher = byId("theme-switcher");
    if (!switcher) return;
    switcher.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-theme-choice]");
      if (!btn) return;
      setTheme(btn.getAttribute("data-theme-choice"), true);
    });
  }

  /* ==========================================================================
     2. Draggable & Resizable Maps Workspace
     ========================================================================== */

  function loadLayoutState() {
    const raw = storageGet(STORAGE_LAYOUT, null);
    if (!raw) return;
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed.order)) {
        const validOrder = parsed.order.filter((id) => DEFAULT_PANEL_ORDER.indexOf(id) >= 0);
        DEFAULT_PANEL_ORDER.forEach((id) => {
          if (validOrder.indexOf(id) < 0) validOrder.push(id);
        });
        layoutState.order = validOrder;
      }
      if (parsed.sizes && typeof parsed.sizes === "object") {
        DEFAULT_PANEL_ORDER.forEach((id) => {
          const sz = parsed.sizes[id];
          if (VALID_SIZES.indexOf(sz) >= 0) layoutState.sizes[id] = sz;
        });
      }
      layoutState.compact = Boolean(parsed.compact);
    } catch (_) {
      /* ignore corrupt storage */
    }
  }

  function saveAndEmitLayout() {
    storageSet(STORAGE_LAYOUT, JSON.stringify(layoutState));
    dispatch("cockpit:layout-change", {
      order: layoutState.order.slice(),
      sizes: Object.assign({}, layoutState.sizes),
      compact: layoutState.compact,
    });
  }

  function applyLayoutToDom() {
    const wsEl = byId("maps-workspace");
    if (!wsEl) return;
    const panelMap = new Map();
    wsEl.querySelectorAll(".map-panel[data-panel-id]").forEach((p) => {
      panelMap.set(p.getAttribute("data-panel-id"), p);
    });

    layoutState.order.forEach((id) => {
      const panel = panelMap.get(id);
      if (!panel) return;
      const sz = layoutState.sizes[id] || DEFAULT_PANEL_SIZES[id] || "md";
      panel.setAttribute("data-size", sz);
      panel.querySelectorAll(".panel-resize-btn").forEach((b) => {
        b.classList.toggle("active", b.getAttribute("data-resize") === sz);
      });
      wsEl.appendChild(panel);
    });

    document.body.classList.toggle("layout-compact", layoutState.compact);
    const compactBtn = byId("btn-layout-compact");
    if (compactBtn) {
      compactBtn.classList.toggle("active", layoutState.compact);
      compactBtn.textContent = layoutState.compact ? "Modo Tablet Compacto: ON" : "Modo Tablet Compacto";
    }
  }

  function reorderPanels(srcId, targetId) {
    if (!srcId || !targetId || srcId === targetId) return;
    const arr = layoutState.order.slice();
    const fromIdx = arr.indexOf(srcId);
    const toIdx = arr.indexOf(targetId);
    if (fromIdx < 0 || toIdx < 0) return;
    arr.splice(fromIdx, 1);
    arr.splice(toIdx, 0, srcId);
    layoutState.order = arr;
    applyLayoutToDom();
    saveAndEmitLayout();
  }

  function movePanelStep(panelId, delta) {
    const arr = layoutState.order.slice();
    const idx = arr.indexOf(panelId);
    if (idx < 0) return;
    const nextIdx = Math.max(0, Math.min(arr.length - 1, idx + delta));
    if (nextIdx === idx) return;
    arr.splice(idx, 1);
    arr.splice(nextIdx, 0, panelId);
    layoutState.order = arr;
    applyLayoutToDom();
    saveAndEmitLayout();
  }

  function setPanelSize(panelId, size) {
    if (VALID_SIZES.indexOf(size) < 0) return;
    layoutState.sizes[panelId] = size;
    applyLayoutToDom();
    saveAndEmitLayout();
  }

  function resetLayout() {
    layoutState = {
      order: DEFAULT_PANEL_ORDER.slice(),
      sizes: Object.assign({}, DEFAULT_PANEL_SIZES),
      compact: false,
    };
    applyLayoutToDom();
    saveAndEmitLayout();
  }

  function setCompact(enabled) {
    layoutState.compact = Boolean(enabled);
    applyLayoutToDom();
    saveAndEmitLayout();
  }

  function initWorkspaceDragAndResize() {
    loadLayoutState();
    applyLayoutToDom();

    const wsEl = byId("maps-workspace");
    if (!wsEl) return;

    wsEl.addEventListener("click", (ev) => {
      const resizeBtn = ev.target.closest(".panel-resize-btn");
      if (resizeBtn) {
        const panel = resizeBtn.closest(".map-panel[data-panel-id]");
        if (panel) setPanelSize(panel.getAttribute("data-panel-id"), resizeBtn.getAttribute("data-resize"));
        return;
      }
      const moveBtn = ev.target.closest(".panel-move-btn");
      if (moveBtn) {
        const panel = moveBtn.closest(".map-panel[data-panel-id]");
        if (panel) {
          const dir = moveBtn.getAttribute("data-move") === "up" ? -1 : 1;
          movePanelStep(panel.getAttribute("data-panel-id"), dir);
        }
      }
    });

    wsEl.querySelectorAll(".map-panel[data-panel-id]").forEach((panel) => {
      const pid = panel.getAttribute("data-panel-id");
      const handle = panel.querySelector(".panel-drag-handle");
      if (handle) {
        handle.addEventListener("dragstart", (ev) => {
          dragSourcePanelId = pid;
          panel.classList.add("dragging");
          if (ev.dataTransfer) {
            ev.dataTransfer.effectAllowed = "move";
            try { ev.dataTransfer.setData("text/plain", pid); } catch (_) {}
          }
        });
        handle.addEventListener("dragend", () => {
          dragSourcePanelId = null;
          wsEl.querySelectorAll(".map-panel").forEach((p) => p.classList.remove("dragging", "drop-target"));
        });
      }

      panel.addEventListener("dragover", (ev) => {
        if (!dragSourcePanelId || dragSourcePanelId === pid) return;
        ev.preventDefault();
        panel.classList.add("drop-target");
      });
      panel.addEventListener("dragleave", () => {
        panel.classList.remove("drop-target");
      });
      panel.addEventListener("drop", (ev) => {
        ev.preventDefault();
        panel.classList.remove("drop-target");
        const src = dragSourcePanelId || (ev.dataTransfer ? ev.dataTransfer.getData("text/plain") : "");
        reorderPanels(src, pid);
      });

      const grip = panel.querySelector(".panel-resize-grip");
      if (grip) {
        grip.addEventListener("pointerdown", (ev) => {
          ev.preventDefault();
          const startX = ev.clientX;
          const startIdx = VALID_SIZES.indexOf(panel.getAttribute("data-size") || "md");
          const onMove = (mv) => {
            const steps = Math.round((mv.clientX - startX) / 110);
            const nextIdx = Math.max(0, Math.min(VALID_SIZES.length - 1, startIdx + steps));
            const nextSz = VALID_SIZES[nextIdx];
            if (layoutState.sizes[pid] !== nextSz) {
              setPanelSize(pid, nextSz);
            }
          };
          const onUp = () => {
            window.removeEventListener("pointermove", onMove);
            window.removeEventListener("pointerup", onUp);
          };
          window.addEventListener("pointermove", onMove);
          window.addEventListener("pointerup", onUp);
        });
      }
    });

    const resetBtn = byId("btn-layout-reset");
    if (resetBtn) resetBtn.addEventListener("click", resetLayout);
    const compactBtn = byId("btn-layout-compact");
    if (compactBtn) compactBtn.addEventListener("click", () => setCompact(!layoutState.compact));
  }

  /* ==========================================================================
     3. Explicit Manual Burn Modal (freeRAM >= 250 B + Strict Boolean Confirm)
     ========================================================================== */

  function getLiveFreeRam(st) {
    if (!st || !st.latest) return null;
    const raw = st.latest.free_ram_bytes;
    if (typeof raw !== "number" || !Number.isFinite(raw)) return null;
    return Math.trunc(raw);
  }

  function updateBurnModalState() {
    if (!burnModalState.open) return;
    const st = lastState;
    const pagesEl = byId("burn-modal-pages");
    const ramEl = byId("burn-modal-ram-status");
    const warnEl = byId("burn-modal-rpm-warn");
    const chk = byId("burn-modal-chk");
    const confirmBtn = byId("btn-burn-confirm");

    const pages = burnModalState.pages || [2];
    if (pagesEl) {
      pagesEl.textContent = burnModalState.kind === "ve"
        ? "Alvo: Page 2 (Mapa VE 16×16) — POST /api/ve/burn"
        : "Alvo: Pages [" + pages.join(", ") + "] — POST /api/tables/burn";
    }

    const connected = Boolean(st && st.connected);
    const mode2 = Boolean(st && st.mode === 2);
    const freeRam = getLiveFreeRam(st);
    const ramOk = freeRam !== null && freeRam >= MIN_FREE_RAM_BYTES;
    const p15Blocked = pages.indexOf(15) >= 0 && connected && !(st && st.multitable && st.multitable.page15_writable);

    if (ramEl) {
      if (!connected || !mode2) {
        ramEl.textContent = "BLOQUEADO: Conecte a ECU no Modo 2 antes do Burn manual.";
        ramEl.className = "badge crit tabular-num";
      } else if (p15Blocked) {
        ramEl.textContent = "BLOQUEADO: Page 15 não gravável nesta ECU (requer 2025.01.7 M52 v3).";
        ramEl.className = "badge crit tabular-num";
      } else if (freeRam === null) {
        ramEl.textContent = "BLOQUEADO: Sem amostra fresca de ECU freeRAM (>= 250 B obrigatório).";
        ramEl.className = "badge crit tabular-num";
      } else if (!ramOk) {
        ramEl.textContent = "BLOQUEADO: ECU freeRAM = " + freeRam + " B (< " + MIN_FREE_RAM_BYTES + " B).";
        ramEl.className = "badge crit tabular-num";
      } else {
        ramEl.textContent = "OK: ECU freeRAM = " + freeRam + " B (>= " + MIN_FREE_RAM_BYTES + " B).";
        ramEl.className = "badge ok tabular-num";
      }
    }

    if (warnEl) {
      const warns = [];
      if (st && st.latest) {
        if (st.latest.rpm > 1500 || st.latest.tps > 15) {
          warns.push("Motor em " + Math.round(st.latest.rpm) + " RPM / TPS " + st.latest.tps + "% — prefira gravar em lenta ou KOEO.");
        }
        if (st.latest.clt >= 100) {
          warns.push("CLT elevada (" + st.latest.clt + " °C) — verifique arrefecimento.");
        }
      }
      warnEl.textContent = warns.length ? ("AVISO: " + warns.join(" ")) : "Condições operacionais verificadas para gravação manual.";
    }

    if (confirmBtn) {
      const canBurn = Boolean(chk && chk.checked && connected && mode2 && ramOk && !p15Blocked);
      confirmBtn.disabled = !canBurn;
    }
  }

  function openBurnModal(kind) {
    const dirty = (lastState && Array.isArray(lastState.dirty_pages) && lastState.dirty_pages.length)
      ? lastState.dirty_pages.slice()
      : [2];
    burnModalState = {
      open: true,
      kind: kind === "ve" ? "ve" : "multi",
      pages: kind === "ve" ? [2] : dirty,
    };
    const chk = byId("burn-modal-chk");
    if (chk) chk.checked = false;
    setInlineError("burn-modal-err", "");
    const backdrop = byId("burn-modal-backdrop");
    if (backdrop) backdrop.classList.remove("hidden");
    updateBurnModalState();
    const cancelBtn = byId("btn-burn-cancel");
    if (cancelBtn) cancelBtn.focus();
  }

  function closeBurnModal() {
    burnModalState.open = false;
    const chk = byId("burn-modal-chk");
    if (chk) chk.checked = false;
    setInlineError("burn-modal-err", "");
    const backdrop = byId("burn-modal-backdrop");
    if (backdrop) backdrop.classList.add("hidden");
  }

  async function executeConfirmedBurn() {
    const chk = byId("burn-modal-chk");
    const st = lastState;
    const freeRam = getLiveFreeRam(st);
    const pages = burnModalState.pages || [2];
    const p15Blocked = pages.indexOf(15) >= 0 && !(st && st.multitable && st.multitable.page15_writable);
    if (!chk || chk.checked !== true || !st || !st.connected || st.mode !== 2 || freeRam === null || freeRam < MIN_FREE_RAM_BYTES || p15Blocked) {
      updateBurnModalState();
      return;
    }
    const confirmBtn = byId("btn-burn-confirm");
    if (confirmBtn) confirmBtn.disabled = true;
    setInlineError("burn-modal-err", "");
    try {
      let res;
      if (burnModalState.kind === "ve") {
        res = await api("/api/ve/burn", "POST", { confirm: true });
      } else {
        res = await api("/api/tables/burn", "POST", { confirm: true, pages: burnModalState.pages });
      }
      closeBurnModal();
      dispatch("cockpit:mission-event", {
        kind: "burn_done",
        sectorId: st.missions ? st.missions.current_sector : 0,
        payload: res,
      });
      await refreshStatus();
    } catch (err) {
      setInlineError("burn-modal-err", "Burn recusado: " + err.message);
      updateBurnModalState();
    }
  }

  /* ==========================================================================
     4. Inline Bounds Validation & Safe RAM Editing
     ========================================================================== */

  function validateCellBounds(tableId, li, ri, rawVal, field) {
    if (typeof rawVal !== "number" || !Number.isFinite(rawVal)) {
      return { ok: false, msg: "Valor inválido (insira número finito)." };
    }
    if (!lastState || lastState.mode !== 2) {
      return { ok: false, msg: "Edição em RAM exige Modo 2 (AutoTune RAM)." };
    }
    const mt = lastState.multitable || {};
    if (tableId === "ve") {
      if (rawVal < 1 || rawVal > 255) {
        return { ok: false, msg: "VE fora do limite permitido [1..255]." };
      }
      const baseRow = (lastState.base_ve_table && lastState.base_ve_table[li]) || [];
      const baseVal = Number(baseRow[ri]);
      let note = "";
      if (Number.isFinite(baseVal) && baseVal > 0) {
        const lo = Math.max(1, Math.ceil(baseVal * 0.92));
        const hi = Math.min(255, Math.floor(baseVal * 1.08));
        if (rawVal < lo || rawVal > hi) {
          note = "Nota: edição manual reancora base VE (janela AutoTune ±8% era [" + lo + ".." + hi + "]).";
        }
      }
      return { ok: true, value: Math.round(rawVal), note: note };
    }
    if (tableId === "ign") {
      if (lastState.connected && !mt.ign_loaded) {
        return { ok: false, msg: "Page 3 (Ignição) não carregada da ECU — escrita bloqueada." };
      }
      const loadBins = (mt.ign && mt.ign.load_bins) || [];
      const loadVal = Number(loadBins[li] ?? 0);
      const maxCeil = loadVal >= 85 ? 28 : 42;
      if (rawVal < 6 || rawVal > maxCeil) {
        return {
          ok: false,
          msg: loadVal >= 85
            ? "Trava WOT (>=85% carga): avanço deve ficar em [6°..28°]."
            : "Avanço fora do limite seguro [6°..42°].",
        };
      }
      return { ok: true, value: Math.round(rawVal), note: "" };
    }
    if (tableId === "vvt") {
      if (lastState.connected && !mt.vvt_loaded) {
        return { ok: false, msg: "Page 7 (VANOS/VVT) não carregado da ECU — escrita bloqueada." };
      }
      if (rawVal < 0 || rawVal > 100) {
        return { ok: false, msg: "VANOS fora do limite [0..100%]." };
      }
      const vvtRpm = ((mt.vvt && mt.vvt.rpm_bins) || [])[ri] ?? 2000;
      const vvtLoad = ((mt.vvt && mt.vvt.load_bins) || [])[li] ?? 50;
      let note = "";
      if (rawVal > 0 && ((vvtRpm < 1400 && vvtLoad <= 30) || vvtRpm >= 4900)) {
        note = "Atenção: recomenda-se VANOS 0% em lenta (<1400 RPM) e alta (>=4900 RPM).";
      }
      return { ok: true, value: Math.round(rawVal * 2) / 2, note: note };
    }
    if (tableId === "page15") {
      if (lastState.connected && !mt.page15_writable) {
        return { ok: false, msg: mt.page15_note || "Page 15 bloqueada nesta ECU (requer 2025.01.7 M52 v3)." };
      }
      const scalarSpec = P15_SCALARS.find((s) => s.field === field);
      const curveSpec = P15_CURVE_BOUNDS[field];
      const spec = scalarSpec || curveSpec;
      if (spec && (rawVal < spec.min || rawVal > spec.max)) {
        return { ok: false, msg: field + " fora do limite [" + spec.min + ".." + spec.max + "]." };
      }
      return { ok: true, value: rawVal, note: "" };
    }
    return { ok: false, msg: "Tabela inválida." };
  }

  function errBoxForTable(tableId) {
    if (tableId === "ve") return "ve-edit-err";
    if (tableId === "ign") return "ign-edit-err";
    if (tableId === "vvt") return "vvt-edit-err";
    return "p15-edit-err";
  }

  async function editCellRam(payload) {
    const errId = errBoxForTable(payload.table_id);
    if (payload.table_id === "page15" && payload.field === "flag_bit") {
      setInlineError(errId, "");
    } else {
      const check = validateCellBounds(payload.table_id, payload.li, payload.ri, Number(payload.value), payload.field);
      if (!check.ok) {
        setInlineError(errId, check.msg);
        return false;
      }
      payload.value = check.value;
      setInlineError(errId, check.note || "");
    }
    try {
      await api("/api/tables/edit-cell", "POST", payload);
      await refreshStatus();
      return true;
    } catch (err) {
      setInlineError(errId, "Recusado: " + err.message);
      return false;
    }
  }

  /* ==========================================================================
     5. 2D Grids & Page 15 Curves (Zero innerHTML — Pure DOM Patch-in-Place)
     ========================================================================== */

  function build2DGridSkeleton(tblEl, tableId, nLoad, nRpm) {
    const thead = el("thead");
    const htr = el("tr");
    htr.appendChild(el("th", null, "Load\\RPM"));
    for (let ri = 0; ri < nRpm; ri++) {
      const th = el("th", null, "--");
      th.id = tableId + "-th-r-" + ri;
      htr.appendChild(th);
    }
    thead.appendChild(htr);

    const tbody = el("tbody");
    for (let li = nLoad - 1; li >= 0; li--) {
      const tr = el("tr");
      const lth = el("th", null, "--");
      lth.id = tableId + "-th-l-" + li;
      tr.appendChild(lth);
      for (let ri = 0; ri < nRpm; ri++) {
        const td = el("td", "editable", "--");
        td.id = tableId + "-c-" + li + "-" + ri;
        td.addEventListener("click", () => {
          const isStuck = td.classList.contains("stuck-cell");
          selectGridCell(tableId, li, ri);
          if (isStuck) {
            focusCell(tableId, li, ri, true);
          }
        });
        td.addEventListener("dblclick", () => openInlineCellEditor(tableId, li, ri, td));
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    tblEl.replaceChildren(thead, tbody);
  }

  function selectGridCell(tableId, li, ri) {
    selectedCell[tableId] = { li: li, ri: ri };
    setInlineError(errBoxForTable(tableId), "");
    updateQuickBar(tableId);
    if (lastState) {
      if (tableId === "ve") renderVeGrid(lastState);
      else if (tableId === "ign") renderIgnGrid(lastState);
      else if (tableId === "vvt") renderVvtGrid(lastState);
    }
  }

  function updateQuickBar(tableId) {
    const sel = selectedCell[tableId];
    if (!sel || !lastState) return;
    const li = sel.li;
    const ri = sel.ri;
    const mt = lastState.multitable || {};
    let val = 0;
    let label = "";
    let locked = lastState.mode !== 2;

    if (tableId === "ve") {
      const rb = lastState.rpm_bins || [];
      const lb = lastState.load_bins || [];
      val = (lastState.current_ve_table && lastState.current_ve_table[li]) ? lastState.current_ve_table[li][ri] : 0;
      label = "VE [" + Math.round(lb[li] ?? 0) + " kPa @ " + Math.round(rb[ri] ?? 0) + " RPM]:";
    } else if (tableId === "ign") {
      const ign = mt.ign;
      if (!ign) return;
      val = (ign.current[li] || [])[ri] ?? 0;
      const cap = ign.load_bins[li] >= 85 ? " (Máx WOT 28°)" : "";
      label = "Ignição [" + Math.round(ign.load_bins[li]) + "% @ " + Math.round(ign.rpm_bins[ri]) + " RPM]" + cap + ":";
      if (lastState.connected && !mt.ign_loaded) locked = true;
    } else if (tableId === "vvt") {
      const vvt = mt.vvt;
      if (!vvt) return;
      val = (vvt.current[li] || [])[ri] ?? 0;
      label = "VANOS [L" + Math.round(vvt.load_bins[li]) + " @ " + Math.round(vvt.rpm_bins[ri]) + " RPM]:";
      if (lastState.connected && !mt.vvt_loaded) locked = true;
    }

    const lblEl = byId(tableId + "-sel-lbl");
    const valEl = byId(tableId + "-sel-val");
    if (lblEl) lblEl.textContent = label;
    if (valEl) {
      valEl.disabled = locked;
      if (document.activeElement !== valEl) valEl.value = String(val);
    }
    if (tableId === "vvt") {
      const tBtn = byId("vvt-btn-toggle");
      const sBtn = byId("vvt-btn-set");
      const gBtn = byId("vvt-btn-guide");
      if (tBtn) tBtn.disabled = locked;
      if (sBtn) sBtn.disabled = locked;
      if (gBtn) gBtn.disabled = false;
    } else {
      const mBtn = byId(tableId + "-btn-minus");
      const pBtn = byId(tableId + "-btn-plus");
      const sBtn = byId(tableId + "-btn-set");
      const gBtn = byId(tableId + "-btn-guide");
      if (mBtn) mBtn.disabled = locked;
      if (pBtn) pBtn.disabled = locked;
      if (sBtn) sBtn.disabled = locked;
      if (gBtn) gBtn.disabled = false;
    }
  }

  function scrollToMapPanel(panelId) {
    if (!panelId) return;
    if (document.body.getAttribute("data-view") === "cockpit" || document.body.getAttribute("data-view") === "logs") {
      setWorkspaceView("all");
    }
    const panel = getCachedPanel(panelId);
    if (!panel) return;
    if (typeof panel.scrollIntoView === "function") {
      panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function setWorkspaceView(viewMode) {
    const allowed = { all: true, cockpit: true, maps: true, logs: true };
    const clean = allowed[viewMode] ? viewMode : "all";
    document.body.setAttribute("data-view", clean);
    ["all", "cockpit", "maps", "logs"].forEach((v) => {
      const b = byId("btn-view-" + v);
      if (b) b.classList.toggle("active", v === clean);
    });
    if (clean === "all" || clean === "cockpit") {
      try { window.dispatchEvent(new Event("resize")); } catch (_) {}
    }
  }

  async function guideToSelectedCell(tableId) {
    const sel = selectedCell[tableId];
    if (!sel) return;
    try {
      await api("/api/missions/focus-cell", "POST", {
        table_id: tableId,
        li: sel.li,
        ri: sel.ri,
        clear: false,
      });
      await refreshStatus();
    } catch (err) {
      showGlobalError("Alvo: " + err.message);
    }
  }

  function commitQuickCell(tableId) {
    const sel = selectedCell[tableId];
    if (!sel) return;
    const inp = byId(tableId + "-sel-val");
    if (!inp) return;
    const raw = parseFloat(inp.value);
    editCellRam({ table_id: tableId, li: sel.li, ri: sel.ri, value: raw });
  }

  function nudgeQuickCell(tableId, delta) {
    const sel = selectedCell[tableId];
    if (!sel || !lastState) return;
    let cur = 0;
    if (tableId === "ve") cur = lastState.current_ve_table[sel.li][sel.ri];
    else if (tableId === "ign") cur = lastState.multitable.ign.current[sel.li][sel.ri];
    editCellRam({ table_id: tableId, li: sel.li, ri: sel.ri, value: cur + delta });
  }

  function toggleQuickVvt() {
    const sel = selectedCell.vvt;
    if (!sel || !lastState) return;
    const cur = lastState.multitable.vvt.current[sel.li][sel.ri];
    editCellRam({ table_id: "vvt", li: sel.li, ri: sel.ri, value: cur > 0 ? 0.0 : 100.0 });
  }

  function openInlineCellEditor(tableId, li, ri, td) {
    if (!lastState || lastState.mode !== 2) return;
    const mt = lastState.multitable || {};
    if (tableId === "ign" && lastState.connected && !mt.ign_loaded) {
      setInlineError("ign-edit-err", "Page 3 (Ignição) não carregada da ECU — edição bloqueada.");
      return;
    }
    if (tableId === "vvt") {
      if (lastState.connected && !mt.vvt_loaded) {
        setInlineError("vvt-edit-err", "Page 7 (VANOS/VVT) não carregado da ECU — edição bloqueada.");
        return;
      }
      const cur = mt.vvt.current[li][ri];
      editCellRam({ table_id: "vvt", li: li, ri: ri, value: cur > 0 ? 0.0 : 100.0 });
      return;
    }
    selectGridCell(tableId, li, ri);
    const curVal = tableId === "ve"
      ? lastState.current_ve_table[li][ri]
      : mt.ign.current[li][ri];
    activeInlineEdit = { tableId: tableId, li: li, ri: ri };
    const inp = el("input", "inline-cell-input");
    inp.type = "number";
    inp.step = "1";
    inp.value = String(curVal);
    let committed = false;
    const finish = (save) => {
      if (committed) return;
      committed = true;
      const val = parseFloat(inp.value);
      activeInlineEdit = null;
      if (save) {
        editCellRam({ table_id: tableId, li: li, ri: ri, value: val }).then((ok) => {
          if (!ok && lastState) {
            if (tableId === "ve") renderVeGrid(lastState);
            else renderIgnGrid(lastState);
          }
        });
      } else if (lastState) {
        if (tableId === "ve") renderVeGrid(lastState);
        else renderIgnGrid(lastState);
      }
    };
    inp.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); finish(true); }
      else if (ev.key === "Escape") { ev.preventDefault(); finish(false); }
    });
    inp.addEventListener("blur", () => finish(false));
    td.replaceChildren(inp);
    inp.focus();
    inp.select();
  }

  function renderVeGrid(st) {
    const tbl = byId("ve-table");
    const rpmBins = st.rpm_bins || [];
    const loadBins = st.load_bins || [];
    if (!tbl || !rpmBins.length || !loadBins.length) return;
    if (!gridBuilt.ve) {
      build2DGridSkeleton(tbl, "ve", loadBins.length, rpmBins.length);
      gridBuilt.ve = true;
    }
    rpmBins.forEach((r, ri) => {
      const th = byId("ve-th-r-" + ri);
      if (th) th.textContent = String(Math.round(r));
    });
    loadBins.forEach((l, li) => {
      const th = byId("ve-th-l-" + li);
      if (th) th.textContent = String(Math.round(l));
    });

    const cur = st.current_ve_table || [];
    const prop = st.proposed_ve_table || [];
    const cnt = st.sample_cnt || [];
    const act = st.active_cell || [-1, -1];
    const sel = selectedCell.ve;
    const missions = st.missions || {};
    const tzone = missions.target_zone || {};
    const tcell = tzone.target_cell || null;
    const pers = missions.persistence || {};
    const stuck = (pers.status === "insisting" || pers.status === "debug_active") ? pers.stuck_cell : null;
    const mapSync = missions.map_sync || {};
    const roi = mapSync.roi || {};
    const cellStates = roi.cell_states || {};
    const customFocus = mapSync.custom_focus_cell || null;
    const autoOn = st.autotuner_enabled !== false;

    rpmBins.forEach((r, ri) => {
      const th = byId("ve-th-r-" + ri);
      if (!th) return;
      const inR = autoOn && Number.isFinite(roi.rpm_min) && Number(r) >= roi.rpm_min && Number(r) <= roi.rpm_max && (roi.total_cells || 0) > 0;
      th.classList.toggle("axis-live", act[1] === ri);
      th.classList.toggle("axis-roi", inR);
    });
    loadBins.forEach((l, li) => {
      const th = byId("ve-th-l-" + li);
      if (!th) return;
      const inL = autoOn && Number.isFinite(roi.load_min) && Number(l) >= roi.load_min && Number(l) <= roi.load_max && (roi.total_cells || 0) > 0;
      th.classList.toggle("axis-live", act[0] === li);
      th.classList.toggle("axis-roi", inL);
    });

    for (let li = 0; li < loadBins.length; li++) {
      const loadVal = Number(loadBins[li]);
      const inLoadReg = Number.isFinite(tzone.load_min) && loadVal >= tzone.load_min && loadVal <= tzone.load_max;
      for (let ri = 0; ri < rpmBins.length; ri++) {
        const td = byId("ve-c-" + li + "-" + ri);
        if (!td) continue;
        const rpmVal = Number(rpmBins[ri]);
        const inRpmReg = Number.isFinite(tzone.rpm_min) && rpmVal >= tzone.rpm_min && rpmVal <= tzone.rpm_max;
        const v = (cur[li] && cur[li][ri]) ?? 0;
        const p = (prop[li] && prop[li][ri]) ?? v;
        const c = (cnt[li] && cnt[li][ri]) ?? 0;
        const rState = autoOn ? (cellStates[li + ":" + ri] || "") : "";
        const isCustom = Boolean(customFocus && customFocus.ve_load_idx === li && customFocus.ve_rpm_idx === ri);

        flashIfChanged(td, "ve:" + li + ":" + ri, v);
        td.classList.toggle("active-cell", act[0] === li && act[1] === ri);
        td.classList.toggle("selected-cell", Boolean(sel && sel.li === li && sel.ri === ri));
        td.classList.toggle("target-cell", autoOn && Boolean(tcell && tcell.load_idx === li && tcell.rpm_idx === ri));
        const isStuck = Boolean(stuck && stuck.load_idx === li && stuck.rpm_idx === ri);
        td.classList.toggle("stuck-cell", isStuck);
        td.classList.toggle("sector-region-cell", autoOn && inLoadReg && inRpmReg);
        td.classList.toggle("roi-pending", rState === "pending");
        td.classList.toggle("roi-collecting", rState === "collecting");
        td.classList.toggle("roi-converged", rState === "converged");
        td.classList.toggle("custom-focus-cell", isCustom);
        if (isStuck) {
          td.title = "Célula não convergindo — clique para abrir Debug/AI Tuner";
        } else if (isCustom) {
          td.title = "Célula Alvo Fixada (" + Math.round(loadVal) + "% @ " + Math.round(rpmVal) + " RPM)";
        } else if (rState) {
          td.title = "ROI Setor " + (missions.current_sector ?? 0) + " • " + rState.toUpperCase() + " (" + c + " amostras) — clique p/ editar ou Guiar até Célula";
        } else {
          td.title = "VE [" + Math.round(loadVal) + "% @ " + Math.round(rpmVal) + " RPM] • " + c + " amostras";
        }

        if (activeInlineEdit && activeInlineEdit.tableId === "ve" && activeInlineEdit.li === li && activeInlineEdit.ri === ri) {
          continue;
        }
        const diff = p - v;
        const cKey = "ve:" + li + ":" + ri;
        const sig = heatmapView === "ve" ? ("v|" + v + "|" + diff) : ("c|" + c);
        if (cellRenderCache.get(cKey) !== sig) {
          cellRenderCache.set(cKey, sig);
          if (heatmapView === "ve") {
            td.style.background = veThermalBg(v, diff);
            if (diff !== 0) {
              const dSpan = el("span", diff > 0 ? "cell-delta-pos" : "cell-delta-neg", (diff > 0 ? "+" : "") + diff);
              td.replaceChildren(document.createTextNode(String(v)), dSpan);
            } else {
              td.textContent = String(v);
            }
          } else {
            const alpha = Math.min(1, c / 12);
            td.style.background = c >= 8
              ? ("rgba(0, 230, 118, " + (0.14 + alpha * 0.36).toFixed(2) + ")")
              : ("rgba(0, 240, 255, " + (alpha * 0.28).toFixed(2) + ")");
            td.textContent = String(c);
          }
        }
      }
    }
    updateQuickBar("ve");
  }

  function renderIgnGrid(st) {
    const ign = st.multitable && st.multitable.ign;
    const tbl = byId("ign-table");
    if (!ign || !tbl) return;
    const rpmBins = ign.rpm_bins || [];
    const loadBins = ign.load_bins || [];
    if (!gridBuilt.ign) {
      build2DGridSkeleton(tbl, "ign", loadBins.length, rpmBins.length);
      gridBuilt.ign = true;
    }
    rpmBins.forEach((r, ri) => {
      const th = byId("ign-th-r-" + ri);
      if (th) th.textContent = String(Math.round(r));
    });
    loadBins.forEach((l, li) => {
      const th = byId("ign-th-l-" + li);
      if (th) th.textContent = String(Math.round(l));
    });

    const cur = ign.current || [];
    const prop = ign.proposed || [];
    const knocks = ign.knock_hits || [];
    const act = ign.active_cell || [-1, -1];
    const sel = selectedCell.ign;
    const missions = st.missions || {};
    const mapSync = missions.map_sync || {};
    const ignRoi = mapSync.ign_roi || {};
    const ignStates = ignRoi.cell_states || {};
    const customFocus = mapSync.custom_focus_cell || null;
    const autoOn = st.autotuner_enabled !== false;

    rpmBins.forEach((r, ri) => {
      const th = byId("ign-th-r-" + ri);
      if (!th) return;
      const inR = autoOn && Number.isFinite(ignRoi.rpm_min) && Number(r) >= ignRoi.rpm_min && Number(r) <= ignRoi.rpm_max && (ignRoi.total_cells || 0) > 0;
      th.classList.toggle("axis-live", act[1] === ri);
      th.classList.toggle("axis-roi", inR);
    });
    loadBins.forEach((l, li) => {
      const th = byId("ign-th-l-" + li);
      if (!th) return;
      const inL = autoOn && Number.isFinite(ignRoi.load_min) && Number(l) >= ignRoi.load_min && Number(l) <= ignRoi.load_max && (ignRoi.total_cells || 0) > 0;
      th.classList.toggle("axis-live", act[0] === li);
      th.classList.toggle("axis-roi", inL);
    });

    for (let li = 0; li < loadBins.length; li++) {
      for (let ri = 0; ri < rpmBins.length; ri++) {
        const td = byId("ign-c-" + li + "-" + ri);
        if (!td) continue;
        const v = (cur[li] && cur[li][ri]) ?? 0;
        const p = (prop[li] && prop[li][ri]) ?? v;
        const kh = (knocks[li] && knocks[li][ri]) ?? 0;
        const rState = autoOn ? (ignStates[li + ":" + ri] || "") : "";
        const isCustom = Boolean(customFocus && customFocus.table_id === "ign" && customFocus.load_idx === li && customFocus.rpm_idx === ri);

        flashIfChanged(td, "ign:" + li + ":" + ri, v);
        td.classList.toggle("active-cell", act[0] === li && act[1] === ri);
        td.classList.toggle("selected-cell", Boolean(sel && sel.li === li && sel.ri === ri));
        td.classList.toggle("wot-cap", loadBins[li] >= 85);
        td.classList.toggle("roi-pending", rState === "pending");
        td.classList.toggle("roi-collecting", rState === "collecting");
        td.classList.toggle("roi-converged", rState === "converged");
        td.classList.toggle("stuck-cell", rState === "stuck" || kh > 0);
        td.classList.toggle("custom-focus-cell", isCustom);

        if (activeInlineEdit && activeInlineEdit.tableId === "ign" && activeInlineEdit.li === li && activeInlineEdit.ri === ri) {
          continue;
        }
        const diff = p - v;
        const cKey = "ign:" + li + ":" + ri;
        const sig = v + "|" + diff + "|" + (kh > 0 ? 1 : 0);
        if (cellRenderCache.get(cKey) !== sig) {
          cellRenderCache.set(cKey, sig);
          td.style.background = ignThermalBg(v, diff, kh);
          const nodes = [document.createTextNode(v + "°")];
          if (diff !== 0) {
            nodes.push(el("span", diff > 0 ? "cell-delta-pos" : "cell-delta-neg", (diff > 0 ? "+" : "") + diff));
          }
          if (kh > 0) {
            nodes.push(el("span", "cell-knock-flag", "!"));
          }
          td.replaceChildren.apply(td, nodes);
        }
      }
    }
    updateQuickBar("ign");
  }

  function renderVvtGrid(st) {
    const vvt = st.multitable && st.multitable.vvt;
    const tbl = byId("vvt-table");
    if (!vvt || !tbl) return;
    const rpmBins = vvt.rpm_bins || [];
    const loadBins = vvt.load_bins || [];
    if (!gridBuilt.vvt) {
      build2DGridSkeleton(tbl, "vvt", loadBins.length, rpmBins.length);
      gridBuilt.vvt = true;
    }
    rpmBins.forEach((r, ri) => {
      const th = byId("vvt-th-r-" + ri);
      if (th) th.textContent = String(Math.round(r));
    });
    loadBins.forEach((l, li) => {
      const th = byId("vvt-th-l-" + li);
      if (th) th.textContent = String(Math.round(l));
    });

    const cur = vvt.current || [];
    const prop = vvt.proposed || [];
    const act = vvt.active_cell || [-1, -1];
    const sel = selectedCell.vvt;
    const missions = st.missions || {};
    const mapSync = missions.map_sync || {};
    const vvtRoi = mapSync.vvt_roi || {};
    const vvtStates = vvtRoi.cell_states || {};
    const customFocus = mapSync.custom_focus_cell || null;
    const autoOn = st.autotuner_enabled !== false;

    rpmBins.forEach((r, ri) => {
      const th = byId("vvt-th-r-" + ri);
      if (th) th.classList.toggle("axis-live", act[1] === ri);
    });
    loadBins.forEach((l, li) => {
      const th = byId("vvt-th-l-" + li);
      if (th) th.classList.toggle("axis-live", act[0] === li);
    });

    for (let li = 0; li < loadBins.length; li++) {
      for (let ri = 0; ri < rpmBins.length; ri++) {
        const td = byId("vvt-c-" + li + "-" + ri);
        if (!td) continue;
        const v = (cur[li] && cur[li][ri]) ?? 0;
        const p = (prop[li] && prop[li][ri]) ?? v;
        const rState = autoOn ? (vvtStates[li + ":" + ri] || "") : "";
        const isCustom = Boolean(customFocus && customFocus.table_id === "vvt" && customFocus.load_idx === li && customFocus.rpm_idx === ri);
        flashIfChanged(td, "vvt:" + li + ":" + ri, v);
        td.classList.toggle("active-cell", act[0] === li && act[1] === ri);
        td.classList.toggle("selected-cell", Boolean(sel && sel.li === li && sel.ri === ri));
        td.classList.toggle("roi-pending", rState === "pending");
        td.classList.toggle("roi-converged", rState === "converged");
        td.classList.toggle("stuck-cell", rState === "stuck");
        td.classList.toggle("custom-focus-cell", isCustom);

        const cKey = "vvt:" + li + ":" + ri;
        const sig = v + "|" + p;
        if (cellRenderCache.get(cKey) !== sig) {
          cellRenderCache.set(cKey, sig);
          if (Math.abs(p - v) >= 0.5) {
            td.style.background = "#3B1C0E";
            td.replaceChildren(
              document.createTextNode(v + "%"),
              el("span", "cell-delta-warn", "→" + p)
            );
          } else {
            td.style.background = v >= 40 ? "#0B3922" : "#111620";
            td.textContent = v >= 40 ? ("ON(" + v + "%)") : "OFF";
          }
        }
      }
    }
    updateQuickBar("vvt");
  }

  function makeCurveHeaderRow(idPrefix, len, labelPrefix) {
    const tr = el("tr");
    tr.appendChild(el("th", null, labelPrefix));
    for (let i = 0; i < len; i++) {
      const th = el("th", null, "#" + (i + 1));
      th.id = "hdr-" + idPrefix + "-" + i;
      th.setAttribute("data-bin-col", idPrefix + "-" + i);
      tr.appendChild(th);
    }
    return tr;
  }

  function makeCurveInputRow(idPrefix, len, field, rowTitle, propPrefix) {
    const bounds = P15_CURVE_BOUNDS[field] || { min: 0, max: 255, step: 1 };
    const tr = el("tr");
    tr.appendChild(el("th", null, rowTitle));
    for (let i = 0; i < len; i++) {
      const td = el("td");
      td.setAttribute("data-bin-col", idPrefix + "-" + i);
      const inp = el("input");
      inp.id = "p15-" + field + "-" + i;
      inp.type = "number";
      inp.step = String(bounds.step);
      inp.min = String(bounds.min);
      inp.max = String(bounds.max);
      inp.addEventListener("change", () => {
        editCellRam({ table_id: "page15", field: field, index: i, value: parseFloat(inp.value) });
      });
      td.appendChild(inp);
      if (propPrefix) {
        const chip = el("span", "prop-chip", "");
        chip.id = "prop-" + propPrefix + "-" + i;
        td.appendChild(chip);
      }
      tr.appendChild(td);
    }
    return tr;
  }

  function buildPage15Skeleton() {
    if (!gridBuilt.p15Static) {
      const fg = byId("p15-flags-grid");
      if (fg) {
        const frag = document.createDocumentFragment();
        P15_FLAGS.forEach((f) => {
          const lbl = el("label", "chk-pill");
          const inp = el("input");
          inp.id = "p15-flag-" + f.bit;
          inp.type = "checkbox";
          inp.addEventListener("change", () => {
            editCellRam({ table_id: "page15", field: "flag_bit", index: f.bit, value: inp.checked });
          });
          lbl.appendChild(inp);
          lbl.appendChild(document.createTextNode(" " + f.label));
          frag.appendChild(lbl);
        });
        fg.replaceChildren(frag);
      }

      const sg = byId("p15-scalars-grid");
      if (sg) {
        const frag = document.createDocumentFragment();
        P15_SCALARS.forEach((sc) => {
          const wrap = el("div", "scalar-item");
          const lbl = el("label", null, sc.label);
          lbl.setAttribute("for", "p15-sc-" + sc.field);
          const inp = el("input");
          inp.id = "p15-sc-" + sc.field;
          inp.type = "number";
          inp.step = String(sc.step);
          inp.min = String(sc.min);
          inp.max = String(sc.max);
          inp.addEventListener("change", () => {
            editCellRam({ table_id: "page15", field: sc.field, value: parseFloat(inp.value) });
          });
          wrap.appendChild(lbl);
          wrap.appendChild(inp);
          frag.appendChild(wrap);
        });
        sg.replaceChildren(frag);
      }
      gridBuilt.p15Static = true;
    }

    if (!gridBuilt.curves) {
      const buildTbl = (tblId, rows) => {
        const tbl = byId(tblId);
        if (!tbl) return;
        const tbody = el("tbody");
        rows.forEach((r) => tbody.appendChild(r));
        tbl.replaceChildren(tbody);
      };

      buildTbl("p15-itb-table", [
        makeCurveHeaderRow("itb_rpm", 6, "RPM"),
        makeCurveInputRow("itb_rpm", 6, "itb_switch_tps_pct", "TPS Switch (%)", "itb_switch_tps_pct"),
        makeCurveInputRow("itb_rpm", 6, "itb_switch_load_pct", "Switch Load (%)", null),
      ]);
      buildTbl("p15-nltps-table", [
        makeCurveHeaderRow("nl_tps", 8, "Ponto"),
        makeCurveInputRow("nl_tps", 8, "nl_tps_raw_bins_pct", "Raw TPS (%)", null),
        makeCurveInputRow("nl_tps", 8, "nl_tps_out_vals_pct", "Mapped (%)", "nl_tps_out_vals_pct"),
      ]);
      buildTbl("p15-ct-table", [
        makeCurveHeaderRow("ct_rpm", 6, "RPM"),
        makeCurveInputRow("ct_rpm", 6, "ct_clt_weight_low", "Peso Baixa (%)", "ct_clt_weight_low"),
        makeCurveInputRow("ct_rpm", 6, "ct_clt_weight_high", "Peso Alta (%)", "ct_clt_weight_high"),
      ]);
      buildTbl("p15-xtau-table", [
        makeCurveHeaderRow("xtau_clt", 4, "CLT (°C)"),
        makeCurveInputRow("xtau_clt", 4, "xtau_puddle_frac", "Puddle X (%)", "xtau_puddle_frac"),
        makeCurveInputRow("xtau_clt", 4, "xtau_evap_ms", "Evap Tau (ms)", "xtau_evap_ms"),
        makeCurveHeaderRow("xtau_rpm", 4, "RPM Mult"),
        makeCurveInputRow("xtau_rpm", 4, "xtau_rpm_mult", "Mult (%)", "xtau_rpm_mult"),
      ]);
      buildTbl("p15-ego-table", [
        makeCurveHeaderRow("ego_rpm", 6, "RPM"),
        makeCurveInputRow("ego_rpm", 6, "ego_delay_ms", "Delay (ms)", "ego_delay_ms"),
      ]);
      gridBuilt.curves = true;
    }
  }

  function patchFieldInput(node, trackKey, val, disabled, titleTxt) {
    if (!node) return;
    node.disabled = disabled;
    if (titleTxt) node.title = titleTxt;
    flashIfChanged(node, trackKey, val);
    if (document.activeElement !== node) node.value = String(val);
  }

  function renderPage15Live(st) {
    const mt = st.multitable;
    const p15 = mt && mt.page15;
    if (!mt || !p15) return;
    buildPage15Skeleton();

    const cur = p15.current || {};
    const prop = p15.proposed || {};
    const activeBins = p15.active_bins || {};
    const locked = st.mode !== 2 || (st.connected && !mt.page15_writable);
    const lockTip = locked ? (mt.page15_note || "Page 15 bloqueada nesta ECU") : "";

    const flags = Number(cur.m52_adv_flags ?? 0);
    const hexBadge = byId("p15-flags-hex");
    if (hexBadge) hexBadge.textContent = "Flags: 0x" + flags.toString(16).padStart(2, "0").toUpperCase();
    P15_FLAGS.forEach((f) => {
      const chk = byId("p15-flag-" + f.bit);
      if (chk) {
        chk.disabled = locked;
        chk.title = lockTip;
        const isSet = Boolean(flags & (1 << f.bit));
        flashIfChanged(chk.parentElement, "p15:flag:" + f.bit, isSet ? 1 : 0);
        if (document.activeElement !== chk) chk.checked = isSet;
      }
    });

    P15_SCALARS.forEach((sc) => {
      patchFieldInput(byId("p15-sc-" + sc.field), "p15:sc:" + sc.field, cur[sc.field] ?? 0, locked, lockTip);
    });

    (cur.itb_rpm_bins || []).forEach((v, i) => { const h = byId("hdr-itb_rpm-" + i); if (h) h.textContent = String(v); });
    (cur.ct_rpm_bins || []).forEach((v, i) => { const h = byId("hdr-ct_rpm-" + i); if (h) h.textContent = String(v); });
    (cur.xtau_clt_bins_c || []).forEach((v, i) => { const h = byId("hdr-xtau_clt-" + i); if (h) h.textContent = v + "°C"; });
    (cur.xtau_rpm_bins || []).forEach((v, i) => { const h = byId("hdr-xtau_rpm-" + i); if (h) h.textContent = String(v); });
    (cur.ego_delay_rpm_bins || []).forEach((v, i) => { const h = byId("hdr-ego_rpm-" + i); if (h) h.textContent = String(v); });

    const arrays = [
      ["itb_switch_tps_pct", true],
      ["itb_switch_load_pct", false],
      ["nl_tps_raw_bins_pct", false],
      ["nl_tps_out_vals_pct", true],
      ["ct_clt_weight_low", true],
      ["ct_clt_weight_high", true],
      ["xtau_puddle_frac", true],
      ["xtau_evap_ms", true],
      ["xtau_rpm_mult", true],
      ["ego_delay_ms", true],
    ];
    arrays.forEach(([field, hasProp]) => {
      const arr = cur[field] || [];
      const pArr = prop[field] || [];
      arr.forEach((v, i) => {
        patchFieldInput(byId("p15-" + field + "-" + i), "p15:" + field + ":" + i, v, locked, lockTip);
        if (hasProp) {
          const pe = byId("prop-" + field + "-" + i);
          if (pe) {
            const pv = pArr[i];
            pe.textContent = (pv !== undefined && Math.abs(pv - v) >= 0.1) ? ("Prop: " + pv) : "";
          }
        }
      });
    });

    Object.entries(activeBins).forEach(([group, activeIdx]) => {
      const cacheKey = "bin:" + group;
      if (renderKeys[cacheKey] === activeIdx) return;
      renderKeys[cacheKey] = activeIdx;
      if (!binColsCache[group]) {
        binColsCache[group] = Array.from(document.querySelectorAll('[data-bin-col^="' + group + '-"]'));
      }
      binColsCache[group].forEach((node) => {
        const colIdx = Number(node.getAttribute("data-bin-col").split("-").pop());
        node.classList.toggle("active-bin", colIdx === activeIdx);
      });
    });

    const byCardId = {};
    (mt.tables || []).forEach((c) => { byCardId[c.id] = c; });
    const cardMeta = [
      ["ign", "ign-conf-badge", "ign-summary", "btn-apply-ign"],
      ["vvt", "vvt-conf-badge", "vvt-summary", "btn-apply-vvt"],
      ["itb_switch", "p15-itb-conf", "p15-itb-sum", "btn-apply-itb"],
      ["nl_tps", "p15-nltps-conf", "p15-nltps-sum", "btn-apply-nltps"],
      ["charge_temp", "p15-ct-conf", "p15-ct-sum", "btn-apply-ct"],
      ["xtau", "p15-xtau-conf", "p15-xtau-sum", "btn-apply-xtau"],
      ["ego_delay", "p15-ego-conf", "p15-ego-sum", "btn-apply-ego"],
    ];
    cardMeta.forEach(([cid, badgeId, sumId, btnId]) => {
      const c = byCardId[cid];
      if (!c) return;
      const b = byId(badgeId);
      if (b) {
        b.textContent = "Conf: " + c.confidence_pct + "% (" + c.samples + ")";
        b.className = "badge tabular-num " + (c.changed_count > 0 ? "warn" : (c.confidence_pct >= 80 ? "ok" : ""));
      }
      const s = byId(sumId);
      if (s) s.textContent = c.summary + " — " + c.reason;
      const btn = byId(btnId);
      if (btn) {
        const unloadedBlock = (cid === "ign" && st.connected && !mt.ign_loaded) || (cid === "vvt" && st.connected && !mt.vvt_loaded);
        const p15Block = c.page === 15 && st.connected && !mt.page15_writable;
        btn.disabled = st.mode !== 2 || p15Block || unloadedBlock || c.changed_count === 0;
        btn.title = p15Block ? lockTip : (unloadedBlock ? "Tabela não carregada da ECU" : "");
      }
    });
  }

  /* ==========================================================================
     6. 7-Sector Mission HUD, Active Cell Spotlight & AI Debug Drawer
     ========================================================================== */

  function openAiDrawer(open) {
    const drawer = byId("ai-debug-drawer");
    if (!drawer) return;
    const isOpen = Boolean(open);
    drawer.classList.toggle("hidden", !isOpen);
    drawer.setAttribute("aria-hidden", isOpen ? "false" : "true");
    storageSet(STORAGE_DRAWER, isOpen ? "open" : "closed");
    if (!isOpen) userDismissedDebugDrawer = true;
  }

  function focusCell(tableId, li, ri, shouldOpenDrawer) {
    selectGridCell(tableId, li, ri);
    if (shouldOpenDrawer) openAiDrawer(true);
    dispatch("cockpit:cell-focus", {
      tableId: tableId,
      li: li,
      ri: ri,
      openDrawer: Boolean(shouldOpenDrawer),
    });
  }

  function renderMissionsHud(st) {
    const m = st.missions;
    if (!m) return;

    const gateBtn = byId("btn-gate-mode");
    const gateMode = m.stage_gate_mode || "manual_confirm";
    if (gateBtn) {
      gateBtn.textContent = gateMode === "manual_confirm" ? "Revisão Manual: ON" : "Avanço Auto: ON";
      gateBtn.classList.toggle("active", gateMode === "manual_confirm");
    }

    const bar = byId("mission-sectors-bar");
    if (bar && Array.isArray(m.sectors)) {
      const secKey = m.current_sector + "|" + (m.ready_for_advance ? 1 : 0) + "|" + (m.completed_sectors || []).join(",");
      if (renderKeys.sectorsBar !== secKey) {
        renderKeys.sectorsBar = secKey;
        const frag = document.createDocumentFragment();
        m.sectors.forEach((sec) => {
          const btn = el("button", "sector-pill");
          btn.type = "button";
          btn.setAttribute("data-sector-id", String(sec.id));
          if (sec.completed) btn.classList.add("completed");
          if (sec.active) btn.classList.add("active");
          if (sec.active && m.ready_for_advance) btn.classList.add("ready");
          btn.disabled = sec.id === 7;
          btn.title = sec.title + " (" + sec.target_gear + ")";
          btn.textContent = (sec.completed ? "✓ " : "") + (SECTOR_SHORT_LABELS[sec.id] || ("S" + sec.id));
          if (sec.id <= 6) {
            btn.addEventListener("click", async () => {
              try {
                const res = await api("/api/missions/select-sector", "POST", { sector_id: sec.id });
                await refreshStatus();
                const pm = res && res.missions && res.missions.map_sync && res.missions.map_sync.primary_map;
                if (pm) scrollToMapPanel(pm);
              } catch (err) {
                showGlobalError("Etapa: " + err.message);
              }
            });
          }
          frag.appendChild(btn);
        });
        bar.replaceChildren(frag);
      }
    }

    const titleEl = byId("mission-sector-title");
    if (titleEl) titleEl.textContent = "Etapa " + m.current_sector + "/7 · " + (m.sector_title || "");
    const gearEl = byId("mission-sector-gear");
    const tz = m.target_zone || {};
    if (gearEl) gearEl.textContent = "Marcha: " + (tz.target_gear || "--");
    const ratEl = byId("mission-rationale");
    if (ratEl && m.rationale) ratEl.textContent = m.rationale;
    const preEl = byId("mission-prereqs");
    if (preEl && Array.isArray(m.prerequisites)) {
      const pKey = m.current_sector + "|" + m.prerequisites.join("|");
      if (renderKeys.prereqs !== pKey) {
        renderKeys.prereqs = pKey;
        const frag = document.createDocumentFragment();
        m.prerequisites.forEach((txt) => frag.appendChild(el("span", "prereq-chip", txt)));
        preEl.replaceChildren(frag);
      }
    }
    const instrEl = byId("mission-instruction");
    if (instrEl) instrEl.textContent = m.instruction || "";

    // Full-Region Coverage Bar + Coherence Audit Card
    const coh = m.coherence || null;
    const roiFill = byId("mission-roi-bar-fill");
    const roiLbl = byId("mission-roi-progress-label");
    if (coh) {
      const covPct = Number.isFinite(Number(coh.roi_coverage_pct)) ? Number(coh.roi_coverage_pct) : 0;
      const tot = Number(coh.roi_total || 0);
      const conv = Number(coh.roi_converged || 0);
      const reqPct = Number(coh.req_coverage_pct || 0);
      if (roiFill) roiFill.style.width = Math.max(0, Math.min(100, tot > 0 ? covPct : Number(m.progress_pct || 0))) + "%";
      if (roiLbl) {
        roiLbl.textContent = tot > 0
          ? (conv + "/" + tot + " células (" + Math.round(covPct) + "%" + (reqPct > 0 ? " · meta ≥ " + Math.round(reqPct) + "%" : "") + ")")
          : ("Progresso da etapa: " + Math.round(Number(m.progress_pct || 0)) + "%");
      }

      const cohBox = byId("stage-coherence-box");
      if (cohBox) {
        cohBox.classList.toggle("is-ready", Boolean(m.ready_for_advance));
        cohBox.classList.toggle("is-blocked", coh.verdict === "BLOQUEADO");
      }
      const scB = byId("coherence-score-badge");
      if (scB) {
        scB.textContent = "Score: " + (coh.score ?? "--") + "/100";
        scB.className = "badge tabular-num " + (coh.score >= 85 ? "ok" : (coh.score >= 60 ? "warn" : "crit"));
      }
      const vdB = byId("coherence-verdict-badge");
      if (vdB) {
        const vTxt = m.ready_for_advance ? "PRONTO P/ CONFIRMAR" : String(coh.verdict || "REVISAR");
        vdB.textContent = vTxt;
        vdB.className = "badge " + (coh.verdict === "BLOQUEADO" ? "crit" : ((m.ready_for_advance || coh.verdict === "COERENTE") ? "ok" : "warn"));
      }
      const chkList = byId("coherence-checks-list");
      const anomList = byId("coherence-anomalies-list");
      const cohKey = JSON.stringify([coh.checks || [], coh.anomalies || [], m.ready_for_advance]);
      if (renderKeys.coherence !== cohKey) {
        renderKeys.coherence = cohKey;
        if (chkList) {
          const frag = document.createDocumentFragment();
          (coh.checks || []).forEach((ck) => {
            const row = el("div", "coh-row coh-" + (ck.status || "ok"));
            row.appendChild(el("span", "coh-label", ck.label || ""));
            row.appendChild(el("span", "coh-detail", ck.detail || ""));
            frag.appendChild(row);
          });
          chkList.replaceChildren(frag);
        }
        if (anomList) {
          const frag = document.createDocumentFragment();
          (coh.anomalies || []).forEach((an) => frag.appendChild(el("div", "coh-anom", an)));
          anomList.replaceChildren(frag);
        }
      }
      const guidEl = byId("coherence-guidance-txt");
      if (guidEl) guidEl.textContent = coh.ready_message || m.check_guidance || "";

      const confirmBtn = byId("btn-confirm-advance");
      if (confirmBtn) {
        const isLast = m.current_sector >= 7;
        confirmBtn.disabled = isLast || !m.ready_for_advance;
        confirmBtn.textContent = isLast
          ? "Todas as Etapas Concluídas ✓"
          : (m.ready_for_advance
            ? ("Confirmar Coerência & Avançar para Etapa " + (m.current_sector + 1) + " →")
            : ("Aguardando Cobertura da Etapa " + m.current_sector + "..."));
      }
      const forceBtn = byId("btn-force-advance");
      if (forceBtn) {
        const showForce = m.current_sector < 7 && !m.ready_for_advance && gateMode === "manual_confirm";
        forceBtn.classList.toggle("hidden", !showForce);
      }
    }

    const g = m.gamification || {};
    const scoreVal = Number.isFinite(g.sync_score) ? g.sync_score : (m.sync_score || 0);
    const streakVal = Number.isFinite(g.streak_sec) ? g.streak_sec : (m.streak_sec || 0);
    const comboVal = Number.isFinite(g.combo_multiplier) ? g.combo_multiplier : (m.combo_multiplier || 1);
    const ptsVal = Number.isFinite(g.precision_points) ? g.precision_points : (m.precision_points || 0);

    const scEl = byId("mission-sync-score");
    if (scEl) scEl.textContent = Math.round(scoreVal) + "%";
    const stEl = byId("mission-streak");
    if (stEl) stEl.textContent = streakVal.toFixed(1) + "s";
    const cbEl = byId("mission-combo");
    if (cbEl) cbEl.textContent = comboVal.toFixed(1) + "x";
    const ptEl = byId("mission-points");
    if (ptEl) ptEl.textContent = String(ptsVal);

    const pers = m.persistence || { status: "tracking", apply_cycles: 0, stuck_cell: null };
    const pBadge = byId("mission-persistence-badge");
    if (pBadge) {
      if (m.ready_for_advance) {
        pBadge.textContent = "REVISAR MAPA";
        pBadge.className = "badge ok";
      } else if (pers.status === "debug_active") {
        pBadge.textContent = "DEBUG ATIVO";
        pBadge.className = "badge crit";
      } else if (pers.status === "insisting") {
        pBadge.textContent = "INSISTINDO";
        pBadge.className = "badge warn";
      } else {
        pBadge.textContent = "TRACKING";
        pBadge.className = "badge ok";
      }
    }

    // Sector 0 KOEO sensor checks bar (memoized)
    const koeoBar = byId("mission-koeo-bar");
    const koeoList = byId("mission-koeo-checks");
    if (koeoBar && koeoList) {
      koeoBar.classList.toggle("hidden", m.current_sector !== 0);
      const checks = m.koeo_checks || {};
      const kKey = JSON.stringify(checks);
      if (renderKeys.koeo !== kKey) {
        renderKeys.koeo = kKey;
        const frag = document.createDocumentFragment();
        Object.entries(checks).forEach(([k, ok]) => {
          const lbl = KOEO_LABELS[k] || k;
          const cls = ok ? "badge ok" : (k === "reset_prevent_ok" ? "badge warn" : "badge crit");
          frag.appendChild(el("span", cls, (ok ? "✓ " : "✕ ") + lbl));
        });
        koeoList.replaceChildren(frag);
      }
    }

    // Criteria chips (memoized)
    const critGrid = byId("mission-criteria-grid");
    if (critGrid && m.criteria && typeof m.criteria === "object") {
      const cKey = JSON.stringify(m.criteria);
      if (renderKeys.criteria !== cKey) {
        renderKeys.criteria = cKey;
        const frag = document.createDocumentFragment();
        Object.entries(m.criteria).forEach(([k, v]) => {
          if (v === null || v === undefined || typeof v === "object") return;
          const txt = k + ": " + String(v);
          const cls = typeof v === "boolean" ? (v ? "badge ok" : "badge warn") : "badge tabular-num";
          frag.appendChild(el("span", cls, txt));
        });
        critGrid.replaceChildren(frag);
      }
    }

    // Active Cell Spotlight bar
    const spotBar = byId("active-cell-spotlight");
    const spotTxt = byId("spotlight-text");
    if (spotBar && spotTxt) {
      const ac = m.active_cell || {};
      const tc = tz.target_cell;
      const sc = pers.stuck_cell;
      spotBar.classList.toggle("state-insisting", pers.status === "insisting");
      spotBar.classList.toggle("state-debug", pers.status === "debug_active");
      if (sc && (pers.status === "insisting" || pers.status === "debug_active")) {
        spotTxt.textContent = "Célula travada [" + Math.round(sc.load_bin) + "% @ " + Math.round(sc.rpm_bin) + " RPM] há " + sc.stuck_sec + "s (" + pers.apply_cycles + " ciclos) — clique p/ Debug AI.";
      } else if (tc) {
        spotTxt.textContent = "Ativa: [" + Math.round(ac.load_bin || 0) + "% @ " + Math.round(ac.rpm_bin || 0) + " RPM] | Alvo: [" + Math.round(tc.load_bin) + "% @ " + Math.round(tc.rpm_bin) + " RPM] " + (ac.in_target_zone ? "• NA ZONA VERDE" : "• FORA DA ZONA");
      } else {
        spotTxt.textContent = "Ativa: [" + Math.round(ac.load_bin || 0) + "% @ " + Math.round(ac.rpm_bin || 0) + " RPM] • Setor " + m.current_sector + " (" + (m.progress_pct || 0) + "%)";
      }
    }

    // Update AI Debug Drawer root causes + stuck cell summary
    renderDrawerRootCauses(m, st.alerts || {});

    // Auto-open drawer once on entering debug_active
    if (pers.status === "debug_active" && prevPersistenceStatus !== "debug_active" && !userDismissedDebugDrawer) {
      openAiDrawer(true);
    }
    if (pers.status === "tracking") {
      userDismissedDebugDrawer = false;
    }
  }

  function renderDrawerRootCauses(missions, alerts) {
    const statusBadge = byId("ai-drawer-status-badge");
    if (statusBadge) {
      const blocked = Boolean(alerts.overheat_critical || alerts.low_ram || alerts.lean_danger);
      const caution = Boolean(alerts.overheat || alerts.low_batt || alerts.high_batt || (missions.persistence && missions.persistence.status !== "tracking"));
      statusBadge.textContent = blocked ? "BLOCKED" : (caution ? "CAUTION" : "SAFE");
      statusBadge.className = "badge " + (blocked ? "crit" : (caution ? "warn" : "ok"));
    }

    const stuckEl = byId("ai-stuck-summary");
    const pers = missions.persistence || {};
    if (stuckEl) {
      if (pers.stuck_cell) {
        stuckEl.textContent = "Célula travada: Load " + Math.round(pers.stuck_cell.load_bin) + "% @ " + Math.round(pers.stuck_cell.rpm_bin) + " RPM (" + pers.stuck_cell.stuck_sec + "s | " + (pers.apply_cycles || 0) + " apply)";
      } else {
        stuckEl.textContent = "Estado: " + String(pers.status || "tracking").toUpperCase() + " • Setor " + missions.current_sector + " (" + (missions.progress_pct || 0) + "%)";
      }
    }

    const list = byId("ai-root-causes-list");
    if (!list) return;
    const causes = missions.root_causes || [];
    const rcKey = causes.map((c) => (c.code || "") + ":" + (c.severity || "") + ":" + (c.title || "")).join("|");
    if (renderKeys.rootCauses === rcKey) return;
    renderKeys.rootCauses = rcKey;
    if (!causes.length) {
      list.replaceChildren(el("div", "telemetry-sub", "Nenhuma causa raiz ativa detectada."));
      return;
    }
    const frag = document.createDocumentFragment();
    causes.forEach((c) => {
      const card = el("div", "root-cause-card sev-" + (c.severity || "info"));
      card.appendChild(el("div", "root-cause-title", "[" + String(c.severity || "info").toUpperCase() + "] " + (c.title || c.code || "")));
      if (c.detail) card.appendChild(el("div", "root-cause-detail", c.detail));
      if (c.recommendation) card.appendChild(el("div", "root-cause-rec", c.recommendation));
      frag.appendChild(card);
    });
    list.replaceChildren(frag);
  }

  function renderAiAdvisory(adv) {
    if (!adv) return;
    const sumEl = byId("ai-advisory-summary");
    const insEl = byId("ai-advisory-instruction");
    const warnBox = byId("ai-advisory-warnings");
    const actBox = byId("ai-actions-list");
    if (sumEl) sumEl.textContent = "[" + (adv.provider || "offline") + " • " + (adv.safety_status || "SAFE") + "] " + (adv.summary || "");
    if (insEl) insEl.textContent = adv.driver_instruction || "";

    if (warnBox) {
      const frag = document.createDocumentFragment();
      (adv.safety_warnings || []).forEach((w) => {
        frag.appendChild(el("div", "badge warn", w));
      });
      if (adv.llm_fallback_used && adv.llm_error) {
        frag.appendChild(el("div", "telemetry-sub", "Fallback offline ativado: " + adv.llm_error));
      }
      warnBox.replaceChildren(frag);
    }

    if (actBox) {
      const frag = document.createDocumentFragment();
      (adv.proposed_actions || []).forEach((act) => {
        const item = el("div", "ai-action-item" + (act.rejected ? " rejected" : ""));
        item.appendChild(el("div", "root-cause-title", (act.title || act.type || "Ação") + " (" + (act.type || "") + ")"));
        if (act.reason) item.appendChild(el("div", "root-cause-detail", act.reason));
        if (act.clamped_or_rejected_reason) {
          item.appendChild(el("div", "badge warn", act.clamped_or_rejected_reason));
        }
        const executable = act.safety_checked === true
          && act.rejected !== true
          && (act.type === "apply_table" || act.type === "edit_cell" || act.type === "set_sector");
        if (executable && act.action_id) {
          const btn = el("button", "primary btn-sm", "Aprovar e Aplicar em RAM");
          btn.type = "button";
          btn.addEventListener("click", async () => {
            btn.disabled = true;
            setInlineError("ai-advisory-err", "");
            try {
              await api("/api/ai-tuner/apply-action", "POST", { action_id: act.action_id, confirm: true });
              btn.textContent = "Aplicado em RAM ✓";
              await refreshStatus();
            } catch (err) {
              setInlineError("ai-advisory-err", "Ação recusada: " + err.message);
              btn.disabled = false;
            }
          });
          item.appendChild(btn);
        }
        frag.appendChild(item);
      });
      actBox.replaceChildren(frag);
    }
  }

  async function loadAiConfig() {
    try {
      const cfg = await api("/api/ai-tuner/config", "GET");
      const badge = byId("ai-cfg-badge");
      if (badge) badge.textContent = cfg.provider + (cfg.api_key_configured ? " (key RAM)" : "");
      const provSel = byId("ai-provider-select");
      const modInp = byId("ai-model-input");
      const urlInp = byId("ai-url-input");
      if (provSel && document.activeElement !== provSel) provSel.value = cfg.provider || "offline";
      if (modInp && document.activeElement !== modInp) modInp.value = cfg.model || "";
      if (urlInp && document.activeElement !== urlInp) urlInp.value = cfg.base_url || "";
    } catch (_) {
      /* backend offline */
    }
  }

  /* ==========================================================================
     7. Change Feed, Safety Alerts & Master Status Renderer
     ========================================================================== */

  function renderChangeFeed(st) {
    const box = byId("live-changes-box");
    const badge = byId("feed-count-badge");
    const items = st.recent_changes || [];
    if (badge) badge.textContent = items.length + " modificações";
    if (!box) return;
    const feedKey = items.length ? (items.length + "|" + (items[0].id ?? items[0].ts)) : "0";
    if (renderKeys.changeFeed === feedKey) return;
    renderKeys.changeFeed = feedKey;
    if (!items.length) {
      box.replaceChildren(el("span", "telemetry-sub", "Aguardando modificações manuais ou Auto-Apply RAM..."));
      return;
    }
    const frag = document.createDocumentFragment();
    items.forEach((it) => {
      const row = el("div", "chg-row");
      row.appendChild(el("span", "telemetry-sub", it.ts || ""));
      row.appendChild(el("span", "chg-src src-" + String(it.source || "MANUAL").replace(/[^A-Z0-9_-]/gi, ""), it.source || ""));
      row.appendChild(el("strong", null, (it.table || "") + " (P" + (it.page ?? 0) + ")"));
      const detail = el("span", "tabular-num");
      detail.appendChild(el("code", null, it.cell || ""));
      detail.appendChild(document.createTextNode(": " + it.old + " → "));
      detail.appendChild(el("strong", "cell-delta-pos", String(it.new)));
      if (it.delta) detail.appendChild(document.createTextNode(" (" + it.delta + ")"));
      row.appendChild(detail);
      frag.appendChild(row);
    });
    box.replaceChildren(frag);
  }

  function renderSafetyAlerts(st) {
    const al = st.alerts || {};
    const cutEl = byId("cutoff-badge");
    if (cutEl) cutEl.classList.toggle("hidden", !al.cutoff_suppressed);

    const ab = byId("alert-badges");
    if (!ab) return;
    const alKey = JSON.stringify(al);
    if (renderKeys.alerts === alKey) return;
    renderKeys.alerts = alKey;
    const frag = document.createDocumentFragment();
    const addBadge = (cls, txt) => {
      frag.appendChild(el("span", "badge " + cls, txt));
      frag.appendChild(document.createTextNode(" "));
    };
    if (al.overheat_critical) addBadge("crit", "CRÍTICO CLT >= 103°C");
    else if (al.overheat) addBadge("warn", "CLT >= 100°C");
    if (al.low_batt) addBadge("warn", "BAT BAIXA");
    if (al.high_batt) addBadge("warn", "BAT > 15.2V");
    if (al.low_ram) addBadge("crit", "LOW ECU RAM (<250B)");
    if (al.lean_danger) addBadge("crit", "MISTURA POBRE >65% LOAD");
    if (al.hard_limit) addBadge("crit", "HARD FUEL CUT 6800");
    else if (al.soft_limit) addBadge("warn", "SOFT LIMIT 6650");
    if (al.reset_prevent_warning) addBadge("warn", "DTR RESET PREVENT OFF");
    ab.replaceChildren(frag);
  }

  function detectAndEmitMissionEvents(st) {
    const m = st.missions || {};
    const curSec = typeof m.current_sector === "number" ? m.current_sector : 0;
    if (prevConnected && !st.connected) {
      dispatch("cockpit:mission-event", { kind: "ecu_disconnect", sectorId: curSec, payload: { error: st.last_error || "" } });
    }
    const compList = Array.isArray(m.completed_sectors) ? m.completed_sectors : [];
    const inZone = Boolean(m.active_cell && m.active_cell.in_target_zone);
    const pStatus = (m.persistence && m.persistence.status) || "tracking";
    const autoOn = st.autotuner_enabled !== false;

    if (autoOn) {
      const newCompleted = compList.filter((id) => !prevCompletedSet.has(id));
      if (prevSector !== null && newCompleted.length > 0) {
        dispatch("cockpit:mission-event", {
          kind: "sector_complete",
          sectorId: newCompleted[0],
          payload: { completed: newCompleted, nextSector: curSec, target_zone: m.target_zone || null },
        });
      } else if (prevSector !== null && curSec !== prevSector) {
        dispatch("cockpit:mission-event", {
          kind: "sector_change",
          sectorId: curSec,
          payload: { from: prevSector, to: curSec, target_zone: m.target_zone || null },
        });
      }
      if (inZone !== prevInZone) {
        dispatch("cockpit:mission-event", {
          kind: inZone ? "zone_enter" : "zone_exit",
          sectorId: curSec,
          payload: { target_zone: m.target_zone || null },
        });
      }
      if (pStatus !== prevPersistenceStatus) {
        dispatch("cockpit:mission-event", {
          kind: "persistence_change",
          sectorId: curSec,
          payload: { from: prevPersistenceStatus, to: pStatus, status: pStatus, root_causes: m.root_causes || [] },
        });
      }
    }
    prevSector = curSec;
    prevCompletedSet = new Set(compList);
    prevInZone = inZone;
    prevPersistenceStatus = pStatus;
  }

  function inferScopePreset(targets, autoOn) {
    if (!autoOn && (!targets || targets.length === 0)) return "monitor_only";
    const cur = (targets || []).slice().sort().join(",");
    const keys = Object.keys(TARGET_PRESET_MAP);
    for (let i = 0; i < keys.length; i++) {
      const k = keys[i];
      if (TARGET_PRESET_MAP[k].slice().sort().join(",") === cur) return k;
    }
    return "custom";
  }

  function renderAutoTunerScope(st) {
    const autoOn = st.autotuner_enabled !== false;
    const targets = Array.isArray(st.tuning_targets) ? st.tuning_targets : TARGET_PRESET_MAP.all;
    const tSet = new Set(targets);
    const mt = st.multitable || {};
    const p15Writable = Boolean(mt && mt.page15_writable);
    const missions = st.missions || {};
    const mapSync = missions.map_sync || {};
    const highlighted = new Set(Array.isArray(mapSync.highlighted_maps) ? mapSync.highlighted_maps : []);
    const roi = mapSync.roi || {};
    const ignRoi = mapSync.ign_roi || {};
    const vvtRoi = mapSync.vvt_roi || {};
    const customFocus = mapSync.custom_focus_cell || null;

    const atBtn = byId("btn-autotuner-toggle");
    if (atBtn) {
      atBtn.textContent = autoOn ? "Auto-Tuner: ON (Calibração Ativa)" : "Auto-Tuner: OFF (Modo Monitor)";
      atBtn.className = autoOn ? "autotuner-on" : "autotuner-off";
    }
    const modeBadge = byId("autotuner-mode-badge");
    if (modeBadge) {
      modeBadge.textContent = autoOn
        ? ("AUTO-TUNER ATIVO (" + targets.length + "/8 mapas)")
        : "MODO MONITOR (Auto-Tuner OFF)";
      modeBadge.className = "badge " + (autoOn ? "ok" : "");
    }
    const missionHud = byId("mission-hud");
    if (missionHud) missionHud.classList.toggle("autotuner-standby", !autoOn);
    const roiLeg = byId("ve-roi-legend");
    if (roiLeg) roiLeg.classList.toggle("hidden", !autoOn);

    const clearFocusBtn = byId("btn-clear-focus-cell");
    if (clearFocusBtn) {
      clearFocusBtn.classList.toggle("hidden", !customFocus);
      if (customFocus) {
        clearFocusBtn.textContent = "Limpar Alvo (" + String(customFocus.table_id || "ve").toUpperCase() + " " + Math.round(customFocus.load_bin || 0) + "%@" + Math.round(customFocus.rpm_bin || 0) + ")";
      }
    }

    const presetSel = byId("tuning-preset-select");
    if (presetSel && document.activeElement !== presetSel) {
      presetSel.value = inferScopePreset(targets, autoOn);
    }

    SCOPE_TARGET_META.forEach((item) => {
      const chk = byId(item.chkId);
      const isP15 = item.target !== "ve" && item.target !== "ign" && item.target !== "vvt";
      const hwLock = (item.target === "ign" && st.connected && !mt.ign_loaded)
        || (item.target === "vvt" && st.connected && !mt.vvt_loaded)
        || (isP15 && st.connected && !p15Writable);
      if (chk) {
        chk.disabled = hwLock;
        if (document.activeElement !== chk) chk.checked = tSet.has(item.target) && !hwLock;
      }

      const activeForTuning = autoOn && tSet.has(item.target) && !hwLock;
      const inSector = autoOn && highlighted.has(item.target);
      const panel = getCachedPanel(item.panelId);
      if (panel) {
        panel.classList.toggle("panel-sector-active", inSector);
        panel.classList.toggle("panel-monitor-only", !activeForTuning);
      }
      const badge = byId(item.badgeId);
      if (badge) {
        let extra = "";
        if (item.target === "ve" && autoOn && (roi.total_cells || 0) > 0) {
          extra = " · ROI " + (roi.converged_cells || 0) + "/" + roi.total_cells;
        } else if (item.target === "ign" && autoOn && (ignRoi.total_cells || 0) > 0) {
          extra = " · ROI " + (ignRoi.converged_cells || 0) + "/" + ignRoi.total_cells;
        } else if (item.target === "vvt" && autoOn && (vvtRoi.total_cells || 0) > 0) {
          extra = " · ROI " + (vvtRoi.converged_cells || 0) + "/" + vvtRoi.total_cells;
        }
        badge.textContent = (activeForTuning ? (inSector ? "SETOR ATIVO" : "AUTO ON") : "MONITOR") + extra;
        badge.className = "badge tabular-num " + (inSector ? "cyan" : (activeForTuning ? "ok" : ""));
      }
    });
  }

  function renderStatus(st) {
    if (!st || typeof st !== "object") return;
    const oldConn = prevConnected;
    lastState = st;
    window.M52Cockpit.lastState = st;

    [1, 2, 3].forEach((m) => {
      const b = byId("btn-mode-" + m);
      if (b) b.classList.toggle("active", st.mode === m);
    });
    const proxyCard = byId("proxy-card");
    if (proxyCard) proxyCard.classList.toggle("hidden", st.mode !== 1);
    const csvCard = byId("csv-card");
    if (csvCard) csvCard.classList.toggle("hidden", st.mode !== 3);

    const connBtn = byId("btn-connect");
    if (connBtn) {
      connBtn.textContent = st.connected ? "Desconectar" : "Conectar ECU";
      connBtn.className = st.connected ? "danger" : "primary";
    }

    const vBtn = byId("btn-voice");
    if (vBtn) {
      vBtn.textContent = "Voz Backend: " + (st.voice_enabled ? "ON" : "OFF");
      vBtn.classList.toggle("active", Boolean(st.voice_enabled));
    }

    // Live Auto-Apply strip
    const laBtn = byId("btn-live-auto");
    if (laBtn) {
      laBtn.textContent = st.live_auto_apply ? "Auto-Apply RAM ao Vivo: ON (GRAVANDO RAM)" : "Auto-Apply RAM ao Vivo: OFF";
      laBtn.className = st.live_auto_apply ? "live-on" : "";
      laBtn.disabled = st.mode !== 2;
    }
    const laTables = new Set(st.live_auto_tables || []);
    const mt = st.multitable || null;
    const p15Writable = Boolean(mt && mt.page15_writable);
    const setChk = (id, checked, disabled) => {
      const elChk = byId(id);
      if (!elChk) return;
      if (disabled !== undefined) elChk.disabled = disabled;
      if (document.activeElement !== elChk) elChk.checked = checked;
    };
    setChk("auto-chk-ve", laTables.has("ve"));
    setChk("auto-chk-ign", laTables.has("ign"), st.connected && mt && !mt.ign_loaded);
    setChk("auto-chk-vvt", laTables.has("vvt"), st.connected && mt && !mt.vvt_loaded);
    setChk("auto-chk-p15", laTables.has("all_m52") && (!st.connected || p15Writable), st.connected && !p15Writable);

    const sigBadge = byId("ecu-sig-badge");
    if (sigBadge) {
      sigBadge.textContent = st.connected ? ("ECU: " + (st.ecu_signature || "Conectada")) : "ECU: Desconectada";
      sigBadge.className = "badge " + (st.connected ? "ok" : "");
    }

    const fwBanner = byId("fw-alert-banner");
    if (mt) {
      const p15Badge = byId("mt-p15-badge");
      if (p15Badge) {
        p15Badge.textContent = mt.page15_note || (mt.page15_writable ? "Page 15 M52 v3 ATIVA" : "Page 15 bloqueada");
        p15Badge.className = "badge " + (mt.page15_writable ? "ok" : "warn");
      }
      const btnMtAll = byId("btn-mt-all");
      if (btnMtAll) btnMtAll.disabled = st.mode !== 2 || (st.connected && !mt.page15_writable);
      if (fwBanner) {
        if (!st.connected) {
          fwBanner.className = "fw-banner hidden";
          fwBanner.textContent = "";
        } else if (!mt.page15_writable) {
          fwBanner.className = "fw-banner warn";
          fwBanner.textContent = "⚠ ECU conectada em " + (st.ecu_signature || "firmware legado") + ": Page 15 M52 v3 bloqueada (modo somente leitura). Grave firmware 2025.01.7 M52 v3 para liberar todas as 5 curvas.";
        } else {
          fwBanner.className = "fw-banner ok";
          fwBanner.textContent = "✓ Firmware " + st.ecu_signature + " M52 v3 VERIFICADO — Todas as 8 tabelas (VE, Ignição, VANOS + 5 curvas Page 15) liberadas em RAM.";
        }
      }
    }

    const dirty = st.dirty_pages || [];
    const dBadge = byId("mt-dirty-badge");
    if (dBadge) {
      dBadge.textContent = dirty.length ? ("RAM não gravada: Pages [" + dirty.join(", ") + "]") : "RAM limpa";
      dBadge.className = "badge " + (dirty.length ? "warn" : "");
    }

    const ramCnt = byId("ram-counters");
    if (ramCnt) ramCnt.textContent = "RAM Writes: " + (st.ram_write_count || 0) + " | EEPROM Burns: " + (st.burn_count || 0);
    const snapInfo = byId("snap-info");
    if (snapInfo) snapInfo.textContent = "Snapshots: " + (st.snapshot_count || 0) + " | Pendentes: " + (st.pending_changes || []).length;

    const btnApplyRam = byId("btn-apply-ram");
    if (btnApplyRam) btnApplyRam.disabled = st.mode !== 2;
    const btnBurn = byId("btn-burn");
    if (btnBurn) btnBurn.disabled = st.mode !== 2 || !st.connected;
    const btnMtBurn = byId("btn-mt-burn");
    if (btnMtBurn) btnMtBurn.disabled = st.mode !== 2 || !st.connected;

    if (st.tcp_proxy) {
      const pBadge = byId("proxy-stats");
      if (pBadge) {
        pBadge.textContent = st.tcp_proxy.running
          ? ("ATIVO em " + st.tcp_proxy.host + ":" + st.tcp_proxy.port + " | Clientes: " + st.tcp_proxy.active_clients + " | Bytes: " + st.tcp_proxy.bytes_forwarded)
          : "Proxy parado";
        pBadge.className = "badge tabular-num " + (st.tcp_proxy.running ? "ok" : "");
      }
    }

    showGlobalError(st.last_error ? ("Serial: " + st.last_error) : "");
    renderSafetyAlerts(st);

    // Fail-closed ECU freeRAM badge (explicitly flags 0 B as critical!)
    const s = st.latest;
    const frBadge = byId("freeram-badge");
    if (frBadge) {
      const fr = getLiveFreeRam(st);
      if (fr !== null) {
        frBadge.textContent = "ECU freeRAM: " + fr + " B";
        frBadge.className = "badge tabular-num " + (fr < MIN_FREE_RAM_BYTES ? "crit" : (fr < 400 ? "warn" : "ok"));
      } else {
        frBadge.textContent = "ECU freeRAM: -- B";
        frBadge.className = "badge tabular-num";
      }
    }

    if (s) {
      const setTxt = (id, txt) => { const n = byId(id); if (n) n.textContent = txt; };
      setTxt("g-rpm", String(Math.round(s.rpm || 0)));
      setTxt("g-afr", Number(s.afr ?? 0).toFixed(2));
      setTxt("g-afr-tgt", "Alvo: " + Number(s.afr_target ?? 0).toFixed(2) + " | EGO: " + (s.ego_corr ?? "--") + "%");
      setTxt("g-map", (s.map_kpa ?? "--") + " kPa");
      setTxt("g-baro", "Baro: " + (s.baro_kpa ?? "--") + " | TPS: " + (s.tps ?? "--") + "%");
      setTxt("g-clt", (s.clt ?? "--") + " °C");
      setTxt("g-ct", "Charge: " + (s.m52_charge_temp ?? "--") + " °C | IAT: " + (s.iat ?? "--") + " °C");
      setTxt("g-batt", Number(s.battery_v ?? 0).toFixed(2) + " V");
      setTxt("g-pw", "PW1: " + Number(s.pw_ms ?? 0).toFixed(2) + " ms | VVT: " + (s.vvt_duty ?? "--") + "%");
      setTxt("g-itb", (s.m52_itb_load || s.load || 0) + "%");
      setTxt("g-load", "FuelLoad: " + (s.load ?? "--") + "% | VE: " + (s.ve_current ?? "--") + "%");
      setTxt("g-adv", Number(s.advance_deg ?? 0).toFixed(1) + "°");
      setTxt("g-knock", s.knock_active ? ("KNOCK ATIVO (" + (s.knock_count || 0) + ")") : ("Knock: " + (s.knock_count || 0) + " eventos"));
      setTxt("g-xtau", (s.m52_xtau_corr_pct > 0 ? "+" : "") + (s.m52_xtau_corr_pct ?? 0) + "%");
      const hex = "0x" + (s.m52_status_flags || 0).toString(16).padStart(2, "0").toUpperCase();
      setTxt("g-flags-txt", "Flags: " + hex);
      setTxt("active-coords-badge", Math.round(s.rpm || 0) + " RPM | " + (s.load ?? 0) + "% Load | TPS " + (s.tps ?? 0) + "%");
    }

    const covBadge = byId("cov-badge");
    if (covBadge) covBadge.textContent = (st.tuned_cells || 0) + "/" + (st.total_cells || 256) + " células";

    const sw = st.itb_switchpoints || {};
    const swKeys = Object.keys(sw);
    const swBox = byId("itb-switch-box");
    if (swBox) {
      swBox.textContent = swKeys.length
        ? ("ITB Switchpoints (~90% Baro): " + swKeys.map((k) => k + " RPM → " + sw[k] + "% TPS").join(" | "))
        : "ITB Switchpoints: aguardando ~90% Baro...";
    }

    const tr = st.transcript || [];
    const trBox = byId("transcript-box");
    if (trBox && tr.length) {
      const trKey = tr.length + "|" + (tr[tr.length - 1].t_sec ?? 0);
      if (renderKeys.transcript !== trKey) {
        renderKeys.transcript = trKey;
        trBox.textContent = tr.map((x) => "[" + Number(x.t_sec || 0).toFixed(1) + "s] [" + x.tag + "] " + x.text).join("\n");
      }
    }

    if (st.ai_tuner && st.ai_tuner.config) {
      const cfg = st.ai_tuner.config;
      const cfgBadge = byId("ai-cfg-badge");
      if (cfgBadge) cfgBadge.textContent = cfg.provider + (cfg.api_key_configured ? " (key RAM)" : "");
    }

    renderAutoTunerScope(st);
    renderMissionsHud(st);
    renderChangeFeed(st);
    renderVeGrid(st);
    renderIgnGrid(st);
    renderVvtGrid(st);
    renderPage15Live(st);
    updateBurnModalState();

    detectAndEmitMissionEvents(st);
    prevConnected = Boolean(st.connected);

    dispatch("cockpit:telemetry", {
      state: st,
      prevConnected: oldConn,
      receivedAt: performance.now(),
    });
  }

  /* ==========================================================================
     8. Event Wiring, Networking & Boot
     ========================================================================== */

  function selectedAutoTables() {
    const out = [];
    if (byId("auto-chk-ve")?.checked) out.push("ve");
    if (byId("auto-chk-ign")?.checked) out.push("ign");
    if (byId("auto-chk-vvt")?.checked) out.push("vvt");
    if (byId("auto-chk-p15")?.checked) out.push("all_m52");
    return out;
  }

  function selectedScopeTargets() {
    const out = [];
    SCOPE_TARGET_META.forEach((item) => {
      const chk = byId(item.chkId);
      if (chk && chk.checked) out.push(item.target);
    });
    return out;
  }

  async function loadPorts() {
    try {
      const data = await api("/api/ports", "GET");
      const sel = byId("port-select");
      if (!sel) return;
      const frag = document.createDocumentFragment();
      (data.ports || []).forEach((p) => {
        const opt = el("option", null, p.device + " — " + p.description);
        opt.value = p.device;
        frag.appendChild(opt);
      });
      sel.replaceChildren(frag);
    } catch (_) {
      /* ignore */
    }
  }

  async function refreshStatus() {
    const st = await api("/api/status", "GET");
    renderStatus(st);
  }

  function connectWs() {
    if (wsReconnectTimer) {
      clearTimeout(wsReconnectTimer);
      wsReconnectTimer = null;
    }
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const badge = byId("ws-badge");
    try {
      ws = new WebSocket(proto + "://" + window.location.host + "/ws/telemetry");
    } catch (_) {
      return;
    }
    ws.onopen = () => {
      if (badge) { badge.textContent = "WS: LIVE"; badge.className = "badge ok tabular-num"; }
    };
    ws.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data);
        if (!wsCoolingDown) {
          const t0 = performance.now();
          renderStatus(parsed);
          const elapsed = performance.now() - t0;
          if (elapsed > 14 && typeof window.requestAnimationFrame === "function") {
            wsCoolingDown = true;
            window.requestAnimationFrame(() => {
              wsCoolingDown = false;
              if (pendingWsState !== null) {
                const latest = pendingWsState;
                pendingWsState = null;
                renderStatus(latest);
              }
            });
          }
        } else {
          pendingWsState = parsed;
        }
      } catch (_) {
        /* ignore malformed frame */
      }
    };
    ws.onclose = () => {
      if (badge) { badge.textContent = "WS: RECONNECT"; badge.className = "badge warn tabular-num"; }
      wsReconnectTimer = setTimeout(connectWs, 1500);
    };
  }

  function bindControls() {
    const on = (id, ev, fn) => {
      const node = byId(id);
      if (node) node.addEventListener(ev, fn);
    };

    [1, 2, 3].forEach((m) => {
      on("btn-mode-" + m, "click", async () => {
        try {
          await api("/api/mode", "POST", { mode: m });
          await refreshStatus();
        } catch (err) {
          showGlobalError("Modo: " + err.message);
        }
      });
    });

    on("btn-connect", "click", async () => {
      const btn = byId("btn-connect");
      if (btn) btn.disabled = true;
      if (btn && !(lastState && lastState.connected)) btn.textContent = "Conectando...";
      try {
        if (lastState && lastState.connected) {
          await api("/api/disconnect", "POST", {});
        } else {
          const port = (byId("port-select") && byId("port-select").value) || "sim://m52";
          await api("/api/connect", "POST", { port: port });
        }
      } catch (err) {
        showGlobalError("Serial: " + err.message);
      } finally {
        if (btn) btn.disabled = false;
        await refreshStatus().catch(() => {});
      }
    });

    on("btn-voice", "click", async () => {
      const next = !(lastState && lastState.voice_enabled);
      await api("/api/voice", "POST", { enabled: next }).catch((e) => showGlobalError(e.message));
      await refreshStatus().catch(() => {});
    });

    ["all", "cockpit", "maps", "logs"].forEach((v) => {
      on("btn-view-" + v, "click", () => setWorkspaceView(v));
    });

    on("btn-controls-drawer", "click", () => {
      const tray = byId("precision-controls-tray");
      const btn = byId("btn-controls-drawer");
      if (!tray) return;
      const open = tray.classList.contains("hidden");
      tray.classList.toggle("hidden", !open);
      if (btn) {
        btn.setAttribute("aria-expanded", open ? "true" : "false");
        btn.textContent = open ? "Controles & Mapas ▴" : "Controles & Mapas ▾";
      }
    });

    on("btn-confirm-advance", "click", async () => {
      try {
        await api("/api/missions/confirm-advance", "POST", { force: false });
        await refreshStatus();
      } catch (err) {
        showGlobalError("Avançar Etapa: " + err.message);
      }
    });

    on("btn-force-advance", "click", async () => {
      try {
        await api("/api/missions/confirm-advance", "POST", { force: true });
        await refreshStatus();
      } catch (err) {
        showGlobalError("Avançar Etapa: " + err.message);
      }
    });

    on("btn-gate-mode", "click", async () => {
      const curMode = (lastState && lastState.missions && lastState.missions.stage_gate_mode) || "manual_confirm";
      const nextMode = curMode === "manual_confirm" ? "auto_advance" : "manual_confirm";
      try {
        await api("/api/missions/gate-mode", "POST", { mode: nextMode });
        await refreshStatus();
      } catch (err) {
        showGlobalError("Gate Mode: " + err.message);
      }
    });

    on("btn-autotuner-toggle", "click", async () => {
      const next = !(lastState && lastState.autotuner_enabled);
      try {
        await api("/api/autotuner/config", "POST", { enabled: next });
        await refreshStatus();
      } catch (err) {
        showGlobalError("Auto-Tuner: " + err.message);
      }
    });

    on("tuning-preset-select", "change", async () => {
      const sel = byId("tuning-preset-select");
      const preset = sel ? sel.value : "all";
      try {
        const payload = { preset: preset };
        if (preset !== "monitor_only") payload.enabled = true;
        await api("/api/autotuner/config", "POST", payload);
        await refreshStatus();
      } catch (err) {
        showGlobalError("Escopo: " + err.message);
      }
    });

    SCOPE_TARGET_META.forEach((item) => {
      on(item.chkId, "change", async () => {
        try {
          await api("/api/autotuner/config", "POST", { targets: selectedScopeTargets() });
          await refreshStatus();
        } catch (err) {
          showGlobalError("Escopo: " + err.message);
        }
      });
    });

    on("btn-focus-active-map", "click", () => {
      const pm = lastState && lastState.missions && lastState.missions.map_sync && lastState.missions.map_sync.primary_map;
      scrollToMapPanel(pm || "ve");
    });

    on("btn-clear-focus-cell", "click", async () => {
      try {
        await api("/api/missions/focus-cell", "POST", { table_id: "ve", clear: true });
        await refreshStatus();
      } catch (err) {
        showGlobalError("Alvo: " + err.message);
      }
    });

    on("btn-live-auto", "click", async () => {
      const next = !(lastState && lastState.live_auto_apply);
      try {
        await api("/api/live-auto-apply", "POST", { enabled: next, tables: selectedAutoTables() });
        await refreshStatus();
      } catch (err) {
        showGlobalError("Auto-Apply: " + err.message);
      }
    });

    ["auto-chk-ve", "auto-chk-ign", "auto-chk-vvt", "auto-chk-p15"].forEach((id) => {
      on(id, "change", async () => {
        const enabled = Boolean(lastState && lastState.live_auto_apply);
        try {
          await api("/api/live-auto-apply", "POST", { enabled: enabled, tables: selectedAutoTables() });
        } catch (err) {
          showGlobalError("Auto-Apply: " + err.message);
        }
      });
    });

    on("view-ve", "click", () => {
      heatmapView = "ve";
      byId("view-ve")?.classList.add("active");
      byId("view-cnt")?.classList.remove("active");
      if (lastState) renderVeGrid(lastState);
    });
    on("view-cnt", "click", () => {
      heatmapView = "cnt";
      byId("view-cnt")?.classList.add("active");
      byId("view-ve")?.classList.remove("active");
      if (lastState) renderVeGrid(lastState);
    });

    on("btn-apply-ram", "click", async () => {
      try {
        await api("/api/ve/apply-ram", "POST", {});
        dispatch("cockpit:mission-event", { kind: "ram_applied", sectorId: prevSector || 0, payload: { table_id: "ve" } });
        await refreshStatus();
      } catch (err) {
        setInlineError("ve-edit-err", err.message);
      }
    });
    on("btn-undo", "click", async () => {
      await api("/api/ve/undo", "POST", {}).catch((e) => setInlineError("ve-edit-err", e.message));
      await refreshStatus().catch(() => {});
    });
    on("btn-snapshot", "click", async () => {
      await api("/api/ve/snapshot", "POST", {}).catch((e) => showGlobalError(e.message));
      await refreshStatus().catch(() => {});
    });
    on("btn-undo-all", "click", async () => {
      await api("/api/tables/undo", "POST", {}).catch((e) => showGlobalError(e.message));
      await refreshStatus().catch(() => {});
    });

    const applyMap = [
      ["btn-apply-ign", "ign"],
      ["btn-apply-vvt", "vvt"],
      ["btn-apply-itb", "itb_switch"],
      ["btn-apply-nltps", "nl_tps"],
      ["btn-apply-ct", "charge_temp"],
      ["btn-apply-xtau", "xtau"],
      ["btn-apply-ego", "ego_delay"],
      ["btn-mt-all", "all_m52"],
    ];
    applyMap.forEach(([btnId, tid]) => {
      on(btnId, "click", async () => {
        try {
          await api("/api/tables/apply-ram", "POST", { table_id: tid });
          dispatch("cockpit:mission-event", { kind: "ram_applied", sectorId: prevSector || 0, payload: { table_id: tid } });
          await refreshStatus();
        } catch (err) {
          setInlineError(errBoxForTable(tid === "ign" || tid === "vvt" ? tid : "page15"), err.message);
        }
      });
    });

    // Quick-edit controls
    ["ve", "ign"].forEach((tid) => {
      on(tid + "-sel-val", "keydown", (ev) => { if (ev.key === "Enter") commitQuickCell(tid); });
      on(tid + "-btn-minus", "click", () => nudgeQuickCell(tid, -1));
      on(tid + "-btn-plus", "click", () => nudgeQuickCell(tid, 1));
      on(tid + "-btn-set", "click", () => commitQuickCell(tid));
      on(tid + "-btn-guide", "click", () => guideToSelectedCell(tid));
    });
    on("vvt-sel-val", "keydown", (ev) => { if (ev.key === "Enter") commitQuickCell("vvt"); });
    on("vvt-btn-toggle", "click", toggleQuickVvt);
    on("vvt-btn-set", "click", () => commitQuickCell("vvt"));
    on("vvt-btn-guide", "click", () => guideToSelectedCell("vvt"));

    // Explicit Manual Burn Modal triggers
    on("btn-burn", "click", () => openBurnModal("ve"));
    on("btn-mt-burn", "click", () => openBurnModal("multi"));
    on("burn-modal-chk", "change", updateBurnModalState);
    on("btn-burn-cancel", "click", closeBurnModal);
    on("btn-burn-confirm", "click", executeConfirmedBurn);
    const backdrop = byId("burn-modal-backdrop");
    if (backdrop) {
      backdrop.addEventListener("click", (ev) => {
        if (ev.target === backdrop) closeBurnModal();
      });
    }
    window.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && burnModalState.open) closeBurnModal();
    });

    // Missions controls
    on("btn-koeo-ack", "click", async () => {
      try {
        await api("/api/missions/ack-koeo", "POST", { confirm_sensors: true });
        await refreshStatus();
      } catch (err) {
        showGlobalError("KOEO: " + err.message);
      }
    });
    on("btn-mission-reset-sector", "click", async () => {
      await api("/api/missions/reset-sector", "POST", {}).catch((e) => showGlobalError(e.message));
      await refreshStatus().catch(() => {});
    });
    on("btn-mission-reset-all", "click", async () => {
      await api("/api/missions/reset-all", "POST", {}).catch((e) => showGlobalError(e.message));
      await refreshStatus().catch(() => {});
    });

    // Inline Debug / AI Master Tuner Drawer controls
    on("btn-ai-drawer-toggle", "click", () => {
      const drawer = byId("ai-debug-drawer");
      openAiDrawer(drawer ? drawer.classList.contains("hidden") : true);
    });
    on("btn-ai-drawer-close", "click", () => openAiDrawer(false));
    on("btn-spotlight-debug", "click", () => openAiDrawer(true));

    on("btn-ai-advise", "click", async () => {
      const btn = byId("btn-ai-advise");
      const qInp = byId("ai-question-input");
      if (btn) btn.disabled = true;
      setInlineError("ai-advisory-err", "");
      try {
        const adv = await api("/api/ai-tuner/advise", "POST", {
          question: qInp && qInp.value.trim() ? qInp.value.trim() : null,
          include_llm: true,
        });
        renderAiAdvisory(adv);
      } catch (err) {
        setInlineError("ai-advisory-err", "AI Tuner erro: " + err.message);
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    on("ai-provider-select", "change", () => {
      const modInp = byId("ai-model-input");
      const urlInp = byId("ai-url-input");
      const keyInp = byId("ai-key-input");
      if (modInp) modInp.value = "";
      if (urlInp) urlInp.value = "";
      if (keyInp) keyInp.value = "";
      setInlineError("ai-advisory-err", "");
    });

    on("ai-cfg-form", "submit", async (ev) => {
      ev.preventDefault();
      setInlineError("ai-advisory-err", "");
      const provSel = byId("ai-provider-select");
      const modInp = byId("ai-model-input");
      const urlInp = byId("ai-url-input");
      const keyInp = byId("ai-key-input");
      const prov = provSel ? provSel.value : "offline";
      const model = modInp && modInp.value.trim() ? modInp.value.trim() : null;
      const baseUrl = urlInp && urlInp.value.trim() ? urlInp.value.trim() : null;
      const rawKey = keyInp ? keyInp.value : "";
      const payload = { provider: prov, model: model, base_url: baseUrl };
      if (rawKey && prov !== "offline") payload.api_key = rawKey;
      try {
        const cfg = await api("/api/ai-tuner/config", "POST", payload);
        if (provSel) provSel.value = cfg.provider || prov;
        if (modInp) modInp.value = cfg.model || "";
        if (urlInp) urlInp.value = cfg.base_url || "";
        const badge = byId("ai-cfg-badge");
        if (badge) badge.textContent = cfg.provider + (cfg.api_key_configured ? " (key RAM)" : "");
      } catch (err) {
        setInlineError("ai-advisory-err", "Config AI inválida: " + err.message);
      } finally {
        if (keyInp) keyInp.value = "";
      }
    });

    // Mode 3 CSV offline controls
    on("btn-csv-upload", "click", async () => {
      const inp = byId("csv-file");
      const reportBox = byId("csv-report");
      if (!inp || !inp.files || !inp.files.length) {
        if (reportBox) reportBox.textContent = "Selecione um arquivo .csv primeiro.";
        return;
      }
      const fd = new FormData();
      fd.append("file", inp.files[0]);
      try {
        const resp = await fetch("/api/csv/upload", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.detail || ("HTTP " + resp.status));
        if (reportBox) {
          reportBox.textContent = "Arquivo: " + data.filename + " (" + data.rows_processed + " linhas, " + data.tuned_cells + "/256 células)\n\n" + data.report;
        }
        await refreshStatus();
      } catch (err) {
        if (reportBox) reportBox.textContent = "Erro CSV: " + err.message;
      }
    });

    on("btn-colab-csv", "click", async () => {
      const reportBox = byId("csv-report");
      if (reportBox) reportBox.textContent = "Enviando amostra para GPU Worker no Colab (Zero Trust Tailscale)...";
      try {
        const res = await api("/api/csv/colab-analyze", "POST", {});
        if (reportBox) {
          reportBox.textContent = "[" + res.model + " | " + res.elapsed_sec + "s | " + res.tokens_per_sec + " tok/s]\n\n" + res.analysis;
        }
      } catch (err) {
        if (reportBox) reportBox.textContent = "Colab offline/indisponível: " + err.message;
      }
    });
  }

  function init() {
    initThemeSwitcher();
    initWorkspaceDragAndResize();
    bindControls();
    if (storageGet(STORAGE_DRAWER, "closed") === "open") {
      openAiDrawer(true);
    }
    loadPorts().then(loadAiConfig).then(() => refreshStatus().catch(() => {})).then(connectWs).catch(() => {});
  }

  window.M52Cockpit.layout = {
    setTheme: (id) => setTheme(id, true),
    getTheme: () => currentTheme,
    resetLayout: resetLayout,
    setCompact: setCompact,
    focusCell: focusCell,
    openAiDrawer: openAiDrawer,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
