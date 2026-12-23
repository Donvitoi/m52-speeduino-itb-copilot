#!/usr/bin/env python3
"""
m52_copilot_engine.py (v3)
Motor do "M52 Virtual Tuner Co-Pilot" + Super-AutoTune para BMW E36 M52B28 ITB (Speeduino 202501.7).

Novidades da v2:
  - Limites exatos do carro (escape com catalisador): Soft 6650 RPM, Hard 6800 RPM (Fuel Cut, Histerese 120 RPM), CLT > 100 C, pobre > 65% Load.
  - Regra rigorosa anti-falso-alarme de Cutoff / DFCO (suprime alerta de mistura pobre durante
    TPS < 2%, PW == 0, DFCO ativo, alivio brusco TPSdot < -25%/s e janela de 650 ms pos-alivio).
  - Pronto para operar em Modo 2 (Padrao: Standalone Super-AutoTune gravando em RAM) ou
    Modo 1 (Proxy TCP transparente com TunerStudio).

Uso:
  python3 copilot/m52_copilot_engine.py --demo
  python3 copilot/m52_copilot_engine.py --csv caminho/do/log.csv
"""

from __future__ import annotations

import argparse
import copy
import csv
import math
import platform
import shutil
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple

try:
    from copilot.m52_multitable_optimizer import MultiTableOptimizer
    from copilot.m52_calibration_missions import CalibrationMissionManager
except ImportError:
    from m52_multitable_optimizer import MultiTableOptimizer
    from m52_calibration_missions import CalibrationMissionManager


@dataclass
class TelemetrySample:
    t_sec: float
    rpm: float
    map_kpa: float
    baro_kpa: float
    tps: float
    afr: float
    afr_target: float
    clt: float
    iat: float
    load: float
    ve_current: float
    pw_ms: float = 2.5           # Pulse width (ms); <= 0.1 indica DFCO/cutoff ativo
    dfco_active: bool = False    # Flag de DFCO / overrun fuel cut
    ego_corr: float = 100.0
    accel_enrich: float = 100.0
    vvt_duty: float = 0.0
    battery_v: float = 13.8
    tps_dot: float = 0.0
    map_dot: float = 0.0
    rpm_dot: float = 0.0
    soft_limit_active: bool = False
    hard_limit_active: bool = False
    tps_adc: int = 0
    reset_prevent_active: bool = False
    has_sync: bool = True
    advance_deg: float = 16.0
    ign_load: float = 0.0
    knock_count: int = 0
    knock_retard: float = 0.0
    knock_active: bool = False
    m52_itb_load: float = 0.0
    m52_charge_temp: float = 0.0
    m52_xtau_corr_pct: float = 0.0
    m52_status_flags: int = 0
    free_ram_bytes: int = 750


@dataclass
class EngineConfig:
    rpm_bins: List[float] = field(default_factory=lambda: [
        500, 800, 1100, 1400, 1800, 2200, 2600, 3000,
        3500, 4000, 4500, 5000, 5500, 6000, 6500, 6800
    ])
    load_bins: List[float] = field(default_factory=lambda: [
        15, 20, 25, 30, 35, 40, 45, 50,
        56, 62, 68, 75, 82, 88, 94, 100
    ])
    delay_rpm: List[float] = field(default_factory=lambda: [800, 1500, 2500, 3500, 5000, 6800])
    delay_sec: List[float] = field(default_factory=lambda: [0.48, 0.32, 0.22, 0.16, 0.12, 0.09])
    # Limites de seguranca M52B28 (Bloco B.3)
    soft_limit_rpm: float = 6650.0
    max_guided_rpm: float = 6800.0
    rev_hysteresis_rpm: float = 120.0
    rev_cut_mode: str = 'Fuel Only (Catalyst-Safe)'
    max_clt_alert_c: float = 100.0
    critical_clt_alert_c: float = 103.0
    min_battery_v: float = 12.2
    critical_idle_battery_v: float = 11.5
    max_battery_v: float = 15.2
    min_free_ram_bytes: int = 250
    lean_alert_load_min: float = 65.0
    lean_alert_delta_afr: float = 1.1
    lean_alert_max_afr: float = 19.5
    cutoff_holdoff_sec: float = 0.65  # Bloqueia alarme pobre por 650 ms apos cutoff/alivio
    # Filtros de regime permanente
    min_clt_c: float = 75.0
    max_abs_tps_dot: float = 8.0
    max_abs_map_dot: float = 25.0
    max_abs_rpm_dot: float = 350.0
    min_valid_afr: float = 10.2
    max_valid_afr: float = 17.0
    min_samples_cell: int = 20
    max_ve_delta_pct: float = 8.0     # Trava de seguranca em RAM: +/-8% por sessao
    max_converged_afr_err: float = 0.35
    max_converged_ve_delta_pct: float = 2.5
    itb_baro_ratio: float = 0.90


PHASE_SPECS: Dict[int, Dict[str, Any]] = {
    1: {
        "title": "Pré-voo e Aquecimento",
        "target_window": "Lenta estacionária | CLT >= 75 °C | Validar TPS 0..100% e Baro",
        "instruction": "Aguarde o motor atingir 75 °C de água em marcha lenta. Aproveite para confirmar o Baro (~91 kPa em SP) e que o CLT sobe suave.",
        "req_dwell_sec": 5.0,
        "req_cells": 0,
        "load_range": (0.0, 120.0),
        "rpm_range": (400.0, 3000.0),
    },
    2: {
        "title": "Marcha Lenta Estacionária",
        "target_window": "550–1200 RPM | TPS < 1.5% | Carga 15–50% | Alvo ~14.7 AFR",
        "instruction": "Não toque no acelerador. Mantenha o motor estável em marcha lenta até validar 15s contínuos dentro da tolerância (±0.35 AFR e ΔVE <= 2.5%).",
        "req_dwell_sec": 15.0,
        "req_cells": 1,
        "load_range": (15.0, 50.0),
        "rpm_range": (500.0, 1200.0),
    },
    3: {
        "title": "Patamar em Neutro (2000 / 3000 RPM)",
        "target_window": "1600–3600 RPM | Carga 15–50% | Segurar pé firme 10s em 2000 e 10s em 3000 RPM",
        "instruction": "Ainda parado em neutro, acelere suavemente até ~2000 RPM por 10s e depois ~3000 RPM por 10s (RPMdot < 350/s) para validar a transição fora da lenta.",
        "req_dwell_sec": 20.0,
        "req_cells": 2,
        "load_range": (15.0, 50.0),
        "rpm_range": (1600.0, 3600.0),
    },
    4: {
        "title": "Cruzeiro Suave & Switchpoint ITB",
        "target_window": "1800–4600 RPM | Carga 26–68% | 3ª/4ª marcha constante + leve subida",
        "instruction": "Rode em 3ª marcha suave mantendo aceleração firme (TPS estável) entre 2000 e 4500 RPM por 30s acumulados até mapear 5 células e identificar o switchpoint ~90% Baro.",
        "req_dwell_sec": 30.0,
        "req_cells": 5,
        "load_range": (26.0, 68.0),
        "rpm_range": (1800.0, 4600.0),
    },
    5: {
        "title": "Carga Média/Alta & WOT (Catalisador Seguro)",
        "target_window": "2500–6500 RPM | Carga 62–106% | Puxadas progressivas em 3ª marcha",
        "instruction": "Em subida livre de 3ª marcha, faça puxadas progressivas até 6400 RPM (corte seguro em 6650/6800 Fuel Only) acumulando 25s e >= 4 células convergidas.",
        "req_dwell_sec": 25.0,
        "req_cells": 4,
        "load_range": (62.0, 108.0),
        "rpm_range": (2500.0, 6800.0),
    },
    6: {
        "title": "Transientes X-Tau (Tip-In / Tip-Out)",
        "target_window": "> 1800 RPM | TPSdot > 40%/s e alívios rápidos | >= 3 eventos cada",
        "instruction": "Com a VE já convergida, dê 3 pisadas rápidas curtas e 3 alívios em 2ª marcha para medir erro de filme na parede (X-Tau) antes de gravar EEPROM manual.",
        "req_dwell_sec": 10.0,
        "req_cells": 0,
        "load_range": (20.0, 108.0),
        "rpm_range": (1500.0, 6500.0),
    },
}


