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

    proto_src = (ROOT_DIR / "copilot" / "speeduino_protocol.py").read_text(encoding="utf-8")
    web_src = (ROOT_DIR / "copilot" / "web_app.py").read_text(encoding="utf-8")
    assert len(re.findall(r'send_command\(\s*b"b"', proto_src)) == 1
    for other in sorted((ROOT_DIR / "copilot").glob("*.py")):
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
    print("\nALL PHASE 2+ MULTI-TABLE CO-PILOT SUITE TESTS PASSED!")
