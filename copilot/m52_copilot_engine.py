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
import csv
import math
import platform
import shutil
import subprocess
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Tuple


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
    lean_alert_load_min: float = 65.0
    lean_alert_delta_afr: float = 1.1
    cutoff_holdoff_sec: float = 0.65  # Bloqueia alarme pobre por 650 ms apos cutoff/alivio
    # Filtros de regime permanente
    min_clt_c: float = 75.0
    max_abs_tps_dot: float = 8.0
    max_abs_map_dot: float = 25.0
    max_abs_rpm_dot: float = 350.0
    min_valid_afr: float = 10.2
    max_valid_afr: float = 17.0
    min_samples_cell: int = 8
    max_ve_delta_pct: float = 8.0     # Trava de seguranca em RAM: +/-8% por sessao
    itb_baro_ratio: float = 0.90


def interp1d(x: float, xs: List[float], ys: List[float]) -> float:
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
    if val <= bins[0]:
        return 0, 0, 0.0
    if val >= bins[-1]:
        n = len(bins) - 1
        return n, n, 0.0
    for i in range(len(bins) - 1):
        if val <= bins[i + 1]:
            return i, i + 1, (val - bins[i]) / (bins[i + 1] - bins[i])
    n = len(bins) - 1
    return n, n, 0.0