def _sample_is_finite(s: TelemetrySample) -> bool:
    isfinite = math.isfinite
    try:
        vals = (
            s.t_sec, s.rpm, s.map_kpa, s.baro_kpa, s.tps, s.afr, s.afr_target,
            s.clt, s.iat, s.load, s.ve_current, s.pw_ms, s.ego_corr,
            s.accel_enrich, s.vvt_duty, s.battery_v, s.tps_dot, s.map_dot,
            s.rpm_dot, s.advance_deg, s.ign_load, s.knock_retard,
            s.m52_itb_load, s.m52_charge_temp, s.m52_xtau_corr_pct,
            s.free_ram_bytes, s.tps_adc, s.knock_count, s.m52_status_flags,
        )
        for v in vals:
            if type(v) is bool or not isfinite(v):
                return False
        return True
    except (TypeError, AttributeError):
        return False


def interp1d(x: float, xs: List[float], ys: List[float]) -> float:
    if not xs or not ys or len(xs) != len(ys) or isinstance(x, bool) or not math.isfinite(x):
        raise ValueError("interp1d requires non-empty matching bins and finite x")
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(len(xs) - 1):
        if x <= xs[i + 1]:
            span = xs[i + 1] - xs[i]
            if span <= 0:
                return ys[i]
            return ys[i] + ((x - xs[i]) / span) * (ys[i + 1] - ys[i])
    return ys[-1]


def find_bracket(val: float, bins: List[float]) -> Tuple[int, int, float]:
    if not bins or isinstance(val, bool) or not math.isfinite(val):
        raise ValueError("find_bracket requires non-empty bins and finite val")
    if val <= bins[0]:
        return 0, 0, 0.0
    if val >= bins[-1]:
        n = len(bins) - 1
        return n, n, 0.0
    for i in range(len(bins) - 1):
        if val <= bins[i + 1]:
            span = bins[i + 1] - bins[i]
            return i, i + 1, ((val - bins[i]) / span) if span > 0 else 0.0
    n = len(bins) - 1
    return n, n, 0.0


class VoiceCoach:
    def __init__(self, enabled: bool = False, voice: str = "Luciana", rate: int = 195):
        self.enabled = False
        self.voice = voice
        self.rate = rate
        self._last_spoken: Dict[str, float] = {}
        self.transcript: Deque[Tuple[float, str, str]] = deque(maxlen=200)
        self.alert_keys: Deque[str] = deque(maxlen=200)
        self.set_enabled(enabled)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled and (platform.system() == "Darwin") and (shutil.which("say") is not None)

    def speak(self, key: str, text: str, now_sec: float, cooldown_sec: float = 12.0, priority: bool = False):
        if isinstance(now_sec, bool) or not math.isfinite(now_sec):
            return
        last = self._last_spoken.get(key)
        if last is not None and 0.0 <= (now_sec - last) < cooldown_sec:
            return
        if key in self._last_spoken:
            del self._last_spoken[key]
        self._last_spoken[key] = now_sec
        while len(self._last_spoken) > 256:
            self._last_spoken.pop(next(iter(self._last_spoken)))
        tag = "ALERTA" if priority else "CO-PILOTO"
        self.transcript.append((now_sec, tag, text))
        if priority:
            self.alert_keys.append(key)
        print(f"[{now_sec:6.1f}s] [{tag}] {text}")
        if self.enabled:
            try:
                if priority:
                    subprocess.run(["killall", "say"], stderr=subprocess.DEVNULL)
                subprocess.Popen(["say", "-v", self.voice, "-r", str(self.rate), text])
            except Exception:
                pass


