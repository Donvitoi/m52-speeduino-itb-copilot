#!/usr/bin/env python3
"""
copilot/m52_calibration_missions.py
Sequential 7-Sector Gamified Calibration + Active Root-Cause Debug (Co-Pilot v6).

Pure Python stdlib: zero network, zero serial I/O, strictly bounded memory, O(1) per sample.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

M52_STAT_TPS_FAULT = 1 << 1

_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "info": 3}

SECTOR_SPECS: Dict[int, Dict[str, Any]] = {
    0: {
        "id": 0,
        "key": "koeo_sensors",
        "title": "KOEO & Integridade de Sensores",
        "target_gear": "N (KOEO)",
        "rpm_range": (0.0, 1200.0),
        "tps_range": (0.0, 2.0),
        "load_range": (0.0, 105.0),
        "hold_s": 5.0,
        "min_roi_coverage_pct": 0.0,
        "rationale": "Base obrigatória (HPA Step 1): nunca calibre combustível sobre sensores errados. Valide Baro, MAP==Baro, curso TPS BMW invertido, CLT/IAT, tensão e freeRAM com motor desligado.",
        "prerequisites": ["Chave ligada (KOEO) · Motor desligado", "EGO / Malha Fechada: OFF", "freeRAM >= 250 B · Bateria >= 11.8 V"],
        "check_guidance": "Confirme todos os sensores verdes (MAP≈Baro ±3 kPa, TPS 0% sem falha ADC, CLT/IAT coerentes com o ambiente) antes de dar partida.",
        "instruction": "Chave ligada (KOEO): confirme Baro, MAP==Baro, TPS ADC, CLT/IAT, bateria >= 11.8 V e freeRAM >= 250 B por 5 s.",
    },
    1: {
        "id": 1,
        "key": "wue_warmup",
        "title": "Partida Fria, WUE & Aquecimento (Malha Aberta)",
        "target_gear": "N",
        "rpm_range": (650.0, 1300.0),
        "tps_range": (0.0, 2.0),
        "load_range": (15.0, 50.0),
        "hold_s": 8.0,
        "warm_hold_s": 5.0,
        "min_roi_coverage_pct": 0.0,
        "rationale": "ITBs condensam combustível nos coletores frios (HPA Step 2). Audite o WUE por faixa de CLT em malha aberta até atingir temperatura operacional estável (78–92 °C).",
        "prerequisites": ["EGO / Malha Fechada: OFF", "VANOS: OFF (0%)", "dfcoMinCLT >= 55 °C"],
        "check_guidance": "Verifique se não houve excesso (AFR < 12.5) nem falta (AFR > 15.5) durante o aquecimento e se CLT estabilizou entre 75 °C e 98 °C.",
        "instruction": "Aqueça em neutro até 75 °C <= CLT < 100 °C com sync ativo e bateria >= 12.2 V enquanto o Co-Piloto audita o WUE.",
    },
    2: {
        "id": 2,
        "key": "idle_stability",
        "title": "Marcha Lenta Base em Malha Aberta",
        "target_gear": "N",
        "rpm_range": (650.0, 1050.0),
        "tps_range": (0.0, 1.5),
        "load_range": (15.0, 50.0),
        "hold_s": 15.0,
        "min_roi_coverage_pct": 100.0,
        "rationale": "HPA Step 3: com EGO e VANOS desligados, acerte 100% da região de lenta para que o motor segure rotação e AFR sem depender de correção de sonda nem causar hunting.",
        "prerequisites": ["EGO / Malha Fechada: OFF", "VANOS: OFF (0% abaixo de 1400 RPM)", "Motor aquecido (CLT >= 75 °C)"],
        "check_guidance": "Analise se todas as células da lenta estão suaves (diferença <= 6 pts entre vizinhas) e sem oscilação de RPM (std <= 45).",
        "instruction": "Sem tocar no acelerador, estabilize toda a região de lenta (std RPM <= 45, |AFR-alvo| <= 0.35, ΔVE <= 2.5%, VANOS 0%).",
    },
    3: {
        "id": 3,
        "key": "open_loop_ve_itb",
        "title": "Mapa VE Completo (Malha Aberta) + ITB Switchpoint",
        "target_gear": "3ª / N",
        "rpm_range": (1800.0, 4800.0),
        "tps_range": (3.0, 45.0),
        "load_range": (25.0, 75.0),
        "hold_s": 30.0,
        "min_roi_coverage_pct": 80.0,
        "rationale": "HPA Step 4: mantenha EGO OFF para não mascarar erros de VE! Mapeie >= 80% da região de cruzeiro/carga parcial, descubra o switchpoint ITB (~90% Baro) e valide ChargeTemp.",
        "prerequisites": ["EGO / Malha Fechada: OFF (ou autoridade mínima)", "Piso térmico estável (78–95 °C)", "Aceleração suave sem acionar AE"],
        "check_guidance": "Antes de avançar, revise a superfície 2D do VE: ela deve subir progressivamente com a carga e não ter degraus > 11 pts entre células vizinhas.",
        "instruction": "Varra toda a região de cruzeiro (1800–4800 RPM, carga 25–75%) até convergir >= 80% da ROI e mapear >= 2 faixas de switchpoint ITB.",
    },
    4: {
        "id": 4,
        "key": "ego_pid_closed_loop",
        "title": "Malha Fechada Wideband (PID EGO & Transport Delay)",
        "target_gear": "3ª / 4ª",
        "rpm_range": (1500.0, 4500.0),
        "tps_range": (4.0, 35.0),
        "load_range": (28.0, 68.0),
        "hold_s": 25.0,
        "min_roi_coverage_pct": 75.0,
        "rationale": "Com o VE base coerente, ative o EGO Closed-Loop apenas como ajuste fino: valide o EGO Transport Delay por RPM e garanta |egoCorr - 100| <= 2.5% sem hunting.",
        "prerequisites": ["Tabela VE malha aberta já coerente", "Wideband aquecida e calibrada", "EGO Authority <= ±10%"],
        "check_guidance": "Confirme que a sonda trabalha quase neutra (97.5–102.5%) e sem oscilação periódica antes de ir para transientes.",
        "instruction": "Cruzeiro suave em malha fechada cobrindo a região de cruzeiro: valide |egoCorr-100| <= 2.5%, |AFR-alvo| <= 0.30 e zero hunting.",
    },
    5: {
        "id": 5,
        "key": "xtau_dfco",
        "title": "Transientes X-Tau (Wall-Wetting) & DFCO",
        "target_gear": "2ª / 3ª",
        "rpm_range": (1800.0, 5000.0),
        "tps_range": (5.0, 65.0),
        "load_range": (25.0, 85.0),
        "hold_s": 12.0,
        "min_roi_coverage_pct": 0.0,
        "rationale": "HPA Step 7 (crítico para ITBs): abertura rápida das 6 borboletas exige compensação precisa do filme na parede (X-Tau) e corte DFCO limpo em desaceleração para proteger o catalisador.",
        "prerequisites": ["VE permanente e EGO estáveis", "CLT >= 65 °C", "DFCO habilitado acima de 1800 RPM"],
        "check_guidance": "Verifique ausência de poço pobre no tip-in, excesso rico no tip-out e corte DFCO limpo (zero falso alerta de mistura pobre).",
        "instruction": "Execute >= 3 tip-ins rápidos, >= 3 tip-outs limpos (fora de DFCO) e >= 1 desaceleração em DFCO verificado.",
    },
    6: {
        "id": 6,
        "key": "ign_vanos_wot",
        "title": "VANOS, Ponto de Ignição (MBT/Knock) & Alta Carga / WOT",
        "target_gear": "3ª",
        "rpm_range": (2800.0, 6400.0),
        "tps_range": (55.0, 100.0),
        "load_range": (68.0, 100.0),
        "hold_s": 20.0,
        "min_roi_coverage_pct": 75.0,
        "rationale": "HPA Steps 5–6 com trava de catalisador: valide janela VANOS (1500–4800 RPM), cubra alta carga/WOT com AFR rico seguro (~12.6), zero detonação e teto <= 28° em carga >= 85%.",
        "prerequisites": ["Combustível de qualidade · CLT < 95 °C", "Trava WOT <= 28° @ >= 85% ativa", "Catalisador: Fuel Only 6650/6800 RPM"],
        "check_guidance": "Inspecione todo o mapa de Ignição (sem degraus > 4° e zero célula > 28° em WOT) e a janela limpa do VANOS antes de fechar o mapa final.",
        "instruction": "Puxadas progressivas em 3ª (2800–6400 RPM) cobrindo alta carga/WOT com zero knock, <= 28° @ >= 85% e VANOS limpo.",
    },
    7: {
        "id": 7,
        "key": "final_map_ready",
        "title": "Auditoria Global & Burn Manual na EEPROM",
        "target_gear": "N (Revisão)",
        "rpm_range": (650.0, 1100.0),
        "tps_range": (0.0, 2.0),
        "load_range": (15.0, 50.0),
        "hold_s": 0.0,
        "min_roi_coverage_pct": 0.0,
        "rationale": "Todas as 7 etapas validadas e confirmadas! Faça a revisão final de coerência das 8 tabelas em RAM e execute o Burn EEPROM estritamente manual.",
        "prerequisites": ["freeRAM >= 250 B", "CLT < 100 °C", "Motor em lenta estável ou KOEO para Burn"],
        "check_guidance": "Revise dirty_pages, confira o score de coerência global e clique em BURN Manual apenas quando estiver 100% satisfeito.",
        "instruction": "Todas as etapas concluídas! Revise a coerência global, confirme freeRAM >= 250 B e CLT < 100 °C e execute o Burn Manual.",
    },
}

_CELL_TARGET_SECTORS = (2, 3, 4, 6)
_WUE_BUCKETS = ("<40", "40-55", "55-70", "70-75")

ALL_TUNING_TARGETS: Tuple[str, ...] = (
    "ve",
    "ign",
    "vvt",
    "itb_switch",
    "nl_tps",
    "charge_temp",
    "xtau",
    "ego_delay",
)

SECTOR_MAP_RELATIONS: Dict[int, Dict[str, Any]] = {
    0: {"primary": "ve", "maps": ["ve", "itb_switch", "nl_tps"]},
    1: {"primary": "ve", "maps": ["ve", "charge_temp"]},
    2: {"primary": "ve", "maps": ["ve", "vvt"]},
    3: {"primary": "ve", "maps": ["ve", "itb_switch", "nl_tps", "charge_temp"]},
    4: {"primary": "ego_delay", "maps": ["ve", "ego_delay"]},
    5: {"primary": "xtau", "maps": ["xtau", "ve"]},
    6: {"primary": "ign", "maps": ["ign", "vvt", "ve"]},
    7: {"primary": "ve", "maps": ["ve", "ign", "vvt"]},
}


def _axis_pts(val: float, target: float, lo: float, hi: float, max_pts: float) -> float:
    span = max(1e-6, hi - lo)
    half = 0.5 * span
    if lo <= val <= hi:
        dist = min(1.0, abs(val - target) / half)
        return max_pts * (1.0 - 0.25 * dist)
    outside = (lo - val) if val < lo else (val - hi)
    return max_pts * 0.75 * max(0.0, 1.0 - outside / half)


def _combo_for_streak(streak_sec: float) -> float:
    s = streak_sec + 1e-9
    if s >= 15.0:
        return 3.0
    if s >= 10.0:
        return 2.5
    if s >= 6.0:
        return 2.0
    if s >= 3.0:
        return 1.5
    return 1.0


def _wue_bucket(clt: float) -> Optional[str]:
    if clt < 40.0:
        return "<40"
    if clt < 55.0:
        return "40-55"
    if clt < 70.0:
        return "55-70"
    if clt < 75.0:
        return "70-75"
    return None


def _stddev(vals: Any) -> float:
    n = len(vals)
    if n < 2:
        return 0.0
    m = sum(vals) / n
    var = sum((x - m) ** 2 for x in vals) / n
    return math.sqrt(var) if var > 0.0 else 0.0


def _hunting_metrics(pts: Deque[Tuple[float, float, float]]) -> Tuple[float, float]:
    """Return (crossings_per_3s, max_abs_afr_err) over (t_sec, ego_corr, afr_err)."""
    n = len(pts)
    if n < 4:
        return 0.0, 0.0
    items = list(pts)
    crossings = 0
    max_amp = 0.0
    valid_span = 0.0
    for j in range(1, n):
        t0, _, e0 = items[j - 1]
        t1, _, e1 = items[j]
        dt = t1 - t0
        if 0.0 < dt <= 1.0:
            valid_span += dt
            ae1 = abs(e1)
            if ae1 > max_amp:
                max_amp = ae1
            if (e0 > 0.1 and e1 < -0.1) or (e0 < -0.1 and e1 > 0.1):
                crossings += 1
    if valid_span <= 0.0:
        return 0.0, max_amp
    span_s = max(1.0, valid_span)
    return (crossings / span_s) * 3.0, max_amp


class CalibrationMissionManager:
    """Tracks sequential 7-sector calibration progress, precision gamification, and root-cause debug."""

    def __init__(self, stage_gate_mode: str = "auto_advance") -> None:
        self.ecu_signature: str = ""
        self.page15_writable: bool = False
        self.active_targets: List[str] = list(ALL_TUNING_TARGETS)
        self.custom_focus_cell: Optional[Dict[str, Any]] = None
        self.stage_gate_mode: str = stage_gate_mode if stage_gate_mode in ("manual_confirm", "auto_advance") else "auto_advance"
        self.ready_for_advance: bool = False
        self.reset_all()

    def set_stage_gate_mode(self, mode: str) -> str:
        if mode not in ("manual_confirm", "auto_advance"):
            raise ValueError(f"stage_gate_mode must be 'manual_confirm' or 'auto_advance', got {mode!r}")
        self.stage_gate_mode = mode
        return self.stage_gate_mode

    def set_ecu_meta(self, ecu_signature: str, page15_writable: bool) -> None:
        self.ecu_signature = str(ecu_signature or "")
        self.page15_writable = bool(page15_writable)

    def set_active_targets(self, targets: List[str]) -> List[str]:
        valid_set = set(ALL_TUNING_TARGETS)
        cleaned = [t for t in targets if t in valid_set]
        self.active_targets = list(dict.fromkeys(cleaned))
        return list(self.active_targets)

    def set_focus_cell(self, table_id: str, li: int, ri: int, copilot: Any) -> Dict[str, Any]:
        if table_id not in ("ve", "ign", "vvt"):
            raise ValueError(f"Unsupported focus table_id: {table_id!r}")
        if isinstance(li, bool) or isinstance(ri, bool) or not isinstance(li, int) or not isinstance(ri, int):
            raise ValueError("li and ri must be integers")
        mt = copilot.multitable
        if table_id == "ve":
            load_bins = copilot.cfg.load_bins
            rpm_bins = copilot.cfg.rpm_bins
        elif table_id == "ign":
            load_bins = mt.ign_load_bins
            rpm_bins = mt.ign_rpm_bins
        else:
            load_bins = mt.vvt_load_bins
            rpm_bins = mt.vvt_rpm_bins
        if not (0 <= li < len(load_bins) and 0 <= ri < len(rpm_bins)):
            raise ValueError(f"Cell out of bounds for {table_id}: ({li}, {ri})")
        load_bin = float(load_bins[li])
        rpm_bin = float(rpm_bins[ri])
        ve_li = min(range(len(copilot.cfg.load_bins)), key=lambda i: abs(copilot.cfg.load_bins[i] - load_bin))
        ve_ri = min(range(len(copilot.cfg.rpm_bins)), key=lambda i: abs(copilot.cfg.rpm_bins[i] - rpm_bin))
        self.custom_focus_cell = {
            "table_id": table_id,
            "load_idx": li,
            "rpm_idx": ri,
            "ve_load_idx": ve_li,
            "ve_rpm_idx": ve_ri,
            "load_bin": load_bin,
            "rpm_bin": rpm_bin,
        }
        return dict(self.custom_focus_cell)

    def clear_focus_cell(self) -> None:
        self.custom_focus_cell = None

    def reset_all(self) -> None:
        self.current_sector: int = 0
        self.completed_sectors: Set[int] = set()
        self.hold_progress_sec: Dict[int, float] = {i: 0.0 for i in range(8)}
        self.apply_cycles: Dict[int, int] = {i: 0 for i in range(8)}
        self.sector_afr_errs: Dict[int, Deque[float]] = {i: deque(maxlen=200) for i in range(8)}
        self.wue_errs: Dict[str, Deque[float]] = {b: deque(maxlen=60) for b in _WUE_BUCKETS}
        self._wue_started_warm: Optional[bool] = None

        self.koeo_acked: bool = False
        self.koeo_checks: Dict[str, bool] = {}
        self.koeo_all_ok: bool = False

        self.cell_stuck_sec: List[List[float]] = [[0.0] * 16 for _ in range(16)]
        self.ego_cell_cnt: List[List[int]] = [[0] * 16 for _ in range(16)]
        self.ego_cell_delta_sum: List[List[float]] = [[0.0] * 16 for _ in range(16)]
        self.dfco_verified_count: int = 0
        self._prev_dfco: bool = False
        self.false_lean_in_dfco: int = 0
        self.sector6_lean_events: int = 0

        self.sync_score: float = 0.0
        self.sync_score_ema: float = 0.0
        self.streak_sec: float = 0.0
        self.best_streak_sec: float = 0.0
        self.out_of_zone_sec: float = 0.0
        self.combo_multiplier: float = 1.0
        self.precision_points: int = 0
        self.in_target_zone: bool = False
        self._active_li: int = 0
        self._active_ri: int = 0
        self._active_load_bin: float = 0.0
        self._active_rpm_bin: float = 0.0

        self._ego_sluggish_sec: float = 0.0
        self.persistence_status: str = "tracking"
        self.stuck_cell: Optional[Dict[str, Any]] = None
        self.last_root_causes: List[Dict[str, Any]] = []
        self._last_criteria: Dict[str, Any] = {}
        self._last_alerts: Dict[str, bool] = {}
        self._last_sample: Optional[Any] = None
        self._last_ev: Optional[Any] = None
        self._sample_ticks: int = 0
        self._last_debug_t: float = -1e9

        self.recent_rpm: Deque[float] = deque(maxlen=200)
        self.recent_afr_err: Deque[float] = deque(maxlen=200)
        self.recent_ego: Deque[Tuple[float, float, float]] = deque(maxlen=200)
        self.recent_batt: Deque[float] = deque(maxlen=200)
        self.recent_adv: Deque[float] = deque(maxlen=200)
        self.debug_history: Deque[Dict[str, Any]] = deque(maxlen=200)
        self.custom_focus_cell = None
        self.ready_for_advance = False

    def select_sector(self, sector_id: int) -> None:
        if isinstance(sector_id, bool) or not isinstance(sector_id, int) or not (0 <= sector_id <= 6):
            raise ValueError(f"sector_id must be integer 0..6, got {sector_id!r}")
        self.current_sector = sector_id
        self.out_of_zone_sec = 0.0
        self.custom_focus_cell = None
        self.ready_for_advance = False
        if sector_id == 1:
            self._wue_started_warm = None

    def confirm_advance(self, copilot: Any, force_override: bool = False) -> Tuple[bool, str, Dict[str, Any]]:
        sid = self.current_sector
        if sid >= 7:
            return True, "Todas as etapas já foram concluídas e revisadas.", {"current_sector": 7}
        critical = bool(
            self._last_alerts.get("overheat_critical", False)
            or self._last_alerts.get("low_ram", False)
            or self._last_alerts.get("lean_danger", False)
        )
        if critical:
            return False, "Bloqueado por alerta crítico ativo (CLT/RAM/Mistura Pobre). Resolva antes de avançar.", {"blocked": True}
        coh = self.analyze_map_coherence(sid, copilot)
        done, crit = self._evaluate_sector(sid, self._last_sample, copilot, self._last_alerts)
        if not force_override and not (done or self.ready_for_advance):
            req_cov = float(SECTOR_SPECS[sid].get("min_roi_coverage_pct", 0.0))
            got_cov = float(coh.get("roi_coverage_pct", 0.0))
            if req_cov > 0.0 and got_cov < req_cov:
                return (
                    False,
                    f"Região ainda incompleta: {coh['roi_converged']}/{coh['roi_total']} células convergidas ({got_cov:.0f}% < {req_cov:.0f}%). Complete o mapa ou use override consciente.",
                    {"coherence": coh, "criteria": crit},
                )
            return (
                False,
                f"Critérios da Etapa {sid} ainda não concluídos. Revise a coerência ou use override consciente.",
                {"coherence": coh, "criteria": crit},
            )
        if not force_override and coh.get("blocking_issues", 0) > 0:
            return (
                False,
                f"Auditoria encontrou {coh['blocking_issues']} anomalia(s) bloqueante(s) no mapa: {'; '.join(coh.get('anomalies', [])[:2])}",
                {"coherence": coh, "criteria": crit},
            )
        self.completed_sectors.add(sid)
        self.current_sector = sid + 1
        self.ready_for_advance = False
        self.custom_focus_cell = None
        self.persistence_status = "tracking"
        self.stuck_cell = None
        if sid + 1 == 7:
            self.completed_sectors.add(7)
        elif sid + 1 == 1:
            self._wue_started_warm = None
        nxt_title = SECTOR_SPECS[self.current_sector]["title"]
        return True, f"Etapa {sid} confirmada — avançando para Etapa {self.current_sector}: {nxt_title}.", {
            "previous_sector": sid,
            "current_sector": self.current_sector,
            "coherence": coh,
        }

    def reset_sector(self, sector_id: Optional[int] = None) -> int:
        sid = self.current_sector if sector_id is None else sector_id
        if isinstance(sid, bool) or not isinstance(sid, int) or not (0 <= sid <= 6):
            raise ValueError(f"sector_id must be integer 0..6, got {sid!r}")
        self.hold_progress_sec[sid] = 0.0
        self.apply_cycles[sid] = 0
        self.sector_afr_errs[sid].clear()
        self.completed_sectors.discard(sid)
        self.completed_sectors.discard(7)
        self.cell_stuck_sec = [[0.0] * 16 for _ in range(16)]
        self.persistence_status = "tracking"
        self.stuck_cell = None
        self.streak_sec = 0.0
        self.out_of_zone_sec = 0.0
        self.combo_multiplier = 1.0
        self.ready_for_advance = False
        if sid == 0:
            self.koeo_acked = False
        elif sid == 1:
            self._wue_started_warm = None
            for q in self.wue_errs.values():
                q.clear()
        elif sid == 4:
            self.ego_cell_cnt = [[0] * 16 for _ in range(16)]
            self.ego_cell_delta_sum = [[0.0] * 16 for _ in range(16)]
            self._ego_sluggish_sec = 0.0
            self.recent_ego.clear()
        elif sid == 5:
            self.dfco_verified_count = 0
            self.false_lean_in_dfco = 0
        elif sid == 6:
            self.sector6_lean_events = 0
        if self.current_sector == 7:
            self.current_sector = sid
        return sid

    def notify_ram_apply(self, table_id: str) -> None:
        sid = self.current_sector
        if 0 <= sid <= 6:
            self.apply_cycles[sid] += 1
        if table_id == "ve" and sid in (2, 3, 4, 6):
            self.sector_afr_errs[sid].clear()
        if sid == 6:
            self.sector6_lean_events = 0

    def ack_koeo(self, copilot: Any) -> Tuple[bool, str, Dict[str, Any]]:
        s = copilot.last_sample if copilot is not None else self._last_sample
        if s is None:
            return False, "Nenhuma amostra de telemetria recebida para validar sensores KOEO", {"koeo_checks": {}}
        checks, all_ok = self._eval_koeo_checks(s, copilot, self._last_alerts)
        self.koeo_checks = checks
        self.koeo_all_ok = all_ok
        if not all_ok:
            failed = [k for k, v in checks.items() if k != "reset_prevent_ok" and not v]
            return False, f"Sensores KOEO em falha: {', '.join(failed)}", {"koeo_checks": dict(checks), "failed": failed}
        self.koeo_acked = True
        self.completed_sectors.add(0)
        if self.current_sector == 0:
            self.hold_progress_sec[0] = max(self.hold_progress_sec[0], SECTOR_SPECS[0]["hold_s"])
            self.current_sector = 1
            self._wue_started_warm = None
        return True, "KOEO confirmado — avançando para Setor 1 (WUE & Aquecimento)", {"koeo_checks": dict(checks)}

    def _req_hold(self, sid: int, s: Optional[Any], latch_warm: bool = False) -> float:
        spec = SECTOR_SPECS[sid]
        if sid == 1:
            if self._wue_started_warm is None:
                is_warm = bool(s is not None and s.clt >= 75.0)
                if latch_warm and s is not None:
                    self._wue_started_warm = is_warm
                return float(spec["warm_hold_s"] if is_warm else spec["hold_s"])
            return float(spec["warm_hold_s"] if self._wue_started_warm else spec["hold_s"])
        return float(spec["hold_s"])

    def _eval_koeo_checks(self, s: Any, copilot: Any, alerts_now: Dict[str, bool]) -> Tuple[Dict[str, bool], bool]:
        cfg = copilot.cfg
        p15 = copilot.multitable.page15_cfg
        tps_min = int(p15.tps_fail_min_adc)
        tps_max = int(p15.tps_fail_max_adc)
        if tps_min >= tps_max:
            tps_min, tps_max = 15, 252
        min_ram = max(250, int(cfg.min_free_ram_bytes))
        tps_fault_bit = (int(s.m52_status_flags) & M52_STAT_TPS_FAULT) != 0
        checks = {
            "baro_ok": 70.0 <= s.baro_kpa <= 105.0,
            "map_baro_ok": (abs(s.map_kpa - s.baro_kpa) <= 6.0) if s.rpm < 1.0 else True,
            "tps_adc_ok": (tps_min <= int(s.tps_adc) <= tps_max) and (not tps_fault_bit),
            "clt_iat_ok": (-10.0 <= s.clt <= 105.0) and (-10.0 <= s.iat <= 105.0),
            "batt_ok": s.battery_v >= 11.8,
            "free_ram_ok": int(s.free_ram_bytes) >= min_ram,
            "no_critical_fault": not (
                alerts_now.get("overheat_critical", False)
                or alerts_now.get("low_ram", False)
                or alerts_now.get("lean_danger", False)
            ),
            "reset_prevent_ok": bool(s.reset_prevent_active),
        }
        all_ok = all(v for k, v in checks.items() if k != "reset_prevent_ok")
        return checks, all_ok

    def _pick_target_cell(self, sid: int, copilot: Any, s: Optional[Any]) -> Optional[Dict[str, Any]]:
        if sid not in _CELL_TARGET_SECTORS:
            return None
        spec = SECTOR_SPECS[sid]
        l_lo, l_hi = spec["load_range"]
        r_lo, r_hi = spec["rpm_range"]
        load_bins = copilot.cfg.load_bins
        rpm_bins = copilot.cfg.rpm_bins
        cur_l = s.load if s is not None else 0.5 * (l_lo + l_hi)
        cur_r = s.rpm if s is not None else 0.5 * (r_lo + r_hi)
        min_samp = int(copilot.cfg.min_samples_cell)
        max_d = float(copilot.cfg.max_converged_ve_delta_pct)
        best: Optional[Tuple[float, int, int]] = None
        fallback: Optional[Tuple[float, int, int]] = None
        for li, lv in enumerate(load_bins):
            if not (l_lo <= lv <= l_hi):
                continue
            for ri, rv in enumerate(rpm_bins):
                if not (r_lo <= rv <= r_hi):
                    continue
                dist = ((lv - cur_l) / max(1.0, l_hi - l_lo)) ** 2 + ((rv - cur_r) / max(1.0, r_hi - r_lo)) ** 2
                if fallback is None or dist < fallback[0]:
                    fallback = (dist, li, ri)
                if sid == 4:
                    conv = self.ego_cell_cnt[li][ri] >= 20
                else:
                    cnt = copilot.sample_cnt[li][ri]
                    ws = copilot.weight_sum[li][ri]
                    if cnt >= min_samp and ws > 0.0:
                        mult = copilot.ratio_wsum[li][ri] / ws
                        t_ve = float(copilot.base_ve_table[li][ri]) * mult
                        c_ve = max(1.0, float(copilot.current_ve_table[li][ri]))
                        conv = abs((t_ve - c_ve) / c_ve) * 100.0 <= max_d
                    else:
                        conv = False
                if not conv and (best is None or dist < best[0]):
                    best = (dist, li, ri)
        chosen = best if best is not None else fallback
        if chosen is None:
            return None
        _, li, ri = chosen
        return {
            "load_idx": li,
            "rpm_idx": ri,
            "load_bin": float(load_bins[li]),
            "rpm_bin": float(rpm_bins[ri]),
        }

    def _build_target_zone(self, sid: int, copilot: Any, s: Optional[Any], tcell: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        spec = SECTOR_SPECS[sid]
        r_lo, r_hi = spec["rpm_range"]
        t_lo, t_hi = spec["tps_range"]
        l_lo, l_hi = spec["load_range"]
        req_hold = self._req_hold(sid, s)
        cf = self.custom_focus_cell
        eff_tcell = (
            {
                "load_idx": cf["ve_load_idx"],
                "rpm_idx": cf["ve_rpm_idx"],
                "load_bin": cf["load_bin"],
                "rpm_bin": cf["rpm_bin"],
                "table_id": cf["table_id"],
                "custom": True,
            }
            if cf is not None
            else tcell
        )
        return {
            "label": (
                f"Célula Alvo ({cf['table_id'].upper()} {int(cf['load_bin'])}%@{int(cf['rpm_bin'])})"
                if cf is not None
                else spec["title"]
            ),
            "target_rpm": eff_tcell["rpm_bin"] if eff_tcell else 0.5 * (r_lo + r_hi),
            "rpm_min": r_lo,
            "rpm_max": r_hi,
            "target_tps": 0.5 * (t_lo + t_hi),
            "tps_min": t_lo,
            "tps_max": t_hi,
            "target_load": eff_tcell["load_bin"] if eff_tcell else 0.5 * (l_lo + l_hi),
            "load_min": l_lo,
            "load_max": l_hi,
            "target_gear": spec["target_gear"],
            "hold_seconds": req_hold,
            "hold_progress_sec": round(self.hold_progress_sec[sid], 2),
            "target_cell": eff_tcell,
            "custom_focus": cf is not None,
        }

    def _build_map_sync(self, sid: int, copilot: Optional[Any]) -> Dict[str, Any]:
        spec = SECTOR_SPECS[sid]
        rel = SECTOR_MAP_RELATIONS.get(sid, {"primary": "ve", "maps": ["ve"]})
        highlighted = list(rel["maps"])
        active_set = set(self.active_targets)
        primary = rel["primary"]
        if active_set:
            if primary not in active_set:
                in_sec = [m for m in highlighted if m in active_set]
                primary = in_sec[0] if in_sec else self.active_targets[0]

        l_lo, l_hi = spec["load_range"]
        r_lo, r_hi = spec["rpm_range"]
        roi: Dict[str, Any] = {
            "load_min": l_lo,
            "load_max": l_hi,
            "rpm_min": r_lo,
            "rpm_max": r_hi,
            "total_cells": 0,
            "converged_cells": 0,
            "collecting_cells": 0,
            "stuck_cells": 0,
            "pending_cells": 0,
            "progress_pct": 0.0,
            "cell_states": {},
        }
        ign_roi: Dict[str, Any] = {
            "load_min": l_lo,
            "load_max": l_hi,
            "rpm_min": r_lo,
            "rpm_max": r_hi,
            "total_cells": 0,
            "converged_cells": 0,
            "collecting_cells": 0,
            "stuck_cells": 0,
            "pending_cells": 0,
            "progress_pct": 0.0,
            "cell_states": {},
        }
        vvt_roi: Dict[str, Any] = {
            "load_min": 40.0 if sid == 6 else l_lo,
            "load_max": 100.0 if sid == 6 else l_hi,
            "rpm_min": 1400.0 if sid == 6 else r_lo,
            "rpm_max": 4900.0 if sid == 6 else r_hi,
            "total_cells": 0,
            "converged_cells": 0,
            "stuck_cells": 0,
            "cell_states": {},
        }

        if copilot is not None:
            min_samp = int(copilot.cfg.min_samples_cell)
            max_d = float(copilot.cfg.max_converged_ve_delta_pct)
            if 1 <= sid <= 6:
                for li, lv in enumerate(copilot.cfg.load_bins):
                    if not (l_lo <= lv <= l_hi):
                        continue
                    for ri, rv in enumerate(copilot.cfg.rpm_bins):
                        if not (r_lo <= rv <= r_hi):
                            continue
                        key = f"{li}:{ri}"
                        roi["total_cells"] += 1
                        if self.cell_stuck_sec[li][ri] >= 6.0:
                            st_lbl = "stuck"
                            roi["stuck_cells"] += 1
                        elif sid == 4:
                            ec = self.ego_cell_cnt[li][ri]
                            if ec >= 20:
                                st_lbl = "converged"
                                roi["converged_cells"] += 1
                            elif ec > 0:
                                st_lbl = "collecting"
                                roi["collecting_cells"] += 1
                            else:
                                st_lbl = "pending"
                                roi["pending_cells"] += 1
                        else:
                            cnt = copilot.sample_cnt[li][ri]
                            ws = copilot.weight_sum[li][ri]
                            if cnt >= min_samp and ws > 0.0:
                                mult = copilot.ratio_wsum[li][ri] / ws
                                t_ve = float(copilot.base_ve_table[li][ri]) * mult
                                c_ve = max(1.0, float(copilot.current_ve_table[li][ri]))
                                if abs((t_ve - c_ve) / c_ve) * 100.0 <= max_d:
                                    st_lbl = "converged"
                                    roi["converged_cells"] += 1
                                else:
                                    st_lbl = "collecting"
                                    roi["collecting_cells"] += 1
                            elif cnt > 0:
                                st_lbl = "collecting"
                                roi["collecting_cells"] += 1
                            else:
                                st_lbl = "pending"
                                roi["pending_cells"] += 1
                        roi["cell_states"][key] = st_lbl
                if roi["total_cells"] > 0:
                    roi["progress_pct"] = round((roi["converged_cells"] / roi["total_cells"]) * 100.0, 1)

            mt = copilot.multitable
            if 1 <= sid <= 6:
                for li, lv in enumerate(mt.ign_load_bins):
                    if not (l_lo <= lv <= l_hi):
                        continue
                    for ri, rv in enumerate(mt.ign_rpm_bins):
                        if not (r_lo <= rv <= r_hi):
                            continue
                        key = f"{li}:{ri}"
                        ign_roi["total_cells"] += 1
                        if mt.ign_knock_hits[li][ri] > 0 or (lv >= 85.0 and mt.ign_table[li][ri] > 28):
                            st_lbl = "stuck"
                            ign_roi["stuck_cells"] += 1
                        elif mt.ign_visits[li][ri] >= 10:
                            st_lbl = "converged"
                            ign_roi["converged_cells"] += 1
                        elif mt.ign_visits[li][ri] > 0:
                            st_lbl = "collecting"
                            ign_roi["collecting_cells"] += 1
                        else:
                            st_lbl = "pending"
                            ign_roi["pending_cells"] += 1
                        ign_roi["cell_states"][key] = st_lbl
                if ign_roi["total_cells"] > 0:
                    ign_roi["progress_pct"] = round((ign_roi["converged_cells"] / ign_roi["total_cells"]) * 100.0, 1)

            for li, lv in enumerate(mt.vvt_load_bins):
                for ri, rv in enumerate(mt.vvt_rpm_bins):
                    bad_hits = mt.vvt_idle_on_hits[li][ri] + mt.vvt_hi_on_hits[li][ri]
                    in_vvt_roi = (1400.0 <= rv <= 4900.0 and lv >= 40.0) if sid == 6 else (l_lo <= lv <= l_hi and r_lo <= rv <= r_hi)
                    if bad_hits >= 5 and mt.vvt_table[li][ri] > 0.0:
                        vvt_roi["cell_states"][f"{li}:{ri}"] = "stuck"
                        vvt_roi["stuck_cells"] += 1
                        vvt_roi["total_cells"] += 1
                    elif in_vvt_roi and sid in (2, 3, 6):
                        vvt_roi["total_cells"] += 1
                        if (sid == 2 and mt.vvt_table[li][ri] == 0.0) or (sid == 6 and mt.vvt_table[li][ri] > 0.0):
                            vvt_roi["cell_states"][f"{li}:{ri}"] = "converged"
                            vvt_roi["converged_cells"] += 1
                        else:
                            vvt_roi["cell_states"][f"{li}:{ri}"] = "pending"

        return {
            "primary_map": primary,
            "highlighted_maps": highlighted,
            "active_targets": list(self.active_targets),
            "sector_maps": {str(k): list(v["maps"]) for k, v in SECTOR_MAP_RELATIONS.items()},
            "custom_focus_cell": dict(self.custom_focus_cell) if self.custom_focus_cell is not None else None,
            "roi": roi,
            "ign_roi": ign_roi,
            "vvt_roi": vvt_roi,
        }

    def analyze_map_coherence(self, sid: int, copilot: Optional[Any]) -> Dict[str, Any]:
        """Audit full-region coverage, 2D VE smoothness/monotonicity, ignition safety, VANOS & Page 15 coherence."""
        spec = SECTOR_SPECS[sid]
        req_cov = float(spec.get("min_roi_coverage_pct", 0.0)) if self.stage_gate_mode == "manual_confirm" else 0.0
        checks: List[Dict[str, Any]] = []
        anomalies: List[str] = []
        blocking = 0
        score = 100

        if copilot is None:
            return {
                "score": 0,
                "verdict": "REVISAR",
                "roi_coverage_pct": 0.0,
                "roi_converged": 0,
                "roi_total": 0,
                "req_coverage_pct": req_cov,
                "blocking_issues": 0,
                "checks": [],
                "anomalies": ["Aguardando conexão da ECU para auditar o mapa."],
                "ready_message": "Conecte a ECU para iniciar a auditoria de coerência.",
            }

        msync = self._build_map_sync(sid, copilot)
        roi = msync["roi"]
        roi_total = int(roi["total_cells"])
        roi_conv = int(roi["converged_cells"])
        roi_cov = float(roi["progress_pct"]) if roi_total > 0 else 100.0

        # 1) Full-Region Coverage check (for 2D map stages)
        if sid in (2, 3, 4, 6) and roi_total > 0:
            cov_ok = roi_cov >= (req_cov if req_cov > 0.0 else 1.0)
            if not cov_ok and req_cov > 0.0:
                score -= min(35, int((req_cov - roi_cov) * 0.6))
            checks.append({
                "id": "roi_coverage",
                "label": "Cobertura Total da Região",
                "status": "ok" if cov_ok else "warn",
                "detail": f"{roi_conv}/{roi_total} células convergidas ({roi_cov:.0f}%)" + (f" · meta >= {req_cov:.0f}%" if req_cov > 0 else ""),
            })
            if not cov_ok and req_cov > 0.0:
                anomalies.append(f"Região parcial: {roi_conv}/{roi_total} células ({roi_cov:.0f}%). Cubra >= {req_cov:.0f}% da ROI antes de avançar.")

        # 2) VE 2D Smoothness & Load Monotonicity inside active ROI (or entire map on Sector 7)
        ve = copilot.current_ve_table
        lb = copilot.cfg.load_bins
        rb = copilot.cfg.rpm_bins
        l_lo, l_hi = (0.0, 120.0) if sid == 7 else spec["load_range"]
        r_lo, r_hi = (0.0, 9000.0) if sid == 7 else spec["rpm_range"]
        grad_limit = 7 if sid == 2 else (11 if sid in (3, 4) else 14)
        max_ve_step = 0
        worst_pair = ""
        mono_drops: List[str] = []

        roi_lis = [i for i, lv in enumerate(lb) if l_lo <= lv <= l_hi]
        roi_ris = [j for j, rv in enumerate(rb) if r_lo <= rv <= r_hi]
        for li in roi_lis:
            for ri in roi_ris:
                v = int(ve[li][ri])
                if li + 1 in roi_lis:
                    d = abs(int(ve[li + 1][ri]) - v)
                    if d > max_ve_step:
                        max_ve_step = d
                        worst_pair = f"{int(lb[li])}->{int(lb[li+1])}%@{int(rb[ri])}"
                    # Check unexpected sharp VE drop as load increases
                    if int(ve[li + 1][ri]) < v - 6:
                        mono_drops.append(f"{int(lb[li+1])}%@{int(rb[ri])} ({int(ve[li+1][ri]) - v:+d})")
                if ri + 1 in roi_ris:
                    d = abs(int(ve[li][ri + 1]) - v)
                    if d > max_ve_step:
                        max_ve_step = d
                        worst_pair = f"{int(lb[li])}%@{int(rb[ri])}->{int(rb[ri+1])}"

        if sid in (2, 3, 4, 6, 7):
            ve_smooth_ok = max_ve_step <= grad_limit
            if not ve_smooth_ok:
                score -= 15
                anomalies.append(f"Degrau VE de {max_ve_step} pts em {worst_pair} (ideal <= {grad_limit} pts) — suavize vizinhos.")
            checks.append({
                "id": "ve_smoothness",
                "label": "Suavidade 2D do Mapa VE",
                "status": "ok" if ve_smooth_ok else "warn",
                "detail": f"Degrau máx {max_ve_step} pts (teto {grad_limit})" + (f" em {worst_pair}" if worst_pair and not ve_smooth_ok else ""),
            })
            mono_ok = len(mono_drops) == 0
            if not mono_ok:
                score -= 10
                anomalies.append(f"Queda abrupta de VE ao subir carga em: {', '.join(mono_drops[:3])}.")
            checks.append({
                "id": "ve_monotonicity",
                "label": "Progressão VE vs Carga",
                "status": "ok" if mono_ok else "warn",
                "detail": "Superfície coerente com aumento de carga" if mono_ok else f"{len(mono_drops)} inversão(ões): {', '.join(mono_drops[:2])}",
            })

        # 3) Ignition WOT cap (<= 28 deg @ >= 85% load) & step smoothness (<= 4 deg) + Knock
        mt = copilot.multitable
        if sid in (6, 7):
            wot_viol = sum(
                1 for li in range(16) if mt.ign_load_bins[li] >= 85.0
                for ri in range(16) if mt.ign_table[li][ri] > 28
            )
            knock_tot = sum(sum(r) for r in mt.ign_knock_hits)
            max_ign_step = 0
            for li in range(16):
                for ri in range(16):
                    iv = int(mt.ign_table[li][ri])
                    if li + 1 < 16:
                        max_ign_step = max(max_ign_step, abs(int(mt.ign_table[li + 1][ri]) - iv))
                    if ri + 1 < 16:
                        max_ign_step = max(max_ign_step, abs(int(mt.ign_table[li][ri + 1]) - iv))
            if wot_viol > 0 or knock_tot > 0:
                blocking += 1
                score -= 35
                anomalies.append(f"Ignição insegura: {wot_viol} célula(s) > 28° em WOT e {knock_tot} evento(s) knock.")
            checks.append({
                "id": "ign_safety",
                "label": "Ignição WOT ≤ 28° & Zero Knock",
                "status": "fail" if (wot_viol > 0 or knock_tot > 0) else ("ok" if max_ign_step <= 5 else "warn"),
                "detail": f"WOT violações: {wot_viol} · Knock: {knock_tot} · Degrau máx: {max_ign_step}°",
            })

        # 4) VANOS window audit (Idle <1400 & High >=4900 must be OFF — both static table & runtime hits)
        if sid in (2, 6, 7):
            vvt_bad = sum(
                1 for li in range(8) for ri in range(8)
                if mt.vvt_table[li][ri] > 0.0 and (
                    (mt.vvt_rpm_bins[ri] < 1400.0 and mt.vvt_load_bins[li] <= 30.0)
                    or mt.vvt_rpm_bins[ri] >= 4900.0
                    or (mt.vvt_idle_on_hits[li][ri] + mt.vvt_hi_on_hits[li][ri]) >= 5
                )
            )
            if vvt_bad > 0:
                blocking += 1
                score -= 20
                anomalies.append(f"VANOS acionado indevidamente em {vvt_bad} célula(s) de lenta/alta RPM.")
            checks.append({
                "id": "vanos_window",
                "label": "Janela VANOS (1500–4800 RPM)",
                "status": "fail" if vvt_bad > 0 else "ok",
                "detail": "Janela limpa (OFF em lenta e >= 4900 RPM)" if vvt_bad == 0 else f"{vvt_bad} célula(s) fora da janela",
            })

        # 5) Page 15 ITB Switchpoint / NL-TPS monotonicity check
        if sid in (3, 5, 7) and mt.page15_cfg is not None and not mt.page15_cfg.is_erased_or_uninitialized():
            p15 = mt.page15_cfg
            nl_ok = all(p15.nl_tps_out_vals_pct[i] <= p15.nl_tps_out_vals_pct[i + 1] for i in range(len(p15.nl_tps_out_vals_pct) - 1))
            if not nl_ok:
                score -= 10
                anomalies.append("Curva Non-Linear TPS não monotônica na Page 15.")
            checks.append({
                "id": "p15_curves",
                "label": "Curvas M52 Page 15 (ITB / NL-TPS)",
                "status": "ok" if nl_ok else "warn",
                "detail": "Curvas monotônicas e dentro das travas" if nl_ok else "Revise monotonicidade da curva NL-TPS",
            })

        score = max(0, min(100, score))
        verdict = "BLOQUEADO" if blocking > 0 else ("COERENTE" if score >= 85 and not anomalies else "REVISAR")
        if blocking > 0:
            ready_msg = "Resolva as anomalias bloqueantes listadas acima antes de avançar."
        elif self.ready_for_advance:
            ready_msg = f"Etapa {sid} validada ({score}/100 · {verdict}). Revise o mapa e clique em Confirmar e Avançar quando estiver pronto."
        else:
            ready_msg = f"Continue estabilizando as células pendentes da região ({roi_conv}/{roi_total} convergidas)." if roi_total > 0 else "Complete os critérios técnicos da etapa."

        return {
            "score": score,
            "verdict": verdict,
            "roi_coverage_pct": round(roi_cov, 1),
            "roi_converged": roi_conv,
            "roi_total": roi_total,
            "req_coverage_pct": req_cov,
            "blocking_issues": blocking,
            "checks": checks,
            "anomalies": anomalies[:6],
            "ready_message": ready_msg,
        }

    def _evaluate_sector(self, sid: int, s: Optional[Any], copilot: Any, alerts_now: Dict[str, bool]) -> Tuple[bool, Dict[str, Any]]:
        spec = SECTOR_SPECS[sid]
        l_lo, l_hi = spec["load_range"]
        r_lo, r_hi = spec["rpm_range"]
        hold = self.hold_progress_sec[sid]
        req_hold = self._req_hold(sid, s)
        hold_ok_eps = (hold + 1e-9) >= req_hold
        critical = bool(
            alerts_now.get("overheat_critical", False)
            or alerts_now.get("low_ram", False)
            or alerts_now.get("lean_danger", False)
        )
        errs = self.sector_afr_errs[sid]
        mean_err = (sum(errs) / len(errs)) if errs else 0.0
        mt = copilot.multitable

        if sid == 0:
            if s is not None:
                checks, all_ok = self._eval_koeo_checks(s, copilot, alerts_now)
            else:
                checks, all_ok = dict(self.koeo_checks), self.koeo_all_ok
            done = bool(all_ok and hold_ok_eps and s is not None)
            return done, {"koeo_checks": checks, "all_sensors_ok": all_ok, "hold_ok": hold_ok_eps}

        if sid == 1:
            clt_ok = s is not None and (75.0 <= s.clt < 100.0)
            sync_ok = s is not None and bool(s.has_sync)
            batt_ok = s is not None and (s.battery_v >= 12.2)
            hold_ok = hold_ok_eps
            done = bool(clt_ok and sync_ok and batt_ok and hold_ok and not critical)
            wue_summary = {
                b: (round(sum(q) / len(q), 2) if q else None) for b, q in self.wue_errs.items()
            }
            return done, {
                "clt_ok": clt_ok,
                "sync_ok": sync_ok,
                "batt_ok": batt_ok,
                "hold_ok": hold_ok,
                "req_hold_s": req_hold,
                "wue_afr_err_by_clt": wue_summary,
                "dfco_note": "Mantenha dfcoMinCLT >= 55 °C durante aquecimento.",
            }

        if sid == 2:
            filled = copilot._region_filled_cells(l_lo, l_hi, r_lo, r_hi)
            max_d = copilot._region_max_delta_pct(l_lo, l_hi, r_lo, r_hi)
            rpm_std = _stddev(self.recent_rpm)
            clt_ok = s is not None and (s.clt < 100.0)
            vvt_idle_bad = sum(sum(r) for r in mt.vvt_idle_on_hits) >= 5 or (s is not None and s.vvt_duty >= 40.0)
            afr_ok = bool(errs) and (mean_err <= 0.35)
            delta_ok = max_d <= 2.5
            std_ok = rpm_std <= 45.0
            done = bool(
                hold_ok_eps and filled >= 1 and afr_ok and delta_ok and std_ok and clt_ok and (not vvt_idle_bad) and (not critical)
            )
            return done, {
                "hold_ok": hold_ok_eps,
                "filled_cells": filled,
                "req_cells": 1,
                "mean_afr_err": round(mean_err, 3),
                "max_delta_pct": round(max_d, 2),
                "rpm_std": round(rpm_std, 1),
                "clt_ok": clt_ok,
                "vanos_idle_ok": not vvt_idle_bad,
            }

        if sid == 3:
            filled = copilot._region_filled_cells(l_lo, l_hi, r_lo, r_hi)
            max_d = copilot._region_max_delta_pct(l_lo, l_hi, r_lo, r_hi)
            itb_mt = sum(1 for h in mt.itb_hits if len(h) >= 8)
            itb_cp = sum(1 for h in copilot.itb_switch_hits.values() if len(h) >= 5)
            itb_buckets = max(itb_mt, itb_cp)
            afr_ok = bool(errs) and (mean_err <= 0.35)
            delta_ok = max_d <= 2.5
            done = bool(
                hold_ok_eps and filled >= 6 and itb_buckets >= 2 and afr_ok and delta_ok and (not critical)
            )
            return done, {
                "hold_ok": hold_ok_eps,
                "filled_cells": filled,
                "req_cells": 6,
                "itb_buckets_measured": itb_buckets,
                "req_itb_buckets": 2,
                "mean_afr_err": round(mean_err, 3),
                "max_delta_pct": round(max_d, 2),
            }

        if sid == 4:
            ego_cells = 0
            for li, lv in enumerate(copilot.cfg.load_bins):
                if l_lo <= lv <= l_hi:
                    for ri, rv in enumerate(copilot.cfg.rpm_bins):
                        if r_lo <= rv <= r_hi and self.ego_cell_cnt[li][ri] >= 20:
                            ego_cells += 1
            mean_ego_delta = (sum(p[1] - 100.0 for p in self.recent_ego) / len(self.recent_ego)) if self.recent_ego else 0.0
            hunt_rate, hunt_amp = _hunting_metrics(self.recent_ego)
            ego_ok = bool(self.recent_ego) and (abs(mean_ego_delta) <= 2.5)
            afr_ok = bool(errs) and (mean_err <= 0.30)
            hunt_ok = hunt_rate < 2.5
            done = bool(
                hold_ok_eps and ego_cells >= 4 and ego_ok and afr_ok and hunt_ok and (not critical)
            )
            return done, {
                "hold_ok": hold_ok_eps,
                "ego_cells_ready": ego_cells,
                "req_cells": 4,
                "mean_ego_delta_pct": round(mean_ego_delta, 2),
                "mean_afr_err": round(mean_err, 3),
                "hunting_rate_per_3s": round(hunt_rate, 2),
                "hunting_max_amp": round(hunt_amp, 2),
                "ego_delay_stable": hunt_ok,
            }

        if sid == 5:
            tin = list(copilot.tipin_errors)
            tout = list(copilot.tipout_errors)
            tin_avg = (sum(tin) / len(tin)) if tin else 0.0
            tout_avg = (sum(tout) / len(tout)) if tout else 0.0
            done = bool(
                len(tin) >= 3
                and len(tout) >= 3
                and abs(tin_avg) <= 0.45
                and abs(tout_avg) <= 0.50
                and self.dfco_verified_count >= 1
                and self.false_lean_in_dfco == 0
                and (not critical)
            )
            return done, {
                "tipin_count": len(tin),
                "tipout_count": len(tout),
                "tipin_avg_err": round(tin_avg, 3) if tin else None,
                "tipout_avg_err": round(tout_avg, 3) if tout else None,
                "dfco_verified_count": self.dfco_verified_count,
                "false_lean_in_dfco": self.false_lean_in_dfco,
            }

        if sid == 6:
            filled = copilot._region_filled_cells(l_lo, l_hi, r_lo, r_hi)
            max_d = copilot._region_max_delta_pct(l_lo, l_hi, r_lo, r_hi)
            knock_pending = sum(sum(r) for r in mt.ign_knock_hits)
            wot_violations = sum(
                1
                for li in range(16)
                if mt.ign_load_bins[li] >= 85.0
                for ri in range(16)
                if mt.ign_table[li][ri] > 28
            )
            vvt_bad = sum(
                1
                for li in range(8)
                for ri in range(8)
                if (mt.vvt_idle_on_hits[li][ri] + mt.vvt_hi_on_hits[li][ri]) >= 5 and mt.vvt_table[li][ri] > 0.0
            )
            clt_ok = s is not None and (s.clt < 100.0)
            afr_ok = bool(errs) and (mean_err <= 0.35)
            delta_ok = max_d <= 2.5
            lean_ok = (not alerts_now.get("lean_danger", False)) and (self.sector6_lean_events == 0)
            done = bool(
                hold_ok_eps
                and filled >= 4
                and afr_ok
                and delta_ok
                and knock_pending == 0
                and wot_violations == 0
                and vvt_bad == 0
                and lean_ok
                and clt_ok
                and (not critical)
            )
            return done, {
                "hold_ok": hold_ok_eps,
                "filled_cells": filled,
                "req_cells": 4,
                "mean_afr_err": round(mean_err, 3),
                "max_delta_pct": round(max_d, 2),
                "knock_pending": knock_pending,
                "wot_ign_violations": wot_violations,
                "vvt_bad_cells": vvt_bad,
                "lean_ok": lean_ok,
                "clt_ok": clt_ok,
            }

        all_done = all(i in self.completed_sectors for i in range(7))
        return all_done, {"all_sectors_complete": all_done}

    def diagnose_root_causes(self, s: Optional[Any], ev: Optional[Any], copilot: Any) -> List[Dict[str, Any]]:
        if s is None or copilot is None:
            return []
        cfg = copilot.cfg
        mt = copilot.multitable
        causes: List[Dict[str, Any]] = []
        min_ram = max(250, int(cfg.min_free_ram_bytes))
        ref_target = ev.afr_target if ev is not None else s.afr_target
        afr_err = s.afr - ref_target

        if s.clt >= cfg.critical_clt_alert_c:
            causes.append({
                "code": "clt_overheat",
                "severity": "critical",
                "title": "Superaquecimento crítico de CLT",
                "detail": f"CLT em {s.clt:.1f} °C (>= {cfg.critical_clt_alert_c:.0f} °C).",
                "recommendation": "Pare ou alivie carga imediatamente e verifique ventoinha/arrefecimento.",
            })
        elif s.clt >= cfg.max_clt_alert_c:
            causes.append({
                "code": "clt_overheat",
                "severity": "high",
                "title": "Temperatura de água elevada",
                "detail": f"CLT em {s.clt:.1f} °C (>= {cfg.max_clt_alert_c:.0f} °C).",
                "recommendation": "Reduza carga e confirme acionamento da ventoinha.",
            })

        if isinstance(s.free_ram_bytes, bool) or not math.isfinite(s.free_ram_bytes) or int(s.free_ram_bytes) < min_ram:
            causes.append({
                "code": "low_ecu_ram",
                "severity": "critical",
                "title": "Memória SRAM livre da ECU baixa",
                "detail": f"freeRAM={s.free_ram_bytes} B (< {min_ram} B).",
                "recommendation": "Burn EEPROM bloqueado. Verifique firmware e conexão serial antes de gravar.",
            })

        if getattr(copilot, "_last_lean_danger", False):
            causes.append({
                "code": "lean_under_load",
                "severity": "critical",
                "title": "Mistura pobre sob carga",
                "detail": f"AFR {s.afr:.2f} vs alvo {ref_target:.2f} sob carga {s.load:.0f}%.",
                "recommendation": "Alivie o pé imediatamente e enriqueça a célula VE antes de repetir carga.",
            })

        batt_std = _stddev(self.recent_batt)
        if (
            (s.battery_v < cfg.critical_idle_battery_v and s.rpm >= 450.0)
            or (s.battery_v < cfg.min_battery_v and s.rpm > 1000.0)
            or (s.rpm < 1200.0 and len(self.recent_batt) >= 5 and batt_std > 0.45)
        ):
            causes.append({
                "code": "voltage_drop",
                "severity": "high",
                "title": "Queda ou oscilação de tensão de bateria",
                "detail": f"Bateria {s.battery_v:.2f} V (std {batt_std:.2f} V) @ {s.rpm:.0f} RPM.",
                "recommendation": "Cheque alternador, aterramento e tabela de correção de tensão dos injetores.",
            })

        li, ri = copilot.active_cell if copilot.active_cell is not None else (0, 0)
        ve = copilot.current_ve_table
        grad_thresh = 8 if self.current_sector == 2 else 12
        max_grad = 0
        for dl, dr in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nli, nri = li + dl, ri + dr
            if 0 <= nli < 16 and 0 <= nri < 16:
                g = abs(int(ve[li][ri]) - int(ve[nli][nri]))
                if g > max_grad:
                    max_grad = g
        if max_grad >= grad_thresh:
            causes.append({
                "code": "ve_steep_gradient",
                "severity": "medium",
                "title": "Degrau acentuado na tabela VE",
                "detail": f"Diferença de {max_grad} pontos VE adjacente à célula [{li},{ri}] (limite {grad_thresh}).",
                "recommendation": "Suavize os vizinhos da célula VE para evitar oscilação de AFR/RPM.",
            })

        hunt_rate, hunt_amp = _hunting_metrics(self.recent_ego)
        ego_std = _stddev([p[1] for p in self.recent_ego]) if self.recent_ego else 0.0
        if (hunt_rate >= 2.5 and hunt_amp >= 0.30) or (len(self.recent_ego) >= 8 and ego_std >= 4.0):
            causes.append({
                "code": "ego_pid_hunting",
                "severity": "high",
                "title": "Oscilação (hunting) na malha EGO PID",
                "detail": f"Taxa {hunt_rate:.1f} cruz./3s, amp {hunt_amp:.2f} AFR, std(EGO) {ego_std:.1f}%.",
                "recommendation": "Aumente egoDelayMs ou reduza ganho proporcional do PID da wideband.",
            })

        if abs(s.ego_corr - 100.0) >= 9.0:
            causes.append({
                "code": "ego_pid_saturated",
                "severity": "high",
                "title": "Correção EGO saturada no limite (±10%)",
                "detail": f"egoCorrection={s.ego_corr:.1f}% atingindo o teto do egoLimit.",
                "recommendation": "Ajuste a tabela VE base na célula atual antes de depender da malha fechada.",
            })

        if self.current_sector == 4 and self._ego_sluggish_sec + 1e-9 >= 3.0:
            causes.append({
                "code": "ego_pid_sluggish",
                "severity": "medium",
                "title": "Resposta EGO PID lenta ou travada",
                "detail": f"|AFR-alvo|={abs(afr_err):.2f} por {self._ego_sluggish_sec:.1f} s com |EGO-100| < 1%.",
                "recommendation": "Verifique se a malha fechada está ativa (authority/CLT/RPM) e reduza egoDelayMs se excessivo.",
            })

        _, _, ct_card = mt._propose_charge_temp()
        if (s.iat >= 45.0 and afr_err > 0.30) or ct_card["changed_count"] > 0:
            causes.append({
                "code": "heat_soak_charge_temp",
                "severity": "medium",
                "title": "Deriva por heat-soak (Charge Temp IAT/CLT)",
                "detail": f"IAT {s.iat:.1f} °C, erro AFR {afr_err:+.2f}, {ct_card['changed_count']} ajuste(s) pendente(s).",
                "recommendation": "Aplique a proposta de Charge Temp Blending (Page 15) para compensar IAT quente.",
            })

        if s.baro_kpa >= 70.0:
            ratio = s.map_kpa / s.baro_kpa
            if 0.85 <= ratio <= 0.95 and abs(afr_err) >= 0.45:
                causes.append({
                    "code": "itb_switchpoint_step",
                    "severity": "medium",
                    "title": "Degrau próximo ao ITB Switchpoint (~90% Baro)",
                    "detail": f"MAP/Baro={ratio*100:.1f}%, TPS={s.tps:.1f}%, erro AFR {afr_err:+.2f}.",
                    "recommendation": "Recalibre a curva itbSwitchTps ou suavize a transição SD ↔ Alpha-N.",
                })

        tin = copilot.tipin_errors
        tout = copilot.tipout_errors
        tin_avg = (sum(tin) / len(tin)) if tin else 0.0
        tout_avg = (sum(tout) / len(tout)) if tout else 0.0
        if (tin and abs(tin_avg) > 0.45) or (tout and abs(tout_avg) > 0.50):
            causes.append({
                "code": "xtau_transient_error",
                "severity": "medium",
                "title": "Erro de transiente X-Tau (filme na parede)",
                "detail": f"Tip-in {tin_avg:+.2f} AFR ({len(tin)} ev.), Tip-out {tout_avg:+.2f} AFR ({len(tout)} ev.).",
                "recommendation": "Aplique os ajustes de xtauPuddleFrac/xtauEvapTime/xtauRpmMult na Page 15.",
            })

        if s.vvt_duty >= 40.0 and ((400.0 <= s.rpm < 1400.0) or s.rpm >= 4900.0):
            causes.append({
                "code": "vanos_misplaced",
                "severity": "medium",
                "title": "VANOS acionado fora da janela ideal",
                "detail": f"VVT duty {s.vvt_duty:.0f}% @ {s.rpm:.0f} RPM.",
                "recommendation": "Desligue o VANOS (0%) em marcha lenta (< 1400 RPM) e alta rotação (>= 4900 RPM).",
            })

        base_v = max(1, int(copilot.base_ve_table[li][ri]))
        cur_v = int(ve[li][ri])
        max_frac = cfg.max_ve_delta_pct / 100.0
        lo_ve = max(1, int(math.ceil(base_v * (1.0 - max_frac))))
        hi_ve = min(255, int(math.floor(base_v * (1.0 + max_frac))))
        ws = copilot.weight_sum[li][ri]
        raw_exceeds = (
            copilot.sample_cnt[li][ri] >= cfg.min_samples_cell
            and ws > 0.0
            and abs(((copilot.ratio_wsum[li][ri] / ws) - 1.0) * 100.0) >= cfg.max_ve_delta_pct
        )
        at_edge = (base_v > 1 and (cur_v <= lo_ve or cur_v >= hi_ve) and cur_v != base_v and abs(afr_err) > 0.35)
        if raw_exceeds or at_edge:
            causes.append({
                "code": "ve_clamp_ceiling",
                "severity": "high",
                "title": "Célula VE saturada na trava ±8%",
                "detail": f"Célula [{li},{ri}] VE={cur_v} (base {base_v}, janela [{lo_ve}..{hi_ve}]).",
                "recommendation": "Edite manualmente a célula VE com critério ou aplique nova rodada após revisar base VE.",
            })

        causes.sort(key=lambda c: (_SEVERITY_RANK.get(c["severity"], 9), c["code"]))
        return causes

    def observe_sample(
        self,
        s: Any,
        ev: Optional[Any],
        is_steady: bool,
        dt_step: float,
        copilot: Any,
        alerts_now: Dict[str, bool],
    ) -> None:
        self._last_sample = s
        self._last_ev = ev
        self._last_alerts = dict(alerts_now)
        self._sample_ticks += 1

        sid = self.current_sector
        spec = SECTOR_SPECS[sid]
        r_lo, r_hi = spec["rpm_range"]
        t_lo, t_hi = spec["tps_range"]
        l_lo, l_hi = spec["load_range"]

        if copilot.active_cell is not None:
            li, ri = copilot.active_cell
            self._active_li, self._active_ri = li, ri
            self._active_load_bin = float(copilot.cfg.load_bins[li])
            self._active_rpm_bin = float(copilot.cfg.rpm_bins[ri])
        else:
            li, ri = self._active_li, self._active_ri

        in_tps = (t_lo <= s.tps <= t_hi) or (sid == 0 and s.rpm < 100.0)
        in_zone = (r_lo <= s.rpm <= r_hi) and in_tps and (l_lo <= s.load <= l_hi)
        self.in_target_zone = in_zone

        ref_target = ev.afr_target if ev is not None else s.afr_target
        afr_err = s.afr - ref_target
        abs_err = abs(afr_err)

        self.recent_rpm.append(s.rpm)
        self.recent_afr_err.append(afr_err)
        self.recent_batt.append(s.battery_v)
        self.recent_adv.append(s.advance_deg)

        # DFCO verification (Sector 5)
        if s.dfco_active:
            if alerts_now.get("lean_danger", False):
                self.false_lean_in_dfco += 1
            elif (not self._prev_dfco) and alerts_now.get("cutoff_suppressed", False):
                self.dfco_verified_count += 1
        self._prev_dfco = bool(s.dfco_active)

        if sid == 6 and alerts_now.get("lean_danger", False):
            self.sector6_lean_events += 1

        # WUE CLT bucket audit (Sector 1)
        if sid == 1 and s.rpm >= 450.0 and s.clt < 75.0:
            bkt = _wue_bucket(s.clt)
            if bkt is not None and 9.5 <= s.afr <= 18.0 and ref_target > 10.0:
                self.wue_errs[bkt].append(afr_err)

        # EGO active tracking (Sector 4)
        if (
            in_zone
            and sid == 4
            and (not alerts_now.get("cutoff_suppressed", False))
            and 10.5 <= s.afr <= 16.5
            and s.clt >= 60.0
        ):
            self.ego_cell_cnt[li][ri] += 1
            self.ego_cell_delta_sum[li][ri] += (s.ego_corr - 100.0)
            self.recent_ego.append((s.t_sec, s.ego_corr, afr_err))
        elif (
            sid != 4
            and is_steady
            and abs(s.ego_corr - 100.0) >= 0.1
            and 10.5 <= s.afr <= 16.5
        ):
            self.recent_ego.append((s.t_sec, s.ego_corr, afr_err))

        # EGO sluggish timer (Sector 4)
        if sid == 4 and abs_err >= 0.50 and abs(s.ego_corr - 100.0) < 1.0 and s.rpm >= 1000.0 and s.clt >= 70.0:
            self._ego_sluggish_sec += dt_step
        else:
            self._ego_sluggish_sec = 0.0

        # Sector 0 checks
        koeo_ok = True
        if sid == 0:
            self.koeo_checks, self.koeo_all_ok = self._eval_koeo_checks(s, copilot, alerts_now)
            koeo_ok = self.koeo_all_ok

        # Sync score (0..100)
        critical = bool(
            alerts_now.get("overheat_critical", False)
            or alerts_now.get("low_ram", False)
            or alerts_now.get("lean_danger", False)
        )
        if critical or sid == 7:
            score = 0.0 if critical else (100.0 if not alerts_now.get("overheat", False) else 80.0)
            if critical:
                self.streak_sec = 0.0
                self.out_of_zone_sec = 0.0
                self.combo_multiplier = 1.0
        else:
            t_rpm = 0.5 * (r_lo + r_hi)
            t_tps = 0.5 * (t_lo + t_hi)
            t_load = 0.5 * (l_lo + l_hi)
            rpm_pts = _axis_pts(s.rpm, t_rpm, r_lo, r_hi, 25.0)
            tps_pts = 20.0 if (sid == 0 and s.rpm < 100.0) else _axis_pts(s.tps, t_tps, t_lo, t_hi, 20.0)
            load_pts = _axis_pts(s.load, t_load, l_lo, l_hi, 20.0)
            jitter = (
                min(1.0, abs(s.tps_dot) / max(1.0, copilot.cfg.max_abs_tps_dot))
                + min(1.0, abs(s.map_dot) / max(1.0, copilot.cfg.max_abs_map_dot))
                + min(1.0, abs(s.rpm_dot) / max(1.0, copilot.cfg.max_abs_rpm_dot))
            ) / 3.0
            stab_pts = 20.0 if (sid == 0 and s.rpm < 100.0) else 20.0 * (1.0 - 0.5 * jitter)
            if sid == 0:
                req_checks = [v for k, v in self.koeo_checks.items() if k != "reset_prevent_ok"]
                prec_pts = 15.0 * (sum(1 for v in req_checks if v) / max(1, len(req_checks)))
            elif sid == 4:
                afr_term = max(0.0, 1.0 - abs_err / 2.0)
                ed = abs(s.ego_corr - 100.0)
                ego_term = 1.0 if ed <= 2.5 else max(0.0, 1.0 - (ed - 2.5) / 10.0)
                prec_pts = 15.0 * (0.5 * afr_term + 0.5 * ego_term)
            elif sid == 1 and s.clt < 75.0:
                prec_pts = 15.0 * max(0.5, 1.0 - abs_err / 3.0)
            else:
                prec_pts = 15.0 * max(0.0, 1.0 - abs_err / 2.0)
            score = max(0.0, min(100.0, rpm_pts + tps_pts + load_pts + stab_pts + prec_pts))

        self.sync_score = score
        self.sync_score_ema = max(0.0, min(100.0, 0.25 * score + 0.75 * self.sync_score_ema))

        if sid < 7 and not critical:
            req_hold = self._req_hold(sid, s, latch_warm=True)
            prev_hold = self.hold_progress_sec[sid]
            if in_zone and score >= 70.0:
                self.out_of_zone_sec = 0.0
                self.streak_sec += dt_step
                if self.streak_sec > self.best_streak_sec:
                    self.best_streak_sec = self.streak_sec
                self.combo_multiplier = _combo_for_streak(self.streak_sec)

                can_hold = True
                if sid == 0 and not koeo_ok:
                    can_hold = False
                elif sid == 1 and not (75.0 <= s.clt < 100.0 and s.has_sync and s.battery_v >= 12.2):
                    can_hold = False
                if can_hold:
                    self.hold_progress_sec[sid] = prev_hold + dt_step
                    pts = int(round((score / 10.0) * self.combo_multiplier * dt_step * 10.0))
                    if pts > 0:
                        self.precision_points += pts
                    if sid in (2, 3, 4, 6) and (is_steady or (sid == 4 and not alerts_now.get("cutoff_suppressed", False))):
                        self.sector_afr_errs[sid].append(abs_err)
            else:
                self.out_of_zone_sec += dt_step
                if self.out_of_zone_sec > 1.5:
                    self.streak_sec = 0.0
                    self.combo_multiplier = 1.0

            # Persistence / stuck cell timer
            cell_ok = True
            if sid in (2, 3, 6):
                cell_ok = abs_err <= 0.35
                if sid == 2 and len(self.recent_rpm) >= 10 and _stddev(self.recent_rpm) > 45.0:
                    cell_ok = False
            elif sid == 4:
                cell_ok = (abs_err <= 0.30) and (abs(s.ego_corr - 100.0) <= 2.5)
            elif sid == 0:
                cell_ok = koeo_ok
            elif sid == 1:
                cell_ok = (s.clt < 75.0) or (75.0 <= s.clt < 100.0 and s.has_sync and s.battery_v >= 12.2)

            if in_zone and (not cell_ok):
                self.cell_stuck_sec[li][ri] += dt_step
            elif cell_ok:
                self.cell_stuck_sec[li][ri] = max(0.0, self.cell_stuck_sec[li][ri] - dt_step)

            stuck_val = self.cell_stuck_sec[li][ri]
            hold_now = self.hold_progress_sec[sid]
            crossed_hold = (prev_hold + 1e-9) < req_hold <= (hold_now + 1e-9)
            crossed_stuck = (stuck_val + 1e-9) >= 6.0 and (stuck_val - dt_step + 1e-9) < 6.0
            crossed_debug = (stuck_val + 1e-9) >= 10.0 and (stuck_val - dt_step + 1e-9) < 10.0

            if (self._sample_ticks % 5 == 0) or crossed_hold or crossed_stuck or crossed_debug or sid == 5:
                done, crit = self._evaluate_sector(sid, s, copilot, alerts_now)
                if done and self.stage_gate_mode == "manual_confirm":
                    req_cov = float(SECTOR_SPECS[sid].get("min_roi_coverage_pct", 0.0))
                    coh = self.analyze_map_coherence(sid, copilot)
                    cov_ok = (req_cov <= 0.0) or (float(coh.get("roi_coverage_pct", 0.0)) >= req_cov)
                    done = bool(cov_ok and coh.get("blocking_issues", 0) == 0)
                    crit["roi_coverage_pct"] = coh.get("roi_coverage_pct", 0.0)
                    crit["req_coverage_pct"] = req_cov
                self._last_criteria = crit
                if done:
                    if self.stage_gate_mode == "manual_confirm":
                        # Do NOT rush/auto-jump: enter calm review state and wait for explicit tuner confirmation!
                        self.ready_for_advance = True
                        self.persistence_status = "tracking"
                        self.stuck_cell = None
                    else:
                        self.completed_sectors.add(sid)
                        self.current_sector = sid + 1
                        self.ready_for_advance = False
                        self.persistence_status = "tracking"
                        self.stuck_cell = None
                        if sid + 1 == 7:
                            self.completed_sectors.add(7)
                        elif sid + 1 == 1:
                            self._wue_started_warm = None
                else:
                    self.ready_for_advance = False
                    over_hold = req_hold > 0.0 and (hold_now + 1e-9) >= req_hold
                    if (stuck_val + 1e-9) >= 10.0 or (self.apply_cycles[sid] >= 2 and ((stuck_val + 1e-9) >= 1.0 or over_hold)):
                        self.persistence_status = "debug_active"
                    elif (stuck_val + 1e-9) >= 6.0 or over_hold:
                        self.persistence_status = "insisting"
                    else:
                        self.persistence_status = "tracking"

                    if self.persistence_status in ("insisting", "debug_active"):
                        self.stuck_cell = {
                            "load_idx": li,
                            "rpm_idx": ri,
                            "load_bin": self._active_load_bin,
                            "rpm_bin": self._active_rpm_bin,
                            "stuck_sec": round(stuck_val, 1),
                        }
                    else:
                        self.stuck_cell = None

                    if self.persistence_status == "debug_active" and (s.t_sec - self._last_debug_t >= 2.0 or s.t_sec < self._last_debug_t):
                        causes = self.diagnose_root_causes(s, ev, copilot)
                        self.last_root_causes = causes
                        self._last_debug_t = s.t_sec
                        self.debug_history.append({
                            "t_sec": round(s.t_sec, 1),
                            "sector_id": sid,
                            "stuck_cell": dict(self.stuck_cell) if self.stuck_cell else None,
                            "codes": [c["code"] for c in causes],
                        })

    def snapshot_state(self, copilot: Any = None, dirty_pages: Optional[List[int]] = None) -> Dict[str, Any]:
        sid = self.current_sector
        spec = SECTOR_SPECS[sid]
        s = self._last_sample
        ev = self._last_ev
        if copilot is not None:
            tcell = self._pick_target_cell(sid, copilot, s)
            tzone = self._build_target_zone(sid, copilot, s, tcell)
            _, crit = self._evaluate_sector(sid, s, copilot, self._last_alerts)
            root_causes = self.diagnose_root_causes(s, ev, copilot) if s is not None else list(self.last_root_causes)
        else:
            tcell = None
            tzone = {
                "label": spec["title"],
                "target_rpm": 0.5 * sum(spec["rpm_range"]),
                "rpm_min": spec["rpm_range"][0],
                "rpm_max": spec["rpm_range"][1],
                "target_tps": 0.5 * sum(spec["tps_range"]),
                "tps_min": spec["tps_range"][0],
                "tps_max": spec["tps_range"][1],
                "target_load": 0.5 * sum(spec["load_range"]),
                "load_min": spec["load_range"][0],
                "load_max": spec["load_range"][1],
                "target_gear": spec["target_gear"],
                "hold_seconds": float(spec["hold_s"]),
                "hold_progress_sec": round(self.hold_progress_sec[sid], 2),
                "target_cell": None,
            }
            crit = dict(self._last_criteria)
            root_causes = list(self.last_root_causes)

        req_hold = tzone["hold_seconds"]
        hold_now = self.hold_progress_sec[sid]
        progress_pct = 100.0 if (sid == 7 or req_hold <= 0.0) else round(min(100.0, (hold_now / req_hold) * 100.0), 1)

        sectors_list = []
        for i in range(8):
            sp = SECTOR_SPECS[i]
            sectors_list.append({
                "id": i,
                "key": sp["key"],
                "title": sp["title"],
                "target_gear": sp["target_gear"],
                "completed": i in self.completed_sectors,
                "active": i == sid,
                "hold_progress_sec": round(self.hold_progress_sec[i], 1),
                "hold_seconds": self._req_hold(i, s),
                "apply_cycles": self.apply_cycles[i],
            })

        min_ram = max(250, int(copilot.cfg.min_free_ram_bytes)) if copilot is not None else 250
        final_checklist = {
            "auto_burn": False,
            "all_sectors_complete": all(i in self.completed_sectors for i in range(7)),
            "completed_count": sum(1 for i in range(7) if i in self.completed_sectors),
            "total_sectors": 7,
            "dirty_pages": list(dirty_pages) if dirty_pages is not None else [],
            "free_ram_ok": s is not None and (not isinstance(s.free_ram_bytes, bool)) and math.isfinite(s.free_ram_bytes) and int(s.free_ram_bytes) >= min_ram,
            "clt_ok": s is not None and math.isfinite(s.clt) and s.clt < 100.0,
            "global_score": round(self.sync_score_ema, 1),
            "precision_points": int(self.precision_points),
        }

        coherence = self.analyze_map_coherence(sid, copilot)
        return {
            "current_sector": sid,
            "sector_key": spec["key"],
            "sector_title": spec["title"],
            "instruction": spec["instruction"],
            "rationale": spec.get("rationale", ""),
            "prerequisites": list(spec.get("prerequisites", [])),
            "check_guidance": spec.get("check_guidance", ""),
            "stage_gate_mode": self.stage_gate_mode,
            "ready_for_advance": bool(self.ready_for_advance and sid < 7),
            "coherence": coherence,
            "progress_pct": progress_pct,
            "completed_sectors": sorted(self.completed_sectors),
            "sectors": sectors_list,
            "target_zone": tzone,
            "active_cell": {
                "load_idx": self._active_li,
                "rpm_idx": self._active_ri,
                "load_bin": self._active_load_bin,
                "rpm_bin": self._active_rpm_bin,
                "in_target_zone": bool(self.in_target_zone),
            },
            "gamification": {
                "sync_score": round(self.sync_score, 1),
                "sync_score_ema": round(self.sync_score_ema, 1),
                "streak_sec": round(self.streak_sec, 1),
                "best_streak_sec": round(self.best_streak_sec, 1),
                "combo_multiplier": self.combo_multiplier,
                "precision_points": int(self.precision_points),
            },
            "sync_score": round(self.sync_score, 1),
            "sync_score_ema": round(self.sync_score_ema, 1),
            "streak_sec": round(self.streak_sec, 1),
            "combo_multiplier": self.combo_multiplier,
            "precision_points": int(self.precision_points),
            "persistence": {
                "status": self.persistence_status,
                "apply_cycles": self.apply_cycles[sid],
                "stuck_cell": dict(self.stuck_cell) if self.stuck_cell else None,
            },
            "criteria": crit,
            "koeo_checks": dict(self.koeo_checks),
            "koeo_acked": self.koeo_acked,
            "ecu_meta": {
                "ecu_signature": self.ecu_signature,
                "page15_writable": self.page15_writable,
                "is_v3_fw": "2025.01.7" in self.ecu_signature,
            },
            "root_causes": root_causes,
            "debug_history": list(self.debug_history)[-20:],
            "final_checklist": final_checklist,
            "map_sync": self._build_map_sync(sid, copilot),
        }


def diagnose_root_causes(s: Any, ev: Any, copilot: Any) -> List[Dict[str, Any]]:
    """Module-level convenience wrapper for deterministic root-cause diagnosis."""
    if copilot is not None and hasattr(copilot, "missions") and copilot.missions is not None:
        return copilot.missions.diagnose_root_causes(s, ev, copilot)
    return CalibrationMissionManager().diagnose_root_causes(s, ev, copilot)
