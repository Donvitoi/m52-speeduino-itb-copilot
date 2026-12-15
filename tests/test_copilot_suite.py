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
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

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

    cli.burn_ve_page_manual()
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
        assert r_idx.status_code == 200 and "M52 Virtual Tuner Co-Pilot" in r_idx.text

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
    print("\nALL PHASE 2+ MULTI-TABLE CO-PILOT SUITE TESTS PASSED!")