class M52TunerCoPilot:
    def __init__(self, cfg: Optional[EngineConfig] = None, voice_enabled: bool = False):
        self.cfg = cfg or EngineConfig()
        self.voice = VoiceCoach(enabled=voice_enabled)
        self.history: Deque[TelemetrySample] = deque(maxlen=400)
        self.prev_sample: Optional[TelemetrySample] = None
        self.last_cutoff_t: float = -10.0

        n_load = len(self.cfg.load_bins)
        n_rpm = len(self.cfg.rpm_bins)
        self.weight_sum: List[List[float]] = [[0.0] * n_rpm for _ in range(n_load)]
        self.ratio_wsum: List[List[float]] = [[0.0] * n_rpm for _ in range(n_load)]
        self.sample_cnt: List[List[int]] = [[0] * n_rpm for _ in range(n_load)]

        self.itb_rpm_buckets = [800, 1500, 2500, 4000, 5500, 6800]
        self.itb_switch_hits: Dict[int, Deque[float]] = {r: deque(maxlen=500) for r in self.itb_rpm_buckets}
        self.pending_transients: Deque[Dict] = deque(maxlen=200)
        self.tipin_errors: Deque[float] = deque(maxlen=500)
        self.tipout_errors: Deque[float] = deque(maxlen=500)
        self.heat_soak_points: Deque[Tuple[float, float]] = deque(maxlen=2000)
        self.idle_rpms: Deque[float] = deque(maxlen=2000)
        self.vanos_low_tps_hits: int = 0
        self.phase: int = 1
        self.phase_substep: str = "collect"  # collect | apply_ram | validate | done
        self.phase_dwell_sec: Dict[int, float] = {i: 0.0 for i in range(1, 7)}
        self.phase_validated: Dict[int, bool] = {i: False for i in range(1, 7)}
        self.phase_afr_errs: Dict[int, Deque[float]] = {i: deque(maxlen=250) for i in range(1, 7)}
        self.last_gate_ok: bool = False
        self.last_gate_reason: str = "Aguardando telemetria"
        self.last_sample: Optional[TelemetrySample] = None
        self.in_cutoff_suppression: bool = False
        self.active_cell: Optional[Tuple[int, int]] = None
        self.base_ve_table: List[List[int]] = [
            [int(min(130, max(28, 34 + li * 4.5 + ri * 1.4))) for ri in range(n_rpm)]
            for li in range(n_load)
        ]
        self.current_ve_table: List[List[int]] = copy.deepcopy(self.base_ve_table)
        self.ve_snapshots: List[Dict[str, Any]] = []
        self.last_ram_apply_ts: Optional[float] = None
        self.last_burn_ts: Optional[float] = None
        self.dropped_invalid_samples: int = 0
        self._rev_cut_latched: bool = False
        self._last_lean_danger: bool = False
        self.ecu_signature: str = ""
        self.multitable = MultiTableOptimizer()
        self.missions = CalibrationMissionManager()

    def set_ecu_meta(self, ecu_signature: str, page15_writable: bool) -> None:
        self.ecu_signature = str(ecu_signature or "")
        self.missions.set_ecu_meta(self.ecu_signature, bool(page15_writable))

    def load_ve_table(
        self,
        table: List[List[int]],
        rpm_bins: Optional[List[float]] = None,
        load_bins: Optional[List[float]] = None,
    ) -> None:
        if len(table) != 16 or any(len(r) != 16 for r in table):
            raise ValueError("VE table must be 16x16")
        parsed_table: List[List[int]] = []
        for row in table:
            prow: List[int] = []
            for x in row:
                if isinstance(x, bool):
                    raise ValueError("VE cell must be numeric, not bool")
                fv = float(x)
                if not math.isfinite(fv):
                    raise ValueError(f"VE cell must be finite, got {x!r}")
                prow.append(max(1, min(255, int(round(fv)))))
            parsed_table.append(prow)
        if rpm_bins is not None and len(rpm_bins) == 16:
            new_rpm = []
            for x in rpm_bins:
                if isinstance(x, bool) or not math.isfinite(float(x)):
                    raise ValueError(f"rpm_bins must be finite, got {x!r}")
                new_rpm.append(float(x))
            self.cfg.rpm_bins = new_rpm
        if load_bins is not None and len(load_bins) == 16:
            new_load = []
            for x in load_bins:
                if isinstance(x, bool) or not math.isfinite(float(x)):
                    raise ValueError(f"load_bins must be finite, got {x!r}")
                new_load.append(float(x))
            self.cfg.load_bins = new_load
        self.base_ve_table = parsed_table
        self.current_ve_table = copy.deepcopy(self.base_ve_table)
        self.ve_snapshots = [{
            "ts": time.time(),
            "label": "ECU Baseline",
            "table": copy.deepcopy(self.base_ve_table),
            "base_table": copy.deepcopy(self.base_ve_table),
        }]

    def push_snapshot(self, label: str = "Snapshot Manual") -> Dict[str, Any]:
        snap = {
            "ts": time.time(),
            "label": label,
            "table": copy.deepcopy(self.current_ve_table),
            "base_table": copy.deepcopy(self.base_ve_table),
        }
        self.ve_snapshots.append(snap)
        if len(self.ve_snapshots) > 25:
            self.ve_snapshots.pop(1)
        return {"ts": snap["ts"], "label": label, "count": len(self.ve_snapshots)}

    def undo_ve(self) -> List[List[int]]:
        old_base = [row[:] for row in self.base_ve_table]
        if len(self.ve_snapshots) > 1:
            snap = self.ve_snapshots.pop()
            self.current_ve_table = copy.deepcopy(snap["table"])
            if "base_table" in snap:
                self.base_ve_table = copy.deepcopy(snap["base_table"])
        elif len(self.ve_snapshots) == 1:
            snap = self.ve_snapshots[0]
            self.current_ve_table = copy.deepcopy(snap["table"])
            if "base_table" in snap:
                self.base_ve_table = copy.deepcopy(snap["base_table"])
        else:
            self.current_ve_table = copy.deepcopy(self.base_ve_table)
        for li in range(len(self.base_ve_table)):
            for ri in range(len(self.base_ve_table[li])):
                if self.base_ve_table[li][ri] != old_base[li][ri]:
                    self.weight_sum[li][ri] = 0.0
                    self.ratio_wsum[li][ri] = 0.0
                    self.sample_cnt[li][ri] = 0
        return copy.deepcopy(self.current_ve_table)

    def _compute_derivatives(self, s: TelemetrySample):
        if self.prev_sample is not None:
            dt = s.t_sec - self.prev_sample.t_sec
            if 0.005 <= dt <= 1.0:
                if s.tps_dot == 0.0:
                    s.tps_dot = (s.tps - self.prev_sample.tps) / dt
                if s.map_dot == 0.0:
                    s.map_dot = (s.map_kpa - self.prev_sample.map_kpa) / dt
                if s.rpm_dot == 0.0:
                    s.rpm_dot = (s.rpm - self.prev_sample.rpm) / dt
        self.prev_sample = s

    def _is_cutoff_or_lift(self, s: TelemetrySample) -> bool:
        in_rev_hyst = self._rev_cut_latched and (s.rpm >= (self.cfg.soft_limit_rpm - self.cfg.rev_hysteresis_rpm))
        return (
            bool(s.dfco_active)
            or (not bool(s.has_sync))
            or (s.pw_ms <= 0.15)
            or (s.tps < 2.0 and s.rpm > 1300.0)
            or (s.tps_dot < -25.0)
            or (s.map_dot < -80.0)
            or (s.rpm_dot < -400.0 and s.tps < 5.0)
            or bool(s.soft_limit_active)
            or bool(s.hard_limit_active)
            or (s.rpm >= self.cfg.soft_limit_rpm)
            or in_rev_hyst
        )

    def _find_delayed_event(self, now_sec: float, delay_sec: float) -> Optional[TelemetrySample]:
        target_t = now_sec - delay_sec
        best = None
        best_err = 1e9
        for item in reversed(self.history):
            err = abs(item.t_sec - target_t)
            if err < best_err:
                best_err = err
                best = item
            if item.t_sec < target_t - 0.15:
                break
        if best is not None and best_err <= 0.12:
            return best
        return None

    def process_sample(self, s: TelemetrySample):
        if not _sample_is_finite(s):
            self.dropped_invalid_samples += 1
            self.last_gate_ok = False
            self.last_gate_reason = "Amostra inválida (NaN/Inf)"
            return

        prev_t = self.prev_sample.t_sec if self.prev_sample is not None else None
        if prev_t is not None and s.t_sec < prev_t:
            dt_step = 0.0
            if s.t_sec < self.last_cutoff_t:
                self.last_cutoff_t = -10.0
            self.prev_sample = s
        else:
            self._compute_derivatives(s)
            dt_step = min(0.5, max(0.0, s.t_sec - prev_t)) if prev_t is not None else 0.1

        self.history.append(s)
        self.last_sample = s

        li0, li1, lf = find_bracket(s.load, self.cfg.load_bins)
        ri0, ri1, rf = find_bracket(s.rpm, self.cfg.rpm_bins)
        self.active_cell = (li1 if lf >= 0.5 else li0, ri1 if rf >= 0.5 else ri0)

        if s.soft_limit_active or s.hard_limit_active or s.rpm >= self.cfg.soft_limit_rpm:
            self._rev_cut_latched = True
        elif s.rpm < (self.cfg.soft_limit_rpm - self.cfg.rev_hysteresis_rpm):
            self._rev_cut_latched = False

        if self._is_cutoff_or_lift(s):
            self.last_cutoff_t = s.t_sec

        # --- 0) Alertas prioritarios de seguranca ---
        overheat = s.clt >= self.cfg.max_clt_alert_c
        overheat_critical = s.clt >= self.cfg.critical_clt_alert_c
        low_batt = (
            (s.battery_v < self.cfg.min_battery_v and s.rpm > 1000.0)
            or (s.battery_v < self.cfg.critical_idle_battery_v and s.rpm >= 450.0)
        )
        high_batt = s.battery_v > self.cfg.max_battery_v
        min_ram = max(250, int(self.cfg.min_free_ram_bytes))
        low_ram = int(s.free_ram_bytes) < min_ram

        if overheat:
            self.voice.speak("overheat", f"Atencao! Temperatura da agua em {s.clt:.0f} graus. Reduza carga.", s.t_sec, 15.0, priority=True)
        if overheat_critical:
            self.voice.speak("overheat_critical", f"CRITICO! Agua em {s.clt:.0f} graus! Pare ou alivie imediatamente e cheque ventoinha.", s.t_sec, 8.0, priority=True)
        if low_batt:
            self.voice.speak("lowbatt", f"Atencao! Tensao baixa em {s.battery_v:.1f} volts.", s.t_sec, 20.0, priority=True)
        if high_batt:
            self.voice.speak("highbatt", f"Atencao! Sobretensao em {s.battery_v:.1f} volts.", s.t_sec, 20.0, priority=True)
        if low_ram:
            self.voice.speak("low_ram", f"Atencao! Memoria livre da ECU baixa: {int(s.free_ram_bytes)} bytes.", s.t_sec, 30.0, priority=True)

        holdoff_active = 0.0 <= (s.t_sec - self.last_cutoff_t) < self.cfg.cutoff_holdoff_sec

        # Alinhamento temporal via Transport Delay
        delay = interp1d(s.rpm, self.cfg.delay_rpm, self.cfg.delay_sec)
        ev = self._find_delayed_event(s.t_sec, delay)
        if ev is None:
            self.in_cutoff_suppression = self._is_cutoff_or_lift(s) or holdoff_active
            self._last_lean_danger = False
            self.last_gate_ok = False
            self.last_gate_reason = "Aguardando alinhamento transport delay"
            self.multitable.observe_sample(s, ev=None, is_steady=False)
            self._update_guided_coaching(s, ev=None, is_steady=False, dt_step=dt_step)
            self.missions.observe_sample(
                s, ev=None, is_steady=False, dt_step=dt_step, copilot=self,
                alerts_now={
                    "overheat": overheat,
                    "overheat_critical": overheat_critical,
                    "low_batt": low_batt,
                    "high_batt": high_batt,
                    "low_ram": low_ram,
                    "lean_danger": False,
                    "cutoff_suppressed": self.in_cutoff_suppression,
                },
            )
            return

        # Alerta de mistura pobre sob carga > 65% COM EXCLUSAO DE CUTOFF / DFCO / ALIVIO
        in_cutoff_holdoff = (
            self._is_cutoff_or_lift(s)
            or self._is_cutoff_or_lift(ev)
            or holdoff_active
        )
        self.in_cutoff_suppression = in_cutoff_holdoff
        lean_danger = (
            (not in_cutoff_holdoff)
            and bool(s.has_sync)
            and (ev.rpm >= 450.0)
            and (ev.load > self.cfg.lean_alert_load_min)
            and (ev.tps >= 15.0)
            and (s.afr > (ev.afr_target + self.cfg.lean_alert_delta_afr))
            and (s.afr < self.cfg.lean_alert_max_afr)
            and (s.clt >= 60.0)
        )
        self._last_lean_danger = lean_danger
        if lean_danger:
            self.voice.speak(
                "lean_danger",
                f"Mistura pobre sob carga! {ev.rpm:.0f} RPM, AFR {s.afr:.1f} contra alvo {ev.afr_target:.1f}. Alivie o pe.",
                s.t_sec, 8.0, priority=True
            )

        # --- 2) Transientes (X-Tau) ---
        if ev.tps_dot > 40.0 and s.clt >= 65.0:
            self.pending_transients.append({"type": "tipin", "t_eval": s.t_sec + 0.05, "target": ev.afr_target})
        elif ev.tps_dot < -40.0 and s.clt >= 65.0 and ev.rpm > 1800 and (not s.dfco_active) and s.pw_ms > 0.2:
            self.pending_transients.append({"type": "tipout", "t_eval": s.t_sec + 0.05, "target": ev.afr_target})

        still_pending: Deque[Dict] = deque(maxlen=200)
        for tr in self.pending_transients:
            if s.t_sec < tr["t_eval"] - 5.0 or s.t_sec > tr["t_eval"] + 5.0:
                continue
            if s.t_sec >= tr["t_eval"]:
                afr_err = s.afr - tr["target"]
                if abs(afr_err) < 4.5:
                    if tr["type"] == "tipin":
                        self.tipin_errors.append(afr_err)
                    else:
                        self.tipout_errors.append(afr_err)
            else:
                still_pending.append(tr)
        self.pending_transients = still_pending

        # --- 3) Auto-descoberta de ITB Switchpoint ---
        if ev.baro_kpa >= 70.0 and ev.tps >= 1.5 and abs(ev.tps_dot) < 20.0:
            ratio = ev.map_kpa / ev.baro_kpa
            if (self.cfg.itb_baro_ratio - 0.03) <= ratio <= (self.cfg.itb_baro_ratio + 0.03):
                nearest_r = min(self.itb_rpm_buckets, key=lambda r: abs(r - ev.rpm))
                if abs(nearest_r - ev.rpm) <= 600:
                    self.itb_switch_hits[nearest_r].append(ev.tps)

        # --- 4) Marcha Lenta e VANOS ---
        if ev.tps <= 1.5 and 500 <= ev.rpm <= 1200 and ev.clt >= 75.0:
            self.idle_rpms.append(ev.rpm)
        if ev.vvt_duty >= 50.0 and ev.tps < 6.0 and ev.rpm < 2200:
            self.vanos_low_tps_hits += 1

        # --- 5) Regime Permanente para Super-AutoTune VE ---
        gate_reason = "✓ Coletando amostra estável"
        if in_cutoff_holdoff:
            gate_reason = "Cutoff / DFCO / Corte de giro ativo"
        elif ev.clt < self.cfg.min_clt_c:
            gate_reason = f"Motor frio (CLT {ev.clt:.0f} °C < {self.cfg.min_clt_c:.0f} °C)"
        elif abs(ev.tps_dot) > self.cfg.max_abs_tps_dot:
            gate_reason = f"Pé movendo rápido (TPSdot {ev.tps_dot:+.0f}%/s)"
        elif abs(ev.map_dot) > self.cfg.max_abs_map_dot:
            gate_reason = f"Pressão variando (MAPdot {ev.map_dot:+.0f} kPa/s)"
        elif abs(ev.rpm_dot) > self.cfg.max_abs_rpm_dot:
            gate_reason = f"RPM variando rápido (RPMdot {ev.rpm_dot:+.0f}/s)"
        elif not (98.0 <= ev.accel_enrich <= 102.0):
            gate_reason = f"Enriquecimento aceleração ativo (AE {ev.accel_enrich:.0f}%)"
        elif not (self.cfg.min_valid_afr <= s.afr <= self.cfg.max_valid_afr):
            gate_reason = f"AFR fora da faixa válida ({s.afr:.1f})"
        elif ev.afr_target <= 10.0:
            gate_reason = "Alvo de AFR inválido"
        elif not (450 <= ev.rpm <= self.cfg.max_guided_rpm):
            gate_reason = f"RPM fora da janela segura ({ev.rpm:.0f})"

        is_steady = gate_reason.startswith("✓")
        self.last_gate_ok = is_steady
        self.last_gate_reason = gate_reason

        if is_steady and (70.0 <= ev.ego_corr <= 135.0):
            ve_mult = (s.afr / ev.afr_target) * (ev.ego_corr / 100.0)
            if 0.70 <= ve_mult <= 1.35:
                li0, li1, lf = find_bracket(ev.load, self.cfg.load_bins)
                ri0, ri1, rf = find_bracket(ev.rpm, self.cfg.rpm_bins)
                weights = [
                    (li0, ri0, (1.0 - lf) * (1.0 - rf)),
                    (li0, ri1, (1.0 - lf) * rf),
                    (li1, ri0, lf * (1.0 - rf)),
                    (li1, ri1, lf * rf),
                ]
                for li, ri, w in weights:
                    if w > 0.05:
                        base_v = max(1.0, float(self.base_ve_table[li][ri]))
                        cur_v = max(1.0, float(self.current_ve_table[li][ri]))
                        base_rel_mult = ve_mult * (cur_v / base_v)
                        if self.weight_sum[li][ri] >= 30.0:
                            self.weight_sum[li][ri] *= 0.92
                            self.ratio_wsum[li][ri] *= 0.92
                        self.weight_sum[li][ri] += w
                        self.ratio_wsum[li][ri] += w * base_rel_mult
                        if w >= 0.25:
                            self.sample_cnt[li][ri] += 1
                if ev.load <= 35.0:
                    self.heat_soak_points.append((ev.iat, ve_mult))

        self.multitable.observe_sample(s, ev=ev, is_steady=is_steady)
        self._update_guided_coaching(s, ev=ev, is_steady=is_steady, dt_step=dt_step)
        self.missions.observe_sample(
            s, ev=ev, is_steady=is_steady, dt_step=dt_step, copilot=self,
            alerts_now={
                "overheat": overheat,
                "overheat_critical": overheat_critical,
                "low_batt": low_batt,
                "high_batt": high_batt,
                "low_ram": low_ram,
                "lean_danger": lean_danger,
                "cutoff_suppressed": self.in_cutoff_suppression,
            },
        )

    def _region_filled_cells(self, load_min: float, load_max: float, rpm_min: float, rpm_max: float) -> int:
        filled = 0
        for li, lv in enumerate(self.cfg.load_bins):
            if load_min <= lv <= load_max:
                for ri, rv in enumerate(self.cfg.rpm_bins):
                    if rpm_min <= rv <= rpm_max and self.sample_cnt[li][ri] >= self.cfg.min_samples_cell:
                        filled += 1
        return filled

    def _region_max_delta_pct(self, load_min: float, load_max: float, rpm_min: float, rpm_max: float) -> float:
        max_d = 0.0
        for li, lv in enumerate(self.cfg.load_bins):
            if load_min <= lv <= load_max:
                for ri, rv in enumerate(self.cfg.rpm_bins):
                    if rpm_min <= rv <= rpm_max:
                        if self.sample_cnt[li][ri] >= self.cfg.min_samples_cell and self.weight_sum[li][ri] > 0:
                            mult = self.ratio_wsum[li][ri] / self.weight_sum[li][ri]
                            target_ve_f = float(self.base_ve_table[li][ri]) * mult
                            cur_ve_f = max(1.0, float(self.current_ve_table[li][ri]))
                            residual_pct = abs((target_ve_f - cur_ve_f) / cur_ve_f) * 100.0
                            max_d = max(max_d, residual_pct)
        return max_d

    def _evaluate_phase_convergence(self, p: int) -> Dict[str, Any]:
        spec = PHASE_SPECS[p]
        l_lo, l_hi = spec["load_range"]
        r_lo, r_hi = spec["rpm_range"]
        dwell = self.phase_dwell_sec.get(p, 0.0)
        req_dwell = float(spec["req_dwell_sec"])
        req_cells = int(spec["req_cells"])
        filled = self._region_filled_cells(l_lo, l_hi, r_lo, r_hi) if req_cells > 0 else 0
        errs = self.phase_afr_errs.get(p)
        mean_err = (sum(errs) / len(errs)) if errs else 0.0
        max_delta = self._region_max_delta_pct(l_lo, l_hi, r_lo, r_hi)

        if p == 1:
            clt_ok = (self.last_sample is not None) and (self.last_sample.clt >= self.cfg.min_clt_c)
            converged = clt_ok and (dwell >= req_dwell)
        elif p == 6:
            converged = (len(self.tipin_errors) >= 3) and (len(self.tipout_errors) >= 3 or len(self.tipin_errors) >= 4)
        else:
            time_cells_ok = (dwell >= req_dwell) and (filled >= req_cells)
            afr_ok = bool(errs) and (mean_err <= self.cfg.max_converged_afr_err)
            delta_ok = max_delta <= self.cfg.max_converged_ve_delta_pct
            converged = time_cells_ok and afr_ok and delta_ok

        return {
            "dwell_sec": dwell,
            "req_dwell_sec": req_dwell,
            "filled_cells": filled,
            "req_cells": req_cells,
            "mean_afr_err": mean_err,
            "max_delta_pct": max_delta,
            "converged": converged,
        }

    def set_phase_manual(self, target_phase: int) -> None:
        if target_phase < 1 or target_phase > 6:
            raise ValueError("Phase must be between 1 and 6")
        self.phase = target_phase
        self.phase_substep = "done" if (target_phase == 6 and self.phase_validated.get(6)) else "collect"

    def reset_current_phase_validation(self) -> None:
        p = self.phase
        spec = PHASE_SPECS[p]
        l_lo, l_hi = spec["load_range"]
        r_lo, r_hi = spec["rpm_range"]
        self.phase_dwell_sec[p] = 0.0
        self.phase_validated[p] = False
        self.phase_afr_errs[p].clear()
        self.phase_substep = "collect"
        if p in (2, 3, 4, 5):
            for li, lv in enumerate(self.cfg.load_bins):
                if l_lo <= lv <= l_hi:
                    for ri, rv in enumerate(self.cfg.rpm_bins):
                        if r_lo <= rv <= r_hi:
                            self.weight_sum[li][ri] = 0.0
                            self.ratio_wsum[li][ri] = 0.0
                            self.sample_cnt[li][ri] = 0

    def _update_guided_coaching(
        self,
        s: TelemetrySample,
        ev: Optional[TelemetrySample] = None,
        is_steady: bool = False,
        dt_step: float = 0.1,
    ) -> None:
        p = self.phase
        spec = PHASE_SPECS[p]
        l_lo, l_hi = spec["load_range"]
        r_lo, r_hi = spec["rpm_range"]

        if p == 1:
            if s.clt < self.cfg.min_clt_c:
                self.last_gate_ok = False
                self.last_gate_reason = f"Aquecendo motor: {s.clt:.0f} °C / {self.cfg.min_clt_c:.0f} °C"
                self.phase_substep = "collect"
                self.voice.speak("p1_warm", f"Fase 1: aguarde o motor aquecer. Agua em {s.clt:.0f} graus, alvo {self.cfg.min_clt_c:.0f}.", s.t_sec, 25.0)
                return
            if s.rpm >= 400.0:
                self.phase_dwell_sec[1] += dt_step
                self.last_gate_ok = True
                self.last_gate_reason = "✓ Motor aquecido — estabilizando pré-voo"
        elif p in (2, 3, 4, 5):
            sample_ref = ev if ev is not None else s
            in_win = (l_lo <= sample_ref.load <= l_hi) and (r_lo <= sample_ref.rpm <= r_hi)
            if p == 2:
                in_win = in_win and (sample_ref.tps <= 1.5)
            if is_steady and in_win:
                self.phase_dwell_sec[p] += dt_step
                self.phase_afr_errs[p].append(abs(s.afr - sample_ref.afr_target))
            elif is_steady and not in_win:
                self.last_gate_ok = False
                self.last_gate_reason = f"Fora da janela da Fase {p} ({spec['target_window'].split('|')[0].strip()})"
        elif p == 6:
            if not self.phase_validated[6]:
                self.phase_dwell_sec[6] = min(
                    float(spec["req_dwell_sec"]),
                    float(len(self.tipin_errors) * 2.0 + len(self.tipout_errors) * 2.0),
                )

        ev_stats = self._evaluate_phase_convergence(p)
        if p == 1:
            if ev_stats["converged"]:
                self.phase_validated[1] = True
                self.phase = 2
                self.phase_substep = "collect"
                self.voice.speak("p2_start", "Motor aquecido! Fase 2: deixe em marcha lenta sem tocar no acelerador por 15 segundos para validar a lenta.", s.t_sec, 10.0)
        elif p in (2, 3, 4, 5):
            if ev_stats["converged"]:
                self.phase_validated[p] = True
                self.phase = p + 1
                self.phase_substep = "collect"
                next_msgs = {
                    3: "Lenta validada e dentro da meta! Fase 3: em neutro, segure 2000 RPM e depois 3000 RPM por 20 segundos acumulados.",
                    4: "Patamar em neutro validado! Fase 4 na rua: ande em terceira marcha suave entre 2000 e 4500 RPM por 30 segundos para mapear cruzeiro e switchpoint das ITBs.",
                    5: "Cruzeiro validado! Fase 5: em subida livre de terceira marcha, faca puxadas progressivas ate 6400 RPM.",
                    6: "Carga media e alta validadas! Fase 6: faca 3 pisadas rapidas e 3 alivios em segunda marcha para checar o X-Tau.",
                }
                self.voice.speak(f"p{p+1}_start", next_msgs[p + 1], s.t_sec, 10.0)
            elif (ev_stats["dwell_sec"] >= ev_stats["req_dwell_sec"]) and (ev_stats["filled_cells"] >= ev_stats["req_cells"]):
                self.phase_substep = "apply_ram"
                self.voice.speak(
                    f"p{p}_apply",
                    f"Fase {p} coletada com erro medio de {ev_stats['mean_afr_err']:.2f} AFR. Clique em Aplicar Ajuste em RAM e valide mais {ev_stats['req_dwell_sec']:.0f} segundos.",
                    s.t_sec, 20.0,
                )
            else:
                self.phase_substep = "collect"
        elif p == 6:
            if ev_stats["converged"]:
                self.phase_validated[6] = True
                self.phase_substep = "done"
                self.voice.speak("p6_done", "Sessao 100% validada! Revise o mapa e execute o BURN EEPROM manual.", s.t_sec, 60.0)

    def compute_regularized_ve_adjustments(self, smooth_lambda: float = 0.25) -> Tuple[List[List[Optional[float]]], int]:
        n_l = len(self.cfg.load_bins)
        n_r = len(self.cfg.rpm_bins)
        raw_delta: List[List[Optional[float]]] = [[None] * n_r for _ in range(n_l)]
        tuned_cells = 0

        for li in range(n_l):
            for ri in range(n_r):
                if self.sample_cnt[li][ri] >= self.cfg.min_samples_cell and self.weight_sum[li][ri] > 0:
                    mult = self.ratio_wsum[li][ri] / self.weight_sum[li][ri]
                    delta_pct = max(-self.cfg.max_ve_delta_pct, min(self.cfg.max_ve_delta_pct, (mult - 1.0) * 100.0))
                    raw_delta[li][ri] = delta_pct
                    tuned_cells += 1

        smooth_delta: List[List[Optional[float]]] = [[None] * n_r for _ in range(n_l)]
        for li in range(n_l):
            for ri in range(n_r):
                if raw_delta[li][ri] is None:
                    continue
                nbrs = [
                    raw_delta[li + dl][ri + dr]
                    for dl, dr in ((-1, 0), (1, 0), (0, -1), (0, 1))
                    if 0 <= li + dl < n_l and 0 <= ri + dr < n_r and raw_delta[li + dl][ri + dr] is not None
                ]
                if nbrs:
                    smooth_delta[li][ri] = (1.0 - smooth_lambda) * raw_delta[li][ri] + smooth_lambda * (sum(nbrs) / len(nbrs))
                else:
                    smooth_delta[li][ri] = raw_delta[li][ri]

        return smooth_delta, tuned_cells

    def compute_target_ve_table(
        self, smooth_lambda: float = 0.25
    ) -> Tuple[List[List[int]], List[Dict[str, Any]], List[List[Optional[float]]]]:
        smooth_delta, _ = self.compute_regularized_ve_adjustments(smooth_lambda=smooth_lambda)
        target = copy.deepcopy(self.current_ve_table)
        changes: List[Dict[str, Any]] = []
        max_frac = self.cfg.max_ve_delta_pct / 100.0
        for li in range(len(self.cfg.load_bins)):
            for ri in range(len(self.cfg.rpm_bins)):
                d_pct = smooth_delta[li][ri]
                if d_pct is None:
                    continue
                base_val = max(1, int(self.base_ve_table[li][ri]))
                min_allowed = max(1, int(math.ceil(base_val * (1.0 - max_frac))))
                max_allowed = min(255, int(math.floor(base_val * (1.0 + max_frac))))
                if min_allowed > max_allowed:
                    min_allowed = max_allowed = base_val
                proposed = int(round(base_val * (1.0 + d_pct / 100.0)))
                clamped = max(min_allowed, min(max_allowed, proposed))
                target[li][ri] = clamped
                if clamped != self.current_ve_table[li][ri]:
                    changes.append({
                        "li": li,
                        "ri": ri,
                        "load": self.cfg.load_bins[li],
                        "rpm": self.cfg.rpm_bins[ri],
                        "base": base_val,
                        "old": self.current_ve_table[li][ri],
                        "new": clamped,
                        "delta_pct": round(d_pct, 2),
                    })
        return target, changes, smooth_delta

    def apply_ve_to_local_state(
        self,
        target_table: List[List[int]],
        label: str = "AutoTune RAM",
        reset_validation: bool = True,
    ) -> None:
        if len(target_table) != 16 or any(len(r) != 16 for r in target_table):
            raise ValueError("VE target_table must be 16x16")
        validated: List[List[int]] = []
        for row in target_table:
            vrow: List[int] = []
            for x in row:
                if isinstance(x, bool) or not isinstance(x, int) or not (1 <= x <= 255):
                    raise ValueError(f"VE target_table cell must be int in [1..255], got {x!r}")
                vrow.append(x)
            validated.append(vrow)
        self.push_snapshot(label=label)
        self.current_ve_table = validated
        self.last_ram_apply_ts = time.time()
        self.missions.notify_ram_apply("ve")
        # Require fresh post-apply validation dwell in the active phase before advancing
        if reset_validation:
            self.reset_current_phase_validation()

    def edit_ve_cell(self, li: int, ri: int, new_val: float) -> Tuple[int, int]:
        n_l = len(self.cfg.load_bins)
        n_r = len(self.cfg.rpm_bins)
        if isinstance(li, bool) or isinstance(ri, bool) or not (0 <= li < n_l and 0 <= ri < n_r):
            raise ValueError(f"VE cell out of range: ({li}, {ri})")
        if isinstance(new_val, bool):
            raise ValueError("VE cell value must be numeric, not bool")
        fv = float(new_val)
        if not math.isfinite(fv):
            raise ValueError(f"VE cell value must be finite, got {new_val!r}")
        clamped = max(1, min(255, int(round(fv))))
        old = int(self.current_ve_table[li][ri])
        self.push_snapshot(label=f"Manual VE [{li},{ri}]")
        self.current_ve_table[li][ri] = clamped
        self.base_ve_table[li][ri] = clamped
        self.weight_sum[li][ri] = 0.0
        self.ratio_wsum[li][ri] = 0.0
        self.sample_cnt[li][ri] = 0
        self.last_ram_apply_ts = time.time()
        return old, clamped

    def snapshot_state(self) -> Dict[str, Any]:
        target_ve, pending_changes, smooth_delta = self.compute_target_ve_table()
        tuned_cells = sum(
            1
            for row in self.sample_cnt
            for cnt in row
            if cnt >= self.cfg.min_samples_cell
        )
        s = self.last_sample
        latest = None
        alerts: Dict[str, bool] = {
            "overheat": False,
            "overheat_critical": False,
            "low_batt": False,
            "high_batt": False,
            "lean_danger": False,
            "soft_limit": False,
            "hard_limit": False,
            "cutoff_suppressed": self.in_cutoff_suppression,
            "low_ram": False,
            "reset_prevent_warning": False,
        }
        if s is not None:
            min_ram = max(250, int(self.cfg.min_free_ram_bytes))
            alerts["overheat"] = s.clt >= self.cfg.max_clt_alert_c
            alerts["overheat_critical"] = s.clt >= self.cfg.critical_clt_alert_c
            alerts["low_batt"] = (
                (s.battery_v < self.cfg.min_battery_v and s.rpm > 1000.0)
                or (s.battery_v < self.cfg.critical_idle_battery_v and s.rpm >= 450.0)
            )
            alerts["high_batt"] = s.battery_v > self.cfg.max_battery_v
            alerts["low_ram"] = (
                isinstance(s.free_ram_bytes, bool)
                or not math.isfinite(s.free_ram_bytes)
                or int(s.free_ram_bytes) < min_ram
            )
            alerts["soft_limit"] = bool(s.soft_limit_active) or (s.rpm >= self.cfg.soft_limit_rpm)
            alerts["hard_limit"] = bool(s.hard_limit_active) or (s.rpm >= self.cfg.max_guided_rpm)
            alerts["lean_danger"] = bool(self._last_lean_danger)
            alerts["reset_prevent_warning"] = not bool(s.reset_prevent_active)
            latest = {
                "t_sec": round(s.t_sec, 2),
                "rpm": round(s.rpm, 0),
                "map_kpa": round(s.map_kpa, 1),
                "baro_kpa": round(s.baro_kpa, 1),
                "tps": round(s.tps, 1),
                "afr": round(s.afr, 2),
                "afr_target": round(s.afr_target, 2),
                "clt": round(s.clt, 1),
                "iat": round(s.iat, 1),
                "load": round(s.load, 1),
                "ve_current": round(s.ve_current, 1),
                "pw_ms": round(s.pw_ms, 2),
                "dfco_active": s.dfco_active,
                "ego_corr": round(s.ego_corr, 1),
                "battery_v": round(s.battery_v, 2),
                "vvt_duty": round(s.vvt_duty, 1),
                "m52_itb_load": round(s.m52_itb_load, 1),
                "m52_charge_temp": round(s.m52_charge_temp, 1),
                "m52_xtau_corr_pct": round(s.m52_xtau_corr_pct, 1),
                "m52_status_flags": s.m52_status_flags,
                "free_ram_bytes": int(s.free_ram_bytes),
                "tps_adc": int(s.tps_adc),
                "reset_prevent_active": bool(s.reset_prevent_active),
                "has_sync": bool(s.has_sync),
                "advance_deg": round(s.advance_deg, 1),
                "knock_count": int(s.knock_count),
                "knock_active": bool(s.knock_active),
            }

        itb_summary = {
            str(r): round(sum(hits) / len(hits), 1)
            for r, hits in self.itb_switch_hits.items()
            if hits
        }
        spec = PHASE_SPECS[self.phase]
        ev_stats = self._evaluate_phase_convergence(self.phase)
        dwell_pct = min(100.0, (ev_stats["dwell_sec"] / max(1.0, ev_stats["req_dwell_sec"])) * 100.0)
        cell_pct = 100.0 if ev_stats["req_cells"] == 0 else min(100.0, (ev_stats["filled_cells"] / float(ev_stats["req_cells"])) * 100.0)
        progress_pct = round(0.6 * dwell_pct + 0.4 * cell_pct, 1)

        return {
            "phase": self.phase,
            "tuned_cells": tuned_cells,
            "total_cells": len(self.cfg.load_bins) * len(self.cfg.rpm_bins),
            "rpm_bins": self.cfg.rpm_bins,
            "load_bins": self.cfg.load_bins,
            "active_cell": list(self.active_cell) if self.active_cell else None,
            "latest": latest,
            "alerts": alerts,
            "base_ve_table": self.base_ve_table,
            "current_ve_table": self.current_ve_table,
            "proposed_ve_table": target_ve,
            "pending_changes": pending_changes,
            "sample_cnt": self.sample_cnt,
            "smooth_delta": [
                [round(v, 2) if v is not None else None for v in row]
                for row in smooth_delta
            ],
            "snapshot_count": len(self.ve_snapshots),
            "last_ram_apply_ts": self.last_ram_apply_ts,
            "last_burn_ts": self.last_burn_ts,
            "itb_switchpoints": itb_summary,
            "tipin_avg_err": round(sum(self.tipin_errors) / len(self.tipin_errors), 2) if self.tipin_errors else None,
            "tipout_avg_err": round(sum(self.tipout_errors) / len(self.tipout_errors), 2) if self.tipout_errors else None,
            "transcript": [
                {"t_sec": round(t, 1), "tag": tag, "text": txt}
                for t, tag, txt in list(self.voice.transcript)[-25:]
            ],
            "alert_keys": list(self.voice.alert_keys)[-15:],
            "tutorial": {
                "phase": self.phase,
                "total_phases": 6,
                "title": spec["title"],
                "substep": self.phase_substep,
                "instruction": spec["instruction"],
                "target_window": spec["target_window"],
                "dwell_sec": round(ev_stats["dwell_sec"], 1),
                "req_dwell_sec": ev_stats["req_dwell_sec"],
                "progress_pct": progress_pct,
                "filled_cells": ev_stats["filled_cells"],
                "req_cells": ev_stats["req_cells"],
                "mean_afr_err": round(ev_stats["mean_afr_err"], 2),
                "max_delta_pct": round(ev_stats["max_delta_pct"], 1),
                "converged": ev_stats["converged"],
                "gate_ok": self.last_gate_ok,
                "gate_reason": self.last_gate_reason,
                "validated_phases": {str(k): bool(v) for k, v in self.phase_validated.items()},
            },
            "multitable": self.multitable.snapshot_state(),
            "missions": self.missions.snapshot_state(self),
            "dropped_invalid_samples": self.dropped_invalid_samples,
            "limits": {
                "soft_limit_rpm": self.cfg.soft_limit_rpm,
                "hard_limit_rpm": self.cfg.max_guided_rpm,
                "rev_hysteresis_rpm": self.cfg.rev_hysteresis_rpm,
                "rev_cut_mode": self.cfg.rev_cut_mode,
                "max_clt_alert_c": self.cfg.max_clt_alert_c,
                "critical_clt_alert_c": self.cfg.critical_clt_alert_c,
                "min_battery_v": self.cfg.min_battery_v,
                "min_free_ram_bytes": max(250, int(self.cfg.min_free_ram_bytes)),
                "lean_alert_load_min": self.cfg.lean_alert_load_min,
                "max_ve_delta_pct": self.cfg.max_ve_delta_pct,
            },
        }

    def generate_report(self) -> str:
        deltas, tuned_cells = self.compute_regularized_ve_adjustments()
        lines = ["=" * 72, "RELATORIO DO M52 VIRTUAL TUNER CO-PILOT v3", "=" * 72]
        lines.append(f"Celulas 16x16 validadas: {tuned_cells}/256 | Fase: {self.phase}/6")
        lines.append("\n[1] ITB SWITCHPOINT (MAP ~ 90% Baro):")
        for r in self.itb_rpm_buckets:
            hits = self.itb_switch_hits[r]
            if hits:
                lines.append(f"    {r:4d} RPM -> {sum(hits)/len(hits):5.1f}% TPS ({len(hits)} amostras)")
        lines.append("\n[2] TRANSIENTES X-TAU:")
        if self.tipin_errors:
            avg_in = sum(self.tipin_errors) / len(self.tipin_errors)
            lines.append(f"    Tip-In ({len(self.tipin_errors)}): erro medio {avg_in:+.2f} AFR")
        lines.append("\n[3] MARCHA LENTA & VANOS:")
        if len(self.idle_rpms) >= 10:
            m = sum(self.idle_rpms) / len(self.idle_rpms)
            sd = math.sqrt(sum((x - m) ** 2 for x in self.idle_rpms) / len(self.idle_rpms))
            lines.append(f"    Lenta: {m:.0f} RPM (+/-{sd:.0f} RPM)")
        lines.append(f"    Alertas de seguranca disparados: {self.voice.alert_keys}")
        lines.append("=" * 72)
        return "\n".join(lines)


