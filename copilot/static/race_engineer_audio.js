/*
 * copilot/static/race_engineer_audio.js
 * M52B28 ITB Co-Pilot — Offline Race Engineer Audio & PT-BR Pit Radio (Wave C2)
 *
 * 100% offline: Web Audio API procedural synthesizer + local Web Speech API (pt-BR).
 * Zero external assets, zero CDNs, strict XSS-safe DOM updates, bounded memory.
 */
(function () {
  "use strict";

  var STORAGE_KEY = "cockpit.audio.v1";
  var VALID_MODES = { mute: true, beeps: true, radio: true };

  // Priority levels: P0 (Critical) > P1 (Safety/Sector) > P2 (Debug/RAM) > P3 (Coaching)
  var PRIO_CRITICAL = 0;
  var PRIO_SAFETY = 1;
  var PRIO_DEBUG = 2;
  var PRIO_COACH = 3;

  // Anti-spam cooldowns & bounds
  var KLAXON_COOLDOWN_MS = 4000;
  var LOCKIN_HYSTERESIS_MS = 1200;
  var SONAR_INTERVAL_MS = 1500;
  var SONAR_POST_LOCKIN_GUARD_MS = 900;
  var EXIT_MIN_DWELL_MS = 800;
  var SPEECH_COOLDOWN_BY_PRIO = [8000, 12000, 15000, 18000];
  var COACH_GLOBAL_MIN_INTERVAL_MS = 4000;
  var MAX_COOLDOWN_ENTRIES = 64;
  var MAX_QUEUE_LEN = 4;
  var MAX_P3_QUEUE_LEN = 3;
  var MAX_ACTIVE_VOICES = 16;
  var MAX_SPEECH_CHARS = 240;
  var DISCONNECT_ALERT_HOLD_MS = 10000;

  var CRITICAL_SPEECH_ORDER = [
    "overheat_critical",
    "lean_danger",
    "knock_active",
    "ecu_disconnect",
    "low_ram"
  ];

  var SECTOR_COACH_PHRASES = {
    0: "Setor zero, sensores em KOEO. Confirme barômetro, TPS, temperatura e bateria.",
    1: "Setor um, aquecimento WUE. Aqueça o motor em neutro até setenta e cinco graus.",
    2: "Setor dois, marcha lenta. Não toque no acelerador por quinze segundos.",
    3: "Setor três, malha aberta VE e ITB. Engate terceira marcha e mantenha na zona verde.",
    4: "Setor quatro, malha fechada EGO. Cruzeiro suave em terceira ou quarta marcha.",
    5: "Setor cinco, transientes X-Tau e DFCO. Faça pisadas rápidas, alívios e desaceleração.",
    6: "Setor seis, carga alta segura. Puxada progressiva em terceira marcha, olho no alvo.",
    7: "Setor final concluído. Revise as páginas alteradas para Burn manual."
  };

  function clamp(val, lo, hi) {
    if (!Number.isFinite(val)) {
      return lo;
    }
    if (val < lo) {
      return lo;
    }
    if (val > hi) {
      return hi;
    }
    return val;
  }

  function nowMs() {
    return Date.now();
  }

  function parsePrio(prio) {
    if (typeof prio === "number" && Number.isFinite(prio)) {
      return clamp(Math.round(prio), PRIO_CRITICAL, PRIO_COACH);
    }
    if (typeof prio === "string") {
      var upper = prio.trim().toUpperCase();
      if (upper === "P0" || upper === "0" || upper === "CRITICAL") {
        return PRIO_CRITICAL;
      }
      if (upper === "P1" || upper === "1" || upper === "SAFETY") {
        return PRIO_SAFETY;
      }
      if (upper === "P2" || upper === "2" || upper === "DEBUG") {
        return PRIO_DEBUG;
      }
      if (upper === "P3" || upper === "3" || upper === "COACH") {
        return PRIO_COACH;
      }
    }
    return PRIO_COACH;
  }

  function sanitizeText(raw) {
    if (raw === null || raw === undefined) {
      return "";
    }
    var txt = String(raw).replace(/\s+/g, " ").trim();
    if (txt.length > MAX_SPEECH_CHARS) {
      txt = txt.slice(0, MAX_SPEECH_CHARS - 1) + "…";
    }
    return txt;
  }

  function formatGearSpeech(gearRaw) {
    var g = sanitizeText(gearRaw);
    if (!g) {
      return "";
    }
    return g
      .replace(/1ª/g, "primeira marcha")
      .replace(/2ª/g, "segunda marcha")
      .replace(/3ª/g, "terceira marcha")
      .replace(/4ª/g, "quarta marcha")
      .replace(/5ª/g, "quinta marcha");
  }

  function createEngine() {
    var state = {
      mode: "radio",
      volume: 0.75,
      unlocked: false,
      audioSupported: Boolean(
        typeof window !== "undefined" &&
        (window.AudioContext || window.webkitAudioContext)
      ),
      speechSupported: Boolean(
        typeof window !== "undefined" &&
        window.speechSynthesis &&
        typeof window.SpeechSynthesisUtterance === "function"
      ),
      criticalKeys: [],
      lastCaption: "",
      destroyed: false
    };

    // AudioContext & master gain (lazily created on user gesture)
    var audioCtx = null;
    var masterGain = null;
    var activeNodes = new Set();

    // Speech synthesis queue & state
    var ptBrVoice = null;
    var speechQueue = [];
    var isSpeaking = false;
    var activeSpeechPrio = PRIO_COACH + 1;
    var speechGen = 0;
    var lastCoachSpokeMs = 0;
    var speechWatchdogTimer = null;
    var speechDrainTimer = null;

    // Bounded cooldown map (max 64 entries)
    var cooldowns = new Map();

    // Telemetry transition tracking
    var hasBaseline = false;
    var inZoneFlag = false;
    var zoneEnteredAtMs = 0;
    var lastLockInMs = 0;
    var lastSonarMs = 0;
    var lastSectorId = null;
    var lastPersistenceStatus = "tracking";
    var lastStreakSec = 0;
    var lastRamWriteCount = null;
    var lastBurnCount = null;
    var disconnectAlertUntilMs = 0;
    var knownCompletedSectors = new Set();

    // Cached DOM references (only IDs defined in spec section 4.6)
    var dom = {
      bar: null,
      modeGroup: null,
      btnMute: null,
      btnBeeps: null,
      btnRadio: null,
      volSlider: null,
      volVal: null,
      btnTest: null,
      statusBadge: null,
      overrideBadge: null,
      caption: null
    };

    var boundListeners = [];
    var unlockListenersAttached = false;

    function addTrackedListener(target, type, fn, opts) {
      if (!target || typeof target.addEventListener !== "function") {
        return;
      }
      target.addEventListener(type, fn, opts);
      boundListeners.push({ target: target, type: type, fn: fn, opts: opts });
    }

    function setCooldown(key, ts) {
      if (cooldowns.has(key)) {
        cooldowns.delete(key);
      } else if (cooldowns.size >= MAX_COOLDOWN_ENTRIES) {
        var oldestKey = cooldowns.keys().next().value;
        if (oldestKey !== undefined) {
          cooldowns.delete(oldestKey);
        }
      }
      cooldowns.set(key, ts);
    }

    function isOnCooldown(key, windowMs, now) {
      var prev = cooldowns.get(key);
      if (prev === undefined) {
        return false;
      }
      return (now - prev) < windowMs;
    }

    function loadConfig() {
      try {
        if (typeof window === "undefined" || !window.localStorage) {
          return;
        }
        var raw = window.localStorage.getItem(STORAGE_KEY);
        if (!raw) {
          return;
        }
        var parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          if (typeof parsed.mode === "string" && VALID_MODES[parsed.mode]) {
            state.mode = parsed.mode;
          }
          if (typeof parsed.volume === "number" && Number.isFinite(parsed.volume)) {
            state.volume = clamp(parsed.volume, 0, 1);
          }
        }
      } catch (_) {
        // Ignore storage errors in restricted environments
      }
    }

    function saveConfig() {
      try {
        if (typeof window === "undefined" || !window.localStorage) {
          return;
        }
        window.localStorage.setItem(
          STORAGE_KEY,
          JSON.stringify({ mode: state.mode, volume: Number(state.volume.toFixed(2)) })
        );
      } catch (_) {
        // Ignore storage errors
      }
    }

    function dispatchAudioConfig() {
      if (state.destroyed || typeof window === "undefined" || typeof window.dispatchEvent !== "function") {
        return;
      }
      try {
        var ev = new window.CustomEvent("cockpit:audio-config", {
          detail: {
            mode: state.mode,
            volume: state.volume,
            unlocked: state.unlocked
          }
        });
        window.dispatchEvent(ev);
      } catch (_) {
        // Ignore if CustomEvent unavailable
      }
    }

    function updateCaption(text, isCritical) {
      var clean = sanitizeText(text);
      if (!clean) {
        return;
      }
      state.lastCaption = clean;
      if (dom.caption) {
        dom.caption.textContent = clean;
        if (isCritical) {
          dom.caption.classList.add("crit");
        } else {
          dom.caption.classList.remove("crit");
        }
      }
    }

    function updateStatusBadge() {
      if (!dom.statusBadge) {
        return;
      }
      if (state.mode === "mute") {
        dom.statusBadge.textContent = "Áudio: Mudo";
        dom.statusBadge.classList.remove("ok");
        dom.statusBadge.classList.add("warn");
        return;
      }
      if (state.unlocked || !state.audioSupported) {
        dom.statusBadge.textContent = "Áudio: Pronto";
        dom.statusBadge.classList.add("ok");
        dom.statusBadge.classList.remove("warn");
      } else {
        dom.statusBadge.textContent = "Áudio: Toque p/ ativar";
        dom.statusBadge.classList.remove("ok");
        dom.statusBadge.classList.add("warn");
      }
    }

    function updateSafetyOverrideBadge() {
      if (!dom.overrideBadge) {
        return;
      }
      var hasCrit = state.criticalKeys.length > 0;
      if (state.mode === "mute" && hasCrit) {
        dom.overrideBadge.classList.remove("hidden");
        dom.overrideBadge.classList.add("pulse");
        dom.overrideBadge.textContent = "⚠ EMERGÊNCIA (MUDO) — Ativar Bips";
        dom.overrideBadge.setAttribute("role", "button");
        dom.overrideBadge.setAttribute("tabindex", "0");
      } else {
        dom.overrideBadge.classList.add("hidden");
        dom.overrideBadge.classList.remove("pulse");
      }
    }

    function syncDomControls() {
      var pairs = [
        [dom.btnMute, "mute"],
        [dom.btnBeeps, "beeps"],
        [dom.btnRadio, "radio"]
      ];
      for (var i = 0; i < pairs.length; i++) {
        var btn = pairs[i][0];
        var m = pairs[i][1];
        if (!btn) {
          continue;
        }
        var active = state.mode === m;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-checked", active ? "true" : "false");
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      }

      var pct = Math.round(state.volume * 100);
      if (dom.volSlider && Number(dom.volSlider.value) !== pct) {
        dom.volSlider.value = String(pct);
      }
      if (dom.volVal) {
        dom.volVal.textContent = pct + "%";
      }

      updateStatusBadge();
      updateSafetyOverrideBadge();
    }

    function effectiveMasterGain() {
      if (state.mode === "mute") {
        return 0;
      }
      return clamp(state.volume, 0, 1);
    }

    function rampMasterGain() {
      if (!audioCtx || !masterGain) {
        return;
      }
      try {
        var t = audioCtx.currentTime;
        var target = effectiveMasterGain();
        masterGain.gain.cancelScheduledValues(t);
        masterGain.gain.setValueAtTime(masterGain.gain.value, t);
        masterGain.gain.linearRampToValueAtTime(target, t + 0.025);
      } catch (_) {
        // Ignore scheduling errors if context closing
      }
    }

    function syncUnlockState() {
      var wasUnlocked = state.unlocked;
      state.unlocked = Boolean(audioCtx && audioCtx.state === "running");
      if (state.unlocked && unlockListenersAttached) {
        detachGlobalUnlockListeners();
      }
      if (wasUnlocked !== state.unlocked) {
        updateStatusBadge();
        dispatchAudioConfig();
      }
    }

    function ensureAudioContext() {
      if (state.destroyed || !state.audioSupported) {
        return null;
      }
      if (!audioCtx) {
        try {
          var Ctor = window.AudioContext || window.webkitAudioContext;
          audioCtx = new Ctor();
          masterGain = audioCtx.createGain();
          masterGain.gain.setValueAtTime(effectiveMasterGain(), audioCtx.currentTime);
          masterGain.connect(audioCtx.destination);
          audioCtx.onstatechange = function () {
            if (!state.destroyed) {
              syncUnlockState();
            }
          };
        } catch (_) {
          state.audioSupported = false;
          audioCtx = null;
          masterGain = null;
          updateStatusBadge();
          return null;
        }
      }
      return audioCtx;
    }

    function unlockAudio() {
      if (state.destroyed) {
        return false;
      }
      var ctx = ensureAudioContext();
      if (!ctx) {
        return false;
      }
      if (ctx.state === "running") {
        syncUnlockState();
        return true;
      }
      try {
        var p = ctx.resume();
        if (p && typeof p.then === "function") {
          p.then(function () {
            if (!state.destroyed) {
              rampMasterGain();
              syncUnlockState();
            }
          }).catch(function () {
            if (!state.destroyed) {
              syncUnlockState();
            }
          });
        } else {
          syncUnlockState();
        }
      } catch (_) {
        // Blocked by autoplay policy; will retry on next gesture
      }
      return ctx.state === "running";
    }

    function onFirstGesture() {
      unlockAudio();
      refreshVoices();
    }

    function attachGlobalUnlockListeners() {
      if (unlockListenersAttached || typeof document === "undefined") {
        return;
      }
      unlockListenersAttached = true;
      document.addEventListener("pointerdown", onFirstGesture, { capture: true, passive: true });
      document.addEventListener("keydown", onFirstGesture, { capture: true, passive: true });
    }

    function detachGlobalUnlockListeners() {
      if (!unlockListenersAttached || typeof document === "undefined") {
        return;
      }
      unlockListenersAttached = false;
      document.removeEventListener("pointerdown", onFirstGesture, { capture: true });
      document.removeEventListener("keydown", onFirstGesture, { capture: true });
    }

    function canPlaySynth() {
      if (state.destroyed || state.mode === "mute" || state.volume <= 0) {
        return false;
      }
      if (!audioCtx || !masterGain || audioCtx.state !== "running") {
        return false;
      }
      return true;
    }

    function scheduleTone(opts) {
      if (!canPlaySynth()) {
        return;
      }
      if (activeNodes.size >= MAX_ACTIVE_VOICES) {
        return;
      }
      var ctx = audioCtx;
      var t0 = ctx.currentTime + (opts.delay || 0);
      var dur = Math.max(0.02, opts.duration || 0.1);
      var attack = Math.min(opts.attack || 0.01, dur * 0.4);
      var release = Math.min(opts.release || 0.03, dur * 0.5);
      var peak = clamp(opts.gain !== undefined ? opts.gain : 0.4, 0.001, 1.0);
      var fStart = clamp(opts.freqStart || 440, 40, 8000);
      var fEnd = opts.freqEnd !== undefined ? clamp(opts.freqEnd, 40, 8000) : fStart;

      try {
        var osc = ctx.createOscillator();
        var env = ctx.createGain();
        var filter = null;

        osc.type = opts.type || "sine";
        osc.frequency.setValueAtTime(fStart, t0);
        if (fEnd !== fStart) {
          osc.frequency.linearRampToValueAtTime(fEnd, t0 + dur);
        }

        env.gain.setValueAtTime(0.0001, t0);
        env.gain.linearRampToValueAtTime(peak, t0 + attack);
        if (t0 + dur - release > t0 + attack) {
          env.gain.setValueAtTime(peak, t0 + dur - release);
        }
        env.gain.linearRampToValueAtTime(0.0001, t0 + dur);

        if (opts.filterFreq) {
          filter = ctx.createBiquadFilter();
          filter.type = opts.filterType || "bandpass";
          filter.frequency.setValueAtTime(opts.filterFreq, t0);
          filter.Q.setValueAtTime(opts.filterQ || 1.8, t0);
          osc.connect(filter);
          filter.connect(env);
        } else {
          osc.connect(env);
        }
        env.connect(masterGain);

        var entry = { osc: osc, env: env, filter: filter, cleaned: false, timer: null };
        var cleanup = function () {
          if (entry.cleaned) {
            return;
          }
          entry.cleaned = true;
          if (entry.timer !== null) {
            clearTimeout(entry.timer);
            entry.timer = null;
          }
          try { osc.disconnect(); } catch (_) {}
          try { env.disconnect(); } catch (_) {}
          if (filter) {
            try { filter.disconnect(); } catch (_) {}
          }
          activeNodes.delete(entry);
        };

        osc.onended = cleanup;
        // Fallback cleanup in case onended is suppressed by an environment
        entry.timer = setTimeout(cleanup, Math.ceil(((opts.delay || 0) + dur + 0.25) * 1000));
        activeNodes.add(entry);

        osc.start(t0);
        osc.stop(t0 + dur + 0.015);
      } catch (_) {
        // Ignore transient Web Audio errors
      }
    }

    // --- 5 Synthesized Motorsport Telemetry Audio Patterns ---

    // 1. Lock-In Chime: harmonic rise 587 Hz -> 880 Hz (180 ms)
    function playLockInChime() {
      scheduleTone({ type: "triangle", freqStart: 587, duration: 0.09, delay: 0.0, gain: 0.34, attack: 0.008, release: 0.025 });
      scheduleTone({ type: "sine", freqStart: 880, duration: 0.105, delay: 0.075, gain: 0.38, attack: 0.008, release: 0.035 });
    }

    // 2. Green Zone Sonar: subtle short ping, pitch 660..988 Hz proportional to ring progress
    function playSonarPing(progressFrac) {
      var p = clamp(progressFrac, 0, 1);
      var freq = 660 + p * (988 - 660);
      scheduleTone({ type: "sine", freqStart: freq, duration: 0.085, delay: 0.0, gain: 0.22, attack: 0.008, release: 0.04 });
    }

    // 3. Zone Exit Blip: discreet downward 440 Hz -> 310 Hz (140 ms)
    function playZoneExitBlip() {
      scheduleTone({ type: "triangle", freqStart: 440, freqEnd: 310, duration: 0.14, delay: 0.0, gain: 0.30, attack: 0.008, release: 0.04 });
    }

    // 4. Sector Complete Chord: major arpeggio 523 / 659 / 784 / 1047 Hz (460 ms)
    function playSectorCompleteChord() {
      var notes = [523, 659, 784, 1047];
      for (var i = 0; i < notes.length; i++) {
        var delay = i * 0.085;
        var dur = Math.max(0.14, 0.46 - delay);
        scheduleTone({
          type: i === 3 ? "sine" : "triangle",
          freqStart: notes[i],
          duration: dur,
          delay: delay,
          gain: 0.26,
          attack: 0.01,
          release: 0.07
        });
      }
    }

    // Compact RAM-saved confirmation chime (659 -> 988 Hz, 210 ms)
    function playRamSavedChime() {
      scheduleTone({ type: "sine", freqStart: 659, duration: 0.095, delay: 0.0, gain: 0.28, attack: 0.008, release: 0.03 });
      scheduleTone({ type: "sine", freqStart: 988, duration: 0.125, delay: 0.085, gain: 0.30, attack: 0.008, release: 0.04 });
    }

    // 5. Critical Safety Klaxon: urgent dual-tone filtered 880 Hz <-> 620 Hz (520 ms)
    function playCriticalKlaxon() {
      var pulses = [880, 620, 880, 620];
      for (var i = 0; i < pulses.length; i++) {
        scheduleTone({
          type: "sawtooth",
          freqStart: pulses[i],
          duration: 0.12,
          delay: i * 0.13,
          gain: 0.46,
          attack: 0.008,
          release: 0.02,
          filterType: "lowpass",
          filterFreq: 1900,
          filterQ: 2.2
        });
      }
    }

    // --- Web Speech API (PT-BR Race Engineer) ---

    function refreshVoices() {
      if (!state.speechSupported) {
        return;
      }
      try {
        var voices = window.speechSynthesis.getVoices();
        if (!voices || !voices.length) {
          return;
        }
        var bestLocalPtBr = null;
        var bestPtBr = null;
        var bestPt = null;
        for (var i = 0; i < voices.length; i++) {
          var v = voices[i];
          var lang = String(v.lang || "").toLowerCase();
          if (lang === "pt-br" || lang === "pt_br") {
            if (v.localService && !bestLocalPtBr) {
              bestLocalPtBr = v;
            }
            if (!bestPtBr) {
              bestPtBr = v;
            }
          } else if (lang.indexOf("pt") === 0 && !bestPt) {
            bestPt = v;
          }
        }
        ptBrVoice = bestLocalPtBr || bestPtBr || bestPt || null;
      } catch (_) {
        ptBrVoice = null;
      }
    }

    function clearSpeechTimers() {
      if (speechWatchdogTimer !== null) {
        clearTimeout(speechWatchdogTimer);
        speechWatchdogTimer = null;
      }
      if (speechDrainTimer !== null) {
        clearTimeout(speechDrainTimer);
        speechDrainTimer = null;
      }
    }

    function cancelSpeechNow() {
      speechGen++;
      clearSpeechTimers();
      isSpeaking = false;
      activeSpeechPrio = PRIO_COACH + 1;
      if (state.speechSupported) {
        try {
          window.speechSynthesis.cancel();
        } catch (_) {
          // Ignore
        }
      }
    }

    function insertIntoQueue(item) {
      // Remove duplicate pending key if present
      for (var i = speechQueue.length - 1; i >= 0; i--) {
        if (item.key && speechQueue[i].key === item.key) {
          speechQueue.splice(i, 1);
        }
      }

      // Enforce P3 queue cap (max 3 coaching items)
      if (item.prio === PRIO_COACH) {
        var p3Count = 0;
        for (var j = 0; j < speechQueue.length; j++) {
          if (speechQueue[j].prio === PRIO_COACH) {
            p3Count++;
          }
        }
        if (p3Count >= MAX_P3_QUEUE_LEN) {
          // Drop oldest P3 item
          for (var k = 0; k < speechQueue.length; k++) {
            if (speechQueue[k].prio === PRIO_COACH) {
              speechQueue.splice(k, 1);
              break;
            }
          }
        }
      }

      // Insert sorted by priority (lower number = higher priority; FIFO within same priority)
      var idx = speechQueue.length;
      for (var p = 0; p < speechQueue.length; p++) {
        if (item.prio < speechQueue[p].prio) {
          idx = p;
          break;
        }
      }
      speechQueue.splice(idx, 0, item);

      // Strict hard cap: queue <= 4 items (evict lowest priority, oldest first)
      while (speechQueue.length > MAX_QUEUE_LEN) {
        var worstIdx = speechQueue.length - 1;
        speechQueue.splice(worstIdx, 1);
      }
    }

    function scheduleDrain(delayMs) {
      if (state.destroyed) {
        return;
      }
      if (speechDrainTimer !== null) {
        clearTimeout(speechDrainTimer);
      }
      speechDrainTimer = setTimeout(function () {
        speechDrainTimer = null;
        drainSpeechQueue();
      }, Math.max(20, delayMs));
    }

    function drainSpeechQueue() {
      if (state.destroyed || isSpeaking || speechQueue.length === 0) {
        return;
      }
      if (state.mode !== "radio" || !state.speechSupported || state.volume <= 0) {
        speechQueue.length = 0;
        return;
      }

      var now = nowMs();
      var next = speechQueue[0];

      // Global minimum interval for P3 coaching
      if (next.prio === PRIO_COACH) {
        var sinceCoach = now - lastCoachSpokeMs;
        if (sinceCoach < COACH_GLOBAL_MIN_INTERVAL_MS) {
          scheduleDrain(COACH_GLOBAL_MIN_INTERVAL_MS - sinceCoach + 20);
          return;
        }
      }

      speechQueue.shift();
      updateCaption(next.text, next.prio === PRIO_CRITICAL);

      try {
        var utt = new window.SpeechSynthesisUtterance(next.text);
        utt.lang = "pt-BR";
        if (ptBrVoice) {
          utt.voice = ptBrVoice;
        }
        utt.volume = clamp(state.volume, 0, 1);
        utt.rate = next.prio === PRIO_CRITICAL ? 1.12 : 1.04;
        utt.pitch = 1.0;

        isSpeaking = true;
        activeSpeechPrio = next.prio;
        var myGen = ++speechGen;

        var finished = false;
        var onDone = function () {
          if (finished || myGen !== speechGen) {
            return;
          }
          finished = true;
          if (speechWatchdogTimer !== null) {
            clearTimeout(speechWatchdogTimer);
            speechWatchdogTimer = null;
          }
          if (next.prio === PRIO_COACH) {
            lastCoachSpokeMs = nowMs();
          }
          isSpeaking = false;
          activeSpeechPrio = PRIO_COACH + 1;
          if (!state.destroyed && speechQueue.length > 0) {
            scheduleDrain(80);
          }
        };

        utt.onend = onDone;
        utt.onerror = onDone;

        // Watchdog against Chromium Linux speechSynthesis stalls
        var watchdogMs = Math.max(4500, next.text.length * 115 + 3000);
        speechWatchdogTimer = setTimeout(function () {
          if (!finished && myGen === speechGen && !state.destroyed) {
            try { window.speechSynthesis.cancel(); } catch (_) {}
            onDone();
          }
        }, watchdogMs);

        window.speechSynthesis.speak(utt);
      } catch (_) {
        isSpeaking = false;
        activeSpeechPrio = PRIO_COACH + 1;
      }
    }

    function speak(text, prioRaw, keyRaw, bypassCooldown) {
      if (state.destroyed) {
        return false;
      }
      var clean = sanitizeText(text);
      if (!clean) {
        return false;
      }
      var prio = parsePrio(prioRaw);
      var key = keyRaw ? "sp:" + String(keyRaw) : "sp:p" + prio + ":" + clean.slice(0, 32);
      var now = nowMs();

      // Always keep caption visible for critical alerts even when muted/beeps
      if (prio === PRIO_CRITICAL) {
        updateCaption(clean, true);
      }

      if (!bypassCooldown) {
        var cdMs = SPEECH_COOLDOWN_BY_PRIO[prio];
        if (isOnCooldown(key, cdMs, now)) {
          return false;
        }
        if (prio === PRIO_COACH && (now - lastCoachSpokeMs) < COACH_GLOBAL_MIN_INTERVAL_MS && isSpeaking) {
          return false;
        }
      }

      // If not in radio mode, record caption for P0/P1/P2 and skip TTS
      if (state.mode !== "radio" || !state.speechSupported || state.volume <= 0) {
        if (prio <= PRIO_DEBUG) {
          updateCaption(clean, prio === PRIO_CRITICAL);
          setCooldown(key, now);
        }
        return false;
      }

      setCooldown(key, now);

      // Preemption rules:
      // P0 interrupts any lower priority (P1..P3) immediately
      // P1 interrupts P3 immediately
      // P3 never interrupts P0..P2
      if (isSpeaking) {
        var shouldInterrupt =
          (prio === PRIO_CRITICAL && activeSpeechPrio > PRIO_CRITICAL) ||
          (prio === PRIO_SAFETY && activeSpeechPrio === PRIO_COACH);
        if (shouldInterrupt) {
          cancelSpeechNow();
        }
      }

      insertIntoQueue({ text: clean, prio: prio, key: key, ts: now });
      drainSpeechQueue();
      return true;
    }

    // --- Event & Telemetry Handlers ---

    function triggerCriticalAlert(alertKey, speechMsg) {
      var now = nowMs();
      var klaxonKey = "klx:" + alertKey;

      // Always display critical text in caption (accessibility + muted safety rule)
      updateCaption(speechMsg, true);

      if (canPlaySynth() && !isOnCooldown(klaxonKey, KLAXON_COOLDOWN_MS, now)) {
        setCooldown(klaxonKey, now);
        playCriticalKlaxon();
      }
      speak(speechMsg, PRIO_CRITICAL, alertKey, false);
    }

    function handleZoneEnter(now) {
      if (inZoneFlag) {
        return;
      }
      inZoneFlag = true;
      zoneEnteredAtMs = now;
      if ((now - lastLockInMs) >= LOCKIN_HYSTERESIS_MS) {
        lastLockInMs = now;
        playLockInChime();
      }
    }

    function handleZoneExit(now) {
      if (!inZoneFlag) {
        return;
      }
      var dwellMs = now - zoneEnteredAtMs;
      inZoneFlag = false;
      if (dwellMs >= EXIT_MIN_DWELL_MS) {
        playZoneExitBlip();
      }
    }

    function handleSectorComplete(sectorId) {
      var sid = Number.isFinite(Number(sectorId)) ? Number(sectorId) : -1;
      var dedupKey = "ev:sec_done:" + sid;
      var now = nowMs();
      if (isOnCooldown(dedupKey, 3000, now)) {
        return;
      }
      setCooldown(dedupKey, now);
      if (sid >= 0 && sid <= 7) {
        knownCompletedSectors.add(sid);
      }

      playSectorCompleteChord();
      var msg =
        sid >= 6
          ? "Excelente! Todos os sete setores concluídos. Mapa pronto para revisão e Burn manual."
          : "Perfeito! Setor " + sid + " concluído. Avançando para o próximo setor.";
      updateCaption(msg, false);
      speak(msg, PRIO_SAFETY, "sector_complete_" + sid, false);
    }

    function handleSectorChange(sectorId, targetZone) {
      var sid = Number.isFinite(Number(sectorId)) ? Number(sectorId) : -1;
      if (sid < 0 || sid > 7) {
        return;
      }
      var dedupKey = "ev:sec_chg:" + sid;
      var now = nowMs();
      if (isOnCooldown(dedupKey, 2500, now)) {
        return;
      }
      setCooldown(dedupKey, now);
      lastSectorId = sid;

      var msg = SECTOR_COACH_PHRASES[sid] || ("Setor " + sid + " selecionado.");
      if (sid === 3 && targetZone && Number.isFinite(Number(targetZone.target_rpm))) {
        var rpmRounded = Math.round(Number(targetZone.target_rpm) / 100) * 100;
        var gearTxt = formatGearSpeech(targetZone.target_gear || "3ª");
        var holdS = Number.isFinite(Number(targetZone.hold_seconds)) ? Math.round(Number(targetZone.hold_seconds)) : 5;
        if (rpmRounded >= 1000) {
          msg =
            "Setor três. Engate " +
            (gearTxt || "terceira marcha") +
            ". Mantenha " +
            rpmRounded +
            " RPM na zona verde por " +
            Math.min(holdS, 30) +
            " segundos.";
        }
      }
      updateCaption(msg, false);
      speak(msg, PRIO_COACH, "sector_change_" + sid, false);
    }

    function handlePersistenceChange(status, rootCauses) {
      var stStr = String(status || "tracking");
      if (stStr === lastPersistenceStatus) {
        return;
      }
      lastPersistenceStatus = stStr;
      var now = nowMs();
      if (stStr === "debug_active") {
        if (!isOnCooldown("ev:debug_active", 4000, now)) {
          setCooldown("ev:debug_active", now);
          var causeTitle = "";
          if (Array.isArray(rootCauses) && rootCauses.length > 0 && rootCauses[0] && rootCauses[0].title) {
            causeTitle = sanitizeText(rootCauses[0].title);
          }
          var msg = causeTitle
            ? "Célula travada. Modo debug ativo. Causa provável: " + causeTitle + "."
            : "Célula travada detectada. Abra o painel de debug para revisar a causa raiz.";
          updateCaption(msg, false);
          speak(msg, PRIO_DEBUG, "persistence_debug_active", false);
        }
      } else if (stStr === "insisting") {
        if (!isOnCooldown("ev:insisting", 5000, now)) {
          setCooldown("ev:insisting", now);
          var insistMsg = "Célula divergindo. Mantenha na zona verde para nova rodada de ajuste.";
          updateCaption(insistMsg, false);
          speak(insistMsg, PRIO_COACH, "persistence_insisting", false);
        }
      }
    }

    function handleRamApplied() {
      var now = nowMs();
      if (isOnCooldown("ev:ram_applied", 3500, now)) {
        return;
      }
      setCooldown("ev:ram_applied", now);
      playRamSavedChime();
      var msg = "Perfeito, mapa salvo em RAM. Mantenha estável para validar.";
      updateCaption(msg, false);
      speak(msg, PRIO_DEBUG, "ram_applied", false);
    }

    function handleBurnDone() {
      var now = nowMs();
      if (isOnCooldown("ev:burn_done", 4000, now)) {
        return;
      }
      setCooldown("ev:burn_done", now);
      playSectorCompleteChord();
      var msg = "Burn manual na EEPROM concluído com segurança.";
      updateCaption(msg, false);
      speak(msg, PRIO_SAFETY, "burn_done", false);
    }

    function handleEcuDisconnect() {
      var now = nowMs();
      disconnectAlertUntilMs = now + DISCONNECT_ALERT_HOLD_MS;
      if (state.criticalKeys.indexOf("ecu_disconnect") === -1) {
        state.criticalKeys.push("ecu_disconnect");
      }
      updateSafetyOverrideBadge();
      triggerCriticalAlert(
        "ecu_disconnect",
        "Atenção! Conexão com a ECU perdida. Verifique o cabo serial."
      );
    }

    function evaluateCriticalAlerts(st, prevConnected, now) {
      var alerts = (st && st.alerts && typeof st.alerts === "object") ? st.alerts : {};
      var latest = (st && st.latest && typeof st.latest === "object") ? st.latest : null;
      var connected = Boolean(st && st.connected);

      if (connected) {
        disconnectAlertUntilMs = 0;
      } else if (prevConnected === true) {
        disconnectAlertUntilMs = now + DISCONNECT_ALERT_HOLD_MS;
      }

      var active = [];
      var messages = {};

      var cltVal = latest && typeof latest.clt === "number" && Number.isFinite(latest.clt) ? latest.clt : null;
      if (alerts.overheat_critical || (cltVal !== null && cltVal >= 103)) {
        active.push("overheat_critical");
        messages.overheat_critical =
          cltVal !== null
            ? "Atenção! Temperatura crítica do motor em " + Math.round(cltVal) + " graus. Alivie o acelerador agora."
            : "Atenção! Temperatura crítica do motor acima de 103 graus. Alivie o acelerador agora.";
      }

      if (alerts.lean_danger && !alerts.cutoff_suppressed) {
        active.push("lean_danger");
        messages.lean_danger = "Alerta crítico! Mistura pobre sob carga. Tire o pé imediatamente.";
      }

      if (latest && latest.knock_active === true) {
        active.push("knock_active");
        messages.knock_active = "Alerta crítico! Detonação detectada. Alivie o acelerador agora.";
      }

      var ramInvalid =
        connected &&
        latest !== null &&
        (typeof latest.free_ram_bytes !== "number" ||
          !Number.isFinite(latest.free_ram_bytes) ||
          latest.free_ram_bytes < 250);
      if (alerts.low_ram || ramInvalid) {
        active.push("low_ram");
        messages.low_ram = "Alerta crítico! Memória livre da ECU abaixo de 250 bytes. Burn bloqueado.";
      }

      if (disconnectAlertUntilMs > now) {
        active.push("ecu_disconnect");
        messages.ecu_disconnect = "Atenção! Conexão com a ECU perdida. Verifique o cabo serial.";
      }

      state.criticalKeys = active;
      updateSafetyOverrideBadge();

      if (active.length > 0) {
        // Trigger klaxon + P0 speech in severity order
        for (var i = 0; i < CRITICAL_SPEECH_ORDER.length; i++) {
          var k = CRITICAL_SPEECH_ORDER[i];
          if (messages[k]) {
            triggerCriticalAlert(k, messages[k]);
          }
        }
      }

      // Non-critical P1 safety warnings (CLT >= 100 C, low/high battery)
      if (!messages.overheat_critical && (alerts.overheat || (cltVal !== null && cltVal >= 100))) {
        var cltMsg =
          cltVal !== null
            ? "Atenção, temperatura alta em " + Math.round(cltVal) + " graus. Reduza a carga."
            : "Atenção, temperatura alta acima de 100 graus. Reduza a carga.";
        speak(cltMsg, PRIO_SAFETY, "overheat_warn", false);
      }

      var battVal = latest && typeof latest.battery_v === "number" && Number.isFinite(latest.battery_v) ? latest.battery_v : null;
      if (alerts.low_batt) {
        var lowBattMsg =
          battVal !== null
            ? "Aviso de bateria baixa em " + battVal.toFixed(1).replace(".", " vírgula ") + " volts."
            : "Aviso de tensão de bateria baixa.";
        speak(lowBattMsg, PRIO_SAFETY, "low_batt", false);
      } else if (alerts.high_batt) {
        var highBattMsg =
          battVal !== null
            ? "Aviso de bateria alta em " + battVal.toFixed(1).replace(".", " vírgula ") + " volts."
            : "Aviso de tensão de bateria alta.";
        speak(highBattMsg, PRIO_SAFETY, "high_batt", false);
      }
    }

    function onTelemetry(ev) {
      if (state.destroyed || !ev || !ev.detail || typeof ev.detail !== "object") {
        return;
      }
      var st = ev.detail.state;
      if (!st || typeof st !== "object") {
        return;
      }
      var prevConnected = Boolean(ev.detail.prevConnected);
      var now = nowMs();

      // Safety alerts ALWAYS evaluate regardless of Auto-Tuner ON/OFF state
      evaluateCriticalAlerts(st, prevConnected, now);

      var autotunerOn = typeof st.autotuner_enabled === "boolean" ? st.autotuner_enabled : true;
      state.autotunerEnabled = autotunerOn;

      var missions = st.missions && typeof st.missions === "object" ? st.missions : null;
      var tzone = missions && missions.target_zone && typeof missions.target_zone === "object" ? missions.target_zone : null;
      var activeCell = missions && missions.active_cell && typeof missions.active_cell === "object" ? missions.active_cell : null;
      var persistence = missions && missions.persistence && typeof missions.persistence === "object" ? missions.persistence : null;

      var inZone = Boolean(activeCell && activeCell.in_target_zone);
      var curSector = missions && Number.isFinite(Number(missions.current_sector)) ? Number(missions.current_sector) : null;
      var completedArr = missions && Array.isArray(missions.completed_sectors) ? missions.completed_sectors : [];
      var streakRaw = missions && Number.isFinite(Number(missions.streak_sec))
        ? Number(missions.streak_sec)
        : (missions && missions.gamification && Number.isFinite(Number(missions.gamification.streak_sec))
          ? Number(missions.gamification.streak_sec)
          : 0);
      var syncScore = missions && Number.isFinite(Number(missions.sync_score))
        ? Number(missions.sync_score)
        : (missions && missions.gamification && Number.isFinite(Number(missions.gamification.sync_score))
          ? Number(missions.gamification.sync_score)
          : 0);
      var persStatus = persistence && persistence.status ? String(persistence.status) : "tracking";
      var ramWrites = Number.isFinite(Number(st.ram_write_count)) ? Number(st.ram_write_count) : null;
      var burns = Number.isFinite(Number(st.burn_count)) ? Number(st.burn_count) : null;

      // Seed baseline silently on first packet so page refresh does not trigger stale celebrations
      if (!hasBaseline) {
        hasBaseline = true;
        if (inZone && !inZoneFlag) {
          zoneEnteredAtMs = now;
        }
        inZoneFlag = inZone;
        lastSectorId = curSector;
        lastPersistenceStatus = persStatus;
        lastStreakSec = streakRaw;
        lastRamWriteCount = ramWrites;
        lastBurnCount = burns;
        for (var b = 0; b < completedArr.length; b++) {
          var bId = Number(completedArr[b]);
          if (Number.isFinite(bId)) {
            knownCompletedSectors.add(bId);
          }
        }
        return;
      }

      // When Auto-Tuner is OFF (Monitoring Mode), keep baseline synced silently and suppress coaching speech/sonar,
      // while still confirming explicit manual RAM writes & manual EEPROM burns.
      if (!autotunerOn) {
        inZoneFlag = inZone;
        lastSectorId = curSector;
        lastPersistenceStatus = persStatus;
        lastStreakSec = streakRaw;
        knownCompletedSectors.clear();
        for (var mc = 0; mc < completedArr.length; mc++) {
          var mcid = Number(completedArr[mc]);
          if (Number.isFinite(mcid)) {
            knownCompletedSectors.add(mcid);
          }
        }
        if (ramWrites !== null && lastRamWriteCount !== null && ramWrites > lastRamWriteCount) {
          handleRamApplied();
        }
        lastRamWriteCount = ramWrites;
        if (burns !== null && lastBurnCount !== null && burns > lastBurnCount) {
          handleBurnDone();
        }
        lastBurnCount = burns;
        return;
      }

      // 1. Target Zone transitions & Sonar
      if (inZone && !inZoneFlag) {
        handleZoneEnter(now);
      } else if (!inZone && inZoneFlag) {
        handleZoneExit(now);
      }

      if (inZone && syncScore >= 70) {
        if ((now - lastSonarMs) >= SONAR_INTERVAL_MS && (now - lastLockInMs) >= SONAR_POST_LOCKIN_GUARD_MS) {
          var progressFrac = 0;
          if (
            tzone &&
            Number.isFinite(Number(tzone.hold_progress_sec)) &&
            Number.isFinite(Number(tzone.hold_seconds)) &&
            Number(tzone.hold_seconds) > 0
          ) {
            progressFrac = clamp(Number(tzone.hold_progress_sec) / Number(tzone.hold_seconds), 0, 1);
          } else if (missions && Number.isFinite(Number(missions.progress_pct))) {
            progressFrac = clamp(Number(missions.progress_pct) / 100, 0, 1);
          }
          lastSonarMs = now;
          playSonarPing(progressFrac);
        }
      }

      // 2. Completed sectors growth (and sync resets so re-completed sectors chime again)
      var currentCompletedSet = new Set();
      var newlyCompleted = null;
      for (var c = 0; c < completedArr.length; c++) {
        var cid = Number(completedArr[c]);
        if (Number.isFinite(cid)) {
          currentCompletedSet.add(cid);
          if (!knownCompletedSectors.has(cid)) {
            knownCompletedSectors.add(cid);
            newlyCompleted = cid;
          }
        }
      }
      knownCompletedSectors.forEach(function (existingId) {
        if (!currentCompletedSet.has(existingId)) {
          knownCompletedSectors.delete(existingId);
        }
      });
      if (newlyCompleted !== null) {
        handleSectorComplete(newlyCompleted);
      }

      // 3. Sector change
      if (curSector !== null && lastSectorId !== null && curSector !== lastSectorId) {
        handleSectorChange(curSector, tzone);
      } else if (curSector !== null && lastSectorId === null) {
        lastSectorId = curSector;
      }

      // 4. Persistence transitions (insisting / debug_active)
      if (persStatus !== lastPersistenceStatus) {
        handlePersistenceChange(persStatus, missions ? missions.root_causes : null);
      }

      // 5. Streak milestones (10 s and 15 s)
      if (streakRaw >= 15 && lastStreakSec < 15) {
        speak("Combo máximo! Quinze segundos travado na zona verde.", PRIO_COACH, "streak_15", false);
      } else if (streakRaw >= 10 && lastStreakSec < 10) {
        speak("Ótima estabilidade! Dez segundos na zona verde.", PRIO_COACH, "streak_10", false);
      }
      lastStreakSec = streakRaw;

      // 6. RAM apply / Burn counter transitions
      if (ramWrites !== null && lastRamWriteCount !== null && ramWrites > lastRamWriteCount) {
        handleRamApplied();
      }
      lastRamWriteCount = ramWrites;

      if (burns !== null && lastBurnCount !== null && burns > lastBurnCount) {
        handleBurnDone();
      }
      lastBurnCount = burns;
    }

    function onMissionEvent(ev) {
      if (state.destroyed || !ev || !ev.detail || typeof ev.detail !== "object") {
        return;
      }
      var kind = String(ev.detail.kind || "");
      var sectorId = ev.detail.sectorId;
      var payload = (ev.detail.payload && typeof ev.detail.payload === "object") ? ev.detail.payload : {};
      var now = nowMs();
      var coachAllowed = state.autotunerEnabled !== false;

      if (kind === "zone_enter") {
        if (coachAllowed) handleZoneEnter(now);
      } else if (kind === "zone_exit") {
        if (coachAllowed) handleZoneExit(now);
      } else if (kind === "sector_complete") {
        if (coachAllowed) handleSectorComplete(sectorId);
      } else if (kind === "sector_change") {
        if (coachAllowed) handleSectorChange(sectorId, payload.target_zone || payload);
      } else if (kind === "persistence_change") {
        if (coachAllowed) handlePersistenceChange(payload.status || payload.persistence_status, payload.root_causes);
      } else if (kind === "ram_applied") {
        handleRamApplied();
      } else if (kind === "burn_done") {
        handleBurnDone();
      } else if (kind === "ecu_disconnect") {
        handleEcuDisconnect();
      }
    }

    // --- Public API Methods ---

    function setMode(mode) {
      if (state.destroyed || typeof mode !== "string" || !VALID_MODES[mode]) {
        return state.mode;
      }
      state.mode = mode;
      if (mode !== "radio") {
        speechQueue.length = 0;
        cancelSpeechNow();
      }
      if (mode !== "mute") {
        unlockAudio();
      }
      rampMasterGain();
      saveConfig();
      syncDomControls();
      dispatchAudioConfig();
      return state.mode;
    }

    function setVolume(vol) {
      if (state.destroyed) {
        return state.volume;
      }
      var num = Number(vol);
      if (!Number.isFinite(num)) {
        return state.volume;
      }
      state.volume = clamp(num, 0, 1);
      rampMasterGain();
      saveConfig();
      syncDomControls();
      dispatchAudioConfig();
      return state.volume;
    }

    function testSound() {
      if (state.destroyed) {
        return false;
      }
      unlockAudio();
      refreshVoices();

      if (state.mode === "mute") {
        updateCaption("Áudio desbloqueado. Modo Mudo ativo — selecione Bips ou Rádio para ouvir.", false);
        syncDomControls();
        return false;
      }

      if (state.volume <= 0) {
        updateCaption("Volume em 0% — aumente o controle deslizante para ouvir o teste.", false);
        syncDomControls();
        return false;
      }

      // If AudioContext is resuming asynchronously, play shortly after resume too
      var runTest = function () {
        if (state.destroyed || state.mode === "mute") {
          return;
        }
        playLockInChime();
        if (state.mode === "radio") {
          var phrase = "Rádio do engenheiro ativo. Telemetria M52 pronta para calibração.";
          updateCaption(phrase, false);
          speak(phrase, PRIO_SAFETY, "audio_test_phrase", true);
        } else {
          updateCaption("Teste de telemetria sonora (Só Bips) concluído.", false);
        }
      };

      if (audioCtx && audioCtx.state === "running") {
        runTest();
      } else if (audioCtx && typeof audioCtx.resume === "function") {
        try {
          audioCtx.resume().then(function () {
            if (!state.destroyed) {
              rampMasterGain();
              syncUnlockState();
              runTest();
            }
          }).catch(function () {
            if (!state.destroyed && state.mode === "radio") {
              runTest();
            }
          });
        } catch (_) {
          runTest();
        }
      } else {
        runTest();
      }
      return true;
    }

    function getState() {
      return {
        mode: state.mode,
        volume: state.volume,
        unlocked: state.unlocked,
        audioSupported: state.audioSupported,
        speechSupported: state.speechSupported,
        criticalActive: state.criticalKeys.length > 0,
        criticalKeys: state.criticalKeys.slice(),
        queueLength: speechQueue.length,
        lastCaption: state.lastCaption,
        destroyed: state.destroyed
      };
    }

    function destroy() {
      if (state.destroyed) {
        return;
      }
      state.destroyed = true;
      detachGlobalUnlockListeners();
      cancelSpeechNow();
      speechQueue.length = 0;
      cooldowns.clear();

      for (var i = 0; i < boundListeners.length; i++) {
        var b = boundListeners[i];
        try {
          b.target.removeEventListener(b.type, b.fn, b.opts);
        } catch (_) {}
      }
      boundListeners.length = 0;

      activeNodes.forEach(function (entry) {
        if (entry.timer !== null) {
          clearTimeout(entry.timer);
        }
        try { entry.osc.stop(); } catch (_) {}
        try { entry.osc.disconnect(); } catch (_) {}
        try { entry.env.disconnect(); } catch (_) {}
        if (entry.filter) {
          try { entry.filter.disconnect(); } catch (_) {}
        }
      });
      activeNodes.clear();

      if (audioCtx) {
        try {
          audioCtx.onstatechange = null;
          if (typeof audioCtx.close === "function") {
            var cp = audioCtx.close();
            if (cp && typeof cp.catch === "function") {
              cp.catch(function () {});
            }
          }
        } catch (_) {}
        audioCtx = null;
        masterGain = null;
      }
      state.unlocked = false;
    }

    function bindDom() {
      if (typeof document === "undefined") {
        return;
      }
      dom.bar = document.getElementById("audio-control-bar");
      dom.modeGroup = document.getElementById("audio-mode-group");
      dom.btnMute = document.getElementById("btn-audio-mute");
      dom.btnBeeps = document.getElementById("btn-audio-beeps");
      dom.btnRadio = document.getElementById("btn-audio-radio");
      dom.volSlider = document.getElementById("audio-volume-slider");
      dom.volVal = document.getElementById("audio-volume-val");
      dom.btnTest = document.getElementById("btn-audio-test");
      dom.statusBadge = document.getElementById("audio-status-badge");
      dom.overrideBadge = document.getElementById("audio-safety-override-badge");
      dom.caption = document.getElementById("audio-radio-caption");

      var modeButtons = [
        [dom.btnMute, "mute"],
        [dom.btnBeeps, "beeps"],
        [dom.btnRadio, "radio"]
      ];
      for (var i = 0; i < modeButtons.length; i++) {
        (function (btn, targetMode) {
          if (!btn) {
            return;
          }
          addTrackedListener(btn, "click", function () {
            setMode(targetMode);
          });
        })(modeButtons[i][0], modeButtons[i][1]);
      }

      if (dom.volSlider) {
        addTrackedListener(dom.volSlider, "input", function () {
          unlockAudio();
          var rawVal = Number(dom.volSlider.value);
          if (Number.isFinite(rawVal)) {
            setVolume(clamp(rawVal / 100, 0, 1));
          }
        });
      }

      if (dom.btnTest) {
        addTrackedListener(dom.btnTest, "click", function () {
          testSound();
        });
      }

      if (dom.overrideBadge) {
        var activateBeepsOnEmergency = function () {
          setMode("beeps");
          // Immediately play klaxon once if an emergency is still active
          if (state.criticalKeys.length > 0) {
            var replayKlaxon = function () {
              if (!state.destroyed && state.mode !== "mute" && state.criticalKeys.length > 0) {
                playCriticalKlaxon();
              }
            };
            if (audioCtx && audioCtx.state === "running") {
              replayKlaxon();
            } else if (audioCtx && typeof audioCtx.resume === "function") {
              try {
                audioCtx.resume().then(function () {
                  if (!state.destroyed) {
                    rampMasterGain();
                    syncUnlockState();
                    replayKlaxon();
                  }
                }).catch(function () {});
              } catch (_) {}
            }
          }
        };
        addTrackedListener(dom.overrideBadge, "click", activateBeepsOnEmergency);
        addTrackedListener(dom.overrideBadge, "keydown", function (ev) {
          if (ev && (ev.key === "Enter" || ev.key === " ")) {
            ev.preventDefault();
            activateBeepsOnEmergency();
          }
        });
      }
    }

    function init() {
      loadConfig();
      bindDom();
      syncDomControls();
      refreshVoices();

      if (state.speechSupported && typeof window.speechSynthesis.addEventListener === "function") {
        addTrackedListener(window.speechSynthesis, "voiceschanged", refreshVoices);
      }

      if (typeof window !== "undefined") {
        addTrackedListener(window, "cockpit:telemetry", onTelemetry);
        addTrackedListener(window, "cockpit:mission-event", onMissionEvent);
      }

      attachGlobalUnlockListeners();
      dispatchAudioConfig();
    }

    return {
      init: init,
      api: {
        setMode: setMode,
        setVolume: setVolume,
        testSound: testSound,
        speak: function (text, prio, key) {
          return speak(text, prio, key, false);
        },
        getState: getState,
        destroy: destroy
      }
    };
  }

  var engine = createEngine();

  if (typeof window !== "undefined") {
    window.M52Cockpit = window.M52Cockpit || {};
    if (window.M52Cockpit.audio && typeof window.M52Cockpit.audio.destroy === "function") {
      try { window.M52Cockpit.audio.destroy(); } catch (_) {}
    }
    window.M52Cockpit.audio = engine.api;
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", function () {
        engine.init();
      }, { once: true });
    } else {
      engine.init();
    }
  } else {
    engine.init();
  }
})();
