#!/usr/bin/env python3
"""
copilot/m52_multitable_optimizer.py
Multi-Table Adaptive Auto-Tuner (Co-Pilot v5) for BMW E36 M52B28 ITB (Speeduino 202501.7 M52 v3).

Covers 7 additional tables alongside Page 2 (VE):
  - Page 15 (offsets 106..199, 94 bytes, requires Speeduino 2025.01.7 M52 v3):
      1. itb_switch  : itbSwitchTps[6] vs itbRpmBins (median 87..93% Baro detections)
      2. nl_tps      : nlTpsOutVals[8] vs nlTpsRawBins (airflow slope linearisation for ITBs)
      3. charge_temp : ctCltWeightLow[6] & ctCltWeightHigh[6] (IAT/CLT heat-soak regression)
      4. xtau        : xtauPuddleFrac[4], xtauEvapTime[4], xtauRpmMult[4] (Tip-In/Out ethanol film)
      5. ego_delay   : egoDelayMs[6] vs egoDelayRpmBins (AFR zero-crossing hunting controller)
  - Page 3 (288 bytes):
      6. ign         : advTable1[16][16] (Knock retard -2/-1 deg + isolated spike smoothing, max 28 deg WOT)
  - Page 7 (240 bytes):
      7. vvt         : vvtTable[8][8] (VANOS On/Off idle-drag & high-RPM deactivation audit)

All EEPROM writes stay STRICTLY manual. Every optimizer enforces bounded memory & hard safety clamps.
"""

from __future__ import annotations

import copy
import math
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict, List, Optional, Tuple


M52_FLAG_NL_TPS = 1 << 0
M52_FLAG_ITB_LOAD = 1 << 1
M52_FLAG_CHARGE_TEMP = 1 << 2
M52_FLAG_XTAU = 1 << 3
M52_FLAG_EGO_DELAY = 1 << 4
M52_FLAG_TPS_FAILSAFE = 1 << 5
M52_FLAG_ITB_IGN_VVT = 1 << 6
M52_FLAG_REV_HYST = 1 << 7


def _require_finite(v: Any, name: str = "value") -> float:
    if isinstance(v, bool):
        raise ValueError(f"{name} must be numeric, not bool")
    fv = float(v)
    if not math.isfinite(fv):
        raise ValueError(f"{name} must be finite, got {v!r}")
    return fv


def _clamp_int(v: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(round(_require_finite(v)))))


def _clamp_float(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, _require_finite(v)))