def run_demo_simulation():
    copilot = M52TunerCoPilot(voice_enabled=False)
    dt, t = 0.05, 0.0

    def step(n_steps, rpm, map_kpa, tps, load, afr, target, clt=86.0, iat=36.0, pw=3.5, dfco=False):
        nonlocal t
        for _ in range(n_steps):
            copilot.process_sample(TelemetrySample(
                t_sec=t, rpm=rpm, map_kpa=map_kpa, baro_kpa=92.0, tps=tps,
                afr=afr, afr_target=target, clt=clt, iat=iat, load=load,
                ve_current=60.0, pw_ms=pw, dfco_active=dfco
            ))
            t += dt

    # 1) Teste de supressao de Cutoff/DFCO: desaceleracao com AFR 17.2 e PW=0 NAO pode disparar alarme!
    step(15, 4200, 90, 40.0, 75, 12.6, 12.6, pw=5.0)
    step(15, 3800, 22, 0.0, 70, 17.2, 14.7, pw=0.0, dfco=True)
    assert "lean_danger" not in copilot.voice.alert_keys, "FALHA: Cutoff disparou falso alarme!"
    print("[PASS] Regra anti-falso-alarme em Cutoff/DFCO validada (0 falsos alarmes).")

    # 2) Teste real de mistura pobre sob carga (>65% Load, TPS=45%, AFR=14.1 vs alvo 12.6) -> DEVE disparar!
    step(15, 4500, 91, 45.0, 78, 12.6, 12.6, pw=6.0)
    step(15, 4800, 91, 45.0, 78, 14.1, 12.6, pw=5.8)
    assert "lean_danger" in copilot.voice.alert_keys, "FALHA: Mistura pobre real nao disparou alarme!"
    print("[PASS] Alarme real de mistura pobre sob carga (>65% Load) disparou corretamente.")

    print(copilot.generate_report())


