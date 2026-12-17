#!/usr/bin/env python3
"""
copilot/web_app.py
M52 Virtual Tuner Co-Pilot — Local FastAPI + WebSocket server (127.0.0.1:8080).

Modes:
  - Mode 2 (DEFAULT): Standalone Super-AutoTune writing directly to Speeduino RAM
                      (CRC32 202501.7, +/-8% clamp, 2D regularization, Snapshot/Undo, manual Burn).
  - Mode 1: Transparent Serial-to-TCP Proxy (127.0.0.1:2000) for TunerStudio + VEAL.
  - Mode 3: Offline MegaLogViewer .csv upload & analysis (with optional Colab GPU offload).
"""

from __future__ import annotations

import asyncio
import copy
import csv
import tempfile
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from copilot.m52_copilot_engine import EngineConfig, M52TunerCoPilot, TelemetrySample
from copilot.serial_tcp_proxy import SerialTCPProxy
from copilot.speeduino_protocol import (
    BurnRefused,
    MIN_FREE_RAM_BYTES,
    SAMPLE_MAX_AGE_S,
    SpeeduinoCRCClient,
    SpeeduinoDisconnected,
    list_serial_ports,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class ModeRequest(BaseModel):
    mode: int


class ConnectRequest(BaseModel):
    port: str = "sim://m52"
    scenario: str = "drive_cycle"


class VoiceRequest(BaseModel):
    enabled: bool


class BurnRequest(BaseModel):
    confirm: bool = False


class TutorialPhaseRequest(BaseModel):
    phase: int


class TableApplyRequest(BaseModel):
    table_id: str


class MultiBurnRequest(BaseModel):
    confirm: bool = False
    pages: Optional[List[int]] = None


class EditCellRequest(BaseModel):
    table_id: str
    li: Optional[int] = None
    ri: Optional[int] = None
    field: Optional[str] = None
    index: Optional[int] = None
    value: Any


class LiveAutoApplyRequest(BaseModel):
    enabled: bool
    tables: Optional[List[str]] = None
    interval_sec: Optional[float] = None


class CopilotController:
    def __init__(self) -> None:
        self.mode: int = 2  # Mode 2 is DEFAULT
        self.port: str = "sim://m52"
        self.connected: bool = False
        self.voice_enabled: bool = False
        self.ecu_signature: str = ""
        self.burn_count: int = 0
        self.ram_write_count: int = 0
        self.dirty_pages: Set[int] = set()
        self.tcp_proxy_port: int = 2000
        self.last_error: Optional[str] = None

        self.copilot = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=False)
        self.client: Optional[SpeeduinoCRCClient] = None
        self.proxy: Optional[SerialTCPProxy] = None
        self._poll_task: Optional[asyncio.Task[None]] = None
        self._ws_clients: Set[WebSocket] = set()
        self._state_lock = threading.RLock()
        self._op_lock = asyncio.Lock()
        self._t0 = time.monotonic()
        self._last_sample_mono: Optional[float] = None
        self._last_csv_path: Optional[Path] = None
        self._last_csv_analysis: Optional[Dict[str, Any]] = None
        self.live_auto_apply: bool = False
        self.live_auto_tables: List[str] = ["ve", "ign", "vvt"]
        self.live_auto_interval_sec: float = 2.0
        self._last_live_auto_ts: float = 0.0
        self.recent_changes: deque = deque(maxlen=60)
        self._change_seq: int = 0

    def record_change(
        self,
        source: str,
        table: str,
        page: int,
        cell: str,
        old: Any,
        new: Any,
        delta: str = "",
    ) -> None:
        with self._state_lock:
            self._change_seq += 1
            self.recent_changes.appendleft({
                "id": self._change_seq,
                "ts": datetime.now().strftime("%H:%M:%S"),
                "source": source,
                "table": table,
                "page": page,
                "cell": cell,
                "old": old,
                "new": new,
                "delta": delta,
            })

    def get_status(self) -> Dict[str, Any]:
        with self._state_lock:
            snap = self.copilot.snapshot_state()
        snap.update({
            "mode": self.mode,
            "port": self.port,
            "connected": self.connected,
            "voice_enabled": self.voice_enabled,
            "voice_available": self.copilot.voice.enabled or True,
            "ecu_signature": self.ecu_signature,
            "burn_count": self.burn_count,
            "ram_write_count": self.ram_write_count,
            "dirty_pages": sorted(self.dirty_pages),
            "auto_burn": False,  # Strictly disabled by safety policy
            "tcp_proxy": {
                "host": "127.0.0.1",
                "port": self.proxy.tcp_port if self.proxy else self.tcp_proxy_port,
                "running": bool(self.proxy and self.proxy.is_running),
                "active_clients": self.proxy.active_clients if self.proxy else 0,
                "bytes_forwarded": self.proxy.bytes_forwarded if self.proxy else 0,
                "rejected_clients": self.proxy.rejected_clients if self.proxy else 0,
                "last_error": self.proxy.last_error if self.proxy else None,
            },
            "last_error": self.last_error,
            "csv_analysis": self._last_csv_analysis,
            "live_auto_apply": self.live_auto_apply,
            "live_auto_tables": list(self.live_auto_tables),
            "live_auto_interval_sec": self.live_auto_interval_sec,
            "recent_changes": list(self.recent_changes),
        })
        return snap

    async def broadcast(self) -> None:
        if not self._ws_clients:
            return
        payload = self.get_status()
        dead: List[WebSocket] = []
        for ws in list(self._ws_clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._ws_clients.discard(ws)

    def set_voice(self, enabled: bool) -> None:
        with self._state_lock:
            self.voice_enabled = enabled
            self.copilot.voice.set_enabled(enabled)

    async def apply_table_ram(self, table_id: str) -> Dict[str, Any]:
        valid = {"itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "ign", "vvt", "all_m52"}
        if table_id not in valid:
            raise HTTPException(status_code=400, detail=f"Unknown table_id '{table_id}'")
        if self.mode != 2:
            raise HTTPException(status_code=400, detail="Multi-table RAM writes require Mode 2")

        p15_ids = {"itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "all_m52"}
        async with self._op_lock:
            with self._state_lock:
                mt = self.copilot.multitable
                if table_id in p15_ids and self.connected and not mt.page15_writable:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Page 15 bloqueada nesta ECU ({self.ecu_signature}). Grave o firmware 2025.01.7 M52 v3 e carregue Stage A/B antes.",
                    )
                props = mt.compute_proposals()["proposed"]
                new_p15 = mt.build_patched_page15(table_id) if table_id in p15_ids else None
                new_ign = props["ign"] if table_id == "ign" else None
                new_vvt = props["vvt"] if table_id == "vvt" else None

            if self.connected and self.client is not None:
                if new_p15 is not None:
                    await asyncio.to_thread(self.client.write_m52_page15_ram, new_p15)
                    self.ram_write_count += 1
                    self.dirty_pages.add(15)
                if new_ign is not None:
                    await asyncio.to_thread(self.client.write_ign_table_ram, new_ign)
                    self.ram_write_count += 1
                    self.dirty_pages.add(3)
                if new_vvt is not None:
                    await asyncio.to_thread(self.client.write_vvt_table_ram, new_vvt)
                    self.ram_write_count += 1
                    self.dirty_pages.add(7)

            with self._state_lock:
                mt = self.copilot.multitable
                cards_map = {c["id"]: c for c in mt.compute_proposals()["cards"]}
                mt.push_snapshot(label=f"Pre-{table_id}")
                if new_p15 is not None:
                    mt.page15_cfg = new_p15
                if new_ign is not None:
                    mt.ign_table = [row[:] for row in new_ign]
                if new_vvt is not None:
                    mt.vvt_table = [row[:] for row in new_vvt]
                mt.clear_observations(table_id)

            log_ids = ["itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay"] if table_id == "all_m52" else [table_id]
            for tid in log_ids:
                card = cards_map.get(tid)
                if card:
                    for d in (card.get("diffs") or [])[:6]:
                        self.record_change("APPLY", card["name"], card["page"], str(d["label"]), d["old"], d["new"], str(d["delta"]))

        await self.broadcast()
        return {
            "ok": True,
            "table_id": table_id,
            "dirty_pages": sorted(self.dirty_pages),
            "ram_write_count": self.ram_write_count,
            "burn_count": self.burn_count,
        }

    async def undo_all_tables(self) -> Dict[str, Any]:
        async with self._op_lock:
            with self._state_lock:
                ve_restored = [
                    row[:]
                    for row in (
                        self.copilot.ve_snapshots[-1]["table"]
                        if self.copilot.ve_snapshots
                        else self.copilot.base_ve_table
                    )
                ]
                mt = self.copilot.multitable
                if mt.snapshots:
                    mt_snap = copy.deepcopy(mt.snapshots[-1])
                else:
                    mt_snap = {
                        "ign": [row[:] for row in mt.ign_table],
                        "vvt": [row[:] for row in mt.vvt_table],
                        "page15": mt.page15_cfg.from_bytes(mt.page15_cfg.to_bytes()),
                    }
                p15_writable = mt.page15_writable
                ign_loaded = mt.ign_loaded
                vvt_loaded = mt.vvt_loaded
            if self.mode == 2 and self.connected and self.client is not None:
                await asyncio.to_thread(self.client.write_ve_table_ram, ve_restored)
                self.ram_write_count += 1
                if ign_loaded:
                    await asyncio.to_thread(self.client.write_ign_table_ram, mt_snap["ign"])
                    self.ram_write_count += 1
                if vvt_loaded:
                    await asyncio.to_thread(self.client.write_vvt_table_ram, mt_snap["vvt"])
                    self.ram_write_count += 1
                if p15_writable:
                    await asyncio.to_thread(self.client.write_m52_page15_ram, mt_snap["page15"])
                    self.ram_write_count += 1
            with self._state_lock:
                self.copilot.undo_ve()
                self.copilot.multitable.undo()
        self.record_change("UNDO", "Todas", 0, "Multi-Tabela", "alterado", "snapshot anterior", "Undo")
        await self.broadcast()
        return {"ok": True, "ram_write_count": self.ram_write_count, "dirty_pages": sorted(self.dirty_pages)}

    async def burn_tables_manual(self, confirm: bool, pages: Optional[List[int]] = None) -> Dict[str, Any]:
        if confirm is not True:
            raise HTTPException(status_code=400, detail="Manual EEPROM burn requires explicit confirm=true")
        async with self._op_lock:
            if self.mode != 2 or not self.connected or self.client is None:
                raise HTTPException(status_code=400, detail="Connect ECU in Mode 2 before burning EEPROM")
            with self._state_lock:
                last_s = self.copilot.last_sample
                last_mono = self._last_sample_mono
            age = (time.monotonic() - last_mono) if last_mono is not None else None
            min_ram = max(MIN_FREE_RAM_BYTES, int(self.copilot.cfg.min_free_ram_bytes))
            if last_s is None or age is None or age > SAMPLE_MAX_AGE_S:
                raise HTTPException(
                    status_code=409,
                    detail="Refused EEPROM Burn: requires a fresh liveData sample (<= 2 s)",
                )
            if last_s.free_ram_bytes < min_ram:
                raise HTTPException(
                    status_code=409,
                    detail=f"Refused EEPROM Burn: ECU freeRAM too low ({last_s.free_ram_bytes} B < {min_ram} B)",
                )
            target_pages = sorted(set(pages) if pages else (self.dirty_pages or {2}))
            for pg in target_pages:
                if pg not in (2, 3, 7, 15):
                    raise HTTPException(status_code=400, detail=f"Unsupported burn page {pg}")
                if pg == 15 and not self.copilot.multitable.page15_writable:
                    raise HTTPException(status_code=409, detail="Refused Page 15 burn on non-v3 firmware")
            for pg in target_pages:
                try:
                    await asyncio.to_thread(
                        self.client.burn_page_manual,
                        pg,
                        confirm=True,
                        free_ram_bytes=last_s.free_ram_bytes,
                        sample_age_s=age,
                    )
                except BurnRefused as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                self.dirty_pages.discard(pg)
                self.burn_count += 1
            with self._state_lock:
                self.copilot.last_burn_ts = time.time()
                burn_ts = self.copilot.last_burn_ts
        await self.broadcast()
        return {"ok": True, "burned_pages": target_pages, "burn_count": self.burn_count, "last_burn_ts": burn_ts}

    def set_tutorial_phase(self, phase: int) -> None:
        if phase < 1 or phase > 6:
            raise HTTPException(status_code=400, detail="Phase must be between 1 and 6")
        with self._state_lock:
            self.copilot.set_phase_manual(phase)

    def reset_tutorial_phase(self) -> None:
        with self._state_lock:
            self.copilot.reset_current_phase_validation()

    async def disconnect(self) -> None:
        if self._poll_task is not None:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        if self.proxy is not None:
            await self.proxy.stop()
            self.proxy = None
        if self.client is not None:
            self.client.close()
            self.client = None
        self.connected = False
        self.live_auto_apply = False
        self._last_sample_mono = None
        self.dirty_pages.clear()

    async def set_mode(self, mode: int) -> None:
        if mode not in (1, 2, 3):
            raise HTTPException(status_code=400, detail="Mode must be 1, 2, or 3")
        async with self._op_lock:
            if self.mode != mode:
                await self.disconnect()
                self.mode = mode
        await self.broadcast()

    async def connect(self, port: str, scenario: str = "drive_cycle") -> None:
        async with self._op_lock:
            await self.disconnect()
            self.port = port
            self.last_error = None
            self._t0 = time.monotonic()

            if self.mode == 3:
                raise HTTPException(status_code=400, detail="Switch to Mode 1 or Mode 2 before connecting ECU")

            try:
                if self.mode == 2:
                    from copilot.speeduino_protocol import SimulatedSpeeduinoECU

                    sim = SimulatedSpeeduinoECU(scenario=scenario) if port.startswith("sim://") else None
                    client = SpeeduinoCRCClient(port=port, sim_ecu=sim)
                    try:
                        await asyncio.to_thread(client.open)
                        sig, prod = await asyncio.to_thread(client.ping_signature)
                        ve_table, rpm_bins, load_bins = await asyncio.to_thread(client.read_ve_page)
                        try:
                            ign_table, ign_rpm, ign_load = await asyncio.to_thread(client.read_ign_page)
                        except Exception:
                            ign_table, ign_rpm, ign_load = None, None, None
                        try:
                            vvt_table, vvt_rpm, vvt_load = await asyncio.to_thread(client.read_vvt_page)
                        except Exception:
                            vvt_table, vvt_rpm, vvt_load = None, None, None
                        p15_cfg = None
                        p15_writable = False
                        p15_note = ""
                        ecu_sig_str = f"{prod or sig}"
                        is_v3_fw = "2025.01.7" in ecu_sig_str
                        try:
                            p15_cfg = await asyncio.to_thread(client.read_m52_page15)
                            erased = p15_cfg.is_erased_or_uninitialized()
                            p15_writable = bool(is_v3_fw and not erased)
                            if is_v3_fw and erased:
                                p15_note = "2025.01.7 detectada mas Page 15 zerada/apagada: carregue Stage A ou B antes de otimizar Page 15."
                        except Exception:
                            p15_cfg = None
                    except Exception:
                        client.close()
                        raise
                    self.client = client
                    self.ecu_signature = ecu_sig_str
                    self.dirty_pages.clear()
                    with self._state_lock:
                        self.recent_changes.clear()
                        if p15_writable and "all_m52" not in self.live_auto_tables:
                            self.live_auto_tables.append("all_m52")
                        self.copilot = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=self.voice_enabled)
                        self.copilot.load_ve_table(ve_table, rpm_bins=rpm_bins, load_bins=load_bins)
                        self.copilot.multitable.load_tables(
                            page15_cfg=p15_cfg,
                            page15_writable=p15_writable,
                            page15_note=p15_note,
                            ign_table=ign_table,
                            ign_rpm_bins=[float(x) for x in ign_rpm] if ign_rpm else None,
                            ign_load_bins=ign_load,
                            vvt_table=vvt_table,
                            vvt_rpm_bins=[float(x) for x in vvt_rpm] if vvt_rpm else None,
                            vvt_load_bins=vvt_load,
                        )
                    self.connected = True
                    self._poll_task = asyncio.create_task(self._poll_loop())
                elif self.mode == 1:
                    from copilot.speeduino_protocol import SimulatedSpeeduinoECU

                    sim = SimulatedSpeeduinoECU(scenario=scenario) if port.startswith("sim://") else None
                    with self._state_lock:
                        self.copilot = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=self.voice_enabled)
                    self.proxy = SerialTCPProxy(
                        port=port,
                        tcp_port=self.tcp_proxy_port,
                        on_sample=self._on_proxy_sample,
                        sim_ecu=sim,
                        on_error=self._on_proxy_error,
                    )
                    await self.proxy.start()
                    self.ecu_signature = f"TCP Proxy 127.0.0.1:{self.proxy.tcp_port} -> {port}"
                    self.connected = True
                    self._poll_task = asyncio.create_task(self._proxy_broadcast_loop())
            except HTTPException:
                raise
            except Exception as exc:
                self.connected = False
                self.last_error = f"{type(exc).__name__}: {exc}"
                await self.broadcast()
                raise HTTPException(status_code=502, detail=self.last_error) from exc
        await self.broadcast()

    def _on_proxy_sample(self, sample: TelemetrySample) -> None:
        with self._state_lock:
            self.copilot.process_sample(sample)

    def _on_proxy_error(self, msg: str) -> None:
        self.last_error = msg
        self.connected = False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.call_soon(lambda: None if loop.is_closed() else loop.create_task(self.broadcast()))

    async def _poll_loop(self) -> None:
        consec_failures = 0
        try:
            while self.connected and self.client is not None:
                t_sec = time.monotonic() - self._t0
                try:
                    sample = await asyncio.to_thread(self.client.read_live_data, t_sec)
                    with self._state_lock:
                        self.copilot.process_sample(sample)
                        self._last_sample_mono = time.monotonic()
                    self.last_error = None
                    consec_failures = 0
                    await self._run_live_auto_apply_tick()
                except SpeeduinoDisconnected:
                    self.connected = False
                    self.live_auto_apply = False
                    self.last_error = "ECU desconectada"
                    if self.client is not None:
                        self.client.close()
                    await self.broadcast()
                    break
                except Exception as exc:
                    consec_failures += 1
                    self.last_error = str(exc)
                    if consec_failures >= 5:
                        self.connected = False
                        self.live_auto_apply = False
                        self.last_error = "ECU desconectada"
                        if self.client is not None:
                            self.client.close()
                        await self.broadcast()
                        break
                await self.broadcast()
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            pass

    async def _proxy_broadcast_loop(self) -> None:
        try:
            while self.connected and self.proxy is not None:
                await self.broadcast()
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            pass

    async def apply_ve_ram(self) -> Dict[str, Any]:
        if self.mode != 2:
            raise HTTPException(status_code=400, detail="RAM write is only available in Mode 2 (Standalone Super-AutoTune)")
        async with self._op_lock:
            with self._state_lock:
                target_ve, changes, _ = self.copilot.compute_target_ve_table()
            if self.connected and self.client is not None:
                await asyncio.to_thread(self.client.write_ve_table_ram, target_ve)
                self.ram_write_count += 1
                self.dirty_pages.add(2)
            with self._state_lock:
                self.copilot.apply_ve_to_local_state(target_ve, label=f"RAM Clamp ±8% ({len(changes)} cél.)")
                snap_count = len(self.copilot.ve_snapshots)
            for c in changes[:12]:
                self.record_change("APPLY", "VE", 2, f"{int(c['load'])}@{int(c['rpm'])}", c["old"], c["new"], f"{c['new']-c['old']:+d}")
        await self.broadcast()
        return {
            "ok": True,
            "changed_cells": len(changes),
            "changes": changes,
            "ram_write_count": self.ram_write_count,
            "burn_count": self.burn_count,
            "snapshot_count": snap_count,
        }

    async def push_snapshot(self) -> Dict[str, Any]:
        with self._state_lock:
            info = self.copilot.push_snapshot(label="Snapshot Manual")
        await self.broadcast()
        return {"ok": True, **info}

    async def undo_ve(self) -> Dict[str, Any]:
        async with self._op_lock:
            with self._state_lock:
                restored = [
                    row[:]
                    for row in (
                        self.copilot.ve_snapshots[-1]["table"]
                        if self.copilot.ve_snapshots
                        else self.copilot.base_ve_table
                    )
                ]
            wrote = False
            if self.mode == 2 and self.connected and self.client is not None:
                await asyncio.to_thread(self.client.write_ve_table_ram, restored)
                wrote = True
            with self._state_lock:
                self.copilot.undo_ve()
                snap_count = len(self.copilot.ve_snapshots)
            if wrote:
                self.ram_write_count += 1
                self.dirty_pages.add(2)
        self.record_change("UNDO", "VE", 2, "Tabela VE", "alterado", "snapshot anterior", "Undo")
        await self.broadcast()
        return {
            "ok": True,
            "snapshot_count": snap_count,
            "ram_write_count": self.ram_write_count,
        }

    async def burn_manual(self, confirm: bool) -> Dict[str, Any]:
        if confirm is not True:
            raise HTTPException(status_code=400, detail="Manual EEPROM burn requires explicit confirm=true")
        async with self._op_lock:
            if self.mode != 2 or not self.connected or self.client is None:
                raise HTTPException(status_code=400, detail="Connect ECU in Mode 2 before burning EEPROM")
            with self._state_lock:
                last_s = self.copilot.last_sample
                last_mono = self._last_sample_mono
            age = (time.monotonic() - last_mono) if last_mono is not None else None
            min_ram = max(MIN_FREE_RAM_BYTES, int(self.copilot.cfg.min_free_ram_bytes))
            if last_s is None or age is None or age > SAMPLE_MAX_AGE_S:
                raise HTTPException(
                    status_code=409,
                    detail="Refused EEPROM Burn: requires a fresh liveData sample (<= 2 s)",
                )
            if last_s.free_ram_bytes < min_ram:
                raise HTTPException(
                    status_code=409,
                    detail=f"Refused EEPROM Burn: ECU freeRAM too low ({last_s.free_ram_bytes} B < {min_ram} B)",
                )
            try:
                await asyncio.to_thread(
                    self.client.burn_ve_page_manual,
                    confirm=True,
                    free_ram_bytes=last_s.free_ram_bytes,
                    sample_age_s=age,
                )
            except BurnRefused as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            self.dirty_pages.discard(2)
            self.burn_count += 1
            with self._state_lock:
                self.copilot.last_burn_ts = time.time()
                burn_ts = self.copilot.last_burn_ts
        await self.broadcast()
        return {"ok": True, "burn_count": self.burn_count, "last_burn_ts": burn_ts}

    async def edit_cell_ram(self, req: EditCellRequest) -> Dict[str, Any]:
        if self.mode != 2:
            raise HTTPException(status_code=400, detail="Live RAM edits require Mode 2")
        if req.table_id not in ("ve", "ign", "vvt", "page15"):
            raise HTTPException(status_code=400, detail=f"Unsupported edit table_id '{req.table_id}'")

        async with self._op_lock:
            old_val: Any = None
            new_val: Any = None
            if req.table_id == "ve":
                if req.li is None or req.ri is None:
                    raise HTTPException(status_code=400, detail="Missing li/ri for VE cell edit")
                with self._state_lock:
                    n_l = len(self.copilot.cfg.load_bins)
                    n_r = len(self.copilot.cfg.rpm_bins)
                    if not (0 <= req.li < n_l and 0 <= req.ri < n_r):
                        raise HTTPException(status_code=400, detail=f"VE cell out of range: ({req.li}, {req.ri})")
                    try:
                        clamped_ve = max(1, min(255, int(round(float(req.value)))))
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                    ve_copy = [row[:] for row in self.copilot.current_ve_table]
                    ve_copy[req.li][req.ri] = clamped_ve
                    lbl = f"{int(self.copilot.cfg.load_bins[req.li])}@{int(self.copilot.cfg.rpm_bins[req.ri])}"
                wrote = False
                if self.connected and self.client is not None:
                    await asyncio.to_thread(self.client.write_ve_table_ram, ve_copy)
                    wrote = True
                with self._state_lock:
                    try:
                        old_val, new_val = self.copilot.edit_ve_cell(req.li, req.ri, req.value)
                    except ValueError as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(2)
                self.record_change("MANUAL", "VE", 2, lbl, old_val, new_val, f"{int(new_val) - int(old_val):+d}")

            elif req.table_id == "ign":
                if req.li is None or req.ri is None:
                    raise HTTPException(status_code=400, detail="Missing li/ri for Ignition cell edit")
                with self._state_lock:
                    mt = self.copilot.multitable
                    if not (0 <= req.li < 16 and 0 <= req.ri < 16):
                        raise HTTPException(status_code=400, detail=f"Ignition cell out of range: ({req.li}, {req.ri})")
                    try:
                        max_ceil = 28 if mt.ign_load_bins[req.li] >= 85.0 else 42
                        clamped_ign = max(6, min(max_ceil, int(round(float(req.value)))))
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                    ign_copy = [row[:] for row in mt.ign_table]
                    ign_copy[req.li][req.ri] = clamped_ign
                    lbl = f"{int(mt.ign_load_bins[req.li])}%@{int(mt.ign_rpm_bins[req.ri])}"
                wrote = False
                if self.connected and self.client is not None:
                    await asyncio.to_thread(self.client.write_ign_table_ram, ign_copy)
                    wrote = True
                with self._state_lock:
                    try:
                        old_val, new_val = self.copilot.multitable.edit_ign_cell(req.li, req.ri, req.value)
                    except ValueError as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(3)
                self.record_change("MANUAL", "Ignição", 3, lbl, old_val, new_val, f"{int(new_val) - int(old_val):+d}°")

            elif req.table_id == "vvt":
                if req.li is None or req.ri is None:
                    raise HTTPException(status_code=400, detail="Missing li/ri for VVT cell edit")
                with self._state_lock:
                    mt = self.copilot.multitable
                    if not (0 <= req.li < 8 and 0 <= req.ri < 8):
                        raise HTTPException(status_code=400, detail=f"VVT cell out of range: ({req.li}, {req.ri})")
                    try:
                        clamped_vvt = round(max(0.0, min(100.0, float(req.value))) * 2.0) / 2.0
                    except (TypeError, ValueError, OverflowError) as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                    vvt_copy = [row[:] for row in mt.vvt_table]
                    vvt_copy[req.li][req.ri] = clamped_vvt
                    lbl = f"L{int(mt.vvt_load_bins[req.li])}@R{int(mt.vvt_rpm_bins[req.ri])}"
                wrote = False
                if self.connected and self.client is not None:
                    await asyncio.to_thread(self.client.write_vvt_table_ram, vvt_copy)
                    wrote = True
                with self._state_lock:
                    try:
                        old_val, new_val = self.copilot.multitable.edit_vvt_cell(req.li, req.ri, req.value)
                    except ValueError as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(7)
                self.record_change("MANUAL", "VANOS", 7, lbl, old_val, new_val, f"{float(new_val) - float(old_val):+.1f}%")

            else:  # page15
                if not req.field:
                    raise HTTPException(status_code=400, detail="Missing field for Page 15 edit")
                with self._state_lock:
                    mt = self.copilot.multitable
                    if self.connected and not mt.page15_writable:
                        raise HTTPException(
                            status_code=409,
                            detail=f"Page 15 bloqueada nesta ECU ({self.ecu_signature}). Grave o firmware 2025.01.7 M52 v3 antes.",
                        )
                    p15_copy = mt.page15_cfg.from_bytes(mt.page15_cfg.to_bytes())
                    try:
                        old_val, new_val = p15_copy.apply_field_edit(req.field, req.value, req.index)
                    except ValueError as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                wrote = False
                if self.connected and self.client is not None:
                    await asyncio.to_thread(self.client.write_m52_page15_ram, p15_copy)
                    wrote = True
                with self._state_lock:
                    mt = self.copilot.multitable
                    mt.push_snapshot(label=f"Manual P15 {req.field}")
                    mt.page15_cfg = p15_copy
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(15)
                cell_lbl = f"{req.field}[{req.index}]" if req.index is not None else req.field
                self.record_change("MANUAL", "Page 15", 15, cell_lbl, old_val, new_val, "")

        await self.broadcast()
        return {
            "ok": True,
            "table_id": req.table_id,
            "old": old_val,
            "new": new_val,
            "dirty_pages": sorted(self.dirty_pages),
            "ram_write_count": self.ram_write_count,
            "burn_count": self.burn_count,
        }

    async def set_live_auto_apply(self, req: LiveAutoApplyRequest) -> Dict[str, Any]:
        valid_tables = {"ve", "ign", "vvt", "all_m52"}
        if req.tables is not None:
            bad = [t for t in req.tables if t not in valid_tables]
            if bad:
                raise HTTPException(status_code=400, detail=f"Invalid live_auto_tables: {bad}")
            self.live_auto_tables = list(dict.fromkeys(req.tables))
        if req.interval_sec is not None:
            self.live_auto_interval_sec = max(1.5, min(10.0, float(req.interval_sec)))
        self.live_auto_apply = bool(req.enabled)
        await self.broadcast()
        return {
            "ok": True,
            "live_auto_apply": self.live_auto_apply,
            "live_auto_tables": list(self.live_auto_tables),
            "live_auto_interval_sec": self.live_auto_interval_sec,
        }

    async def _run_live_auto_apply_tick(self, force: bool = False) -> int:
        if not self.live_auto_apply or self.mode != 2 or not self.connected or self.client is None:
            return 0
        now = time.monotonic()
        if not force and (now - self._last_live_auto_ts) < self.live_auto_interval_sec:
            return 0
        with self._state_lock:
            last_s = self.copilot.last_sample
            last_mono = self._last_sample_mono
        min_ram = max(MIN_FREE_RAM_BYTES, int(self.copilot.cfg.min_free_ram_bytes))
        if last_s is None or last_mono is None or (now - last_mono) > SAMPLE_MAX_AGE_S or last_s.free_ram_bytes < min_ram:
            return 0

        writes = 0
        async with self._op_lock:
            if not self.live_auto_apply or self.mode != 2 or not self.connected or self.client is None:
                return 0
            self._last_live_auto_ts = time.monotonic()

            # 1) VE Table (Page 2)
            if "ve" in self.live_auto_tables:
                with self._state_lock:
                    target_ve, ve_changes, _ = self.copilot.compute_target_ve_table()
                if ve_changes:
                    await asyncio.to_thread(self.client.write_ve_table_ram, target_ve)
                    self.ram_write_count += 1
                    self.dirty_pages.add(2)
                    writes += 1
                    with self._state_lock:
                        self.copilot.apply_ve_to_local_state(target_ve, label="Auto-RAM VE", reset_validation=False)
                    for c in ve_changes[:8]:
                        self.record_change("AUTO-RAM", "VE", 2, f"{int(c['load'])}@{int(c['rpm'])}", c["old"], c["new"], f"{c['new'] - c['old']:+d}")

            # 2) Multi-table proposals (Ignição, VANOS, Page 15)
            with self._state_lock:
                mt = self.copilot.multitable
                res = mt.compute_proposals()
                cards_by_id = {c["id"]: c for c in res["cards"]}
                props = res["proposed"]
                p15_writable = mt.page15_writable

            if "ign" in self.live_auto_tables and cards_by_id["ign"]["changed_count"] > 0:
                new_ign = props["ign"]
                await asyncio.to_thread(self.client.write_ign_table_ram, new_ign)
                self.ram_write_count += 1
                self.dirty_pages.add(3)
                writes += 1
                with self._state_lock:
                    mt.push_snapshot(label="Auto-RAM Ignição")
                    mt.ign_table = [row[:] for row in new_ign]
                    mt.clear_observations("ign")
                for d in cards_by_id["ign"]["diffs"][:8]:
                    self.record_change("AUTO-RAM", "Ignição", 3, str(d["label"]), d["old"], d["new"], str(d["delta"]))

            if "vvt" in self.live_auto_tables and cards_by_id["vvt"]["changed_count"] > 0:
                new_vvt = props["vvt"]
                await asyncio.to_thread(self.client.write_vvt_table_ram, new_vvt)
                self.ram_write_count += 1
                self.dirty_pages.add(7)
                writes += 1
                with self._state_lock:
                    mt.push_snapshot(label="Auto-RAM VANOS")
                    mt.vvt_table = [row[:] for row in new_vvt]
                    mt.clear_observations("vvt")
                for d in cards_by_id["vvt"]["diffs"][:8]:
                    self.record_change("AUTO-RAM", "VANOS", 7, str(d["label"]), d["old"], d["new"], str(d["delta"]))

            if "all_m52" in self.live_auto_tables and p15_writable:
                p15_ids = ("itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay")
                any_p15 = any(cards_by_id[k]["changed_count"] > 0 for k in p15_ids)
                if any_p15:
                    with self._state_lock:
                        new_p15 = mt.build_patched_page15("all_m52")
                    await asyncio.to_thread(self.client.write_m52_page15_ram, new_p15)
                    self.ram_write_count += 1
                    self.dirty_pages.add(15)
                    writes += 1
                    with self._state_lock:
                        mt.push_snapshot(label="Auto-RAM Page 15")
                        mt.page15_cfg = new_p15
                        mt.clear_observations("all_m52")
                    for tid in p15_ids:
                        c = cards_by_id[tid]
                        for d in (c.get("diffs") or [])[:4]:
                            self.record_change("AUTO-RAM", c["name"], 15, str(d["label"]), d["old"], d["new"], str(d["delta"]))
        return writes

    def analyze_csv_bytes(self, filename: str, raw_bytes: bytes) -> Dict[str, Any]:
        text = raw_bytes.decode("utf-8", errors="ignore")
        lines = text.splitlines()
        if not lines:
            raise HTTPException(status_code=400, detail="Empty CSV file")

        tmp_dir = Path(tempfile.gettempdir()) / "m52_copilot_csv"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        saved_path = tmp_dir / Path(filename or "log.csv").name
        saved_path.write_bytes(raw_bytes)
        self._last_csv_path = saved_path

        header_idx = next((i for i, l in enumerate(lines[:15]) if "RPM" in l and ("Time" in l or "TPS" in l)), 0)
        delim = "\t" if "\t" in lines[header_idx] else (";" if ";" in lines[header_idx] else ",")
        reader = csv.DictReader(lines[header_idx:], delimiter=delim)

        def get_f(row: Dict[str, str], keys: List[str], default: float = 0.0) -> float:
            for k in keys:
                if k in row and row[k] not in (None, ""):
                    try:
                        return float(row[k].replace(",", "."))
                    except ValueError:
                        pass
            return default

        offline = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=False)
        rows_processed = 0
        for row in reader:
            rpm = get_f(row, ["RPM", "rpm"], -1.0)
            if rpm < 0:
                continue
            pw = get_f(row, ["PW", "PW1", "PulseWidth"], 2.5)
            offline.process_sample(TelemetrySample(
                t_sec=get_f(row, ["Time", "time"], rows_processed * 0.05),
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
            rows_processed += 1

        report = offline.generate_report()
        snap = offline.snapshot_state()
        self._last_csv_analysis = {
            "filename": Path(filename or "log.csv").name,
            "rows_processed": rows_processed,
            "tuned_cells": snap["tuned_cells"],
            "report": report,
            "sample_cnt": snap["sample_cnt"],
            "smooth_delta": snap["smooth_delta"],
            "itb_switchpoints": snap["itb_switchpoints"],
            "alert_keys": snap["alert_keys"],
        }
        return self._last_csv_analysis


controller = CopilotController()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        yield
    finally:
        await controller.disconnect()


app = FastAPI(title="M52 Virtual Tuner Co-Pilot v3", lifespan=lifespan)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def index():
    idx = STATIC_DIR / "index.html"
    if not idx.exists():
        return HTMLResponse("<h1>M52 Virtual Tuner Co-Pilot</h1><p>index.html not found.</p>")
    return FileResponse(idx)


@app.get("/api/status")
async def api_status():
    return controller.get_status()


@app.get("/api/ports")
async def api_ports():
    return {"ports": list_serial_ports()}


@app.post("/api/mode")
async def api_mode(req: ModeRequest):
    await controller.set_mode(req.mode)
    return {"ok": True, "mode": controller.mode}


@app.post("/api/connect")
async def api_connect(req: ConnectRequest):
    await controller.connect(req.port, scenario=req.scenario)
    return {"ok": True, "status": controller.get_status()}


@app.post("/api/disconnect")
async def api_disconnect():
    await controller.disconnect()
    await controller.broadcast()
    return {"ok": True}


@app.post("/api/voice")
async def api_voice(req: VoiceRequest):
    controller.set_voice(req.enabled)
    await controller.broadcast()
    return {"ok": True, "voice_enabled": controller.voice_enabled}


@app.post("/api/ve/apply-ram")
async def api_apply_ram():
    return await controller.apply_ve_ram()


@app.post("/api/ve/snapshot")
async def api_snapshot():
    return await controller.push_snapshot()


@app.post("/api/ve/undo")
async def api_undo():
    return await controller.undo_ve()


@app.post("/api/ve/burn")
async def api_burn(req: BurnRequest):
    return await controller.burn_manual(confirm=req.confirm)


@app.post("/api/tables/apply-ram")
async def api_tables_apply_ram(req: TableApplyRequest):
    return await controller.apply_table_ram(req.table_id)


@app.post("/api/tables/undo")
async def api_tables_undo():
    return await controller.undo_all_tables()


@app.post("/api/tables/burn")
async def api_tables_burn(req: MultiBurnRequest):
    return await controller.burn_tables_manual(confirm=req.confirm, pages=req.pages)


@app.post("/api/tables/edit-cell")
async def api_tables_edit_cell(req: EditCellRequest):
    return await controller.edit_cell_ram(req)


@app.post("/api/live-auto-apply")
async def api_live_auto_apply(req: LiveAutoApplyRequest):
    return await controller.set_live_auto_apply(req)


@app.post("/api/tutorial/phase")
async def api_tutorial_phase(req: TutorialPhaseRequest):
    controller.set_tutorial_phase(req.phase)
    await controller.broadcast()
    return {"ok": True, "phase": controller.copilot.phase}


@app.post("/api/tutorial/reset-phase")
async def api_tutorial_reset_phase():
    controller.reset_tutorial_phase()
    await controller.broadcast()
    return {"ok": True, "phase": controller.copilot.phase}


@app.post("/api/csv/upload")
async def api_csv_upload(file: UploadFile = File(...)):
    raw = await file.read()
    res = controller.analyze_csv_bytes(file.filename or "log.csv", raw)
    await controller.broadcast()
    return res


@app.post("/api/csv/colab-analyze")
async def api_csv_colab_analyze():
    if controller._last_csv_path is None or not controller._last_csv_path.exists():
        raise HTTPException(status_code=400, detail="Upload a CSV log first in Mode 3")
    try:
        from colab.offload_client import ColabOffloadClient

        cli = ColabOffloadClient()
        res = await asyncio.to_thread(cli.analyze_csv, str(controller._last_csv_path))
        return {
            "ok": True,
            "model": res.model,
            "elapsed_sec": round(res.elapsed_sec, 2),
            "tokens_per_sec": round(res.tokens_per_sec, 1),
            "analysis": res.content,
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Colab GPU offload unavailable: {exc}")


@app.websocket("/ws/telemetry")
async def ws_telemetry(ws: WebSocket):
    await ws.accept()
    controller._ws_clients.add(ws)
    try:
        await ws.send_json(controller.get_status())
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        controller._ws_clients.discard(ws)