@dataclass
class M52Page15Config:
    """Exact 94-byte binary mirror of struct m52_adv_config_t (Page 15 offsets 106..199)."""

    m52_adv_flags: int = 0xB4  # ChargeTemp + EgoDelay + TpsFail + RevHyst
    nl_tps_raw_bins_pct: List[float] = field(default_factory=lambda: [0.0, 2.0, 5.0, 10.0, 20.0, 40.0, 70.0, 100.0])
    nl_tps_out_vals_pct: List[float] = field(default_factory=lambda: [0.0, 8.0, 18.0, 30.0, 48.0, 70.0, 88.0, 100.0])
    itb_rpm_bins: List[int] = field(default_factory=lambda: [800, 1500, 2500, 4000, 5500, 7000])
    itb_switch_tps_pct: List[float] = field(default_factory=lambda: [4.0, 6.0, 9.0, 14.0, 20.0, 27.0])
    itb_switch_load_pct: List[int] = field(default_factory=lambda: [50, 50, 50, 50, 50, 50])
    itb_baro_switch_pct: int = 90
    itb_blend_band_pct: float = 2.0
    ct_rpm_bins: List[int] = field(default_factory=lambda: [800, 1400, 2200, 3200, 4500, 6500])
    ct_clt_weight_low: List[int] = field(default_factory=lambda: [40, 32, 24, 15, 8, 4])
    ct_clt_weight_high: List[int] = field(default_factory=lambda: [15, 10, 6, 3, 2, 0])
    xtau_clt_bins_c: List[int] = field(default_factory=lambda: [20, 45, 70, 90])
    xtau_puddle_frac: List[int] = field(default_factory=lambda: [48, 36, 26, 20])
    xtau_evap_ms: List[int] = field(default_factory=lambda: [650, 420, 260, 180])
    xtau_rpm_bins: List[int] = field(default_factory=lambda: [800, 2000, 4000, 6500])
    xtau_rpm_mult: List[int] = field(default_factory=lambda: [120, 100, 75, 55])
    xtau_max_add_pct: int = 80
    xtau_max_cut_pct: int = 35
    ego_delay_rpm_bins: List[int] = field(default_factory=lambda: [800, 1500, 2500, 3500, 5000, 6500])
    ego_delay_ms: List[int] = field(default_factory=lambda: [480, 320, 220, 160, 120, 100])
    tps_fail_min_adc: int = 15
    tps_fail_max_adc: int = 252
    tps_fail_fallback_pct: float = 0.0
    rev_soft_fine_rpm: int = 50
    rev_hard_hyst_rpm: int = 120

    @classmethod
    def from_bytes(cls, buf: bytes) -> "M52Page15Config":
        if len(buf) != 94:
            raise ValueError(f"Expected 94 bytes for M52Page15Config, got {len(buf)}")
        return cls(
            m52_adv_flags=int(buf[0]),
            nl_tps_raw_bins_pct=[round(buf[1 + i] * 0.5, 1) for i in range(8)],
            nl_tps_out_vals_pct=[round(buf[9 + i] * 0.5, 1) for i in range(8)],
            itb_rpm_bins=[int(buf[17 + i]) * 100 for i in range(6)],
            itb_switch_tps_pct=[round(buf[23 + i] * 0.5, 1) for i in range(6)],
            itb_switch_load_pct=[int(buf[29 + i]) for i in range(6)],
            itb_baro_switch_pct=int(buf[35]),
            itb_blend_band_pct=round(buf[36] * 0.5, 1),
            ct_rpm_bins=[int(buf[37 + i]) * 100 for i in range(6)],
            ct_clt_weight_low=[int(buf[43 + i]) for i in range(6)],
            ct_clt_weight_high=[int(buf[49 + i]) for i in range(6)],
            xtau_clt_bins_c=[int(buf[55 + i]) - 40 for i in range(4)],
            xtau_puddle_frac=[int(buf[59 + i]) for i in range(4)],
            xtau_evap_ms=[int(buf[63 + i]) * 10 for i in range(4)],
            xtau_rpm_bins=[int(buf[67 + i]) * 100 for i in range(4)],
            xtau_rpm_mult=[int(buf[71 + i]) for i in range(4)],
            xtau_max_add_pct=int(buf[75]),
            xtau_max_cut_pct=int(buf[76]),
            ego_delay_rpm_bins=[int(buf[77 + i]) * 100 for i in range(6)],
            ego_delay_ms=[int(buf[83 + i]) * 10 for i in range(6)],
            tps_fail_min_adc=int(buf[89]),
            tps_fail_max_adc=int(buf[90]),
            tps_fail_fallback_pct=round(buf[91] * 0.5, 1),
            rev_soft_fine_rpm=int(buf[92]) * 10,
            rev_hard_hyst_rpm=int(buf[93]) * 10,
        )

    def to_bytes(self) -> bytes:
        expected_lens = (
            ("nl_tps_raw_bins_pct", 8),
            ("nl_tps_out_vals_pct", 8),
            ("itb_rpm_bins", 6),
            ("itb_switch_tps_pct", 6),
            ("itb_switch_load_pct", 6),
            ("ct_rpm_bins", 6),
            ("ct_clt_weight_low", 6),
            ("ct_clt_weight_high", 6),
            ("xtau_clt_bins_c", 4),
            ("xtau_puddle_frac", 4),
            ("xtau_evap_ms", 4),
            ("xtau_rpm_bins", 4),
            ("xtau_rpm_mult", 4),
            ("ego_delay_rpm_bins", 6),
            ("ego_delay_ms", 6),
        )
        for attr, exp_len in expected_lens:
            arr = getattr(self, attr)
            if len(arr) != exp_len:
                raise ValueError(f"M52Page15Config.{attr} must have length {exp_len}, got {len(arr)}")
        out = bytearray(94)
        out[0] = _clamp_int(self.m52_adv_flags, 0, 255)
        for i in range(8):
            out[1 + i] = _clamp_int(self.nl_tps_raw_bins_pct[i] * 2.0, 0, 200)
            out[9 + i] = _clamp_int(self.nl_tps_out_vals_pct[i] * 2.0, 0, 200)
        for i in range(6):
            out[17 + i] = _clamp_int(self.itb_rpm_bins[i] / 100.0, 0, 255)
            out[23 + i] = _clamp_int(self.itb_switch_tps_pct[i] * 2.0, 0, 200)
            out[29 + i] = _clamp_int(self.itb_switch_load_pct[i], 10, 90)
        out[35] = _clamp_int(self.itb_baro_switch_pct, 50, 100)
        out[36] = _clamp_int(self.itb_blend_band_pct * 2.0, 0, 40)
        for i in range(6):
            out[37 + i] = _clamp_int(self.ct_rpm_bins[i] / 100.0, 0, 255)
            out[43 + i] = _clamp_int(self.ct_clt_weight_low[i], 0, 100)
            out[49 + i] = _clamp_int(self.ct_clt_weight_high[i], 0, 100)
        for i in range(4):
            out[55 + i] = _clamp_int(self.xtau_clt_bins_c[i] + 40, 0, 255)
            out[59 + i] = _clamp_int(self.xtau_puddle_frac[i], 0, 80)
            out[63 + i] = _clamp_int(self.xtau_evap_ms[i] / 10.0, 1, 255)
            out[67 + i] = _clamp_int(self.xtau_rpm_bins[i] / 100.0, 0, 255)
            out[71 + i] = _clamp_int(self.xtau_rpm_mult[i], 20, 250)
        out[75] = _clamp_int(self.xtau_max_add_pct, 0, 150)
        out[76] = _clamp_int(self.xtau_max_cut_pct, 0, 60)
        for i in range(6):
            out[77 + i] = _clamp_int(self.ego_delay_rpm_bins[i] / 100.0, 0, 255)
            out[83 + i] = _clamp_int(self.ego_delay_ms[i] / 10.0, 0, 255)
        out[89] = _clamp_int(self.tps_fail_min_adc, 0, 255)
        out[90] = _clamp_int(self.tps_fail_max_adc, 0, 255)
        out[91] = _clamp_int(self.tps_fail_fallback_pct * 2.0, 0, 200)
        out[92] = _clamp_int(self.rev_soft_fine_rpm / 10.0, 0, 9)
        out[93] = _clamp_int(self.rev_hard_hyst_rpm / 10.0, 0, 50)
        return bytes(out)

    def is_erased_or_uninitialized(self) -> bool:
        if not (self.itb_rpm_bins and self.ct_rpm_bins and self.xtau_rpm_bins and self.ego_delay_rpm_bins):
            return True
        all_zero_curves = (
            max(self.itb_rpm_bins) == 0
            and max(self.ct_rpm_bins) == 0
            and max(self.xtau_rpm_bins) == 0
            and max(self.ego_delay_rpm_bins) == 0
        )
        erased_ff_curves = (
            (self.m52_adv_flags == 0xFF and self.rev_soft_fine_rpm > 90)
            or (
                min(self.itb_rpm_bins) >= 25500
                and min(self.ct_rpm_bins) >= 25500
                and min(self.ego_delay_rpm_bins) >= 25500
            )
            or (
                self.itb_baro_switch_pct >= 255
                and self.rev_soft_fine_rpm >= 2550
                and self.rev_hard_hyst_rpm >= 2550
            )
        )
        return all_zero_curves or erased_ff_curves

    def to_dict(self) -> Dict[str, Any]:
        return {
            "m52_adv_flags": int(self.m52_adv_flags),
            "nl_tps_raw_bins_pct": list(self.nl_tps_raw_bins_pct),
            "nl_tps_out_vals_pct": list(self.nl_tps_out_vals_pct),
            "itb_rpm_bins": list(self.itb_rpm_bins),
            "itb_switch_tps_pct": list(self.itb_switch_tps_pct),
            "itb_switch_load_pct": list(self.itb_switch_load_pct),
            "itb_baro_switch_pct": int(self.itb_baro_switch_pct),
            "itb_blend_band_pct": float(self.itb_blend_band_pct),
            "ct_rpm_bins": list(self.ct_rpm_bins),
            "ct_clt_weight_low": list(self.ct_clt_weight_low),
            "ct_clt_weight_high": list(self.ct_clt_weight_high),
            "xtau_clt_bins_c": list(self.xtau_clt_bins_c),
            "xtau_puddle_frac": list(self.xtau_puddle_frac),
            "xtau_evap_ms": list(self.xtau_evap_ms),
            "xtau_rpm_bins": list(self.xtau_rpm_bins),
            "xtau_rpm_mult": list(self.xtau_rpm_mult),
            "xtau_max_add_pct": int(self.xtau_max_add_pct),
            "xtau_max_cut_pct": int(self.xtau_max_cut_pct),
            "ego_delay_rpm_bins": list(self.ego_delay_rpm_bins),
            "ego_delay_ms": list(self.ego_delay_ms),
            "tps_fail_min_adc": int(self.tps_fail_min_adc),
            "tps_fail_max_adc": int(self.tps_fail_max_adc),
            "tps_fail_fallback_pct": float(self.tps_fail_fallback_pct),
            "rev_soft_fine_rpm": int(self.rev_soft_fine_rpm),
            "rev_hard_hyst_rpm": int(self.rev_hard_hyst_rpm),
        }

    def apply_field_edit(self, field: str, value: Any, index: Optional[int] = None) -> Tuple[Any, Any]:
        scalar_int = {
            "m52_adv_flags",
            "itb_baro_switch_pct",
            "xtau_max_add_pct",
            "xtau_max_cut_pct",
            "tps_fail_min_adc",
            "tps_fail_max_adc",
            "rev_soft_fine_rpm",
            "rev_hard_hyst_rpm",
        }
        scalar_float = {"itb_blend_band_pct", "tps_fail_fallback_pct"}
        list_int = {
            "itb_rpm_bins",
            "itb_switch_load_pct",
            "ct_rpm_bins",
            "ct_clt_weight_low",
            "ct_clt_weight_high",
            "xtau_clt_bins_c",
            "xtau_puddle_frac",
            "xtau_evap_ms",
            "xtau_rpm_bins",
            "xtau_rpm_mult",
            "ego_delay_rpm_bins",
            "ego_delay_ms",
        }
        list_float = {"nl_tps_raw_bins_pct", "nl_tps_out_vals_pct", "itb_switch_tps_pct"}

        def _sync_roundtrip() -> None:
            rt = M52Page15Config.from_bytes(self.to_bytes())
            for k, v in rt.to_dict().items():
                setattr(self, k, v)

        if field == "flag_bit":
            if index is None or isinstance(index, bool) or not isinstance(index, int) or not (0 <= index <= 7):
                raise ValueError(f"Invalid flag_bit index: {index}")
            bit = index
            old = bool(self.m52_adv_flags & (1 << bit))
            if isinstance(value, bool):
                enabled = value
            elif isinstance(value, int) and value in (0, 1):
                enabled = bool(value)
            elif isinstance(value, str):
                tok = value.strip().lower()
                if tok in ("1", "true", "on", "yes"):
                    enabled = True
                elif tok in ("0", "false", "off", "no"):
                    enabled = False
                else:
                    raise ValueError(f"Invalid flag_bit value: {value!r}")
            else:
                raise ValueError(f"Invalid flag_bit value: {value!r}")
            prev_flags = self.m52_adv_flags
            try:
                if enabled:
                    self.m52_adv_flags |= (1 << bit)
                else:
                    self.m52_adv_flags &= ~(1 << bit)
                _sync_roundtrip()
            except Exception:
                self.m52_adv_flags = prev_flags
                raise
            return old, bool(self.m52_adv_flags & (1 << bit))

        if field in scalar_int:
            fv = _require_finite(value, field)
            old = getattr(self, field)
            try:
                setattr(self, field, int(round(fv)))
                _sync_roundtrip()
            except Exception:
                setattr(self, field, old)
                raise
            return old, getattr(self, field)

        if field in scalar_float:
            fv = _require_finite(value, field)
            old = getattr(self, field)
            try:
                setattr(self, field, fv)
                _sync_roundtrip()
            except Exception:
                setattr(self, field, old)
                raise
            return old, getattr(self, field)

        if field in list_int or field in list_float:
            arr = getattr(self, field)
            if index is None or isinstance(index, bool) or not isinstance(index, int) or not (0 <= index < len(arr)):
                raise ValueError(f"Invalid index {index} for field '{field}'")
            fv = _require_finite(value, field)
            idx = index
            old = arr[idx]
            try:
                arr[idx] = fv if field in list_float else int(round(fv))
                _sync_roundtrip()
            except Exception:
                arr[idx] = old
                raise
            return old, getattr(self, field)[idx]

        raise ValueError(f"Unknown Page 15 field: '{field}'")