class VoiceCoach:
    def __init__(self, enabled: bool = False, voice: str = "Luciana", rate: int = 195):
        self.enabled = enabled and (platform.system() == "Darwin") and (shutil.which("say") is not None)
        self.voice = voice
        self.rate = rate
        self._last_spoken: Dict[str, float] = {}
        self.transcript: List[Tuple[float, str, str]] = []
        self.alert_keys: List[str] = []

    def speak(self, key: str, text: str, now_sec: float, cooldown_sec: float = 12.0, priority: bool = False):
        last = self._last_spoken.get(key, -1e9)
        if (now_sec - last) < cooldown_sec:
            return
        self._last_spoken[key] = now_sec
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
        self.itb_switch_hits: Dict[int, List[float]] = {r: [] for r in self.itb_rpm_buckets}
        self.pending_transients: List[Dict] = []
        self.tipin_errors: List[float] = []
        self.tipout_errors: List[float] = []
        self.heat_soak_points: List[Tuple[float, float]] = []
        self.idle_rpms: List[float] = []
        self.vanos_low_tps_hits: int = 0
        self.phase: int = 1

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
        return (
            s.dfco_active
            or s.pw_ms <= 0.15
            or s.tps < 2.0
            or s.tps_dot < -25.0
            or (s.rpm >= self.cfg.soft_limit_rpm)  # Em Soft Limit (6650) ou Hard Fuel Cut (6800) -> suprime falso alarme pobre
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
        self._compute_derivatives(s)
        self.history.append(s)

        if self._is_cutoff_or_lift(s):
            self.last_cutoff_t = s.t_sec

        # --- 0) Alertas prioritarios de seguranca ---
        if s.clt > self.cfg.max_clt_alert_c:
            self.voice.speak("overheat", f"Atencao! Temperatura da agua em {s.clt:.0f} graus. Reduza carga.", s.t_sec, 15.0, priority=True)
        if s.battery_v < 12.2 and s.rpm > 1000:
            self.voice.speak("lowbatt", f"Atencao! Tensao baixa em {s.battery_v:.1f} volts.", s.t_sec, 20.0, priority=True)

        # Alinhamento temporal via Transport Delay
        delay = interp1d(s.rpm, self.cfg.delay_rpm, self.cfg.delay_sec)
        ev = self._find_delayed_event(s.t_sec, delay)
        if ev is None:
            return

        # Alerta de mistura pobre sob carga > 65% COM EXCLUSAO DE CUTOFF / DFCO / ALIVIO
        in_cutoff_holdoff = (
            self._is_cutoff_or_lift(s)
            or self._is_cutoff_or_lift(ev)
            or ((s.t_sec - self.last_cutoff_t) < self.cfg.cutoff_holdoff_sec)
        )
        if (
            (not in_cutoff_holdoff)
            and ev.load > self.cfg.lean_alert_load_min
            and ev.tps >= 15.0
            and s.afr > (ev.afr_target + self.cfg.lean_alert_delta_afr)
            and s.afr < 17.5
            and s.clt >= 60.0
        ):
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

        still_pending = []
        for tr in self.pending_transients:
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
        if ev.tps <= 1.0 and 550 <= ev.rpm <= 1200 and ev.clt >= 75.0:
            self.idle_rpms.append(ev.rpm)
        if ev.vvt_duty >= 50.0 and ev.tps < 6.0 and ev.rpm < 2200:
            self.vanos_low_tps_hits += 1

        # --- 5) Regime Permanente para Super-AutoTune VE ---
        is_steady = (
            (not in_cutoff_holdoff)
            and ev.clt >= self.cfg.min_clt_c
            and abs(ev.tps_dot) <= self.cfg.max_abs_tps_dot
            and abs(ev.map_dot) <= self.cfg.max_abs_map_dot
            and abs(ev.rpm_dot) <= self.cfg.max_abs_rpm_dot
            and 98.0 <= ev.accel_enrich <= 102.0
            and self.cfg.min_valid_afr <= s.afr <= self.cfg.max_valid_afr
            and ev.afr_target > 10.0
            and 450 <= ev.rpm <= self.cfg.max_guided_rpm
        )

        if is_steady:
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
                        self.weight_sum[li][ri] += w
                        self.ratio_wsum[li][ri] += w * ve_mult
                        if w >= 0.25:
                            self.sample_cnt[li][ri] += 1
                if ev.load <= 35.0:
                    self.heat_soak_points.append((ev.iat, ve_mult))

        self._update_guided_coaching(s)

    def _region_coverage(self, load_min: float, load_max: float, rpm_min: float, rpm_max: float) -> float:
        total = 0
        filled = 0
        for li, lv in enumerate(self.cfg.load_bins):
            if load_min <= lv <= load_max:
                for ri, rv in enumerate(self.cfg.rpm_bins):
                    if rpm_min <= rv <= rpm_max:
                        total += 1
                        if self.sample_cnt[li][ri] >= self.cfg.min_samples_cell:
                            filled += 1
        return (filled / total) if total > 0 else 1.0

    def _update_guided_coaching(self, s: TelemetrySample):
        if self.phase == 1:
            if s.clt < self.cfg.min_clt_c:
                self.voice.speak("p1_warm", f"Fase 1: aguarde o motor aquecer. Agua em {s.clt:.0f} graus, alvo {self.cfg.min_clt_c:.0f}.", s.t_sec, 25.0)
            else:
                self.phase = 2
                self.voice.speak("p2_start", "Motor aquecido! Fase 2: deixe em marcha lenta sem tocar no acelerador por 15 segundos para fechar a lenta.", s.t_sec, 10.0)
        elif self.phase == 2:
            if self._region_coverage(15, 30, 700, 1100) >= 0.50 and len(self.idle_rpms) >= 25:
                self.phase = 3
                self.voice.speak("p3_start", "Lenta mapeada! Fase 3: parado em neutro, segure 2000 RPM por 5 segundos e depois 3000 RPM.", s.t_sec, 10.0)
        elif self.phase == 3:
            if self._region_coverage(15, 35, 1800, 3500) >= 0.40:
                self.phase = 4
                self.voice.speak("p4_start", "Excelente! Fase 4 na rua: ande em terceira marcha suave entre 2000 e 4000 RPM para mapear cruzeiro e switchpoint das ITBs.", s.t_sec, 15.0)
        elif self.phase == 4:
            if self._region_coverage(30, 62, 1800, 4500) >= 0.35:
                self.phase = 5
                self.voice.speak("p5_start", "Cruzeiro fechado! Fase 5: em subida livre de terceira marcha, faca puxadas progressivas ate 6500 RPM com 40 a 90 por cento de carga.", s.t_sec, 15.0)
        elif self.phase == 5:
            if self._region_coverage(62, 100, 2500, 6800) >= 0.30:
                self.phase = 6
                self.voice.speak("p6_start", "Carga media e alta mapeadas! Fase 6: faca 3 pisadas rapidas curtas e alivios em segunda marcha para calibrar o X-Tau no etanol.", s.t_sec, 15.0)
        elif self.phase == 6:
            if len(self.tipin_errors) >= 3:
                self.voice.speak("p6_done", "Sessao concluida! Mapa VE, switchpoint ITB e transientes X-Tau prontos para revisao e Burn.", s.t_sec, 60.0)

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
