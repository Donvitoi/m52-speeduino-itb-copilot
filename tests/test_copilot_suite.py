#!/usr/bin/env python3
"""
tests/test_copilot_suite.py
End-to-end verification suite for Phase 2 (M52 Virtual Tuner Co-Pilot v3).
"""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from copilot.m52_copilot_engine import M52TunerCoPilot, TelemetrySample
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
    print("[PASS] Safety alerts (CLT>100, Batt<12.2, Lean>65%) & Cutoff/DFCO/RevLimit suppression")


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

        # Manual burn MUST reject confirm=false and accept confirm=true
        assert tc.post("/api/ve/burn", json={"confirm": False}).status_code == 400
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


if __name__ == "__main__":
    test_safety_alerts_and_cutoff_suppression()
    test_crc32_ram_clamp_snapshot_undo_and_manual_burn()
    test_mode1_tcp_proxy()
    test_fastapi_webapp_modes_and_csv()
    print("\nALL PHASE 2 CO-PILOT SUITE TESTS PASSED!")