def _find_bracket(val: float, bins: List[float]) -> Tuple[int, int, float]:
    if not bins or isinstance(val, bool) or not math.isfinite(val):
        return 0, 0, 0.0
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


def _lin_slope_x_vs_y(pts: List[Tuple[float, float]]) -> Tuple[float, float]:
    """Return (slope dy/dx, x_spread) for bounded regression."""
    clean = [
        (float(x), float(y))
        for x, y in pts
        if not isinstance(x, bool)
        and not isinstance(y, bool)
        and math.isfinite(x)
        and math.isfinite(y)
    ]
    n = len(clean)
    if n < 2:
        return 0.0, 0.0
    xs = [p[0] for p in clean]
    ys = [p[1] for p in clean]
    try:
        spread = max(xs) - min(xs)
        if not math.isfinite(spread):
            return 0.0, 0.0
        mx = sum(xs) / n
        my = sum(ys) / n
        den = sum((x - mx) ** 2 for x in xs)
        if not math.isfinite(den) or den < 1e-6:
            return 0.0, spread
        num = sum((x - mx) * (y - my) for x, y in clean)
        slope = num / den
    except OverflowError:
        return 0.0, 0.0
    if not math.isfinite(slope):
        return 0.0, 0.0
    return slope, spread


class MultiTableOptimizer:
    """Thread-safe adaptive optimizer across Page 3, Page 7, and Page 15 (M52 v3)."""

    def __init__(self) -> None:
        self.page15_writable: bool = False
        self.page15_status_note: str = "Aguardando conexão ECU"

        self.page15_cfg: M52Page15Config = M52Page15Config()
        self.ign_table: List[List[int]] = [[24] * 16 for _ in range(16)]
        self.ign_rpm_bins: List[float] = [600, 900, 1100, 1500, 1800, 2100, 2600, 3000, 3500, 4000, 4500, 5000, 5500, 6000, 6500, 7000]
        self.ign_load_bins: List[float] = [16, 20, 26, 30, 36, 40, 46, 50, 56, 60, 66, 70, 80, 90, 100, 106]
        self.ign_loaded: bool = False

        self.vvt_table: List[List[float]] = [[0.0] * 8 for _ in range(8)]
        self.vvt_rpm_bins: List[float] = [900, 1000, 2000, 3000, 4000, 4100, 5000, 6000]
        self.vvt_load_bins: List[float] = [20, 30, 40, 50, 60, 70, 80, 100]
        self.vvt_loaded: bool = False

        # Bounded observation buffers
        self.itb_hits: List[Deque[float]] = [deque(maxlen=400) for _ in range(6)]
        self.nl_tps_obs: List[Deque[float]] = [deque(maxlen=300) for _ in range(8)]
        self.ct_low_obs: List[Deque[Tuple[float, float]]] = [deque(maxlen=400) for _ in range(6)]
        self.ct_high_obs: List[Deque[Tuple[float, float]]] = [deque(maxlen=400) for _ in range(6)]

        self._pending_trans: Deque[Dict[str, Any]] = deque(maxlen=150)
        self.xtau_clt_tipin: List[Deque[float]] = [deque(maxlen=80) for _ in range(4)]
        self.xtau_clt_tipout: List[Deque[float]] = [deque(maxlen=80) for _ in range(4)]
        self.xtau_rpm_tipin: List[Deque[float]] = [deque(maxlen=80) for _ in range(4)]

        # EGO oscillation tracker (steady active EGO samples per egoDelayRpmBin)
        self.ego_err_hist: List[Deque[Tuple[float, float]]] = [deque(maxlen=200) for _ in range(6)]

        # Ignition knock & visit counters
        self.ign_visits: List[List[int]] = [[0] * 16 for _ in range(16)]
        self.ign_knock_hits: List[List[int]] = [[0] * 16 for _ in range(16)]
        self._last_knock_count: Optional[int] = None

        # VVT undesirable activation counters
        self.vvt_idle_on_hits: List[List[int]] = [[0] * 8 for _ in range(8)]
        self.vvt_hi_on_hits: List[List[int]] = [[0] * 8 for _ in range(8)]

        # Live operating cursors for single-page visualization
        self.ign_active_cell: Optional[Tuple[int, int]] = None
        self.vvt_active_cell: Optional[Tuple[int, int]] = None
        self.page15_active_bins: Dict[str, int] = {
            "itb_rpm": 0,
            "nl_tps": 0,
            "ct_rpm": 0,
            "xtau_clt": 0,
            "xtau_rpm": 0,
            "ego_rpm": 0,
        }

        self.snapshots: List[Dict[str, Any]] = []

    def load_tables(
        self,
        page15_cfg: Optional[M52Page15Config] = None,
        page15_writable: bool = False,
        page15_note: str = "",
        ign_table: Optional[List[List[int]]] = None,
        ign_rpm_bins: Optional[List[float]] = None,
        ign_load_bins: Optional[List[float]] = None,
        vvt_table: Optional[List[List[float]]] = None,
        vvt_rpm_bins: Optional[List[float]] = None,
        vvt_load_bins: Optional[List[float]] = None,
    ) -> None:
        if page15_cfg is not None:
            self.page15_cfg = copy.deepcopy(page15_cfg)
        self.page15_writable = page15_writable
        self.page15_status_note = page15_note or (
            "Page 15 M52 v3 ATIVA (gravação RAM/Burn liberada)"
            if page15_writable
            else "Modo Leitura/Análise em 2025.01.6 (grave o firmware 2025.01.7 M52 v3 para aplicar Page 15)"
        )
        if ign_table is not None:
            if len(ign_table) != 16 or any(len(r) != 16 for r in ign_table):
                raise ValueError("ign_table must be 16x16")
            self.ign_table = [[int(round(_require_finite(x, "ign_table"))) for x in row] for row in ign_table]
            self.ign_loaded = True
        if ign_rpm_bins is not None and len(ign_rpm_bins) == 16:
            self.ign_rpm_bins = [_require_finite(x, "ign_rpm_bins") for x in ign_rpm_bins]
        if ign_load_bins is not None and len(ign_load_bins) == 16:
            self.ign_load_bins = [_require_finite(x, "ign_load_bins") for x in ign_load_bins]
        if vvt_table is not None:
            if len(vvt_table) != 8 or any(len(r) != 8 for r in vvt_table):
                raise ValueError("vvt_table must be 8x8")
            self.vvt_table = [[_require_finite(x, "vvt_table") for x in row] for row in vvt_table]
            self.vvt_loaded = True
        if vvt_rpm_bins is not None and len(vvt_rpm_bins) == 8:
            self.vvt_rpm_bins = [_require_finite(x, "vvt_rpm_bins") for x in vvt_rpm_bins]
        if vvt_load_bins is not None and len(vvt_load_bins) == 8:
            self.vvt_load_bins = [_require_finite(x, "vvt_load_bins") for x in vvt_load_bins]
        self.snapshots = [self._capture_snapshot("ECU Baseline")]

    def _capture_snapshot(self, label: str) -> Dict[str, Any]:
        return {
            "ts": time.time(),
            "label": label,
            "page15": copy.deepcopy(self.page15_cfg),
            "ign": [row[:] for row in self.ign_table],
            "vvt": [row[:] for row in self.vvt_table],
        }

    def push_snapshot(self, label: str = "Multi-Tabela RAM") -> None:
        self.snapshots.append(self._capture_snapshot(label))
        if len(self.snapshots) > 25:
            self.snapshots.pop(1)

    def undo(self) -> Dict[str, Any]:
        if len(self.snapshots) > 1:
            snap = self.snapshots.pop()
        elif self.snapshots:
            snap = self.snapshots[0]
        else:
            snap = self._capture_snapshot("Baseline")
        self.page15_cfg = copy.deepcopy(snap["page15"])
        self.ign_table = [row[:] for row in snap["ign"]]
        self.vvt_table = [row[:] for row in snap["vvt"]]
        self.clear_observations("all")
        return snap

    def _raw_tps_from_mapped(self, mapped_tps: float) -> float:
        """Approximate physical TPS if NL-TPS is enabled, otherwise identity."""
        if not math.isfinite(mapped_tps):
            return 0.0
        if (self.page15_cfg.m52_adv_flags & M52_FLAG_NL_TPS) == 0:
            return mapped_tps
        xs = self.page15_cfg.nl_tps_out_vals_pct
        ys = self.page15_cfg.nl_tps_raw_bins_pct
        if xs[-1] <= xs[0]:
            return mapped_tps
        if mapped_tps <= xs[0]:
            return ys[0]
        if mapped_tps >= xs[-1]:
            return ys[-1]
        for i in range(len(xs) - 1):
            if mapped_tps <= xs[i + 1]:
                span = xs[i + 1] - xs[i]
                return ys[i] + ((mapped_tps - xs[i]) / span) * (ys[i + 1] - ys[i]) if span > 0 else ys[i]
        return ys[-1]

    def observe_sample(self, s: Any, ev: Optional[Any], is_steady: bool) -> None:
        isfinite = math.isfinite
        try:
            if not (
                type(s.t_sec) is not bool and isfinite(s.t_sec)
                and type(s.rpm) is not bool and isfinite(s.rpm)
                and type(s.map_kpa) is not bool and isfinite(s.map_kpa)
                and type(s.baro_kpa) is not bool and isfinite(s.baro_kpa)
                and type(s.tps) is not bool and isfinite(s.tps)
                and type(s.afr) is not bool and isfinite(s.afr)
                and type(s.clt) is not bool and isfinite(s.clt)
                and type(s.load) is not bool and isfinite(s.load)
                and type(s.pw_ms) is not bool and isfinite(s.pw_ms)
                and type(s.vvt_duty) is not bool and isfinite(s.vvt_duty)
                and type(s.ign_load) is not bool and isfinite(s.ign_load)
                and type(s.knock_retard) is not bool and isfinite(s.knock_retard)
                and type(s.knock_count) is not bool and isfinite(s.knock_count)
            ):
                return
            if ev is not None and not (
                type(ev.rpm) is not bool and isfinite(ev.rpm)
                and type(ev.map_kpa) is not bool and isfinite(ev.map_kpa)
                and type(ev.baro_kpa) is not bool and isfinite(ev.baro_kpa)
                and type(ev.tps) is not bool and isfinite(ev.tps)
                and type(ev.afr_target) is not bool and isfinite(ev.afr_target)
                and type(ev.iat) is not bool and isfinite(ev.iat)
                and type(ev.load) is not bool and isfinite(ev.load)
                and type(ev.ego_corr) is not bool and isfinite(ev.ego_corr)
                and type(ev.tps_dot) is not bool and isfinite(ev.tps_dot)
            ):
                return
        except (TypeError, AttributeError):
            return

        # 1) Knock monitoring (Ignition Page 3) runs every sample regardless of steady-state
        ign_l = s.ign_load if s.ign_load > 0 else s.map_kpa
        ili0, ili1, ilf = _find_bracket(ign_l, self.ign_load_bins)
        iri0, iri1, irf = _find_bracket(s.rpm, self.ign_rpm_bins)
        act_li = ili1 if ilf >= 0.5 else ili0
        act_ri = iri1 if irf >= 0.5 else iri0
        self.ign_active_cell = (act_li, act_ri)
        if s.rpm >= 600:
            self.ign_visits[act_li][act_ri] += 1

        knock_event = bool(s.knock_active or (s.knock_retard > 0.0))
        if self._last_knock_count is not None and s.knock_count > self._last_knock_count:
            knock_event = True
        self._last_knock_count = int(s.knock_count)
        if knock_event and s.rpm >= 900:
            self.ign_knock_hits[act_li][act_ri] += 1

        # 2) VANOS cursor + idle/high-RPM audit (Page 7)
        vli0, vli1, vlf = _find_bracket(s.load, self.vvt_load_bins)
        vri0, vri1, vrf = _find_bracket(s.rpm, self.vvt_rpm_bins)
        v_li = vli1 if vlf >= 0.5 else vli0
        v_ri = vri1 if vrf >= 0.5 else vri0
        self.vvt_active_cell = (v_li, v_ri)
        if s.vvt_duty >= 40.0:
            if 400.0 <= s.rpm < 1400.0 and s.tps < 4.0:
                self.vvt_idle_on_hits[v_li][v_ri] += 1
            elif s.rpm >= 4900.0:
                self.vvt_hi_on_hits[v_li][v_ri] += 1

        # Live operating bin cursors for Page 15 curves
        raw_tps = self._raw_tps_from_mapped(s.tps)
        self.page15_active_bins = {
            "itb_rpm": min(range(6), key=lambda i: abs(self.page15_cfg.itb_rpm_bins[i] - s.rpm)),
            "nl_tps": min(range(8), key=lambda i: abs(self.page15_cfg.nl_tps_raw_bins_pct[i] - raw_tps)),
            "ct_rpm": min(range(6), key=lambda i: abs(self.page15_cfg.ct_rpm_bins[i] - s.rpm)),
            "xtau_clt": min(range(4), key=lambda i: abs(self.page15_cfg.xtau_clt_bins_c[i] - s.clt)),
            "xtau_rpm": min(range(4), key=lambda i: abs(self.page15_cfg.xtau_rpm_bins[i] - s.rpm)),
            "ego_rpm": min(range(6), key=lambda i: abs(self.page15_cfg.ego_delay_rpm_bins[i] - s.rpm)),
        }

        if ev is None:
            return

        # 3) ITB Switchpoint detection (~87..93% Baro)
        if ev.baro_kpa >= 70.0 and ev.tps >= 1.5 and abs(ev.tps_dot) < 20.0:
            ratio = ev.map_kpa / ev.baro_kpa
            if 0.87 <= ratio <= 0.93:
                nearest_idx = min(range(6), key=lambda i: abs(self.page15_cfg.itb_rpm_bins[i] - ev.rpm))
                if abs(self.page15_cfg.itb_rpm_bins[nearest_idx] - ev.rpm) <= 750:
                    self.itb_hits[nearest_idx].append(ev.tps)

        # 4) Non-Linear TPS observation (MAP/Baro airflow fill vs raw TPS)
        if is_steady and ev.baro_kpa >= 70.0 and 0.5 <= ev.tps <= 60.0:
            raw_t = self._raw_tps_from_mapped(ev.tps)
            b_idx = min(range(1, 7), key=lambda i: abs(self.page15_cfg.nl_tps_raw_bins_pct[i] - raw_t))
            if abs(self.page15_cfg.nl_tps_raw_bins_pct[b_idx] - raw_t) <= 6.0:
                map_frac = _clamp_float(ev.map_kpa / ev.baro_kpa, 0.25, 1.0)
                desired_out = 100.0 * ((map_frac - 0.30) / 0.70)
                if 2.0 <= desired_out <= 85.0:
                    self.nl_tps_obs[b_idx].append(desired_out)

        # 5) Charge Temp IAT-correlation regression
        if is_steady and 10.2 <= s.afr <= 17.0 and ev.afr_target > 10.0:
            ve_mult = (s.afr / ev.afr_target) * (ev.ego_corr / 100.0)
            if 0.80 <= ve_mult <= 1.25:
                ct_idx = min(range(6), key=lambda i: abs(self.page15_cfg.ct_rpm_bins[i] - ev.rpm))
                if ev.load <= 38.0:
                    self.ct_low_obs[ct_idx].append((ev.iat, ve_mult))
                elif ev.load >= 68.0:
                    self.ct_high_obs[ct_idx].append((ev.iat, ve_mult))

        # 6) X-Tau transient queueing & evaluation (Clt bins & RPM bins)
        if abs(ev.tps_dot) > 35.0 and s.clt >= 20.0 and ev.rpm >= 600:
            kind = "tipin" if ev.tps_dot > 35.0 else "tipout"
            if kind == "tipin" or (ev.rpm > 1800 and (not s.dfco_active) and s.pw_ms > 0.25):
                self._pending_trans.append({
                    "kind": kind,
                    "t_eval": s.t_sec + 0.08,
                    "target": ev.afr_target,
                    "clt": s.clt,
                    "rpm": ev.rpm,
                })
        kept: Deque[Dict[str, Any]] = deque(maxlen=150)
        for tr in self._pending_trans:
            if s.t_sec < tr["t_eval"] - 5.0 or s.t_sec > tr["t_eval"] + 5.0:
                continue
            if s.t_sec >= tr["t_eval"]:
                err = s.afr - tr["target"]
                if abs(err) <= 4.0:
                    c_idx = min(range(4), key=lambda i: abs(self.page15_cfg.xtau_clt_bins_c[i] - tr["clt"]))
                    r_idx = min(range(4), key=lambda i: abs(self.page15_cfg.xtau_rpm_bins[i] - tr["rpm"]))
                    if tr["kind"] == "tipin":
                        self.xtau_clt_tipin[c_idx].append(err)
                        self.xtau_rpm_tipin[r_idx].append(err)
                    else:
                        self.xtau_clt_tipout[c_idx].append(err)
            else:
                kept.append(tr)
        self._pending_trans = kept

        # 7) EGO Transport Delay hunting detector (steady-state EGO active)
        if is_steady and abs(ev.ego_corr - 100.0) >= 0.5 and 10.5 <= s.afr <= 16.5:
            e_idx = min(range(6), key=lambda i: abs(self.page15_cfg.ego_delay_rpm_bins[i] - ev.rpm))
            self.ego_err_hist[e_idx].append((s.t_sec, s.afr - ev.afr_target))

    # --- Per-table proposal builders ---

    def _propose_itb_switch(self) -> Tuple[List[float], Dict[str, Any]]:
        cur = list(self.page15_cfg.itb_switch_tps_pct)
        prop = list(cur)
        total_hits = sum(len(h) for h in self.itb_hits)
        measured: Dict[int, float] = {}
        for i in range(6):
            if len(self.itb_hits[i]) >= 8:
                med = float(statistics.median(self.itb_hits[i]))
                prop[i] = _clamp_float(cur[i] + _clamp_float(med - cur[i], -4.0, 4.0), 2.0, 60.0)
                prop[i] = round(prop[i] * 2.0) / 2.0
                measured[i] = prop[i]
        # Monotonicity across RPM
        for i in range(1, 6):
            if prop[i] < prop[i - 1] + 0.5:
                prop[i] = min(60.0, round((prop[i - 1] + 0.5) * 2.0) / 2.0)
        diffs = [
            {"label": f"{self.page15_cfg.itb_rpm_bins[i]} RPM", "old": cur[i], "new": prop[i], "delta": f"{prop[i]-cur[i]:+.1f}%"}
            for i in range(6) if abs(prop[i] - cur[i]) >= 0.4
        ]
        card = {
            "id": "itb_switch",
            "name": "ITB Switchpoint (TPS vs RPM)",
            "page": 15,
            "writable": self.page15_writable,
            "samples": total_hits,
            "confidence_pct": min(100, int((len(measured) / 6.0) * 100)) if measured else min(90, int((total_hits / 48.0) * 100)),
            "changed_count": len(diffs),
            "summary": f"{len(diffs)} ponto(s) ajustáveis" if diffs else ("Convergido" if measured else "Coletando amostras ~90% Baro"),
            "reason": "Detecta em que % TPS cada RPM atinge 87–93% Baro para transição SD ↔ Alpha-N sem degrau.",
            "diffs": diffs,
        }
        return prop, card

    def _propose_nl_tps(self) -> Tuple[List[float], Dict[str, Any]]:
        cur = list(self.page15_cfg.nl_tps_out_vals_pct)
        prop = list(cur)
        total_obs = sum(len(q) for q in self.nl_tps_obs)
        buckets_ready = 0
        for i in range(1, 7):
            if len(self.nl_tps_obs[i]) >= 12:
                buckets_ready += 1
                med = float(statistics.median(self.nl_tps_obs[i]))
                raw_bin = self.page15_cfg.nl_tps_raw_bins_pct[i]
                target = max(raw_bin + 1.0, min(95.0, 0.5 * cur[i] + 0.5 * med))
                prop[i] = round(_clamp_float(cur[i] + _clamp_float(target - cur[i], -4.0, 4.0), 1.0, 96.0) * 2.0) / 2.0
        prop[0], prop[7] = 0.0, 100.0
        for i in range(1, 7):
            prop[i] = max(prop[i - 1] + 1.0, min(prop[i], prop[7] - (7 - i)))
            prop[i] = round(prop[i] * 2.0) / 2.0
        diffs = [
            {"label": f"Raw {self.page15_cfg.nl_tps_raw_bins_pct[i]}%", "old": cur[i], "new": prop[i], "delta": f"{prop[i]-cur[i]:+.1f}%"}
            for i in range(8) if abs(prop[i] - cur[i]) >= 0.4
        ]
        card = {
            "id": "nl_tps",
            "name": "Non-Linear TPS Curve (8 pts)",
            "page": 15,
            "writable": self.page15_writable,
            "samples": total_obs,
            "confidence_pct": min(100, int((buckets_ready / 4.0) * 100)),
            "changed_count": len(diffs),
            "summary": f"{len(diffs)} ponto(s) ajustáveis" if diffs else "Curva progressiva alinhada",
            "reason": "Expande resolução nos primeiros 0–20% de pedal proporcionalmente à curva real de enchimento MAP/Baro das ITBs.",
            "diffs": diffs,
        }
        return prop, card

    def _propose_charge_temp(self) -> Tuple[List[int], List[int], Dict[str, Any]]:
        cur_lo = list(self.page15_cfg.ct_clt_weight_low)
        cur_hi = list(self.page15_cfg.ct_clt_weight_high)
        prop_lo = list(cur_lo)
        prop_hi = list(cur_hi)
        total_obs = sum(len(q) for q in self.ct_low_obs) + sum(len(q) for q in self.ct_high_obs)
        ready = 0
        for i in range(6):
            if len(self.ct_low_obs[i]) >= 15:
                slope, spread = _lin_slope_x_vs_y(list(self.ct_low_obs[i]))
                if spread >= 6.0:
                    ready += 1
                    # Positive slope (higher IAT -> lean -> ve_mult > 1) => heat-soak error (~0.0012..0.003/C) -> increase CLT weight
                    step = _clamp_int(slope * 1500.0, -6, 6)
                    if abs(slope) >= 0.0012 and step != 0:
                        prop_lo[i] = _clamp_int(cur_lo[i] + step, 0, 65)
            if len(self.ct_high_obs[i]) >= 15:
                slope_h, spread_h = _lin_slope_x_vs_y(list(self.ct_high_obs[i]))
                if spread_h >= 6.0:
                    ready += 1
                    step_h = _clamp_int(slope_h * 1200.0, -4, 4)
                    if abs(slope_h) >= 0.0012 and step_h != 0:
                        prop_hi[i] = _clamp_int(cur_hi[i] + step_h, 0, 25)
        for i in range(1, 6):
            if prop_lo[i] > prop_lo[i - 1]:
                prop_lo[i] = prop_lo[i - 1]
            if prop_hi[i] > prop_hi[i - 1]:
                prop_hi[i] = prop_hi[i - 1]

        diffs = []
        for i in range(6):
            if prop_lo[i] != cur_lo[i]:
                diffs.append({"label": f"Low@{self.page15_cfg.ct_rpm_bins[i]}", "old": cur_lo[i], "new": prop_lo[i], "delta": f"{prop_lo[i]-cur_lo[i]:+d}%CLT"})
            if prop_hi[i] != cur_hi[i]:
                diffs.append({"label": f"High@{self.page15_cfg.ct_rpm_bins[i]}", "old": cur_hi[i], "new": prop_hi[i], "delta": f"{prop_hi[i]-cur_hi[i]:+d}%CLT"})
        card = {
            "id": "charge_temp",
            "name": "Charge Temp Blending (IAT/CLT)",
            "page": 15,
            "writable": self.page15_writable,
            "samples": total_obs,
            "confidence_pct": min(100, int((ready / 3.0) * 100)) if ready else min(60, int((total_obs / 90.0) * 60)),
            "changed_count": len(diffs),
            "summary": f"{len(diffs)} peso(s) contra heat-soak" if diffs else "Sem deriva térmica significativa",
            "reason": "Regressão linear de VE vs IAT no trânsito quente: ajusta peso CLT/IAT para eliminar empobrecimento por heat-soak.",
            "diffs": diffs,
        }
        return prop_lo, prop_hi, card

    def _propose_xtau(self) -> Tuple[List[int], List[int], List[int], Dict[str, Any]]:
        cur_x = list(self.page15_cfg.xtau_puddle_frac)
        cur_t = list(self.page15_cfg.xtau_evap_ms)
        cur_r = list(self.page15_cfg.xtau_rpm_mult)
        prop_x, prop_t, prop_r = list(cur_x), list(cur_t), list(cur_r)
        total_ev = sum(len(q) for q in self.xtau_clt_tipin) + sum(len(q) for q in self.xtau_clt_tipout)
        for i in range(4):
            if len(self.xtau_clt_tipin[i]) >= 3:
                mean_in = sum(self.xtau_clt_tipin[i]) / len(self.xtau_clt_tipin[i])
                if abs(mean_in) >= 0.4:
                    # Lean tip-in (+AFR) -> needs larger adhesion fraction X
                    prop_x[i] = _clamp_int(cur_x[i] + _clamp_int(mean_in * 3.0, -5, 5), 10, 65)
            if len(self.xtau_clt_tipout[i]) >= 3:
                mean_out = sum(self.xtau_clt_tipout[i]) / len(self.xtau_clt_tipout[i])
                if abs(mean_out) >= 0.5:
                    # Rich tip-out (-AFR) -> puddle evaporates slower than modeled -> increase Tau slightly or reduce X
                    step_t = _clamp_int(-mean_out * 25.0, -60, 60)
                    prop_t[i] = int(round(_clamp_int(cur_t[i] + step_t, 100, 1200) / 10.0) * 10)
            if len(self.xtau_rpm_tipin[i]) >= 3:
                mean_r = sum(self.xtau_rpm_tipin[i]) / len(self.xtau_rpm_tipin[i])
                if abs(mean_r) >= 0.5:
                    # Lean tip-in (+AFR) -> needs longer tauMs (higher rpmMult) to sustain tip-in enrichment
                    prop_r[i] = _clamp_int(cur_r[i] + _clamp_int(mean_r * 3.0, -5, 5), 40, 150)

        for i in range(1, 4):
            if prop_x[i] > prop_x[i - 1]:
                prop_x[i] = prop_x[i - 1]
            if prop_t[i] > prop_t[i - 1]:
                prop_t[i] = prop_t[i - 1]
            if prop_r[i] > prop_r[i - 1]:
                prop_r[i] = prop_r[i - 1]

        diffs = []
        for i in range(4):
            c = self.page15_cfg.xtau_clt_bins_c[i]
            if prop_x[i] != cur_x[i]:
                diffs.append({"label": f"X@{c}°C", "old": cur_x[i], "new": prop_x[i], "delta": f"{prop_x[i]-cur_x[i]:+d}%"})
            if prop_t[i] != cur_t[i]:
                diffs.append({"label": f"Tau@{c}°C", "old": cur_t[i], "new": prop_t[i], "delta": f"{prop_t[i]-cur_t[i]:+d}ms"})
            if prop_r[i] != cur_r[i]:
                diffs.append({"label": f"Mult@{self.page15_cfg.xtau_rpm_bins[i]}", "old": cur_r[i], "new": prop_r[i], "delta": f"{prop_r[i]-cur_r[i]:+d}%"})
        card = {
            "id": "xtau",
            "name": "Wall-Wetting X-Tau (Etanol)",
            "page": 15,
            "writable": self.page15_writable,
            "samples": total_ev,
            "confidence_pct": min(100, int((total_ev / 12.0) * 100)),
            "changed_count": len(diffs),
            "summary": f"{len(diffs)} ajuste(s) Tip-In/Out" if diffs else "Transientes dentro da meta",
            "reason": "Analisa picos pobres/ricos 80ms após pisadas (TPSdot >35%/s) e alívios para calibrar adesão X e evaporação Tau.",
            "diffs": diffs,
        }
        return prop_x, prop_t, prop_r, card

    def _propose_ego_delay(self) -> Tuple[List[int], Dict[str, Any]]:
        cur = list(self.page15_cfg.ego_delay_ms)
        prop = list(cur)
        total_pts = sum(len(q) for q in self.ego_err_hist)
        analyzed = 0
        for i in range(6):
            pts = list(self.ego_err_hist[i])
            if len(pts) < 20:
                continue
            analyzed += 1
            crossings = 0
            max_amp = 0.0
            for j in range(1, len(pts)):
                t0, e0 = pts[j - 1]
                t1, e1 = pts[j]
                if 0.0 < (t1 - t0) <= 1.0:
                    max_amp = max(max_amp, abs(e1))
                    if (e0 > 0.1 and e1 < -0.1) or (e0 < -0.1 and e1 > 0.1):
                        crossings += 1
            span_s = max(1.0, pts[-1][0] - pts[0][0])
            rate_per_3s = (crossings / span_s) * 3.0
            if rate_per_3s >= 2.5 and max_amp >= 0.30:
                # Hunting detected -> slow down PID stepping!
                prop[i] = int(round(_clamp_int(cur[i] + 30, 80, 600) / 10.0) * 10)
            elif rate_per_3s <= 0.5 and statistics.mean(abs(p[1]) for p in pts) <= 0.25 and cur[i] > 120:
                # Very stable -> tighten slightly for faster closed-loop response
                prop[i] = int(round(_clamp_int(cur[i] - 10, 80, 600) / 10.0) * 10)
        for i in range(1, 6):
            if prop[i] > prop[i - 1]:
                prop[i] = prop[i - 1]
        diffs = [
            {"label": f"{self.page15_cfg.ego_delay_rpm_bins[i]} RPM", "old": cur[i], "new": prop[i], "delta": f"{prop[i]-cur[i]:+d}ms"}
            for i in range(6) if prop[i] != cur[i]
        ]
        card = {
            "id": "ego_delay",
            "name": "EGO Transport Delay (Sonda)",
            "page": 15,
            "writable": self.page15_writable,
            "samples": total_pts,
            "confidence_pct": min(100, int((analyzed / 3.0) * 100)) if analyzed else min(60, int((total_pts / 60.0) * 60)),
            "changed_count": len(diffs),
            "summary": f"{len(diffs)} atraso(s) ajustáveis" if diffs else "Malha EGO estável (sem hunting)",
            "reason": "Detecta oscilação (hunting) da wideband no coletor 6-em-1 e aumenta/reduz o atraso mínimo do PID.",
            "diffs": diffs,
        }
        return prop, card

    def _propose_ign(self) -> Tuple[List[List[int]], Dict[str, Any]]:
        cur = [row[:] for row in self.ign_table]
        prop = [row[:] for row in self.ign_table]
        diffs = []
        total_visits = sum(sum(r) for r in self.ign_visits)
        total_knock = sum(sum(r) for r in self.ign_knock_hits)

        # 1) Immediate safety retard on knock cells & immediate neighbors (clamped to [-4, 0] per cell)
        retarded: set[Tuple[int, int]] = set()
        knock_ret = [[0] * 16 for _ in range(16)]
        for li in range(16):
            for ri in range(16):
                if self.ign_knock_hits[li][ri] > 0:
                    for dl, dr in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
                        nli, nri = li + dl, ri + dr
                        if 0 <= nli < 16 and 0 <= nri < 16:
                            knock_ret[nli][nri] += 2 if (dl == 0 and dr == 0) else 1
                            retarded.add((nli, nri))
        for li, ri in retarded:
            prop[li][ri] = cur[li][ri] + _clamp_int(-knock_ret[li][ri], -4, 0)

        # 2) Isolated outlier spike smoothing on visited cells (never add > +1 deg, hard cap 28 deg >= 85% load)
        for li in range(1, 15):
            for ri in range(1, 15):
                if (li, ri) in retarded or self.ign_visits[li][ri] < 15:
                    continue
                nbrs = [cur[li - 1][ri], cur[li + 1][ri], cur[li][ri - 1], cur[li][ri + 1]]
                avg_n = sum(nbrs) / 4.0
                if abs(cur[li][ri] - avg_n) >= 4.0:
                    delta = _clamp_int(round(avg_n) - cur[li][ri], -4, 1)
                    max_ceil = 28 if self.ign_load_bins[li] >= 85.0 else 42
                    prop[li][ri] = _clamp_int(cur[li][ri] + delta, 6, max_ceil)

        # 3) Global invariant across all 256 cells: [6, 28] @ load >= 85%, else [6, 42]; step [-4, +1] for valid cur
        for li in range(16):
            max_ceil = 28 if self.ign_load_bins[li] >= 85.0 else 42
            for ri in range(16):
                c = cur[li][ri]
                if 6 <= c <= max_ceil:
                    prop[li][ri] = _clamp_int(prop[li][ri], max(6, c - 4), min(max_ceil, c + 1))
                else:
                    prop[li][ri] = _clamp_int(prop[li][ri], 6, max_ceil)

        for li in range(16):
            for ri in range(16):
                if prop[li][ri] != cur[li][ri]:
                    diffs.append({
                        "label": f"{int(self.ign_load_bins[li])}%@{int(self.ign_rpm_bins[ri])}",
                        "old": cur[li][ri],
                        "new": prop[li][ri],
                        "delta": f"{prop[li][ri]-cur[li][ri]:+d}°",
                    })
        card = {
            "id": "ign",
            "name": "Mapa de Ignição 16×16 (Page 3)",
            "page": 3,
            "writable": self.ign_loaded,
            "samples": total_visits,
            "confidence_pct": min(100, 100 if total_knock > 0 else int((total_visits / 150.0) * 100)),
            "changed_count": len(diffs),
            "summary": f"ALERTA KNOCK: atrasar {len(diffs)} cél." if total_knock > 0 else (f"{len(diffs)} suavização(ões)" if diffs else "Ponto seguro e uniforme"),
            "reason": "Atrasa -2°/-1° se detectar detonação (knock) e suaviza degraus isolados (>4°), limitado a -4°/+1° e <=28° em WOT.",
            "diffs": diffs[:16],
        }
        return prop, card

    def _propose_vvt(self) -> Tuple[List[List[float]], Dict[str, Any]]:
        cur = [row[:] for row in self.vvt_table]
        prop = [row[:] for row in self.vvt_table]
        diffs = []
        total_bad = 0
        for li in range(8):
            for ri in range(8):
                hits = self.vvt_idle_on_hits[li][ri] + self.vvt_hi_on_hits[li][ri]
                total_bad += hits
                if hits >= 5 and cur[li][ri] > 0.0:
                    prop[li][ri] = 0.0
                    diffs.append({
                        "label": f"L{int(self.vvt_load_bins[li])}@R{int(self.vvt_rpm_bins[ri])}",
                        "old": round(cur[li][ri], 1),
                        "new": 0.0,
                        "delta": "OFF (0%)",
                    })
        card = {
            "id": "vvt",
            "name": "Mapa VANOS / VVT 8×8 (Page 7)",
            "page": 7,
            "writable": self.vvt_loaded,
            "samples": total_bad,
            "confidence_pct": 100 if total_bad >= 5 else 80 if self.vvt_loaded else 0,
            "changed_count": len(diffs),
            "summary": f"Desligar {len(diffs)} célula(s) em lenta/alta" if diffs else "Janela VANOS limpa",
            "reason": "Evita avanço de comando em lenta (TPS<4%, <1400 RPM) ou acima de 4900 RPM desligando solenoide On/Off nessas células.",
            "diffs": diffs,
        }
        return prop, card

    def compute_proposals(self) -> Dict[str, Any]:
        itb_p, c_itb = self._propose_itb_switch()
        nl_p, c_nl = self._propose_nl_tps()
        ct_lo, ct_hi, c_ct = self._propose_charge_temp()
        xt_x, xt_t, xt_r, c_xt = self._propose_xtau()
        ego_p, c_ego = self._propose_ego_delay()
        ign_p, c_ign = self._propose_ign()
        vvt_p, c_vvt = self._propose_vvt()
        return {
            "cards": [c_itb, c_nl, c_ct, c_xt, c_ego, c_ign, c_vvt],
            "proposed": {
                "itb_switch": itb_p,
                "nl_tps": nl_p,
                "charge_temp": (ct_lo, ct_hi),
                "xtau": (xt_x, xt_t, xt_r),
                "ego_delay": ego_p,
                "ign": ign_p,
                "vvt": vvt_p,
            },
        }

    def build_patched_page15(self, table_id: str) -> M52Page15Config:
        props = self.compute_proposals()["proposed"]
        cfg = copy.deepcopy(self.page15_cfg)
        if table_id in ("itb_switch", "all_m52"):
            cfg.itb_switch_tps_pct = list(props["itb_switch"])
        if table_id in ("nl_tps", "all_m52"):
            cfg.nl_tps_out_vals_pct = list(props["nl_tps"])
        if table_id in ("charge_temp", "all_m52"):
            cfg.ct_clt_weight_low, cfg.ct_clt_weight_high = list(props["charge_temp"][0]), list(props["charge_temp"][1])
        if table_id in ("xtau", "all_m52"):
            cfg.xtau_puddle_frac, cfg.xtau_evap_ms, cfg.xtau_rpm_mult = (
                list(props["xtau"][0]), list(props["xtau"][1]), list(props["xtau"][2])
            )
        if table_id in ("ego_delay", "all_m52"):
            cfg.ego_delay_ms = list(props["ego_delay"])
        return cfg

    def clear_observations(self, table_id: str) -> None:
        """Reset post-apply observation buffers so repeated Auto-Apply ticks require fresh telemetry."""
        valid = {"itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "all_m52", "ign", "vvt", "all"}
        if table_id not in valid:
            raise ValueError(f"Unknown table_id for clear_observations: {table_id!r}")
        if table_id in ("itb_switch", "all_m52", "all"):
            for q in self.itb_hits:
                q.clear()
        if table_id in ("nl_tps", "all_m52", "all"):
            for q in self.nl_tps_obs:
                q.clear()
        if table_id in ("charge_temp", "all_m52", "all"):
            for q in self.ct_low_obs:
                q.clear()
            for q in self.ct_high_obs:
                q.clear()
        if table_id in ("xtau", "all_m52", "all"):
            self._pending_trans.clear()
            for q in self.xtau_clt_tipin:
                q.clear()
            for q in self.xtau_clt_tipout:
                q.clear()
            for q in self.xtau_rpm_tipin:
                q.clear()
        if table_id in ("ego_delay", "all_m52", "all"):
            for q in self.ego_err_hist:
                q.clear()
        if table_id in ("ign", "all"):
            self.ign_knock_hits = [[0] * 16 for _ in range(16)]
            self.ign_visits = [[0] * 16 for _ in range(16)]
            self._last_knock_count = None
        if table_id in ("vvt", "all"):
            self.vvt_idle_on_hits = [[0] * 8 for _ in range(8)]
            self.vvt_hi_on_hits = [[0] * 8 for _ in range(8)]

    def edit_ign_cell(self, li: int, ri: int, value: float) -> Tuple[int, int]:
        if isinstance(li, bool) or isinstance(ri, bool) or not (0 <= li < 16 and 0 <= ri < 16):
            raise ValueError(f"Ignition cell out of range: ({li}, {ri})")
        fv = _require_finite(value, "ign")
        max_ceil = 28 if self.ign_load_bins[li] >= 85.0 else 42
        clamped = _clamp_int(fv, 6, max_ceil)
        old = int(self.ign_table[li][ri])
        self.push_snapshot(label=f"Manual Ign [{li},{ri}]")
        self.ign_table[li][ri] = clamped
        self.ign_knock_hits[li][ri] = 0
        self.ign_visits[li][ri] = 0
        return old, clamped

    def edit_vvt_cell(self, li: int, ri: int, value: float) -> Tuple[float, float]:
        if isinstance(li, bool) or isinstance(ri, bool) or not (0 <= li < 8 and 0 <= ri < 8):
            raise ValueError(f"VVT cell out of range: ({li}, {ri})")
        fv = _require_finite(value, "vvt")
        clamped = round(_clamp_float(fv, 0.0, 100.0) * 2.0) / 2.0
        old = float(self.vvt_table[li][ri])
        self.push_snapshot(label=f"Manual VVT [{li},{ri}]")
        self.vvt_table[li][ri] = clamped
        self.vvt_idle_on_hits[li][ri] = 0
        self.vvt_hi_on_hits[li][ri] = 0
        return old, clamped

    def snapshot_state(self) -> Dict[str, Any]:
        res = self.compute_proposals()
        props = res["proposed"]
        return {
            "page15_writable": self.page15_writable,
            "page15_note": self.page15_status_note,
            "ign_loaded": self.ign_loaded,
            "vvt_loaded": self.vvt_loaded,
            "snapshot_count": len(self.snapshots),
            "tables": res["cards"],
            "ign": {
                "rpm_bins": self.ign_rpm_bins,
                "load_bins": self.ign_load_bins,
                "current": self.ign_table,
                "proposed": props["ign"],
                "visits": self.ign_visits,
                "knock_hits": self.ign_knock_hits,
                "active_cell": list(self.ign_active_cell) if self.ign_active_cell else None,
            },
            "vvt": {
                "rpm_bins": self.vvt_rpm_bins,
                "load_bins": self.vvt_load_bins,
                "current": self.vvt_table,
                "proposed": props["vvt"],
                "active_cell": list(self.vvt_active_cell) if self.vvt_active_cell else None,
            },
            "page15": {
                "current": self.page15_cfg.to_dict(),
                "proposed": {
                    "itb_switch_tps_pct": props["itb_switch"],
                    "nl_tps_out_vals_pct": props["nl_tps"],
                    "ct_clt_weight_low": props["charge_temp"][0],
                    "ct_clt_weight_high": props["charge_temp"][1],
                    "xtau_puddle_frac": props["xtau"][0],
                    "xtau_evap_ms": props["xtau"][1],
                    "xtau_rpm_mult": props["xtau"][2],
                    "ego_delay_ms": props["ego_delay"],
                },
                "active_bins": dict(self.page15_active_bins),
            },
        }
