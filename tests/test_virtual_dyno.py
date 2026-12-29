#!/usr/bin/env python3
"""Unit tests for scripts/virtual_dyno.py using synthetic WOT pulls."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.virtual_dyno import compare_logs, extract_wot_samples


def _make_pull(rate_rpm_s: float, dt: float = 0.05, t0: float = 0.0, tps: float = 95.0, clt: float = 90.0):
    rows = []
    t = t0
    rpm = 2200.0
    while rpm <= 5800.0:
        rows.append({
            "Time": round(t, 4),
            "RPM": round(rpm, 1),
            "TPS": tps,
            "CLT": clt,
            "DFCO": 0.0,
            "Hard Limiter": 0.0,
        })
        t += dt
        rpm += rate_rpm_s * dt
    return rows


class VirtualDynoTest(unittest.TestCase):
    def test_detects_known_acceleration_gain(self):
        base = _make_pull(700.0)
        cand = _make_pull(735.0)  # +5.0%
        comp = compare_logs(base, cand, tps_min=80.0, bin_rpm=500, min_samples=3)
        self.assertTrue(len(comp) >= 4)
        for row in comp:
            self.assertAlmostEqual(row["delta_pct"], 5.0, places=1)

    def test_filters_part_throttle_overheat_and_dfco(self):
        bad_tps = _make_pull(700.0, tps=50.0)
        bad_clt = _make_pull(700.0, clt=103.0)
        bad_dfco = _make_pull(700.0)
        for r in bad_dfco:
            r["DFCO"] = 1.0
        self.assertEqual(extract_wot_samples(bad_tps), [])
        self.assertEqual(extract_wot_samples(bad_clt), [])
        self.assertEqual(extract_wot_samples(bad_dfco), [])

    def test_splits_on_time_gap(self):
        short_a = _make_pull(700.0)[:10]  # 0.45 s (< 1.0 s min)
        short_b = _make_pull(700.0, t0=5.0)[:10]
        self.assertEqual(extract_wot_samples(short_a + short_b), [])


if __name__ == "__main__":
    unittest.main()