def run_csv_analysis(csv_path: str):
    copilot = M52TunerCoPilot(voice_enabled=False)
    with open(csv_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()
    header_idx = next((i for i, l in enumerate(lines[:10]) if "RPM" in l and ("Time" in l or "TPS" in l)), 0)
    delim = "\t" if "\t" in lines[header_idx] else (";" if ";" in lines[header_idx] else ",")
    reader = csv.DictReader(lines[header_idx:], delimiter=delim)

    def get_f(row, keys, default=0.0):
        for k in keys:
            if k in row and row[k] not in (None, ""):
                try:
                    return float(row[k].replace(",", "."))
                except ValueError:
                    pass
        return default

    count = 0
    for row in reader:
        rpm = get_f(row, ["RPM", "rpm"], -1.0)
        if rpm < 0:
            continue
        pw = get_f(row, ["PW", "PW1", "PulseWidth"], 2.5)
        copilot.process_sample(TelemetrySample(
            t_sec=get_f(row, ["Time", "time"], count * 0.05),
            rpm=rpm,
            map_kpa=get_f(row, ["MAP", "map"], 35.0),
            baro_kpa=get_f(row, ["Baro", "Barometer", "baro"], 92.0),
            tps=get_f(row, ["TPS", "tps"], 0.0),
            afr=get_f(row, ["AFR", "O2", "AFR1"], 14.7),
            afr_target=get_f(row, ["AFR Target", "AFRTarget", "afrTarget"], 14.7),
            clt=get_f(row, ["CLT", "Coolant", "coolant"], 85.0),
            iat=get_f(row, ["IAT", "MAT", "iat"], 35.0),
            load=get_f(row, ["FuelLoad", "Fuel Load", "MAP"], 35.0),
            ve_current=get_f(row, ["VE", "VE1"], 60.0),
            pw_ms=pw,
            dfco_active=(pw <= 0.15),
            ego_corr=get_f(row, ["Gego", "EGO cor"], 100.0),
            accel_enrich=get_f(row, ["Accel Enrich", "Gae"], 100.0),
            vvt_duty=get_f(row, ["VVT1 Duty", "VVT Duty"], 0.0),
            battery_v=get_f(row, ["Battery V", "Batt V"], 13.8),
        ))
        count += 1
    print(f"Processadas {count} linhas de: {csv_path}\n")
    print(copilot.generate_report())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="M52 Virtual Tuner Co-Pilot v2")
    p.add_argument("--demo", action="store_true")
    p.add_argument("--csv", type=str)
    a = p.parse_args()
    if a.csv:
        run_csv_analysis(a.csv)
    else:
        run_demo_simulation()
