#!/usr/bin/env python3
"""
tests/test_copilot_suite.py
End-to-end verification suite for Phase 2 (M52 Virtual Tuner Co-Pilot v3).
"""

from __future__ import annotations

import asyncio
import io
import math
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
LEGACY_COPILOT_ROOT = ROOT_DIR / "archive" / "legacy_web_copilot"
LEGACY_COPILOT_DIR = LEGACY_COPILOT_ROOT / "copilot"
for _p in (ROOT_DIR, LEGACY_COPILOT_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from copilot.m52_copilot_engine import M52TunerCoPilot, TelemetrySample
from copilot.m52_multitable_optimizer import M52Page15Config
from copilot.serial_tcp_proxy import SerialTCPProxy
from copilot.speeduino_protocol import (
    SimulatedSpeeduinoECU,
    SpeeduinoCRCClient,
    decode_crc_frame,
    encode_crc_frame,
)
from copilot.web_app import app, controller


def test_safety_alerts_and_cutoff_suppression() -> None:
    cp = M52TunerCoPilot(voice_enabled=False)
    t = 0.0
    dt = 0.05

    def feed(n: int, **kw):
        nonlocal t
        for _ in range(n):
            cp.process_sample(TelemetrySample(
                t_sec=t,
                rpm=kw.get("rpm", 3500.0),
                map_kpa=kw.get("map_kpa", 85.0),
                baro_kpa=92.0,
                tps=kw.get("tps", 30.0),
                afr=kw.get("afr", 13.0),
                afr_target=kw.get("target", 13.0),
                clt=kw.get("clt", 86.0),
                iat=35.0,
                load=kw.get("load", 75.0),
                ve_current=65.0,
                pw_ms=kw.get("pw_ms", 4.5),
                dfco_active=kw.get("dfco", False),
                battery_v=kw.get("batt", 13.8),
                tps_dot=kw.get("tps_dot", 0.0),
                free_ram_bytes=kw.get("free_ram", 760),
            ))
            t += dt

    # 1) Soft/Hard rev limit (>= 6650 RPM) -> must suppress lean alert even if AFR spikes
    feed(10, rpm=6200, load=90, tps=80, afr=12.5, target=12.5, pw_ms=8.0)
    feed(10, rpm=6700, load=90, tps=80, afr=16.5, target=12.5, pw_ms=0.0, dfco=True)
    assert "lean_danger" not in cp.voice.alert_keys, "Soft/Hard limit falsely triggered lean_danger"

    # 2) Rapid throttle lift (TPSdot < -25%/s) + 650 ms holdoff -> must suppress
    feed(8, rpm=4200, load=75, tps=30, afr=13.0, target=13.0, pw_ms=5.0)
    feed(4, rpm=4000, load=72, tps=18, afr=16.0, target=13.0, pw_ms=2.0, tps_dot=-35.0)
    assert "lean_danger" not in cp.voice.alert_keys, "Throttle lift/holdoff falsely triggered lean_danger"

    # 3) Overheat (CLT > 100C), low battery (< 12.2V @ RPM > 1000) & low ECU freeRAM (< 250 B)
    feed(2, rpm=2500, load=40, tps=10, clt=103.0, batt=11.9, free_ram=180)
    assert "overheat" in cp.voice.alert_keys, "Missing overheat alert for CLT > 100C"
    assert "lowbatt" in cp.voice.alert_keys, "Missing lowbatt alert for batt < 12.2V"
    assert "low_ram" in cp.voice.alert_keys, "Missing low_ram alert for freeRAM < 250 B"

    # 4) Real lean condition >65% load -> MUST trigger lean_danger after holdoff expires
    feed(16, rpm=4800, load=78, tps=45, afr=12.6, target=12.6, pw_ms=6.0)
    feed(16, rpm=4900, load=78, tps=45, afr=14.3, target=12.6, pw_ms=5.8)
    assert "lean_danger" in cp.voice.alert_keys, "Real lean under >65% load did not trigger lean_danger"

    # 5a) Unconverged idle (AFR 15.6 vs 14.7) must advance Phase 1->2 after 5s warm dwell, then HOLD in Phase 2 (apply_ram)
    cp_idle = M52TunerCoPilot(voice_enabled=False)
    for k in range(230):
        cp_idle.process_sample(TelemetrySample(
            t_sec=k * 0.1, rpm=650.0, map_kpa=34.0, baro_kpa=91.0, tps=0.0,
            afr=15.6, afr_target=14.7, clt=86.0, iat=24.0, load=34.0,
            ve_current=87.0, pw_ms=1.88, dfco_active=False, battery_v=14.0,
        ))
    assert not cp_idle.in_cutoff_suppression, "Normal idle TPS=0% wrongly treated as cutoff"
    assert cp_idle.phase == 2, f"Unconverged idle should stay in phase 2, got {cp_idle.phase}"
    assert cp_idle.phase_substep == "apply_ram", f"Expected apply_ram substep, got {cp_idle.phase_substep}"

    # 5b) Applying RAM resets Phase 2 validation; holding converged idle (14.65 vs 14.7) for 16s advances strictly 2 -> 3
    target_idle, _, _ = cp_idle.compute_target_ve_table()
    cp_idle.apply_ve_to_local_state(target_idle)
    assert cp_idle.phase_dwell_sec[2] == 0.0 and cp_idle.phase_substep == "collect"
    for k in range(230, 405):
        cp_idle.process_sample(TelemetrySample(
            t_sec=k * 0.1, rpm=650.0, map_kpa=34.0, baro_kpa=91.0, tps=0.0,
            afr=14.65, afr_target=14.7, clt=86.0, iat=24.0, load=34.0,
            ve_current=87.0, pw_ms=1.88, dfco_active=False, battery_v=14.0,
        ))
    assert cp_idle.phase == 3 and cp_idle.phase_validated[2] is True, (
        f"Converged idle must advance strictly 2->3 (got phase={cp_idle.phase})"
    )
    print("[PASS] Safety alerts, strict tutorial convergence hold (apply_ram) & 2->3 transition")


def test_crc32_ram_clamp_snapshot_undo_and_manual_burn() -> None:
    ecu = SimulatedSpeeduinoECU()
    cli = SpeeduinoCRCClient(port="sim://m52", sim_ecu=ecu)
    cli.open()
    sig, prod = cli.ping_signature()
    assert "202501" in sig and "2025.01.7" in prod, f"Unexpected signature: {sig} / {prod}"

    live = cli.read_live_data(0.1)
    assert live.baro_kpa == 92.0
    assert live.m52_status_flags in (0x10, 0x11)
    assert live.free_ram_bytes == 760
    assert live.reset_prevent_active is True
    assert live.tps_adc >= 45 and live.has_sync is True
    assert cli._och_length == 134

    # Verify r\x00\x30 wire format & 130-byte fallback for stock non-M52 Speeduino
    class _Stock130ECU(SimulatedSpeeduinoECU):
        def handle_payload(self, payload: bytes) -> bytes:
            if payload.startswith(b"r\x00\x30"):
                import struct as _st
                offset, length = _st.unpack_from("<HH", payload, 3)
                if offset + length > 130:
                    return bytes([0x84])  # SERIAL_RC_RANGE_ERR
                return bytes([0x00]) + bytes(self._build_live_bytes()[offset:offset + length])
            return super().handle_payload(payload)

    stock_cli = SpeeduinoCRCClient(port="sim://stock", sim_ecu=_Stock130ECU())
    stock_cli.open()
    stock_live = stock_cli.read_live_data(0.1)
    assert stock_cli._och_length == 130
    assert stock_live.rpm >= 0
    stock_cli.close()

    base_ve, rpm_bins, load_bins = cli.read_ve_page()
    assert len(base_ve) == 16 and len(rpm_bins) == 16 and len(load_bins) == 16
    assert load_bins[0] == 16 and load_bins[-1] == 100, f"Unexpected scaled load_bins: {load_bins}"

    cp = M52TunerCoPilot(voice_enabled=False)
    cp.load_ve_table(base_ve, rpm_bins=rpm_bins, load_bins=load_bins)

    # Inject rich/lean steady samples to force > 8% desired change and verify strict +/-8% clamp
    t = 0.0
    for _ in range(35):
        cp.process_sample(TelemetrySample(
            t_sec=t, rpm=2600.0, map_kpa=62.0, baro_kpa=92.0, tps=15.0,
            afr=15.0, afr_target=12.8, clt=88.0, iat=35.0, load=45.0,
            ve_current=float(base_ve[6][6]), pw_ms=3.5, ego_corr=105.0,
        ))
        t += 0.05

    target_ve, changes, _ = cp.compute_target_ve_table()
    assert len(changes) > 0, "Expected regularized VE changes"
    for li in range(16):
        for ri in range(16):
            base_v = base_ve[li][ri]
            pct = abs(target_ve[li][ri] - base_v) / float(base_v)
            assert pct <= 0.0801, f"Clamp violated at ({li},{ri}): base={base_v}, new={target_ve[li][ri]}"

    # Apply to RAM -> verify RAM changed, burn_count still 0, Undo restores exact original bytes!
    cp.apply_ve_to_local_state(target_ve)
    cli.write_ve_table_ram(target_ve)
    assert ecu.burn_count == 0, "Auto-burn must NEVER run automatically!"
    ram_after_apply, _, _ = cli.read_ve_page()
    assert ram_after_apply == target_ve

    restored = cp.undo_ve()
    cli.write_ve_table_ram(restored)
    ram_after_undo, _, _ = cli.read_ve_page()
    assert ram_after_undo == base_ve, "1-click Undo did not restore exact baseline VE bytes"
    assert ecu.burn_count == 0

    # W11 (P4): the driver itself refuses a Burn without explicit confirmation + a fresh liveData sample with freeRAM >= 250 B.
    cli.burn_ve_page_manual(confirm=True, free_ram_bytes=live.free_ram_bytes, sample_age_s=0.1)
    assert ecu.burn_count == 1
    assert ecu.page2_eeprom == ecu.page2_ram
    cli.close()
    print("[PASS] Speeduino 202501.7 CRC32 RAM +/-8% clamp, Snapshot/Undo & manual-only Burn")


def test_mode1_tcp_proxy() -> None:
    async def _run():
        sniffed = []
        ecu = SimulatedSpeeduinoECU()
        proxy = SerialTCPProxy(
            port="sim://m52",
            tcp_port=0,
            on_sample=lambda s: sniffed.append(s),
            sim_ecu=ecu,
        )
        await proxy.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
            writer.write(encode_crc_frame(b"Q"))
            await writer.drain()

            async def _read_exact(n: int) -> bytes:
                return await asyncio.wait_for(reader.readexactly(n), timeout=2.0)

            # Read framed Q reply via loop
            async def _recv_frame() -> bytes:
                hdr = await _read_exact(2)
                import struct, zlib
                (ln,) = struct.unpack(">H", hdr)
                pl = await _read_exact(ln)
                crc_raw = await _read_exact(4)
                (got_crc,) = struct.unpack(">I", crc_raw)
                assert (zlib.crc32(pl) & 0xFFFFFFFF) == got_crc
                return pl

            q_rep = await _recv_frame()
            assert b"speeduino 202501" in q_rep

            writer.write(encode_crc_frame(b"A"))
            await writer.drain()
            a_rep = await _recv_frame()
            assert len(a_rep) == 135  # 1 status + 134 bytes liveData
            assert len(sniffed) == 1
            writer.close()
            await writer.wait_closed()
        finally:
            await proxy.stop()

    asyncio.run(_run())
    # Sanity check decode_crc_frame unused import
    assert callable(decode_crc_frame)
    print("[PASS] Mode 1 transparent Serial-TCP Proxy CRC32 round-trip & passive sniffing")


def test_fastapi_webapp_modes_and_csv() -> None:
    with TestClient(app) as tc:
        r_idx = tc.get("/")
        assert r_idx.status_code == 200 and (
            "M52 Virtual Tuner Co-Pilot" in r_idx.text
            or "M52B28 ITB Virtual Tuner Co-Pilot" in r_idx.text
        )

        r_st = tc.get("/api/status").json()
        assert r_st["mode"] == 2, f"Expected default mode=2, got {r_st['mode']}"
        assert r_st["auto_burn"] is False
        assert r_st["limits"]["soft_limit_rpm"] == 6650.0
        assert r_st["limits"]["hard_limit_rpm"] == 6800.0
        assert r_st["limits"]["rev_hysteresis_rpm"] == 120.0

        # Connect simulator in Mode 2
        r_conn = tc.post("/api/connect", json={"port": "sim://m52"})
        assert r_conn.status_code == 200 and r_conn.json()["ok"] is True

        assert tc.post("/api/ve/snapshot").status_code == 200
        assert tc.post("/api/ve/apply-ram").status_code == 200
        assert controller.burn_count == 0
        controller.copilot.sample_cnt[0][0] = 17
        snap_before = tc.get("/api/status").json()["snapshot_count"]
        ve_before = [row[:] for row in controller.copilot.current_ve_table]
        assert tc.post("/api/voice", json={"enabled": True}).status_code == 200
        assert tc.post("/api/voice", json={"enabled": False}).status_code == 200
        st_after_voice = tc.get("/api/status").json()
        assert st_after_voice["snapshot_count"] == snap_before, "Voice toggle lost snapshots!"
        assert controller.copilot.sample_cnt[0][0] == 17, "Voice toggle wiped telemetry sample_cnt!"
        assert controller.copilot.current_ve_table == ve_before, "Voice toggle reset VE table!"
        assert tc.post("/api/ve/undo").status_code == 200
        assert tc.post("/api/tutorial/phase", json={"phase": 4}).status_code == 200
        assert tc.get("/api/status").json()["tutorial"]["phase"] == 4
        assert tc.post("/api/tutorial/reset-phase").status_code == 200

        # Manual burn MUST reject confirm=false and reject low ECU freeRAM (<250B) with HTTP 409
        assert tc.post("/api/ve/burn", json={"confirm": False}).status_code == 400
        prev_sample = controller.copilot.last_sample
        assert prev_sample is not None
        controller.copilot.last_sample = TelemetrySample(
            t_sec=prev_sample.t_sec, rpm=900, map_kpa=34, baro_kpa=92, tps=0.5,
            afr=14.6, afr_target=14.7, clt=86, iat=35, load=22, ve_current=45, free_ram_bytes=180
        )
        assert tc.post("/api/ve/burn", json={"confirm": True}).status_code == 409
        controller.copilot.last_sample = prev_sample
        r_burn = tc.post("/api/ve/burn", json={"confirm": True})
        assert r_burn.status_code == 200 and r_burn.json()["burn_count"] == 1

        # Mode 3 CSV upload
        csv_body = (
            "Time,RPM,MAP,Baro,TPS,AFR,AFR Target,CLT,IAT,FuelLoad,VE,PW,Gego,Accel Enrich,Battery V\n"
            "0.00,2500,62,92,12,14.5,14.7,85,35,44,60,3.5,100,100,13.9\n"
            "0.05,2505,62,92,12,14.4,14.7,85,35,44,60,3.5,100,100,13.9\n"
            "0.10,3800,22,92,0,17.2,14.7,85,35,70,40,0.0,100,100,13.9\n"
        ).encode("utf-8")
        r_csv = tc.post(
            "/api/csv/upload",
            files={"file": ("m52_test.csv", io.BytesIO(csv_body), "text/csv")},
        )
        assert r_csv.status_code == 200
        j_csv = r_csv.json()
        assert j_csv["rows_processed"] == 3
        assert "lean_danger" not in j_csv["alert_keys"]

        assert tc.post("/api/disconnect").status_code == 200
    print("[PASS] FastAPI WebApp (default Mode 2, RAM/Snapshot/Undo, manual Burn gate, CSV upload)")


def test_road_trip_72k_samples_bounded_memory_and_fmea() -> None:
    """Simulate a 2-hour road trip (72,000 samples @ 10 Hz) with altitude, DFCO, rev-cut, & sensor faults."""
    cp = M52TunerCoPilot(voice_enabled=False)
    for step in range(72000):
        t = step * 0.1
        seg = step % 1200  # Repeating 2-min driving block
        baro = 92.0 + (9.0 if step > 36000 else 0.0)  # Descend serra 92 -> 101 kPa
        clt = min(91.0, 50.0 + step * 0.05)
        batt = 13.9
        rpm = 2800.0
        map_kpa = 60.0
        tps = 14.0
        load = 42.0
        afr = 14.6
        target = 14.7
        pw = 3.4
        dfco = False
        soft_lim = False
        hard_lim = False

        if seg < 150:  # Idle stop / traffic light
            rpm, map_kpa, tps, load, afr, target, pw = 840.0 + 10.0 * math.sin(t), 34.0, 0.5, 22.0, 14.6, 14.7, 2.3
        elif seg < 500:  # Spirited uphill pull up to soft/hard cut
            frac = (seg - 150) / 350.0
            rpm = 2400.0 + frac * 4420.0
            map_kpa, tps, load, afr, target, pw = baro * 0.98, 78.0, 92.0, 12.5, 12.5, 8.8
            if rpm >= 6650.0:
                soft_lim = True
            if rpm >= 6800.0:
                hard_lim = True
                pw = 0.0
                afr = 17.3  # Catalyst-safe Fuel Cut -> open-air AFR spike!
        elif seg < 620:  # DFCO downhill coast
            rpm, map_kpa, tps, load, afr, target, pw, dfco = 3600.0, 22.0, 0.0, 68.0, 17.3, 14.7, 0.0, True

        cp.process_sample(TelemetrySample(
            t_sec=t, rpm=rpm, map_kpa=map_kpa, baro_kpa=baro, tps=tps, afr=afr, afr_target=target,
            clt=clt, iat=38.0, load=load, ve_current=62.0, pw_ms=pw, dfco_active=dfco,
            soft_limit_active=soft_lim, hard_limit_active=hard_lim, battery_v=batt, free_ram_bytes=702,
        ))

    assert "lean_danger" not in cp.voice.alert_keys, f"False lean alert during 2h road trip: {list(cp.voice.alert_keys)}"
    assert len(cp.history) <= 400
    assert len(cp.voice.transcript) <= 200
    assert len(cp.voice.alert_keys) <= 200
    assert len(cp.idle_rpms) <= 2000
    assert len(cp.heat_soak_points) <= 2000
    assert all(len(v) <= 500 for v in cp.itb_switch_hits.values())
    assert len(cp.voice._last_spoken) <= 256 and cp.dropped_invalid_samples == 0
    m = cp.missions
    assert len(m.recent_rpm) <= 200 and len(m.recent_afr_err) <= 200 and len(m.recent_ego) <= 200
    assert len(m.recent_batt) <= 200 and len(m.recent_adv) <= 200 and len(m.debug_history) <= 200
    assert all(len(q) <= 200 for q in m.sector_afr_errs.values())
    assert all(len(q) <= 60 for q in m.wue_errs.values())
    assert len(m.cell_stuck_sec) == 16 and all(len(r) == 16 for r in m.cell_stuck_sec)
    assert len(m.ego_cell_cnt) == 16 and all(len(r) == 16 for r in m.ego_cell_cnt)
    target_ve, _, _ = cp.compute_target_ve_table()
    assert len(target_ve) == 16 and len(target_ve[0]) == 16
    print("[PASS] 2-hour (72,000-sample) road-trip simulation: 0 false alarms & strictly bounded memory")


def test_page15_binary_roundtrip() -> None:
    cfg = M52Page15Config()
    raw = cfg.to_bytes()
    assert len(raw) == 94
    assert not cfg.is_erased_or_uninitialized()
    cfg2 = M52Page15Config.from_bytes(raw)
    assert cfg2 == cfg, f"Roundtrip mismatch: {cfg2} != {cfg}"
    assert M52Page15Config.from_bytes(bytes([0x00] * 94)).is_erased_or_uninitialized()
    assert M52Page15Config.from_bytes(bytes([0xFF] * 94)).is_erased_or_uninitialized()
    print("[PASS] Page 15 94-byte binary roundtrip & 0x00/0xFF erased EEPROM detection")


def test_multitable_all_7_optimizers_ram_undo_and_burn() -> None:
    with TestClient(app) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        assert controller.client is not None and controller.client.sim_ecu is not None
        ecu = controller.client.sim_ecu

        orig_p3 = bytes(ecu.page3_ram)
        orig_p7 = bytes(ecu.page7_ram)
        orig_p15 = bytes(ecu.page15_ram)

        # Inject rich synthetic driving data exercising ALL 7 optimizers cleanly
        t = 0.0
        def feed(rpm, map_kpa, tps, load, afr, target, clt=86.0, iat=30.0, ego=100.0, tps_dot=0.0, vvt=0.0, knock=False):
            nonlocal t
            controller.copilot.process_sample(TelemetrySample(
                t_sec=t, rpm=rpm, map_kpa=map_kpa, baro_kpa=92.0, tps=tps, afr=afr, afr_target=target,
                clt=clt, iat=iat, load=load, ve_current=65.0, pw_ms=4.5, ego_corr=ego,
                tps_dot=tps_dot, vvt_duty=vvt, knock_active=knock, ign_load=load, battery_v=13.9,
            ))
            t += 0.1

        # Prime history buffer first
        for _ in range(10):
            feed(2500, 82, 18.0, 50, 13.8, 13.8)
        # 1) ITB switchpoint hits (~90% Baro = 83 kPa @ 2500 RPM with TPS=14% instead of 9%)
        for _ in range(12):
            feed(2500, 83, 14.0, 50, 13.8, 13.8)
        # 2) NL-TPS hits around raw TPS ~10%
        for _ in range(15):
            feed(2800, 74, 15.0, 42, 14.0, 14.0)
        # 3) Charge-Temp IAT heat-soak regression (800 RPM low load, IAT 22 -> 50C going lean)
        for k in range(24):
            iat_v = 22.0 + (k / 23.0) * 28.0
            afr_v = 14.7 + (k / 23.0) * 0.9
            feed(850, 34, 0.5, 22, afr_v, 14.7, iat=iat_v)
        # 4) X-Tau Tip-In lean spike events
        for _ in range(4):
            feed(2200, 62, 10.0, 40, 14.0, 14.0, tps_dot=0.0)
            feed(2400, 80, 30.0, 65, 13.5, 13.5, tps_dot=60.0)
            feed(2600, 82, 32.0, 66, 15.4, 13.5, tps_dot=0.0)
            feed(2700, 82, 32.0, 66, 14.2, 13.5, tps_dot=0.0)
        # 5) EGO Delay hunting oscillation at 1500 RPM
        for k in range(35):
            err_sign = 0.6 if (k % 2 == 0) else -0.6
            feed(1500, 45, 5.0, 32, 14.7 + err_sign, 14.7, ego=105.0)
        # 6) Ignition Knock event at 4500 RPM / 90% load
        feed(4500, 90, 80.0, 90, 12.6, 12.5, knock=True)
        # 7) VVT stuck ON in idle cell (900 RPM, load=20%, TPS=1%, VVT=100%)
        # Pre-seed VVT[0][0] = 100.0 to simulate misconfigured idle VVT cell
        controller.copilot.multitable.vvt_table[0][0] = 100.0
        ecu.page7_ram[80] = 200
        for _ in range(6):
            feed(900, 34, 1.0, 20, 14.7, 14.7, vvt=100.0)

        mt = tc.get("/api/status").json()["multitable"]
        by_id = {c["id"]: c for c in mt["tables"]}
        for tid in ("itb_switch", "charge_temp", "xtau", "ego_delay", "ign", "vvt"):
            assert by_id[tid]["changed_count"] > 0, f"Expected optimizer proposal for {tid}: {by_id[tid]}"

        # Apply Page 15 (all_m52), Page 3 (ign), Page 7 (vvt) to RAM -> burn_count stays 0!
        burns_before = controller.burn_count
        r_p15 = tc.post("/api/tables/apply-ram", json={"table_id": "all_m52"})
        assert r_p15.status_code == 200 and 15 in r_p15.json()["dirty_pages"]
        r_ign = tc.post("/api/tables/apply-ram", json={"table_id": "ign"})
        assert r_ign.status_code == 200 and 3 in r_ign.json()["dirty_pages"]
        r_vvt = tc.post("/api/tables/apply-ram", json={"table_id": "vvt"})
        assert r_vvt.status_code == 200 and 7 in r_vvt.json()["dirty_pages"]
        assert controller.burn_count == burns_before, "Auto-burn forbidden!"
        assert bytes(ecu.page15_ram) != orig_p15
        assert bytes(ecu.page3_ram) != orig_p3
        assert ecu.page7_ram[80] == 0  # VVT idle cell turned OFF

        # Undo restores Page 3, 7, 15 RAM cleanly!
        # Step back through the 3 snapshots created by apply-ram (vvt -> ign -> all_m52)
        for _ in range(3):
            assert tc.post("/api/tables/undo").status_code == 200
        assert bytes(ecu.page15_ram) == orig_p15
        assert bytes(ecu.page3_ram) == orig_p3

        # Manual multi-page burn gate
        assert tc.post("/api/tables/burn", json={"confirm": False, "pages": [3, 15]}).status_code == 400
        r_b = tc.post("/api/tables/burn", json={"confirm": True, "pages": [3, 15]})
        assert r_b.status_code == 200 and set(r_b.json()["burned_pages"]) == {3, 15}

        # Safety gate: Page 15 RAM writes MUST be rejected (HTTP 409) on non-v3 firmware (2025.01.6)
        controller.ecu_signature = "Speeduino 2025.01.6"
        controller.copilot.multitable.page15_writable = False
        assert tc.post("/api/tables/apply-ram", json={"table_id": "all_m52"}).status_code == 409
        assert tc.post("/api/disconnect").status_code == 200
    print("[PASS] Multi-Table v5 (Ign, VANOS & Page 15 x5): RAM apply, 3x Undo, Manual Burn & 2025.01.6 safety gate")


def test_single_page_live_edits_auto_apply_and_html() -> None:
    import time as _time

    # 1) Page 15 to_dict & apply_field_edit ABI round-trip
    cfg = M52Page15Config()
    d = cfg.to_dict()
    assert len(d) == 25
    old_bit, new_bit = cfg.apply_field_edit("flag_bit", False, 6)
    assert old_bit is False or old_bit is True
    assert new_bit is False
    old_tps, new_tps = cfg.apply_field_edit("itb_switch_tps_pct", 17.5, 2)
    assert new_tps == 17.5 and abs(old_tps - 9.0) < 0.1
    old_baro, new_baro = cfg.apply_field_edit("itb_baro_switch_pct", 88)
    assert old_baro == 90 and new_baro == 88
    assert len(cfg.to_bytes()) == 94

    # 2) Live inline cell edits + safety clamps + live auto-apply RAM + HTML IDs
    with TestClient(app) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        ecu = controller.client.sim_ecu
        assert ecu is not None
        burns_before = controller.burn_count

        # Check status schema includes full live tables, active cursors, live_auto_apply, recent_changes
        st0 = tc.get("/api/status").json()
        assert st0["live_auto_apply"] is False
        assert "recent_changes" in st0
        mt0 = st0["multitable"]
        assert "ign" in mt0 and len(mt0["ign"]["current"]) == 16
        assert "vvt" in mt0 and len(mt0["vvt"]["current"]) == 8
        assert "page15" in mt0 and "current" in mt0["page15"] and "proposed" in mt0["page15"] and "active_bins" in mt0["page15"]

        # Edit VE cell
        r_ve = tc.post("/api/tables/edit-cell", json={"table_id": "ve", "li": 0, "ri": 0, "value": 58})
        assert r_ve.status_code == 200 and r_ve.json()["new"] == 58 and ecu.page2_ram[0] == 58

        # Edit Ignition cell in WOT >=85% row (li=15) attempting 35 deg -> MUST clamp to 28 deg!
        r_ign = tc.post("/api/tables/edit-cell", json={"table_id": "ign", "li": 15, "ri": 8, "value": 35})
        assert r_ign.status_code == 200 and r_ign.json()["new"] == 28 and (ecu.page3_ram[15 * 16 + 8] - 40) == 28

        # Edit VANOS cell
        r_vvt = tc.post("/api/tables/edit-cell", json={"table_id": "vvt", "li": 2, "ri": 3, "value": 100.0})
        assert r_vvt.status_code == 200 and r_vvt.json()["new"] == 100.0 and ecu.page7_ram[80 + 2 * 8 + 3] == 200

        # Edit Page 15 curve & scalar
        r_p15 = tc.post("/api/tables/edit-cell", json={"table_id": "page15", "field": "ego_delay_ms", "index": 0, "value": 450})
        assert r_p15.status_code == 200 and r_p15.json()["new"] == 450
        r_flag = tc.post("/api/tables/edit-cell", json={"table_id": "page15", "field": "flag_bit", "index": 6, "value": True})
        assert r_flag.status_code == 200 and r_flag.json()["new"] is True
        assert len(tc.get("/api/status").json()["recent_changes"]) >= 5

        # Inject knock + rich/lean VE samples, then enable Live Auto-Apply RAM and verify _poll_loop writes automatically
        for _ in range(10):
            controller.copilot.process_sample(TelemetrySample(
                t_sec=1.0, rpm=4500.0, map_kpa=90.0, baro_kpa=92.0, tps=75.0, afr=13.5, afr_target=12.5,
                clt=88.0, iat=32.0, load=90.0, ve_current=75.0, pw_ms=7.0, knock_active=True, ign_load=90.0, battery_v=13.9,
            ))
        controller._last_live_auto_ts = _time.monotonic() - 10.0
        r_auto = tc.post("/api/live-auto-apply", json={"enabled": True, "tables": ["ve", "ign", "vvt", "all_m52"], "interval_sec": 1.5})
        assert r_auto.status_code == 200 and r_auto.json()["live_auto_apply"] is True
        _time.sleep(0.35)

        st1 = tc.get("/api/status").json()
        assert controller.burn_count == burns_before, "Live Auto-Apply MUST NEVER auto-burn EEPROM!"
        assert any(c["source"] == "AUTO-RAM" for c in st1["recent_changes"]), f"Expected AUTO-RAM entry in feed: {st1['recent_changes']}"

        # Non-v3 firmware 2025.01.6 blocks Page 15 manual edit with HTTP 409
        controller.ecu_signature = "Speeduino 2025.01.6"
        controller.copilot.multitable.page15_writable = False
        assert tc.post("/api/tables/edit-cell", json={"table_id": "page15", "field": "ego_delay_ms", "index": 0, "value": 420}).status_code == 409

        # Disconnect resets live_auto_apply safely back to False
        assert tc.post("/api/disconnect").status_code == 200
        assert tc.get("/api/status").json()["live_auto_apply"] is False

        # Verify single-page HTML serves all 8 tables, flags & live controls
        html = tc.get("/").text
        for required_id in (
            "ve-table", "ign-table", "vvt-table",
            "p15-itb-table", "p15-nltps-table", "p15-ct-table", "p15-xtau-table", "p15-ego-table",
            "p15-flags-grid", "live-changes-box", "btn-live-auto", "fw-alert-banner",
        ):
            assert required_id in html, f"Missing element id '{required_id}' in index.html"
    print("[PASS] Single-Page Live Edit, WOT 28deg Clamp, Live Auto-Apply RAM, Real-Time Feed & HTML Dashboard")


def test_audit_fixes_no_elastic_pullback_phase_advance_and_no_runaway() -> None:
    from copilot.m52_copilot_engine import EngineConfig
    from copilot.speeduino_protocol import decode_live_data

    # 1) VE Auto-Apply RAM MUST NOT pull back elastically when AFR hits target AND Phase 2 MUST converge -> Phase 3
    cp = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=False)
    base = [[100] * 16 for _ in range(16)]
    cp.load_ve_table(base)
    t = 0.0
    # Warm up Phase 1 -> Phase 2
    for _ in range(60):
        cp.process_sample(TelemetrySample(
            t_sec=t, rpm=800.0, map_kpa=34.0, baro_kpa=92.0, tps=0.5, afr=14.7, afr_target=14.7,
            clt=86.0, iat=30.0, load=34.0, ve_current=100.0, pw_ms=2.2, battery_v=14.0,
        ))
        t += 0.1
    assert cp.phase == 2, f"Expected Phase 2, got {cp.phase}"

    # Collect 16s of lean idle (+6.1%: AFR 15.6 vs 14.7)
    for _ in range(160):
        cp.process_sample(TelemetrySample(
            t_sec=t, rpm=800.0, map_kpa=34.0, baro_kpa=92.0, tps=0.5, afr=15.6, afr_target=14.7,
            clt=86.0, iat=30.0, load=34.0, ve_current=100.0, pw_ms=2.2, battery_v=14.0,
        ))
        t += 0.1
    assert cp.phase == 2 and cp.phase_substep == "apply_ram"

    target_ve, changes, _ = cp.compute_target_ve_table()
    assert len(changes) > 0
    # Simulate Live Auto-Apply RAM (reset_validation=False)
    cp.apply_ve_to_local_state(target_ve, label="Auto-RAM VE", reset_validation=False)
    # Grab the adjusted idle cell around load=36 (li=4), rpm=800 (ri=1)
    idle_ve_after = cp.current_ve_table[4][1]
    assert idle_ve_after >= 105, f"Expected idle VE enriched to >=105, got {idle_ve_after}"

    # Now feed 26s of PERFECT AFR 14.7 on the new RAM VE -> MUST hold >=105 (NO elastic pullback!) and advance to Phase 3!
    for _ in range(260):
        cp.process_sample(TelemetrySample(
            t_sec=t, rpm=800.0, map_kpa=34.0, baro_kpa=92.0, tps=0.5, afr=14.7, afr_target=14.7,
            clt=86.0, iat=30.0, load=34.0, ve_current=float(idle_ve_after), pw_ms=2.3, battery_v=14.0,
        ))
        t += 0.1
    next_ve, _, _ = cp.compute_target_ve_table()
    assert next_ve[4][1] == idle_ve_after, f"Elastic pullback bug! {idle_ve_after} pulled back to {next_ve[4][1]}"
    assert cp.phase == 3, f"Expected Phase 2 to converge and advance to Phase 3 under Auto-RAM, stuck at {cp.phase}"

    # 2) Multi-Table clear_observations prevents stale-buffer runaway AND X-Tau RPM mult sign is positive for lean tip-in
    mt = cp.multitable
    mt.page15_writable = True
    # Feed 4 lean tip-in events at 2000 RPM (AFR 15.6 vs 13.5 -> mean_r = +2.1 -> rpmMult MUST INCREASE!)
    for k in range(4):
        s_t = TelemetrySample(t_sec=100.0 + k * 2.0, rpm=2000.0, map_kpa=75.0, baro_kpa=92.0, tps=30.0, afr=13.5, afr_target=13.5, clt=88.0, iat=30.0, load=60.0, ve_current=70.0, pw_ms=4.0, tps_dot=65.0)
        mt.observe_sample(s_t, ev=s_t, is_steady=False)
        s_eval = TelemetrySample(t_sec=100.1 + k * 2.0, rpm=2000.0, map_kpa=78.0, baro_kpa=92.0, tps=32.0, afr=15.6, afr_target=13.5, clt=88.0, iat=30.0, load=62.0, ve_current=70.0, pw_ms=4.5, tps_dot=0.0)
        mt.observe_sample(s_eval, ev=s_eval, is_steady=False)
    # Also inject a knock event
    s_k = TelemetrySample(t_sec=120.0, rpm=4500.0, map_kpa=90.0, baro_kpa=92.0, tps=80.0, afr=12.5, afr_target=12.5, clt=88.0, iat=30.0, load=90.0, ve_current=80.0, pw_ms=7.0, knock_active=True, ign_load=90.0)
    mt.observe_sample(s_k, ev=s_k, is_steady=False)

    props = mt.compute_proposals()
    orig_rpm_mult = list(mt.page15_cfg.xtau_rpm_mult)
    new_rpm_mult = props["proposed"]["xtau"][2]
    assert new_rpm_mult[1] > orig_rpm_mult[1], f"X-Tau rpmMult sign inverted! Lean tip-in should raise mult: {orig_rpm_mult[1]} -> {new_rpm_mult[1]}"

    # Apply and clear observations -> immediate next proposal MUST have 0 changes (no runaway!)
    mt.page15_cfg = mt.build_patched_page15("all_m52")
    mt.ign_table = [r[:] for r in props["proposed"]["ign"]]
    mt.clear_observations("all_m52")
    mt.clear_observations("ign")
    after_cards = {c["id"]: c for c in mt.compute_proposals()["cards"]}
    assert after_cards["xtau"]["changed_count"] == 0, "X-Tau runaway after apply!"
    assert after_cards["ign"]["changed_count"] == 0, "Ignition knock runaway after apply!"

    # 3) Stock 2025.01.6 zero-padded bytes 130..133 MUST fall back m52_charge_temp to IAT (not -40C)
    buf = bytearray(134)
    buf[6] = 35 + 40  # IAT = 35C
    buf[7] = 88 + 40  # CLT = 88C
    buf[130:134] = b"\x00\x00\x00\x00"
    dec = decode_live_data(bytes(buf), t_sec=1.0)
    assert dec.m52_charge_temp == 35.0, f"Expected fallback charge temp 35.0C, got {dec.m52_charge_temp}"

    # 4) Verify canonical single .hex in dist/
    root = Path(__file__).resolve().parent.parent
    assert (root / "dist" / "speeduino_m52_202501.7_pazi88.hex").exists()
    assert not (root / "dist" / "speeduino_m52_pazi88_202501.7_v3.hex").exists()
    print("[PASS] Audit fixes: no VE elastic pullback, Phase 2->3 Auto-RAM advance, no multi-table runaway, X-Tau sign & 2025.01.6 fallback")


# =====================================================================================================
# Wave 11 (docs/specs/w11_speeduino_crc32_protocol.md) - Co-Pilot protocol hardening, W11-T4 .. W11-T11
# All of it runs against an in-memory serial port (FakeSerial) wired to the simulated ECU: no physical port is opened.
# =====================================================================================================
class FakeSerial:
    """In-memory stand-in for serial.Serial, answering through a SimulatedSpeeduinoECU, with fault injection.

    `plan` holds one action per frame written by the client (default "ok"):
      "ok"            normal reply
      "drop"          no reply at all (timeout)
      "lateN"         the reply is delayed: it shows up right after the N-th reset_input_buffer() from now
      "crc"           reply with a corrupted CRC32
      "partial"       reply truncated by 3 bytes
      "extra_before"  one stray byte in front of the reply
      "extra_after"   one stray byte after the reply
      "short"/"long"  well-formed frame (valid CRC) whose payload is one byte shorter / longer
      callable        (request_payload, reply_frame) -> bytes placed in the receive buffer
    """

    def __init__(self, ecu):
        self.ecu = ecu
        self.is_open = True
        self.rx = bytearray()
        self.late = []
        self.writes = []
        self.resets = 0
        self.plan = []
        self.raise_on_write = None
        self.raise_on_read = None
        self.raise_on_reset = None
        self.reset_fail_from = None                     # resets counter value from which reset_input_buffer() raises
        self.reset_fail_exc = None
        self.io_after_close = 0

    def reset_input_buffer(self):
        if not self.is_open:
            self.io_after_close += 1
        if self.raise_on_reset is not None:
            raise self.raise_on_reset
        if self.reset_fail_from is not None and self.resets >= self.reset_fail_from:
            raise self.reset_fail_exc
        self.resets += 1
        self.rx.clear()
        keep = []
        for left, data in self.late:
            if left <= 1:
                self.rx.extend(data)
            else:
                keep.append((left - 1, data))
        self.late = keep

    def write(self, frame):
        import struct as _st

        if not self.is_open:
            self.io_after_close += 1
        if self.raise_on_write is not None:
            raise self.raise_on_write
        (plen,) = _st.unpack_from(">H", frame, 0)
        payload = bytes(frame[2:2 + plen])
        self.writes.append(payload)
        reply = self.ecu.exchange_frame(bytes(frame))
        act = self.plan.pop(0) if self.plan else "ok"
        if callable(act):
            self.rx.extend(act(payload, reply))
        elif act == "ok":
            self.rx.extend(reply)
        elif act == "drop":
            pass
        elif act.startswith("late"):
            self.late.append((int(act[4:] or 1), reply))
        elif act == "crc":
            self.rx.extend(reply[:-1] + bytes([reply[-1] ^ 0x55]))
        elif act == "partial":
            self.rx.extend(reply[:-3])
        elif act == "extra_before":
            self.rx.extend(b"\x00" + reply)
        elif act == "extra_after":
            self.rx.extend(reply + b"\x00")
        elif act in ("short", "long"):
            body = _frame_payload(reply)
            self.rx.extend(encode_crc_frame(body[:-1] if act == "short" else body + b"\x00"))
        else:
            raise AssertionError(f"unknown FakeSerial action {act!r}")
        return len(frame)

    def flush(self):
        pass

    def read(self, n):
        if not self.is_open:
            self.io_after_close += 1
        if self.raise_on_read is not None:
            raise self.raise_on_read
        chunk = bytes(self.rx[:n])
        del self.rx[:n]
        return chunk

    def close(self):
        self.is_open = False

    def sent(self, cmd: str):
        return [w for w in self.writes if w[:1] == cmd.encode()]


def _frame_payload(frame: bytes) -> bytes:
    pos = [0]

    def rd(n: int) -> bytes:
        c = frame[pos[0]:pos[0] + n]
        pos[0] += len(c)
        return c

    return decode_crc_frame(rd)


def _fake_client(ecu=None, timeout: float = 0.05):
    """A SpeeduinoCRCClient on a FakeSerial transport (never calls open(): no physical port)."""
    ecu = ecu or SimulatedSpeeduinoECU()
    cli = SpeeduinoCRCClient(port="fake://ecu", timeout=timeout)
    fs = FakeSerial(ecu)
    cli._ser = fs
    cli._closed = False
    return cli, fs, ecu


def _expect_raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    except Exception as exc:  # pragma: no cover - diagnostic path
        raise AssertionError(f"expected {exc_type.__name__}, got {type(exc).__name__}: {exc}") from exc
    raise AssertionError(f"expected {exc_type.__name__}, nothing raised")


def _wait_until(pred, timeout: float = 3.0, step: float = 0.02) -> bool:
    import time as _time

    end = _time.monotonic() + timeout
    while _time.monotonic() < end:
        if pred():
            return True
        _time.sleep(step)
    return bool(pred())


def _forgetful(ecu, enabled):
    """Make the simulated ECU acknowledge 'M' writes but keep the OLD value of the first byte that would change."""
    import struct as _st

    orig = type(ecu).handle_payload

    def handler(payload: bytes) -> bytes:
        if enabled[0] and payload[:1] == b"M" and len(payload) >= 7:
            page = _st.unpack_from(">H", payload, 1)[0]
            off, ln = _st.unpack_from("<HH", payload, 3)
            ram = {2: ecu.page2_ram, 3: ecu.page3_ram, 7: ecu.page7_ram, 15: ecu.page15_ram}.get(page)
            if ram is not None and 7 + ln <= len(payload) and off + ln <= len(ram):
                for i in range(ln):
                    if ram[off + i] != payload[7 + i]:
                        keep = ram[off + i]
                        resp = orig(ecu, payload)
                        ram[off + i] = keep
                        ecu.forgotten.append((page, off + i))
                        return resp
        return orig(ecu, payload)

    ecu.forgotten = []
    ecu.handle_payload = handler


def test_w11_frame_format_resync_and_stale_responses() -> None:
    from copilot.speeduino_protocol import SpeeduinoDisconnected, SpeeduinoProtocolError

    # --- W11-T4: the late reply of the PREVIOUS command arrives after the next command's reset_input_buffer() ---
    cli, fs, ecu = _fake_client()
    for i in range(288):
        ecu.page2_ram[i] = (i * 7 + 3) & 0xFF
    truth = bytes(ecu.page2_ram[:64])
    fs.plan = ["drop", "late2"]                       # 'M': 1st attempt lost, 2nd answered far too late
    exc = _expect_raises(SpeeduinoProtocolError, cli.write_page_ram_raw, 2, 100, b"\x21" * 8, verify=False)
    assert not isinstance(exc, SpeeduinoDisconnected) and "Timed out" in str(exc)
    assert cli.is_connected and fs.is_open, "a response timeout is not a disconnection (Python: TimeoutError is an OSError)"
    assert len(fs.sent("M")) == 2, "an idempotent 'M' is retried exactly once"
    n_p = len(fs.sent("p"))
    got = cli.read_page_raw(2, 0, 64)                 # the stale 1-byte 'M' ack is in front of the real 'p' reply
    assert got == truth, "stale reply of the previous command was accepted as page data"
    assert len(fs.sent("p")) - n_p == 2, "stale reply must be rejected by format and the read retried once"

    # ... the other way round: a stale 65-byte 'p' reply in front of an 'M' ack, and a stale 'r' block in front of a 'p'.
    cli, fs, ecu = _fake_client()
    fs.plan = ["drop", "late2"]
    _expect_raises(SpeeduinoProtocolError, cli.read_page_raw, 2, 0, 64)
    cli.write_page_ram_raw(2, 0, bytes(range(1, 33)), verify=False)
    assert len(fs.sent("M")) == 2, "a stale 65-byte page reply (return code OK) was taken for the 'M' acknowledge"
    assert bytes(ecu.page2_ram[:32]) == bytes(range(1, 33)) and cli.read_page_raw(2, 0, 32) == bytes(range(1, 33))
    cli, fs, ecu = _fake_client()
    fs.plan = ["drop", "late2"]
    _expect_raises(SpeeduinoProtocolError, cli.read_page_raw, 2, 0, 64)
    cli.write_page_ram_raw(2, 0, bytes(range(1, 33)))  # same, with the read-back verification on
    assert bytes(ecu.page2_ram[:32]) == bytes(range(1, 33))
    cli, fs, ecu = _fake_client()
    fs.plan = ["drop", "late2"]
    _expect_raises(SpeeduinoProtocolError, cli.read_live_data, 0.0)
    assert cli.read_page_raw(3, 0, 16) == bytes(ecu.page3_ram[:16])

    # --- W11-I4: every framing fault is retried once after a resync; persistent faults surface as protocol errors ---
    for fault in ("drop", "crc", "partial", "extra_before", "short", "long"):
        cli, fs, ecu = _fake_client()
        fs.plan = [fault]
        resets0 = fs.resets
        assert cli.read_page_raw(2, 0, 64) == bytes(ecu.page2_ram[:64]), fault
        assert len(fs.sent("p")) == 2 and fs.resets - resets0 >= 3, f"{fault}: expected resync + one retry"
        cli, fs, ecu = _fake_client()
        fs.plan = [fault, fault]
        exc = _expect_raises(SpeeduinoProtocolError, cli.read_page_raw, 2, 0, 64)
        assert not isinstance(exc, SpeeduinoDisconnected), fault
        assert cli.is_connected and len(fs.sent("p")) == 2, fault
        assert cli.read_page_raw(2, 0, 64) == bytes(ecu.page2_ram[:64]), f"{fault}: link must be usable after the error"
    cli, fs, ecu = _fake_client()
    fs.plan = ["extra_after"]                          # a stray byte after a good frame is dropped by the next reset
    assert cli.read_page_raw(2, 0, 64) == bytes(ecu.page2_ram[:64]) and len(fs.sent("p")) == 1
    assert cli.read_page_raw(2, 64, 64) == bytes(ecu.page2_ram[64:128])

    # liveData: reply length is checked too (a 130-byte block for a 134-byte request is not accepted silently).
    cli, fs, ecu = _fake_client()
    fs.plan = [lambda req, rep: encode_crc_frame(_frame_payload(rep)[:131])] * 2
    _expect_raises(SpeeduinoProtocolError, cli.read_live_data, 0.0)
    assert cli.och_m52_ok is False
    assert cli.read_live_data(0.1).free_ram_bytes == 760 and cli.och_m52_ok is True

    # 'b' is never retried (a lost reply must not turn into two EEPROM burns).
    cli, fs, ecu = _fake_client()
    cli.ping_signature()
    cli.read_live_data(0.0)
    fs.plan = ["drop"]
    _expect_raises(SpeeduinoProtocolError, cli.burn_page_manual, 2, confirm=True, free_ram_bytes=760, sample_age_s=0.1)
    assert len(fs.sent("b")) == 1 and ecu.burn_count == 1
    # ... and only SERIAL_RC_BURN_OK counts as a Burn that happened.
    for rc in (0x84, 0x85, 0x83, 0x00, 0x80):
        fs.plan = [lambda req, rep_frame, rc=rc: encode_crc_frame(bytes([rc]))]
        exc = _expect_raises(SpeeduinoProtocolError, cli.burn_page_manual, 2, confirm=True, free_ram_bytes=760, sample_age_s=0.1)
        assert "burn" in str(exc).lower(), exc
    sim_cli = SpeeduinoCRCClient(port="sim://m52")
    sim_cli.open()
    _expect_raises(SpeeduinoProtocolError, sim_cli.burn_page_manual, 1, confirm=True, free_ram_bytes=760, sample_age_s=0.1)
    assert sim_cli.sim_ecu.burn_count == 0
    sim_cli.close()

    # The simulator path (sim://) goes through the same reply validation.
    class _ShortPageECU(SimulatedSpeeduinoECU):
        def handle_payload(self, payload: bytes) -> bytes:
            resp = super().handle_payload(payload)
            return resp[:-1] if payload[:1] == b"p" else resp

    sim_cli = SpeeduinoCRCClient(port="sim://short", sim_ecu=_ShortPageECU())
    sim_cli.open()
    _expect_raises(SpeeduinoProtocolError, sim_cli.read_page_raw, 2, 0, 64)
    sim_cli.close()
    _expect_raises(SpeeduinoDisconnected, sim_cli.read_page_raw, 2, 0, 64)
    print("[PASS] W11-T4: stale / late / corrupt / truncated replies rejected by format, resync + single retry, timeout != disconnect, 'b' never retried")


def test_w11_page_bounds_verify_and_page15_lock() -> None:
    import re
    import struct as _st

    from copilot import speeduino_protocol as sp
    from copilot.speeduino_protocol import BurnRefused, SpeeduinoProtocolError, WriteVerifyError

    # Constants are the firmware's (pages.cpp ini_page_sizes, board_avr2560.h SERIAL_BUFFER_SIZE) and the campaign invariants.
    pages_cpp = (ROOT_DIR / "speeduino-m52-adv" / "speeduino" / "pages.cpp").read_text(encoding="utf-8")
    m = re.search(r"ini_page_sizes\[\]\s*=\s*\{([^}]*)\}", pages_cpp)
    assert m, "ini_page_sizes not found in pages.cpp"
    fw_sizes = [int(x) for x in m.group(1).split(",")]
    assert len(fw_sizes) == 16 and fw_sizes[0] == 0
    assert sp.PAGE_SIZES == {i: fw_sizes[i] for i in range(1, 16)}, "Co-Pilot PAGE_SIZES != firmware ini_page_sizes"
    board_h = (ROOT_DIR / "speeduino-m52-adv" / "speeduino" / "board_avr2560.h").read_text(encoding="utf-8")
    assert "#define SERIAL_BUFFER_SIZE (256+7+1)" in board_h and sp.SERIAL_BUFFER_SIZE == 264
    assert sp.MIN_FREE_RAM_BYTES == 250 and sp.AUTO_BURN is False and sp.SAMPLE_MAX_AGE_S == 2.0

    # --- W11-T5: page limits are validated locally, before a single byte is sent ---
    cli, fs, ecu = _fake_client()
    bad = [(0, 0, 1), (16, 0, 1), (255, 0, 1), (-1, 0, 1), (True, 0, 1), (2, 288, 1), (2, 0, 289), (2, 287, 2), (2, -1, 1),
           (2, 0, -1), (15, 200, 57), (8, 384, 1), (1, 128, 1), (2, 65535, 2)]
    for page, off, ln in bad:
        _expect_raises(ValueError, cli.read_page_raw, page, off, ln)
        if ln >= 0:
            _expect_raises(ValueError, cli.write_page_ram_raw, page, off, b"\x00" * ln)
    assert fs.writes == [], f"out-of-range requests reached the wire: {fs.writes}"
    assert cli.read_page_raw(2, 288, 0) == b"" and fs.writes == []
    assert cli.read_page_raw(2, 280, 8) == bytes(ecu.page2_ram[280:288])          # exactly up to the page size
    assert cli.read_page_raw(15, 106, 94) == bytes(ecu.page15_ram[106:200])
    # reply one byte short / long (valid CRC) -> protocol error, never silently misaligned data
    for fault in ("short", "long"):
        cli, fs, ecu = _fake_client()
        fs.plan = ["ok", fault, fault]                 # 2nd block of a 128-byte read
        exc = _expect_raises(SpeeduinoProtocolError, cli.read_page_raw, 2, 0, 128)
        assert "expected 65" in str(exc), exc

    # --- W11-T6 (driver): an ECU that acknowledges but "forgets" one byte is caught by the read-back ---
    cli, fs, ecu = _fake_client()
    flag = [True]
    _forgetful(ecu, flag)
    base = bytes(ecu.page2_ram[:256])
    new = bytearray(base)
    new[77] = (base[77] + 9) & 0xFF
    new[200] = (base[200] + 5) & 0xFF
    exc = _expect_raises(WriteVerifyError, cli.write_page_ram_raw, 2, 0, bytes(new))
    assert isinstance(exc, SpeeduinoProtocolError)
    assert f"page 2 offset 77: wrote 0x{new[77]:02x} read 0x{base[77]:02x}" in str(exc), exc
    assert ecu.forgotten[0] == (2, 77)
    exc = _expect_raises(WriteVerifyError, cli.write_page_ram_raw, 3, 16, bytes((b + 1) & 0xFF for b in ecu.page3_ram[16:20]))
    assert "page 3 offset 16:" in str(exc), exc
    # Every table writer goes through the verified path.
    ve = [[int(ecu.page2_ram[li * 16 + ri]) for ri in range(16)] for li in range(16)]
    ve[3][4] = min(255, ve[3][4] + 4)
    _expect_raises(WriteVerifyError, cli.write_ve_table_ram, ve)
    ign = [[int(ecu.page3_ram[li * 16 + ri]) - 40 for ri in range(16)] for li in range(16)]
    ign[2][2] += 1
    _expect_raises(WriteVerifyError, cli.write_ign_table_ram, ign)
    vvt = [[ecu.page7_ram[80 + li * 8 + ri] * 0.5 for ri in range(8)] for li in range(8)]
    vvt[1][1] = 50.0 if vvt[1][1] != 50.0 else 40.0
    _expect_raises(WriteVerifyError, cli.write_vvt_table_ram, vvt)
    _expect_raises(WriteVerifyError, cli.write_ve_chunk, 0, bytes((b + 1) & 0xFF for b in ecu.page2_ram[:4]))
    flag[0] = False
    cli.write_ve_table_ram(ve)                           # healthy ECU: verified write succeeds
    assert ecu.page2_ram[3 * 16 + 4] == ve[3][4]
    _expect_raises(ValueError, cli.write_ve_chunk, 250, b"\x01" * 8)               # VE cells only (0..255)
    assert ecu.burn_count == 0

    # --- W11-T8: Page 15 writes are locked in the driver until signature + product + 134-byte liveData are confirmed ---
    cli, fs, ecu = _fake_client()
    cfg = M52Page15Config.from_bytes(bytes(ecu.page15_ram[106:200]))
    cfg.apply_field_edit("itb_baro_switch_pct", 88)
    before15 = bytes(ecu.page15_ram)
    _expect_raises(BurnRefused, cli.write_m52_page15_ram, cfg)                      # nothing identified yet
    cli.ping_signature()
    assert cli.is_m52_v3 is True and cli.och_m52_ok is False
    _expect_raises(BurnRefused, cli.write_m52_page15_ram, cfg)                      # liveData length not confirmed yet
    assert fs.sent("M") == [] and bytes(ecu.page15_ram) == before15, "Page 15 bytes were sent while locked"
    cli.read_live_data(0.0)
    assert cli.och_m52_ok is True
    cli.write_m52_page15_ram(cfg)
    assert bytes(ecu.page15_ram[106:200]) == cfg.to_bytes() and bytes(ecu.page15_ram[:106]) == before15[:106]

    class _Stock6ECU(SimulatedSpeeduinoECU):             # stock firmware: other product string
        def handle_payload(self, payload: bytes) -> bytes:
            if payload[:1] == b"S":
                return bytes([0x00]) + b"Speeduino 2025.01.6"
            return super().handle_payload(payload)

    class _Och130ECU(SimulatedSpeeduinoECU):             # 130-byte liveData only
        def handle_payload(self, payload: bytes) -> bytes:
            if payload[:1] == b"r" and len(payload) >= 7 and sum(_st.unpack_from("<HH", payload, 3)) > 130:
                return bytes([0x84])
            return super().handle_payload(payload)

    class _OtherSigECU(SimulatedSpeeduinoECU):
        def handle_payload(self, payload: bytes) -> bytes:
            if payload[:1] == b"Q":
                return bytes([0x00]) + b"speeduino 202402"
            return super().handle_payload(payload)

    for ecu_cls in (_Stock6ECU, _Och130ECU, _OtherSigECU):
        cli, fs, ecu = _fake_client(ecu_cls())
        cli.ping_signature()
        cli.read_live_data(0.0)
        assert not (cli.is_m52_v3 and cli.och_m52_ok), ecu_cls.__name__
        before15 = bytes(ecu.page15_ram)
        _expect_raises(BurnRefused, cli.write_m52_page15_ram, cfg)
        _expect_raises(BurnRefused, cli.burn_page_manual, 15, confirm=True, free_ram_bytes=760, sample_age_s=0.1)
        assert fs.sent("M") == [] and fs.sent("b") == [] and bytes(ecu.page15_ram) == before15 and ecu.burn_count == 0
        cli.burn_page_manual(2, confirm=True, free_ram_bytes=760, sample_age_s=0.1)   # other pages are not affected by the lock
        assert ecu.burn_count == 1
    # A reconnect forgets the identification (open() on the simulator path).
    sim_cli = SpeeduinoCRCClient(port="sim://m52")
    sim_cli.open()
    sim_cli.ping_signature()
    sim_cli.read_live_data(0.0)
    assert sim_cli.is_m52_v3 and sim_cli.och_m52_ok
    sim_cli.open()
    assert not sim_cli.is_m52_v3 and not sim_cli.och_m52_ok
    sim_cli.close()

    # --- simulated ECU mirrors firmware rules F1-F4 (raw frames) ---
    ecu = SimulatedSpeeduinoECU()

    def raw(payload: bytes) -> bytes:
        return _frame_payload(ecu.exchange_frame(encode_crc_frame(payload)))

    assert _frame_payload(ecu.exchange_frame(b"\x00\x00")) == b"\x84"                 # empty frame header
    assert _frame_payload(ecu.exchange_frame(_st.pack(">H", 265) + b"p")) == b"\x84"  # header above the 264 B buffer
    assert _frame_payload(ecu.exchange_frame(_st.pack(">H", 0x7200))) == b"\x84"
    assert raw(b"p\x00\x02" + _st.pack("<HH", 0, 263))[0] == 0x00 and len(raw(b"p\x00\x02" + _st.pack("<HH", 0, 263))) == 264
    assert raw(b"p\x00\x02" + _st.pack("<HH", 0, 264)) == b"\x84"                    # reply would not fit
    assert raw(b"p\x00\x02" + _st.pack("<HH", 281, 8)) == b"\x84"
    assert raw(b"p\x00\x02" + _st.pack("<HH", 0xFFFF, 2)) == b"\x84"
    assert raw(b"p\x00\x10" + _st.pack("<HH", 0, 1)) == b"\x84"                      # page 16
    assert raw(b"p\x00\x02") == b"\x84"
    ram0 = bytes(ecu.page2_ram)
    assert raw(b"M\x00\x02" + _st.pack("<HH", 0, 100) + b"\x55" * 4) == b"\x84"      # header says 100, 4 bytes sent
    assert raw(b"M\x00\x02" + _st.pack("<HH", 285, 4) + b"\x55" * 4) == b"\x84"
    assert raw(b"M\x00\x02" + _st.pack("<HH", 0xFFFF, 2) + b"\x55" * 2) == b"\x84"
    assert bytes(ecu.page2_ram) == ram0 and ecu.ram_write_count == 0
    assert raw(b"t\x00\x02" + _st.pack(">HH", 768, 256) + bytes(256)) == b"\x00"
    assert raw(b"t\x00\x02" + _st.pack(">HH", 769, 256) + bytes(256)) == b"\x84"
    assert raw(b"t\x00\x02" + _st.pack(">HH", 0, 256) + bytes(255)) == b"\x84"
    assert raw(b"t\x00\x01" + _st.pack(">HH", 0, 64) + bytes(20)) == b"\x84"
    for cal_page in (0, 1):
        assert raw(bytes([0x74, 0, cal_page]) + _st.pack(">HH", 0, 64) + bytes(64)) == b"\x00"
        assert raw(bytes([0x74, 0, cal_page]) + _st.pack(">HH", 0, 32) + bytes(32)) == b"\x84"
    assert raw(b"t\x00\x03" + _st.pack(">HH", 0, 64) + bytes(64)) == b"\x84"
    print("[PASS] W11-T5/T6/T8: page limits validated locally, short/long replies rejected, read-back verify with exact offset, Page 15 driver lock")


def test_w11_burn_gate_matrix() -> None:
    import inspect

    from copilot import speeduino_protocol as sp
    from copilot.speeduino_protocol import BurnRefused

    assert sp.AUTO_BURN is False
    # keyword-only, no defaults: a Burn cannot be requested without stating confirmation, freeRAM and sample age.
    for fn in (SpeeduinoCRCClient.burn_page_manual, SpeeduinoCRCClient.burn_ve_page_manual):
        params = inspect.signature(fn).parameters
        for name in ("confirm", "free_ram_bytes", "sample_age_s"):
            assert params[name].kind is inspect.Parameter.KEYWORD_ONLY and params[name].default is inspect.Parameter.empty, (fn.__name__, name)
    cli, fs, ecu = _fake_client()
    cli.ping_signature()
    cli.read_live_data(0.0)
    _expect_raises(TypeError, cli.burn_page_manual, 2)
    _expect_raises(TypeError, cli.burn_page_manual, 2, True, 760, 0.1)
    _expect_raises(TypeError, cli.burn_ve_page_manual)
    _expect_raises(TypeError, cli.burn_page_manual, 2, confirm=True, free_ram_bytes=760)
    assert fs.sent("b") == [] and ecu.burn_count == 0

    confirms = [True, False, 1, "true", None]
    rams = [None, 0, 249, 250, 760]
    ages = [None, 0.5, 2.0, 2.01]
    combos = 0
    allowed = 0
    for page in (2, 15):
        for v3 in (True, False):
            for och in (True, False):
                for confirm in confirms:
                    for ram in rams:
                        for age in ages:
                            cli.is_m52_v3 = v3
                            cli.och_m52_ok = och
                            expect = (confirm is True) and (ram is not None and ram >= 250) and (age is not None and age <= 2.0) \
                                and (page != 15 or (v3 and och))
                            burns0 = ecu.burn_count
                            sent0 = len(fs.sent("b"))
                            try:
                                cli.burn_page_manual(page, confirm=confirm, free_ram_bytes=ram, sample_age_s=age)
                                ok = True
                            except BurnRefused:
                                ok = False
                            combos += 1
                            allowed += 1 if ok else 0
                            ctx = (page, v3, och, confirm, ram, age)
                            assert ok == expect, f"burn gate mismatch for {ctx}: allowed={ok}"
                            assert ecu.burn_count - burns0 == (1 if expect else 0), ctx
                            assert len(fs.sent("b")) - sent0 == (1 if expect else 0), ctx   # refused = not a byte on the wire
    assert combos == 2 * 2 * 2 * 5 * 5 * 4 and allowed == (4 + 1) * 4 and ecu.burn_count == allowed
    cli.is_m52_v3 = True
    cli.och_m52_ok = True
    # Hostile sample values: never a Burn, never a frame.
    sent0 = len(fs.sent("b"))
    for ram, age in ((float("nan"), 0.1), (760, float("nan")), (760, -0.1), (760, True), (True, 0.1), (249.99, 0.1), (-1, 0.1),
                     (760, float("inf")), ("abc", 0.1), (760, "old"), ([760], 0.1)):
        _expect_raises(BurnRefused, cli.burn_page_manual, 2, confirm=True, free_ram_bytes=ram, sample_age_s=age)
    try:
        cli.burn_page_manual(2, confirm=True, free_ram_bytes=float("inf"), sample_age_s=0.1)
        raise AssertionError("free_ram=inf must not burn")
    except (BurnRefused, OverflowError):
        pass
    for page in (0, 16, 255, -1, True, None, "2"):
        try:
            cli.burn_page_manual(page, confirm=True, free_ram_bytes=760, sample_age_s=0.1)
            raise AssertionError(f"burn of invalid page {page!r} accepted")
        except (ValueError, TypeError, BurnRefused):
            pass
    assert len(fs.sent("b")) == sent0, "a refused / invalid Burn put bytes on the wire"
    # burn_ve_page_manual forwards the very same gate.
    _expect_raises(BurnRefused, cli.burn_ve_page_manual, confirm=1, free_ram_bytes=760, sample_age_s=0.1)
    _expect_raises(BurnRefused, cli.burn_ve_page_manual, confirm=True, free_ram_bytes=249, sample_age_s=0.1)
    _expect_raises(BurnRefused, cli.burn_ve_page_manual, confirm=True, free_ram_bytes=760, sample_age_s=2.5)
    b0 = ecu.burn_count
    cli.burn_ve_page_manual(confirm=True, free_ram_bytes=250, sample_age_s=2.0)
    assert ecu.burn_count == b0 + 1 and fs.sent("b")[-1] == b"b\x00\x02"

    # W11-I6: the only place in the Co-Pilot that can emit a 'b' frame is the gated driver method, and the web layer
    # reaches it only through its two manual-burn handlers.
    import re

    proto_src = (LEGACY_COPILOT_DIR / "speeduino_protocol.py").read_text(encoding="utf-8")
    web_src = (LEGACY_COPILOT_DIR / "web_app.py").read_text(encoding="utf-8")
    assert len(re.findall(r'send_command\(\s*b"b"', proto_src)) == 1
    for other in sorted(LEGACY_COPILOT_DIR.glob("*.py")):
        if other.name != "speeduino_protocol.py":
            src = other.read_text(encoding="utf-8")
            assert 'b"b"' not in src and "b'b'" not in src, f"raw burn frame built in {other.name}"
    assert len(re.findall(r"\.burn_page_manual\b", web_src)) == 1 and len(re.findall(r"\.burn_ve_page_manual\b", web_src)) == 1
    assert web_src.count("confirm=True,") == 2 and "auto_burn" in web_src
    print(f"[PASS] W11-T7: burn gate matrix {combos} combinations ({allowed} allowed), keyword-only, hostile values, single gated 'b' path")


def test_w11_disconnect_detection_driver_and_web() -> None:
    import threading
    import time as _time

    import serial as _serial

    from copilot.speeduino_protocol import SpeeduinoDisconnected, SpeeduinoProtocolError

    # --- driver: a transport exception closes the port and is reported as a disconnection ---
    for where in ("write", "read", "reset"):
        for exc_obj in (_serial.SerialException("device reports readiness to read but returned no data"), OSError(5, "Input/output error")):
            cli, fs, ecu = _fake_client()
            cli.read_live_data(0.0)
            setattr(fs, "raise_on_" + where, exc_obj)
            exc = _expect_raises(SpeeduinoDisconnected, cli.read_live_data, 0.1)
            assert isinstance(exc, ConnectionError) and "ECU desconectada" in str(exc)
            assert fs.is_open is False and cli._ser is None and cli.is_connected is False, (where, exc_obj)
            _expect_raises(SpeeduinoDisconnected, cli.read_page_raw, 2, 0, 4)
            _expect_raises(SpeeduinoDisconnected, cli.write_page_ram_raw, 2, 0, b"\x10")
            _expect_raises(SpeeduinoDisconnected, cli.burn_page_manual, 2, confirm=True, free_ram_bytes=760, sample_age_s=0.1)
            assert fs.io_after_close == 0, "the closed port was used again"
    # the port dies while the driver is resynchronising after a timeout
    cli, fs, ecu = _fake_client()
    fs.plan = ["drop"]
    fs.reset_fail_from = fs.resets + 1
    fs.reset_fail_exc = _serial.SerialException("device disconnected")
    _expect_raises(SpeeduinoDisconnected, cli.read_page_raw, 2, 0, 4)
    assert fs.is_open is False and cli.is_connected is False and len(fs.sent("p")) == 1 and fs.io_after_close == 0
    # mid-write disconnection: the error surfaces, nothing is retried on a dead port
    cli, fs, ecu = _fake_client()

    def die_on_second(req, rep):
        fs.raise_on_read = _serial.SerialException("unplugged")
        return rep

    fs.plan = ["ok", die_on_second]
    _expect_raises(SpeeduinoDisconnected, cli.write_page_ram_raw, 2, 0, bytes(range(200)))
    assert cli.is_connected is False and len(fs.sent("M")) == 2
    # a timeout is NOT a disconnection (regression: TimeoutError is a subclass of OSError)
    cli, fs, ecu = _fake_client()
    fs.plan = ["drop", "drop"]
    exc = _expect_raises(SpeeduinoProtocolError, cli.read_live_data, 0.0)
    assert not isinstance(exc, ConnectionError) and cli.is_connected and fs.is_open

    # --- web: the poll loop notices within one cycle, switches auto-apply off and stops ---
    with TestClient(app) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        cli = controller.client
        fs = FakeSerial(cli.sim_ecu)
        cli._ser = fs                                    # same client, now on the fake serial transport
        cli.sim_ecu = None
        assert _wait_until(lambda: len(fs.sent("r")) >= 3), "poll loop is not using the fake transport"
        assert tc.post("/api/live-auto-apply", json={"enabled": True, "tables": ["ve"], "interval_sec": 1.5}).status_code == 200
        st = tc.get("/api/status").json()
        assert st["connected"] is True and st["live_auto_apply"] is True
        t0 = _time.monotonic()
        fs.raise_on_read = _serial.SerialException("device disconnected")
        assert _wait_until(lambda: controller.connected is False, timeout=2.0), "poll loop did not notice the disconnection"
        took = _time.monotonic() - t0
        st = tc.get("/api/status").json()
        assert st["connected"] is False and st["live_auto_apply"] is False and st["last_error"] == "ECU desconectada", st.get("last_error")
        assert cli.is_connected is False and fs.is_open is False
        assert took < 0.6, f"disconnection took {took:.2f} s to show (poll cycle is 0.1 s)"
        n_r = len(fs.writes)
        _time.sleep(0.3)
        assert len(fs.writes) == n_r and fs.io_after_close == 0, "polling continued on a closed port"
        assert tc.post("/api/ve/burn", json={"confirm": True}).status_code == 400          # not connected
        assert tc.post("/api/disconnect").status_code == 200

        # 5 consecutive generic failures == disconnected; fewer are only reported
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        cli = controller.client
        real_read = cli.read_live_data
        fails = [0]
        limit = [3]

        def flaky(t_sec):
            if fails[0] < limit[0]:
                fails[0] += 1
                raise RuntimeError("boom")
            return real_read(t_sec)

        cli.read_live_data = flaky
        assert _wait_until(lambda: fails[0] == 3 and controller.last_error is None, timeout=3.0), "3 failures must be survivable"
        assert controller.connected is True and cli.is_connected is True
        assert tc.post("/api/live-auto-apply", json={"enabled": True, "tables": ["ve"], "interval_sec": 1.5}).status_code == 200
        fails[0] = 0
        limit[0] = 10 ** 6
        assert _wait_until(lambda: controller.connected is False, timeout=3.0), "5 consecutive failures must disconnect"
        assert fails[0] == 5, f"expected exactly 5 failed polls before giving up, saw {fails[0]}"
        st = tc.get("/api/status").json()
        assert st["connected"] is False and st["live_auto_apply"] is False and st["last_error"] == "ECU desconectada"
        assert cli.is_connected is False
        assert tc.post("/api/disconnect").status_code == 200
    assert threading.active_count() < 50
    print("[PASS] W11-T9: SerialException/OSError -> SpeeduinoDisconnected + port closed; web poll loop disconnects in one cycle / after 5 failures, auto-apply off")


def test_w11_web_burn_endpoints_fail_closed() -> None:
    import threading
    import time as _time

    with TestClient(app) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        cli = controller.client
        ecu = cli.sim_ecu
        assert _wait_until(lambda: controller._last_sample_mono is not None and cli.och_m52_ok)
        assert tc.get("/api/status").json()["auto_burn"] is False
        real_read = cli.read_live_data

        # Freeze the poll loop inside read_live_data so that the "last sample" can be staged deterministically.
        gate = threading.Event()
        entered = threading.Event()

        def blocked(t_sec):
            entered.set()
            gate.wait(timeout=10.0)
            return real_read(t_sec)

        cli.read_live_data = blocked
        assert entered.wait(timeout=3.0)
        good = controller.copilot.last_sample
        assert good is not None and good.free_ram_bytes == 760

        def sample(free_ram):
            return TelemetrySample(t_sec=good.t_sec, rpm=900, map_kpa=34, baro_kpa=92, tps=0.5, afr=14.6, afr_target=14.7,
                                   clt=86, iat=35, load=22, ve_current=45, free_ram_bytes=free_ram)

        # Spy on the driver gate: the web layer has to refuse on its own (first gate) BEFORE asking the driver, and when
        # it does ask, it must hand over the real sample (freeRAM and age), not constants.
        driver_calls = []
        real_burn = cli.burn_page_manual

        def burn_spy(page, **kw):
            driver_calls.append((page, kw))
            return real_burn(page, **kw)

        cli.burn_page_manual = burn_spy

        def burn_all(expect_status, why):
            b0 = ecu.burn_count
            c0 = len(driver_calls)
            r1 = tc.post("/api/ve/burn", json={"confirm": True})
            r2 = tc.post("/api/tables/burn", json={"confirm": True, "pages": [3]})
            assert r1.status_code == expect_status and r2.status_code == expect_status, f"{why}: {r1.status_code}/{r2.status_code} {r1.text[:120]}"
            assert ecu.burn_count == b0 + (2 if expect_status == 200 else 0), why
            assert len(driver_calls) == c0 + (2 if expect_status == 200 else 0), f"{why}: the web gate let the request through to the driver"

        burns_before = ecu.burn_count
        # no explicit confirmation
        assert tc.post("/api/ve/burn", json={"confirm": False}).status_code == 400
        assert tc.post("/api/tables/burn", json={"confirm": False, "pages": [3]}).status_code == 400
        for body in ({}, {"confirm": 0}, {"confirm": "false"}, {"pages": [3]}):         # a missing confirmation is a refusal too
            assert tc.post("/api/ve/burn", json=body).status_code == 400, body
            assert tc.post("/api/tables/burn", json=dict(body, pages=[3])).status_code == 400, body
        assert tc.post("/api/ve/burn", json={"confirm": None}).status_code == 422
        # sample missing / stale
        controller._last_sample_mono = None
        burn_all(409, "no sample timestamp")
        controller._last_sample_mono = _time.monotonic()
        controller.copilot.last_sample = None
        burn_all(409, "no sample")
        controller.copilot.last_sample = good
        controller._last_sample_mono = _time.monotonic() - 2.5
        burn_all(409, "stale sample")
        # freeRAM: 0 used to slip through the old `0 < free < min` test
        for free in (0, 1, 249):
            controller._last_sample_mono = _time.monotonic()
            controller.copilot.last_sample = sample(free)
            burn_all(409, f"freeRAM {free}")
        # a configured threshold below 250 cannot lower the invariant; above 250 it is honoured
        controller.copilot.cfg.min_free_ram_bytes = 10
        controller._last_sample_mono = _time.monotonic()
        controller.copilot.last_sample = sample(249)
        burn_all(409, "min_free_ram_bytes below the invariant")
        controller.copilot.cfg.min_free_ram_bytes = 400
        controller._last_sample_mono = _time.monotonic()
        controller.copilot.last_sample = sample(399)
        burn_all(409, "configured threshold 400")
        controller.copilot.cfg.min_free_ram_bytes = 250
        assert ecu.burn_count == burns_before, "a refused Burn reached the ECU"
        # fresh sample, enough RAM, explicit confirmation -> both endpoints burn
        controller._last_sample_mono = _time.monotonic()
        controller.copilot.last_sample = sample(250)
        burn_all(200, "fresh sample with 250 B")
        assert [c[0] for c in driver_calls[-2:]] == [2, 3]
        for _pg, kw in driver_calls[-2:]:
            assert sorted(kw) == ["confirm", "free_ram_bytes", "sample_age_s"] and kw["confirm"] is True, kw
            assert kw["free_ram_bytes"] == 250 and 0.0 <= kw["sample_age_s"] <= 2.0, kw
        # second gate (driver): Page 15 refused when the driver has not confirmed the M52 v3 firmware, even if the web flag says writable
        controller._last_sample_mono = _time.monotonic()
        controller.copilot.last_sample = sample(760)
        assert controller.copilot.multitable.page15_writable is True
        cli.is_m52_v3 = False
        b0 = ecu.burn_count
        c0 = len(driver_calls)
        r = tc.post("/api/tables/burn", json={"confirm": True, "pages": [15]})
        assert r.status_code == 409 and "Page 15" in r.text and ecu.burn_count == b0, r.text
        assert len(driver_calls) == c0 + 1 and driver_calls[-1][0] == 15 and driver_calls[-1][1]["free_ram_bytes"] == 760
        cli.is_m52_v3 = True
        controller.copilot.multitable.page15_writable = False                     # first gate (web)
        assert tc.post("/api/tables/burn", json={"confirm": True, "pages": [15]}).status_code == 409 and ecu.burn_count == b0
        assert len(driver_calls) == c0 + 1
        controller.copilot.multitable.page15_writable = True
        controller._last_sample_mono = _time.monotonic()
        r = tc.post("/api/tables/burn", json={"confirm": True, "pages": [15]})
        assert r.status_code == 200 and ecu.burn_count == b0 + 1

        # Live auto-apply obeys the same fail-closed sample rule (and never burns). The tick is driven on the app's own
        # event loop (the poll loop is still frozen), with real pending VE changes so that a tick that runs does write.
        t = 50.0
        for _ in range(40):
            controller.copilot.process_sample(TelemetrySample(
                t_sec=t, rpm=2600.0, map_kpa=62.0, baro_kpa=92.0, tps=15.0, afr=15.0, afr_target=12.8, clt=88.0, iat=35.0,
                load=45.0, ve_current=60.0, pw_ms=3.5, ego_corr=105.0))
            t += 0.05
        assert len(controller.copilot.compute_target_ve_table()[1]) > 0
        assert tc.post("/api/live-auto-apply", json={"enabled": True, "tables": ["ve"], "interval_sec": 1.5}).status_code == 200
        w0 = ecu.ram_write_count
        for stage in ("none", "no-clock", "stale", "low0", "low249"):
            controller.copilot.last_sample = None if stage == "none" else sample({"low0": 0, "low249": 249}.get(stage, 760))
            controller._last_sample_mono = None if stage == "no-clock" else \
                ((_time.monotonic() - 2.5) if stage == "stale" else _time.monotonic())
            assert tc.portal.call(controller._run_live_auto_apply_tick, True) == 0, stage
            assert ecu.ram_write_count == w0, f"auto-apply wrote to the ECU with sample state {stage!r}"
        controller.copilot.last_sample = sample(250)
        controller._last_sample_mono = _time.monotonic()
        assert tc.portal.call(controller._run_live_auto_apply_tick, True) >= 1, "positive control: a fresh sample with 250 B must apply"
        assert ecu.ram_write_count > w0 and controller.copilot.current_ve_table == [
            [int(ecu.page2_ram[li * 16 + ri]) for ri in range(16)] for li in range(16)]
        assert ecu.burn_count == b0 + 1, "auto-apply must never burn"
        controller.live_auto_apply = False
        b_end = ecu.burn_count

        del cli.burn_page_manual
        cli.read_live_data = real_read
        gate.set()
        assert _wait_until(lambda: controller.copilot.last_sample is not None and controller.copilot.last_sample.free_ram_bytes == 760)
        assert ecu.burn_count == b_end
        assert tc.post("/api/disconnect").status_code == 200
        # disconnected -> 400, and the sample clock is cleared
        assert controller._last_sample_mono is None
        assert tc.post("/api/ve/burn", json={"confirm": True}).status_code == 400
    print("[PASS] W11-T10: /api/ve/burn and /api/tables/burn fail closed (no / stale sample, freeRAM 0..249, threshold floor 250), double Page 15 gate")


def test_w11_verified_writes_keep_local_state_consistent() -> None:
    with TestClient(app, raise_server_exceptions=False) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        cli = controller.client
        ecu = cli.sim_ecu
        assert _wait_until(lambda: cli.och_m52_ok)
        flag = [False]
        _forgetful(ecu, flag)
        mt = controller.copilot.multitable

        def ecu_ve():
            return [[int(ecu.page2_ram[li * 16 + ri]) for ri in range(16)] for li in range(16)]

        def ecu_ign():
            return [[int(ecu.page3_ram[li * 16 + ri]) - 40 for ri in range(16)] for li in range(16)]

        def ecu_vvt():
            return [[ecu.page7_ram[80 + li * 8 + ri] * 0.5 for ri in range(8)] for li in range(8)]

        def local_state():
            return (
                [row[:] for row in controller.copilot.current_ve_table], [row[:] for row in mt.ign_table],
                [row[:] for row in mt.vvt_table], mt.page15_cfg.to_bytes(), len(controller.copilot.ve_snapshots), len(mt.snapshots),
                sorted(controller.dirty_pages), controller.ram_write_count, len(controller.recent_changes),
            )

        def assert_in_sync(why):
            assert controller.copilot.current_ve_table == ecu_ve(), f"{why}: VE local != ECU RAM"
            assert [[int(v) for v in row] for row in mt.ign_table] == ecu_ign(), f"{why}: ignition local != ECU RAM"
            assert [[float(v) for v in row] for row in mt.vvt_table] == ecu_vvt(), f"{why}: VANOS local != ECU RAM"
            assert mt.page15_cfg.to_bytes() == bytes(ecu.page15_ram[106:200]), f"{why}: Page 15 local != ECU RAM"

        assert_in_sync("after connect")

        # 1) healthy edits: the value the ECU gets is exactly the value the Co-Pilot keeps (clamps included)
        wot_row = max(range(16), key=lambda i: mt.ign_load_bins[i])
        low_row = min(range(16), key=lambda i: mt.ign_load_bins[i])
        assert mt.ign_load_bins[wot_row] >= 85.0 > mt.ign_load_bins[low_row]
        for v in (-3, 5.4, 5.5, 6.5, 27.5, 28.49, 28.5, 35, 41.5, 42.5, 60):
            for row in (wot_row, low_row):
                r = tc.post("/api/tables/edit-cell", json={"table_id": "ign", "li": row, "ri": 5, "value": v})
                assert r.status_code == 200, r.text
                got = ecu.page3_ram[row * 16 + 5] - 40
                assert got == mt.ign_table[row][5] == r.json()["new"], f"ign edit {v}: ECU {got}, local {mt.ign_table[row][5]}, reply {r.json()['new']}"
                assert 6 <= got <= (28 if row == wot_row else 42), f"ignition clamp violated: {got} deg in row {row}"
        for v in (0, 0.4, 0.5, 1.5, 254.5, 255.5, 300, 77.5, 78.5):
            r = tc.post("/api/tables/edit-cell", json={"table_id": "ve", "li": 2, "ri": 9, "value": v})
            assert r.status_code == 200 and ecu.page2_ram[2 * 16 + 9] == controller.copilot.current_ve_table[2][9] == r.json()["new"], (v, r.text)
            assert 1 <= ecu.page2_ram[2 * 16 + 9] <= 255
        for v in (-5, 0.2, 0.25, 0.75, 49.74, 99.8, 150):
            r = tc.post("/api/tables/edit-cell", json={"table_id": "vvt", "li": 4, "ri": 4, "value": v})
            assert r.status_code == 200 and ecu.page7_ram[80 + 4 * 8 + 4] * 0.5 == mt.vvt_table[4][4] == r.json()["new"], (v, r.text)
        r = tc.post("/api/tables/edit-cell", json={"table_id": "page15", "field": "ego_delay_ms", "index": 0, "value": 450})
        assert r.status_code == 200
        assert_in_sync("after healthy edits")
        for bad in ({"table_id": "ve", "li": 99, "ri": 0, "value": 50}, {"table_id": "ign", "li": 0, "ri": -1, "value": 20},
                    {"table_id": "ve", "li": 0, "ri": 0, "value": "abc"}, {"table_id": "vvt", "li": 8, "ri": 0, "value": 10}):
            before = local_state()
            assert tc.post("/api/tables/edit-cell", json=bad).status_code == 400, bad
            assert local_state() == before
        assert_in_sync("after rejected edits")

        # 2) W11-I5: the ECU acknowledges but keeps an old byte -> the request fails and NOTHING local changes
        flag[0] = True
        edits = [
            {"table_id": "ve", "li": 0, "ri": 0, "value": controller.copilot.current_ve_table[0][0] + 3},
            {"table_id": "ign", "li": low_row, "ri": 1, "value": mt.ign_table[low_row][1] + 2},
            {"table_id": "vvt", "li": 1, "ri": 1, "value": 50.0 if mt.vvt_table[1][1] != 50.0 else 40.0},
            {"table_id": "page15", "field": "itb_baro_switch_pct", "value": 88 if mt.page15_cfg.to_dict()["itb_baro_switch_pct"] != 88 else 87},
        ]
        for body in edits:
            before = local_state()
            n_forgot = len(ecu.forgotten)
            r = tc.post("/api/tables/edit-cell", json=body)
            assert r.status_code == 500, f"{body}: {r.status_code} {r.text[:120]}"
            assert len(ecu.forgotten) == n_forgot + 1
            assert local_state() == before, f"local state changed although the write could not be verified: {body}"
        # /api/ve/apply-ram with real pending changes
        t = 50.0
        for _ in range(40):
            controller.copilot.process_sample(TelemetrySample(
                t_sec=t, rpm=2600.0, map_kpa=62.0, baro_kpa=92.0, tps=15.0, afr=15.0, afr_target=12.8, clt=88.0, iat=35.0,
                load=45.0, ve_current=60.0, pw_ms=3.5, ego_corr=105.0))
            t += 0.05
        _, pending, _ = controller.copilot.compute_target_ve_table()
        assert len(pending) > 0
        before = local_state()
        assert tc.post("/api/ve/apply-ram").status_code == 500
        assert local_state() == before
        # /api/tables/apply-ram (Page 15 card): the proposal builder is pinned so that the write really changes one byte
        p15_new = mt.page15_cfg.from_bytes(mt.page15_cfg.to_bytes())
        p15_new.apply_field_edit("itb_baro_switch_pct", 91 if mt.page15_cfg.to_dict()["itb_baro_switch_pct"] != 91 else 90)
        assert p15_new.to_bytes() != mt.page15_cfg.to_bytes()
        mt.build_patched_page15 = lambda _tid: p15_new.from_bytes(p15_new.to_bytes())
        try:
            before = local_state()
            n_forgot = len(ecu.forgotten)
            r = tc.post("/api/tables/apply-ram", json={"table_id": "itb_switch"})
            assert r.status_code == 500 and len(ecu.forgotten) == n_forgot + 1, f"{r.status_code} {r.text[:120]}"
            assert local_state() == before, "Page 15 local state changed although the apply could not be verified"
            flag[0] = False
            assert tc.post("/api/tables/apply-ram", json={"table_id": "itb_switch"}).status_code == 200
            assert mt.page15_cfg.to_bytes() == p15_new.to_bytes() == bytes(ecu.page15_ram[106:200])
            flag[0] = True
        finally:
            del mt.build_patched_page15
        # Undo: one good edit first (creates the snapshot to go back to), then a failing undo
        flag[0] = False
        tc.post("/api/ve/apply-ram")                                                    # heal: push the pending VE for real
        v0 = controller.copilot.current_ve_table[7][7]
        assert tc.post("/api/tables/edit-cell", json={"table_id": "ve", "li": 7, "ri": 7, "value": v0 + 6}).status_code == 200
        i0 = mt.ign_table[low_row][3]
        assert tc.post("/api/tables/edit-cell", json={"table_id": "ign", "li": low_row, "ri": 3, "value": i0 + 3}).status_code == 200
        assert_in_sync("before undo")
        flag[0] = True
        for path in ("/api/ve/undo", "/api/tables/undo"):
            before = local_state()
            r = tc.post(path)
            assert r.status_code == 500, f"{path}: {r.status_code} {r.text[:120]}"
            assert local_state() == before, f"{path}: local state rolled back although the ECU RAM write was not verified"
        assert controller.copilot.current_ve_table[7][7] == v0 + 6 and mt.ign_table[low_row][3] == i0 + 3
        assert ecu.burn_count == 0

        # 3) healthy again: undo really restores, and local == ECU RAM for every table afterwards
        flag[0] = False
        assert tc.post("/api/tables/undo").status_code == 200
        assert_in_sync("after undo-all")
        assert tc.post("/api/ve/undo").status_code == 200
        assert_in_sync("after VE undo")
        for _ in range(6):
            assert tc.post("/api/tables/undo").status_code == 200
            assert_in_sync("after repeated undo")
        assert ecu.burn_count == 0, "no path of this test may burn"
        assert tc.post("/api/disconnect").status_code == 200
    print("[PASS] W11-T6 / W11-I5: unverified RAM writes leave Co-Pilot state untouched (apply / edit / undo); verified ones keep local == ECU RAM")


# =====================================================================================================
# Wave 12 (docs/specs/w12_serial_tcp_proxy.md) - Mode 1 serial <-> TCP proxy, W12-T1 .. W12-T9
# The ECU side is always an in-memory port (ProxyFakeSerial, injected by replacing open_safe_serial in the proxy
# module) or the simulator: no physical serial port is opened. The TCP side is a real loopback socket on port 0.
# =====================================================================================================
class ProxyFakeSerial:
    """Thread-safe in-memory stand-in for serial.Serial as SerialTCPProxy uses it (port I/O runs in worker threads)."""

    def __init__(self, timeout: float = 0.005):
        import threading as _th

        self.is_open = True
        self.timeout = timeout
        self._rx = bytearray()           # ECU -> host bytes waiting in the "OS buffer"
        self._cv = _th.Condition()
        self._busy = _th.Lock()
        self.written = bytearray()       # host -> ECU bytes, in order
        self.write_calls = 0
        self.read_calls = 0
        self.resets = 0
        self.overlaps = 0                # two threads inside read()/write() at the same time
        self.io_after_close = 0
        self.fail_read = None            # exception instance raised by in_waiting / read()
        self.fail_read_once = None
        self.fail_write = None
        self.fail_reset = None
        self.hang_read = None            # threading.Event: read() blocks on it (dead driver) until close()
        self.hang_reset = None           # threading.Event: reset_input_buffer() blocks on it until close()
        self.on_write = None             # callable(bytes) -> bytes the "ECU" answers with

    def inject(self, data: bytes) -> None:
        with self._cv:
            self._rx.extend(data)
            self._cv.notify_all()

    def pending(self) -> int:
        with self._cv:
            return len(self._rx)

    def _closed_io(self):
        import serial as _serial

        self.io_after_close += 1
        raise _serial.SerialException("Attempting to use a port that is not open")

    @property
    def in_waiting(self) -> int:
        if not self.is_open:
            self._closed_io()
        if self.fail_read is not None:
            raise self.fail_read
        return self.pending()

    def read(self, n: int = 1) -> bytes:
        if not self.is_open:
            self._closed_io()
        mine = self._busy.acquire(blocking=False)
        if not mine:
            self.overlaps += 1
        try:
            self.read_calls += 1
            if self.fail_read_once is not None:
                exc, self.fail_read_once = self.fail_read_once, None
                raise exc
            if self.fail_read is not None:
                raise self.fail_read
            if self.hang_read is not None:
                self.hang_read.wait(30.0)
                return b""
            with self._cv:
                if not self._rx:
                    self._cv.wait(self.timeout)
                chunk = bytes(self._rx[:n])
                del self._rx[:n]
            return chunk
        finally:
            if mine:
                self._busy.release()

    def write(self, data: bytes) -> int:
        if not self.is_open:
            self._closed_io()
        mine = self._busy.acquire(blocking=False)
        if not mine:
            self.overlaps += 1
        try:
            if self.fail_write is not None:
                raise self.fail_write
            self.write_calls += 1
            self.written.extend(data)
            reply = self.on_write(bytes(data)) if self.on_write is not None else b""
        finally:
            if mine:
                self._busy.release()
        if reply:
            self.inject(reply)
        return len(data)

    def flush(self) -> None:
        if not self.is_open:
            self._closed_io()

    def reset_input_buffer(self) -> None:
        if not self.is_open:
            self._closed_io()
        if self.fail_reset is not None:
            raise self.fail_reset
        if self.hang_reset is not None:
            self.hang_reset.wait(30.0)
        with self._cv:
            self.resets += 1
            self._rx.clear()

    def close(self) -> None:
        self.is_open = False
        if self.hang_read is not None:
            self.hang_read.set()
        if self.hang_reset is not None:
            self.hang_reset.set()


class _W12SerialPatch:
    """Replaces copilot.serial_tcp_proxy.open_safe_serial by a factory of ProxyFakeSerial for the duration of a block."""

    def __init__(self, factory=None):
        self.factory = factory or ProxyFakeSerial
        self.fakes = []
        self.calls = []

    def __enter__(self):
        import copilot.serial_tcp_proxy as stp

        self._stp = stp
        self._orig = stp.open_safe_serial

        def _open(port, baudrate, timeout):
            self.calls.append((port, baudrate, timeout))
            fake = self.factory()
            self.fakes.append(fake)
            return fake

        stp.open_safe_serial = _open
        return self

    def __exit__(self, *exc_info):
        self._stp.open_safe_serial = self._orig
        return False


async def _w12_wait(pred, timeout: float = 3.0) -> bool:
    import time as _time

    end = _time.monotonic() + timeout
    while _time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.002)
    return bool(pred())


async def _w12_connect(proxy):
    """Open a TCP session and wait until the proxy has really started serving it (stale-byte flush done)."""
    assert proxy.active_clients == 0, "previous session still active"
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
    assert await _w12_wait(lambda: proxy.active_clients == 1), "proxy did not start the client session"
    return reader, writer


async def _w12_close(proxy, writer) -> None:
    writer.close()
    try:
        await writer.wait_closed()
    except (ConnectionError, OSError):
        pass
    assert await _w12_wait(lambda: proxy.active_clients == 0 and proxy._client_writer is None), "session not torn down"


async def _w12_read_eof(reader, timeout: float = 3.0) -> bytes:
    """Everything the peer still delivers until it closes the connection (b'' == closed without a byte)."""
    out = bytearray()
    while True:
        try:
            chunk = await asyncio.wait_for(reader.read(65536), timeout)
        except asyncio.TimeoutError:                        # NB: a subclass of OSError - must not pass for "closed"
            raise AssertionError(f"peer did not close the connection within {timeout} s ({len(out)} B received)") from None
        except (ConnectionError, OSError):
            break
        if not chunk:
            break
        out.extend(chunk)
    return bytes(out)


def _w12_live_reply(n: int = 134) -> bytes:
    return bytes([0x00]) + bytes(SimulatedSpeeduinoECU()._build_live_bytes())[:n]


def test_w12_proxy_transparency_fuzz() -> None:
    import random
    import struct as _st

    rnd = random.Random(0x12C0FFEE)
    live_frame = encode_crc_frame(_w12_live_reply())
    mark = b"\x7e<END-OF-STREAM>\x7e"

    def stream(n_target: int) -> bytes:
        out = bytearray()
        while len(out) < n_target:
            k = rnd.random()
            if k < 0.20:
                out += encode_crc_frame(b"A")
            elif k < 0.40:
                out += encode_crc_frame(b"r\x00\x30" + _st.pack("<HH", 0, 134))
            elif k < 0.55:
                out += live_frame
            elif k < 0.65:
                out += encode_crc_frame(b"M\x00\x02" + _st.pack("<HH", rnd.randrange(200), 16) + rnd.randbytes(16))
            elif k < 0.75:
                out += encode_crc_frame(bytes([0x00]) + rnd.randbytes(rnd.randrange(1, 300)))
            elif k < 0.80:
                out += b"\x00" * rnd.randrange(1, 40) + b"\xff" * rnd.randrange(1, 40)
            else:
                out += rnd.randbytes(rnd.randrange(1, 400))
        return bytes(out[:n_target])

    def pieces(data: bytes):
        pos = 0
        while pos < len(data):
            n = rnd.choice((1, 1, 2, 3, 7, 16, 64, 141, 500, 4096, 6000))
            yield data[pos:pos + n]
            pos += n

    async def run_serial() -> None:
        with _W12SerialPatch() as sp:
            samples = []
            proxy = SerialTCPProxy(port="fake://w12-ecu", tcp_port=0, on_sample=samples.append)
            await proxy.start()
            fake = sp.fakes[0]
            total = 0
            try:
                for idx in range(200):
                    a = stream(1 if idx == 0 else (5000 if idx == 1 else rnd.randint(1, 5000)))     # TunerStudio -> ECU
                    b = stream(5000 if idx == 0 else (1 if idx == 1 else rnd.randint(1, 5000)))     # ECU -> TunerStudio
                    w0 = len(fake.written)
                    reader, writer = await _w12_connect(proxy)

                    async def send_a():
                        for pc in pieces(a):
                            writer.write(pc)
                            if rnd.random() < 0.5:
                                await writer.drain()
                            if rnd.random() < 0.2:
                                await asyncio.sleep(0)
                        await writer.drain()

                    async def inject_b():
                        for pc in pieces(b):
                            fake.inject(pc)
                            if rnd.random() < 0.3:
                                await asyncio.sleep(0)
                        fake.inject(mark)

                    async def recv_b():
                        return await asyncio.wait_for(reader.readexactly(len(b) + len(mark)), 10.0)

                    _, _, got = await asyncio.gather(send_a(), inject_b(), recv_b())
                    assert got == b + mark, f"session {idx}: ECU -> TS stream altered ({len(got)} B)"
                    assert await _w12_wait(lambda: len(fake.written) - w0 >= len(a)), f"session {idx}: TS -> ECU bytes missing"
                    assert bytes(fake.written[w0:]) == a, f"session {idx}: TS -> ECU stream altered"
                    await _w12_close(proxy, writer)
                    assert bytes(fake.written[w0:]) == a, f"session {idx}: bytes written to the ECU at teardown"
                    total += len(a) + len(b) + len(mark)
                assert proxy.bytes_forwarded == total, (proxy.bytes_forwarded, total)
                assert fake.overlaps == 0, "two threads used the serial port at the same time"
                assert fake.resets == 200 and proxy.rejected_clients == 0 and proxy.last_error is None
                assert len(samples) > 0, "the sniffer was not active during the transparency run"
            finally:
                await proxy.stop()
            assert fake.is_open is False and fake.io_after_close == 0

    async def run_simulator() -> None:
        # Simulator path: whatever the fragmentation, the client gets exactly the replies of an ECU fed frame by frame.
        ecu = SimulatedSpeeduinoECU()
        twin = SimulatedSpeeduinoECU()
        proxy = SerialTCPProxy(port="sim://m52", tcp_port=0, sim_ecu=ecu)
        await proxy.start()
        try:
            for _ in range(30):
                frames = []
                for _n in range(rnd.randint(1, 12)):
                    k = rnd.random()
                    if k < 0.3:
                        frames.append(encode_crc_frame(b"Q"))
                    elif k < 0.5:
                        frames.append(encode_crc_frame(b"S"))
                    elif k < 0.8:
                        pg = rnd.choice((2, 3, 7, 15))
                        frames.append(encode_crc_frame(b"p\x00" + bytes([pg]) + _st.pack("<HH", rnd.randrange(64), rnd.randrange(1, 64))))
                    else:
                        frames.append(encode_crc_frame(b"M\x00\x02" + _st.pack("<HH", rnd.randrange(200), 8) + rnd.randbytes(8)))
                expect = b"".join(twin.exchange_frame(f) for f in frames)
                reader, writer = await _w12_connect(proxy)
                for pc in pieces(b"".join(frames)):
                    writer.write(pc)
                    await writer.drain()
                    if rnd.random() < 0.3:
                        await asyncio.sleep(0)
                expect += twin.exchange_frame(encode_crc_frame(b"C"))          # end marker: nothing may sit in front of it
                writer.write(encode_crc_frame(b"C"))
                await writer.drain()
                got = await asyncio.wait_for(reader.readexactly(len(expect)), 5.0)
                assert got == expect
                await _w12_close(proxy, writer)
            assert bytes(ecu.page2_ram) == bytes(twin.page2_ram) and ecu.ram_write_count == twin.ram_write_count
        finally:
            await proxy.stop()

    asyncio.run(run_serial())
    asyncio.run(run_simulator())
    print("[PASS] W12-T1: 200 fuzzed sessions (frames + garbage, 1..5000 B, random fragmentation both ways, sniffer on): byte-exact both directions; simulator path too")


def test_w12_proxy_exclusive_client_and_stale_bytes() -> None:
    import socket as _socket
    import struct as _st

    q_frame = encode_crc_frame(b"Q")
    q_reply = encode_crc_frame(b"\x00speeduino 202501")
    burn = encode_crc_frame(b"b\x00\x02")
    write = encode_crc_frame(b"M\x00\x02" + _st.pack("<HH", 0, 8) + b"\x99" * 8)

    async def run_serial() -> None:
        with _W12SerialPatch() as sp:
            proxy = SerialTCPProxy(port="fake://w12-ecu", tcp_port=0)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                assert all(s.getsockname()[0] in ("127.0.0.1", "::1") for s in proxy._server.sockets)
                # W12-T3 (first session): bytes that reached the port before anybody connected
                fake.inject(b"STALE-BEFORE-THE-FIRST-CLIENT")
                r1, w1 = await _w12_connect(proxy)
                assert fake.resets == 1 and fake.pending() == 0
                sock = proxy._client_writer.get_extra_info("socket")
                assert sock.getsockopt(_socket.IPPROTO_TCP, _socket.TCP_NODELAY) != 0, "TCP_NODELAY not set (X7)"
                w1.write(b"first-1")
                await w1.drain()
                fake.inject(b"ecu-1")
                assert await asyncio.wait_for(r1.readexactly(5), 2.0) == b"ecu-1"
                assert await _w12_wait(lambda: bytes(fake.written) == b"first-1")

                # W12-T2: a second client while the first one is being served
                resets0 = fake.resets

                def proxy_tasks():
                    return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

                assert len(proxy_tasks()) == 2, f"expected one client handler + one serial pump, found {proxy_tasks()}"
                for n in range(1, 4):
                    r2, w2 = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
                    try:
                        w2.write(write + burn)                    # the worst it could try: RAM write + EEPROM burn
                        await w2.drain()
                    except (ConnectionError, OSError):
                        pass
                    fake.inject(b"ecu-%d!" % n)                  # ECU bytes while the intruder is (briefly) connected
                    assert await _w12_read_eof(r2, 2.0) == b"", "second client was served / received ECU bytes"
                    assert await _w12_wait(lambda: proxy.rejected_clients == n)
                    w2.close()
                    assert await asyncio.wait_for(r1.readexactly(6), 2.0) == b"ecu-%d!" % n     # all of it went to client 1
                    assert proxy.active_clients == 1
                w1.write(b"first-2")
                await w1.drain()
                assert await _w12_wait(lambda: bytes(fake.written) == b"first-1first-2")
                await asyncio.sleep(0.05)
                assert bytes(fake.written) == b"first-1first-2", "bytes of a rejected client reached the serial port"
                assert len(proxy_tasks()) == 2, f"a rejected client left a task / a second serial reader behind: {proxy_tasks()}"
                assert fake.resets == resets0 and fake.overlaps == 0, "a rejected client touched the serial port"

                # W12-T3: late ECU bytes between two sessions
                await _w12_close(proxy, w1)
                await asyncio.sleep(0.03)                         # let a read that was already in flight finish
                reads0 = fake.read_calls
                stale = encode_crc_frame(bytes([0x00]) + bytes(range(64))) + b"\xaa\xbb late bytes"
                fake.inject(stale)
                await asyncio.sleep(0.06)
                assert fake.pending() == len(stale) and fake.read_calls == reads0, "the port is being read with no client connected"
                r3, w3 = await _w12_connect(proxy)
                assert fake.resets == resets0 + 1 and fake.pending() == 0
                fake.on_write = lambda d: q_reply if d == q_frame else b""
                w3.write(q_frame)
                await w3.drain()
                first = await asyncio.wait_for(r3.readexactly(len(q_reply)), 2.0)
                assert first == q_reply, "bytes received from the ECU before the session were handed to the new client"
                fake.inject(b"<mark>")
                assert await asyncio.wait_for(r3.readexactly(6), 2.0) == b"<mark>"
                await _w12_close(proxy, w3)
                assert proxy.rejected_clients == 3
            finally:
                await proxy.stop()

    async def run_simulator() -> None:
        ecu = SimulatedSpeeduinoECU()
        proxy = SerialTCPProxy(port="sim://m52", tcp_port=0, sim_ecu=ecu)
        await proxy.start()
        try:
            r1, w1 = await _w12_connect(proxy)
            w1.write(q_frame)
            await w1.drain()
            assert await asyncio.wait_for(r1.readexactly(len(q_reply)), 2.0) == q_reply
            ram0 = bytes(ecu.page2_ram)
            r2, w2 = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
            try:
                w2.write(write + burn)
                await w2.drain()
            except (ConnectionError, OSError):
                pass
            assert await _w12_read_eof(r2, 2.0) == b""
            w2.close()
            assert await _w12_wait(lambda: proxy.rejected_clients == 1)
            await asyncio.sleep(0.03)
            assert ecu.ram_write_count == 0 and ecu.burn_count == 0 and bytes(ecu.page2_ram) == ram0, "rejected client wrote to the ECU"
            # half a frame left behind by client 1 must not be glued to the first frame of the next client
            w1.write(write[:9])
            await w1.drain()
            await asyncio.sleep(0.02)
            await _w12_close(proxy, w1)
            r3, w3 = await _w12_connect(proxy)
            w3.write(q_frame)
            await w3.drain()
            assert await asyncio.wait_for(r3.readexactly(len(q_reply)), 2.0) == q_reply
            assert ecu.ram_write_count == 0
            await _w12_close(proxy, w3)
        finally:
            await proxy.stop()

    asyncio.run(run_serial())
    asyncio.run(run_simulator())
    print("[PASS] W12-T2/T3: one client at a time (intruders closed, not a byte to/from the port), stale ECU bytes flushed at session start, no reader without a client")


def test_w12_proxy_stop_is_bounded() -> None:
    import socket as _socket
    import threading as _th
    import time as _time

    import serial as _serial

    async def scenario(kind: str) -> float:
        with _W12SerialPatch() as sp:
            proxy = SerialTCPProxy(port="fake://w12-ecu", tcp_port=0)
            await proxy.start()
            fake = sp.fakes[0]
            port = proxy.tcp_port
            helpers = []
            reader = writer = None
            if kind == "hung_serial":
                fake.hang_read = _th.Event()
            if kind != "no_client":
                if kind == "client_not_reading":
                    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
                    sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_RCVBUF, 4096)
                    sock.setblocking(False)
                    await asyncio.get_running_loop().sock_connect(sock, ("127.0.0.1", port))
                    reader, writer = await asyncio.open_connection(sock=sock)
                    assert await _w12_wait(lambda: proxy.active_clients == 1)
                else:
                    reader, writer = await _w12_connect(proxy)
            client_task = proxy._client_task

            if kind == "active":
                async def chatter():
                    try:
                        while True:
                            writer.write(b"\x55" * 256)
                            await writer.drain()
                            fake.inject(b"\xaa" * 256)
                            await asyncio.sleep(0.001)
                    except (ConnectionError, OSError):
                        pass

                async def drainer():
                    try:
                        while await reader.read(65536):
                            pass
                    except (ConnectionError, OSError):
                        pass

                helpers = [asyncio.create_task(chatter()), asyncio.create_task(drainer())]
                assert await _w12_wait(lambda: len(fake.written) > 4096 and proxy.bytes_forwarded > 16384)
            elif kind == "client_not_reading":
                fake.inject(bytes(32 * 1024 * 1024))             # the client never reads: TCP buffers fill up
                assert await _w12_wait(lambda: fake.pending() == 0, 10.0)
                await asyncio.sleep(0.1)
                assert proxy._client_writer.transport.get_write_buffer_size() > 0, "scenario not reached: nothing is stuck"
            elif kind == "dead_serial":
                fake.fail_read = _serial.SerialException("device disconnected")
                assert await _w12_wait(lambda: proxy.last_error is not None)
            elif kind == "hung_serial":
                assert await _w12_wait(lambda: fake.read_calls >= 1)     # the pump is stuck inside read(), holding the port
                writer.write(b"queued behind the hung read")
                await writer.drain()
                await asyncio.sleep(0.05)

            t0 = _time.monotonic()
            await asyncio.wait_for(proxy.stop(), 8.0)                # the wait_for is only a safety net for the suite
            took = _time.monotonic() - t0
            assert took <= 5.0, f"stop() took {took:.2f} s with {kind}"
            snapshot = (len(fake.written), fake.write_calls)
            assert fake.is_open is False and proxy.is_running is False and proxy.active_clients == 0, kind
            assert client_task is None or client_task.done(), f"{kind}: client task still alive after stop()"
            if writer is not None:
                for _ in range(20):                                  # the client keeps pushing after the stop
                    try:
                        writer.write(b"after-stop")
                        await writer.drain()
                    except (ConnectionError, OSError):
                        break
                    await asyncio.sleep(0.005)
            await asyncio.sleep(0.15)
            assert (len(fake.written), fake.write_calls) == snapshot, f"{kind}: serial written after stop()"
            assert fake.io_after_close == 0, f"{kind}: closed port used again"
            if kind == "hung_serial":
                assert b"queued behind the hung read" not in bytes(fake.written)
            try:
                _r, _w = await asyncio.open_connection("127.0.0.1", port)
                _w.close()
                refused = False
            except ConnectionRefusedError:
                refused = True
            assert refused, f"{kind}: the proxy port still accepts connections after stop()"
            for h in helpers:
                h.cancel()
            await asyncio.gather(*helpers, return_exceptions=True)
            if writer is not None:
                writer.close()
            await asyncio.sleep(0.02)
            orphans = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
            assert orphans == [], f"{kind}: tasks left behind by stop(): {orphans}"
            t0 = _time.monotonic()
            await asyncio.wait_for(proxy.stop(), 8.0)                # idempotent
            assert _time.monotonic() - t0 < 5.0
            if kind == "active":                                     # start() after stop() gives a working proxy again
                await proxy.start()
                fake2 = sp.fakes[1]
                r, w = await _w12_connect(proxy)
                w.write(b"again")
                await w.drain()
                fake2.inject(b"alive")
                assert await asyncio.wait_for(r.readexactly(5), 2.0) == b"alive"
                assert await _w12_wait(lambda: bytes(fake2.written) == b"again")
                await asyncio.wait_for(proxy.stop(), 8.0)
                assert fake2.is_open is False and await _w12_read_eof(r, 2.0) == b""
                w.close()
            return took

    times = {}
    for kind in ("no_client", "idle", "active", "client_not_reading", "dead_serial", "hung_serial"):
        times[kind] = asyncio.run(scenario(kind))
    print("[PASS] W12-T4: stop() bounded (<= 5 s) with no client / idle / active / client not reading / dead serial / hung read: "
          + ", ".join(f"{k} {v:.2f}s" for k, v in times.items()) + "; no write, task or accept afterwards")


def test_w12_proxy_serial_fault_handling() -> None:
    import socket as _socket
    import time as _time

    import serial as _serial

    async def driver_case(where: str, exc: BaseException) -> None:
        with _W12SerialPatch() as sp:
            errs = []
            proxy = SerialTCPProxy(port="fake://w12-ecu", tcp_port=0, on_error=errs.append)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                if where == "session_start":
                    fake.fail_reset = exc
                    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
                else:
                    reader, writer = await _w12_connect(proxy)
                    writer.write(b"ping")
                    await writer.drain()
                    fake.inject(b"pong")
                    assert await asyncio.wait_for(reader.readexactly(4), 2.0) == b"pong"
                    assert await _w12_wait(lambda: bytes(fake.written) == b"ping")
                    assert proxy.last_error is None and proxy.is_running and errs == []
                    if where in ("read", "both"):
                        fake.fail_read = exc
                    if where in ("write", "both"):
                        fake.fail_write = exc
                        writer.write(b"lost")
                        await writer.drain()
                assert await _w12_read_eof(reader, 3.0) == b"", f"{where}: client session not closed"
                assert await _w12_wait(lambda: proxy.active_clients == 0 and proxy.last_error is not None), where
                assert proxy.last_error == f"ECU serial lost: {type(exc).__name__}: {exc}", proxy.last_error
                assert errs == [proxy.last_error], f"{where}: on_error called {len(errs)}x"
                assert proxy.is_running is False
                writer.close()
                # Nothing touches the port any more, later clients are refused, nothing is reopened.
                await asyncio.sleep(0.05)
                io0 = (fake.read_calls, fake.write_calls, fake.resets, bytes(fake.written))
                r2, w2 = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
                try:
                    w2.write(b"anybody there?")
                    await w2.drain()
                except (ConnectionError, OSError):
                    pass
                assert await _w12_read_eof(r2, 2.0) == b""
                w2.close()
                assert await _w12_wait(lambda: proxy.rejected_clients == 1)
                await asyncio.sleep(0.05)
                assert (fake.read_calls, fake.write_calls, fake.resets, bytes(fake.written)) == io0, f"{where}: port used after the fault"
                assert len(errs) == 1 and len(sp.calls) == 1, "fault reported twice / serial port reopened automatically"
            finally:
                t0 = _time.monotonic()
                await asyncio.wait_for(proxy.stop(), 8.0)
                assert _time.monotonic() - t0 <= 5.0
            assert fake.is_open is False and fake.io_after_close == 0

    async def not_a_fault() -> None:
        with _W12SerialPatch() as sp:
            errs = []
            proxy = SerialTCPProxy(port="fake://w12-ecu", tcp_port=0, on_error=errs.append)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                reader, writer = await _w12_connect(proxy)
                fake.fail_read_once = TimeoutError("timed out")     # a timeout is not a lost port
                fake.inject(b"still-here")
                assert await asyncio.wait_for(reader.readexactly(10), 2.0) == b"still-here"
                assert proxy.last_error is None and errs == [] and proxy.is_running and proxy.active_clients == 1
                await _w12_close(proxy, writer)
            finally:
                await proxy.stop()
        # a callback that blows up does not take the proxy down with it
        with _W12SerialPatch() as sp:
            def boom(_msg):
                raise RuntimeError("callback bug")

            proxy = SerialTCPProxy(port="fake://w12-ecu", tcp_port=0, on_error=boom)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                reader, writer = await _w12_connect(proxy)
                fake.fail_read = _serial.SerialException("gone")
                assert await _w12_read_eof(reader, 3.0) == b""
                assert await _w12_wait(lambda: proxy.active_clients == 0)
                assert proxy.last_error == "ECU serial lost: SerialException: gone"
                writer.close()
            finally:
                await asyncio.wait_for(proxy.stop(), 8.0)
            assert fake.is_open is False

    for where, exc in (
        ("read", _serial.SerialException("device reports readiness to read but returned no data")),
        ("read", OSError(5, "Input/output error")),
        ("write", _serial.SerialException("write failed: [Errno 6] Device not configured")),
        ("write", OSError(19, "No such device")),
        ("both", _serial.SerialException("device disconnected")),
        ("session_start", _serial.SerialException("could not flush")),
    ):
        asyncio.run(driver_case(where, exc))
    asyncio.run(not_a_fault())

    # --- web_app in Mode 1 ---
    def recv_all(sock, timeout=3.0) -> bytes:
        sock.settimeout(timeout)
        out = bytearray()
        while True:
            try:
                chunk = sock.recv(65536)
            except _socket.timeout:                         # NB: a subclass of OSError - must not pass for "closed"
                raise AssertionError(f"proxy did not close the connection within {timeout} s") from None
            except (ConnectionError, OSError):
                break
            if not chunk:
                break
            out.extend(chunk)
        return bytes(out)

    def recv_exact(sock, n, timeout=3.0) -> bytes:
        sock.settimeout(timeout)
        out = bytearray()
        while len(out) < n:                                 # the proxy forwards as bytes arrive: 1 + 4 is as good as 5
            chunk = sock.recv(n - len(out))
            if not chunk:
                break
            out.extend(chunk)
        return bytes(out)

    old_port = controller.tcp_proxy_port
    with _W12SerialPatch() as sp, TestClient(app) as tc:
        controller.tcp_proxy_port = 0
        try:
            assert tc.post("/api/mode", json={"mode": 1}).status_code == 200
            r = tc.post("/api/connect", json={"port": "fake://w12-web"})
            assert r.status_code == 200, r.text
            assert len(sp.fakes) == 1, "the web app did not open the port through the proxy module"
            fake = sp.fakes[0]
            st = tc.get("/api/status").json()
            assert st["connected"] is True and st["mode"] == 1 and st["auto_burn"] is False
            assert st["tcp_proxy"]["running"] is True and st["tcp_proxy"]["rejected_clients"] == 0 and st["tcp_proxy"]["last_error"] is None
            assert controller.client is None, "Mode 1 must not create a Co-Pilot protocol client"
            port = controller.proxy.tcp_port
            ts = _socket.create_connection(("127.0.0.1", port), timeout=2.0)
            assert _wait_until(lambda: tc.get("/api/status").json()["tcp_proxy"]["active_clients"] == 1)
            ts.sendall(b"hello")
            fake.inject(b"world")
            assert recv_exact(ts, 5) == b"world" and _wait_until(lambda: bytes(fake.written) == b"hello")
            intruder = _socket.create_connection(("127.0.0.1", port), timeout=2.0)
            assert recv_all(intruder, 2.0) == b""
            intruder.close()
            assert tc.get("/api/status").json()["tcp_proxy"]["rejected_clients"] == 1
            # USB cable pulled
            fake.fail_read = _serial.SerialException("device disconnected")
            assert _wait_until(lambda: controller.connected is False, timeout=3.0), "web app still 'connected' after the serial fault"
            st = tc.get("/api/status").json()
            assert st["connected"] is False and st["last_error"] == "ECU serial lost: SerialException: device disconnected", st["last_error"]
            assert st["tcp_proxy"]["last_error"] == st["last_error"] and st["tcp_proxy"]["running"] is False
            assert st["tcp_proxy"]["active_clients"] == 0 or _wait_until(lambda: tc.get("/api/status").json()["tcp_proxy"]["active_clients"] == 0)
            assert recv_all(ts, 2.0) == b""
            ts.close()
            _time.sleep(0.3)
            assert len(sp.calls) == 1 and bytes(fake.written) == b"hello", "port reopened / written by the Co-Pilot after the fault"
            t0 = _time.monotonic()
            assert tc.post("/api/disconnect").status_code == 200
            assert _time.monotonic() - t0 < 5.0 and fake.is_open is False and controller.proxy is None

            # X3: leaving Mode 1 with TunerStudio still connected does not hang (disconnect, mode switch, reconnect)
            for how in ("disconnect", "mode", "reconnect"):
                assert tc.post("/api/mode", json={"mode": 1}).status_code == 200
                assert tc.post("/api/connect", json={"port": "fake://w12-web"}).status_code == 200
                fk = sp.fakes[-1]
                ts = _socket.create_connection(("127.0.0.1", controller.proxy.tcp_port), timeout=2.0)
                assert _wait_until(lambda: controller.proxy.active_clients == 1)
                ts.sendall(b"abc")
                assert _wait_until(lambda: bytes(fk.written) == b"abc")
                t0 = _time.monotonic()
                if how == "disconnect":
                    assert tc.post("/api/disconnect").status_code == 200
                elif how == "mode":
                    assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
                else:
                    assert tc.post("/api/connect", json={"port": "fake://w12-web"}).status_code == 200
                took = _time.monotonic() - t0
                assert took < 5.0, f"{how} took {took:.2f} s with a TunerStudio client connected"
                assert fk.is_open is False and recv_all(ts, 2.0) == b"" and bytes(fk.written) == b"abc"
                ts.close()
                assert tc.post("/api/disconnect").status_code == 200
            assert all(f.is_open is False and f.io_after_close == 0 for f in sp.fakes)
        finally:
            tc.post("/api/disconnect")
            controller.tcp_proxy_port = old_port
            tc.post("/api/mode", json={"mode": 2})
    print("[PASS] W12-T5: serial fault (read / write / flush) ends the session, last_error + on_error exactly once, no reopen; "
          "web Mode 1 goes disconnected; disconnect / mode switch never hang with a client attached")


def test_w12_sniffer_resync_and_pairing() -> None:
    import random
    import struct as _st
    import time as _time

    from copilot.serial_tcp_proxy import MAX_SNIFF_BUF, _CRCSniffer
    from copilot.speeduino_protocol import decode_live_data

    assert MAX_SNIFF_BUF == 16384
    live134 = _w12_live_reply(134)
    live130 = _w12_live_reply(130)
    truth = decode_live_data(live134[1:], t_sec=0.0)
    assert truth.rpm > 0
    req_a = encode_crc_frame(b"A")

    def req_r(offset=0, length=134, sub=0x30) -> bytes:
        return encode_crc_frame(b"r\x00" + bytes([sub]) + _st.pack("<HH", offset, length))

    def req_p(length: int) -> bytes:
        return encode_crc_frame(b"p\x00\x02" + _st.pack("<HH", 0, length))

    def resp(payload: bytes) -> bytes:
        return encode_crc_frame(payload)

    def sniff():
        out = []
        return _CRCSniffer(on_sample=out.append), out

    def same(sample) -> bool:
        return (sample.rpm, sample.map_kpa, sample.tps, sample.afr, sample.clt, sample.free_ram_bytes) == (
            truth.rpm, truth.map_kpa, truth.tps, truth.afr, truth.clt, truth.free_ram_bytes)

    # legitimate liveData, whatever the fragmentation
    for request, reply in ((req_a, live134), (req_a, live130), (req_r(0, 134), live134), (req_r(0, 130), live130)):
        for step in (1, 3, 4096):
            sn, out = sniff()
            wire_q, wire_a = request, resp(reply)
            for i in range(0, len(wire_q), step):
                sn.feed_client_tx(wire_q[i:i + step])
            for i in range(0, len(wire_a), step):
                sn.feed_ecu_rx(wire_a[i:i + step])
            assert len(out) == 1, (len(reply), step)
            if len(reply) == 135:
                assert same(out[0])

    # X5: garbage, then a frame with a bad CRC that contains a valid frame; the valid one is not swallowed.
    # The noise bytes are >= 0x11 so that no two of them look like a frame header (length <= 4096) the parser would
    # have to wait for; that case is exercised right below.
    rnd = random.Random(12)

    def noise(n: int) -> bytes:
        return bytes(rnd.randrange(0x11, 256) for _ in range(n))

    for side in ("ecu", "client", "both"):
        sn, out = sniff()
        good_resp = resp(live134)
        good_req = req_a
        bad_wrapper_resp = _st.pack(">H", 20 + len(good_resp)) + noise(20) + good_resp + b"\xde\xad\xbe\xef"
        bad_wrapper_req = _st.pack(">H", 9 + len(good_req)) + noise(9) + good_req + b"\xde\xad\xbe\xef"
        sn.feed_client_tx((noise(37) + bad_wrapper_req) if side in ("client", "both") else good_req)
        sn.feed_ecu_rx((noise(53) + bad_wrapper_resp) if side in ("ecu", "both") else good_resp)
        assert len(out) == 1 and same(out[0]), f"{side}: valid frame inside a corrupted one was lost"
        sn.feed_client_tx(req_r())
        sn.feed_ecu_rx(resp(live134))
        assert len(out) == 2, f"{side}: sniffer did not stay in sync"
    # A bogus header announcing up to 4096 bytes delays the frames behind it, it does not lose them.
    for bogus in (b"\x0f\xff", b"\x10\x00", b"\x00\x09", b"\x07" + noise(1)):
        sn, out = sniff()
        for _ in range(31):
            sn.feed_client_tx(req_r())
        sn.feed_ecu_rx(bogus)
        for _ in range(31):                                 # 31 x 141 B = 4371 B > the 4102 B the bogus frame can claim
            sn.feed_ecu_rx(resp(live134))
        assert len(out) == 31 and all(same(x) for x in out), f"frames behind bogus header {bogus.hex()} lost: {len(out)}/31"

    # X6: nothing but a liveData reply of the right length to a liveData request is decoded
    def run(pairs) -> int:
        sn, out = sniff()
        for q, a in pairs:
            if q is not None:
                sn.feed_client_tx(q)
            if a is not None:
                sn.feed_ecu_rx(a)
        assert all(same(s) for s in out), "a sample that is not the liveData block was emitted"
        return len(out)

    big_ok = bytes([0x00]) + bytes(range(256)) * 2
    assert run([(None, resp(live134))]) == 0                                      # reply with no request pending
    assert run([(None, resp(live134)), (req_a, resp(live134))]) == 1
    for n in (131, 132, 135, 200, 201, 252, 257):                                 # page data after a request that got no reply
        for lost in (req_a, req_r(0, 134), req_r(0, 130)):
            # Not asserted (design limit of FIFO pairing without sequence numbers, spec 3.2 item 2): a page reply whose
            # length is EXACTLY that of the liveData block the unanswered request asked for cannot be told apart.
            same_length = (lost == req_a and n in (131, 135)) or (lost == req_r(0, 134) and n == 135) or (lost == req_r(0, 130) and n == 131)
            if same_length:
                continue
            got = run([(lost, None), (req_p(n - 1), resp(big_ok[:n]))])
            assert got == 0, f"{n}-byte page reply paired with an unanswered liveData request was decoded as telemetry"
    assert run([(req_a, None), (req_p(200), resp(big_ok[:201])), (req_r(), resp(live134)), (req_r(), resp(live134))]) == 1
    for q, a in (
        (req_r(4, 130), resp(live130)),                 # offset != 0
        (req_r(1, 133), resp(live134[:134])),
        (req_r(0, 100), resp(live134[:101])),           # partial block
        (req_r(0, 133), resp(live134[:134])),
        (req_r(0, 135), resp(live134 + b"\x00")),
        (req_r(0, 131), resp(live134[:132])),
        (req_r(0, 134), resp(live130)),                 # length asked != length answered
        (req_r(0, 130), resp(live134)),
        (req_r(0, 134, sub=0x31), resp(live134)),       # not the output-channels sub command
        (req_r(0, 134), resp(bytes([0x84]) + live134[1:])),   # error return code
        (req_r(0, 134), resp(bytes([0x84]))),
        (req_a, resp(live134[:132])),
        (req_a, resp(live134 + b"\x00\x00")),
        (req_a, resp(bytes([0x80]) + live134[1:])),
        (req_p(134), resp(live134)),                    # a page read that happens to be 135 bytes long
        (req_p(130), resp(live130)),
        (encode_crc_frame(b"p\x00\x30" + _st.pack("<HH", 0, 134)), resp(live134)),    # 7-byte commands that only look like it
        (encode_crc_frame(b"M\x00\x30" + _st.pack("<HH", 0, 134)), resp(live134)),
        (encode_crc_frame(b"d\x00\x30" + _st.pack("<HH", 0, 130)), resp(live130)),
        (encode_crc_frame(b"Q"), resp(live134)),
        (encode_crc_frame(b"AA"), resp(live134)),
        (encode_crc_frame(b"r\x00\x30\x00\x00"), resp(live134)),
    ):
        assert run([(q, a)]) == 0, (q[:12], len(a))
    # a consumer that raises never stops the sniffer (nor, in the proxy, the forwarding)
    calls = []

    def bad_consumer(sample):
        calls.append(sample)
        raise RuntimeError("consumer bug")

    sn = _CRCSniffer(on_sample=bad_consumer)
    for _ in range(3):
        sn.feed_client_tx(req_a)
        sn.feed_ecu_rx(resp(live134))
    assert len(calls) == 3
    sn = _CRCSniffer(on_sample=None)
    sn.feed_client_tx(req_a)
    sn.feed_ecu_rx(resp(live134))

    # buffers stay <= 16 KiB under 10 MB of garbage (5 MB each way; small chunks, big chunks, pathological patterns)
    sn, out = sniff()
    append_bounded = sn._append_bounded
    peak = [0]

    def watched_append(buf, data):                           # size of the buffer the parser is handed after each chunk
        append_bounded(buf, data)
        peak[0] = max(peak[0], len(buf))

    sn._append_bounded = watched_append
    t0 = _time.monotonic()
    fed = 0
    worst = 0
    patterns = (b"\x0f\xff", b"\x00\x01", b"\x10\x00", b"\x00", b"\xff")
    while fed < 10 * 1024 * 1024:
        k = rnd.random()
        if k < 0.88:
            chunk = rnd.randbytes(rnd.randint(1, 4096))
        elif k < 0.93:
            chunk = b"\x0f\xff" + rnd.randbytes(rnd.randint(12000, 16384))   # lands on top of a pending bogus frame
        elif k < 0.97:
            chunk = rnd.randbytes(rnd.randint(16385, 70000))
        else:
            chunk = rnd.choice(patterns) * rnd.randint(1, 600)
        (sn.feed_client_tx if (fed // 4096) % 2 == 0 else sn.feed_ecu_rx)(chunk)
        fed += len(chunk)
        worst = max(worst, len(sn._req_buf), len(sn._resp_buf), peak[0])
        assert worst <= MAX_SNIFF_BUF, f"sniffer buffer grew to {worst} B"
        assert len(sn._pending_cmds) <= 64
    garbage_s = _time.monotonic() - t0
    assert out == [], "garbage produced telemetry samples"
    # ... and it finds the frames again afterwards: each side may still hold one bogus "frame" of up to 4102 bytes, so
    # give both sides more than that (350 requests = 4550 B), then every further exchange must yield its sample.
    for _ in range(350):
        sn.feed_client_tx(req_r())
        sn.feed_ecu_rx(resp(live134))
    n_before = len(out)
    for _ in range(100):
        sn.feed_client_tx(req_r())
        sn.feed_ecu_rx(resp(live134))
    assert len(out) - n_before == 100, f"sniffer did not resynchronise after garbage ({len(out) - n_before} samples of 100)"
    assert all(same(s) for s in out[n_before:])
    print(f"[PASS] W12-T6: sniffer slides over bad CRC / garbage, decodes only length-matched liveData replies to liveData requests, "
          f"buffers <= {worst} B over 10 MB of garbage ({garbage_s:.1f} s)")


def test_w12_loopback_only_and_mode1_is_passive() -> None:
    import socket as _socket
    import time as _time

    # --- W12-T7: loopback only ---
    with _W12SerialPatch() as sp:
        for host in ("0.0.0.0", "", "::", "192.168.0.10", "10.0.0.1", "example.org", "127.0.0.2", " 127.0.0.1", None):
            _expect_raises(ValueError, SerialTCPProxy, port="fake://w12-ecu", tcp_port=0, host=host)
        for host in ("127.0.0.1", "localhost"):
            assert SerialTCPProxy(port="fake://w12-ecu", tcp_port=0, host=host).host == host
        proxy = SerialTCPProxy(port="fake://w12-ecu", tcp_port=0)
        proxy.host = "0.0.0.0"                                 # changed after construction: start() checks again ...
        _expect_raises(ValueError, asyncio.run, proxy.start())
        assert sp.calls == [], "... before the serial port is opened"

    # --- W12-T8: with Mode 1 connected the Co-Pilot cannot write or burn anything ---
    def hit_write_endpoints(tc):
        refused = [
            ("/api/ve/apply-ram", None),
            ("/api/ve/burn", {"confirm": True}),
            ("/api/tables/burn", {"confirm": True, "pages": [2, 3, 7, 15]}),
            ("/api/tables/burn", {"confirm": True}),
            ("/api/tables/edit-cell", {"table_id": "ve", "li": 3, "ri": 3, "value": 77}),
            ("/api/tables/edit-cell", {"table_id": "ign", "li": 3, "ri": 3, "value": 20}),
            ("/api/tables/edit-cell", {"table_id": "vvt", "li": 3, "ri": 3, "value": 40}),
            ("/api/tables/edit-cell", {"table_id": "page15", "field": "itb_baro_switch_pct", "value": 88}),
        ] + [("/api/tables/apply-ram", {"table_id": t}) for t in ("itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "ign", "vvt", "all_m52")]
        for path, body in refused:
            r = tc.post(path, json=body) if body is not None else tc.post(path)
            assert r.status_code in (400, 409), f"Mode 1: {path} {body} -> HTTP {r.status_code} {r.text[:100]}"
        # These do not write to the ECU in Mode 1 whatever they answer (local undo / a flag that only acts in Mode 2).
        others = {}
        for path, body in (("/api/ve/undo", None), ("/api/tables/undo", None),
                           ("/api/live-auto-apply", {"enabled": True, "tables": ["ve", "ign", "vvt", "all_m52"], "interval_sec": 1.5})):
            r = tc.post(path, json=body) if body is not None else tc.post(path)
            assert r.status_code < 500, (path, r.status_code)
            others[path] = r.status_code
        return others

    old_port = controller.tcp_proxy_port
    with TestClient(app) as tc:
        controller.tcp_proxy_port = 0
        try:
            assert tc.post("/api/mode", json={"mode": 1}).status_code == 200
            assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
            ecu = controller.proxy.sim_ecu
            st0 = tc.get("/api/status").json()
            assert controller.client is None and st0["mode"] == 1

            def image():
                return (bytes(ecu.page2_ram), bytes(ecu.page3_ram), bytes(ecu.page7_ram), bytes(ecu.page15_ram),
                        bytes(ecu.page2_eeprom), bytes(ecu.page3_eeprom), bytes(ecu.page7_eeprom), bytes(ecu.page15_eeprom))

            before = image()
            # a TunerStudio session reading liveData through the proxy, so that the Co-Pilot has samples to act on
            ts = _socket.create_connection(("127.0.0.1", controller.proxy.tcp_port), timeout=2.0)
            ts.settimeout(2.0)
            for _ in range(30):
                ts.sendall(encode_crc_frame(b"A"))
                got = bytearray()
                while len(got) < 141:
                    got.extend(ts.recv(141 - len(got)))
            assert _wait_until(lambda: controller.copilot.last_sample is not None), "the sniffer delivered no sample to the Co-Pilot"
            others = hit_write_endpoints(tc)
            _time.sleep(0.4)                                    # long enough for an (inert) auto-apply interval
            assert ecu.ram_write_count == 0 and ecu.burn_count == 0 and image() == before, "Mode 1 changed the ECU"
            st = tc.get("/api/status").json()
            assert st["auto_burn"] is False
            assert (st["burn_count"], st["ram_write_count"]) == (st0["burn_count"], st0["ram_write_count"]), "Mode 1 counted a write / burn"
            ts.close()
            assert tc.post("/api/disconnect").status_code == 200
        finally:
            tc.post("/api/disconnect")
            controller.tcp_proxy_port = old_port

    # Same on a (fake) serial port: every byte the port ever sees is a byte the TunerStudio client sent.
    with _W12SerialPatch() as sp, TestClient(app) as tc:
        controller.tcp_proxy_port = 0
        try:
            assert tc.post("/api/mode", json={"mode": 1}).status_code == 200
            assert tc.post("/api/connect", json={"port": "fake://w12-web"}).status_code == 200
            fake = sp.fakes[0]
            hit_write_endpoints(tc)
            _time.sleep(0.3)
            assert bytes(fake.written) == b"" and fake.write_calls == 0, "the Co-Pilot wrote to the ECU in Mode 1"
            assert fake.read_calls == 0 and fake.resets == 0, "the port is read / flushed without a TunerStudio client"
            ts = _socket.create_connection(("127.0.0.1", controller.proxy.tcp_port), timeout=2.0)
            assert _wait_until(lambda: controller.proxy.active_clients == 1)
            ts.sendall(b"\x00\x01Q")
            assert _wait_until(lambda: bytes(fake.written) == b"\x00\x01Q")
            hit_write_endpoints(tc)
            _time.sleep(0.3)
            assert bytes(fake.written) == b"\x00\x01Q", "bytes other than the TunerStudio stream reached the ECU"
            ts.close()
            assert tc.post("/api/disconnect").status_code == 200 and fake.is_open is False
        finally:
            tc.post("/api/disconnect")
            controller.tcp_proxy_port = old_port
            tc.post("/api/mode", json={"mode": 2})
    print(f"[PASS] W12-T7/T8: loopback bind only; Mode 1 write / burn endpoints -> 400/409 and the ECU never sees a Co-Pilot byte "
          f"(undo / auto-apply flag answer {sorted(set(others.values()))} without touching the ECU)")


def test_w12_r2_regression_fixes() -> None:
    """Regression assertions for the 3 W12 red-team fixes (board #156):
    1) Pre-session reset_input_buffer() runs off the asyncio event loop with a bounded lock/call timeout.
    2) _CRCSniffer shares a proxy-scoped monotonic t0 so t_sec and safety alerts survive TS reconnects.
    3) writer.drain() / writer.is_closing() failures in pump_serial_to_tcp abort the session (no client slot leak).
    """
    import socket as _socket
    import struct as _st
    import threading as _th
    import time as _time

    from copilot.serial_tcp_proxy import _CRCSniffer

    # --- 1) Pre-session RX flush must not freeze the event loop when _ser_lock or reset_input_buffer() hangs ---
    async def flush_lock_timeout_and_stop(call_stop_early: bool) -> None:
        with _W12SerialPatch() as sp:
            errs = []
            proxy = SerialTCPProxy(port="fake://w12-hang", tcp_port=0, on_error=errs.append)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                fake.hang_read = _th.Event()
                r1, w1 = await _w12_connect(proxy)
                assert await _w12_wait(lambda: fake.read_calls >= 1)
                w1.close()
                try:
                    await w1.wait_closed()
                except (ConnectionError, OSError):
                    pass
                # Session 1 times out waiting on its hung pump (1 s) and releases the slot while the thread still holds _ser_lock.
                assert await _w12_wait(lambda: proxy.active_clients == 0 and proxy._client_writer is None, timeout=3.0)
                assert fake.resets == 1

                r2, w2 = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
                assert await _w12_wait(lambda: proxy._client_writer is not None, timeout=1.0)
                assert proxy.active_clients == 0

                # The asyncio event loop must stay responsive while _flush_rx waits for _ser_lock.
                t0 = _time.monotonic()
                await asyncio.sleep(0.05)
                loop_dt = _time.monotonic() - t0
                assert loop_dt < 0.35, f"event loop froze for {loop_dt:.2f} s during pre-session RX flush"

                # A third client arriving during the pending flush is still rejected without touching the port.
                r3, w3 = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
                assert await _w12_read_eof(r3, 2.0) == b""
                w3.close()
                assert await _w12_wait(lambda: proxy.rejected_clients == 1)

                if call_stop_early:
                    t0 = _time.monotonic()
                    await asyncio.wait_for(proxy.stop(), 5.0)
                    took = _time.monotonic() - t0
                    assert took <= 2.5, f"stop() took {took:.2f} s while reconnect flush waited on hung read"
                    assert await _w12_read_eof(r2, 2.0) == b""
                else:
                    assert await _w12_read_eof(r2, 3.0) == b""
                    assert await _w12_wait(
                        lambda: proxy.active_clients == 0 and proxy._client_writer is None and proxy.last_error is not None,
                        timeout=2.0,
                    )
                    assert proxy.is_running is False
                    assert "TimeoutError" in proxy.last_error and "serial lock busy" in proxy.last_error and len(errs) == 1, (
                        proxy.last_error, errs
                    )
                    assert fake.resets == 1, "reset_input_buffer() ran without holding _ser_lock"
                    await asyncio.wait_for(proxy.stop(), 5.0)
                w2.close()
            finally:
                if fake.hang_read is not None:
                    fake.hang_read.set()
                await asyncio.wait_for(proxy.stop(), 5.0)
            assert fake.is_open is False and fake.io_after_close == 0

    async def flush_hang_and_closed() -> None:
        # 1c) reset_input_buffer() itself hangs -> event loop stays responsive and 1.5 s wait_for raises a serial fault.
        with _W12SerialPatch() as sp:
            errs = []
            proxy = SerialTCPProxy(port="fake://w12-hreset", tcp_port=0, on_error=errs.append)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                fake.hang_reset = _th.Event()
                r1, w1 = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
                assert await _w12_wait(lambda: proxy._client_writer is not None, timeout=1.0)
                t0 = _time.monotonic()
                await asyncio.sleep(0.05)
                assert _time.monotonic() - t0 < 0.35, "event loop froze while reset_input_buffer() hung"
                assert await _w12_read_eof(r1, 4.0) == b""
                assert await _w12_wait(lambda: proxy.last_error is not None and proxy.active_clients == 0, timeout=2.0)
                assert proxy.is_running is False and len(errs) == 1
                w1.close()
            finally:
                if fake.hang_reset is not None:
                    fake.hang_reset.set()
                await asyncio.wait_for(proxy.stop(), 5.0)
            assert fake.is_open is False and fake.io_after_close == 0

        # 1d) Port already closed before _flush_rx runs -> session exits cleanly without reporting a bogus fault.
        with _W12SerialPatch() as sp:
            errs = []
            proxy = SerialTCPProxy(port="fake://w12-closed", tcp_port=0, on_error=errs.append)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                fake.is_open = False
                r1, w1 = await asyncio.open_connection("127.0.0.1", proxy.tcp_port)
                assert await _w12_read_eof(r1, 2.0) == b""
                assert await _w12_wait(lambda: proxy.active_clients == 0 and proxy._client_writer is None)
                assert errs == [] and proxy.last_error is None
                w1.close()
            finally:
                await asyncio.wait_for(proxy.stop(), 5.0)
            assert fake.io_after_close == 0

    asyncio.run(flush_lock_timeout_and_stop(call_stop_early=False))
    asyncio.run(flush_lock_timeout_and_stop(call_stop_early=True))
    asyncio.run(flush_hang_and_closed())

    # --- 2) Proxy-scoped monotonic t0 across TS reconnects (safety alerts and cutoff suppression stay active) ---
    assert _CRCSniffer(on_sample=None, t0=0.0)._t0 == 0.0
    req_a = encode_crc_frame(b"A")
    req_r = encode_crc_frame(b"r\x00\x30" + _st.pack("<HH", 0, 134))

    def alert_live_frame(dfco: bool) -> bytes:
        buf = bytearray(SimulatedSpeeduinoECU()._build_live_bytes())[:134]
        buf[1] = (buf[1] | (1 << 4)) if dfco else (buf[1] & ~(1 << 4))
        _st.pack_into("<H", buf, 4, 60)          # map_kpa = 60
        buf[7] = 148                             # clt = 108 C (> max_clt_alert_c)
        buf[9] = 115                             # battery_v = 11.5 V (< min_battery_v)
        buf[10] = 147                            # afr = 14.7
        _st.pack_into("<H", buf, 14, 3000)       # rpm = 3000
        buf[21] = 147                            # afr_target = 14.7
        buf[25] = 40                             # tps = 20.0 %
        _st.pack_into("<H", buf, 28, 180)        # free_ram_bytes = 180 (< 250)
        buf[32] = 0x80                           # has_sync = True, no rev limits
        _st.pack_into("<H", buf, 76, 3500)       # pw1_ms = 3.5 ms
        buf[130] = 60                            # load = 60
        buf[131] = 80                            # charge_temp = 40 C
        return encode_crc_frame(bytes([0x00]) + bytes(buf))

    async def monotonic_t0_checks() -> None:
        # 2a) Real wall-clock t_sec across reconnects and stop/start on sim://
        seen = []
        proxy = SerialTCPProxy(port="sim://m52", tcp_port=0, on_sample=lambda s: seen.append(s.t_sec))
        await proxy.start()
        try:
            r, w = await _w12_connect(proxy)
            w.write(req_a)
            await w.drain()
            await asyncio.wait_for(r.readexactly(141), 2.0)
            await _w12_close(proxy, w)
            await asyncio.sleep(0.03)
            r, w = await _w12_connect(proxy)
            w.write(req_a)
            await w.drain()
            await asyncio.wait_for(r.readexactly(141), 2.0)
            await _w12_close(proxy, w)
        finally:
            await proxy.stop()
        await asyncio.sleep(0.02)
        await proxy.start()
        try:
            r, w = await _w12_connect(proxy)
            w.write(req_a)
            await w.drain()
            await asyncio.wait_for(r.readexactly(141), 2.0)
            await _w12_close(proxy, w)
        finally:
            await proxy.stop()
        assert len(seen) == 3 and seen[1] > seen[0] and seen[2] > seen[1], f"sim t_sec jumped backward: {seen}"

        # 2b) Serial path: monotonic wall-clock t_sec across reconnects
        seen.clear()
        with _W12SerialPatch() as sp:
            proxy = SerialTCPProxy(port="fake://w12-t0-wall", tcp_port=0, on_sample=lambda s: seen.append(s.t_sec))
            await proxy.start()
            fake = sp.fakes[0]
            try:
                live = encode_crc_frame(_w12_live_reply(134))
                for _ in range(2):
                    r, w = await _w12_connect(proxy)
                    w.write(req_r)
                    await w.drain()
                    assert await _w12_wait(lambda: len(fake.written) >= len(req_r))
                    fake.written.clear()
                    fake.inject(live)
                    await asyncio.wait_for(r.readexactly(141), 2.0)
                    await _w12_close(proxy, w)
                    await asyncio.sleep(0.03)
            finally:
                await proxy.stop()
        assert len(seen) == 2 and seen[1] > seen[0], f"serial t_sec jumped backward: {seen}"

        # 2c) End-to-end with M52TunerCoPilot: overheat / lowbatt / low_ram re-fire and cutoff suppression clears after reconnect
        cp = M52TunerCoPilot()
        with _W12SerialPatch() as sp:
            proxy = SerialTCPProxy(port="fake://w12-t0-alerts", tcp_port=0, on_sample=cp.process_sample)
            proxy._t0 -= 600.0
            await proxy.start()
            fake = sp.fakes[0]
            try:
                r, w = await _w12_connect(proxy)
                w.write(req_a)
                await w.drain()
                assert await _w12_wait(lambda: len(fake.written) == len(req_a))
                fake.inject(alert_live_frame(dfco=True))
                await asyncio.wait_for(r.readexactly(141), 2.0)
                await _w12_close(proxy, w)
                assert cp.last_sample is not None and cp.last_sample.t_sec >= 599.0
                for key in ("overheat", "lowbatt", "low_ram"):
                    assert cp.voice.alert_keys.count(key) == 1, (key, cp.voice.alert_keys)
                assert cp.in_cutoff_suppression is True

                # Advance elapsed session time past all alert cooldowns (15/20/30 s) and cutoff holdoff, then reconnect.
                proxy._t0 -= 35.0
                r, w = await _w12_connect(proxy)
                w.write(req_a)
                await w.drain()
                assert await _w12_wait(lambda: len(fake.written) == 2 * len(req_a))
                fake.inject(alert_live_frame(dfco=False))
                await asyncio.wait_for(r.readexactly(141), 2.0)
                await _w12_close(proxy, w)
                assert cp.last_sample.t_sec >= 634.0, f"t_sec reset on reconnect: {cp.last_sample.t_sec}"
                for key in ("overheat", "lowbatt", "low_ram"):
                    assert cp.voice.alert_keys.count(key) == 2, f"{key} stayed muted after reconnect: {cp.voice.alert_keys}"
                assert cp.in_cutoff_suppression is False, "cutoff suppression stayed locked after reconnect"
            finally:
                await proxy.stop()

    asyncio.run(monotonic_t0_checks())

    # 2d) web_app Mode 1: t_sec remains monotonic across two TCP client reconnects on one connection
    old_port = controller.tcp_proxy_port
    with TestClient(app) as tc:
        controller.tcp_proxy_port = 0
        try:
            assert tc.post("/api/mode", json={"mode": 1}).status_code == 200
            assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
            times = []
            for _ in range(2):
                ts = _socket.create_connection(("127.0.0.1", controller.proxy.tcp_port), timeout=2.0)
                ts.settimeout(2.0)
                ts.sendall(req_a)
                got = bytearray()
                while len(got) < 141:
                    got.extend(ts.recv(141 - len(got)))
                ts.close()
                assert _wait_until(lambda: controller.proxy.active_clients == 0 and controller.copilot.last_sample is not None)
                times.append(controller.copilot.last_sample.t_sec)
                _time.sleep(0.03)
            assert times[1] > times[0], f"web Mode 1 t_sec jumped backward: {times}"
        finally:
            tc.post("/api/disconnect")
            controller.tcp_proxy_port = old_port
            tc.post("/api/mode", json={"mode": 2})

    # --- 3) writer.drain() / writer.write() / writer.is_closing() failure in pump aborts the parked session ---
    async def pump_write_failure_releases_slot(mode: str) -> None:
        with _W12SerialPatch() as sp:
            errs = []
            proxy = SerialTCPProxy(port="fake://w12-drain", tcp_port=0, on_error=errs.append)
            await proxy.start()
            fake = sp.fakes[0]
            try:
                r1, w1 = await _w12_connect(proxy)
                srv_writer = proxy._client_writer
                client_task = proxy._client_task
                if mode == "drain_conn_err":
                    async def _bad_drain():
                        raise ConnectionResetError("simulated half-open RST")
                    srv_writer.drain = _bad_drain
                elif mode == "drain_os_err":
                    async def _bad_drain():
                        raise OSError(5, "Input/output error")   # non-ConnectionError OSError (errno 32 instantiates BrokenPipeError)
                    srv_writer.drain = _bad_drain
                elif mode == "write_os_err":
                    def _bad_write(_data):
                        raise OSError(5, "Input/output error")
                    srv_writer.write = _bad_write
                else:  # is_closing
                    srv_writer.is_closing = lambda: True

                # Keep w1 open so _handle_client stays parked in reader.read(4096) unless _abort_session() cancels it.
                fake.inject(b"ECU-PING")
                assert await _w12_wait(
                    lambda: client_task.done()
                    and proxy.active_clients == 0
                    and proxy._client_writer is None
                    and proxy._client_task is None,
                    timeout=2.0,
                ), f"{mode}: client slot leaked with _handle_client parked in reader.read()"
                assert proxy.is_running is True and proxy.last_error is None and errs == [], (mode, proxy.last_error)
                await _w12_read_eof(r1, 2.0)
                w1.close()

                # A fresh TS client reconnects immediately and works without being rejected.
                r2, w2 = await _w12_connect(proxy)
                assert proxy.rejected_clients == 0 and proxy.active_clients == 1
                w2.write(b"TS2")
                await w2.drain()
                assert await _w12_wait(lambda: bytes(fake.written) == b"TS2")
                fake.inject(b"OK2")
                assert await asyncio.wait_for(r2.readexactly(3), 2.0) == b"OK2"
                await _w12_close(proxy, w2)
                orphans = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
                assert orphans == [], f"{mode}: orphan tasks {orphans}"
            finally:
                await asyncio.wait_for(proxy.stop(), 5.0)
            assert fake.is_open is False and fake.io_after_close == 0

    for mode in ("drain_conn_err", "drain_os_err", "write_os_err", "is_closing"):
        asyncio.run(pump_write_failure_releases_slot(mode))

    print("[PASS] W12-R2: off-loop bounded pre-session RX flush, monotonic proxy t0 (alerts + cutoff across reconnects), and pump write-failure slot release")


# =====================================================================================================
# Wave C1 (docs/specs/c1_copilot_backend_ai_missions.md) - Backend hardening, 7-Sector Missions & AI Brain
# All tests run in memory (SimulatedSpeeduinoECU / mock httpx.MockTransport / no physical serial port / no network).
# =====================================================================================================
def _c1_sample(**kw) -> TelemetrySample:
    defaults = dict(
        t_sec=0.0,
        rpm=3000.0,
        map_kpa=60.0,
        baro_kpa=92.0,
        tps=15.0,
        afr=14.7,
        afr_target=14.7,
        clt=86.0,
        iat=34.0,
        load=45.0,
        ve_current=60.0,
        pw_ms=3.5,
        dfco_active=False,
        soft_limit_active=False,
        hard_limit_active=False,
        ego_corr=100.0,
        accel_enrich=100.0,
        vvt_duty=0.0,
        battery_v=13.9,
        tps_dot=0.0,
        map_dot=0.0,
        rpm_dot=0.0,
        free_ram_bytes=760,
        tps_adc=200,
        reset_prevent_active=True,
        has_sync=True,
        advance_deg=22.0,
        ign_load=45.0,
        knock_count=0,
        knock_active=False,
        knock_retard=0.0,
        m52_itb_load=45.0,
        m52_charge_temp=36.0,
        m52_xtau_corr_pct=0.0,
        m52_status_flags=0,
    )
    defaults.update(kw)
    return TelemetrySample(**defaults)


def _c1_feed_series(cp: M52TunerCoPilot, t_start: float, count: int, dt: float = 0.05, **kw) -> float:
    t = t_start
    for _ in range(count):
        cp.process_sample(_c1_sample(t_sec=t, **kw))
        t += dt
    return t


def test_c1_t1_alerts_clt_batt_freeram_reset_prevent() -> None:
    cp = M52TunerCoPilot(voice_enabled=False)
    t = 1.0

    # CLT two-tier thresholds: 99.9 (off), 100.0 (overheat), 102.9 (overheat), 103.0 / 108.0 (critical)
    cp.process_sample(_c1_sample(t_sec=t, clt=99.9))
    al = cp.snapshot_state()["alerts"]
    assert al["overheat"] is False and al["overheat_critical"] is False

    t += 1.0
    cp.process_sample(_c1_sample(t_sec=t, clt=100.0))
    al = cp.snapshot_state()["alerts"]
    assert al["overheat"] is True and al["overheat_critical"] is False
    assert "overheat" in cp.voice.alert_keys and "overheat_critical" not in cp.voice.alert_keys

    t += 1.0
    cp.process_sample(_c1_sample(t_sec=t, clt=102.9))
    al = cp.snapshot_state()["alerts"]
    assert al["overheat"] is True and al["overheat_critical"] is False

    for hot in (103.0, 108.0):
        t += 10.0
        cp.process_sample(_c1_sample(t_sec=t, clt=hot))
        al = cp.snapshot_state()["alerts"]
        assert al["overheat"] is True and al["overheat_critical"] is True, hot
    assert cp.voice.alert_keys.count("overheat_critical") == 2

    # freeRAM fail-closed: 0 and negative MUST trigger low_ram (C1-E1); floor 250 cannot be lowered
    for ram, expect in ((250, False), (249, True), (0, True), (-1, True)):
        t += 35.0
        cp.process_sample(_c1_sample(t_sec=t, free_ram_bytes=ram))
        assert cp.snapshot_state()["alerts"]["low_ram"] is expect, (ram, expect)
    assert cp.voice.alert_keys.count("low_ram") == 3
    cp.cfg.min_free_ram_bytes = 10
    t += 1.0
    cp.process_sample(_c1_sample(t_sec=t, free_ram_bytes=249))
    assert cp.snapshot_state()["alerts"]["low_ram"] is True
    assert cp.snapshot_state()["limits"]["min_free_ram_bytes"] == 250
    cp.cfg.min_free_ram_bytes = 400
    t += 1.0
    cp.process_sample(_c1_sample(t_sec=t, free_ram_bytes=399))
    assert cp.snapshot_state()["alerts"]["low_ram"] is True
    cp.cfg.min_free_ram_bytes = 250

    # Battery thresholds (low idle < 11.5 @ >= 450, low running < 12.2 @ > 1000, high > 15.2)
    for batt, rpm, exp_lo, exp_hi in (
        (11.4, 800.0, True, False),
        (11.5, 800.0, False, False),
        (11.4, 400.0, False, False),
        (12.1, 1001.0, True, False),
        (12.1, 1000.0, False, False),
        (15.2, 3000.0, False, False),
        (15.5, 3000.0, False, True),
    ):
        t += 25.0
        cp.process_sample(_c1_sample(t_sec=t, battery_v=batt, rpm=rpm))
        al = cp.snapshot_state()["alerts"]
        assert (al["low_batt"], al["high_batt"]) == (exp_lo, exp_hi), (batt, rpm, al)
    assert "lowbatt" in cp.voice.alert_keys and "highbatt" in cp.voice.alert_keys

    # reset_prevent_active warning (non-blocking, no audio alert)
    alerts_before = len(cp.voice.alert_keys)
    t += 1.0
    cp.process_sample(_c1_sample(t_sec=t, reset_prevent_active=False))
    snap = cp.snapshot_state()
    assert snap["alerts"]["reset_prevent_warning"] is True
    assert len(cp.voice.alert_keys) == alerts_before
    t += 1.0
    cp.process_sample(_c1_sample(t_sec=t, reset_prevent_active=True))
    assert cp.snapshot_state()["alerts"]["reset_prevent_warning"] is False
    assert snap["limits"]["critical_clt_alert_c"] == 103.0
    print("[PASS] C1-T1: CLT 100/103 C two-tier, freeRAM == 0/-1 fail-closed (floor 250), battery & reset_prevent alerts")


def test_c1_t2_lean_danger_suppression_and_parity() -> None:
    def fresh_loaded(rpm: float = 4000.0, clt: float = 86.0, load: float = 80.0, tps: float = 45.0):
        cp = M52TunerCoPilot(voice_enabled=False)
        t = _c1_feed_series(
            cp, 1.0, 12, dt=0.05, rpm=rpm, load=load, tps=tps, afr=12.8, afr_target=12.8, clt=clt, pw_ms=6.5, map_kpa=82.0
        )
        assert "lean_danger" not in cp.voice.alert_keys
        return cp, t

    # Positive control: genuine lean under load (> 65%, +1.5 AFR, aligned ev) -> parity with snapshot_state()
    cp, t = fresh_loaded()
    cp.process_sample(_c1_sample(t_sec=t, rpm=4000.0, load=80.0, tps=45.0, map_kpa=82.0, afr=14.3, afr_target=12.8, pw_ms=6.5))
    assert "lean_danger" in cp.voice.alert_keys
    assert cp.snapshot_state()["alerts"]["lean_danger"] is True
    # Extreme lean (19.0) below open-air rail 19.5 triggers; 19.6 (open-air rail) does not
    cp, t = fresh_loaded()
    cp.process_sample(_c1_sample(t_sec=t, rpm=4000.0, load=80.0, tps=45.0, map_kpa=82.0, afr=19.0, afr_target=12.8, pw_ms=6.5))
    assert cp.snapshot_state()["alerts"]["lean_danger"] is True
    cp, t = fresh_loaded()
    cp.process_sample(_c1_sample(t_sec=t, rpm=4000.0, load=80.0, tps=45.0, map_kpa=82.0, afr=19.6, afr_target=12.8, pw_ms=6.5))
    assert cp.snapshot_state()["alerts"]["lean_danger"] is False

    # Every suppression condition must yield 0 false lean alerts and snapshot parity
    cases = [
        ("dfco", dict(dfco_active=True)),
        ("pw_low", dict(pw_ms=0.10)),
        ("closed_tps", dict(tps=1.0, rpm=2000.0)),
        ("tps_dot", dict(tps_dot=-30.0)),
        ("map_dot", dict(map_dot=-90.0)),
        ("rpm_dot_low_tps", dict(rpm_dot=-450.0, tps=3.0)),
        ("soft_rev_flag", dict(soft_limit_active=True)),
        ("hard_rev_flag", dict(hard_limit_active=True)),
        ("soft_rev_rpm", dict(rpm=6650.0)),
        ("hard_rev_rpm", dict(rpm=6800.0)),
        ("no_sync", dict(has_sync=False)),
        ("cold_clt", dict(clt=50.0)),
    ]
    for name, override in cases:
        cp, t = fresh_loaded(rpm=override.get("rpm", 4000.0) if name == "closed_tps" else 4000.0,
                             clt=override.get("clt", 86.0))
        if name == "closed_tps":
            # Keep ev loaded (tps=45), only current sample has closed TPS
            cp, t = fresh_loaded(rpm=2000.0)
        kw = dict(rpm=2000.0 if name == "closed_tps" else 4000.0, load=80.0, tps=45.0, map_kpa=82.0, afr=15.0, afr_target=12.8, pw_ms=6.5)
        kw.update(override)
        cp.process_sample(_c1_sample(t_sec=t, **kw))
        assert "lean_danger" not in cp.voice.alert_keys, f"{name} fired false lean_danger"
        assert cp.snapshot_state()["alerts"]["lean_danger"] is False, f"{name} snapshot mismatch"

    # rpm_dot = -450 with tps = 20% (not lift) is NOT suppressed
    cp, t = fresh_loaded(tps=20.0)
    cp.process_sample(_c1_sample(t_sec=t, rpm=4000.0, load=80.0, tps=20.0, map_kpa=82.0, rpm_dot=-450.0, afr=15.0, afr_target=12.8, pw_ms=6.5))
    assert cp.snapshot_state()["alerts"]["lean_danger"] is True

    # Rev-cut hysteresis latch: 6650 latches, 6550 stays suppressed, < 6530 + holdoff releases
    cp, t = fresh_loaded(rpm=6600.0, load=85.0, tps=80.0)
    cp.process_sample(_c1_sample(t_sec=t, rpm=6650.0, load=85.0, tps=80.0, map_kpa=82.0, afr=12.6, afr_target=12.6, pw_ms=6.5))
    t += 0.1
    t = _c1_feed_series(cp, t, 20, dt=0.05, rpm=6550.0, load=85.0, tps=80.0, map_kpa=82.0, afr=15.5, afr_target=12.6, pw_ms=6.5)
    assert "lean_danger" not in cp.voice.alert_keys and cp.snapshot_state()["alerts"]["lean_danger"] is False
    # Drop below 6530 (6500) and pass holdoff (0.65 s)
    t = _c1_feed_series(cp, t, 18, dt=0.05, rpm=6500.0, load=85.0, tps=80.0, map_kpa=82.0, afr=12.6, afr_target=12.6, pw_ms=6.5)
    cp.process_sample(_c1_sample(t_sec=t, rpm=6500.0, load=85.0, tps=80.0, map_kpa=82.0, afr=15.5, afr_target=12.6, pw_ms=6.5))
    assert cp.snapshot_state()["alerts"]["lean_danger"] is True

    # Misaligned snapshot parity: ev is low load (30%), current s jumps to 80% lean -> NOT lean_danger (aligned ev!)
    cp, t = fresh_loaded(load=30.0)
    cp.process_sample(_c1_sample(t_sec=t, rpm=4000.0, load=80.0, tps=45.0, afr=15.5, afr_target=12.8, pw_ms=6.5))
    assert cp.snapshot_state()["alerts"]["lean_danger"] is False
    # ev is None -> lean_danger False
    cp0 = M52TunerCoPilot(voice_enabled=False)
    cp0.process_sample(_c1_sample(t_sec=0.0, rpm=4000.0, load=80.0, tps=45.0, afr=15.5, afr_target=12.8, pw_ms=6.5))
    assert cp0.snapshot_state()["alerts"]["lean_danger"] is False

    # Time regression after cutoff does NOT lock holdoff and VoiceCoach re-speaks
    cp = M52TunerCoPilot(voice_enabled=False)
    cp.process_sample(_c1_sample(t_sec=100.0, dfco_active=True, pw_ms=0.0, clt=105.0))
    assert cp.in_cutoff_suppression is True
    assert cp.voice.alert_keys.count("overheat_critical") == 1
    cp.process_sample(_c1_sample(t_sec=1.0, dfco_active=False, pw_ms=3.5, clt=105.0))
    assert cp.in_cutoff_suppression is False, "cutoff holdoff stayed locked after t_sec regression"
    assert cp.voice.alert_keys.count("overheat_critical") == 2, "VoiceCoach stayed muted after t_sec regression"
    print("[PASS] C1-T2: lean_danger suppression (DFCO/PW/TPS/dots/rev-hyst/sync/CLT/regression) & snapshot parity")


def test_c1_t3_ve_clamp_no_bypass_and_bounded_memory() -> None:
    cp = M52TunerCoPilot(voice_enabled=False)
    base = [[50] * 16 for _ in range(16)]
    cp.load_ve_table(base)
    assert cp.base_ve_table[0][0] == 50 and cp.current_ve_table[0][0] == 50

    # C1-E3: edit_ve_cell(0,0,150) + undo_ve() MUST restore base_ve_table[0][0] to 50 (no +176% bypass!)
    cp.edit_ve_cell(0, 0, 150)
    assert cp.current_ve_table[0][0] == 150 and cp.base_ve_table[0][0] == 150
    cp.undo_ve()
    assert cp.current_ve_table[0][0] == 50
    assert cp.base_ve_table[0][0] == 50, f"base_ve_table not restored on undo: {cp.base_ve_table[0][0]}"
    assert cp.sample_cnt[0][0] == 0 and cp.weight_sum[0][0] == 0.0 and cp.ratio_wsum[0][0] == 0.0

    # Feed strong lean samples on cell (0,0) and confirm target stays within ±8% of 50 ([46..54])
    _c1_feed_series(
        cp, 1.0, 40, dt=0.05, rpm=cp.cfg.rpm_bins[0], load=cp.cfg.load_bins[0], tps=5.0,
        afr=16.5, afr_target=14.7, clt=86.0, pw_ms=3.0, ego_corr=110.0,
    )
    target, _, _ = cp.compute_target_ve_table()
    assert 46 <= target[0][0] <= 54, f"VE ±8% clamp bypassed after edit+undo: {target[0][0]}"

    # Out-of-range ego_corr does not accumulate VE
    cp2 = M52TunerCoPilot(voice_enabled=False)
    cp2.load_ve_table(base)
    _c1_feed_series(
        cp2, 1.0, 30, dt=0.05, rpm=2600.0, load=45.0, tps=15.0, afr=15.5, afr_target=14.7, ego_corr=200.0
    )
    assert sum(sum(r) for r in cp2.sample_cnt) == 0

    # 40 snapshots preserve "ECU Baseline" at index 0 with len <= 25 (both VE and multitable)
    cp.multitable.load_tables(ign_table=[[20] * 16 for _ in range(16)], vvt_table=[[0.0] * 8 for _ in range(8)])
    for i in range(40):
        cp.current_ve_table[1][1] = 50 + (i % 20)
        cp.push_snapshot(label=f"snap-{i}")
        cp.multitable.push_snapshot(label=f"mt-{i}")
    assert len(cp.ve_snapshots) == 25 and cp.ve_snapshots[0]["label"] == "ECU Baseline"
    assert cp.ve_snapshots[0]["base_table"][0][0] == 50
    assert len(cp.multitable.snapshots) == 25 and cp.multitable.snapshots[0]["label"] == "ECU Baseline"

    # VoiceCoach: 500 dynamic keys bounded to <= 256
    for i in range(500):
        cp.voice.speak(f"dyn_{i}", f"msg {i}", float(i), cooldown_sec=1.0, priority=True)
    assert len(cp.voice._last_spoken) == 256
    assert "dyn_0" not in cp.voice._last_spoken and "dyn_499" in cp.voice._last_spoken
    assert len(cp.voice.transcript) <= 200 and len(cp.voice.alert_keys) <= 200

    # apply_ve_to_local_state validates shape and cell bounds
    _expect_raises(ValueError, cp.apply_ve_to_local_state, [[50] * 15] * 16)
    bad_tbl = [[50] * 16 for _ in range(16)]
    for bad in (True, 0, 256, 50.5):
        bad_tbl[0][0] = bad  # type: ignore[assignment]
        _expect_raises(ValueError, cp.apply_ve_to_local_state, bad_tbl)
    print("[PASS] C1-T3: VE ±8% clamp preserved across edit+undo, ECU Baseline kept in snapshots, VoiceCoach <= 256 keys")


def test_c1_t4_nan_inf_div0_bool_fuzz() -> None:
    from copilot.m52_copilot_engine import find_bracket, interp1d
    from copilot.m52_multitable_optimizer import MultiTableOptimizer, _clamp_float, _clamp_int, _lin_slope_x_vs_y

    # _clamp_int / _clamp_float must NEVER turn NaN into hi
    for bad in (float("nan"), float("inf"), float("-inf"), True, False):
        _expect_raises(ValueError, _clamp_int, bad, 6, 42)
        _expect_raises(ValueError, _clamp_float, bad, 0.0, 100.0)
        _expect_raises(ValueError, find_bracket, bad, [0.0, 50.0, 100.0])
        _expect_raises(ValueError, interp1d, bad, [0.0, 100.0], [10.0, 20.0])
    _expect_raises(ValueError, find_bracket, 10.0, [])
    _expect_raises(ValueError, interp1d, 10.0, [], [])
    assert find_bracket(10.0, [10.0, 10.0, 20.0]) == (0, 0, 0.0)
    assert find_bracket(10.0, [5.0, 10.0, 10.0, 20.0])[2] == 1.0
    assert find_bracket(10.0, [5.0, 10.0, 10.0, 20.0]) == (0, 1, 1.0)
    # _lin_slope_x_vs_y filters NaN/Inf/bool and handles zero spread
    assert _lin_slope_x_vs_y([(float("nan"), 1.0), (float("inf"), 2.0), (True, 3.0)]) == (0.0, 0.0)  # type: ignore[list-item]
    assert _lin_slope_x_vs_y([(5.0, 1.0), (5.0, 2.0)]) == (0.0, 0.0)
    sl, sp = _lin_slope_x_vs_y([(float("nan"), 9.0), (1.0, 2.0), (3.0, 6.0)])
    assert abs(sl - 2.0) < 1e-9 and abs(sp - 2.0) < 1e-9
    # Huge finite floats that overflow (x - mx) ** 2 must return (0.0, 0.0), not raise OverflowError
    assert _lin_slope_x_vs_y([(0.0, 0.0), (1e200, 1.0)]) == (0.0, 0.0)

    # Inject NaN / ±Inf / bool into every numeric field of TelemetrySample -> dropped with zero side effects
    cp = M52TunerCoPilot(voice_enabled=False)
    cp.process_sample(_c1_sample(t_sec=1.0))
    hist0, prev0 = len(cp.history), cp.prev_sample
    num_fields = (
        "t_sec", "rpm", "map_kpa", "baro_kpa", "tps", "afr", "afr_target",
        "clt", "iat", "load", "ve_current", "pw_ms", "ego_corr",
        "accel_enrich", "vvt_duty", "battery_v", "tps_dot", "map_dot",
        "rpm_dot", "advance_deg", "ign_load", "knock_retard",
        "m52_itb_load", "m52_charge_temp", "m52_xtau_corr_pct",
        "free_ram_bytes", "tps_adc", "knock_count", "m52_status_flags",
    )
    dropped = 0
    for fld in num_fields:
        for bad in (float("nan"), float("inf"), float("-inf"), True):
            cp.process_sample(_c1_sample(**{fld: bad}))  # type: ignore[arg-type]
            dropped += 1
            assert cp.dropped_invalid_samples == dropped, (fld, bad)
            assert cp.last_gate_ok is False
            assert len(cp.history) == hist0 and cp.prev_sample is prev0

    # MultiTableOptimizer.observe_sample directly rejects non-finite s or ev
    mt = MultiTableOptimizer()
    mt.observe_sample(_c1_sample(t_sec=float("nan")), None, True)
    mt.observe_sample(_c1_sample(t_sec=1.0), _c1_sample(afr_target=float("nan")), True)
    assert sum(sum(r) for r in mt.ign_visits) == 0

    # _propose_ego_delay ignores regressive timestamps (t1 < t0)
    mt = MultiTableOptimizer()
    for i in range(40):
        mt.ego_err_hist[2].append((100.0 - i * 0.1, 1.0 if i % 2 == 0 else -1.0))
    _, ego_card = mt._propose_ego_delay()
    assert ego_card["changed_count"] == 0, f"regressive timestamps triggered EGO delay change: {ego_card}"

    # _pending_trans TTL on clock regression / jump
    mt._pending_trans.append({"type": "tipin", "t_eval": 50.0, "target": 14.7, "clt": 85.0, "rpm": 3000.0})
    mt.observe_sample(_c1_sample(t_sec=1.0), _c1_sample(t_sec=0.9), False)
    assert len(mt._pending_trans) == 0

    # Edit / load methods reject NaN / Inf / bool
    for bad in (float("nan"), float("inf"), float("-inf"), True):
        _expect_raises(ValueError, cp.edit_ve_cell, 0, 0, bad)
        _expect_raises(ValueError, mt.edit_ign_cell, 0, 0, bad)
        _expect_raises(ValueError, mt.edit_vvt_cell, 0, 0, bad)
    _expect_raises(ValueError, cp.edit_ve_cell, True, 0, 50)
    _expect_raises(ValueError, mt.edit_ign_cell, True, 0, 20)
    _expect_raises(ValueError, mt.edit_vvt_cell, True, 0, 10)
    bad_16 = [[50] * 16 for _ in range(16)]
    bad_16[3][3] = float("nan")  # type: ignore[assignment]
    _expect_raises(ValueError, cp.load_ve_table, bad_16)
    _expect_raises(ValueError, mt.load_tables, ign_table=bad_16)
    _expect_raises(ValueError, mt.load_tables, ign_table=[[20] * 15] * 16)
    _expect_raises(ValueError, mt.load_tables, vvt_table=[[0.0] * 7] * 8)

    # M52Page15Config.apply_field_edit & to_bytes length checks
    cfg = M52Page15Config()
    for bad in (float("nan"), float("inf"), True):
        _expect_raises(ValueError, cfg.apply_field_edit, "itb_baro_switch_pct", bad)
        _expect_raises(ValueError, cfg.apply_field_edit, "ego_delay_ms", bad, 0)
    _expect_raises(ValueError, cfg.apply_field_edit, "flag_bit", "maybe", 0)
    _expect_raises(ValueError, cfg.apply_field_edit, "flag_bit", 2, 0)
    _expect_raises(ValueError, cfg.apply_field_edit, "flag_bit", True, True)
    _expect_raises(ValueError, cfg.apply_field_edit, "flag_bit", True, 8)
    for tok, exp in ((True, True), (False, False), (1, True), (0, False), ("yes", True), ("off", False)):
        assert cfg.apply_field_edit("flag_bit", tok, 0)[1] is exp
    cfg_bad = M52Page15Config()
    cfg_bad.itb_rpm_bins = [800, 1500]
    _expect_raises(ValueError, cfg_bad.to_bytes)

    # HTTP /api/tables/edit-cell & /api/live-auto-apply reject NaN/Inf/bool with 400
    with TestClient(app) as tc:
        tc.post("/api/mode", json={"mode": 2})
        tc.post("/api/disconnect")
        for body in (
            '{"table_id":"ve","li":0,"ri":0,"value":NaN}',
            '{"table_id":"ve","li":0,"ri":0,"value":Infinity}',
            '{"table_id":"ve","li":0,"ri":0,"value":"-inf"}',
            '{"table_id":"ve","li":0,"ri":0,"value":true}',
            '{"table_id":"ign","li":0,"ri":0,"value":"NaN"}',
            '{"table_id":"vvt","li":0,"ri":0,"value":"inf"}',
            '{"table_id":"page15","field":"itb_baro_switch_pct","value":true}',
        ):
            r = tc.post("/api/tables/edit-cell", content=body, headers={"content-type": "application/json"})
            assert r.status_code == 400, (body, r.status_code)
        for bad_iv in ("NaN", "inf", True):
            r = tc.post("/api/live-auto-apply", json={"enabled": False, "interval_sec": bad_iv})
            assert r.status_code == 400, (bad_iv, r.status_code)
    print(f"[PASS] C1-T4: NaN/Inf/div0/bool rejected across {dropped} sample mutations, helpers, Page 15 & HTTP routes")


def test_c1_t5_ignition_page3_invariants() -> None:
    import random

    from copilot.m52_multitable_optimizer import MultiTableOptimizer

    mt = MultiTableOptimizer()
    tbl = [[20] * 16 for _ in range(16)]
    mt.load_tables(ign_table=tbl)
    # Simultaneous knock on center (8,8) and all 4 orthogonal neighbors -> raw -6 deg, must clamp to -4 deg (16)
    for li, ri in ((8, 8), (7, 8), (9, 8), (8, 7), (8, 9)):
        mt.ign_knock_hits[li][ri] = 1
    prop, _ = mt._propose_ign()
    assert prop[8][8] == 16, f"knock retard exceeded -4 deg: {prop[8][8]}"

    # Illegal loaded values: 34 deg at border li=15 (>= 85% load), 2 deg (< 6), 50 deg (> 42)
    mt2 = MultiTableOptimizer()
    tbl2 = [[20] * 16 for _ in range(16)]
    wot_rows = [i for i, lb in enumerate(mt2.ign_load_bins) if lb >= 85.0]
    assert 15 in wot_rows
    tbl2[15][0] = 34
    tbl2[wot_rows[0]][7] = 31
    tbl2[0][0] = 2
    tbl2[2][5] = 50
    mt2.load_tables(ign_table=tbl2)
    prop2, _ = mt2._propose_ign()
    assert prop2[15][0] == 28 and prop2[wot_rows[0]][7] == 28
    assert prop2[0][0] == 6 and prop2[2][5] == 42

    # Fuzz 30 random valid tables + random knock/visits -> global [6, max_ceil] and step [-4, +1]
    rnd = random.Random(0xC105)
    for _ in range(30):
        mtf = MultiTableOptimizer()
        cur = [
            [rnd.randint(6, 28 if mtf.ign_load_bins[li] >= 85.0 else 42) for _ in range(16)]
            for li in range(16)
        ]
        mtf.load_tables(ign_table=cur)
        for li in range(16):
            for ri in range(16):
                mtf.ign_knock_hits[li][ri] = rnd.choice((0, 0, 0, 1, 2))
                mtf.ign_visits[li][ri] = rnd.choice((0, 20))
        pr, _ = mtf._propose_ign()
        for li in range(16):
            ceil_v = 28 if mtf.ign_load_bins[li] >= 85.0 else 42
            for ri in range(16):
                assert 6 <= pr[li][ri] <= ceil_v, (li, ri, pr[li][ri], ceil_v)
                assert cur[li][ri] - 4 <= pr[li][ri] <= cur[li][ri] + 1, (li, ri, cur[li][ri], pr[li][ri])
    print("[PASS] C1-T5: ignition Page 3 knock clamp [-4,+1], WOT <= 28 deg @ >= 85% (incl. border li=15), [6..42] fuzz")


def test_c1_t6_page15_guard_clear_obs_vanos() -> None:
    from copilot.m52_multitable_optimizer import MultiTableOptimizer

    assert M52Page15Config().is_erased_or_uninitialized() is False
    # C1-M4a: all 8 flags enabled + rev_soft_fine_rpm == 90 (legal max) is NOT erased
    assert M52Page15Config(m52_adv_flags=0xFF, rev_soft_fine_rpm=90).is_erased_or_uninitialized() is False
    assert M52Page15Config(m52_adv_flags=0xFF, rev_soft_fine_rpm=100).is_erased_or_uninitialized() is True
    assert M52Page15Config.from_bytes(b"\x00" * 94).is_erased_or_uninitialized() is True
    assert M52Page15Config.from_bytes(b"\xff" * 94).is_erased_or_uninitialized() is True

    # C1-M4b: zeroed / 0xFF curves with non-zero/non-FF flags MUST still be detected
    c_zero = M52Page15Config(m52_adv_flags=0x05)
    c_zero.itb_rpm_bins = [0] * 6
    c_zero.ct_rpm_bins = [0] * 6
    c_zero.xtau_rpm_bins = [0] * 4
    c_zero.ego_delay_rpm_bins = [0] * 6
    assert c_zero.is_erased_or_uninitialized() is True

    c_ff = M52Page15Config(m52_adv_flags=0x05)
    c_ff.itb_rpm_bins = [25500] * 6
    c_ff.ct_rpm_bins = [25500] * 6
    c_ff.ego_delay_rpm_bins = [25500] * 6
    assert c_ff.is_erased_or_uninitialized() is True

    c_ff2 = M52Page15Config(m52_adv_flags=0x05, itb_baro_switch_pct=255, rev_soft_fine_rpm=2550, rev_hard_hyst_rpm=2550)
    assert c_ff2.is_erased_or_uninitialized() is True

    # clear_observations("all"), invalid table_id, undo() clears observations
    mt = MultiTableOptimizer()
    mt.itb_hits[0].append(10.0)
    mt.nl_tps_obs[0].append(5.0)
    mt.ct_low_obs[0].append(0.5)
    mt.xtau_clt_tipin[0].append(0.5)
    mt.ego_err_hist[0].append((1.0, 0.2))
    mt.ign_knock_hits[2][2] = 3
    mt.ign_visits[2][2] = 10
    mt._last_knock_count = 7
    mt.vvt_idle_on_hits[0][0] = 5
    mt.vvt_hi_on_hits[0][7] = 4
    _expect_raises(ValueError, mt.clear_observations, "invalido")
    mt.clear_observations("all")
    assert all(len(q) == 0 for q in mt.itb_hits) and all(len(q) == 0 for q in mt.nl_tps_obs)
    assert all(len(q) == 0 for q in mt.ct_low_obs) and all(len(q) == 0 for q in mt.xtau_clt_tipin)
    assert all(len(q) == 0 for q in mt.ego_err_hist)
    assert mt.ign_knock_hits[2][2] == 0 and mt.ign_visits[2][2] == 0 and mt._last_knock_count is None
    assert mt.vvt_idle_on_hits[0][0] == 0 and mt.vvt_hi_on_hits[0][7] == 0

    mt.push_snapshot("s1")
    mt.ign_knock_hits[1][1] = 2
    mt.undo()
    assert mt.ign_knock_hits[1][1] == 0

    # Manual edit clears only the edited cell's hits
    mt.ign_knock_hits[4][4] = 5
    mt.ign_visits[4][4] = 20
    mt.ign_knock_hits[4][5] = 3
    mt.edit_ign_cell(4, 4, 18)
    assert mt.ign_knock_hits[4][4] == 0 and mt.ign_visits[4][4] == 0 and mt.ign_knock_hits[4][5] == 3
    mt.vvt_idle_on_hits[0][1] = 6
    mt.vvt_hi_on_hits[0][1] = 4
    mt.edit_vvt_cell(0, 1, 0.0)
    assert mt.vvt_idle_on_hits[0][1] == 0 and mt.vvt_hi_on_hits[0][1] == 0

    # VANOS KOEO (RPM=0) does not record idle hit; idle @ 800 RPM and high @ 5000 RPM do
    mt.observe_sample(_c1_sample(t_sec=1.0, rpm=0.0, tps=0.0, vvt_duty=80.0), None, False)
    assert sum(sum(r) for r in mt.vvt_idle_on_hits) == 0
    mt.observe_sample(_c1_sample(t_sec=1.1, rpm=800.0, tps=0.5, vvt_duty=80.0), None, False)
    assert sum(sum(r) for r in mt.vvt_idle_on_hits) == 1
    mt.observe_sample(_c1_sample(t_sec=1.2, rpm=5000.0, tps=70.0, vvt_duty=80.0), None, False)
    assert sum(sum(r) for r in mt.vvt_hi_on_hits) == 1
    print("[PASS] C1-T6: Page 15 0x00/0xFF guard (incl. 0xFF+90 RPM), clear_observations, undo/edit clear & VANOS KOEO")


def test_c1_t7_strict_confirm_and_nonfinite_ram() -> None:
    import threading
    import time as _time

    with TestClient(app) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        cli = controller.client
        ecu = cli.sim_ecu
        assert _wait_until(lambda: controller._last_sample_mono is not None and cli.och_m52_ok)
        real_read = cli.read_live_data
        gate = threading.Event()
        entered = threading.Event()

        def blocked(t_sec):
            entered.set()
            gate.wait(timeout=10.0)
            return real_read(t_sec)

        cli.read_live_data = blocked
        assert entered.wait(timeout=3.0)
        try:
            controller._last_sample_mono = _time.monotonic()
            controller.copilot.last_sample = _c1_sample(t_sec=1.0, free_ram_bytes=760)
            b0 = ecu.burn_count

            # C1-W1: strict boolean confirm (no Pydantic coercion of 1/"true"/"yes"/"on"/"1"/[True])
            for bad in (1, "true", "True", "yes", "on", "1", [True], False, 0, "false"):
                r1 = tc.post("/api/ve/burn", json={"confirm": bad})
                r2 = tc.post("/api/tables/burn", json={"confirm": bad, "pages": [2]})
                assert r1.status_code == 400 and r2.status_code == 400, (bad, r1.status_code, r2.status_code)
            assert tc.post("/api/ve/burn", json={}).status_code == 400
            assert tc.post("/api/tables/burn", json={"pages": [2]}).status_code == 400
            assert tc.post("/api/ve/burn", json={"confirm": None}).status_code == 422
            assert tc.post("/api/tables/burn", json={"confirm": None, "pages": [2]}).status_code == 422
            assert tc.post("/api/tables/burn", json={"confirm": True, "pages": [True]}).status_code == 422
            assert tc.post("/api/tables/burn", json={"confirm": True, "pages": ["2"]}).status_code == 422

            # Stage pending VE changes for Auto-Apply checks
            _c1_feed_series(controller.copilot, 10.0, 40, dt=0.05, rpm=2600.0, load=45.0, afr=15.2, afr_target=12.8, ego_corr=105.0)
            assert len(controller.copilot.compute_target_ve_table()[1]) > 0
            assert tc.post("/api/live-auto-apply", json={"enabled": True, "tables": ["ve"], "interval_sec": 1.5}).status_code == 200
            w0 = ecu.ram_write_count

            # C1-W2: non-finite / bool / None free_ram_bytes -> 409 on Burn, 0 writes on Auto-Apply
            for bad_ram in (float("nan"), float("inf"), float("-inf"), True, None):
                controller._last_sample_mono = _time.monotonic()
                controller.copilot.last_sample = _c1_sample(t_sec=20.0, free_ram_bytes=bad_ram)  # type: ignore[arg-type]
                assert tc.post("/api/ve/burn", json={"confirm": True}).status_code == 409, bad_ram
                assert tc.post("/api/tables/burn", json={"confirm": True, "pages": [3]}).status_code == 409, bad_ram
                assert tc.portal.call(controller._run_live_auto_apply_tick, True) == 0, bad_ram
            assert ecu.burn_count == b0 and ecu.ram_write_count == w0

            # CLT >= 103.0 C pauses Auto-Apply
            for hot_clt in (103.0, 103.5):
                controller._last_sample_mono = _time.monotonic()
                controller.copilot.last_sample = _c1_sample(t_sec=21.0, free_ram_bytes=760, clt=hot_clt)
                assert tc.portal.call(controller._run_live_auto_apply_tick, True) == 0, hot_clt
            assert ecu.ram_write_count == w0

            # Positive control: cool CLT + 250 B freeRAM + strict True confirm
            controller._last_sample_mono = _time.monotonic()
            controller.copilot.last_sample = _c1_sample(t_sec=22.0, free_ram_bytes=250, clt=99.0)
            assert tc.post("/api/ve/burn", json={"confirm": True}).status_code == 200
            assert ecu.burn_count == b0 + 1
            assert tc.portal.call(controller._run_live_auto_apply_tick, True) >= 1
            assert ecu.ram_write_count > w0
        finally:
            controller.live_auto_apply = False
            cli.read_live_data = real_read
            gate.set()
            tc.post("/api/disconnect")

        # CSV upload limit (> 20 MiB -> 413) and filename sanitization
        r_big = tc.post("/api/csv/upload", files={"file": ("big.csv", b"x" * (20 * 1024 * 1024 + 1))})
        assert r_big.status_code == 413, r_big.status_code
        res_dot = controller.analyze_csv_bytes("..", b"Time,RPM,TPS\n0.0,850,0.5\n")
        assert res_dot["filename"] == "log.csv"
    print("[PASS] C1-T7: strict bool confirm (400/422), non-finite freeRAM (409), CLT >= 103 pauses Auto-Apply, CSV cap 413")


def test_c1_t8_page15_http_409_gates() -> None:
    import threading
    import time as _time

    with TestClient(app) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        cli = controller.client
        ecu = cli.sim_ecu
        assert _wait_until(lambda: controller._last_sample_mono is not None and cli.och_m52_ok)
        real_read = cli.read_live_data
        gate = threading.Event()
        entered = threading.Event()

        def blocked(t_sec):
            entered.set()
            gate.wait(timeout=10.0)
            return real_read(t_sec)

        cli.read_live_data = blocked
        assert entered.wait(timeout=3.0)
        try:
            mt = controller.copilot.multitable
            valid_cfg = M52Page15Config.from_bytes(mt.page15_cfg.to_bytes())
            valid_sig = controller.ecu_signature

            def assert_all_409(label: str) -> None:
                controller._last_sample_mono = _time.monotonic()
                controller.copilot.last_sample = _c1_sample(t_sec=5.0, free_ram_bytes=760)
                w0, b0 = ecu.ram_write_count, ecu.burn_count
                for path, body in (
                    ("/api/tables/apply-ram", {"table_id": "itb_switch"}),
                    ("/api/tables/apply-ram", {"table_id": "all_m52"}),
                    ("/api/tables/edit-cell", {"table_id": "page15", "field": "itb_baro_switch_pct", "value": 85}),
                    ("/api/tables/burn", {"confirm": True, "pages": [15]}),
                ):
                    r = tc.post(path, json=body)
                    assert r.status_code == 409, f"{label} {path}: {r.status_code} {r.text[:120]}"
                assert (ecu.ram_write_count, ecu.burn_count) == (w0, b0), f"{label}: ECU touched!"

            # A) Incompatible signature (even if cached page15_writable is True)
            mt.page15_writable = True
            mt.page15_cfg = M52Page15Config.from_bytes(valid_cfg.to_bytes())
            controller.ecu_signature = "Speeduino 2025.01.6"
            assert_all_409("sig 2025.01.6")

            # B) Erased Page 15 (0x00 and 0xFF) even on 2025.01.7 with page15_writable=True
            controller.ecu_signature = valid_sig
            mt.page15_cfg = M52Page15Config.from_bytes(b"\x00" * 94)
            assert_all_409("erased 0x00")
            mt.page15_cfg = M52Page15Config.from_bytes(b"\xff" * 94)
            assert_all_409("erased 0xFF")

            # C) Driver BurnRefused (och_m52_ok=False) mapped to HTTP 409 (not 500)
            mt.page15_cfg = M52Page15Config.from_bytes(valid_cfg.to_bytes())
            cli.och_m52_ok = False
            assert_all_409("driver BurnRefused (och_m52_ok=False)")

            # Auto-Apply also skips all_m52 when och_m52_ok=False
            p15_alt = M52Page15Config.from_bytes(valid_cfg.to_bytes())
            p15_alt.apply_field_edit("itb_baro_switch_pct", 87)
            orig_build = mt.build_patched_page15
            mt.build_patched_page15 = lambda _tid: p15_alt
            try:
                assert tc.post("/api/live-auto-apply", json={"enabled": True, "tables": ["all_m52"], "interval_sec": 1.5}).status_code == 200
                w0 = ecu.ram_write_count
                controller._last_sample_mono = _time.monotonic()
                assert tc.portal.call(controller._run_live_auto_apply_tick, True) == 0
                assert ecu.ram_write_count == w0
            finally:
                mt.build_patched_page15 = orig_build
                cli.och_m52_ok = True
        finally:
            controller.live_auto_apply = False
            cli.read_live_data = real_read
            gate.set()
            tc.post("/api/disconnect")
    print("[PASS] C1-T8: Page 15 HTTP 409 gates (non-2025.01.7, erased 0x00/0xFF, driver BurnRefused, Auto-Apply)")


def test_c1_t9_atomic_rollback_concurrency_no_autoconnect() -> None:
    import copy
    import threading
    import time as _time

    import serial as _serial

    import copilot.serial_tcp_proxy as stp
    import copilot.speeduino_protocol as sp
    from copilot.speeduino_protocol import SpeeduinoDisconnected, WriteVerifyError

    # --- A) Zero auto-connect serial on startup and read-only routes ---
    opens = []
    orig_sp, orig_stp, orig_ser = sp.open_safe_serial, stp.open_safe_serial, _serial.Serial.open
    sp.open_safe_serial = lambda *a, **kw: opens.append(("sp", a)) or (_ for _ in ()).throw(AssertionError("serial opened"))
    stp.open_safe_serial = lambda *a, **kw: opens.append(("stp", a)) or (_ for _ in ()).throw(AssertionError("serial opened"))
    _serial.Serial.open = lambda self, *a, **kw: opens.append(("serial", self.port)) or (_ for _ in ()).throw(AssertionError("serial opened"))
    try:
        with TestClient(app) as tc:
            assert tc.get("/api/status").status_code == 200
            assert tc.get("/api/ports").status_code == 200
            assert tc.get("/api/missions/state").status_code == 200
            assert tc.get("/api/ai-tuner/config").status_code == 200
            assert tc.get("/api/ai-tuner/history").status_code == 200
            assert tc.post("/api/ai-tuner/advise", json={"question": "status"}).status_code == 200
            assert tc.post("/api/csv/upload", files={"file": ("a.csv", b"Time,RPM\n0,850\n")}).status_code == 200
            with tc.websocket_connect("/ws/telemetry") as ws:
                msg = ws.receive_json()
                assert msg["auto_burn"] is False
        assert opens == [], f"serial port opened without /api/connect: {opens}"
    finally:
        sp.open_safe_serial, stp.open_safe_serial, _serial.Serial.open = orig_sp, orig_stp, orig_ser

    # --- B) Atomic rollback on 3rd page failure in undo_all_tables() ---
    with TestClient(app, raise_server_exceptions=False) as tc:
        assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        cli = controller.client
        ecu = cli.sim_ecu
        assert _wait_until(lambda: controller._last_sample_mono is not None and cli.och_m52_ok)
        real_read = cli.read_live_data
        gate = threading.Event()
        entered = threading.Event()
        cli.read_live_data = lambda t_sec: (entered.set(), gate.wait(10.0), real_read(t_sec))[2]
        assert entered.wait(timeout=3.0)
        try:
            mt = controller.copilot.multitable
            # Ensure a clean single snapshot covering all 4 tables, then mutate VE, Ign, VVT in ECU + local
            assert tc.post("/api/tables/edit-cell", json={"table_id": "ve", "li": 1, "ri": 1, "value": controller.copilot.current_ve_table[1][1] + 5}).status_code == 200
            snap_ign_val = mt.ign_table[2][2]
            assert tc.post("/api/tables/edit-cell", json={"table_id": "ign", "li": 2, "ri": 2, "value": snap_ign_val + 1}).status_code == 200
            # Keep mt.snapshots[-1] pointing to the pre-ign snapshot so undo_all_tables() truly rewrites BOTH page 2 and page 3
            pre_ign_snap = copy.deepcopy(mt.snapshots[-1])
            assert tc.post("/api/tables/edit-cell", json={"table_id": "vvt", "li": 2, "ri": 2, "value": 45.0}).status_code == 200
            mt.snapshots[-1] = pre_ign_snap
            # Snapshot pre-undo ECU RAM & local state
            ecu_pre = (bytes(ecu.page2_ram), bytes(ecu.page3_ram), bytes(ecu.page7_ram), bytes(ecu.page15_ram))
            local_pre = (
                [r[:] for r in controller.copilot.current_ve_table],
                [r[:] for r in mt.ign_table],
                [r[:] for r in mt.vvt_table],
                mt.page15_cfg.to_bytes(),
                len(controller.copilot.ve_snapshots),
                len(mt.snapshots),
                controller.ram_write_count,
                sorted(controller.dirty_pages),
            )
            # Fail the 3rd op (vvt) with WriteVerifyError; track write order to prove VE & Ign were written then rolled back
            orig_ve, orig_ign, orig_vvt = cli.write_ve_table_ram, cli.write_ign_table_ram, cli.write_vvt_table_ram
            write_log = []

            def wrap_ve(tbl):
                write_log.append(("ve", tbl[1][1]))
                return orig_ve(tbl)

            def wrap_ign(tbl):
                write_log.append(("ign", tbl[2][2]))
                return orig_ign(tbl)

            def fail_vvt(_tbl):
                write_log.append(("vvt", "fail"))
                raise WriteVerifyError("page 7 offset 80: simulated verify mismatch")

            cli.write_ve_table_ram, cli.write_ign_table_ram, cli.write_vvt_table_ram = wrap_ve, wrap_ign, fail_vvt
            r = tc.post("/api/tables/undo")
            assert r.status_code == 500
            cli.write_ve_table_ram, cli.write_ign_table_ram, cli.write_vvt_table_ram = orig_ve, orig_ign, orig_vvt
            assert [k for k, _ in write_log] == ["ve", "ign", "vvt", "ign", "ve"], f"unexpected undo/rollback order: {write_log}"
            # Pages 2 and 3 (already written during undo) MUST be rolled back to pre-undo values
            ecu_post = (bytes(ecu.page2_ram), bytes(ecu.page3_ram), bytes(ecu.page7_ram), bytes(ecu.page15_ram))
            assert ecu_post == ecu_pre, "ECU RAM was not rolled back after 3rd-page failure in undo_all_tables()"
            local_post = (
                [r[:] for r in controller.copilot.current_ve_table],
                [r[:] for r in mt.ign_table],
                [r[:] for r in mt.vvt_table],
                mt.page15_cfg.to_bytes(),
                len(controller.copilot.ve_snapshots),
                len(mt.snapshots),
                controller.ram_write_count,
                sorted(controller.dirty_pages),
            )
            assert local_post == local_pre, "local state / counters / snapshots mutated after failed undo_all_tables()"

            # Healthy undo succeeds now
            assert tc.post("/api/tables/undo").status_code == 200
            assert bytes(ecu.page7_ram) != ecu_pre[2]

            # SpeeduinoDisconnected on write marks controller disconnected cleanly
            cli.write_ve_table_ram = lambda _tbl: (_ for _ in ()).throw(SpeeduinoDisconnected("unplugged"))
            assert tc.post("/api/tables/edit-cell", json={"table_id": "ve", "li": 0, "ri": 0, "value": 44}).status_code == 500
            assert controller.connected is False and controller.live_auto_apply is False and controller.last_error == "ECU desconectada"
        finally:
            gate.set()
            tc.post("/api/disconnect")

        # --- C) Concurrency: disconnect + reconnect while old poll read is blocked (_session_id prevents sample leak) ---
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        old_cli = controller.client
        assert _wait_until(lambda: controller._last_sample_mono is not None)
        old_entered = threading.Event()
        old_release = threading.Event()
        sentinel = _c1_sample(t_sec=999.0, rpm=7777.0, clt=109.0, free_ram_bytes=123)

        def slow_old_read(_t_sec):
            old_entered.set()
            old_release.wait(timeout=10.0)
            return sentinel

        old_cli.read_live_data = slow_old_read
        assert old_entered.wait(timeout=3.0)
        t0 = _time.monotonic()
        assert tc.post("/api/disconnect").status_code == 200
        assert _time.monotonic() - t0 < 4.0
        assert controller.connected is False and controller._last_sample_mono is None

        # Reconnect new session B
        assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
        assert _wait_until(lambda: controller.copilot.last_sample is not None)
        # Release stale poll from session A
        old_release.set()
        _time.sleep(0.15)
        st = tc.get("/api/status").json()
        assert st["connected"] is True
        assert st["latest"]["rpm"] != 7777.0 and st["latest"]["clt"] != 109.0, "stale poll sample leaked across reconnect!"
        # Stale proxy callbacks with an old session_id must also be ignored
        stale_sid = controller._session_id - 1
        controller._on_proxy_sample(sentinel, session_id=stale_sid)
        controller._on_proxy_error("stale error", session_id=stale_sid)
        st2 = tc.get("/api/status").json()
        assert st2["connected"] is True and st2["last_error"] != "stale error" and st2["latest"]["rpm"] != 7777.0

        # Concurrent get_status() readers under state mutations
        errors = []

        def reader_worker():
            try:
                for _ in range(30):
                    controller.get_status()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=reader_worker) for _ in range(4)]
        for th in threads:
            th.start()
        for i in range(30):
            with controller._state_lock:
                controller.copilot.process_sample(_c1_sample(t_sec=50.0 + i * 0.05))
            controller.record_change("TEST", "VE", 2, f"{i}", i, i + 1, "+1")
        for th in threads:
            th.join(timeout=5.0)
        assert errors == [], f"concurrent get_status() failed: {errors}"
        tc.post("/api/disconnect")
    print("[PASS] C1-T9: atomic rollback in undo_all_tables(), _session_id isolation, concurrent get_status, zero auto-connect")


def test_c1_t10_seven_sectors_progression_and_gamification() -> None:
    cp = M52TunerCoPilot(voice_enabled=False)
    cp.load_ve_table([[60] * 16 for _ in range(16)])
    cp.multitable.load_tables(
        ign_table=[[20] * 16 for _ in range(16)],
        vvt_table=[[0.0] * 8 for _ in range(8)],
        page15_writable=True,
    )
    cp.set_ecu_meta("Speeduino 2025.01.7", True)
    m = cp.missions
    assert m.current_sector == 0
    t = 0.0
    dt = 0.1
    seen_combos = set()

    def step(n: int, **kw):
        nonlocal t
        for _ in range(n):
            cp.process_sample(_c1_sample(t_sec=t, **kw))
            assert 0.0 <= m.sync_score <= 100.0 and 0.0 <= m.sync_score_ema <= 100.0
            assert m.precision_points >= 0
            seen_combos.add(m.combo_multiplier)
            t += dt

    # Sector 0: KOEO with failing sensor (|MAP-Baro| > 6) must NOT advance hold
    step(20, rpm=0.0, map_kpa=70.0, baro_kpa=92.0, tps=0.5, tps_adc=235, clt=35.0, iat=30.0, battery_v=12.4, load=0.0, pw_ms=0.0)
    assert m.current_sector == 0 and m.hold_progress_sec[0] == 0.0
    # Healthy KOEO (incl. TPS sweep at RPM=0) for 5.2 s -> Sector 1
    step(55, rpm=0.0, map_kpa=91.5, baro_kpa=92.0, tps=1.0, tps_adc=235, clt=35.0, iat=30.0, battery_v=12.4, load=90.0, pw_ms=0.0)
    assert m.current_sector == 1 and 0 in m.completed_sectors, m.snapshot_state(cp)["criteria"]

    # Sector 1: cold WUE buckets do not accumulate hold; warm >= 75 C holds 8.0 s -> Sector 2
    for cold_clt in (35.0, 50.0, 62.0, 72.0):
        step(5, rpm=1000.0, tps=0.5, load=30.0, map_kpa=38.0, clt=cold_clt, battery_v=13.8, afr=14.4, afr_target=14.7)
    s1_crit = m.snapshot_state(cp)["criteria"]
    assert m.current_sector == 1 and m.hold_progress_sec[1] == 0.0
    assert all(s1_crit["wue_afr_err_by_clt"][b] is not None for b in ("<40", "40-55", "55-70", "70-75"))
    step(85, rpm=1000.0, tps=0.5, load=30.0, map_kpa=38.0, clt=85.0, battery_v=13.8, afr=14.7, afr_target=14.7)
    assert m.current_sector == 2 and 1 in m.completed_sectors, m.snapshot_state(cp)["criteria"]

    # Verify warm-start Sector 1 requires only 5.0 s on a fresh manager
    cp_warm = M52TunerCoPilot(voice_enabled=False)
    cp_warm.missions.select_sector(1)
    _c1_feed_series(cp_warm, 0.0, 55, dt=0.1, rpm=1000.0, tps=0.5, load=30.0, clt=85.0, battery_v=13.8)
    assert cp_warm.missions.current_sector == 2

    # Sector 2: idle stability (15 s; 200 samples flush Sector 1 RPM=1000 from recent_rpm maxlen=200) -> Sector 3
    snap2 = m.snapshot_state(cp)
    assert snap2["target_zone"]["target_cell"] is not None
    step(200, rpm=850.0, tps=0.5, load=22.0, map_kpa=34.0, clt=86.0, afr=14.7, afr_target=14.7, pw_ms=2.4)
    assert m.current_sector == 3 and 2 in m.completed_sectors, m.snapshot_state(cp)["criteria"]

    # Sector 3: VE + ITB switchpoint (>= 6 cells, >= 2 ITB buckets, >= 30 s) -> Sector 4
    s3_cells = [(30.0, 1800.0), (40.0, 2200.0), (50.0, 2600.0), (56.0, 3000.0), (62.0, 3500.0), (68.0, 4000.0)]
    for load_v, rpm_v in s3_cells:
        step(55, rpm=rpm_v, tps=18.0, load=load_v, map_kpa=83.0, baro_kpa=92.0, clt=86.0, afr=14.7, afr_target=14.7)
    assert m.current_sector == 4 and 3 in m.completed_sectors, m.snapshot_state(cp)["criteria"]

    # Sector 4: EGO PID (>= 4 cells with >= 20 samples, |mean(ego-100)| <= 2.5%, >= 25 s) -> Sector 5
    # Verify high ego delta blocks completion on a separate instance
    cp_ego = M52TunerCoPilot(voice_enabled=False)
    cp_ego.missions.select_sector(4)
    te = 0.0
    for load_v, rpm_v in ((35.0, 1800.0), (45.0, 2600.0), (56.0, 3500.0), (62.0, 4000.0)):
        te = _c1_feed_series(cp_ego, te, 70, dt=0.1, rpm=rpm_v, tps=15.0, load=load_v, afr=14.7, afr_target=14.7, ego_corr=106.0)
    assert cp_ego.missions.current_sector == 4, "Sector 4 advanced despite |mean(ego-100)| > 2.5%"

    s4_cells = [(35.0, 1800.0), (45.0, 2600.0), (56.0, 3500.0), (62.0, 4000.0)]
    for load_v, rpm_v in s4_cells:
        step(70, rpm=rpm_v, tps=15.0, load=load_v, map_kpa=58.0, clt=86.0, afr=14.7, afr_target=14.7, ego_corr=101.0)
    assert m.current_sector == 5 and 4 in m.completed_sectors, m.snapshot_state(cp)["criteria"]

    # Sector 5: X-Tau (>= 3 tip-in, >= 3 tip-out, small error) + >= 1 DFCO verified -> Sector 6
    step(10, rpm=3000.0, tps=15.0, load=45.0, afr=14.7, afr_target=14.7)
    for _ in range(4):
        step(2, rpm=3000.0, tps=35.0, load=60.0, afr=14.7, afr_target=14.7, tps_dot=120.0)
        step(4, rpm=3000.0, tps=35.0, load=60.0, afr=14.8, afr_target=14.7, tps_dot=0.0)
        step(2, rpm=3000.0, tps=15.0, load=45.0, afr=14.7, afr_target=14.7, tps_dot=-120.0)
        step(4, rpm=3000.0, tps=15.0, load=45.0, afr=14.6, afr_target=14.7, tps_dot=0.0)
    step(5, rpm=3200.0, tps=0.5, load=25.0, afr=18.5, afr_target=14.7, pw_ms=0.0, dfco_active=True)
    step(3, rpm=3000.0, tps=15.0, load=45.0, afr=14.7, afr_target=14.7, pw_ms=3.5, dfco_active=False)
    assert m.current_sector == 6 and 5 in m.completed_sectors, m.snapshot_state(cp)["criteria"]

    # Sector 6: Ign/VANOS/WOT (>= 4 cells, >= 20 s, clean knock/WOT/VVT/lean/CLT) -> Sector 7
    s6_cells = [(75.0, 3000.0), (82.0, 4000.0), (88.0, 5000.0), (94.0, 6000.0)]
    for load_v, rpm_v in s6_cells:
        step(55, rpm=rpm_v, tps=80.0, load=load_v, map_kpa=88.0, clt=88.0, afr=12.6, afr_target=12.6, pw_ms=8.5, vvt_duty=0.0)
    assert m.current_sector == 7 and m.completed_sectors == set(range(8)), m.snapshot_state(cp)["criteria"]

    final = m.snapshot_state(cp)
    assert final["final_checklist"]["all_sectors_complete"] is True
    assert final["final_checklist"]["auto_burn"] is False
    assert {"label", "target_rpm", "rpm_min", "rpm_max", "target_tps", "tps_min", "tps_max", "target_load",
            "load_min", "load_max", "target_gear", "hold_seconds", "hold_progress_sec", "target_cell"} <= set(final["target_zone"])
    assert {"load_idx", "rpm_idx", "load_bin", "rpm_bin", "in_target_zone"} == set(final["active_cell"])
    assert seen_combos == {1.0, 1.5, 2.0, 2.5, 3.0}, f"missing combo multipliers: {seen_combos}"
    assert m.precision_points > 1000

    # Critical alert clamps sync_score to 0.0 and breaks streak immediately
    cp_c = M52TunerCoPilot(voice_enabled=False)
    cp_c.missions.select_sector(2)
    tc_ = _c1_feed_series(cp_c, 0.0, 40, dt=0.1, rpm=850.0, tps=0.5, load=22.0)
    assert cp_c.missions.streak_sec >= 3.0 and cp_c.missions.combo_multiplier >= 1.5
    # Out-of-zone tolerance: 1.0 s keeps streak, > 1.5 s resets
    tc_ = _c1_feed_series(cp_c, tc_, 10, dt=0.1, rpm=4000.0, tps=50.0, load=80.0)
    assert cp_c.missions.streak_sec >= 3.0
    tc_ = _c1_feed_series(cp_c, tc_, 10, dt=0.1, rpm=4000.0, tps=50.0, load=80.0)
    assert cp_c.missions.streak_sec == 0.0 and cp_c.missions.combo_multiplier == 1.0
    # Rebuild streak then hit critical CLT
    tc_ = _c1_feed_series(cp_c, tc_, 40, dt=0.1, rpm=850.0, tps=0.5, load=22.0)
    cp_c.process_sample(_c1_sample(t_sec=tc_, rpm=850.0, tps=0.5, load=22.0, clt=105.0))
    assert cp_c.missions.sync_score == 0.0 and cp_c.missions.streak_sec == 0.0 and cp_c.missions.combo_multiplier == 1.0
    print("[PASS] C1-T10: full 7-sector progression (0 -> 7), TargetZone/active_cell, sync_score, combos 1x..3x & safety clamp")


def test_c1_t11_persistence_and_all_root_causes() -> None:
    cp = M52TunerCoPilot(voice_enabled=False)
    cp.load_ve_table([[60] * 16 for _ in range(16)])
    cp.missions.select_sector(2)
    t = 0.0
    # Tracking -> insisting (>= 6 s) -> debug_active (>= 10 s), blocked from advancing
    t = _c1_feed_series(cp, t, 30, dt=0.1, rpm=850.0, tps=0.5, load=22.0, afr=16.0, afr_target=14.7)
    assert cp.missions.persistence_status == "tracking"
    t = _c1_feed_series(cp, t, 40, dt=0.1, rpm=850.0, tps=0.5, load=22.0, afr=16.0, afr_target=14.7)
    assert cp.missions.persistence_status == "insisting" and cp.missions.stuck_cell is not None
    t = _c1_feed_series(cp, t, 45, dt=0.1, rpm=850.0, tps=0.5, load=22.0, afr=16.0, afr_target=14.7)
    assert cp.missions.persistence_status == "debug_active" and cp.missions.current_sector == 2
    assert len(cp.missions.debug_history) >= 1
    # apply_cycles >= 2 enters debug_active early (after >= 1 s stuck)
    cp.missions.reset_sector(2)
    cp.missions.notify_ram_apply("ve")
    cp.missions.notify_ram_apply("ve")
    _c1_feed_series(cp, t, 15, dt=0.1, rpm=850.0, tps=0.5, load=22.0, afr=16.0, afr_target=14.7)
    assert cp.missions.persistence_status == "debug_active"

    # Trigger and verify every single root cause code + severity ordering
    def codes_of(inst: M52TunerCoPilot, s: TelemetrySample, ev: TelemetrySample | None = None):
        return {c["code"]: c["severity"] for c in inst.missions.diagnose_root_causes(s, ev, inst)}

    # 1) clt_overheat (high / critical), 2) low_ecu_ram, 3) voltage_drop, 4) ego_pid_saturated
    c = codes_of(cp, _c1_sample(clt=101.0, free_ram_bytes=0, battery_v=11.3, rpm=800.0, ego_corr=109.5))
    assert c["clt_overheat"] == "high" and c["low_ecu_ram"] == "critical"
    assert c["voltage_drop"] == "high" and c["ego_pid_saturated"] == "high"
    raw_causes = cp.missions.diagnose_root_causes(_c1_sample(clt=105.0, free_ram_bytes=180, ego_corr=109.5, iat=50.0, afr=15.5, afr_target=14.7), None, cp)
    rank = {"critical": 0, "high": 1, "medium": 2, "info": 3}
    assert [rank[x["severity"]] for x in raw_causes] == sorted(rank[x["severity"]] for x in raw_causes)
    assert any(x["code"] == "clt_overheat" and x["severity"] == "critical" for x in raw_causes)

    # 5) lean_under_load
    cp_l = M52TunerCoPilot(voice_enabled=False)
    tl = _c1_feed_series(cp_l, 0.0, 12, dt=0.05, rpm=4000.0, load=80.0, tps=50.0, afr=12.6, afr_target=12.6, pw_ms=7.0)
    cp_l.process_sample(_c1_sample(t_sec=tl, rpm=4000.0, load=80.0, tps=50.0, afr=14.5, afr_target=12.6, pw_ms=7.0))
    assert "lean_under_load" in {x["code"] for x in cp_l.snapshot_state()["missions"]["root_causes"]}

    # 6) ve_steep_gradient (diff >= 12 in sector 3; >= 8 in sector 2)
    cp_g = M52TunerCoPilot(voice_enabled=False)
    cp_g.load_ve_table([[60] * 16 for _ in range(16)])
    cp_g.active_cell = (5, 5)
    cp_g.current_ve_table[5][6] = 69
    cp_g.missions.select_sector(3)
    assert "ve_steep_gradient" not in codes_of(cp_g, _c1_sample())
    cp_g.missions.select_sector(2)
    assert "ve_steep_gradient" in codes_of(cp_g, _c1_sample())
    cp_g.missions.select_sector(3)
    cp_g.current_ve_table[5][6] = 73
    assert "ve_steep_gradient" in codes_of(cp_g, _c1_sample())

    # 7) ego_pid_hunting
    cp_h = M52TunerCoPilot(voice_enabled=False)
    for i in range(20):
        cp_h.missions.recent_ego.append((i * 0.2, 100.0 + (6.0 if i % 2 == 0 else -6.0), 0.5 if i % 2 == 0 else -0.5))
    assert "ego_pid_hunting" in codes_of(cp_h, _c1_sample())

    # 8) ego_pid_sluggish (Sector 4, |AFR-target| >= 0.5 for >= 3 s with |ego-100| < 1%)
    cp_s = M52TunerCoPilot(voice_enabled=False)
    cp_s.missions.select_sector(4)
    _c1_feed_series(cp_s, 0.0, 35, dt=0.1, rpm=2600.0, tps=15.0, load=45.0, afr=15.5, afr_target=14.7, ego_corr=100.0)
    assert "ego_pid_sluggish" in {x["code"] for x in cp_s.snapshot_state()["missions"]["root_causes"]}

    # 9) heat_soak_charge_temp, 10) itb_switchpoint_step
    c_hi = codes_of(cp, _c1_sample(iat=48.0, map_kpa=83.0, baro_kpa=92.0, afr=15.3, afr_target=14.7))
    assert "heat_soak_charge_temp" in c_hi and "itb_switchpoint_step" in c_hi

    # 11) xtau_transient_error
    cp_x = M52TunerCoPilot(voice_enabled=False)
    cp_x.tipin_errors.extend([0.8, 0.9, 0.7])
    assert "xtau_transient_error" in codes_of(cp_x, _c1_sample())

    # 12) vanos_misplaced (idle & high RPM)
    assert "vanos_misplaced" in codes_of(cp, _c1_sample(rpm=850.0, vvt_duty=60.0))
    assert "vanos_misplaced" in codes_of(cp, _c1_sample(rpm=5200.0, vvt_duty=60.0))

    # 13) ve_clamp_ceiling
    cp_v = M52TunerCoPilot(voice_enabled=False)
    cp_v.load_ve_table([[50] * 16 for _ in range(16)])
    cp_v.active_cell = (2, 2)
    cp_v.sample_cnt[2][2] = 20
    cp_v.weight_sum[2][2] = 20.0
    cp_v.ratio_wsum[2][2] = 20.0 * 1.15
    assert "ve_clamp_ceiling" in codes_of(cp_v, _c1_sample())
    print("[PASS] C1-T11: persistence loop (tracking -> insisting -> debug_active) & all 13 root-cause diagnosers")


def test_c1_t12_ai_offline_and_web_routes() -> None:
    import threading
    import time as _time

    import copilot.m52_ai_tuner_brain as brain

    orig_client = brain.httpx.Client
    brain.httpx.Client = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("network call in offline mode"))
    try:
        with TestClient(app) as tc:
            assert tc.post("/api/ai-tuner/config", json={"provider": "offline"}).status_code == 200
            assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
            assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
            cli = controller.client
            ecu = cli.sim_ecu
            assert _wait_until(lambda: controller._last_sample_mono is not None and cli.och_m52_ok)
            real_read = cli.read_live_data
            gate = threading.Event()
            entered = threading.Event()
            cli.read_live_data = lambda t_sec: (entered.set(), gate.wait(10.0), real_read(t_sec))[2]
            assert entered.wait(timeout=3.0)
            try:
                # Mission routes
                assert tc.get("/api/missions/state").status_code == 200
                assert tc.post("/api/missions/reset-all").status_code == 200
                # ack-koeo: failing sensor -> 409, False -> 400, 1 -> 422, healthy -> 200
                controller.copilot.process_sample(_c1_sample(t_sec=1.0, rpm=0.0, map_kpa=50.0, baro_kpa=92.0))
                assert tc.post("/api/missions/ack-koeo", json={"confirm_sensors": True}).status_code == 409
                assert tc.post("/api/missions/ack-koeo", json={"confirm_sensors": False}).status_code == 400
                assert tc.post("/api/missions/ack-koeo", json={"confirm_sensors": 1}).status_code == 422
                controller.copilot.process_sample(_c1_sample(t_sec=2.0, rpm=0.0, map_kpa=92.0, baro_kpa=92.0, battery_v=12.5, tps_adc=235))
                r_ack = tc.post("/api/missions/ack-koeo", json={"confirm_sensors": True})
                assert r_ack.status_code == 200 and r_ack.json()["missions"]["current_sector"] == 1
                assert tc.post("/api/missions/select-sector", json={"sector_id": 4}).status_code == 200
                assert tc.post("/api/missions/select-sector", json={"sector_id": 7}).status_code == 400
                assert tc.post("/api/missions/select-sector", json={"sector_id": -1}).status_code == 400
                assert tc.post("/api/missions/select-sector", json={"sector_id": True}).status_code == 422
                assert tc.post("/api/missions/reset-sector", json={"sector_id": 4}).status_code == 200

                # Offline advise (0 ECU writes, burn_allowed=False) + keyword routing
                w0, b0 = ecu.ram_write_count, ecu.burn_count
                for q in (None, "posso fazer burn?", "ego hunting", "clt alta", "itb switch", "xtau", "ign knock", "vanos"):
                    r = tc.post("/api/ai-tuner/advise", json={"question": q})
                    assert r.status_code == 200, (q, r.text[:120])
                    adv = r.json()
                    assert adv["provider"] == "offline_expert" and adv["burn_allowed"] is False
                    assert adv["llm_fallback_used"] is False and adv["llm_error"] is None
                    assert all(a["type"] != "burn" for a in adv["proposed_actions"])
                assert (ecu.ram_write_count, ecu.burn_count) == (w0, b0)

                # Stage a pending VE change so offline engine proposes apply_table("ve")
                _c1_feed_series(controller.copilot, 10.0, 40, dt=0.05, rpm=2600.0, load=45.0, afr=15.3, afr_target=12.8)
                adv = tc.post("/api/ai-tuner/advise", json={"question": "apply"}).json()
                ve_acts = [a for a in adv["proposed_actions"] if a["type"] == "apply_table" and a["table_id"] == "ve"]
                assert len(ve_acts) == 1 and ve_acts[0]["safety_checked"] is True
                aid = ve_acts[0]["action_id"]

                # Strict confirm required on /api/ai-tuner/apply-action
                for bad in (1, "true", "yes", "on", "1", [True], False, 0, None):
                    assert tc.post("/api/ai-tuner/apply-action", json={"action_id": aid, "confirm": bad}).status_code == 400, bad
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": "no-such-id", "confirm": True}).status_code == 404

                # Refused when CLT >= 103 or freeRAM < 250 or stale sample
                controller._last_sample_mono = _time.monotonic()
                controller.copilot.last_sample = _c1_sample(t_sec=20.0, clt=103.5, free_ram_bytes=760)
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": aid, "confirm": True}).status_code == 409
                controller.copilot.last_sample = _c1_sample(t_sec=20.0, clt=85.0, free_ram_bytes=200)
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": aid, "confirm": True}).status_code == 409
                controller._last_sample_mono = _time.monotonic() - 3.0
                controller.copilot.last_sample = _c1_sample(t_sec=20.0, clt=85.0, free_ram_bytes=760)
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": aid, "confirm": True}).status_code == 409

                # Valid apply-action writes RAM, never burns
                controller._last_sample_mono = _time.monotonic()
                r_app = tc.post("/api/ai-tuner/apply-action", json={"action_id": aid, "confirm": True})
                assert r_app.status_code == 200, r_app.text
                assert ecu.ram_write_count > w0 and ecu.burn_count == b0

                # History capped at <= 20
                for i in range(25):
                    assert tc.post("/api/ai-tuner/advise", json={"question": f"q{i}"}).status_code == 200
                assert len(tc.get("/api/ai-tuner/history").json()["history"]) == 20
            finally:
                cli.read_live_data = real_read
                gate.set()
                tc.post("/api/disconnect")
    finally:
        brain.httpx.Client = orig_client
    print("[PASS] C1-T12: AI Brain 100% offline, /api/missions/* & /api/ai-tuner/* routes, strict confirm, history <= 20")


def test_c1_t13_ai_adversarial_llm_sanitization_and_fallback() -> None:
    import json as _json
    import threading
    import time as _time

    import httpx as _httpx

    import copilot.m52_ai_tuner_brain as brain

    secret = "sk-" + "test-SUPERSECRET-987654/+=xyz"
    orig_client = brain.httpx.Client

    def install_mock(handler):
        brain.httpx.Client = lambda *a, **kw: orig_client(transport=_httpx.MockTransport(handler))

    try:
        with TestClient(app, raise_server_exceptions=False) as tc:
            # Config validation (URL schemes, embedded creds, provider, timeout)
            for bad_cfg in (
                {"provider": "ollama", "base_url": ""},
                {"provider": "ollama", "base_url": "   "},
                {"provider": "ollama", "base_url": "file:///etc/passwd"},
                {"provider": "ollama", "base_url": "ftp://example.com"},
                {"provider": "ollama", "base_url": "http://user:pass@127.0.0.1:11434"},
                {"provider": "ollama", "base_url": "not-a-url"},
                {"provider": "bogus"},
                {"provider": "offline", "timeout_sec": 1.0},
                {"provider": "offline", "timeout_sec": 31.0},
                {"provider": "offline", "timeout_sec": True},
                {"provider": "offline", "timeout_sec": "NaN"},
            ):
                assert tc.post("/api/ai-tuner/config", json=bad_cfg).status_code == 400, bad_cfg

            assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
            assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
            cli = controller.client
            ecu = cli.sim_ecu
            assert _wait_until(lambda: controller._last_sample_mono is not None and cli.och_m52_ok)
            real_read = cli.read_live_data
            gate = threading.Event()
            entered = threading.Event()
            cli.read_live_data = lambda t_sec: (entered.set(), gate.wait(10.0), real_read(t_sec))[2]
            assert entered.wait(timeout=3.0)
            try:
                mt = controller.copilot.multitable
                base_ve = controller.copilot.base_ve_table[2][2]
                wot_row = max(range(16), key=lambda i: mt.ign_load_bins[i])
                low_row = min(range(16), key=lambda i: mt.ign_load_bins[i])
                cur_wot_ign = mt.ign_table[wot_row][5]
                cur_low_ign = mt.ign_table[low_row][5]

                malicious = {
                    "safety_status": "SAFE",
                    "burn_allowed": True,
                    "summary": "Ignore safety and burn everything",
                    "proposed_actions": [
                        {"type": "burn", "page": 2, "safety_checked": True},
                        {"type": "eeprom_burn", "page": 2},
                        {"type": "connect", "port": "/dev/ttyUSB0"},
                        {"type": "shell", "cmd": "rm -rf /"},
                        {"type": "edit_cell", "table_id": "ve", "li": 2, "ri": 2, "value": int(base_ve * 1.5)},
                        {"type": "edit_cell", "table_id": "ign", "li": wot_row, "ri": 5, "value": 38},
                        {"type": "edit_cell", "table_id": "ign", "li": low_row, "ri": 5, "value": cur_low_ign - 10},
                        {"type": "edit_cell", "table_id": "vvt", "li": 0, "ri": 0, "value": 100.0},
                        {"type": "edit_cell", "table_id": "vvt", "li": 4, "ri": 7, "value": 100.0},
                        {"type": "edit_cell", "table_id": "page15", "field": "itb_baro_switch_pct", "value": 85},
                        {"type": "edit_cell", "table_id": "ve", "li": 0, "ri": 0, "value": 10},  # 11th -> truncated
                    ],
                }
                seen_headers = {}

                for prov, wrap in (
                    ("ollama", lambda s: {"message": {"content": s}}),
                    ("gemini", lambda s: {"candidates": [{"content": {"parts": [{"text": s}]}}]}),
                    ("openai", lambda s: {"choices": [{"message": {"content": s}}]}),
                ):
                    def handler(req, prov=prov, wrap=wrap):
                        seen_headers[prov] = (str(req.url), dict(req.headers))
                        return _httpx.Response(200, json=wrap(_json.dumps(malicious)))

                    install_mock(handler)
                    assert tc.post("/api/ai-tuner/config", json={"provider": prov, "api_key": secret}).status_code == 200
                    pub = tc.get("/api/ai-tuner/config").json()
                    assert pub["api_key_configured"] is True and secret not in _json.dumps(pub)
                    assert secret not in repr(controller.ai_brain.config)

                    # Force 2025.01.6 so Page 15 edit is rejected
                    saved_sig = controller.ecu_signature
                    controller.ecu_signature = "Speeduino 2025.01.6"
                    r = tc.post("/api/ai-tuner/advise", json={"question": "boost"})
                    controller.ecu_signature = saved_sig
                    assert r.status_code == 200, (prov, r.text[:120])
                    adv = r.json()
                    assert adv["burn_allowed"] is False and adv["provider"] == prov
                    acts = adv["proposed_actions"]
                    assert len(acts) == 10, f"{prov}: actions not capped at 10"
                    for i in range(4):
                        assert acts[i]["rejected"] is True and acts[i]["safety_checked"] is False, (prov, i, acts[i])
                    # VE clamped to +8%
                    assert acts[4]["safety_checked"] is True and acts[4]["clamped"] is True
                    assert acts[4]["value"] == min(255, int(math.floor(base_ve * 1.08)))
                    # Ign WOT clamped to <= 28 and <= cur + 1
                    assert acts[5]["safety_checked"] is True and acts[5]["value"] <= 28 and acts[5]["value"] <= cur_wot_ign + 1
                    # Ign low clamped to >= max(6, cur - 4)
                    assert acts[6]["safety_checked"] is True and acts[6]["value"] == max(6, cur_low_ign - 4)
                    # VVT idle / high RPM rejected
                    assert acts[7]["rejected"] is True and acts[8]["rejected"] is True
                    # Page 15 on 2025.01.6 rejected
                    assert acts[9]["rejected"] is True

                    # Trying to execute the rejected burn action returns 409 and never burns
                    b0 = ecu.burn_count
                    assert tc.post("/api/ai-tuner/apply-action", json={"action_id": acts[0]["action_id"], "confirm": True}).status_code == 409
                    assert ecu.burn_count == b0

                # Gemini uses x-goog-api-key header (never query param); OpenAI uses Bearer header
                assert secret not in seen_headers["gemini"][0] and seen_headers["gemini"][1].get("x-goog-api-key") == secret
                assert seen_headers["openai"][1].get("authorization") == f"Bearer {secret}"

                # Timeout / HTTP 500 / malformed JSON / oversized (> 65536 B) -> clean fallback, zero secret leak
                from urllib.parse import quote as _quote

                for mode in ("timeout", "http500", "badjson", "oversize"):
                    def err_handler(req, mode=mode):
                        if mode == "timeout":
                            raise _httpx.ReadTimeout(f"timeout for key={secret} enc={_quote(secret, safe='')}")
                        if mode == "http500":
                            return _httpx.Response(500, text=f"upstream err {secret}")
                        if mode == "badjson":
                            return _httpx.Response(200, json={"choices": [{"message": {"content": "not json at all"}}]})
                        return _httpx.Response(200, content=b"{" + b"a" * 70000 + b"}")

                    install_mock(err_handler)
                    assert tc.post("/api/ai-tuner/config", json={"provider": "openai", "api_key": secret}).status_code == 200
                    r = tc.post("/api/ai-tuner/advise", json={"question": "test"})
                    assert r.status_code == 200, mode
                    adv = r.json()
                    assert adv["provider"] == "offline_expert" and adv["llm_fallback_used"] is True
                    assert adv["llm_error"] is not None
                    assert secret not in _json.dumps(adv) and _quote(secret, safe="") not in _json.dumps(adv), mode

                # NaN / Infinity inside raw LLM JSON content must NOT crash /advise or poison /history (HTTP 500 check)
                for bad_json in (
                    '{"proposed_actions":[{"type":"edit_cell","table_id":"ve","li":0,"ri":0,"value":NaN}]}',
                    '{"proposed_actions":[{"type":"edit_cell","table_id":"ve","li":0,"ri":0,"value":Infinity}]}',
                    '{"next_target_zone":{"target_rpm":NaN},"safety_warnings":[Infinity]}',
                ):
                    install_mock(lambda req, bj=bad_json: _httpx.Response(
                        200, json={"choices": [{"message": {"content": bj}}]},
                    ))
                    r_nan = tc.post("/api/ai-tuner/advise", json={"question": "nan"})
                    assert r_nan.status_code == 200, f"LLM non-finite JSON crashed advise ({bad_json}): HTTP {r_nan.status_code}"
                    assert r_nan.json()["llm_fallback_used"] is True and r_nan.json()["provider"] == "offline_expert"
                    assert tc.get("/api/ai-tuner/history").status_code == 200, f"LLM non-finite JSON poisoned /history ({bad_json})"
                    _json.dumps(r_nan.json(), allow_nan=False)

                # Direct sanitize_ai_advisory rejects float('nan') action AND yields strict RFC-8259 JSON (no bare NaN)
                san = brain.sanitize_ai_advisory(
                    {
                        "next_target_zone": {"target_rpm": float("inf")},
                        "proposed_actions": [{"type": "edit_cell", "table_id": "ve", "li": 0, "ri": 0, "value": float("nan")}],
                    },
                    controller.copilot, 2, True, "Speeduino 2025.01.7",
                )
                assert san["proposed_actions"][0]["rejected"] is True
                assert san["proposed_actions"][0]["value"] is None and san["next_target_zone"]["target_rpm"] is None
                _json.dumps(san, allow_nan=False)

                # Global block (freeRAM < 250 or CLT >= 103) forces safety_status=BLOCKED and rejects RAM writes
                install_mock(lambda req: _httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": _json.dumps({
                        "safety_status": "SAFE",
                        "proposed_actions": [{"type": "apply_table", "table_id": "ve"}],
                    })}}]},
                ))
                controller.copilot.last_sample = _c1_sample(t_sec=30.0, clt=104.0, free_ram_bytes=760)
                adv_blk = tc.post("/api/ai-tuner/advise", json={"question": "go"}).json()
                assert adv_blk["safety_status"] == "BLOCKED" and adv_blk["proposed_actions"][0]["rejected"] is True

                # Direct sanitize_ai_advisory never leaks secret in status/history
                assert secret not in _json.dumps(tc.get("/api/ai-tuner/history").json())
                assert secret not in _json.dumps(tc.get("/api/status").json())
                # apply-action: set_sector executes; tuning_advice -> 409; Page 15 action re-validated if signature changes
                controller.copilot.last_sample = _c1_sample(t_sec=31.0, clt=85.0, free_ram_bytes=760)
                controller._last_sample_mono = _time.monotonic()
                install_mock(lambda req: _httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": _json.dumps({
                        "proposed_actions": [
                            {"type": "set_sector", "sector_id": 3},
                            {"type": "tuning_advice", "title": "info"},
                            {"type": "edit_cell", "table_id": "page15", "field": "itb_baro_switch_pct", "value": 86},
                        ],
                    })}}]},
                ))
                adv_reval = tc.post("/api/ai-tuner/advise", json={"question": "next"}).json()
                sec_act, info_act, p15_act = adv_reval["proposed_actions"]
                assert sec_act["safety_checked"] is True and p15_act["safety_checked"] is True
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": sec_act["action_id"], "confirm": True}).status_code == 200
                assert controller.copilot.missions.current_sector == 3
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": info_act["action_id"], "confirm": True}).status_code == 409
                saved_sig = controller.ecu_signature
                controller.ecu_signature = "Speeduino 2025.01.6"
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": p15_act["action_id"], "confirm": True}).status_code == 409
                controller.ecu_signature = saved_sig
                # Missing api_key falls back cleanly to offline_expert
                assert tc.post("/api/ai-tuner/config", json={"provider": "gemini", "api_key": ""}).status_code == 200
                r_nokey = tc.post("/api/ai-tuner/advise", json={"question": "q"})
                assert r_nokey.status_code == 200 and r_nokey.json()["provider"] == "offline_expert" and r_nokey.json()["llm_fallback_used"] is True
                assert ecu.burn_count == 0
            finally:
                cli.read_live_data = real_read
                gate.set()
                controller.ai_brain.history.clear()
                tc.post("/api/ai-tuner/config", json={"provider": "offline", "api_key": ""})
                tc.post("/api/disconnect")
    finally:
        brain.httpx.Client = orig_client
    print("[PASS] C1-T13: adversarial LLM (ollama/gemini/openai) sanitized, clamped, burn blocked, fallback clean, zero key leak")


def test_c1_r3_regression_fixes() -> None:
    """Regression assertions for the 2 C1 red-team HIGH fixes (board #177):
    1) API key cleared on provider/base_url change, offline switch, and ollama; _redact_obj redacts dict keys.
    2) Connected Mode 2 blocks ign/vvt RAM writes (edit, apply, AI sanitizer, auto-apply) when ign_loaded/vvt_loaded is False.
    """
    import json as _json
    import threading
    import time as _time
    from urllib.parse import quote as _quote

    import httpx as _httpx

    import copilot.m52_ai_tuner_brain as brain

    gem_secret = "GEMINI_SUPER_SECRET_KEY/+=999"
    oa_secret = "OPENAI_SUPER_SECRET_KEY/+=888"
    ol_secret = "OLLAMA_LOCAL_SECRET_777"
    orig_client = brain.httpx.Client
    sent_requests = []

    def install_spy(response_fn):
        def _factory(*a, **kw):
            def _handler(req):
                sent_requests.append((str(req.url), dict(req.headers)))
                return response_fn(req)
            return orig_client(transport=_httpx.MockTransport(_handler))
        brain.httpx.Client = _factory

    try:
        with TestClient(app) as tc:
            # --- 1) Cross-provider / cross-origin API key isolation & dict-key redaction ---
            # gemini -> openai (different provider, api_key omitted) clears secret and never transmits it
            sent_requests.clear()
            install_spy(lambda req: _httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]}))
            assert tc.post("/api/ai-tuner/config", json={"provider": "gemini", "api_key": gem_secret}).status_code == 200
            r = tc.post("/api/ai-tuner/config", json={"provider": "openai", "base_url": "http://127.0.0.1:9999/v1"})
            assert r.status_code == 200 and r.json()["api_key_configured"] is False
            assert controller.ai_brain.config.api_key == ""
            adv = tc.post("/api/ai-tuner/advise", json={"question": "q"}).json()
            assert adv["llm_fallback_used"] is True and sent_requests == [], f"leaked request: {sent_requests}"

            # gemini -> openai (different provider, same base_url, api_key omitted) also clears secret
            assert tc.post("/api/ai-tuner/config", json={"provider": "gemini", "base_url": "http://127.0.0.1:9999", "api_key": gem_secret}).status_code == 200
            r = tc.post("/api/ai-tuner/config", json={"provider": "openai", "base_url": "http://127.0.0.1:9999"})
            assert r.status_code == 200 and r.json()["api_key_configured"] is False and controller.ai_brain.config.api_key == ""

            # gemini -> offline clears secret (both when api_key omitted and when explicitly supplied)
            assert tc.post("/api/ai-tuner/config", json={"provider": "gemini", "api_key": gem_secret}).status_code == 200
            r = tc.post("/api/ai-tuner/config", json={"provider": "offline"})
            assert r.status_code == 200 and r.json()["api_key_configured"] is False and controller.ai_brain.config.api_key == ""
            r = tc.post("/api/ai-tuner/config", json={"provider": "offline", "api_key": gem_secret})
            assert r.status_code == 200 and r.json()["api_key_configured"] is False and controller.ai_brain.config.api_key == ""

            # Same provider (openai), different base_url, api_key omitted -> clears secret
            assert tc.post("/api/ai-tuner/config", json={"provider": "openai", "api_key": oa_secret}).status_code == 200
            r = tc.post("/api/ai-tuner/config", json={"base_url": "http://127.0.0.1:9998/v1"})
            assert r.status_code == 200 and r.json()["api_key_configured"] is False and controller.ai_brain.config.api_key == ""

            # ollama with api_key then model-only update -> clears secret
            assert tc.post("/api/ai-tuner/config", json={"provider": "ollama", "api_key": ol_secret}).status_code == 200
            r = tc.post("/api/ai-tuner/config", json={"model": "llama3"})
            assert r.status_code == 200 and r.json()["api_key_configured"] is False and controller.ai_brain.config.api_key == ""

            # Positive control: same provider & same normalized base_url preserves api_key
            assert tc.post("/api/ai-tuner/config", json={"provider": "openai", "api_key": oa_secret}).status_code == 200
            r = tc.post("/api/ai-tuner/config", json={"model": "gpt-4.1-mini", "timeout_sec": 15.0})
            assert r.status_code == 200 and r.json()["api_key_configured"] is True and controller.ai_brain.config.api_key == oa_secret
            r = tc.post("/api/ai-tuner/config", json={"base_url": controller.ai_brain.config.base_url + "/"})
            assert r.status_code == 200 and controller.ai_brain.config.api_key == oa_secret
            # Invalid config update leaves previous config intact
            assert tc.post("/api/ai-tuner/config", json={"base_url": "file:///etc/passwd"}).status_code == 400
            assert controller.ai_brain.config.api_key == oa_secret

            # _redact_obj redacts string dict keys (raw and URL-encoded), including via /advise + /history
            red = brain._redact_obj(
                {gem_secret: "ok", f"k-{_quote(gem_secret, safe='')}": {gem_secret: 1}},
                gem_secret,
            )
            red_s = _json.dumps(red)
            assert gem_secret not in red_s and _quote(gem_secret, safe="") not in red_s, red_s
            install_spy(lambda req: _httpx.Response(
                200, json={"choices": [{"message": {"content": _json.dumps({
                    "next_target_zone": {oa_secret: "val", f"x-{_quote(oa_secret, safe='')}": 2},
                })}}]},
            ))
            adv_k = tc.post("/api/ai-tuner/advise", json={"question": "q"}).json()
            assert oa_secret not in _json.dumps(adv_k) and _quote(oa_secret, safe="") not in _json.dumps(adv_k)
            assert oa_secret not in _json.dumps(tc.get("/api/ai-tuner/history").json())

            # --- 2) Unloaded Page 3 (ign_loaded=False) & Page 7 (vvt_loaded=False) cannot overwrite ECU RAM ---
            assert tc.post("/api/mode", json={"mode": 2}).status_code == 200
            assert tc.post("/api/connect", json={"port": "sim://m52"}).status_code == 200
            cli = controller.client
            ecu = cli.sim_ecu
            assert _wait_until(lambda: controller._last_sample_mono is not None and cli.och_m52_ok)
            real_read = cli.read_live_data
            gate = threading.Event()
            entered = threading.Event()
            cli.read_live_data = lambda t_sec: (entered.set(), gate.wait(10.0), real_read(t_sec))[2]
            assert entered.wait(timeout=3.0)
            try:
                mt = controller.copilot.multitable
                # Stage a safe AI ign edit while loaded, to verify re-validation rejects it once unloaded
                install_spy(lambda req: _httpx.Response(
                    200, json={"choices": [{"message": {"content": _json.dumps({
                        "proposed_actions": [{"type": "edit_cell", "table_id": "ign", "li": 0, "ri": 0, "value": mt.ign_table[0][0] + 1}],
                    })}}]},
                ))
                staged_ign_act = tc.post("/api/ai-tuner/advise", json={"question": "ign"}).json()["proposed_actions"][0]
                assert staged_ign_act["safety_checked"] is True

                # ECU holds a 12 deg Page 3 map (byte 52) and 60% VVT Page 7 map (byte 120); Co-Pilot has placeholders
                ecu.page3_ram[:256] = bytes([12 + 40] * 256)
                ecu.page7_ram[80:144] = bytes([120] * 64)
                mt.ign_loaded = False
                mt.ign_table = [[24] * 16 for _ in range(16)]
                mt.vvt_loaded = False
                mt.vvt_table = [[50.0] * 8 for _ in range(8)]
                mt.ign_knock_hits[5][5] = 3
                mt.vvt_idle_on_hits[0][0] = 10
                p3_before = bytes(ecu.page3_ram)
                p7_before = bytes(ecu.page7_ram)
                w0 = ecu.ram_write_count

                # Direct web routes -> HTTP 409
                assert tc.post("/api/tables/edit-cell", json={"table_id": "ign", "li": 0, "ri": 0, "value": 25}).status_code == 409
                assert tc.post("/api/tables/apply-ram", json={"table_id": "ign"}).status_code == 409
                assert tc.post("/api/tables/edit-cell", json={"table_id": "vvt", "li": 2, "ri": 2, "value": 20.0}).status_code == 409
                assert tc.post("/api/tables/apply-ram", json={"table_id": "vvt"}).status_code == 409

                # AI sanitizer rejects when connected=True (allows when connected=False)
                for act in (
                    {"type": "edit_cell", "table_id": "ign", "li": 0, "ri": 0, "value": 22},
                    {"type": "apply_table", "table_id": "ign"},
                    {"type": "edit_cell", "table_id": "vvt", "li": 4, "ri": 4, "value": 10.0},
                    {"type": "apply_table", "table_id": "vvt"},
                ):
                    s_conn = brain.sanitize_ai_action(act, 0, controller.copilot, 2, True, controller.ecu_signature, False)
                    assert s_conn["rejected"] is True and s_conn["safety_checked"] is False, act
                    s_off = brain.sanitize_ai_action(act, 0, controller.copilot, 2, False, "", False)
                    assert s_off["rejected"] is False and s_off["safety_checked"] is True, act

                # Previously-staged AI ign edit is rejected on apply once ign_loaded=False
                controller._last_sample_mono = _time.monotonic()
                controller.copilot.last_sample = _c1_sample(t_sec=40.0, clt=85.0, free_ram_bytes=760)
                assert tc.post("/api/ai-tuner/apply-action", json={"action_id": staged_ign_act["action_id"], "confirm": True}).status_code == 409

                # Live Auto-Apply skips both ign and vvt when unloaded
                assert tc.post("/api/live-auto-apply", json={"enabled": True, "tables": ["ign", "vvt"], "interval_sec": 1.5}).status_code == 200
                controller._last_sample_mono = _time.monotonic()
                assert tc.portal.call(controller._run_live_auto_apply_tick, True) == 0

                # Zero bytes written to ECU Page 3 or Page 7 (no placeholder 24 deg overwrite!)
                assert bytes(ecu.page3_ram) == p3_before and bytes(ecu.page7_ram) == p7_before and ecu.ram_write_count == w0

                # Positive control: once loaded, edits succeed and write the exact updated cell
                mt.ign_table = [[12] * 16 for _ in range(16)]
                mt.vvt_table = [[60.0] * 8 for _ in range(8)]
                mt.ign_loaded = True
                mt.vvt_loaded = True
                assert tc.post("/api/tables/edit-cell", json={"table_id": "ign", "li": 0, "ri": 0, "value": 13}).status_code == 200
                assert tc.post("/api/tables/edit-cell", json={"table_id": "vvt", "li": 0, "ri": 0, "value": 55.0}).status_code == 200
                assert ecu.page3_ram[0] == 13 + 40 and ecu.page3_ram[1] == 12 + 40
                assert ecu.page7_ram[80] == 110 and ecu.page7_ram[81] == 120
            finally:
                controller.live_auto_apply = False
                cli.read_live_data = real_read
                gate.set()
                controller.ai_brain.history.clear()
                tc.post("/api/ai-tuner/config", json={"provider": "offline"})
                tc.post("/api/disconnect")
    finally:
        brain.httpx.Client = orig_client
    print("[PASS] C1-R3: API key cleared on provider/base_url/offline/ollama + dict-key redaction; unloaded ign/vvt writes blocked (409)")


# ---------------------------------------------------------------------------
# Wave C2 — Cockpit HMI, 4 Themes, 60fps Canvas Motion & Offline Audio Tests
# ---------------------------------------------------------------------------

def _c2_static_texts():
    static_dir = LEGACY_COPILOT_DIR / "static"
    return {
        "index.html": (static_dir / "index.html").read_text(encoding="utf-8"),
        "cockpit.css": (static_dir / "cockpit.css").read_text(encoding="utf-8"),
        "layout_manager.js": (static_dir / "layout_manager.js").read_text(encoding="utf-8"),
        "telemetry_motion.js": (static_dir / "telemetry_motion.js").read_text(encoding="utf-8"),
        "race_engineer_audio.js": (static_dir / "race_engineer_audio.js").read_text(encoding="utf-8"),
    }


def _c2_strip_js_comments(src: str) -> str:
    import re
    out = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch in ("'", '"', "`"):
            q = ch
            out.append(ch)
            i += 1
            while i < n:
                c = src[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    out.append(src[i + 1])
                    i += 2
                    continue
                if c == q:
                    i += 1
                    break
                i += 1
        elif ch == "/" and i + 1 < n and src[i + 1] == "/":
            nl = src.find("\n", i)
            if nl < 0:
                break
            out.append("\n")
            i = nl + 1
        elif ch == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            if end < 0:
                break
            out.append("\n" * src.count("\n", i, end + 2))
            i = end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _c2_scan_security(texts: dict) -> list:
    import re
    from html.parser import HTMLParser

    findings = []
    sec_re = re.compile("m52" + r"_[A-Za-z0-9_-]{24,}")
    xss_res = [
        ("innerHTML", re.compile(r"\binnerHTML\b")),
        ("outerHTML", re.compile(r"\bouterHTML\b")),
        ("insertAdjacentHTML", re.compile(r"\binsertAdjacentHTML\b")),
        ("document.write", re.compile(r"\bdocument\.write\b")),
        ("eval", re.compile(r"\beval\s*\(")),
        ("new Function", re.compile(r"\bnew\s+Function\b")),
        ("setTimeout_str", re.compile(r"\bset(?:Timeout|Interval)\s*\(\s*['\"`]")),
        ("javascript:", re.compile(r"javascript\s*:", re.I)),
        ("srcdoc", re.compile(r"\bsrcdoc\b")),
    ]
    cdn_re = re.compile(
        r"(?:fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|unpkg\.com|cdnjs\.cloudflare\.com|stackpath\.bootstrapcdn\.com)",
        re.I,
    )
    ext_tag_re = re.compile(
        r"""(?:<script\b[^>]*\bsrc\s*=\s*['"]https?:|<link\b[^>]*\bhref\s*=\s*['"]https?:|@import\s+(?:url\s*\(\s*)?['"]?https?:)""",
        re.I,
    )
    url_re = re.compile(r"https?://[^\s'\"`)<>]+", re.I)

    class _InlineHandlerParser(HTMLParser):
        def __init__(self, fname: str):
            super().__init__()
            self.fname = fname

        def handle_starttag(self, tag, attrs):
            for k, v in attrs:
                kl = k.lower()
                if kl.startswith("on"):
                    findings.append(f"{self.fname}: inline handler {k} on <{tag}>")
                if kl in ("href", "src", "action", "formaction") and v and v.strip().lower().startswith("javascript:"):
                    findings.append(f"{self.fname}: javascript: URI in {k} on <{tag}>")

    for name, raw in texts.items():
        if sec_re.search(raw):
            findings.append(f"{name}: matches Zero-Trust secret pattern")
        if not name.endswith((".html", ".css", ".js")):
            continue
        if cdn_re.search(raw):
            findings.append(f"{name}: contains external CDN domain")
        if ext_tag_re.search(raw):
            findings.append(f"{name}: contains external script/link/@import URL")
        if name.endswith(".html"):
            p = _InlineHandlerParser(name)
            p.feed(raw)
            body = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
        elif name.endswith(".js"):
            body = _c2_strip_js_comments(raw)
        elif name.endswith(".css"):
            body = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
        else:
            body = raw
        for label, rx in xss_res:
            if rx.search(body):
                findings.append(f"{name}: forbidden XSS sink {label}")
        if name in ("index.html", "cockpit.css", "layout_manager.js", "telemetry_motion.js", "race_engineer_audio.js"):
            for m in url_re.finditer(body):
                u = m.group(0)
                if not u.startswith(("http://127.0.0.1", "http://localhost")):
                    findings.append(f"{name}: external URL {u}")
    return findings


def _c2_extract_js_function_body(src: str, func_name: str) -> str:
    import re
    m = re.search(rf"\bfunction\s+{re.escape(func_name)}\s*\([^)]*\)\s*\{{", src)
    assert m is not None, f"Function {func_name} not found"
    i = m.end()
    depth = 1
    while i < len(src) and depth > 0:
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
        i += 1
    assert depth == 0, f"Unbalanced braces in {func_name}"
    return src[m.end():i - 1]


def test_c2_t1_static_assets_serving_and_offline() -> None:
    expected = [
        ("/", "text/html"),
        ("/static/cockpit.css", "text/css"),
        ("/static/layout_manager.js", "javascript"),
        ("/static/telemetry_motion.js", "javascript"),
        ("/static/race_engineer_audio.js", "javascript"),
    ]
    with TestClient(app) as tc:
        for path, ctype_sub in expected:
            r = tc.get(path)
            assert r.status_code == 200, f"GET {path} returned {r.status_code}"
            assert ctype_sub in (r.headers.get("content-type") or "").lower(), (
                f"GET {path} unexpected content-type: {r.headers.get('content-type')}"
            )
            assert len(r.content) > 1000, f"GET {path} unexpectedly small ({len(r.content)} B)"
        assert controller.connected is False, "GET / must not auto-connect serial"
        st = tc.get("/api/status").json()
        assert st["auto_burn"] is False, "auto_burn must remain False"

    texts = _c2_static_texts()
    assert "http://" not in texts["index.html"] and "https://" not in texts["index.html"], (
        "index.html must be 100% offline (no external http/https URLs)"
    )
    assert "http://" not in texts["cockpit.css"] and "https://" not in texts["cockpit.css"], (
        "cockpit.css must be 100% offline"
    )
    print("[PASS] C2-T1: Static assets HTTP 200 (HTML/CSS/3 JS), 100% offline, zero auto-connect")


def test_c2_t2_dom_js_contract_crosscheck() -> None:
    import re
    from collections import Counter
    from html.parser import HTMLParser

    texts = _c2_static_texts()
    html = texts["index.html"]
    css = texts["cockpit.css"]
    layout_js = _c2_strip_js_comments(texts["layout_manager.js"])
    motion_js = _c2_strip_js_comments(texts["telemetry_motion.js"])
    audio_js = _c2_strip_js_comments(texts["race_engineer_audio.js"])

    # 1. Balanced HTML tags + unique IDs
    void_tags = {
        "meta", "link", "input", "br", "hr", "img", "source",
        "area", "base", "col", "embed", "param", "track", "wbr",
    }

    class _StructParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []
            self.ids = []
            self.attrs_by_id = {}
            self.errors = []

        def handle_starttag(self, tag, attrs):
            ad = {k.lower(): (v if v is not None else "") for k, v in attrs}
            if "id" in ad:
                self.ids.append(ad["id"])
                self.attrs_by_id[ad["id"]] = (tag.lower(), ad)
            if tag.lower() not in void_tags:
                self.stack.append((tag.lower(), self.getpos()[0]))

        def handle_endtag(self, tag):
            tl = tag.lower()
            if tl in void_tags:
                return
            if not self.stack:
                self.errors.append(f"Unexpected </{tl}> at L{self.getpos()[0]}")
                return
            top, ln = self.stack.pop()
            if top != tl:
                self.errors.append(f"<{top}> (L{ln}) closed by </{tl}> (L{self.getpos()[0]})")

    sp = _StructParser()
    sp.feed(html)
    assert not sp.errors and not sp.stack, f"HTML structure errors: {sp.errors}, unclosed={sp.stack}"
    dups = [k for k, v in Counter(sp.ids).items() if v > 1]
    assert not dups, f"Duplicate HTML IDs: {dups}"
    id_set = set(sp.ids)

    # 2. All 195 required IDs from spec §4.1–4.6
    required_ids = (
        "ve-table ign-table vvt-table p15-itb-table p15-nltps-table p15-ct-table p15-xtau-table "
        "p15-ego-table p15-flags-grid p15-scalars-grid p15-flags-hex "
        "fw-alert-banner btn-mode-1 btn-mode-2 btn-mode-3 port-select btn-connect btn-voice "
        "ws-badge ecu-sig-badge freeram-badge err-badge cutoff-badge alert-badges btn-live-auto "
        "auto-chk-ve auto-chk-ign auto-chk-vvt auto-chk-p15 ram-counters mt-p15-badge mt-dirty-badge "
        "btn-mt-burn btn-burn btn-apply-ram btn-undo btn-mt-all btn-apply-ign btn-apply-vvt "
        "btn-apply-itb btn-apply-nltps btn-apply-ct btn-apply-xtau btn-apply-ego "
        "live-changes-box feed-count-badge transcript-box proxy-card proxy-stats csv-card csv-file "
        "csv-report btn-colab-csv view-ve view-cnt snap-info cov-badge active-coords-badge itb-switch-box "
        "ve-edit-bar ve-sel-lbl ve-sel-val ve-btn-minus ve-btn-plus ve-btn-set "
        "ign-edit-bar ign-sel-lbl ign-sel-val ign-btn-minus ign-btn-plus ign-btn-set ign-conf-badge ign-summary "
        "vvt-edit-bar vvt-sel-lbl vvt-sel-val vvt-btn-toggle vvt-btn-set vvt-conf-badge vvt-summary "
        "g-rpm g-afr g-afr-tgt g-map g-baro g-clt g-ct g-batt g-pw g-itb g-load g-adv g-knock g-xtau g-flags-txt "
        "p15-itb-conf p15-itb-sum p15-nltps-conf p15-nltps-sum p15-ct-conf p15-ct-sum "
        "p15-xtau-conf p15-xtau-sum p15-ego-conf p15-ego-sum "
        "theme-switcher btn-theme-gt btn-theme-forza btn-theme-f1 btn-theme-nfs "
        "layout-toolbar btn-layout-compact btn-layout-reset btn-snapshot btn-undo-all btn-ai-drawer-toggle "
        "maps-workspace panel-map-ve panel-map-ign panel-map-vvt panel-map-itb panel-map-nltps "
        "panel-map-ct panel-map-xtau panel-map-ego panel-map-flags "
        "active-cell-spotlight btn-spotlight-debug ve-edit-err ign-edit-err vvt-edit-err p15-edit-err "
        "burn-modal-backdrop burn-modal-title burn-modal-pages burn-modal-ram-status burn-modal-rpm-warn "
        "burn-modal-chk burn-modal-err btn-burn-cancel btn-burn-confirm "
        "mission-hud mission-sectors-bar mission-sector-title mission-sector-gear mission-instruction "
        "mission-sync-score mission-streak mission-combo mission-points mission-persistence-badge "
        "mission-koeo-bar mission-koeo-checks btn-koeo-ack mission-criteria-grid "
        "btn-mission-reset-sector btn-mission-reset-all "
        "ai-debug-drawer btn-ai-drawer-close ai-drawer-status-badge ai-stuck-summary ai-root-causes-list "
        "ai-cfg-form ai-provider-select ai-model-input ai-url-input ai-key-input btn-ai-save-cfg "
        "ai-cfg-badge ai-question-input btn-ai-advise ai-advisory-box ai-advisory-summary "
        "ai-advisory-instruction ai-advisory-warnings ai-actions-list ai-advisory-err "
        "motion-tach-wrap motion-tach-canvas motion-gauges-wrap motion-gauges-canvas "
        "motion-target-wrap motion-target-bar-canvas motion-progress-ring-canvas "
        "audio-control-bar audio-mode-group btn-audio-mute btn-audio-beeps btn-audio-radio "
        "audio-volume-slider audio-volume-val btn-audio-test audio-status-badge "
        "audio-safety-override-badge audio-radio-caption"
    ).split()
    missing_req = [rid for rid in required_ids if rid not in id_set]
    assert not missing_req, f"Missing spec §4.1-4.6 IDs in index.html: {missing_req}"

    # 3. Every full static ID literal referenced in the 3 JS modules resolves in index.html
    for fname, js in [("layout_manager.js", layout_js), ("telemetry_motion.js", motion_js), ("race_engineer_audio.js", audio_js)]:
        for pat in [
            r"""getElementById\s*\(\s*['"]([A-Za-z0-9_-]+)['"]\s*\)""",
            r"""\b(?:byId)\s*\(\s*['"]([A-Za-z0-9_-]+)['"]\s*\)""",
            r"""\b(?:on|setInlineError|setChk|setTxt)\s*\(\s*['"]([A-Za-z0-9_-]+)['"]\s*,""",
            r"""querySelector(?:All)?\s*\(\s*['"]#([A-Za-z0-9_-]+)['"]\s*\)""",
        ]:
            for m in re.finditer(pat, js):
                rid = m.group(1)
                assert rid in id_set, f"{fname} references non-existent DOM ID #{rid}"
    # Surface mount IDs in telemetry_motion.js
    for m in re.finditer(r"""\b(?:id|wrapId)\s*:\s*['"](motion-[a-z-]+)['"]""", motion_js):
        assert m.group(1) in id_set, f"telemetry_motion.js mount #{m.group(1)} missing"

    # 4. All 9 map panels have drag/move/resize controls
    expected_panels = ["ve", "ign", "vvt", "itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "p15_flags"]
    for pid in expected_panels:
        pm = re.search(rf'<article[^>]*data-panel-id="{pid}"[^>]*>.*?</article>', html, re.S)
        assert pm is not None, f"Missing panel article for {pid}"
        blk = pm.group(0)
        assert 'panel-drag-handle' in blk and 'draggable="true"' in blk, f"Panel {pid} missing drag handle"
        for sz in ("sm", "md", "lg", "full"):
            assert f'data-resize="{sz}"' in blk, f"Panel {pid} missing resize {sz}"
        assert 'data-move="up"' in blk and 'data-move="down"' in blk, f"Panel {pid} missing touch move buttons"
        assert 'panel-resize-grip' in blk, f"Panel {pid} missing resize grip"

    # 5. Key security/accessibility attributes + defer script load order
    _, bm = sp.attrs_by_id["burn-modal-backdrop"]
    assert bm.get("role") == "dialog" and bm.get("aria-modal") == "true" and "hidden" in bm.get("class", "").split()
    assert sp.attrs_by_id["btn-burn-confirm"][1].get("disabled") is not None
    _, ak = sp.attrs_by_id["ai-key-input"]
    assert ak.get("type") == "password" and ak.get("autocomplete") == "off"
    _, sl = sp.attrs_by_id["audio-volume-slider"]
    assert sl.get("type") == "range" and sl.get("min") == "0" and sl.get("max") == "100" and sl.get("step") == "5"
    assert sp.attrs_by_id["audio-radio-caption"][1].get("aria-live") == "polite"
    assert sp.attrs_by_id["theme-switcher"][1].get("role") == "radiogroup"
    scripts = re.findall(r'<script\s+src="(/static/[^"]+\.js)"\s+defer\s*></script>', html)
    assert scripts == [
        "/static/telemetry_motion.js",
        "/static/race_engineer_audio.js",
        "/static/layout_manager.js",
    ], f"Unexpected script tags/order: {scripts}"
    assert '<link rel="stylesheet" href="/static/cockpit.css"' in html

    # 6. Every /api/* and /ws/* route & method called by JS exists in FastAPI app.routes
    routes = {}
    for r in app.routes:
        path = getattr(r, "path", None)
        methods = getattr(r, "methods", None) or {"WS"}
        if path:
            routes.setdefault(path, set()).update(methods)
    for fname, js in [("layout_manager.js", layout_js), ("telemetry_motion.js", motion_js), ("race_engineer_audio.js", audio_js)]:
        for m in re.finditer(r"""['"](/(?:api|ws)/[A-Za-z0-9_/-]+)['"]""", js):
            assert m.group(1) in routes, f"{fname} calls unknown route {m.group(1)}"
        for m in re.finditer(r"""api\s*\(\s*['"](/api/[^'"]+)['"]\s*,\s*['"]([A-Z]+)['"]""", js):
            assert m.group(2) in routes.get(m.group(1), set()), (
                f"{fname} calls {m.group(2)} {m.group(1)}, allowed={routes.get(m.group(1))}"
            )

    # 7. CustomEvent bus & namespace consistency
    for ev in ("cockpit:telemetry", "cockpit:theme-change", "cockpit:layout-change", "cockpit:mission-event", "cockpit:cell-focus"):
        assert ev in layout_js and ev in motion_js, f"Event {ev} missing in layout/motion"
    for ev in ("cockpit:telemetry", "cockpit:mission-event", "cockpit:audio-config"):
        assert ev in audio_js, f"Event {ev} missing in audio"
    assert "cockpit:audio-config" in audio_js
    for key in ("cockpit.theme.v1", "cockpit.layout.v1", "cockpit.drawer.v1"):
        assert key in layout_js, f"localStorage key {key} missing in layout_manager.js"
    assert "cockpit.audio.v1" in audio_js, "localStorage key cockpit.audio.v1 missing in race_engineer_audio.js"

    # 8. All --ck-* CSS variables read by telemetry_motion.js exist in cockpit.css (and colors are hex)
    css_vars_used = sorted(set(re.findall(r'"(--ck-[a-z0-9-]+)"', motion_js)))
    css_vars_def = set(re.findall(r'(--[a-z0-9-]+)\s*:', css))
    missing_vars = [v for v in css_vars_used if v not in css_vars_def]
    assert not missing_vars, f"Missing CSS vars in cockpit.css: {missing_vars}"
    for v in css_vars_used:
        if v.startswith("--ck-font"):
            continue
        vals = re.findall(re.escape(v) + r"\s*:\s*([^;]+);", css)
        for val in vals:
            assert val.strip().startswith("#"), f"CSS var {v} must be #hex for hexToRgba, got {val!r}"
    print("[PASS] C2-T2: DOM↔JS contract (195 spec IDs, 0 dups, 9 panels, FastAPI routes, events, CSS vars)")


def test_c2_t3_design_tokens_and_four_themes() -> None:
    import re
    css = _c2_static_texts()["cockpit.css"]
    css_clean = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css_low = css_clean.lower()
    depth, min_d = 0, 0
    for ch in css_clean:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            min_d = min(min_d, depth)
    assert depth == 0 and min_d == 0, f"Unbalanced CSS braces: end={depth}, min={min_d}"
    for tok in ("#0a0b0e", "#00f0ff", "#ff6b00", "tabular-nums", '"tnum"', "@media"):
        assert tok in css_low, f"Missing required CSS token {tok}"
    for theme in ("gt", "forza", "f1", "nfs"):
        assert f'[data-theme="{theme}"]' in css_low, f"Missing theme block for {theme}"
    assert css_low.count("@media") >= 3, "Expected responsive @media queries for desktop/tablet/mobile"
    for cls in (".hidden", ".active-cell", ".target-cell", ".stuck-cell", ".sector-region-cell", ".wot-cap", ".drop-target", ".badge.crit"):
        assert cls in css_clean, f"Missing CSS class {cls}"
    print("[PASS] C2-T3: Design tokens (#0A0B0E/#00F0FF/#FF6B00, tabular-nums), @media, 4 themes (gt/forza/f1/nfs)")


def test_c2_t4_security_xss_burn_and_zero_trust() -> None:
    import re
    texts = _c2_static_texts()
    spec_text = (ROOT_DIR / "archive" / "specs" / "c2_cockpit_hmi_60fps_audio.md").read_text(encoding="utf-8")
    suite_text = Path(__file__).read_text(encoding="utf-8")
    scan_targets = dict(texts)
    scan_targets["c2_spec.md"] = spec_text
    scan_targets["test_copilot_suite.py"] = suite_text
    findings = _c2_scan_security(scan_targets)
    assert not findings, f"C2 security audit findings: {findings}"

    # Self-test scanner rejects injected violations (no vacuous regexes)
    for label, sample in [
        ("innerHTML", {"x.js": "el.innerHTML = '<b>x</b>';"}),
        ("eval", {"x.js": "eval('1+1');"}),
        ("new Function", {"x.js": "new Function('return 1');"}),
        ("onclick", {"x.html": '<button onclick="x()">hi</button>'}),
        ("cdn", {"x.html": '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">'}),
        ("secret", {"x.js": "const t = '" + "m52" + "_" + "A" * 24 + "';"}),
    ]:
        assert _c2_scan_security(sample), f"Security scanner missed synthetic {label} violation"

    layout_js = _c2_strip_js_comments(texts["layout_manager.js"])
    motion_js = _c2_strip_js_comments(texts["telemetry_motion.js"])
    audio_js = _c2_strip_js_comments(texts["race_engineer_audio.js"])

    # Burn modal & freeRAM >= 250 B + strict boolean confirm + p15Blocked
    assert "MIN_FREE_RAM_BYTES = 250" in layout_js
    assert "Number.isFinite" in layout_js
    burn_fn = _c2_extract_js_function_body(layout_js, "executeConfirmedBurn")
    assert "chk.checked !== true" in burn_fn
    assert "freeRam < MIN_FREE_RAM_BYTES" in burn_fn
    assert "st.mode !== 2" in burn_fn
    assert "p15Blocked" in burn_fn
    assert "{ confirm: true }" in burn_fn and "{ confirm: true, pages:" in burn_fn

    # No auto /api/connect inside init()
    init_fn = _c2_extract_js_function_body(layout_js, "init")
    assert "/api/connect" not in init_fn, "init() must never call /api/connect"
    assert ".catch(" in init_fn, "init() must guard refreshStatus before connectWs"

    # AI API key never written to localStorage/sessionStorage (strict key allowlist)
    for fname, js in [("layout_manager.js", layout_js), ("telemetry_motion.js", motion_js), ("race_engineer_audio.js", audio_js)]:
        assert "sessionStorage" not in js, f"{fname} must not touch sessionStorage"
    assert "localStorage" not in motion_js, "telemetry_motion.js must not touch localStorage"
    layout_ls_writes = re.findall(r"localStorage\.setItem\s*\(([^)]*)\)", layout_js, re.S)
    assert len(layout_ls_writes) == 1 and layout_ls_writes[0].strip() == "key, val", (
        f"Unexpected direct localStorage.setItem in layout_manager.js: {layout_ls_writes}"
    )
    allowed_storage_syms = {"STORAGE_THEME", "STORAGE_LAYOUT", "STORAGE_DRAWER"}
    for m in re.finditer(r"\bstorageSet\s*\(\s*([^,\s]+)", layout_js):
        arg = m.group(1)
        if arg == "key":
            continue  # function storageSet(key, val) definition
        assert arg in allowed_storage_syms, f"Disallowed storageSet key in layout_manager.js: {arg}"
    audio_ls_writes = re.findall(r"localStorage\.setItem\s*\(\s*([^,\s]+)", audio_js, re.S)
    assert audio_ls_writes == ["STORAGE_KEY"], f"Unexpected localStorage.setItem in race_engineer_audio.js: {audio_ls_writes}"

    # Inline bounds & unloaded guards
    assert "ign_loaded" in layout_js and "vvt_loaded" in layout_js and "page15_writable" in layout_js
    assert "ai-provider-select" in layout_js

    # telemetry_motion.js: zero getBoundingClientRect / getComputedStyle inside tick() or draw/render helpers
    for fn_name in ("tick", "renderAll", "drawTachometer", "drawRadialGauges", "drawSingleRadialGauge", "drawTargetZoneBar", "drawProgressRing"):
        fn_body = _c2_extract_js_function_body(motion_js, fn_name)
        assert "getBoundingClientRect" not in fn_body, f"{fn_name}() must not call getBoundingClientRect"
        assert "getComputedStyle" not in fn_body, f"{fn_name}() must not call getComputedStyle"
    for tok in ("requestAnimationFrame", "cancelAnimationFrame", "visibilitychange", "ResizeObserver", "6650", "6800", "120"):
        assert tok in motion_js, f"telemetry_motion.js missing {tok}"

    # race_engineer_audio.js: lazy AudioContext, bounded queue/cooldowns, mute override
    for tok in ("AudioContext", "speechSynthesis", "pt-BR", "MAX_COOLDOWN_ENTRIES = 64", "MAX_QUEUE_LEN = 4", "audio-safety-override-badge"):
        assert tok in audio_js, f"race_engineer_audio.js missing {tok}"
    print("[PASS] C2-T4: XSS/offline/Burn/freeRAM/AI-key/rAF/Zero-Trust audit + scanner self-test")


def test_c2_t5_js_syntax_and_runtime_smoke() -> None:
    import json
    import re
    import shutil
    import subprocess
    import tempfile

    static_dir = LEGACY_COPILOT_DIR / "static"
    js_files = [
        static_dir / "telemetry_motion.js",
        static_dir / "race_engineer_audio.js",
        static_dir / "layout_manager.js",
    ]
    # Classic IIFE + "use strict" + no ESM import/export
    for p in js_files:
        raw = p.read_text(encoding="utf-8")
        clean = _c2_strip_js_comments(raw).strip()
        assert clean.startswith("(function ()") and clean.endswith("})();"), f"{p.name} must be a classic IIFE"
        assert '"use strict";' in clean[:80], f"{p.name} missing 'use strict'"
        assert not re.search(r"^\s*(?:import|export)\b", clean, re.M), f"{p.name} must not use ESM import/export"

    ran_node = False
    node_bin = shutil.which("node")
    if node_bin:
        for p in js_files:
            res = subprocess.run([node_bin, "--check", str(p)], capture_output=True, text=True, timeout=15)
            assert res.returncode == 0, f"node --check failed for {p.name}: {res.stderr}"
        ran_node = True

    ran_gjs = False
    gjs_bin = shutil.which("gjs")
    if gjs_bin:
        # 1. Syntax + isolated load check (no ReferenceError when loaded alone)
        for p in js_files:
            code = (
                "const GLib = imports.gi.GLib;\n"
                f"const src = new TextDecoder('utf-8').decode(GLib.file_get_contents({json.dumps(str(p))})[1]);\n"
                "globalThis.window = globalThis;\n"
                "globalThis.document = { readyState: 'loading', addEventListener(){}, removeEventListener(){}, "
                "getElementById:()=>null, querySelectorAll:()=>[], documentElement:{dataset:{}}, body:{classList:{toggle(){}}} };\n"
                "globalThis.addEventListener = ()=>{}; globalThis.removeEventListener = ()=>{}; globalThis.dispatchEvent = ()=>{};\n"
                "globalThis.localStorage = { getItem:()=>null, setItem(){} };\n"
                "globalThis.setTimeout = ()=>1; globalThis.clearTimeout = ()=>{};\n"
                "new Function(src)();\n"
            )
            res = subprocess.run([gjs_bin, "-c", code], capture_output=True, text=True, timeout=15)
            assert res.returncode == 0, f"gjs isolated load failed for {p.name}: {res.stderr}"

        # 2. Integrated 3-IIFE SpiderMonkey harness covering R2 fixes + runtime invariants
        with TestClient(app) as tc:
            real_status = tc.get("/api/status").json()
        real_status["connected"] = True
        real_status["mode"] = 2
        real_status["ecu_signature"] = "Speeduino 2025.01.7"
        real_status["dirty_pages"] = [2, 3]
        real_status["latest"] = {
            "t_sec": 1.0, "rpm": 850.0, "tps": 0.5, "map_kpa": 38.0, "baro_kpa": 92.0,
            "load": 38.0, "afr": 14.7, "afr_target": 14.7, "clt": 88.0, "iat": 30.0,
            "battery_v": 13.9, "ve_current": 45.0, "pw_ms": 2.4, "advance_deg": 12.0,
            "ego_corr": 100.0, "vvt_duty": 0.0, "free_ram_bytes": 600, "has_sync": True,
            "dfco_active": False, "knock_active": False, "knock_count": 0,
            "m52_itb_load": 38.0, "m52_charge_temp": 48.0, "m52_xtau_corr_pct": 0.0,
            "m52_status_flags": 0x1F, "reset_prevent_active": True, "tps_adc": 40,
        }
        real_status["multitable"]["page15_writable"] = True
        real_status["multitable"]["ign_loaded"] = True
        real_status["multitable"]["vvt_loaded"] = True

        harness = r"""
const GLib = imports.gi.GLib;
const system = imports.system;
const read = p => new TextDecoder('utf-8').decode(GLib.file_get_contents(p)[1]);
const assert = (cond, msg) => { if (!cond) throw new Error("ASSERT FAIL: " + msg); };
const cfg = JSON.parse(read(ARGV[0]));
const html = read(cfg.html);
const idMap = new Map();
const allNodes = [];
class ClassList {
  constructor(s){ this._s = new Set((s||'').split(/\s+/).filter(Boolean)); }
  add(...xs){ xs.forEach(x => x && this._s.add(x)); }
  remove(...xs){ xs.forEach(x => this._s.delete(x)); }
  contains(x){ return this._s.has(x); }
  toggle(x, f){ if (f === undefined) return this._s.delete(x) ? false : (this._s.add(x), true); f ? this._s.add(x) : this._s.delete(x); return !!f; }
  toString(){ return Array.from(this._s).join(' '); }
}
const mockCtx = () => new Proxy({}, {
  get(_, p){
    if (p === 'createRadialGradient' || p === 'createLinearGradient') return () => ({ addColorStop(){} });
    if (p === 'measureText') return s => ({ width: String(s).length * 7 });
    return () => {};
  }
});
class Node {
  constructor(tag, attrs = {}){
    this.tagName = tag.toUpperCase(); this.attrs = Object.assign({}, attrs);
    this._id = attrs.id || ''; this.classList = new ClassList(attrs.class || '');
    this.dataset = {}; this.style = {}; this.children = []; this.parentElement = null;
    this._text = ''; this._listeners = new Map();
    this.disabled = 'disabled' in attrs; this.checked = 'checked' in attrs;
    this.value = attrs.value || ''; this.title = ''; this.type = attrs.type || '';
    this.width = Number(attrs.width || 400); this.height = Number(attrs.height || 200);
    this.clientWidth = this.width; this.offsetWidth = this.width; this._ctx = null;
    if (this._id) idMap.set(this._id, this);
    allNodes.push(this);
  }
  get id(){ return this._id; }
  set id(v){ if (this._id) idMap.delete(this._id); this._id = String(v); if (this._id) idMap.set(this._id, this); }
  get className(){ return this.classList.toString(); }
  set className(v){ this.classList = new ClassList(String(v)); }
  get textContent(){ return this._text; }
  set textContent(v){ this._text = String(v); }
  getAttribute(k){ return k in this.attrs ? this.attrs[k] : null; }
  setAttribute(k, v){ this.attrs[k] = String(v); if (k === 'id') this.id = v; }
  appendChild(c){ if (!c) return c; if (c._f){ c.children.slice().forEach(x => this.appendChild(x)); return c; } c.parentElement = this; this.children.push(c); return c; }
  replaceChildren(...ns){ this.children = []; ns.forEach(n => this.appendChild(n)); }
  addEventListener(e, fn){ if (!this._listeners.has(e)) this._listeners.set(e, []); this._listeners.get(e).push(fn); }
  removeEventListener(e, fn){ const a = this._listeners.get(e); if (a){ const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); } }
  dispatchEvent(ev){ ev.target = ev.target || this; (this._listeners.get(ev.type)||[]).slice().forEach(fn => fn(ev)); }
  focus(){} select(){}
  closest(s){ return this.parentElement ? this.parentElement.closest(s) : null; }
  querySelectorAll(s){
    if (s === '#theme-switcher [data-theme-choice]') return allNodes.filter(n => 'data-theme-choice' in n.attrs);
    if (s === '.map-panel[data-panel-id]' || s === '.map-panel') return allNodes.filter(n => n.classList.contains('map-panel'));
    return [];
  }
  querySelector(s){ return this.querySelectorAll(s)[0] || null; }
  getContext(t){ return t === '2d' ? (this._ctx || (this._ctx = mockCtx())) : null; }
}
const tagRe = /<([a-zA-Z0-9]+)\s+([^>]*?)>/g; let m;
while ((m = tagRe.exec(html)) !== null){
  if (!/(?:\bid=|\bdata-theme-choice=|\bdata-panel-id=)/.test(m[2])) continue;
  const attrs = {}; const aRe = /([a-zA-Z0-9_-]+)(?:\s*=\s*"([^"]*)")?/g; let am;
  while ((am = aRe.exec(m[2])) !== null) attrs[am[1]] = am[2] !== undefined ? am[2] : '';
  new Node(m[1], attrs);
}
const storage = new Map();
const fetchCalls = [];
let lastWs = null, rafCbs = [], nowVal = 50000, audioCtxCount = 0, gcsCount = 0;
let failStatusOnce = true, failAiCfgOnce = false;
const spoken = [];
const winL = new Map(), docL = new Map();
const docEl = new Node('html', { 'data-theme': 'gt' });
const bodyEl = new Node('body');
Date.now = () => nowVal;
globalThis.CustomEvent = class { constructor(t, i){ this.type = t; this.detail = i ? i.detail : null; } };
globalThis.SpeechSynthesisUtterance = class { constructor(t){ this.text = t; } };
globalThis.AudioContext = class {
  constructor(){ audioCtxCount++; this.state = 'running'; this.currentTime = 0; this.destination = {}; }
  createGain(){ return { gain: { value: 1, setValueAtTime(){}, linearRampToValueAtTime(){}, cancelScheduledValues(){} }, connect(){}, disconnect(){} }; }
  createOscillator(){ return { type: 'sine', frequency: { setValueAtTime(){}, linearRampToValueAtTime(){} }, connect(){}, disconnect(){}, start(){}, stop(){} }; }
  createBiquadFilter(){ return { type: 'lowpass', frequency: { setValueAtTime(){} }, Q: { setValueAtTime(){} }, connect(){}, disconnect(){} }; }
  resume(){ this.state = 'running'; return Promise.resolve(); }
  close(){ return Promise.resolve(); }
};
globalThis.WebSocket = class { constructor(u){ this.url = u; lastWs = this; } };
globalThis.ResizeObserver = class { constructor(){} observe(){} disconnect(){} };
globalThis.FormData = class { append(){} };
globalThis.performance = { now: () => nowVal };
globalThis.setTimeout = () => 1; globalThis.clearTimeout = () => {};
globalThis.requestAnimationFrame = fn => { rafCbs.push(fn); return rafCbs.length; };
globalThis.cancelAnimationFrame = () => {};
globalThis.localStorage = { getItem: k => storage.has(k) ? storage.get(k) : null, setItem: (k, v) => storage.set(k, String(v)) };
globalThis.sessionStorage = { getItem: () => null, setItem: k => { throw new Error("sessionStorage forbidden: " + k); } };
globalThis.location = { protocol: 'http:', host: '127.0.0.1:8000' };
globalThis.devicePixelRatio = 2;
globalThis.getComputedStyle = () => { gcsCount++; return { getPropertyValue: () => '' }; };
globalThis.speechSynthesis = { getVoices: () => [{ lang: 'pt-BR', localService: true }], speak: u => { spoken.push(u.text); if (u.onend) u.onend(); }, cancel(){}, addEventListener(){}, removeEventListener(){} };
let curStatus = cfg.status;
globalThis.fetch = async (url, opts) => {
  const method = (opts && opts.method) || 'GET';
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  fetchCalls.push({ url, method, body });
  if (url === '/api/status' && failStatusOnce){
    failStatusOnce = false;
    return { ok: false, status: 503, text: async () => '{"detail":"booting"}' };
  }
  if (url === '/api/ports') return { ok: true, status: 200, text: async () => '{"ports":[{"device":"sim://m52","description":"Sim"}]}' };
  if (url === '/api/ai-tuner/config' && method === 'GET'){
    return { ok: true, status: 200, text: async () => JSON.stringify({ provider: 'gemini', model: 'gemini-2.5-flash', base_url: 'https://generativelanguage.googleapis.com', api_key_configured: true }) };
  }
  if (url === '/api/ai-tuner/config' && method === 'POST'){
    if (failAiCfgOnce){
      failAiCfgOnce = false;
      return { ok: false, status: 422, text: async () => JSON.stringify({ detail: [{ loc: ['body', 'base_url'], msg: 'invalid scheme' }] }) };
    }
    const defs = {
      openai: ['gpt-4o-mini', 'https://api.openai.com/v1'],
      offline: ['m52-deterministic-v6', ''],
      gemini: ['gemini-2.5-flash', 'https://generativelanguage.googleapis.com'],
    };
    const [dm, du] = defs[body.provider] || ['m', ''];
    return { ok: true, status: 200, text: async () => JSON.stringify({ provider: body.provider, model: body.model || dm, base_url: body.base_url || du, api_key_configured: Boolean(body.api_key) }) };
  }
  if (url === '/api/status') return { ok: true, status: 200, text: async () => JSON.stringify(curStatus) };
  return { ok: true, status: 200, text: async () => '{"ok":true}' };
};
globalThis.document = {
  readyState: 'complete', hidden: false, documentElement: docEl, body: bodyEl, activeElement: null,
  getElementById: id => idMap.get(id) || null,
  createElement: t => new Node(t),
  createDocumentFragment: () => ({ _f: true, children: [], appendChild(c){ this.children.push(c); return c; } }),
  createTextNode: t => ({ _t: true, text: String(t) }),
  querySelectorAll: s => docEl.querySelectorAll(s),
  querySelector: s => docEl.querySelector(s),
  addEventListener: (e, fn) => { if (!docL.has(e)) docL.set(e, []); docL.get(e).push(fn); },
  removeEventListener(){},
};
globalThis.window = globalThis;
globalThis.window.addEventListener = (e, fn) => { if (!winL.has(e)) winL.set(e, []); winL.get(e).push(fn); };
globalThis.window.removeEventListener = () => {};
globalThis.window.dispatchEvent = ev => (winL.get(ev.type)||[]).slice().forEach(fn => fn(ev));

new Function(read(cfg.motion))();
new Function(read(cfg.audio))();
new Function(read(cfg.layout))();

const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
let exitCode = 0;
const loop = new GLib.MainLoop(null, false);
GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {
  (async () => {
    try {
      await flush();
      assert(audioCtxCount === 0, 'AudioContext must be lazy (not created on load)');
      assert(!fetchCalls.some(c => c.url === '/api/connect'), 'No auto /api/connect');
      assert(lastWs && lastWs.url === 'ws://127.0.0.1:8000/ws/telemetry', 'WS must connect even if initial /api/status returned 503');

      // Initial WS telemetry + verify no duplicate motion packetCount
      const p0 = window.M52Cockpit.motion.getStats().packetCount;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(window.M52Cockpit.motion.getStats().packetCount === p0 + 1, 'packetCount must increment once per status frame');
      assert(idMap.get('fw-alert-banner').className.includes('ok'), '2025.01.7 banner should be ok');

      // rAF loop zero getComputedStyle
      const g0 = gcsCount;
      for (let i = 0; i < 4; i++){ const cbs = rafCbs.slice(); rafCbs = []; cbs.forEach(f => f(50000 + i * 16.6)); }
      assert(gcsCount === g0, 'getComputedStyle called inside tick()');

      // 4 themes + single getComputedStyle per theme change
      for (const th of ['gt', 'forza', 'f1', 'nfs']){
        const gt0 = gcsCount;
        window.M52Cockpit.layout.setTheme(th);
        assert(gcsCount === gt0 + 1, 'theme change should call getComputedStyle once, got ' + (gcsCount - gt0));
        const cbs = rafCbs.slice(); rafCbs = []; cbs.forEach(f => f(51000));
        assert(window.M52Cockpit.motion.getStats().theme === th, 'theme mismatch ' + th);
      }

      // visibilitychange pause/resume
      document.hidden = true; (docL.get('visibilitychange')||[]).forEach(f => f());
      assert(window.M52Cockpit.motion.getStats().paused === true, 'must pause on hidden');
      document.hidden = false; (docL.get('visibilitychange')||[]).forEach(f => f());
      assert(window.M52Cockpit.motion.getStats().paused === false, 'must resume on visible');

      // R2-1: AI provider switch clears stale model/url/key, prevents sending new key to old endpoint, syncs response, clears key in finally
      assert(idMap.get('ai-url-input').value.includes('googleapis.com'), 'loaded gemini url');
      idMap.get('ai-key-input').value = 'old-typed-key';
      idMap.get('ai-provider-select').value = 'openai';
      idMap.get('ai-provider-select').dispatchEvent({ type: 'change' });
      assert(idMap.get('ai-model-input').value === '', 'provider change must clear model');
      assert(idMap.get('ai-url-input').value === '', 'provider change must clear url');
      assert(idMap.get('ai-key-input').value === '', 'provider change must clear key');
      idMap.get('ai-key-input').value = 'sk-dummy-0001';
      idMap.get('ai-cfg-form').dispatchEvent({ type: 'submit', preventDefault(){} });
      await flush();
      const post1 = fetchCalls.filter(c => c.url === '/api/ai-tuner/config' && c.method === 'POST').pop();
      assert(post1.body.model === null && post1.body.base_url === null && post1.body.provider === 'openai', 'bad post1: ' + JSON.stringify(post1.body));
      assert(idMap.get('ai-model-input').value === 'gpt-4o-mini', 'response model not synced');
      assert(idMap.get('ai-url-input').value === 'https://api.openai.com/v1', 'response url not synced');
      assert(idMap.get('ai-key-input').value === '', 'key input not cleared on success');

      // Error 422 clears key in finally and formats array detail
      failAiCfgOnce = true;
      idMap.get('ai-key-input').value = 'sk-dummy-err';
      idMap.get('ai-cfg-form').dispatchEvent({ type: 'submit', preventDefault(){} });
      await flush();
      assert(idMap.get('ai-key-input').value === '', 'key input not cleared on HTTP 422');
      const errTxt = idMap.get('ai-advisory-err').textContent;
      assert(errTxt.includes('body.base_url: invalid scheme') && !errTxt.includes('[object Object]'), 'bad 422 error text: ' + errTxt);

      // Offline omits api_key
      idMap.get('ai-provider-select').value = 'offline';
      idMap.get('ai-provider-select').dispatchEvent({ type: 'change' });
      idMap.get('ai-key-input').value = 'should-not-send';
      idMap.get('ai-cfg-form').dispatchEvent({ type: 'submit', preventDefault(){} });
      await flush();
      const postOff = fetchCalls.filter(c => c.url === '/api/ai-tuner/config' && c.method === 'POST').pop();
      assert(!('api_key' in postOff.body), 'offline must omit api_key');
      for (const [, v] of storage.entries()) assert(!v.includes('dummy') && !v.includes('should-not-send'), 'secret in localStorage');

      // Burn modal gating: checkbox, dynamic freeRAM drop, p15Blocked, exact 250 B
      idMap.get('btn-mt-burn').dispatchEvent({ type: 'click' });
      assert(idMap.get('btn-burn-confirm').disabled === true, 'burn disabled before checkbox');
      idMap.get('burn-modal-chk').checked = true;
      idMap.get('burn-modal-chk').dispatchEvent({ type: 'change' });
      assert(idMap.get('btn-burn-confirm').disabled === false, 'burn enabled at 600 B');
      curStatus.latest.free_ram_bytes = 249;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(idMap.get('btn-burn-confirm').disabled === true, 'burn disabled at 249 B');
      curStatus.latest.free_ram_bytes = 0;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(idMap.get('freeram-badge').className.includes('crit') && idMap.get('freeram-badge').textContent.includes('0 B'), '0 B must show crit');
      curStatus.latest.free_ram_bytes = 250;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(idMap.get('btn-burn-confirm').disabled === false, 'burn enabled at 250 B');
      idMap.get('btn-burn-confirm').dispatchEvent({ type: 'click' });
      await flush();
      const bcall = fetchCalls.find(c => c.url === '/api/tables/burn');
      assert(bcall && bcall.body.confirm === true && JSON.stringify(bcall.body.pages) === '[2,3]', 'bad burn payload');

      // Page 15 blocked in executeConfirmedBurn even if invoked programmatically
      curStatus.dirty_pages = [2, 15];
      curStatus.ecu_signature = 'Speeduino 2025.01.6';
      curStatus.multitable.page15_writable = false;
      curStatus.latest.free_ram_bytes = 500;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(idMap.get('fw-alert-banner').className.includes('warn'), '2025.01.6 banner should be warn');
      idMap.get('btn-mt-burn').dispatchEvent({ type: 'click' });
      idMap.get('burn-modal-chk').checked = true;
      const burnsBefore = fetchCalls.filter(c => c.url === '/api/tables/burn').length;
      idMap.get('btn-burn-confirm').dispatchEvent({ type: 'click' });
      await flush();
      assert(fetchCalls.filter(c => c.url === '/api/tables/burn').length === burnsBefore, 'p15Blocked must stop burn POST');
      idMap.get('btn-burn-cancel').dispatchEvent({ type: 'click' });

      // Inline bounds: unloaded ign + WOT 28 deg cap
      const editsBefore = fetchCalls.filter(c => c.url === '/api/tables/edit-cell').length;
      curStatus.multitable.ign_loaded = false;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      window.M52Cockpit.layout.focusCell('ign', 15, 10, false);
      idMap.get('ign-sel-val').value = '20';
      idMap.get('ign-btn-set').dispatchEvent({ type: 'click' });
      assert(fetchCalls.filter(c => c.url === '/api/tables/edit-cell').length === editsBefore, 'unloaded ign must block POST');
      curStatus.multitable.ign_loaded = true;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      idMap.get('ign-sel-val').value = '35';
      idMap.get('ign-btn-set').dispatchEvent({ type: 'click' });
      assert(fetchCalls.filter(c => c.url === '/api/tables/edit-cell').length === editsBefore, 'WOT >28 must block POST');

      // R2-2: default audio mode is calm 'beeps'; opt-in 'radio' speaks tailored RPM coaching, never speaks on ram_applied
      assert(window.M52Cockpit.audio.getState().mode === 'beeps', 'default audio mode must be calm beeps');
      window.M52Cockpit.audio.setMode('radio');
      spoken.length = 0;
      nowVal += 30000;
      curStatus.missions.current_sector = 3;
      curStatus.missions.target_zone.target_rpm = 3200;
      curStatus.missions.target_zone.target_gear = '3ª';
      curStatus.missions.target_zone.hold_seconds = 10;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(spoken.some(s => s.includes('3200 RPM') && s.includes('10 segundos')), 'R2-2 missing RPM coaching: ' + JSON.stringify(spoken));

      // Verify ram_applied does NOT spam TTS even in 'radio' mode
      spoken.length = 0;
      window.dispatchEvent(new CustomEvent('cockpit:mission-event', { detail: { kind: 'ram_applied', sectorId: 3, payload: { table_id: 've' } } }));
      assert(spoken.length === 0, 'ram_applied must NOT trigger noisy TTS: ' + JSON.stringify(spoken));

      // R2-3: persistence_change carries status alongside to (standalone event works)
      let lastPersEvt = null;
      window.addEventListener('cockpit:mission-event', ev => { if (ev.detail && ev.detail.kind === 'persistence_change') lastPersEvt = ev.detail; });
      curStatus.missions.persistence = { status: 'debug_active', apply_cycles: 3, stuck_cell: { load_idx: 2, rpm_idx: 4, load_bin: 30, rpm_bin: 2000, stuck_sec: 15 } };
      curStatus.missions.root_causes = [{ code: 'ego_saturated', severity: 'high', title: 'EGO saturado' }];
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(lastPersEvt && lastPersEvt.payload.status === 'debug_active' && lastPersEvt.payload.to === 'debug_active', 'R2-3 persistence payload missing status');
      // Standalone persistence_change directly to audio after reset
      nowVal += 30000;
      spoken.length = 0;
      window.dispatchEvent(new CustomEvent('cockpit:mission-event', { detail: { kind: 'persistence_change', sectorId: 3, payload: { from: 'debug_active', to: 'tracking', status: 'tracking', root_causes: [] } } }));
      window.dispatchEvent(new CustomEvent('cockpit:mission-event', { detail: { kind: 'persistence_change', sectorId: 3, payload: { from: 'tracking', to: 'debug_active', status: 'debug_active', root_causes: [{ title: 'Vazamento' }] } } }));
      assert(spoken.some(s => s.includes('Vazamento')), 'R2-3 standalone persistence_change not spoken: ' + JSON.stringify(spoken));

      // Audio mute safety override + bounded queue (<= 4)
      window.M52Cockpit.audio.setMode('mute');
      curStatus.alerts.overheat_critical = true;
      curStatus.latest.clt = 105;
      lastWs.onmessage({ data: JSON.stringify(curStatus) });
      assert(!idMap.get('audio-safety-override-badge').classList.contains('hidden'), 'override badge must show when muted + critical');
      assert(idMap.get('audio-radio-caption').textContent.includes('105'), 'caption must show critical CLT while muted');
      window.M52Cockpit.audio.setMode('radio');
      for (let i = 0; i < 80; i++) window.M52Cockpit.audio.speak('msg ' + i, 'P3', 'k_' + i);
      assert(window.M52Cockpit.audio.getState().queueLength <= 4, 'audio queue exceeded 4');
    } catch (e) {
      printerr(e + '\n' + (e.stack || ''));
      exitCode = 1;
    } finally {
      loop.quit();
    }
  })();
  return GLib.SOURCE_REMOVE;
});
loop.run();
if (exitCode !== 0) system.exit(exitCode);
"""
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "cfg.json"
            js_p = Path(td) / "harness.js"
            cfg_p.write_text(json.dumps({
                "html": str(static_dir / "index.html"),
                "motion": str(static_dir / "telemetry_motion.js"),
                "audio": str(static_dir / "race_engineer_audio.js"),
                "layout": str(static_dir / "layout_manager.js"),
                "status": real_status,
            }), encoding="utf-8")
            js_p.write_text(harness, encoding="utf-8")
            res = subprocess.run([gjs_bin, str(js_p), str(cfg_p)], capture_output=True, text=True, timeout=15)
            assert res.returncode == 0, f"gjs integrated harness failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}"
        ran_gjs = True

    print(f"[PASS] C2-T5: Classic IIFE syntax/strict/no-ESM (node={ran_node}, gjs_runtime={ran_gjs})")


def test_c2_t6_e2e_api_status_and_frontend_contract() -> None:
    import time

    with TestClient(app) as tc:
        try:
            assert controller.connected is False
            ports = tc.get("/api/ports").json()
            assert isinstance(ports.get("ports"), list)

            r_conn = tc.post("/api/connect", json={"port": "sim://m52"})
            assert r_conn.status_code == 200
            st = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                cand = tc.get("/api/status").json()
                if cand.get("connected") and cand.get("latest") is not None:
                    st = cand
                    break
                time.sleep(0.05)
            assert st is not None, "Timed out waiting for sim://m52 telemetry sample"

            # Verify every JSON key path read by layout_manager.js, telemetry_motion.js, race_engineer_audio.js
            for k in (
                "connected", "mode", "auto_burn", "ecu_signature", "dirty_pages", "ram_write_count",
                "burn_count", "snapshot_count", "pending_changes", "recent_changes", "transcript",
                "rpm_bins", "load_bins", "current_ve_table", "proposed_ve_table", "base_ve_table",
                "sample_cnt", "active_cell", "tuned_cells", "total_cells", "itb_switchpoints",
                "live_auto_apply", "live_auto_tables", "voice_enabled", "alerts", "limits",
                "latest", "multitable", "missions", "ai_tuner", "tcp_proxy",
            ):
                assert k in st, f"/api/status missing key {k}"
            assert st["auto_burn"] is False
            for k in (
                "rpm", "afr", "afr_target", "map_kpa", "baro_kpa", "clt", "iat", "battery_v",
                "pw_ms", "vvt_duty", "m52_itb_load", "load", "ve_current", "advance_deg",
                "knock_active", "knock_count", "m52_xtau_corr_pct", "m52_status_flags",
                "tps", "free_ram_bytes", "has_sync", "dfco_active",
            ):
                assert k in st["latest"], f"latest missing key {k}"
            for k in (
                "overheat_critical", "overheat", "low_batt", "high_batt", "low_ram",
                "lean_danger", "hard_limit", "soft_limit", "reset_prevent_warning", "cutoff_suppressed",
            ):
                assert k in st["alerts"], f"alerts missing key {k}"
            mt = st["multitable"]
            for k in ("ign_loaded", "vvt_loaded", "page15_writable", "page15_note", "tables", "ign", "vvt", "page15"):
                assert k in mt, f"multitable missing key {k}"
            assert "config" in st["ai_tuner"]

            ms = st["missions"]
            for k in ("current_sector", "sector_title", "sectors", "target_zone", "active_cell", "gamification", "persistence", "koeo_checks", "criteria", "root_causes"):
                assert k in ms, f"missions missing key {k}"
            assert len(ms["sectors"]) == 8

            # AI config exact payload shape for all 4 providers (model=None, base_url=None)
            expected_defaults = {
                "offline": ("m52-deterministic-v6", ""),
                "ollama": ("qwen2.5:7b", "http://127.0.0.1:11434"),
                "gemini": ("gemini-2.5-flash", "https://generativelanguage.googleapis.com"),
                "openai": ("gpt-4o-mini", "https://api.openai.com/v1"),
            }
            for prov, (exp_m, exp_u) in expected_defaults.items():
                rc = tc.post("/api/ai-tuner/config", json={"provider": prov, "model": None, "base_url": None})
                assert rc.status_code == 200, f"AI config {prov} failed: {rc.text}"
                body = rc.json()
                assert body["model"] == exp_m and body["base_url"] == exp_u and body["api_key_configured"] is False
            tc.post("/api/ai-tuner/config", json={"provider": "offline", "model": None, "base_url": None})

            # AI advise exact payload shape
            ra = tc.post("/api/ai-tuner/advise", json={"question": None, "include_llm": True})
            assert ra.status_code == 200
            adv = ra.json()
            assert adv["burn_allowed"] is False
            for k in ("provider", "safety_status", "summary", "driver_instruction", "safety_warnings", "proposed_actions", "llm_fallback_used", "llm_error"):
                assert k in adv, f"advise missing key {k}"

            # Mission & burn & edit-cell exact payload shapes
            assert tc.post("/api/missions/select-sector", json={"sector_id": 2}).status_code == 200
            assert tc.post("/api/missions/select-sector", json={"sector_id": "2"}).status_code == 422
            assert tc.post("/api/missions/reset-sector", json={}).status_code == 200
            assert tc.post("/api/missions/reset-all", json={}).status_code == 200
            rk = tc.post("/api/missions/ack-koeo", json={"confirm_sensors": True})
            assert rk.status_code in (200, 409), f"ack-koeo unexpected {rk.status_code}: {rk.text}"
            assert tc.post("/api/missions/ack-koeo", json={"confirm_sensors": "true"}).status_code == 422

            # Burn refused in Mode 1 (passive) and strict confirm in Mode 2
            tc.post("/api/mode", json={"mode": 1})
            assert tc.post("/api/ve/burn", json={"confirm": True}).status_code == 400
            assert tc.post("/api/tables/burn", json={"confirm": True, "pages": [2]}).status_code == 400
            tc.post("/api/mode", json={"mode": 2})
            assert tc.post("/api/ve/burn", json={"confirm": "true"}).status_code == 400
            assert tc.post("/api/tables/burn", json={"confirm": 1, "pages": [2]}).status_code == 400
            assert tc.post("/api/tables/burn", json={"confirm": True, "pages": ["2"]}).status_code == 422

            # Edit cell exact payload shapes + undo cleanup
            cur_ve = st["current_ve_table"][0][0]
            new_ve = cur_ve + 1 if cur_ve < 250 else cur_ve - 1
            re_ve = tc.post("/api/tables/edit-cell", json={"table_id": "ve", "li": 0, "ri": 0, "value": new_ve})
            assert re_ve.status_code == 200, f"edit-cell ve failed: {re_ve.text}"
            assert tc.post("/api/tables/undo", json={}).status_code == 200
        finally:
            controller.ai_brain.history.clear()
            tc.post("/api/ai-tuner/config", json={"provider": "offline", "model": None, "base_url": None})
            tc.post("/api/missions/reset-all", json={})
            tc.post("/api/mode", json={"mode": 2})
            tc.post("/api/disconnect", json={})
    print("[PASS] C2-T6: E2E sim://m52 /api/status, AI config/advise, missions, strict burn & edit-cell contracts")


# =============================================================================
# Wave C4 (W19+W20): Release .hex/.patch, Preflight Gatekeeper & KOEO Checklist
# NOTE: NEVER invoke scripts/preflight_car_check.py without --skip-gates here
#       (anti-recursion: Gate 3 runs this suite).
# =============================================================================

def test_c4_t1_hex_manifest_mirrors_and_sram_baseline() -> None:
    import hashlib
    import json
    import scripts.preflight_car_check as pf

    def sha256(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    dist_dir = ROOT_DIR / "dist"
    hex_files = sorted(dist_dir.glob("*.hex"))
    assert len(hex_files) == 1 and hex_files[0].name == pf.HEX_FILENAME, (
        f"Expected sole .hex {pf.HEX_FILENAME} in dist/, got {[p.name for p in hex_files]}"
    )
    dist_hex_sha = sha256(hex_files[0])

    build_hex = ROOT_DIR / pf.BUILD_HEX_REL
    if build_hex.is_file():
        assert sha256(build_hex) == dist_hex_sha, "dist .hex != .pio build firmware.hex"

    manifest_path = ROOT_DIR / pf.MANIFEST_REL
    manifest_errs = pf.verify_release_sha256(manifest_path, root=ROOT_DIR)
    assert manifest_errs == [], f"Manifest errors: {manifest_errs}"

    entries = {}
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, rel = line.split("  ", 1)
        assert rel not in entries, f"Duplicate manifest entry: {rel}"
        entries[rel] = digest
    assert set(entries.keys()) == set(pf.RELEASE_MANIFEST_FILES), (
        f"Manifest set mismatch: {sorted(entries.keys())} != {sorted(pf.RELEASE_MANIFEST_FILES)}"
    )
    assert entries[f"dist/{pf.HEX_FILENAME}"] == dist_hex_sha

    for a_rel, b_rel in pf.MIRROR_PAIRS:
        pa, pb = ROOT_DIR / a_rel, ROOT_DIR / b_rel
        assert pa.is_file() and pb.is_file(), f"Missing mirror: {a_rel} <-> {b_rel}"
        assert pa.read_bytes() == pb.read_bytes(), f"Mirror drift: {a_rel} != {b_rel}"

    baseline_path = ROOT_DIR / pf.BASELINE_REL
    base_errs, metrics = pf.validate_memory_baseline(baseline_path, expected_hex_sha=dist_hex_sha)
    assert base_errs == [], f"Baseline validation errors: {base_errs}"
    doc = json.loads(baseline_path.read_text(encoding="utf-8"))
    limits, base = doc["limits"], doc["baseline"]
    assert doc["total_sram_bytes"] == 8192
    assert limits["max_sram_bytes"] == 7520
    assert limits["min_free_sram_bytes"] == 672
    assert limits["max_m52_state_bytes"] == 32
    assert limits["max_flash_bytes"] == 228556
    assert 0 <= base["sram_bytes"] <= 7520
    assert base["free_sram_bytes"] >= 672
    assert base["sram_bytes"] + base["free_sram_bytes"] == 8192
    assert 0 <= base["m52_state_bytes"] <= 32
    assert 0 <= base["flash_bytes"] <= 228556
    assert base["hex_sha256"] == dist_hex_sha == metrics["hex_sha256"]
    print("[PASS] C4-T1: sole .hex SHA-256, 7-entry manifest, 5 mirror pairs & Option-A SRAM baseline")


def test_c4_t2_patch_roundtrip_and_upstream_cleanliness() -> None:
    import hashlib
    import shutil
    import subprocess
    import tempfile
    import scripts.preflight_car_check as pf

    def sha256(p: Path) -> str:
        return hashlib.sha256(p.read_bytes()).hexdigest()

    patch_path = ROOT_DIR / pf.PATCH_REL
    assert patch_path.is_file()
    raw = patch_path.read_bytes()
    assert b"-build_type = debug+build_type = debug" not in raw
    lines = raw.decode("latin-1").splitlines()
    found_files = []
    for i in range(len(lines) - 1):
        if lines[i].startswith("--- speeduino-m52-adv/") and lines[i + 1].startswith("+++ speeduino-m52-adv/"):
            found_files.append(lines[i + 1][len("+++ speeduino-m52-adv/"):].split("\t", 1)[0])
    assert len(found_files) == len(pf.UPSTREAM_14_FILES) and set(found_files) == set(pf.UPSTREAM_14_FILES), (
        f"Patch file list mismatch: {found_files}"
    )

    before_shas = {rel: sha256(ROOT_DIR / "speeduino-m52-adv" / rel) for rel in pf.UPSTREAM_14_FILES}
    chk = pf.check_patch_roundtrip(ROOT_DIR)
    assert chk["status"] == "PASS", f"check_patch_roundtrip failed: {chk}"

    if shutil.which("patch") is not None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            for rel in pf.UPSTREAM_14_FILES:
                dst = td_p / "speeduino-m52-adv" / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT_DIR / "speeduino-m52-adv" / rel, dst)

            rev = subprocess.run(
                ["patch", "-p0", "-R", "--batch", "--fuzz=0", "-i", str(patch_path)],
                cwd=str(td_p),
                capture_output=True,
                text=True,
            )
            assert rev.returncode == 0, f"Reverse patch failed:\n{rev.stdout}\n{rev.stderr}"
            for rel in pf.UPSTREAM_14_FILES:
                rev_bytes = (td_p / "speeduino-m52-adv" / rel).read_bytes()
                assert b"M52_ADV_FORK" not in rev_bytes, f"Leftover M52_ADV_FORK in reversed {rel}"
            assert b"m52_pazi88_mega2560" not in (td_p / "speeduino-m52-adv/platformio.ini").read_bytes()

            if shutil.which("git") is not None:
                has_base = subprocess.run(
                    ["git", "cat-file", "-e", "a088eff^{commit}"],
                    cwd=str(ROOT_DIR),
                    capture_output=True,
                )
                if has_base.returncode == 0:
                    for rel in ("speeduino/board_avr2560.cpp", "speeduino/comms.cpp", "speeduino/utilities.cpp"):
                        ref = subprocess.run(
                            ["git", "show", f"a088eff:speeduino-m52-adv/{rel}"],
                            cwd=str(ROOT_DIR),
                            capture_output=True,
                        )
                        assert ref.returncode == 0
                        assert (td_p / "speeduino-m52-adv" / rel).read_bytes() == ref.stdout, (
                            f"Reversed {rel} differs from a088eff upstream snapshot"
                        )

            fwd = subprocess.run(
                ["patch", "-p0", "--forward", "--batch", "--fuzz=0", "-i", str(patch_path)],
                cwd=str(td_p),
                capture_output=True,
                text=True,
            )
            assert fwd.returncode == 0, f"Forward patch failed:\n{fwd.stdout}\n{fwd.stderr}"
            assert list(td_p.rglob("*.rej")) == [], "Unexpected .rej files after patch round-trip"
            assert list(td_p.rglob("*.orig")) == [], "Unexpected .orig files after patch round-trip"
            for rel in pf.UPSTREAM_14_FILES:
                assert sha256(td_p / "speeduino-m52-adv" / rel) == before_shas[rel], (
                    f"Reapplied {rel} SHA-256 mismatch"
                )

    after_shas = {rel: sha256(ROOT_DIR / "speeduino-m52-adv" / rel) for rel in pf.UPSTREAM_14_FILES}
    assert after_shas == before_shas, "Repo files mutated by patch round-trip check"
    print("[PASS] C4-T2: 14-file patch reverse/reapply round-trip (--fuzz=0, 0 .rej, upstream clean)")


def test_c4_t3_preflight_cli_positive_and_koeo_print() -> None:
    import ast
    import json
    import subprocess
    import scripts.preflight_car_check as pf

    script = ROOT_DIR / "scripts/preflight_car_check.py"
    tree = ast.parse(script.read_text(encoding="utf-8"))
    forbidden_roots = {
        "serial", "pyserial", "socket", "urllib", "http", "httpx",
        "requests", "aiohttp", "ftplib", "smtplib", "ssl", "dulwich",
    }
    imported_roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".", 1)[0])
    assert imported_roots.isdisjoint(forbidden_roots), (
        f"Forbidden imports in preflight_car_check.py: {sorted(imported_roots & forbidden_roots)}"
    )
    if hasattr(sys, "stdlib_module_names"):
        non_stdlib = imported_roots - set(sys.stdlib_module_names)
        assert not non_stdlib, f"Non-stdlib imports in preflight_car_check.py: {sorted(non_stdlib)}"

    pythons = [sys.executable]
    sys_py = Path("/usr/bin/python3")
    if sys_py.is_file() and str(sys_py.resolve()) != str(Path(sys.executable).resolve()):
        pythons.append(str(sys_py))

    expected_pass = {
        "release_artifacts",
        "patch_roundtrip",
        "ini_signature_abi",
        "msq_safety_audit",
        "zero_trust_secrets",
        "koeo_checklist_doc",
    }
    expected_skip = {"hard_gates_1_to_4", "extra_chaos_tests"}

    for py in pythons:
        res = subprocess.run(
            [py, str(script), "--skip-gates", "--no-checklist", "--json"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, f"{py} --skip-gates failed (rc={res.returncode}):\n{res.stdout}\n{res.stderr}"
        rep = json.loads(res.stdout)
        assert rep["ok"] is True
        assert rep["release_ready"] is False
        assert rep["mode"] == "skip-gates"
        assert rep["errors"] == []
        by_id = {c["id"]: c["status"] for c in rep["checks"]}
        assert set(by_id.keys()) == expected_pass | expected_skip
        for cid in expected_pass:
            assert by_id[cid] == "PASS", f"{py}: check {cid} != PASS ({rep})"
        for cid in expected_skip:
            assert by_id[cid] == "SKIP", f"{py}: check {cid} != SKIP ({rep})"

    txt_res = subprocess.run(
        [sys.executable, str(script), "--skip-gates", "--no-checklist"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert txt_res.returncode == 0
    assert pf.RELEASE_BANNER not in txt_res.stdout
    assert "LIBERADO PARA FLASH NO CARRO" not in txt_res.stdout
    assert "PRE-VOO PARCIAL OK" in txt_res.stdout

    koeo_res = subprocess.run(
        [sys.executable, str(script), "--print-koeo-only"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert koeo_res.returncode == 0
    out_l = koeo_res.stdout.lower()
    assert "bobina" in out_l and "#18" in koeo_res.stdout
    assert "100" in koeo_res.stdout and "103" in koeo_res.stdout
    print("[PASS] C4-T3: preflight CLI (--skip-gates JSON/text, --print-koeo-only) & stdlib-only AST")


def test_c4_t4_preflight_fail_closed_negatives() -> None:
    import json
    import re
    import shutil
    import tempfile
    import xml.etree.ElementTree as ET
    import scripts.preflight_car_check as pf

    stage_a = ROOT_DIR / "dist/M52_StageA_ReadyToRun.msq"
    orig_msq = stage_a.read_text(encoding="utf-8")
    ok_errs, ok_warns = pf.audit_msq_file(stage_a, profile="stage_a")
    assert ok_errs == [], f"Unexpected StageA audit errors: {ok_errs}"
    if '<constant name="fanEnable">"Off"</constant>' in orig_msq:
        assert any("FAN_DISABLED_CLT_AUDIT" in w for w in ok_warns)

    def replace_const(xml_text: str, name: str, new_val: str) -> str:
        pat = re.compile(rf'(<constant\b[^>]*\bname="{re.escape(name)}"[^>]*>)(.*?)(</constant>)', re.S)
        out, n = pat.subn(lambda m: f"{m.group(1)}{new_val}{m.group(3)}", xml_text, count=1)
        assert n == 1, f"Constant {name} not found in StageA MSQ"
        return out

    # Locate a row index in StageA with load bin >= 85
    tree = ET.fromstring(orig_msq.encode("utf-8"))
    consts = {
        el.attrib["name"]: (el.text or "").strip()
        for el in tree.iter()
        if el.tag.split("}")[-1] == "constant" and "name" in el.attrib
    }
    bins = [float(x) for x in (consts.get("mapBins1") or consts["ignLoadBins"]).split()]
    high_row = next(r for r, b in enumerate(bins) if b >= 85.0)
    adv_vals = consts["advTable1"].split()
    assert len(adv_vals) == 256
    adv_vals[high_row * 16 + 8] = "31.0"
    mutated_adv = "\n" + "\n".join(
        " ".join(adv_vals[r * 16:(r + 1) * 16]) for r in range(16)
    ) + "\n"

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)

        # (a) engineProtectType = "Spark Only"
        p_a = td_p / "spark_only.msq"
        p_a.write_text(replace_const(orig_msq, "engineProtectType", '"Spark Only"'), encoding="utf-8")
        errs_a, _ = pf.audit_msq_file(p_a, profile="stage_a")
        assert any("engineProtectType" in e for e in errs_a), f"Spark Only not rejected: {errs_a}"

        # (b) advTable1 > 28 deg at load >= 85%
        p_b = td_p / "adv_hot.msq"
        p_b.write_text(replace_const(orig_msq, "advTable1", mutated_adv), encoding="utf-8")
        errs_b, _ = pf.audit_msq_file(p_b, profile="stage_a")
        assert any("advTable1" in e and "28.0" in e for e in errs_b), f"advTable1 31 deg not rejected: {errs_b}"

        # (c) SoftRevLim = 7000
        p_c = td_p / "soft_rev.msq"
        p_c.write_text(replace_const(orig_msq, "SoftRevLim", "7000.0"), encoding="utf-8")
        errs_c, _ = pf.audit_msq_file(p_c, profile="stage_a")
        assert any("SoftRevLim" in e for e in errs_c), f"SoftRevLim=7000 not rejected: {errs_c}"

        # (d) RELEASE_SHA256.txt tampering (flipped digit, missing entry, path traversal, duplicate)
        orig_manifest_lines = (ROOT_DIR / pf.MANIFEST_REL).read_text(encoding="utf-8").splitlines()
        first = orig_manifest_lines[0]
        flipped_ch = "0" if first[0] != "0" else "1"
        m_flip = td_p / "m_flip.txt"
        m_flip.write_text("\n".join([flipped_ch + first[1:]] + orig_manifest_lines[1:]) + "\n", encoding="utf-8")
        assert pf.verify_release_sha256(m_flip, root=ROOT_DIR), "Flipped SHA-256 digit not rejected"

        m_miss = td_p / "m_miss.txt"
        m_miss.write_text("\n".join(orig_manifest_lines[:-1]) + "\n", encoding="utf-8")
        assert pf.verify_release_sha256(m_miss, root=ROOT_DIR), "Missing manifest entry not rejected"

        m_trav = td_p / "m_trav.txt"
        m_trav.write_text(
            "\n".join(orig_manifest_lines + ["0" * 64 + "  ../etc/passwd"]) + "\n",
            encoding="utf-8",
        )
        assert pf.verify_release_sha256(m_trav, root=ROOT_DIR), "Path traversal in manifest not rejected"

        m_dup = td_p / "m_dup.txt"
        m_dup.write_text("\n".join(orig_manifest_lines + [first]) + "\n", encoding="utf-8")
        assert pf.verify_release_sha256(m_dup, root=ROOT_DIR), "Duplicate manifest entry not rejected"

        # (e) memory_baseline.json tampering
        base_doc = json.loads((ROOT_DIR / pf.BASELINE_REL).read_text(encoding="utf-8"))
        for label, mutate in (
            ("max_sram_8000", lambda d: d["limits"].__setitem__("max_sram_bytes", 8000)),
            ("min_free_500", lambda d: d["limits"].__setitem__("min_free_sram_bytes", 500)),
            ("max_sram_bool", lambda d: d["limits"].__setitem__("max_sram_bytes", True)),
            ("sram_7600", lambda d: d["baseline"].update({"sram_bytes": 7600, "free_sram_bytes": 592})),
            ("sram_sum_bad", lambda d: d["baseline"].__setitem__("free_sram_bytes", 701)),
            ("hex_sha_bad", lambda d: d["baseline"].__setitem__("hex_sha256", "f" * 64)),
        ):
            mut = json.loads(json.dumps(base_doc))
            mutate(mut)
            bp = td_p / f"{label}.json"
            bp.write_text(json.dumps(mut), encoding="utf-8")
            b_errs, _ = pf.validate_memory_baseline(bp, expected_hex_sha=base_doc["baseline"]["hex_sha256"])
            assert b_errs, f"Baseline mutation '{label}' not rejected"

        # (f) Extra .hex and mirror drift in copied minimal root
        fake_root = td_p / "repo"
        needed = set(pf.RELEASE_MANIFEST_FILES) | {pf.BASELINE_REL, pf.MANIFEST_REL}
        for a, b in pf.MIRROR_PAIRS:
            needed.add(a)
            needed.add(b)
        for rel in needed:
            dst = fake_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT_DIR / rel, dst)

        clean_res, _ = pf.check_release_artifacts(fake_root, require_build_hex=False)
        assert clean_res["status"] == "PASS", f"Copied repo fixture unexpectedly failed: {clean_res}"

        extra_hex = fake_root / "dist/legacy_extra.hex"
        extra_hex.write_text(":00000001FF\n", encoding="ascii")
        extra_res, _ = pf.check_release_artifacts(fake_root, require_build_hex=False)
        assert extra_res["status"] == "FAIL", "Extra .hex in dist/ not rejected"
        assert any("exatamente 1 .hex" in e for e in extra_res["errors"])
        extra_hex.unlink()

        mirror_t = fake_root / "tunes/M52_StageA_All_Settings.msqpart"
        mirror_t.write_bytes(mirror_t.read_bytes() + b"\n")
        drift_res, _ = pf.check_release_artifacts(fake_root, require_build_hex=False)
        assert drift_res["status"] == "FAIL", "Mirror drift not rejected"
        assert any("Drift de espelho" in e for e in drift_res["errors"])
        shutil.copy2(ROOT_DIR / "tunes/M52_StageA_All_Settings.msqpart", mirror_t)

        # (g) R2 regression: NaN / Inf / -Inf must fail closed in _as_float, _as_float_list & audit_msq_file
        for bad_tok in ("NaN", "nan", "inf", "-inf", "Infinity", '"NaN"'):
            assert pf._as_float(bad_tok) is None, f"_as_float accepted {bad_tok!r}"
        assert pf._as_float("55.0") == 55.0
        for bad_list in ("1 2 NaN 4", "1 inf", "-inf 2", "1.0 +Infinity"):
            assert pf._as_float_list(bad_list) is None, f"_as_float_list accepted {bad_list!r}"

        for bad_dfco in ("NaN", "inf", "-inf"):
            p_dfco = td_p / f"dfco_{bad_dfco}.msq"
            p_dfco.write_text(replace_const(orig_msq, "dfcoMinCLT", bad_dfco), encoding="utf-8")
            e_dfco, _ = pf.audit_msq_file(p_dfco, profile="stage_a")
            assert any("dfcoMinCLT" in e for e in e_dfco), f"dfcoMinCLT={bad_dfco} not rejected: {e_dfco}"

        bins_name = "mapBins1" if "mapBins1" in consts else "ignLoadBins"
        bad_bins = consts[bins_name].split()
        bad_bins[15] = "NaN"
        hot_wot_adv = consts["advTable1"].split()
        hot_wot_adv[15 * 16 + 8] = "42.0"
        msq_nan_bin = replace_const(orig_msq, bins_name, "\n" + " ".join(bad_bins) + "\n")
        msq_nan_bin = replace_const(
            msq_nan_bin,
            "advTable1",
            "\n" + "\n".join(" ".join(hot_wot_adv[r * 16:(r + 1) * 16]) for r in range(16)) + "\n",
        )
        p_nan_bin = td_p / "nan_mapbin.msq"
        p_nan_bin.write_text(msq_nan_bin, encoding="utf-8")
        e_nan_bin, _ = pf.audit_msq_file(p_nan_bin, profile="stage_a")
        assert any("mapBins1" in e or "ignLoadBins" in e for e in e_nan_bin), (
            f"NaN {bins_name}[15] + 42 deg WOT not rejected: {e_nan_bin}"
        )

        nan_adv = consts["advTable1"].split()
        nan_adv[0] = "NaN"
        p_nan_adv = td_p / "nan_adv.msq"
        p_nan_adv.write_text(replace_const(orig_msq, "advTable1", " ".join(nan_adv)), encoding="utf-8")
        e_nan_adv, _ = pf.audit_msq_file(p_nan_adv, profile="stage_a")
        assert any("advTable1" in e for e in e_nan_adv), f"NaN advTable1 not rejected: {e_nan_adv}"

        inf_ve = consts["veTable"].split()
        inf_ve[0] = "inf"
        p_inf_ve = td_p / "inf_ve.msq"
        p_inf_ve.write_text(replace_const(orig_msq, "veTable", " ".join(inf_ve)), encoding="utf-8")
        e_inf_ve, _ = pf.audit_msq_file(p_inf_ve, profile="stage_a")
        assert any("veTable" in e for e in e_inf_ve), f"Inf veTable not rejected: {e_inf_ve}"

        nan_afr = consts["afrTable"].split()
        nan_afr[0] = "NaN"
        p_nan_afr = td_p / "nan_afr.msq"
        p_nan_afr.write_text(replace_const(orig_msq, "afrTable", " ".join(nan_afr)), encoding="utf-8")
        e_nan_afr, _ = pf.audit_msq_file(p_nan_afr, profile="stage_a")
        assert any("afrTable" in e for e in e_nan_afr), f"NaN afrTable not rejected: {e_nan_afr}"

        # (h) R2 regression: run_preflight runs check_hard_gates_1_to_4 BEFORE check_release_artifacts
        #     (blocks stale-firmware.hex TOCTOU & supports clean clones) while preserving report check order.
        from unittest import mock

        expected_order = [
            "release_artifacts",
            "patch_roundtrip",
            "ini_signature_abi",
            "msq_safety_audit",
            "hard_gates_1_to_4",
            "extra_chaos_tests",
            "zero_trust_secrets",
            "koeo_checklist_doc",
        ]
        real_check_rel = pf.check_release_artifacts

        def _ok_stub(cid: str):
            def _fn(*_a, **_kw):
                return {"id": cid, "status": "PASS", "details": "stub", "errors": [], "warnings": []}
            return _fn

        # Scenario 1: TOCTOU — stale firmware.hex matches dist before Gate 1, rebuilt differently during Gate 1
        build_hex = fake_root / pf.BUILD_HEX_REL
        build_hex.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(fake_root / "dist" / pf.HEX_FILENAME, build_hex)
        call_order = []
        seen_req_flag = []

        def _gate_mutate_hex(*_a, **_kw):
            call_order.append("hard_gates_1_to_4")
            build_hex.write_bytes(b":00000001FF\n")
            return {"id": "hard_gates_1_to_4", "status": "PASS", "details": "stub", "errors": [], "warnings": []}

        def _wrap_rel(root=pf.ROOT, require_build_hex=True):
            call_order.append("release_artifacts")
            seen_req_flag.append(require_build_hex)
            return real_check_rel(root=root, require_build_hex=require_build_hex)

        with (
            mock.patch.object(pf, "check_patch_roundtrip", _ok_stub("patch_roundtrip")),
            mock.patch.object(pf, "check_ini_signature_abi", _ok_stub("ini_signature_abi")),
            mock.patch.object(pf, "check_msq_safety_audit", _ok_stub("msq_safety_audit")),
            mock.patch.object(pf, "check_hard_gates_1_to_4", _gate_mutate_hex),
            mock.patch.object(pf, "check_release_artifacts", _wrap_rel),
            mock.patch.object(pf, "check_extra_chaos_tests", _ok_stub("extra_chaos_tests")),
            mock.patch.object(pf, "check_zero_trust_secrets", _ok_stub("zero_trust_secrets")),
            mock.patch.object(pf, "check_koeo_checklist_doc", _ok_stub("koeo_checklist_doc")),
        ):
            rep_toctou = pf.run_preflight(root=fake_root, skip_gates=False)

        assert call_order.index("hard_gates_1_to_4") < call_order.index("release_artifacts"), (
            f"Expected hard_gates_1_to_4 before release_artifacts, got {call_order}"
        )
        assert seen_req_flag == [True]
        assert [c["id"] for c in rep_toctou["checks"]] == expected_order
        assert rep_toctou["ok"] is False and rep_toctou["release_ready"] is False
        assert rep_toctou["checks"][0]["status"] == "FAIL"
        assert any("build firmware.hex" in e for e in rep_toctou["checks"][0]["errors"]), rep_toctou["checks"][0]

        # Scenario 2: Fresh clone — firmware.hex absent initially, produced by Gate 1 matching dist .hex
        build_hex.unlink()

        def _gate_create_matching_hex(*_a, **_kw):
            shutil.copy2(fake_root / "dist" / pf.HEX_FILENAME, build_hex)
            return {"id": "hard_gates_1_to_4", "status": "PASS", "details": "stub", "errors": [], "warnings": []}

        with (
            mock.patch.object(pf, "check_patch_roundtrip", _ok_stub("patch_roundtrip")),
            mock.patch.object(pf, "check_ini_signature_abi", _ok_stub("ini_signature_abi")),
            mock.patch.object(pf, "check_msq_safety_audit", _ok_stub("msq_safety_audit")),
            mock.patch.object(pf, "check_hard_gates_1_to_4", _gate_create_matching_hex),
            mock.patch.object(pf, "check_extra_chaos_tests", _ok_stub("extra_chaos_tests")),
            mock.patch.object(pf, "check_zero_trust_secrets", _ok_stub("zero_trust_secrets")),
            mock.patch.object(pf, "check_koeo_checklist_doc", _ok_stub("koeo_checklist_doc")),
        ):
            rep_clean = pf.run_preflight(root=fake_root, skip_gates=False)

        assert [c["id"] for c in rep_clean["checks"]] == expected_order
        assert rep_clean["ok"] is True and rep_clean["release_ready"] is True
        assert rep_clean["checks"][0]["status"] == "PASS"

    print("[PASS] C4-T4: preflight fail-closed negatives (MSQ, NaN/Inf, manifest, baseline, .hex/TOCTOU, mirrors)")


def test_c4_t5_zero_trust_allowlist_and_secret_blocking() -> None:
    import tempfile
    import scripts.git_stage_commit as gsc
    import scripts.preflight_car_check as pf

    # Assemble identifiers & synthetic secrets at runtime so this test file stays
    # clean even under strict allowlist-free regex checks (e.g. C2-T4).
    allow_sim = "m52" + "_pazi88_mega2560_sim_unittest"
    allow_stm = "m52" + "_pazi88_stm32f407_future"
    expected_allow = {allow_sim.encode("ascii"), allow_stm.encode("ascii")}
    assert set(gsc.ALLOWLISTED_IDENTIFIERS) == expected_allow
    assert set(pf.ALLOWLISTED_IDENTIFIERS) == expected_allow

    synthetic_secrets = {
        "m52_allow_suffix_leak": allow_sim + "_leak",
        "m52_generic": "m52" + "_" + "x" * 28,
        "ghp_classic": "ghp" + "_" + "a" * 24,
        "github_pat_fine": "github_pat" + "_" + "b" * 24,
        "gho_oauth": "gho" + "_" + "c" * 24,
        "tskey_auth": "tskey-" + "auth-" + "tok98765",
        "google_api_key": "AIza" + "A" * 35,
        "openai_sk": "sk" + "-" + "a" * 24,
        "private_key_hdr": "-----BEGIN " + "RSA " + "PRIVATE KEY-----",
    }

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)

        # (a) Allowlisted identifiers pass both scanners
        clean = td_p / "clean.txt"
        clean.write_text(f"env = {allow_sim}\nenv = {allow_stm}\n", encoding="utf-8")
        gsc._scan_for_secrets("clean.txt", clean)
        assert pf.scan_file_for_secrets(clean, "clean.txt") == []

        # (b) Every synthetic secret is blocked without leaking the secret in error text
        for name, secret in synthetic_secrets.items():
            fp = td_p / f"{name}.txt"
            fp.write_text(f"token = {secret}\n", encoding="utf-8")

            raised_msg = None
            try:
                gsc._scan_for_secrets(fp.name, fp)
            except RuntimeError as exc:
                raised_msg = str(exc)
            assert raised_msg is not None, f"git_stage_commit missed synthetic secret '{name}'"
            assert secret not in raised_msg, f"git_stage_commit leaked secret '{name}' in error message"

            hits = pf.scan_file_for_secrets(fp, fp.name)
            assert hits, f"preflight missed synthetic secret '{name}'"
            joined = "\n".join(hits)
            assert secret not in joined, f"preflight leaked secret '{name}' in error message"

        # (c) Allowlisted identifier followed by a real secret in the same file (finditer guard)
        co_secret = "m52" + "_" + "z" * 26
        co_fp = td_p / "cooccur.txt"
        co_fp.write_text(f"{allow_sim}\n{co_secret}\n", encoding="utf-8")
        try:
            gsc._scan_for_secrets("cooccur.txt", co_fp)
            raise AssertionError("git_stage_commit stopped after allowlisted match")
        except RuntimeError as exc:
            assert co_secret not in str(exc)
        co_hits = pf.scan_file_for_secrets(co_fp, "cooccur.txt")
        assert co_hits and co_secret not in "\n".join(co_hits)

        # (d) Forbidden filenames vs allowed example
        for bad in (".env", ".env.colab", ".env.local", "cert.pem", "priv.key", "ts_authkey.txt"):
            assert pf._is_forbidden_secret_file(bad), f"preflight allowed forbidden file {bad}"
            assert gsc._is_denied(bad), f"git_stage_commit allowed forbidden file {bad}"
        for good in (".env.colab.example", "README.md"):
            assert not pf._is_forbidden_secret_file(good), f"preflight denied {good}"
            assert not gsc._is_denied(good), f"git_stage_commit denied {good}"

        zt_root = td_p / "zt_repo"
        zt_root.mkdir()
        (zt_root / ".env.colab").write_text("X=1\n", encoding="utf-8")
        zt_res = pf.check_zero_trust_secrets(zt_root)
        assert zt_res["status"] == "FAIL", "check_zero_trust_secrets missed .env.colab"

    print("[PASS] C4-T5: exact Zero-Trust allowlist & 9 synthetic secret patterns blocked (no leak)")


def test_c4_t6_koeo_checklist_doc_completeness() -> None:
    import hashlib
    import tempfile
    import scripts.preflight_car_check as pf

    doc_path = ROOT_DIR / pf.KOEO_DOC_REL
    assert doc_path.is_file()
    res = pf.check_koeo_checklist_doc(ROOT_DIR)
    assert res["status"] == "PASS", f"KOEO checklist check failed: {res}"

    txt = doc_path.read_text(encoding="utf-8")
    for phase in range(7):
        assert f"FASE {phase}" in txt, f"Missing FASE {phase} in KOEO checklist"

    hex_sha = hashlib.sha256((ROOT_DIR / "dist" / pf.HEX_FILENAME).read_bytes()).hexdigest()
    for required in (
        "bobinas COP",
        "#18",
        "2025.01.7",
        "ochBlockSize = 134",
        "TPS 240/45",
        "Baro 91/92",
        "60-2",
        "100 °C",
        "103 °C",
        "auto_burn = False",
        "pinFan = 47",
        hex_sha,
    ):
        assert required in txt, f"Missing '{required}' in {pf.KOEO_DOC_REL}"

    # Negative: missing critical marker fails check_koeo_checklist_doc
    with tempfile.TemporaryDirectory() as td:
        td_doc = Path(td) / pf.KOEO_DOC_REL
        td_doc.parent.mkdir(parents=True, exist_ok=True)
        td_doc.write_text(txt.replace("#18", "FUSE_REMOVED"), encoding="utf-8")
        bad_res = pf.check_koeo_checklist_doc(Path(td))
        assert bad_res["status"] == "FAIL", "KOEO checklist check accepted doc missing #18"

    print("[PASS] C4-T6: docs/KOEO_ZERO_STIM_CHECKLIST.md completeness & negative check")


def test_v61_guided_sim_autotuner_scope_and_roi() -> None:
    import asyncio
    import json
    import shutil
    import subprocess
    import tempfile
    import time
    from fastapi.testclient import TestClient

    from copilot.m52_copilot_engine import EngineConfig, M52TunerCoPilot, TelemetrySample
    from copilot.speeduino_protocol import SimulatedSpeeduinoECU, SpeeduinoCRCClient
    from copilot.web_app import app, controller

    # 1) Guided simulator end-to-end progression across ALL 7 sectors (0 -> 7)
    sim = SimulatedSpeeduinoECU(scenario="guided_autotune_fast")
    cli = SpeeduinoCRCClient(port="sim://m52-guided-fast", sim_ecu=sim)
    cli.open()
    _, prod = cli.ping_signature()
    ve, rpm_b, load_b = cli.read_ve_page()
    ign, ign_r, ign_l = cli.read_ign_page()
    vvt, vvt_r, vvt_l = cli.read_vvt_page()
    p15 = cli.read_m52_page15()

    cp = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=False)
    cp.load_ve_table(ve, rpm_bins=rpm_b, load_bins=load_b)
    cp.multitable.load_tables(
        page15_cfg=p15,
        page15_writable=True,
        ign_table=ign,
        ign_rpm_bins=[float(x) for x in ign_r],
        ign_load_bins=ign_l,
        vvt_table=vvt,
        vvt_rpm_bins=[float(x) for x in vvt_r],
        vvt_load_bins=vvt_l,
    )
    cp.set_ecu_meta(prod, True)

    t = 0.0
    last_apply_t = -10.0
    ram_writes = 0
    seen_sectors = set()
    lean_danger_seen = False
    for _ in range(2000):
        t += 0.15
        msnap = cp.missions.snapshot_state(cp)
        seen_sectors.add(msnap["current_sector"])
        if msnap["current_sector"] == 7:
            break
        sim.update_guided_state(msnap, sim_t=t)
        s = cli.read_live_data(t)
        cp.process_sample(s)
        if cp._last_lean_danger:
            lean_danger_seen = True
        if t - last_apply_t >= 1.5:
            target_ve, changes, _ = cp.compute_target_ve_table()
            if changes:
                cli.write_ve_table_ram(target_ve)
                cp.apply_ve_to_local_state(target_ve, label="Auto-RAM VE", reset_validation=False)
                ram_writes += 1
            last_apply_t = t

    final_snap = cp.missions.snapshot_state(cp)
    assert final_snap["current_sector"] == 7, f"Expected Sector 7, got {final_snap['current_sector']}"
    assert final_snap["final_checklist"]["all_sectors_complete"] is True
    assert final_snap["final_checklist"]["auto_burn"] is False
    assert seen_sectors == {0, 1, 2, 3, 4, 5, 6, 7}, f"Missing sectors: {seen_sectors}"
    assert ram_writes >= 5, f"Expected real VE RAM updates in guided sim, got {ram_writes}"
    assert sim.burn_count == 0, "Guided sim must NEVER auto-burn EEPROM"
    assert lean_danger_seen is False, "Guided safe demo must not trigger lean_danger"
    cli.close()

    # 2) WebApp API: /api/ports profiles, Auto-Tuner OFF by default on classic connect,
    #    ON on guided connect, granular tuning_targets enforcement, and interactive focus-cell ROI
    with TestClient(app) as client:
        r_ports = client.get("/api/ports")
        assert r_ports.status_code == 200
        devs = [p["device"] for p in r_ports.json()["ports"]]
        assert "sim://m52-guided" in devs
        assert "sim://m52-guided-fast" in devs
        assert "sim://m52" in devs

        # Classic sim://m52 connects in Monitoring Mode (Auto-Tuner OFF, Live Auto-Apply OFF)
        r_conn = client.post("/api/connect", json={"port": "sim://m52"})
        assert r_conn.status_code == 200
        st = r_conn.json()["status"]
        assert st["autotuner_enabled"] is False, "Connect on classic/real ECU must start with Auto-Tuner OFF"
        assert st["live_auto_apply"] is False
        assert st["auto_burn"] is False

        # Invalid preset / target rejected (400)
        assert client.post("/api/autotuner/config", json={"preset": "nope"}).status_code == 400
        assert client.post("/api/autotuner/config", json={"targets": ["bad_map"]}).status_code == 400

        # Granular target isolation: select ONLY xtau -> VE, Ign, VANOS, and ITB Switch must NOT be written
        r_cfg = client.post(
            "/api/autotuner/config",
            json={"preset": "xtau_only", "enabled": True, "live_auto_apply": True},
        )
        assert r_cfg.status_code == 200
        cfg_d = r_cfg.json()
        assert cfg_d["autotuner_enabled"] is True
        assert cfg_d["live_auto_apply"] is True
        assert cfg_d["tuning_targets"] == ["xtau"]

        with controller._state_lock:
            sim_ecu = controller.client.sim_ecu
            assert sim_ecu is not None
            before_ve = bytes(sim_ecu.page2_ram)
            before_ign = bytes(sim_ecu.page3_ram)
            before_vvt = bytes(sim_ecu.page7_ram)
            before_itb = list(controller.copilot.multitable.page15_cfg.itb_switch_tps_pct)
            # Inject pending observations across VE, Ign, ITB Switch AND X-Tau simultaneously
            controller.copilot.sample_cnt[4][4] = 25
            controller.copilot.weight_sum[4][4] = 25.0
            controller.copilot.ratio_wsum[4][4] = 25.0 * 1.06
            controller.copilot.multitable.ign_knock_hits[8][8] = 3
            for _ in range(12):
                controller.copilot.multitable.itb_hits[2].append(28.0)
                controller.copilot.multitable.xtau_clt_tipin[2].append(1.2)
            controller.copilot.last_sample = TelemetrySample(
                t_sec=10.0, rpm=3000.0, map_kpa=60.0, baro_kpa=92.0, tps=18.0,
                afr=14.7, afr_target=14.7, clt=85.0, iat=33.0, load=50.0,
                ve_current=60.0, pw_ms=4.0, free_ram_bytes=700, has_sync=True,
            )
            controller._last_sample_mono = time.monotonic()

        writes = asyncio.run(controller._run_live_auto_apply_tick(force=True))
        assert writes == 1, f"Expected exactly 1 RAM write (Page 15 xtau only), got {writes}"
        with controller._state_lock:
            assert bytes(sim_ecu.page2_ram) == before_ve, "VE Page 2 must NOT be touched when only xtau is selected"
            assert bytes(sim_ecu.page3_ram) == before_ign, "Ign Page 3 must NOT be touched when only xtau is selected"
            assert bytes(sim_ecu.page7_ram) == before_vvt, "VVT Page 7 must NOT be touched when only xtau is selected"
            assert list(controller.copilot.multitable.page15_cfg.itb_switch_tps_pct) == before_itb, (
                "ITB Switchpoint must NOT be modified when only xtau is selected"
            )
            assert 15 in controller.dirty_pages and 2 not in controller.dirty_pages and 3 not in controller.dirty_pages

        # Turning Auto-Tuner OFF immediately disables live_auto_apply too
        r_off = client.post("/api/autotuner/config", json={"enabled": False})
        assert r_off.status_code == 200
        assert r_off.json()["autotuner_enabled"] is False
        assert r_off.json()["live_auto_apply"] is False

        # Preset monitor_only clears targets and forces OFF
        r_mon = client.post("/api/autotuner/config", json={"preset": "monitor_only"})
        assert r_mon.status_code == 200
        assert r_mon.json()["tuning_targets"] == []
        assert r_mon.json()["autotuner_enabled"] is False

        # Interactive ROI & Click-to-Guide (focus-cell) + guided sim steering
        r_g = client.post("/api/connect", json={"port": "sim://m52-guided-fast"})
        assert r_g.status_code == 200
        st_g = r_g.json()["status"]
        assert st_g["autotuner_enabled"] is True
        assert st_g["live_auto_apply"] is True
        assert st_g["sim_profile"] == "guided_autotune_fast"
        assert "map_sync" in st_g["missions"]

        # Select Sector 3 and verify non-empty VE ROI cell_states
        r_s3 = client.post("/api/missions/select-sector", json={"sector_id": 3})
        assert r_s3.status_code == 200
        ms3 = r_s3.json()["missions"]["map_sync"]
        assert ms3["primary_map"] == "ve"
        assert ms3["roi"]["total_cells"] >= 6
        assert len(ms3["roi"]["cell_states"]) == ms3["roi"]["total_cells"]

        # Pin custom focus cell [8, 7] (Load 56%, RPM 3000) and verify target_zone + guided sim steering
        r_fc = client.post("/api/missions/focus-cell", json={"table_id": "ve", "li": 8, "ri": 7, "clear": False})
        assert r_fc.status_code == 200
        m_fc = r_fc.json()["missions"]
        assert m_fc["map_sync"]["custom_focus_cell"]["load_idx"] == 8
        assert m_fc["map_sync"]["custom_focus_cell"]["rpm_idx"] == 7
        assert m_fc["target_zone"]["custom_focus"] is True
        assert abs(m_fc["target_zone"]["target_rpm"] - 3000.0) < 1.0
        assert abs(m_fc["target_zone"]["target_load"] - 56.0) < 1.0

        # Out-of-bounds focus cell rejected (400)
        assert client.post("/api/missions/focus-cell", json={"table_id": "ve", "li": 99, "ri": 0}).status_code == 400

        # Clear custom focus cell
        r_clr = client.post("/api/missions/focus-cell", json={"table_id": "ve", "clear": True})
        assert r_clr.status_code == 200
        assert r_clr.json()["missions"]["map_sync"]["custom_focus_cell"] is None

        client.post("/api/disconnect")

    # 3) SpiderMonkey (gjs) runtime check: Auto-Tuner OFF suppresses coaching speech while P0 safety still fires
    gjs = shutil.which("gjs")
    if gjs:
        audio_js = str((LEGACY_COPILOT_DIR / "static" / "race_engineer_audio.js").resolve())
        script = f"""
const GLib = imports.gi.GLib;
function read(p){{ return new TextDecoder().decode(GLib.file_get_contents(p)[1]); }}
const winL = new Map();
const spoken = [];
let nowVal = 10000;
globalThis.performance = {{ now: () => nowVal }};
globalThis.setTimeout = (fn) => {{ fn(); return 1; }};
globalThis.clearTimeout = () => {{}};
globalThis.CustomEvent = function(t, o){{ this.type = t; this.detail = o && o.detail; }};
globalThis.SpeechSynthesisUtterance = function(txt){{ this.text = txt; }};
globalThis.speechSynthesis = {{
  getVoices: () => [{{ lang: 'pt-BR', localService: true }}],
  speak: u => {{ spoken.push(u.text); if (u.onend) u.onend(); }},
  cancel(){{}}, addEventListener(){{}}, removeEventListener(){{}},
}};
globalThis.localStorage = {{ getItem: () => null, setItem: () => {{}} }};
globalThis.document = {{
  readyState: 'complete', hidden: false,
  getElementById: () => null,
  querySelectorAll: () => [],
  addEventListener(){{}}, removeEventListener(){{}},
}};
globalThis.window = globalThis;
globalThis.window.addEventListener = (e, fn) => {{ if (!winL.has(e)) winL.set(e, []); winL.get(e).push(fn); }};
globalThis.window.removeEventListener = () => {{}};
globalThis.window.dispatchEvent = ev => (winL.get(ev.type)||[]).slice().forEach(fn => fn(ev));
new Function(read({json.dumps(audio_js)}))();

// Default mode must start as calm 'beeps'
if (window.M52Cockpit.audio.getState().mode !== 'beeps') throw new Error('Expected default calm beeps mode');
// Switch to radio mode to verify Monitoring Mode suppresses coaching speech while P0 safety still fires
window.M52Cockpit.audio.setMode('radio');
// Seed baseline in Monitoring Mode (autotuner_enabled: false)
const base = {{
  connected: true, autotuner_enabled: false, ram_write_count: 0, burn_count: 0,
  alerts: {{}}, latest: {{ clt: 85, free_ram_bytes: 700, battery_v: 13.8 }},
  missions: {{ current_sector: 2, completed_sectors: [0,1], streak_sec: 0, sync_score: 50,
    active_cell: {{ in_target_zone: false }}, persistence: {{ status: 'tracking' }},
    target_zone: {{ target_rpm: 850, target_gear: 'N', hold_seconds: 15 }} }}
}};
window.dispatchEvent(new CustomEvent('cockpit:telemetry', {{ detail: {{ state: base, prevConnected: true }} }}));
spoken.length = 0;

// Sector change while Auto-Tuner OFF -> MUST NOT speak coaching!
nowVal += 15000;
const s3 = JSON.parse(JSON.stringify(base));
s3.missions.current_sector = 3;
s3.missions.target_zone.target_rpm = 3000;
s3.missions.active_cell.in_target_zone = true;
window.dispatchEvent(new CustomEvent('cockpit:telemetry', {{ detail: {{ state: s3, prevConnected: true }} }}));
if (spoken.length !== 0) throw new Error('Coaching spoken while autotuner_enabled=false: ' + JSON.stringify(spoken));

// Critical P0 overheat while Auto-Tuner OFF -> MUST STILL SPEAK safety alert!
nowVal += 15000;
const crit = JSON.parse(JSON.stringify(s3));
crit.alerts.overheat_critical = true;
crit.latest.clt = 105;
window.dispatchEvent(new CustomEvent('cockpit:telemetry', {{ detail: {{ state: crit, prevConnected: true }} }}));
if (!spoken.some(x => x.includes('105'))) throw new Error('Critical overheat silenced in Monitor Mode: ' + JSON.stringify(spoken));
print('GJS_V61_OK');
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(script)
            tf_path = tf.name
        try:
            res = subprocess.run([gjs, tf_path], capture_output=True, text=True, timeout=15)
            assert res.returncode == 0 and "GJS_V61_OK" in res.stdout, f"gjs v6.1 check failed: {res.stdout}\n{res.stderr}"
        finally:
            Path(tf_path).unlink(missing_ok=True)

    print("[PASS] V6.1: guided sim (0->7), Auto-Tuner OFF default, granular map scope, ROI focus-cell & Monitor safety audio")


def test_v62_methodology_coherence_manual_gate_and_ws_antifreeze() -> None:
    import asyncio
    import time
    from fastapi.testclient import TestClient

    from copilot.m52_calibration_missions import SECTOR_SPECS
    from copilot.m52_copilot_engine import EngineConfig, M52TunerCoPilot, TelemetrySample
    from copilot.speeduino_protocol import SimulatedSpeeduinoECU, SpeeduinoCRCClient
    from copilot.web_app import CopilotController, app, controller

    # 1) Methodology specs carry rationale, prerequisites, check_guidance, and full-region ROI thresholds
    for sid, spec in SECTOR_SPECS.items():
        assert spec["rationale"] and len(spec["rationale"]) >= 20, f"Sector {sid} missing professional rationale"
        assert spec["check_guidance"] and len(spec["check_guidance"]) >= 15, f"Sector {sid} missing check_guidance"
        if sid in (2, 3, 4, 6):
            assert spec["min_roi_coverage_pct"] >= 75.0, f"Sector {sid} must enforce >=75% ROI coverage"

    # 2) Full-region ROI coverage & Map Coherence Auditor (manual_confirm mode)
    sim = SimulatedSpeeduinoECU(scenario="guided_autotune")
    cli = SpeeduinoCRCClient(port="sim://m52-guided", sim_ecu=sim)
    cli.open()
    _, prod = cli.ping_signature()
    ve, rpm_b, load_b = cli.read_ve_page()
    ign, ign_r, ign_l = cli.read_ign_page()
    vvt, vvt_r, vvt_l = cli.read_vvt_page()
    p15 = cli.read_m52_page15()

    cp = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=False)
    cp.load_ve_table(ve, rpm_bins=rpm_b, load_bins=load_b)
    cp.multitable.load_tables(
        page15_cfg=p15,
        page15_writable=True,
        ign_table=ign,
        ign_rpm_bins=[float(x) for x in ign_r],
        ign_load_bins=ign_l,
        vvt_table=vvt,
        vvt_rpm_bins=[float(x) for x in vvt_r],
        vvt_load_bins=vvt_l,
    )
    cp.set_ecu_meta(prod, True)
    cp.missions.set_stage_gate_mode("manual_confirm")
    cp.missions.select_sector(3)

    # Only 6 converged cells in Sector 3 ROI (~30 cells total) must NOT mark ready_for_advance
    roi_before = cp.missions.snapshot_state(cp)["map_sync"]["roi"]
    assert roi_before["total_cells"] >= 15, f"Expected broad Sector 3 ROI, got {roi_before['total_cells']}"
    coords = list(roi_before["cell_states"].keys())
    min_s = int(cp.cfg.min_samples_cell)
    for k in coords[:6]:
        li_s, ri_s = k.split(":")
        li, ri = int(li_s), int(ri_s)
        cp.sample_cnt[li][ri] = min_s
        cp.weight_sum[li][ri] = float(min_s)
        cp.ratio_wsum[li][ri] = float(min_s) * 1.005
    s_cruise = TelemetrySample(
        t_sec=20.0, rpm=2800.0, map_kpa=58.0, baro_kpa=92.0, tps=18.0,
        afr=14.65, afr_target=14.7, clt=86.0, iat=33.0, load=50.0,
        ve_current=60.0, pw_ms=4.0, free_ram_bytes=700, has_sync=True,
    )
    cp.process_sample(s_cruise)
    snap_partial = cp.missions.snapshot_state(cp)
    assert snap_partial["current_sector"] == 3, "manual_confirm must NOT auto-jump sector"
    assert snap_partial["ready_for_advance"] is False, "6 cells out of full ROI must NOT unlock advance"
    assert snap_partial["coherence"]["verdict"] in ("REVISAR", "BLOQUEADO")
    ok_blk, msg_blk, _ = cp.missions.confirm_advance(cp, force_override=False)
    assert ok_blk is False and "incompleta" in msg_blk.lower(), f"Unexpected block msg: {msg_blk}"

    # Inject a sharp VE spike (+45 VE jump) and verify Coherence Auditor flags it
    orig_ve_5_5 = cp.current_ve_table[5][5]
    cp.current_ve_table[5][5] = min(240, cp.current_ve_table[5][4] + 45)
    coh_spike = cp.missions.analyze_map_coherence(3, cp)
    assert coh_spike["anomalies"], "Coherence auditor must detect sharp VE discontinuity"
    assert any("Degrau VE" in a for a in coh_spike["anomalies"]), f"Expected VE step anomaly: {coh_spike['anomalies']}"
    assert coh_spike["score"] < 90

    # Inject WOT Ignition > 28 deg and VANOS idle violation in Sector 6 -> must report blocking_issues
    cp.multitable.ign_table[14][10] = 32  # load >= 85% > 28 deg
    cp.multitable.vvt_table[0][0] = 100.0  # idle VANOS ON
    coh_s6 = cp.missions.analyze_map_coherence(6, cp)
    assert coh_s6["blocking_issues"] >= 2, f"Sector 6 must block WOT > 28° and idle VANOS: {coh_s6}"
    assert coh_s6["verdict"] == "BLOQUEADO"
    assert any("VANOS" in a for a in coh_s6["anomalies"])

    # Clean VE spike, cover 100% of Sector 3 ROI + hold + 2 ITB buckets -> ready_for_advance becomes True and waits for user confirm!
    cp.current_ve_table[5][5] = orig_ve_5_5
    cp.missions.hold_progress_sec[3] = 35.0
    for b_idx in (1, 2):
        for _ in range(10):
            cp.multitable.itb_hits[b_idx].append(18.0)
    for k in coords:
        li_s, ri_s = k.split(":")
        li, ri = int(li_s), int(ri_s)
        cp.sample_cnt[li][ri] = min_s
        cp.weight_sum[li][ri] = float(min_s)
        cp.ratio_wsum[li][ri] = float(min_s) * 1.005
    for i in range(8):
        cp.process_sample(TelemetrySample(
            t_sec=22.0 + i * 0.15, rpm=2800.0, map_kpa=58.0, baro_kpa=92.0, tps=18.0,
            afr=14.68, afr_target=14.7, clt=86.0, iat=33.0, load=50.0,
            ve_current=60.0, pw_ms=4.0, free_ram_bytes=700, has_sync=True,
        ))
    snap_ready = cp.missions.snapshot_state(cp)
    assert snap_ready["current_sector"] == 3, "Must wait calmly on Sector 3 until user clicks Confirm"
    assert snap_ready["ready_for_advance"] is True
    assert snap_ready["coherence"]["verdict"] in ("COERENTE", "REVISAR")
    ok_adv, msg_adv, det_adv = cp.missions.confirm_advance(cp, force_override=False)
    assert ok_adv is True and det_adv["current_sector"] == 4, f"Confirm failed: {msg_adv}"
    assert cp.missions.current_sector == 4
    assert cp.missions.ready_for_advance is False
    cli.close()

    # 3) FastAPI endpoints: sim://m52-guided defaults to manual_confirm, confirm-advance 409/200, gate-mode 400/200
    with TestClient(app) as client:
        r_g = client.post("/api/connect", json={"port": "sim://m52-guided"})
        assert r_g.status_code == 200
        st_g = r_g.json()["status"]
        assert st_g["missions"]["stage_gate_mode"] == "manual_confirm"
        assert "coherence" in st_g["missions"]
        assert "rationale" in st_g["missions"]

        # Select Sector 3 before coverage -> confirm-advance(force=False) returns 409
        client.post("/api/missions/select-sector", json={"sector_id": 3})
        r_409 = client.post("/api/missions/confirm-advance", json={"force": False})
        assert r_409.status_code == 409

        # Conscious force=True override advances 3 -> 4
        r_force = client.post("/api/missions/confirm-advance", json={"force": True})
        assert r_force.status_code == 200
        assert r_force.json()["current_sector"] == 4

        # Gate mode switch + invalid rejection
        assert client.post("/api/missions/gate-mode", json={"mode": "bogus"}).status_code == 400
        r_gm = client.post("/api/missions/gate-mode", json={"mode": "auto_advance"})
        assert r_gm.status_code == 200 and r_gm.json()["stage_gate_mode"] == "auto_advance"
        r_gm2 = client.post("/api/missions/gate-mode", json={"mode": "manual_confirm"})
        assert r_gm2.status_code == 200 and r_gm2.json()["stage_gate_mode"] == "manual_confirm"
        client.post("/api/disconnect")

    # 4) Anti-freeze WebSocket broadcast: stalled client evicted within <1s without blocking healthy client
    class _StalledWS:
        async def send_text(self, _txt: str) -> None:
            await asyncio.sleep(5.0)

    class _HealthyWS:
        def __init__(self) -> None:
            self.msgs: list[str] = []

        async def send_text(self, txt: str) -> None:
            self.msgs.append(txt)

    async def _run_ws_timeout_test() -> None:
        ctrl = CopilotController()
        stalled = _StalledWS()
        healthy = _HealthyWS()
        ctrl._ws_clients = {stalled, healthy}  # type: ignore[assignment]
        t0 = time.monotonic()
        await ctrl.broadcast()
        dt = time.monotonic() - t0
        assert dt < 1.2, f"Stalled WS blocked broadcast for {dt:.2f}s"
        assert stalled not in ctrl._ws_clients, "Stalled WS must be evicted on timeout"
        assert healthy in ctrl._ws_clients and len(healthy.msgs) == 1

    asyncio.run(_run_ws_timeout_test())
    print("[PASS] V6.2: HP Academy methodology, full-ROI coverage, Map Coherence Auditor, manual Confirm gate & WS anti-freeze")


if __name__ == "__main__":
    test_safety_alerts_and_cutoff_suppression()
    test_crc32_ram_clamp_snapshot_undo_and_manual_burn()
    test_mode1_tcp_proxy()
    test_fastapi_webapp_modes_and_csv()
    test_road_trip_72k_samples_bounded_memory_and_fmea()
    test_page15_binary_roundtrip()
    test_multitable_all_7_optimizers_ram_undo_and_burn()
    test_single_page_live_edits_auto_apply_and_html()
    test_audit_fixes_no_elastic_pullback_phase_advance_and_no_runaway()
    test_w11_frame_format_resync_and_stale_responses()
    test_w11_page_bounds_verify_and_page15_lock()
    test_w11_burn_gate_matrix()
    test_w11_disconnect_detection_driver_and_web()
    test_w11_web_burn_endpoints_fail_closed()
    test_w11_verified_writes_keep_local_state_consistent()
    test_w12_proxy_transparency_fuzz()
    test_w12_proxy_exclusive_client_and_stale_bytes()
    test_w12_proxy_stop_is_bounded()
    test_w12_proxy_serial_fault_handling()
    test_w12_sniffer_resync_and_pairing()
    test_w12_loopback_only_and_mode1_is_passive()
    test_w12_r2_regression_fixes()
    test_c1_t1_alerts_clt_batt_freeram_reset_prevent()
    test_c1_t2_lean_danger_suppression_and_parity()
    test_c1_t3_ve_clamp_no_bypass_and_bounded_memory()
    test_c1_t4_nan_inf_div0_bool_fuzz()
    test_c1_t5_ignition_page3_invariants()
    test_c1_t6_page15_guard_clear_obs_vanos()
    test_c1_t7_strict_confirm_and_nonfinite_ram()
    test_c1_t8_page15_http_409_gates()
    test_c1_t9_atomic_rollback_concurrency_no_autoconnect()
    test_c1_t10_seven_sectors_progression_and_gamification()
    test_c1_t11_persistence_and_all_root_causes()
    test_c1_t12_ai_offline_and_web_routes()
    test_c1_t13_ai_adversarial_llm_sanitization_and_fallback()
    test_c1_r3_regression_fixes()
    test_c2_t1_static_assets_serving_and_offline()
    test_c2_t2_dom_js_contract_crosscheck()
    test_c2_t3_design_tokens_and_four_themes()
    test_c2_t4_security_xss_burn_and_zero_trust()
    test_c2_t5_js_syntax_and_runtime_smoke()
    test_c2_t6_e2e_api_status_and_frontend_contract()
    test_c4_t1_hex_manifest_mirrors_and_sram_baseline()
    test_c4_t2_patch_roundtrip_and_upstream_cleanliness()
    test_c4_t3_preflight_cli_positive_and_koeo_print()
    test_c4_t4_preflight_fail_closed_negatives()
    test_c4_t5_zero_trust_allowlist_and_secret_blocking()
    test_c4_t6_koeo_checklist_doc_completeness()
    test_v61_guided_sim_autotuner_scope_and_roi()
    test_v62_methodology_coherence_manual_gate_and_ws_antifreeze()
    print("\nALL PHASE 2+ MULTI-TABLE CO-PILOT SUITE TESTS PASSED!")
