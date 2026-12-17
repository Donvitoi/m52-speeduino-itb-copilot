/* ==========================================================================
 * M52B28 ITB Speeduino Co-Pilot — 60fps Telemetry & Motion Engine
 * File: copilot/static/telemetry_motion.js
 *
 * 100% offline, zero external CDNs, zero DOM layout thrash inside rAF,
 * XSS-safe (Canvas 2D only), classic IIFE compatible with `node --check`.
 *
 * Contract:
 *   Namespace : window.M52Cockpit.motion
 *               { updateState, setTheme, resize, getStats, destroy }
 *   Canvases  : #motion-tach-canvas, #motion-gauges-canvas,
 *               #motion-target-bar-canvas, #motion-progress-ring-canvas
 *   Wrappers  : #motion-tach-wrap, #motion-gauges-wrap, #motion-target-wrap
 *   Events    : cockpit:telemetry, cockpit:theme-change,
 *               cockpit:layout-change, cockpit:mission-event,
 *               cockpit:cell-focus
 * ========================================================================== */
(function () {
  "use strict";

  var VALID_THEMES = { gt: true, forza: true, f1: true, nfs: true };

  var MAX_RPM = 7500;
  var SHIFT_GREEN_RPM = 5800;
  var SHIFT_ORANGE_RPM = 6300;
  var DEFAULT_SOFT_LIMIT = 6650;
  var DEFAULT_HARD_LIMIT = 6800;
  var DEFAULT_REV_HYST = 120;

  var AFR_MIN = 10.0;
  var AFR_MAX = 18.0;
  var LOAD_MIN = 0.0;
  var LOAD_MAX = 105.0;
  var TPS_MIN = 0.0;
  var TPS_MAX = 100.0;

  var TWO_PI = Math.PI * 2;
  var DEG = Math.PI / 180;

  /* ------------------------------------------------------------------------
   * Numeric & Color Helpers
   * ------------------------------------------------------------------------ */
  function safeNum(v, fallback) {
    return typeof v === "number" && Number.isFinite(v) ? v : fallback;
  }

  function clamp(v, lo, hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
  }

  function expAlpha(k, dt) {
    return 1 - Math.exp(-k * dt);
  }

  function hexToRgba(hex, alpha) {
    if (typeof hex !== "string") return "rgba(0,240,255," + alpha + ")";
    var h = hex.trim();
    if (h.charAt(0) === "#") h = h.slice(1);
    if (h.length === 3) {
      h = h.charAt(0) + h.charAt(0) + h.charAt(1) + h.charAt(1) + h.charAt(2) + h.charAt(2);
    }
    if (h.length !== 6) return "rgba(0,240,255," + alpha + ")";
    var n = parseInt(h, 16);
    if (!Number.isFinite(n)) return "rgba(0,240,255," + alpha + ")";
    var r = (n >> 16) & 255;
    var g = (n >> 8) & 255;
    var b = n & 255;
    return "rgba(" + r + "," + g + "," + b + "," + clamp(alpha, 0, 1).toFixed(3) + ")";
  }

  function drawRoundedRect(ctx, x, y, w, h, r) {
    var rad = Math.min(r, w * 0.5, h * 0.5);
    if (rad < 0) rad = 0;
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.lineTo(x + w - rad, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
    ctx.lineTo(x + w, y + h - rad);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
    ctx.lineTo(x + rad, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
    ctx.lineTo(x, y + rad);
    ctx.quadraticCurveTo(x, y, x + rad, y);
    ctx.closePath();
  }

  function drawChamferRect(ctx, x, y, w, h, cut) {
    var c = Math.min(cut, w * 0.25, h * 0.4);
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(x + w, y);
    ctx.lineTo(x + w, y + h - c);
    ctx.lineTo(x + w - c, y + h);
    ctx.lineTo(x, y + h);
    ctx.closePath();
  }

  /* ------------------------------------------------------------------------
   * Theme Fallback Palettes (overridden by live CSS custom properties)
   * ------------------------------------------------------------------------ */
  var DEFAULT_PALETTES = {
    gt: {
      bg: "#0A0B0E",
      surface: "#11141B",
      surface2: "#161C26",
      border: "#253144",
      text: "#F2F6FC",
      textMuted: "#8FA3BE",
      accentCyan: "#00F0FF",
      accentOrange: "#FF6B00",
      accentPrimary: "#00F0FF",
      accentSecondary: "#FF6B00",
      ok: "#00E676",
      warn: "#FF6B00",
      crit: "#FF1744",
      tachTrack: "#1B2332",
      tachFill: "#00F0FF",
      tachMid: "#7DD3FC",
      tachSoft: "#FF6B00",
      tachHard: "#FF1744",
      tachNeedle: "#FFFFFF",
      tachTicks: "#7C90AB",
      zoneGreen: "#00E676",
      ringTrack: "#1D2635",
      fontUi: '"Eurostile","DIN Alternate","Bahnschrift","SF Pro Display","Segoe UI",system-ui,sans-serif',
      fontMono: '"JetBrains Mono","SF Mono","Cascadia Mono","Consolas",ui-monospace,monospace',
      fontDisplay: '"DIN Condensed","Bahnschrift SemiCondensed","Arial Narrow",system-ui,sans-serif'
    },
    forza: {
      bg: "#0A0B0E",
      surface: "#13161D",
      surface2: "#1A1E28",
      border: "#2D3545",
      text: "#F2F6FC",
      textMuted: "#94A3B8",
      accentCyan: "#00F0FF",
      accentOrange: "#FF6B00",
      accentPrimary: "#00F0FF",
      accentSecondary: "#FF6B00",
      ok: "#10B981",
      warn: "#FF6B00",
      crit: "#FF2442",
      tachTrack: "#202633",
      tachFill: "#F8FAFC",
      tachMid: "#00F0FF",
      tachSoft: "#FF6B00",
      tachHard: "#FF2442",
      tachNeedle: "#FF6B00",
      tachTicks: "#94A3B8",
      zoneGreen: "#10B981",
      ringTrack: "#222938",
      fontUi: '"Eurostile","DIN Alternate","Bahnschrift","SF Pro Display","Segoe UI",system-ui,sans-serif',
      fontMono: '"JetBrains Mono","SF Mono","Cascadia Mono","Consolas",ui-monospace,monospace',
      fontDisplay: '"DIN Condensed","Bahnschrift SemiCondensed","Arial Narrow",system-ui,sans-serif'
    },
    f1: {
      bg: "#0A0B0E",
      surface: "#0F1117",
      surface2: "#151922",
      border: "#262E3D",
      text: "#F2F6FC",
      textMuted: "#8FA3BE",
      accentCyan: "#00F0FF",
      accentOrange: "#FF6B00",
      accentPrimary: "#00F0FF",
      accentSecondary: "#FF6B00",
      ok: "#00FF66",
      warn: "#FFD600",
      crit: "#FF1E38",
      tachTrack: "#1A1F2B",
      tachFill: "#00FF66",
      tachMid: "#00F0FF",
      tachSoft: "#FF6B00",
      tachHard: "#FF1E38",
      tachNeedle: "#00F0FF",
      tachTicks: "#64748B",
      zoneGreen: "#00FF66",
      ringTrack: "#1B2230",
      fontUi: '"Eurostile","DIN Alternate","Bahnschrift","SF Pro Display","Segoe UI",system-ui,sans-serif',
      fontMono: '"JetBrains Mono","SF Mono","Cascadia Mono","Consolas",ui-monospace,monospace',
      fontDisplay: '"DIN Condensed","Bahnschrift SemiCondensed","Arial Narrow",system-ui,sans-serif'
    },
    nfs: {
      bg: "#0A0B0E",
      surface: "#10141F",
      surface2: "#151C2C",
      border: "#23334D",
      text: "#F2F6FC",
      textMuted: "#8FA3BE",
      accentCyan: "#00F0FF",
      accentOrange: "#FF6B00",
      accentPrimary: "#00F0FF",
      accentSecondary: "#FF6B00",
      ok: "#00F5A0",
      warn: "#FF6B00",
      crit: "#FF2E54",
      tachTrack: "#161F30",
      tachFill: "#00F0FF",
      tachMid: "#FF6B00",
      tachSoft: "#FF6B00",
      tachHard: "#FF2E54",
      tachNeedle: "#FF6B00",
      tachTicks: "#5F799C",
      zoneGreen: "#00F5A0",
      ringTrack: "#172133",
      fontUi: '"Eurostile","DIN Alternate","Bahnschrift","SF Pro Display","Segoe UI",system-ui,sans-serif',
      fontMono: '"JetBrains Mono","SF Mono","Cascadia Mono","Consolas",ui-monospace,monospace',
      fontDisplay: '"DIN Condensed","Bahnschrift SemiCondensed","Arial Narrow",system-ui,sans-serif'
    }
  };

  /* ------------------------------------------------------------------------
   * Engine Internal State
   * ------------------------------------------------------------------------ */
  var currentTheme = "gt";
  var themeColors = {};

  var surfaces = {
    tach: {
      id: "motion-tach-canvas",
      wrapId: "motion-tach-wrap",
      canvas: null,
      wrap: null,
      ctx: null,
      baseW: 460,
      baseH: 280,
      minW: 260,
      minH: 220,
      maxH: 320,
      w: 460,
      h: 280,
      dpr: 1,
      square: false
    },
    gauges: {
      id: "motion-gauges-canvas",
      wrapId: "motion-gauges-wrap",
      canvas: null,
      wrap: null,
      ctx: null,
      baseW: 540,
      baseH: 156,
      minW: 260,
      minH: 136,
      maxH: 196,
      w: 540,
      h: 156,
      dpr: 1,
      square: false
    },
    targetBar: {
      id: "motion-target-bar-canvas",
      wrapId: "motion-target-wrap",
      canvas: null,
      wrap: null,
      ctx: null,
      baseW: 540,
      baseH: 108,
      minW: 240,
      minH: 96,
      maxH: 128,
      w: 540,
      h: 108,
      dpr: 1,
      square: false
    },
    progressRing: {
      id: "motion-progress-ring-canvas",
      wrapId: "motion-target-wrap",
      canvas: null,
      wrap: null,
      ctx: null,
      baseW: 164,
      baseH: 164,
      minW: 120,
      minH: 120,
      maxH: 164,
      w: 164,
      h: 164,
      dpr: 1,
      square: true
    }
  };

  var targetData = {
    connected: false,
    autotunerEnabled: true,
    readyForAdvance: false,
    hasSample: false,
    hasSync: false,
    rpm: 0,
    afr: 14.7,
    afrTarget: 14.7,
    mapKpa: 0,
    baroKpa: 100.0,
    itbLoad: 0,
    tps: 0,
    clt: 0,
    advanceDeg: 0,
    dfcoActive: false,
    knockActive: false,
    freeRam: 500,

    softLimit: DEFAULT_SOFT_LIMIT,
    hardLimit: DEFAULT_HARD_LIMIT,
    revHyst: DEFAULT_REV_HYST,

    alerts: {
      overheat: false,
      overheatCritical: false,
      leanDanger: false,
      softLimit: false,
      hardLimit: false,
      cutoffSuppressed: false,
      lowRam: false
    },

    sectorId: 0,
    targetGear: "N (KOEO)",
    rpmMin: 0,
    rpmMax: 1200,
    rpmTarget: 600,
    tpsMin: 0,
    tpsMax: 2,
    tpsTarget: 1,
    loadMin: 0,
    loadMax: 105,
    loadTarget: 50,
    holdSec: 5,
    holdProgSec: 0,
    progressPct: 0,
    inTargetZone: false,
    syncScore: 0,
    combo: 1.0,
    streakSec: 0,
    persistenceStatus: "tracking"
  };

  var smoothed = {
    rpm: 0,
    rpmVel: 0,
    afr: 14.7,
    afrTarget: 14.7,
    mapKpa: 0,
    itbLoad: 0,
    tps: 0,
    progressPct: 0,
    syncScore: 0,
    zoneGlow: 0,
    rpmTrail: 0
  };

  var eventFx = {
    sectorFlash: 0,
    zoneEnterFlash: 0,
    zoneExitFlash: 0,
    ramFlash: 0,
    disconnectFlash: 0,
    cellFocusFlash: 0,
    lastFocusedCell: null
  };

  var rafId = 0;
  var lastTs = 0;
  var animTime = 0;
  var paused = false;
  var initialized = false;
  var destroyed = false;
  var resizeObserver = null;
  var resizeQueued = false;
  var pendingWrapWidths = null;
  var resizeTimerId = 0;

  var stats = {
    frameCount: 0,
    packetCount: 0,
    fps: 0,
    fpsAccumFrames: 0,
    fpsAccumSec: 0,
    lastPacketAt: 0
  };

  /* ------------------------------------------------------------------------
   * Palette Cache (ONLY called on init & cockpit:theme-change, NEVER in rAF)
   * ------------------------------------------------------------------------ */
  function readCssVar(cs, name, fallback) {
    if (!cs) return fallback;
    var val = cs.getPropertyValue(name);
    if (!val) return fallback;
    var trimmed = val.trim();
    return trimmed.length > 0 ? trimmed : fallback;
  }

  function refreshThemeColors(themeId) {
    var key = VALID_THEMES[themeId] ? themeId : "gt";
    currentTheme = key;
    var base = DEFAULT_PALETTES[key];
    var cs = null;
    try {
      if (typeof window !== "undefined" && window.getComputedStyle && document.documentElement) {
        cs = window.getComputedStyle(document.documentElement);
      }
    } catch (_e) {
      cs = null;
    }

    themeColors = {
      bg: readCssVar(cs, "--ck-bg", base.bg),
      surface: readCssVar(cs, "--ck-surface", base.surface),
      surface2: readCssVar(cs, "--ck-surface-2", base.surface2),
      border: readCssVar(cs, "--ck-border", base.border),
      text: readCssVar(cs, "--ck-text", base.text),
      textMuted: readCssVar(cs, "--ck-text-muted", base.textMuted),
      accentCyan: readCssVar(cs, "--ck-accent-cyan", base.accentCyan),
      accentOrange: readCssVar(cs, "--ck-accent-orange", base.accentOrange),
      accentPrimary: readCssVar(cs, "--ck-accent-primary", base.accentPrimary),
      accentSecondary: readCssVar(cs, "--ck-accent-secondary", base.accentSecondary),
      ok: readCssVar(cs, "--ck-ok", base.ok),
      warn: readCssVar(cs, "--ck-warn", base.warn),
      crit: readCssVar(cs, "--ck-crit", base.crit),
      tachTrack: readCssVar(cs, "--ck-tach-track", base.tachTrack),
      tachFill: readCssVar(cs, "--ck-tach-fill", base.tachFill),
      tachMid: readCssVar(cs, "--ck-tach-mid", base.tachMid),
      tachSoft: readCssVar(cs, "--ck-tach-soft", base.tachSoft),
      tachHard: readCssVar(cs, "--ck-tach-hard", base.tachHard),
      tachNeedle: readCssVar(cs, "--ck-tach-needle", base.tachNeedle),
      tachTicks: readCssVar(cs, "--ck-tach-ticks", base.tachTicks),
      zoneGreen: readCssVar(cs, "--ck-zone-green", base.zoneGreen),
      ringTrack: readCssVar(cs, "--ck-ring-track", base.ringTrack),
      fontUi: readCssVar(cs, "--ck-font-ui", base.fontUi),
      fontMono: readCssVar(cs, "--ck-font-mono", base.fontMono),
      fontDisplay: readCssVar(cs, "--ck-font-display", base.fontDisplay)
    };
  }

  /* ------------------------------------------------------------------------
   * HiDPI Surface Sizing (ONLY called on ResizeObserver / resize, NEVER rAF)
   * ------------------------------------------------------------------------ */
  function resizeSurface(surf, contentW) {
    if (!surf.canvas) return false;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var availW = safeNum(contentW, 0);
    if (availW <= 0 && surf.wrap) {
      availW = Math.max(0, (surf.wrap.clientWidth || 0) - 16);
    }
    if (availW <= 0) {
      availW = surf.baseW;
    }

    var cssW;
    var cssH;
    if (surf.square) {
      var side = Math.min(surf.baseW, Math.max(surf.minW, Math.floor(availW)));
      cssW = side;
      cssH = side;
    } else {
      cssW = Math.max(surf.minW, Math.floor(availW));
      var aspect = surf.baseH / surf.baseW;
      cssH = Math.round(clamp(cssW * aspect, surf.minH, surf.maxH));
    }

    var bufW = Math.max(1, Math.round(cssW * dpr));
    var bufH = Math.max(1, Math.round(cssH * dpr));
    var changed = false;

    if (Math.abs(surf.canvas.width - bufW) > 1 || Math.abs(surf.canvas.height - bufH) > 1 || surf.dpr !== dpr) {
      surf.canvas.width = bufW;
      surf.canvas.height = bufH;
      changed = true;
    }
    surf.w = cssW;
    surf.h = cssH;
    surf.dpr = dpr;
    return changed;
  }

  function resizeAll(wrapWidthMap) {
    var keys = ["tach", "gauges", "targetBar", "progressRing"];
    var anyChanged = false;
    for (var i = 0; i < keys.length; i++) {
      var s = surfaces[keys[i]];
      if (wrapWidthMap) {
        if (!Object.prototype.hasOwnProperty.call(wrapWidthMap, s.wrapId)) {
          continue;
        }
        if (resizeSurface(s, wrapWidthMap[s.wrapId])) anyChanged = true;
      } else {
        if (resizeSurface(s, 0)) anyChanged = true;
      }
    }
    if (anyChanged && initialized && !destroyed) {
      renderAll();
    }
  }

  function flushPendingResize() {
    resizeTimerId = 0;
    if (destroyed || !pendingWrapWidths) return;
    var map = pendingWrapWidths;
    pendingWrapWidths = null;
    resizeAll(map);
  }

  function setupResizeObserver() {
    if (typeof ResizeObserver === "function") {
      resizeObserver = new ResizeObserver(function (entries) {
        if (!pendingWrapWidths) pendingWrapWidths = {};
        var hasValid = false;
        for (var i = 0; i < entries.length; i++) {
          var ent = entries[i];
          if (ent && ent.target && ent.target.id && ent.contentRect && ent.contentRect.width > 0) {
            pendingWrapWidths[ent.target.id] = ent.contentRect.width;
            hasValid = true;
          }
        }
        if (hasValid && !resizeTimerId) {
          resizeTimerId = setTimeout(flushPendingResize, 0);
        }
      });
      var observed = {};
      var keys = ["tach", "gauges", "targetBar", "progressRing"];
      for (var i = 0; i < keys.length; i++) {
        var wEl = surfaces[keys[i]].wrap;
        if (wEl && !observed[wEl.id]) {
          observed[wEl.id] = true;
          resizeObserver.observe(wEl);
        }
      }
    }
  }

  function onWindowResize() {
    if (resizeQueued) return;
    resizeQueued = true;
    setTimeout(function () {
      resizeQueued = false;
      if (!destroyed) resizeAll(null);
    }, 60);
  }

  /* ------------------------------------------------------------------------
   * State Ingestion from /api/status or /ws/telemetry
   * ------------------------------------------------------------------------ */
  function updateState(st) {
    if (!st || typeof st !== "object") return;
    stats.packetCount += 1;
    stats.lastPacketAt = typeof performance !== "undefined" ? performance.now() : Date.now();

    targetData.connected = Boolean(st.connected);
    targetData.autotunerEnabled = typeof st.autotuner_enabled === "boolean" ? st.autotuner_enabled : true;

    var lim = st.limits;
    if (lim && typeof lim === "object") {
      targetData.softLimit = clamp(safeNum(lim.soft_limit_rpm, DEFAULT_SOFT_LIMIT), 4000, MAX_RPM);
      targetData.hardLimit = clamp(safeNum(lim.hard_limit_rpm, DEFAULT_HARD_LIMIT), targetData.softLimit + 50, MAX_RPM);
      targetData.revHyst = clamp(safeNum(lim.rev_hysteresis_rpm, DEFAULT_REV_HYST), 20, 500);
    }

    var al = st.alerts;
    if (al && typeof al === "object") {
      targetData.alerts.overheat = Boolean(al.overheat);
      targetData.alerts.overheatCritical = Boolean(al.overheat_critical);
      targetData.alerts.leanDanger = Boolean(al.lean_danger);
      targetData.alerts.softLimit = Boolean(al.soft_limit);
      targetData.alerts.hardLimit = Boolean(al.hard_limit);
      targetData.alerts.cutoffSuppressed = Boolean(al.cutoff_suppressed);
      targetData.alerts.lowRam = Boolean(al.low_ram);
    }

    var lat = st.latest;
    if (lat && typeof lat === "object") {
      targetData.hasSample = true;
      targetData.hasSync = Boolean(lat.has_sync);
      targetData.rpm = clamp(safeNum(lat.rpm, 0), 0, MAX_RPM + 300);
      targetData.afr = clamp(safeNum(lat.afr, 14.7), 8.0, 22.0);
      targetData.afrTarget = clamp(safeNum(lat.afr_target, 14.7), 10.0, 18.0);
      targetData.mapKpa = clamp(safeNum(lat.map_kpa, 0), 0, 140);
      targetData.baroKpa = clamp(safeNum(lat.baro_kpa, 100.0), 75.0, 110.0);

      var rawItb = safeNum(lat.m52_itb_load, NaN);
      var rawLoad = safeNum(lat.load, NaN);
      if (Number.isFinite(rawItb) && (rawItb > 0 || !Number.isFinite(rawLoad) || rawLoad <= 0)) {
        targetData.itbLoad = clamp(rawItb, 0, LOAD_MAX);
      } else if (Number.isFinite(rawLoad)) {
        targetData.itbLoad = clamp(rawLoad, 0, LOAD_MAX);
      } else {
        targetData.itbLoad = clamp(targetData.mapKpa, 0, LOAD_MAX);
      }

      targetData.tps = clamp(safeNum(lat.tps, 0), 0, 100);
      targetData.clt = safeNum(lat.clt, 0);
      targetData.advanceDeg = safeNum(lat.advance_deg, 0);
      targetData.dfcoActive = Boolean(lat.dfco_active);
      targetData.knockActive = Boolean(lat.knock_active);
      targetData.freeRam = safeNum(lat.free_ram_bytes, 500);
    } else {
      targetData.hasSample = false;
      targetData.hasSync = false;
      targetData.rpm = 0;
      targetData.tps = 0;
      targetData.mapKpa = 0;
      targetData.itbLoad = 0;
      targetData.dfcoActive = false;
      targetData.knockActive = false;
    }

    var mis = st.missions;
    if (mis && typeof mis === "object") {
      targetData.sectorId = clamp(Math.floor(safeNum(mis.current_sector, 0)), 0, 7);
      targetData.readyForAdvance = Boolean(mis.ready_for_advance);

      var tz = mis.target_zone;
      if (tz && typeof tz === "object") {
        targetData.rpmMin = clamp(safeNum(tz.rpm_min, 0), 0, MAX_RPM);
        targetData.rpmMax = clamp(safeNum(tz.rpm_max, 1200), targetData.rpmMin, MAX_RPM);
        targetData.rpmTarget = clamp(safeNum(tz.target_rpm, 0.5 * (targetData.rpmMin + targetData.rpmMax)), 0, MAX_RPM);

        targetData.tpsMin = clamp(safeNum(tz.tps_min, 0), 0, 100);
        targetData.tpsMax = clamp(safeNum(tz.tps_max, 2), targetData.tpsMin, 100);
        targetData.tpsTarget = clamp(safeNum(tz.target_tps, 0.5 * (targetData.tpsMin + targetData.tpsMax)), 0, 100);

        targetData.loadMin = clamp(safeNum(tz.load_min, 0), 0, LOAD_MAX);
        targetData.loadMax = clamp(safeNum(tz.load_max, 105), targetData.loadMin, LOAD_MAX);
        targetData.loadTarget = clamp(safeNum(tz.target_load, 0.5 * (targetData.loadMin + targetData.loadMax)), 0, LOAD_MAX);

        targetData.targetGear = typeof tz.target_gear === "string" && tz.target_gear.length > 0 ? tz.target_gear : "N";
        targetData.holdSec = Math.max(0, safeNum(tz.hold_seconds, 0));
        targetData.holdProgSec = Math.max(0, safeNum(tz.hold_progress_sec, 0));
      }

      if (targetData.sectorId === 7) {
        targetData.progressPct = 100;
      } else if (targetData.holdSec > 0) {
        targetData.progressPct = clamp((targetData.holdProgSec / targetData.holdSec) * 100, 0, 100);
      } else {
        targetData.progressPct = clamp(safeNum(mis.progress_pct, 0), 0, 100);
      }

      var ac = mis.active_cell;
      targetData.inTargetZone = Boolean(ac && ac.in_target_zone);

      var gam = mis.gamification;
      var sc = gam && Number.isFinite(gam.sync_score) ? gam.sync_score : mis.sync_score;
      var cm = gam && Number.isFinite(gam.combo_multiplier) ? gam.combo_multiplier : mis.combo_multiplier;
      var sk = gam && Number.isFinite(gam.streak_sec) ? gam.streak_sec : mis.streak_sec;
      targetData.syncScore = clamp(safeNum(sc, 0), 0, 100);
      targetData.combo = clamp(safeNum(cm, 1.0), 1.0, 5.0);
      targetData.streakSec = Math.max(0, safeNum(sk, 0));

      var pers = mis.persistence;
      if (pers && typeof pers.status === "string") {
        targetData.persistenceStatus = pers.status;
      } else {
        targetData.persistenceStatus = "tracking";
      }
    }
  }

  /* ------------------------------------------------------------------------
   * Canvas 1: 60fps Circular Tachometer + Shift-Lights (6650 / 6800 RPM)
   * ------------------------------------------------------------------------ */
  function drawTachometer(ctx, w, h, t) {
    var c = themeColors;
    var theme = currentTheme;
    var rpm = clamp(smoothed.rpm, 0, MAX_RPM);
    var softLimit = targetData.softLimit;
    var hardLimit = targetData.hardLimit;
    var hystRpm = clamp(softLimit - targetData.revHyst, 4000, softLimit);

    var isSoft = rpm >= softLimit || targetData.alerts.softLimit;
    var isHard = rpm >= hardLimit || targetData.alerts.hardLimit;
    var strobeOn = Math.sin(t * 68) > 0;

    ctx.clearRect(0, 0, w, h);

    /* Subtle cockpit backdrop glow */
    var bgGrad = ctx.createRadialGradient(w * 0.5, h * 0.62, 10, w * 0.5, h * 0.58, Math.max(w, h) * 0.65);
    bgGrad.addColorStop(0, isHard && strobeOn ? hexToRgba(c.tachHard, 0.22) : hexToRgba(c.surface2, 0.55));
    bgGrad.addColorStop(1, c.bg);
    ctx.fillStyle = bgGrad;
    ctx.fillRect(0, 0, w, h);

    /* 1. Top Shift-Light Bar */
    var shiftY = 12;
    var shiftH = theme === "f1" ? 13 : 10;
    var ledCount = theme === "f1" ? 15 : 12;
    var barPadX = Math.max(18, w * 0.08);
    var barW = w - barPadX * 2;
    var gap = theme === "f1" ? 4 : 5;
    var ledW = (barW - gap * (ledCount - 1)) / ledCount;

    for (var li = 0; li < ledCount; li++) {
      var frac = li / (ledCount - 1);
      var threshRpm = SHIFT_GREEN_RPM + frac * (hardLimit - SHIFT_GREEN_RPM);
      var lit = isHard ? strobeOn : (rpm >= threshRpm && targetData.hasSample);

      var ledColor;
      if (theme === "f1") {
        if (li < 5) ledColor = c.ok;
        else if (li < 10) ledColor = c.tachSoft;
        else ledColor = isHard ? c.tachHard : c.accentCyan;
      } else {
        if (threshRpm < SHIFT_ORANGE_RPM) ledColor = c.zoneGreen;
        else if (threshRpm < softLimit) ledColor = c.tachSoft;
        else ledColor = c.tachHard;
      }

      var lx = barPadX + li * (ledW + gap);
      ctx.save();
      if (lit) {
        ctx.shadowColor = ledColor;
        ctx.shadowBlur = isHard ? 14 : 9;
        ctx.fillStyle = ledColor;
      } else {
        ctx.fillStyle = hexToRgba(c.tachTrack, 0.95);
      }

      if (theme === "f1") {
        ctx.beginPath();
        ctx.arc(lx + ledW * 0.5, shiftY + shiftH * 0.5, Math.min(ledW, shiftH) * 0.46, 0, TWO_PI);
        ctx.fill();
      } else if (theme === "nfs") {
        ctx.beginPath();
        ctx.moveTo(lx + 3, shiftY);
        ctx.lineTo(lx + ledW + 2, shiftY);
        ctx.lineTo(lx + ledW - 2, shiftY + shiftH);
        ctx.lineTo(lx - 1, shiftY + shiftH);
        ctx.closePath();
        ctx.fill();
      } else {
        drawRoundedRect(ctx, lx, shiftY, ledW, shiftH, theme === "forza" ? 2 : 4);
        ctx.fill();
      }

      if (!lit) {
        ctx.strokeStyle = hexToRgba(c.border, 0.7);
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      ctx.restore();
    }

    /* 2. Circular Tachometer Geometry */
    var topSpace = shiftY + shiftH + 14;
    var availH = h - topSpace - 10;
    var radius = Math.min(w * 0.37, availH * 0.62);
    if (radius < 68) radius = 68;
    var cx = w * 0.5;
    var cy = topSpace + radius * 0.94 + Math.max(0, (availH - radius * 1.56) * 0.42);

    var startAng = 145 * DEG;
    var endAng = 395 * DEG; /* 250 deg sweep */
    var sweep = endAng - startAng;

    function rpmToAng(rVal) {
      return startAng + (clamp(rVal, 0, MAX_RPM) / MAX_RPM) * sweep;
    }

    var arcWidth = theme === "forza" ? Math.max(15, radius * 0.175) :
                   theme === "f1" ? Math.max(10, radius * 0.115) :
                   theme === "nfs" ? Math.max(14, radius * 0.155) :
                   Math.max(12, radius * 0.135);

    /* Subtle machined outer dial bezel ring */
    ctx.save();
    ctx.strokeStyle = hexToRgba(c.border, 0.72);
    ctx.lineWidth = 1.25;
    ctx.beginPath();
    ctx.arc(cx, cy, radius + arcWidth * 0.76, startAng - 6 * DEG, endAng + 6 * DEG);
    ctx.stroke();
    ctx.restore();

    /* F1 subtle concentric calibration rings */
    if (theme === "f1") {
      ctx.save();
      ctx.strokeStyle = hexToRgba(c.border, 0.55);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(cx, cy, radius + arcWidth * 0.66, startAng, endAng);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(cx, cy, radius - arcWidth * 0.72, startAng, endAng);
      ctx.stroke();
      ctx.restore();
    }

    /* Target RPM Mission Window Band (clean outer rim — never collides with inner ticks) */
    if (targetData.rpmMax > targetData.rpmMin) {
      var tzStart = rpmToAng(targetData.rpmMin);
      var tzEnd = rpmToAng(targetData.rpmMax);
      ctx.save();
      ctx.strokeStyle = hexToRgba(c.zoneGreen, targetData.inTargetZone ? 0.78 : 0.34);
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.arc(cx, cy, radius + arcWidth * 0.5 + 4, tzStart, tzEnd);
      ctx.stroke();
      ctx.restore();
    }

    /* Base Track + Active Fill (distinct rendering per theme) */
    var rpmAng = rpmToAng(rpm);
    var softAng = rpmToAng(softLimit);
    var hardAng = rpmToAng(hardLimit);
    var hystAng = rpmToAng(hystRpm);
    var attnAng = rpmToAng(SHIFT_GREEN_RPM);

    if (theme === "forza") {
      /* Forza Motorsport: 30 discrete chunky segments (250 RPM each) */
      var segCount = 30;
      var segStep = sweep / segCount;
      var segGap = 1.6 * DEG;
      for (var si = 0; si < segCount; si++) {
        var sRpm = ((si + 1) / segCount) * MAX_RPM;
        var a0 = startAng + si * segStep + segGap * 0.5;
        var a1 = startAng + (si + 1) * segStep - segGap * 0.5;
        var active = rpm >= (si / segCount) * MAX_RPM && rpm > 40;

        var segCol;
        if (sRpm >= hardLimit) segCol = c.tachHard;
        else if (sRpm >= softLimit) segCol = c.tachSoft;
        else if (sRpm >= SHIFT_GREEN_RPM) segCol = c.tachMid;
        else segCol = c.tachFill;

        ctx.beginPath();
        ctx.arc(cx, cy, radius, a0, a1);
        ctx.lineWidth = arcWidth;
        ctx.lineCap = "butt";
        ctx.strokeStyle = active ? segCol : hexToRgba(sRpm >= softLimit ? segCol : c.tachTrack, sRpm >= softLimit ? 0.25 : 0.9);
        ctx.stroke();
      }
    } else {
      /* Continuous track for GT / F1 / NFS */
      ctx.beginPath();
      ctx.arc(cx, cy, radius, startAng, endAng);
      ctx.lineWidth = arcWidth;
      ctx.lineCap = "butt";
      ctx.strokeStyle = c.tachTrack;
      ctx.stroke();

      /* Soft-limit (6650..6800) & Hard-cut (6800..7500) zone bands on track */
      ctx.beginPath();
      ctx.arc(cx, cy, radius, softAng, hardAng);
      ctx.lineWidth = arcWidth;
      ctx.strokeStyle = hexToRgba(c.tachSoft, isSoft ? 0.55 : 0.28);
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(cx, cy, radius, hardAng, endAng);
      ctx.lineWidth = arcWidth;
      ctx.strokeStyle = hexToRgba(c.tachHard, isHard && strobeOn ? 0.85 : 0.35);
      ctx.stroke();

      /* Active swept fill */
      if (rpm > 20) {
        var fillEnd = Math.min(rpmAng, endAng);
        var activeCol = isHard ? c.tachHard : (isSoft ? c.tachSoft : (rpm >= SHIFT_GREEN_RPM ? c.tachMid : c.tachFill));

        /* NFS velocity-reactive luminous trail */
        if (theme === "nfs") {
          var trailAng = rpmToAng(clamp(smoothed.rpmTrail, 0, MAX_RPM));
          if (Math.abs(trailAng - fillEnd) > 0.01) {
            ctx.save();
            ctx.beginPath();
            ctx.arc(cx, cy, radius, Math.min(trailAng, fillEnd), Math.max(trailAng, fillEnd));
            ctx.lineWidth = arcWidth + 4;
            ctx.strokeStyle = hexToRgba(c.accentOrange, 0.34);
            ctx.shadowColor = c.accentOrange;
            ctx.shadowBlur = 14;
            ctx.stroke();
            ctx.restore();
          }
        }

        ctx.save();
        if (theme === "nfs" || isSoft || isHard) {
          ctx.shadowColor = activeCol;
          ctx.shadowBlur = isHard ? 16 : 10;
        }
        /* Split color fill so lower band stays cyan/green and upper transitions cleanly */
        var lowerEnd = Math.min(fillEnd, attnAng);
        if (lowerEnd > startAng) {
          ctx.beginPath();
          ctx.arc(cx, cy, radius, startAng, lowerEnd);
          ctx.lineWidth = arcWidth;
          ctx.strokeStyle = c.tachFill;
          ctx.stroke();
        }
        if (fillEnd > attnAng) {
          var midEnd = Math.min(fillEnd, softAng);
          ctx.beginPath();
          ctx.arc(cx, cy, radius, attnAng, midEnd);
          ctx.lineWidth = arcWidth;
          ctx.strokeStyle = c.tachMid;
          ctx.stroke();
        }
        if (fillEnd > softAng) {
          var sEnd = Math.min(fillEnd, hardAng);
          ctx.beginPath();
          ctx.arc(cx, cy, radius, softAng, sEnd);
          ctx.lineWidth = arcWidth;
          ctx.strokeStyle = c.tachSoft;
          ctx.stroke();
        }
        if (fillEnd > hardAng) {
          ctx.beginPath();
          ctx.arc(cx, cy, radius, hardAng, fillEnd);
          ctx.lineWidth = arcWidth;
          ctx.strokeStyle = c.tachHard;
          ctx.stroke();
        }
        ctx.restore();
      }
    }

    /* 3. Scale Ticks (every 250 RPM, major every 1000 RPM) + Labels */
    var outerR = radius + arcWidth * 0.5;
    var innerR = radius - arcWidth * 0.5;
    var labelR = radius - arcWidth * 0.5 - (radius < 82 ? 12 : 16);

    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = "600 " + (radius < 82 ? 9 : 11) + "px " + c.fontMono;

    for (var rTick = 0; rTick <= MAX_RPM; rTick += 250) {
      var a = rpmToAng(rTick);
      var isMajor = (rTick % 1000) === 0;
      var isHalf = (rTick % 500) === 0 && !isMajor;
      var tickLen = isMajor ? 9 : (isHalf ? 5 : 3);

      var cosA = Math.cos(a);
      var sinA = Math.sin(a);

      ctx.beginPath();
      ctx.moveTo(cx + cosA * (innerR - 1), cy + sinA * (innerR - 1));
      ctx.lineTo(cx + cosA * (innerR - 1 - tickLen), cy + sinA * (innerR - 1 - tickLen));
      ctx.lineWidth = isMajor ? 2 : 1;
      if (rTick >= hardLimit) ctx.strokeStyle = c.tachHard;
      else if (rTick >= softLimit) ctx.strokeStyle = c.tachSoft;
      else ctx.strokeStyle = isMajor ? c.text : c.tachTicks;
      ctx.stroke();

      if (isMajor) {
        var lblX = cx + cosA * labelR;
        var lblY = cy + sinA * labelR;
        ctx.fillStyle = rTick >= hardLimit ? c.tachHard : (rTick >= 6000 ? c.text : c.textMuted);
        ctx.fillText(String(rTick / 1000), lblX, lblY);
      }
    }

    /* 4. Explicit Safety Ticks: Hyst (6530), Soft (6650), Hard (6800) */
    function drawLimitMarker(ang, col, lenOut, width) {
      var ca = Math.cos(ang);
      var sa = Math.sin(ang);
      ctx.save();
      ctx.beginPath();
      ctx.moveTo(cx + ca * (innerR - 3), cy + sa * (innerR - 3));
      ctx.lineTo(cx + ca * (outerR + lenOut), cy + sa * (outerR + lenOut));
      ctx.strokeStyle = col;
      ctx.lineWidth = width;
      ctx.stroke();
      ctx.restore();
    }
    drawLimitMarker(hystAng, hexToRgba(c.warn, 0.85), 4, 1.5);
    drawLimitMarker(softAng, c.tachSoft, 7, 2.5);
    drawLimitMarker(hardAng, c.tachHard, 9, 3);

    /* 5. Precision Needle (GT / F1 / NFS / Forza accent) */
    if (theme !== "forza") {
      var nCos = Math.cos(rpmAng);
      var nSin = Math.sin(rpmAng);
      var perpX = -nSin;
      var perpY = nCos;
      var tipR = outerR + 3;
      var tailR = radius * 0.24;
      var halfBase = theme === "f1" ? 2.2 : 3.2;

      ctx.save();
      ctx.shadowColor = isHard ? c.tachHard : (theme === "nfs" ? c.accentOrange : c.accentCyan);
      ctx.shadowBlur = theme === "nfs" ? 14 : 8;
      ctx.fillStyle = isHard ? c.tachHard : c.tachNeedle;
      ctx.beginPath();
      ctx.moveTo(cx + nCos * tipR, cy + nSin * tipR);
      ctx.lineTo(cx + nCos * tailR + perpX * halfBase, cy + nSin * tailR + perpY * halfBase);
      ctx.lineTo(cx + nCos * tailR - perpX * halfBase, cy + nSin * tailR - perpY * halfBase);
      ctx.closePath();
      ctx.fill();
      ctx.restore();
    } else {
      /* Forza crisp outer pointer notch on active segment */
      var pCos = Math.cos(rpmAng);
      var pSin = Math.sin(rpmAng);
      ctx.save();
      ctx.strokeStyle = c.tachNeedle;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.moveTo(cx + pCos * (innerR - 2), cy + pSin * (innerR - 2));
      ctx.lineTo(cx + pCos * (outerR + 6), cy + pSin * (outerR + 6));
      ctx.stroke();
      ctx.restore();
    }

    /* 6. Center Digital Readout Box & Gear Badge */
    var rpmFontSize = Math.round(clamp(radius * 0.36, 24, 38));
    var rpmText = targetData.hasSample ? String(Math.round(rpm)) : "----";

    if (theme === "forza") {
      var boxW = radius * 1.18;
      var boxH = rpmFontSize + 24;
      drawRoundedRect(ctx, cx - boxW * 0.5, cy - boxH * 0.48, boxW, boxH, 3);
      ctx.fillStyle = hexToRgba(c.surface, 0.92);
      ctx.fill();
      ctx.strokeStyle = isHard ? c.tachHard : c.border;
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = isHard ? c.tachHard : c.accentPrimary;
      ctx.fillRect(cx - boxW * 0.5, cy - boxH * 0.48, 3, boxH);
    }

    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = isHard ? c.tachHard : (isSoft ? c.tachSoft : c.text);
    ctx.font = (theme === "nfs" ? "italic 800 " : "700 ") + rpmFontSize + "px " + c.fontMono;
    ctx.fillText(rpmText, cx, cy - 4);

    ctx.fillStyle = c.textMuted;
    ctx.font = "600 10px " + c.fontMono;
    ctx.fillText("RPM", cx, cy + rpmFontSize * 0.54);

    /* GT subtle BMW M tri-stripe accent under RPM */
    if (theme === "gt") {
      var mw = 42;
      var my = cy + rpmFontSize * 0.54 + 10;
      ctx.fillStyle = "#0066B1";
      ctx.fillRect(cx - mw * 0.5, my, mw / 3, 2.5);
      ctx.fillStyle = "#1D4ED8";
      ctx.fillRect(cx - mw * 0.5 + mw / 3, my, mw / 3, 2.5);
      ctx.fillStyle = "#E21C2A";
      ctx.fillRect(cx - mw * 0.5 + (mw * 2) / 3, my, mw / 3, 2.5);
    }

    /* Bottom Status Strip inside Tachometer: Gear + Rev Limits + Active Flags */
    var footY = h - 18;
    var gearText = "MARCHA " + targetData.targetGear;
    var badgeW = Math.min(w * 0.42, 134);
    var badgeH = 20;
    var badgeX = cx - badgeW * 0.5;
    var badgeY = footY - badgeH * 0.5;

    ctx.save();
    if (theme === "nfs") {
      drawChamferRect(ctx, badgeX, badgeY, badgeW, badgeH, 6);
    } else {
      drawRoundedRect(ctx, badgeX, badgeY, badgeW, badgeH, theme === "f1" ? 2 : 5);
    }
    ctx.fillStyle = targetData.inTargetZone ? hexToRgba(c.zoneGreen, 0.16) : hexToRgba(c.surface2, 0.92);
    ctx.fill();
    ctx.strokeStyle = targetData.inTargetZone ? c.zoneGreen : c.border;
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = targetData.inTargetZone ? c.zoneGreen : c.accentPrimary;
    ctx.font = "700 10px " + c.fontMono;
    ctx.fillText(gearText, cx, footY + 0.5);
    ctx.restore();

    /* Corner Engineering Labels (Left: Hyst/Sync/DFCO, Right: Soft/Hard Cut) */
    ctx.font = "600 9px " + c.fontMono;
    ctx.textAlign = "left";
    ctx.fillStyle = targetData.knockActive ? c.crit :
                    (targetData.dfcoActive || targetData.alerts.cutoffSuppressed ? c.accentCyan : c.textMuted);
    var leftLbl = targetData.knockActive ? "KNOCK ATIVO" :
                  (targetData.dfcoActive || targetData.alerts.cutoffSuppressed ? "DFCO ATIVO" :
                  (targetData.connected && !targetData.hasSync ? "SEM SYNC" : "HYST " + Math.round(hystRpm)));
    ctx.fillText(leftLbl, 10, footY + 0.5);

    ctx.textAlign = "right";
    ctx.fillStyle = isHard ? c.tachHard : (isSoft ? c.tachSoft : c.textMuted);
    var rightLbl = isHard ? "FUEL CUT " + Math.round(hardLimit) :
                   (isSoft ? "SOFT " + Math.round(softLimit) : "S:" + Math.round(softLimit) + " H:" + Math.round(hardLimit));
    ctx.fillText(rightLbl, w - 10, footY + 0.5);
  }

  /* ------------------------------------------------------------------------
   * Canvas 2: 3 Radial 60fps Gauges (AFR vs Target, MAP/ITB Load, TPS %)
   * ------------------------------------------------------------------------ */
  function drawSingleRadialGauge(ctx, cfg) {
    var c = themeColors;
    var theme = currentTheme;
    var cx = cfg.cx;
    var cy = cfg.cy;
    var r = cfg.r;
    var startA = 140 * DEG;
    var endA = 400 * DEG;
    var spanA = endA - startA;

    function valToA(v) {
      var frac = clamp((v - cfg.min) / Math.max(1e-6, cfg.max - cfg.min), 0, 1);
      return startA + frac * spanA;
    }

    var strokeW = theme === "f1" ? Math.max(7, r * 0.16) : Math.max(9, r * 0.2);

    /* Background track */
    ctx.beginPath();
    ctx.arc(cx, cy, r, startA, endA);
    ctx.lineWidth = strokeW;
    ctx.lineCap = "butt";
    ctx.strokeStyle = c.tachTrack;
    ctx.stroke();

    /* Optional Danger Band (e.g. AFR lean zone) */
    if (Number.isFinite(cfg.dangerMin) && Number.isFinite(cfg.dangerMax) && cfg.dangerMax > cfg.dangerMin) {
      ctx.beginPath();
      ctx.arc(cx, cy, r, valToA(cfg.dangerMin), valToA(cfg.dangerMax));
      ctx.lineWidth = strokeW;
      ctx.strokeStyle = hexToRgba(c.crit, cfg.dangerPulse ? 0.58 : 0.24);
      ctx.stroke();
    }

    /* Optional Green Target Window Band (e.g. TPS or Load window) */
    if (Number.isFinite(cfg.winMin) && Number.isFinite(cfg.winMax) && cfg.winMax > cfg.winMin) {
      var wA0 = valToA(cfg.winMin);
      var wA1 = valToA(cfg.winMax);
      ctx.beginPath();
      ctx.arc(cx, cy, r + strokeW * 0.38, wA0, wA1);
      ctx.lineWidth = 3.5;
      ctx.strokeStyle = hexToRgba(c.zoneGreen, 0.85);
      ctx.stroke();

      /* Forza bracket markers on target window edges */
      if (theme === "forza") {
        var bAngles = [wA0, wA1];
        ctx.strokeStyle = c.zoneGreen;
        ctx.lineWidth = 2;
        for (var bi = 0; bi < 2; bi++) {
          var ba = bAngles[bi];
          ctx.beginPath();
          ctx.moveTo(cx + Math.cos(ba) * (r - strokeW * 0.45), cy + Math.sin(ba) * (r - strokeW * 0.45));
          ctx.lineTo(cx + Math.cos(ba) * (r + strokeW * 0.6), cy + Math.sin(ba) * (r + strokeW * 0.6));
          ctx.stroke();
        }
      }
    }

    /* Active Value Arc */
    var valA = valToA(cfg.value);
    if (targetData.hasSample && valA > startA + 0.01) {
      ctx.save();
      if (cfg.dangerPulse || theme === "nfs") {
        ctx.shadowColor = cfg.fillColor;
        ctx.shadowBlur = cfg.dangerPulse ? 12 : 7;
      }
      ctx.beginPath();
      ctx.arc(cx, cy, r, startA, valA);
      ctx.lineWidth = strokeW;
      ctx.strokeStyle = cfg.fillColor;
      ctx.stroke();
      ctx.restore();
    }

    /* Optional Reference Marker Tick (AFR target or ITB switchpoint) */
    if (Number.isFinite(cfg.markerVal)) {
      var mA = valToA(cfg.markerVal);
      var mCos = Math.cos(mA);
      var mSin = Math.sin(mA);
      ctx.save();
      ctx.strokeStyle = cfg.markerColor || c.text;
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      ctx.moveTo(cx + mCos * (r - strokeW * 0.72), cy + mSin * (r - strokeW * 0.72));
      ctx.lineTo(cx + mCos * (r + strokeW * 0.72), cy + mSin * (r + strokeW * 0.72));
      ctx.stroke();
      ctx.restore();
    }

    /* Pointer tip dot */
    if (targetData.hasSample) {
      var pCos = Math.cos(valA);
      var pSin = Math.sin(valA);
      ctx.fillStyle = c.text;
      ctx.beginPath();
      ctx.arc(cx + pCos * r, cy + pSin * r, 2.8, 0, TWO_PI);
      ctx.fill();
    }

    /* Center Numeric Readout */
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    var titleSize = r < 40 ? 9 : 10;
    ctx.fillStyle = c.textMuted;
    ctx.font = "700 " + titleSize + "px " + c.fontMono;
    ctx.fillText(cfg.title, cx, cy - r * 0.36);

    var valSize = Math.round(clamp(r * 0.37, 14, 21));
    ctx.fillStyle = cfg.dangerPulse ? c.crit : c.text;
    ctx.font = (theme === "nfs" ? "italic 800 " : "700 ") + valSize + "px " + c.fontMono;
    ctx.fillText(cfg.valueText, cx, cy + 2);

    ctx.fillStyle = cfg.subColor || c.textMuted;
    ctx.font = "600 " + (r < 40 ? 8.5 : 9.5) + "px " + c.fontMono;
    ctx.fillText(cfg.subText, cx, cy + r * 0.52);
  }

  function drawRadialGauges(ctx, w, h, t) {
    var c = themeColors;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = c.bg;
    ctx.fillRect(0, 0, w, h);

    var colW = w / 3;
    var r = Math.min(colW * 0.33, h * 0.36);
    if (r < 30) r = 30;
    var cy = h * 0.52;

    /* Subtle column dividers */
    ctx.strokeStyle = hexToRgba(c.border, 0.45);
    ctx.lineWidth = 1;
    for (var d = 1; d <= 2; d++) {
      ctx.beginPath();
      ctx.moveTo(colW * d, 12);
      ctx.lineTo(colW * d, h - 12);
      ctx.stroke();
    }

    /* Gauge 1: AFR vs Target */
    var afr = clamp(smoothed.afr, AFR_MIN, AFR_MAX);
    var afrTgt = clamp(smoothed.afrTarget, AFR_MIN, AFR_MAX);
    var afrErr = Math.abs(afr - afrTgt);
    var leanDanger = targetData.alerts.leanDanger;
    var afrCol = leanDanger ? c.crit :
                 (afrErr <= 0.35 ? c.zoneGreen : (afrErr <= 0.8 ? c.accentCyan : c.warn));
    var afrPulse = leanDanger && (Math.sin(t * 16) > 0);

    drawSingleRadialGauge(ctx, {
      cx: colW * 0.5,
      cy: cy,
      r: r,
      min: AFR_MIN,
      max: AFR_MAX,
      value: afr,
      fillColor: afrCol,
      markerVal: afrTgt,
      markerColor: c.text,
      dangerMin: clamp(afrTgt + 0.85, AFR_MIN, AFR_MAX),
      dangerMax: AFR_MAX,
      dangerPulse: afrPulse,
      title: "AFR",
      valueText: targetData.hasSample ? afr.toFixed(2) : "--",
      subText: leanDanger ? "POBRE!" : ("TGT " + afrTgt.toFixed(1)),
      subColor: leanDanger ? c.crit : c.textMuted
    });

    /* Gauge 2: MAP / ITB Load (with ~90% Baro switchpoint tick) */
    var loadVal = clamp(smoothed.itbLoad, LOAD_MIN, LOAD_MAX);
    var switchPt = clamp(0.9 * targetData.baroKpa, 70, 100);
    var loadInWin = loadVal >= targetData.loadMin && loadVal <= targetData.loadMax;
    var loadCol = loadInWin ? c.zoneGreen : c.accentPrimary;

    drawSingleRadialGauge(ctx, {
      cx: colW * 1.5,
      cy: cy,
      r: r,
      min: LOAD_MIN,
      max: LOAD_MAX,
      value: loadVal,
      fillColor: loadCol,
      markerVal: switchPt,
      markerColor: c.accentOrange,
      winMin: targetData.loadMin,
      winMax: targetData.loadMax,
      dangerPulse: false,
      title: "ITB LOAD",
      valueText: targetData.hasSample ? loadVal.toFixed(0) + "%" : "--",
      subText: "MAP " + Math.round(smoothed.mapKpa) + " | SW " + Math.round(switchPt),
      subColor: loadVal >= switchPt ? c.accentOrange : c.textMuted
    });

    /* Gauge 3: TPS % (with Target TPS Window arc) */
    var tpsVal = clamp(smoothed.tps, TPS_MIN, TPS_MAX);
    var tpsInWin = tpsVal >= targetData.tpsMin && tpsVal <= targetData.tpsMax;
    var tpsCol = tpsInWin ? c.zoneGreen : (tpsVal >= 85 ? c.accentOrange : c.accentCyan);

    drawSingleRadialGauge(ctx, {
      cx: colW * 2.5,
      cy: cy,
      r: r,
      min: TPS_MIN,
      max: TPS_MAX,
      value: tpsVal,
      fillColor: tpsCol,
      markerVal: targetData.tpsTarget,
      markerColor: c.zoneGreen,
      winMin: targetData.tpsMin,
      winMax: targetData.tpsMax,
      dangerPulse: false,
      title: "TPS %",
      valueText: targetData.hasSample ? tpsVal.toFixed(1) + "%" : "--",
      subText: targetData.dfcoActive ? "DFCO" : ("ALVO " + Math.round(targetData.tpsMin) + "-" + Math.round(targetData.tpsMax) + "%"),
      subColor: tpsInWin ? c.zoneGreen : c.textMuted
    });
  }

  /* ------------------------------------------------------------------------
   * Canvas 3: Target Zone Bar (RPM / TPS / LOAD tracks + directional cue)
   * ------------------------------------------------------------------------ */
  function drawTargetZoneBar(ctx, w, h, t) {
    var c = themeColors;
    var theme = currentTheme;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = c.bg;
    ctx.fillRect(0, 0, w, h);

    var padX = 10;
    var hdrH = 18;
    var tracksTop = hdrH + 4;
    var rowH = (h - tracksTop - 6) / 3;

    var labelW = 36;
    var cueW = w < 330 ? 74 : 92;
    var trackX = padX + labelW;
    var trackW = Math.max(60, w - trackX - cueW - padX);

    /* Top header strip */
    var inZone = targetData.autotunerEnabled && targetData.inTargetZone && targetData.syncScore >= 70;
    var hdrText = !targetData.hasSample ? "ZONA ALVO — AGUARDANDO ECU" :
                  (!targetData.autotunerEnabled ? "MODO MONITOR — AUTO-TUNER OFF" :
                  (targetData.readyForAdvance ? "ETAPA PRONTA — REVISE E CONFIRME" :
                  (inZone ? "ZONA VERDE — SEGURE PEDAL" : "ALINHE RPM / TPS / CARGA")));
    ctx.font = "700 10px " + c.fontMono;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillStyle = !targetData.autotunerEnabled ? c.accentCyan : ((inZone || targetData.readyForAdvance) ? c.zoneGreen : c.textMuted);
    ctx.fillText(hdrText, padX, hdrH * 0.55);

    ctx.textAlign = "right";
    ctx.fillStyle = c.accentPrimary;
    ctx.fillText(targetData.autotunerEnabled ? (targetData.readyForAdvance ? "REVISAR" : ("ETAPA " + targetData.sectorId)) : "MONITOR", w - padX, hdrH * 0.55);

    var tracks = [
      {
        label: "RPM",
        val: smoothed.rpm,
        scaleMin: 0,
        scaleMax: MAX_RPM,
        min: targetData.rpmMin,
        max: targetData.rpmMax,
        target: targetData.rpmTarget,
        lowCue: "SUBA RPM",
        highCue: "BAIXE RPM"
      },
      {
        label: "TPS",
        val: smoothed.tps,
        scaleMin: 0,
        scaleMax: 100,
        min: targetData.tpsMin,
        max: targetData.tpsMax,
        target: targetData.tpsTarget,
        lowCue: "SUBA TPS",
        highCue: "ALIVIE TPS"
      },
      {
        label: "LOAD",
        val: smoothed.itbLoad,
        scaleMin: 0,
        scaleMax: LOAD_MAX,
        min: targetData.loadMin,
        max: targetData.loadMax,
        target: targetData.loadTarget,
        lowCue: "MAIS CARGA",
        highCue: "ALIVIE"
      }
    ];

    var pulseAmt = 0.5 + 0.5 * Math.sin(t * 5.0);

    for (var i = 0; i < tracks.length; i++) {
      var tr = tracks[i];
      var ry = tracksTop + i * rowH;
      var midY = ry + rowH * 0.5;
      var barH = Math.max(10, Math.min(14, rowH - 8));
      var barY = midY - barH * 0.5;

      var span = Math.max(1e-6, tr.scaleMax - tr.scaleMin);
      var fMin = clamp((tr.min - tr.scaleMin) / span, 0, 1);
      var fMax = clamp((tr.max - tr.scaleMin) / span, fMin, 1);
      var fTgt = clamp((tr.target - tr.scaleMin) / span, 0, 1);
      var fVal = clamp((tr.val - tr.scaleMin) / span, 0, 1);

      var axisOk = targetData.hasSample && tr.val >= tr.min && tr.val <= tr.max;

      /* Axis Label */
      ctx.font = "700 10px " + c.fontMono;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillStyle = axisOk ? c.zoneGreen : c.textMuted;
      ctx.fillText(tr.label, padX, midY);

      /* Track Base */
      drawRoundedRect(ctx, trackX, barY, trackW, barH, theme === "f1" ? 1 : 3);
      ctx.fillStyle = c.tachTrack;
      ctx.fill();

      /* Target Green Zone Band */
      var zX = trackX + fMin * trackW;
      var zW = Math.max(6, (fMax - fMin) * trackW);
      ctx.save();
      if (axisOk && smoothed.zoneGlow > 0.05) {
        ctx.shadowColor = c.zoneGreen;
        ctx.shadowBlur = 6 + 6 * pulseAmt * smoothed.zoneGlow;
      }
      drawRoundedRect(ctx, zX, barY, zW, barH, theme === "f1" ? 1 : 3);
      ctx.fillStyle = hexToRgba(c.zoneGreen, axisOk ? (0.34 + 0.16 * pulseAmt) : 0.22);
      ctx.fill();
      ctx.strokeStyle = hexToRgba(c.zoneGreen, axisOk ? 0.95 : 0.65);
      ctx.lineWidth = axisOk ? 1.5 : 1;
      ctx.stroke();
      ctx.restore();

      /* Target Center Crosshair */
      var tX = trackX + fTgt * trackW;
      ctx.strokeStyle = hexToRgba(c.text, 0.45);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(tX, barY + 2);
      ctx.lineTo(tX, barY + barH - 2);
      ctx.stroke();

      /* Smooth Pointer Cursor */
      if (targetData.hasSample) {
        var pX = trackX + fVal * trackW;
        var ptrCol = axisOk ? c.zoneGreen : c.accentOrange;
        ctx.save();
        ctx.shadowColor = ptrCol;
        ctx.shadowBlur = axisOk ? 8 : 5;
        ctx.fillStyle = ptrCol;
        drawRoundedRect(ctx, pX - 2.5, barY - 2, 5, barH + 4, 2);
        ctx.fill();
        ctx.restore();
      }

      /* Directional Cue Text */
      var cueText;
      var cueCol;
      if (!targetData.hasSample) {
        cueText = "--";
        cueCol = c.textMuted;
      } else if (axisOk) {
        cueText = inZone ? "SEGURE" : "NO ALVO";
        cueCol = c.zoneGreen;
      } else if (tr.val < tr.min) {
        cueText = "\u25B2 " + tr.lowCue;
        cueCol = c.accentCyan;
      } else {
        cueText = "\u25BC " + tr.highCue;
        cueCol = c.accentOrange;
      }

      ctx.font = "700 9.5px " + c.fontMono;
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      ctx.fillStyle = cueCol;
      ctx.fillText(cueText, w - padX, midY);
    }
  }

  /* ------------------------------------------------------------------------
   * Canvas 4: Circular Pulsing Progress Ring (Hold + Sync Score + Combo)
   * ------------------------------------------------------------------------ */
  function drawProgressRing(ctx, w, h, t) {
    var c = themeColors;
    var theme = currentTheme;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = c.bg;
    ctx.fillRect(0, 0, w, h);

    var cx = w * 0.5;
    var cy = h * 0.5;
    var side = Math.min(w, h);
    var strokeW = Math.max(9, side * 0.075);
    var r = side * 0.41;

    var progFrac = clamp(smoothed.progressPct / 100, 0, 1);
    var syncVal = Math.round(clamp(smoothed.syncScore, 0, 100));
    var combo = targetData.combo;

    var hasCritical = targetData.alerts.overheatCritical ||
                      targetData.alerts.leanDanger ||
                      targetData.alerts.lowRam;
    var pers = targetData.persistenceStatus;
    var lockedGreen = targetData.inTargetZone && targetData.syncScore >= 70;

    var ringCol;
    var statusLbl;
    var pulseFreq = 5.0;
    var pulseStrength = 0;

    if (hasCritical || (targetData.autotunerEnabled && pers === "debug_active")) {
      ringCol = c.crit;
      statusLbl = hasCritical ? "ALERTA" : "DEBUG";
      pulseFreq = 7.5;
      pulseStrength = 1.0;
    } else if (!targetData.autotunerEnabled) {
      ringCol = c.accentCyan;
      statusLbl = targetData.hasSample ? "MONITOR" : "OFFLINE";
      pulseFreq = 2.0;
      pulseStrength = 0;
    } else if (pers === "insisting") {
      ringCol = c.warn;
      statusLbl = "INSISTINDO";
      pulseFreq = 4.5;
      pulseStrength = 0.7;
    } else if (targetData.readyForAdvance) {
      ringCol = c.zoneGreen;
      statusLbl = "REVISAR";
      pulseFreq = 2.4;
      pulseStrength = 0.45;
      progFrac = 1.0;
    } else if (targetData.sectorId === 7 || progFrac >= 0.995) {
      ringCol = c.zoneGreen;
      statusLbl = "CONCLUIDO";
      pulseFreq = 3.0;
      pulseStrength = 0.6;
    } else if (lockedGreen) {
      ringCol = c.zoneGreen;
      statusLbl = "NO ALVO";
      pulseFreq = 5.0;
      pulseStrength = Math.max(0.25, smoothed.zoneGlow);
    } else {
      ringCol = c.accentPrimary;
      statusLbl = targetData.hasSample ? "BUSCANDO" : "OFFLINE";
      pulseStrength = smoothed.zoneGlow * 0.5;
    }

    var pulse = 0.5 + 0.5 * Math.sin(t * pulseFreq);

    /* Outer Pulsing Halo when locked in green zone, insisting, debug, or event flash */
    var fxBoost = Math.max(eventFx.sectorFlash, eventFx.zoneEnterFlash * 0.8);
    var haloAlpha = pulseStrength * (0.14 + 0.22 * pulse) + fxBoost * 0.35;
    if (haloAlpha > 0.01) {
      var haloGrad = ctx.createRadialGradient(cx, cy, r - strokeW, cx, cy, r + strokeW * 1.9);
      haloGrad.addColorStop(0, hexToRgba(ringCol, 0));
      haloGrad.addColorStop(0.55, hexToRgba(ringCol, clamp(haloAlpha, 0, 0.55)));
      haloGrad.addColorStop(1, hexToRgba(ringCol, 0));
      ctx.fillStyle = haloGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, r + strokeW * 1.9, 0, TWO_PI);
      ctx.fill();

      /* Expanding soft ring ripple on zone_enter / sector_complete */
      if (fxBoost > 0.02) {
        var rippleR = r + (1 - fxBoost) * strokeW * 1.6;
        ctx.save();
        ctx.strokeStyle = hexToRgba(eventFx.sectorFlash > 0.1 ? c.zoneGreen : c.accentCyan, fxBoost * 0.8);
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(cx, cy, rippleR, 0, TWO_PI);
        ctx.stroke();
        ctx.restore();
      }
    }

    /* Soft amber exit-zone feedback rim */
    if (eventFx.zoneExitFlash > 0.02) {
      ctx.save();
      ctx.strokeStyle = hexToRgba(c.accentOrange, eventFx.zoneExitFlash * 0.55);
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(cx, cy, r + strokeW * 0.72, 0, TWO_PI);
      ctx.stroke();
      ctx.restore();
    }

    /* Inner subtle disc */
    ctx.fillStyle = hexToRgba(c.surface, 0.92);
    ctx.beginPath();
    ctx.arc(cx, cy, r - strokeW * 0.58, 0, TWO_PI);
    ctx.fill();

    /* Ring Track */
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, TWO_PI);
    ctx.lineWidth = strokeW;
    ctx.strokeStyle = c.ringTrack;
    ctx.stroke();

    /* Progress Arc (-90 deg clockwise) */
    var startA = -Math.PI * 0.5;
    if (progFrac > 0.002) {
      var endA = startA + progFrac * TWO_PI;
      ctx.save();
      ctx.shadowColor = ringCol;
      ctx.shadowBlur = pulseStrength > 0 ? (8 + 10 * pulse * pulseStrength) : 4;
      ctx.beginPath();
      ctx.arc(cx, cy, r, startA, endA);
      ctx.lineWidth = strokeW;
      ctx.lineCap = theme === "f1" ? "butt" : "round";
      ctx.strokeStyle = ringCol;
      ctx.stroke();

      /* Luminous tip dot */
      var tipX = cx + Math.cos(endA) * r;
      var tipY = cy + Math.sin(endA) * r;
      ctx.fillStyle = c.text;
      ctx.beginPath();
      ctx.arc(tipX, tipY, strokeW * 0.32, 0, TWO_PI);
      ctx.fill();
      ctx.restore();
    }

    /* Center Typography: Status / Sync Score / Combo / Hold */
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";

    /* Status micro-tag */
    ctx.font = "700 8.5px " + c.fontMono;
    ctx.fillStyle = ringCol;
    ctx.fillText(statusLbl, cx, cy - r * 0.52);

    /* Sync Score primary value */
    var scoreSize = Math.round(clamp(side * 0.2, 22, 34));
    ctx.font = (theme === "nfs" ? "italic 800 " : "700 ") + scoreSize + "px " + c.fontMono;
    ctx.fillStyle = c.text;
    ctx.fillText(targetData.hasSample ? String(syncVal) : "--", cx, cy - r * 0.12);

    ctx.font = "600 8.5px " + c.fontMono;
    ctx.fillStyle = c.textMuted;
    ctx.fillText("SYNC", cx, cy + r * 0.18);

    /* Combo Pill (highlighted in NFS & whenever combo > 1.0) */
    var comboStr = "x" + combo.toFixed(1);
    var comboHot = combo >= 1.5;
    var comboY = cy + r * 0.43;
    ctx.font = (theme === "nfs" ? "italic 800 " : "700 ") + (theme === "nfs" && comboHot ? "12px " : "10.5px ") + c.fontMono;
    ctx.fillStyle = comboHot ? (theme === "nfs" ? c.accentOrange : c.zoneGreen) : c.textMuted;
    ctx.fillText("COMBO " + comboStr, cx, comboY);

    /* Hold seconds readout */
    var holdTxt = targetData.holdSec > 0
      ? (targetData.holdProgSec.toFixed(1) + "/" + targetData.holdSec.toFixed(0) + "s")
      : (Math.round(smoothed.progressPct) + "%");
    ctx.font = "600 9px " + c.fontMono;
    ctx.fillStyle = c.textMuted;
    ctx.fillText(holdTxt, cx, cy + r * 0.67);
  }

  function renderAll() {
    if (surfaces.tach.ctx && surfaces.tach.w > 0 && surfaces.tach.h > 0) {
      surfaces.tach.ctx.setTransform(surfaces.tach.dpr, 0, 0, surfaces.tach.dpr, 0, 0);
      drawTachometer(surfaces.tach.ctx, surfaces.tach.w, surfaces.tach.h, animTime);
    }
    if (surfaces.gauges.ctx && surfaces.gauges.w > 0 && surfaces.gauges.h > 0) {
      surfaces.gauges.ctx.setTransform(surfaces.gauges.dpr, 0, 0, surfaces.gauges.dpr, 0, 0);
      drawRadialGauges(surfaces.gauges.ctx, surfaces.gauges.w, surfaces.gauges.h, animTime);
    }
    if (surfaces.targetBar.ctx && surfaces.targetBar.w > 0 && surfaces.targetBar.h > 0) {
      surfaces.targetBar.ctx.setTransform(surfaces.targetBar.dpr, 0, 0, surfaces.targetBar.dpr, 0, 0);
      drawTargetZoneBar(surfaces.targetBar.ctx, surfaces.targetBar.w, surfaces.targetBar.h, animTime);
    }
    if (surfaces.progressRing.ctx && surfaces.progressRing.w > 0 && surfaces.progressRing.h > 0) {
      surfaces.progressRing.ctx.setTransform(surfaces.progressRing.dpr, 0, 0, surfaces.progressRing.dpr, 0, 0);
      drawProgressRing(surfaces.progressRing.ctx, surfaces.progressRing.w, surfaces.progressRing.h, animTime);
    }
  }

  /* ------------------------------------------------------------------------
   * Main 60fps rAF Loop (ZERO getBoundingClientRect / ZERO getComputedStyle)
   * ------------------------------------------------------------------------ */
  function tick(now) {
    if (destroyed || paused) {
      rafId = 0;
      return;
    }

    var dt;
    if (lastTs <= 0) {
      dt = 1 / 60;
    } else {
      dt = Math.min(0.05, Math.max(0.001, (now - lastTs) / 1000));
    }
    lastTs = now;
    animTime += dt;

    /* FPS tracking */
    stats.frameCount += 1;
    stats.fpsAccumFrames += 1;
    stats.fpsAccumSec += dt;
    if (stats.fpsAccumSec >= 0.5) {
      stats.fps = Math.round(stats.fpsAccumFrames / stats.fpsAccumSec);
      stats.fpsAccumFrames = 0;
      stats.fpsAccumSec = 0;
    }

    /* Exponential smoothing: 10–20 Hz ECU packets -> silky 60fps motion */
    var aRpm = expAlpha(18, dt);
    var aGauge = expAlpha(14, dt);
    var aRing = expAlpha(10, dt);
    var aSync = expAlpha(12, dt);
    var aTrail = expAlpha(6, dt);

    var prevRpm = smoothed.rpm;
    smoothed.rpm += (targetData.rpm - smoothed.rpm) * aRpm;
    smoothed.rpmVel = (smoothed.rpm - prevRpm) / dt;
    smoothed.rpmTrail += (smoothed.rpm - smoothed.rpmTrail) * aTrail;

    smoothed.afr += (targetData.afr - smoothed.afr) * aGauge;
    smoothed.afrTarget += (targetData.afrTarget - smoothed.afrTarget) * aGauge;
    smoothed.mapKpa += (targetData.mapKpa - smoothed.mapKpa) * aGauge;
    smoothed.itbLoad += (targetData.itbLoad - smoothed.itbLoad) * aGauge;
    smoothed.tps += (targetData.tps - smoothed.tps) * aGauge;

    smoothed.progressPct += (targetData.progressPct - smoothed.progressPct) * aRing;
    smoothed.syncScore += (targetData.syncScore - smoothed.syncScore) * aSync;

    var targetGlow = (targetData.inTargetZone && targetData.syncScore >= 70) ? 1.0 : 0.0;
    smoothed.zoneGlow += (targetGlow - smoothed.zoneGlow) * expAlpha(6, dt);

    /* Decay event feedback flashes */
    if (eventFx.sectorFlash > 0) eventFx.sectorFlash = Math.max(0, eventFx.sectorFlash - dt * 1.1);
    if (eventFx.zoneEnterFlash > 0) eventFx.zoneEnterFlash = Math.max(0, eventFx.zoneEnterFlash - dt * 1.8);
    if (eventFx.zoneExitFlash > 0) eventFx.zoneExitFlash = Math.max(0, eventFx.zoneExitFlash - dt * 1.6);
    if (eventFx.ramFlash > 0) eventFx.ramFlash = Math.max(0, eventFx.ramFlash - dt * 1.8);
    if (eventFx.disconnectFlash > 0) eventFx.disconnectFlash = Math.max(0, eventFx.disconnectFlash - dt * 1.0);
    if (eventFx.cellFocusFlash > 0) eventFx.cellFocusFlash = Math.max(0, eventFx.cellFocusFlash - dt * 2.0);

    /* Render all 4 canvases in one pass using cached dimensions & dpr */
    renderAll();

    rafId = window.requestAnimationFrame(tick);
  }

  function startLoop() {
    if (destroyed || paused || rafId) return;
    if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      lastTs = 0;
      rafId = window.requestAnimationFrame(tick);
    }
  }

  function stopLoop() {
    if (rafId && typeof window !== "undefined" && typeof window.cancelAnimationFrame === "function") {
      window.cancelAnimationFrame(rafId);
    }
    rafId = 0;
    lastTs = 0;
  }

  /* ------------------------------------------------------------------------
   * Event Listeners (CustomEvent bus + visibilitychange)
   * ------------------------------------------------------------------------ */
  function onTelemetryEvent(ev) {
    if (ev && ev.detail && ev.detail.state) {
      updateState(ev.detail.state);
    }
  }

  function onThemeChangeEvent(ev) {
    var th = ev && ev.detail && ev.detail.theme ? ev.detail.theme : null;
    if (!th && document.documentElement && document.documentElement.dataset) {
      th = document.documentElement.dataset.theme;
    }
    setTheme(th || "gt");
  }

  function onLayoutChangeEvent() {
    resizeAll(null);
  }

  function onMissionEvent(ev) {
    var d = ev && ev.detail ? ev.detail : null;
    if (!d || typeof d.kind !== "string") return;
    switch (d.kind) {
      case "sector_complete":
        eventFx.sectorFlash = 1.0;
        break;
      case "zone_enter":
        eventFx.zoneEnterFlash = 1.0;
        break;
      case "zone_exit":
        eventFx.zoneExitFlash = 1.0;
        break;
      case "ram_applied":
      case "burn_done":
        eventFx.ramFlash = 1.0;
        break;
      case "ecu_disconnect":
        eventFx.disconnectFlash = 1.0;
        break;
      default:
        break;
    }
  }

  function onCellFocusEvent(ev) {
    if (ev && ev.detail) {
      eventFx.cellFocusFlash = 1.0;
      eventFx.lastFocusedCell = {
        tableId: ev.detail.tableId || "",
        li: safeNum(ev.detail.li, -1),
        ri: safeNum(ev.detail.ri, -1)
      };
    }
  }

  function onVisibilityChange() {
    if (destroyed) return;
    if (document.hidden) {
      paused = true;
      stopLoop();
    } else {
      paused = false;
      lastTs = 0;
      startLoop();
    }
  }

  /* ------------------------------------------------------------------------
   * Public API Methods
   * ------------------------------------------------------------------------ */
  function setTheme(id) {
    var next = VALID_THEMES[id] ? id : "gt";
    refreshThemeColors(next);
  }

  function resize() {
    if (!destroyed) {
      resizeAll(null);
    }
  }

  function getStats() {
    return {
      initialized: initialized,
      destroyed: destroyed,
      paused: paused,
      theme: currentTheme,
      fps: stats.fps,
      frameCount: stats.frameCount,
      packetCount: stats.packetCount,
      lastPacketAt: stats.lastPacketAt,
      canvases: {
        tach: { w: surfaces.tach.w, h: surfaces.tach.h, dpr: surfaces.tach.dpr, bound: Boolean(surfaces.tach.ctx) },
        gauges: { w: surfaces.gauges.w, h: surfaces.gauges.h, dpr: surfaces.gauges.dpr, bound: Boolean(surfaces.gauges.ctx) },
        targetBar: { w: surfaces.targetBar.w, h: surfaces.targetBar.h, dpr: surfaces.targetBar.dpr, bound: Boolean(surfaces.targetBar.ctx) },
        progressRing: { w: surfaces.progressRing.w, h: surfaces.progressRing.h, dpr: surfaces.progressRing.dpr, bound: Boolean(surfaces.progressRing.ctx) }
      },
      smoothed: {
        rpm: Math.round(smoothed.rpm),
        afr: Number(smoothed.afr.toFixed(2)),
        itbLoad: Number(smoothed.itbLoad.toFixed(1)),
        tps: Number(smoothed.tps.toFixed(1)),
        progressPct: Number(smoothed.progressPct.toFixed(1)),
        syncScore: Math.round(smoothed.syncScore)
      }
    };
  }

  function destroy() {
    if (destroyed) return;
    destroyed = true;
    stopLoop();
    if (resizeTimerId) {
      clearTimeout(resizeTimerId);
      resizeTimerId = 0;
    }
    pendingWrapWidths = null;
    if (resizeObserver) {
      try {
        resizeObserver.disconnect();
      } catch (_e) {
        /* ignore */
      }
      resizeObserver = null;
    }
    if (typeof window !== "undefined") {
      window.removeEventListener("cockpit:telemetry", onTelemetryEvent);
      window.removeEventListener("cockpit:theme-change", onThemeChangeEvent);
      window.removeEventListener("cockpit:layout-change", onLayoutChangeEvent);
      window.removeEventListener("cockpit:mission-event", onMissionEvent);
      window.removeEventListener("cockpit:cell-focus", onCellFocusEvent);
      window.removeEventListener("resize", onWindowResize);
    }
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", onVisibilityChange);
    }
  }

  /* ------------------------------------------------------------------------
   * Initialization
   * ------------------------------------------------------------------------ */
  function bindCanvas(surf) {
    var el = document.getElementById(surf.id);
    var wrapEl = document.getElementById(surf.wrapId);
    surf.wrap = wrapEl || null;
    if (el && typeof el.getContext === "function") {
      surf.canvas = el;
      try {
        surf.ctx = el.getContext("2d", { alpha: false });
      } catch (_e) {
        surf.ctx = el.getContext("2d");
      }
    } else {
      surf.canvas = null;
      surf.ctx = null;
    }
  }

  function init() {
    if (initialized || destroyed) return;
    if (typeof document === "undefined" || typeof window === "undefined") return;
    initialized = true;

    bindCanvas(surfaces.tach);
    bindCanvas(surfaces.gauges);
    bindCanvas(surfaces.targetBar);
    bindCanvas(surfaces.progressRing);

    var ns = window.M52Cockpit || {};
    var initialTheme = ns.currentTheme ||
      (document.documentElement && document.documentElement.dataset ? document.documentElement.dataset.theme : "") ||
      "gt";
    refreshThemeColors(initialTheme);

    resizeAll(null);
    setupResizeObserver();

    window.addEventListener("cockpit:telemetry", onTelemetryEvent);
    window.addEventListener("cockpit:theme-change", onThemeChangeEvent);
    window.addEventListener("cockpit:layout-change", onLayoutChangeEvent);
    window.addEventListener("cockpit:mission-event", onMissionEvent);
    window.addEventListener("cockpit:cell-focus", onCellFocusEvent);
    window.addEventListener("resize", onWindowResize);
    document.addEventListener("visibilitychange", onVisibilityChange);

    if (ns.lastState) {
      updateState(ns.lastState);
    }

    paused = Boolean(document.hidden);
    if (!paused) {
      startLoop();
    }
  }

  /* Expose Namespace Immediately (defensive even before DOMContentLoaded) */
  if (typeof window !== "undefined") {
    window.M52Cockpit = window.M52Cockpit || {};
    window.M52Cockpit.motion = {
      updateState: updateState,
      setTheme: setTheme,
      resize: resize,
      getStats: getStats,
      destroy: destroy
    };
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", init);
    } else {
      init();
    }
  }
})();
