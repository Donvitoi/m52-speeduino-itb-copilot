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
import json
import math
import tempfile
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictBool, StrictInt, field_validator

from copilot.m52_ai_tuner_brain import AITunerBrain, sanitize_ai_action
from copilot.m52_calibration_missions import ALL_TUNING_TARGETS
from copilot.m52_copilot_engine import EngineConfig, M52TunerCoPilot, TelemetrySample
from copilot.m52_multitable_optimizer import M52Page15Config, _clamp_float, _clamp_int, _require_finite
from copilot.serial_tcp_proxy import SerialTCPProxy

P15_SUB_TARGETS: Tuple[str, ...] = ("itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay")

TUNING_TARGET_PRESETS: Dict[str, List[str]] = {
    "all": list(ALL_TUNING_TARGETS),
    "ve_only": ["ve"],
    "ign_only": ["ign"],
    "vanos_only": ["vvt"],
    "itb_ct": ["itb_switch", "nl_tps", "charge_temp"],
    "xtau_only": ["xtau"],
    "ego_only": ["ego_delay"],
    "page15_only": list(P15_SUB_TARGETS),
    "monitor_only": [],
}
from copilot.speeduino_protocol import (
    BurnRefused,
    MIN_FREE_RAM_BYTES,
    SAMPLE_MAX_AGE_S,
    SpeeduinoCRCClient,
    SpeeduinoDisconnected,
    SpeeduinoProtocolError,
    WriteVerifyError,
    list_serial_ports,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_CSV_UPLOAD_BYTES = 20 * 1024 * 1024


class ModeRequest(BaseModel):
    mode: StrictInt


class ConnectRequest(BaseModel):
    port: str = "sim://m52"
    scenario: str = "drive_cycle"


class VoiceRequest(BaseModel):
    enabled: bool


class BurnRequest(BaseModel):
    confirm: Any = False

    @field_validator("confirm", mode="before")
    @classmethod
    def _reject_null_no_coercion(cls, v: Any) -> Any:
        if v is None:
            raise ValueError("confirm cannot be null")
        return v


class TutorialPhaseRequest(BaseModel):
    phase: StrictInt


class TableApplyRequest(BaseModel):
    table_id: str


class MultiBurnRequest(BaseModel):
    confirm: Any = False
    pages: Optional[List[StrictInt]] = None

    @field_validator("confirm", mode="before")
    @classmethod
    def _reject_null_no_coercion(cls, v: Any) -> Any:
        if v is None:
            raise ValueError("confirm cannot be null")
        return v


class EditCellRequest(BaseModel):
    table_id: str
    li: Optional[StrictInt] = None
    ri: Optional[StrictInt] = None
    field: Optional[str] = None
    index: Optional[StrictInt] = None
    value: Any


class LiveAutoApplyRequest(BaseModel):
    enabled: bool
    tables: Optional[List[str]] = None
    interval_sec: Optional[Any] = None


class AutoTunerConfigRequest(BaseModel):
    enabled: Optional[StrictBool] = None
    targets: Optional[List[str]] = None
    preset: Optional[str] = None
    live_auto_apply: Optional[StrictBool] = None


class MissionFocusCellRequest(BaseModel):
    table_id: str = "ve"
    li: Optional[StrictInt] = None
    ri: Optional[StrictInt] = None
    clear: StrictBool = False


class MissionConfirmAdvanceRequest(BaseModel):
    force: StrictBool = False


class MissionGateModeRequest(BaseModel):
    mode: str


class MissionSelectSectorRequest(BaseModel):
    sector_id: StrictInt


class MissionResetSectorRequest(BaseModel):
    sector_id: Optional[StrictInt] = None


class MissionAckKoeoRequest(BaseModel):
    confirm_sensors: StrictBool


class AIConfigRequest(BaseModel):
    provider: Optional[str] = None
    model: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    timeout_sec: Optional[Any] = None


class AIAdviseRequest(BaseModel):
    question: Optional[str] = None
    include_llm: bool = True


class AIApplyActionRequest(BaseModel):
    action_id: str
    confirm: Any = False


def _validate_fresh_ram(
    last_s: Optional[TelemetrySample],
    last_mono: Optional[float],
    cfg_min_ram: int,
) -> Tuple[int, float]:
    if last_s is None or last_mono is None:
        raise HTTPException(status_code=409, detail="Refused: requires a fresh liveData sample (<= 2 s)")
    age = time.monotonic() - last_mono
    if (not math.isfinite(age)) or age < 0.0 or age > SAMPLE_MAX_AGE_S:
        raise HTTPException(status_code=409, detail="Refused: requires a fresh liveData sample (<= 2 s)")
    raw_ram = getattr(last_s, "free_ram_bytes", None)
    if raw_ram is None or isinstance(raw_ram, bool) or not isinstance(raw_ram, (int, float)) or not math.isfinite(raw_ram):
        raise HTTPException(status_code=409, detail="Refused: ECU freeRAM is non-finite or invalid")
    ram_int = int(raw_ram)
    min_ram = max(MIN_FREE_RAM_BYTES, int(cfg_min_ram))
    if ram_int < min_ram:
        raise HTTPException(status_code=409, detail=f"Refused: ECU freeRAM too low ({ram_int} B < {min_ram} B)")
    return ram_int, age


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
        self.copilot.missions.set_stage_gate_mode("manual_confirm")
        self.ai_brain = AITunerBrain()
        self.stage_gate_mode: str = "manual_confirm"
        self._last_broadcast_wall: float = 0.0
        self.client: Optional[SpeeduinoCRCClient] = None
        self.proxy: Optional[SerialTCPProxy] = None
        self._poll_task: Optional[asyncio.Task[None]] = None
        self._ws_clients: Set[WebSocket] = set()
        self._state_lock = threading.RLock()
        self._op_lock = asyncio.Lock()
        self._session_id: int = 0
        self._t0 = time.monotonic()
        self._last_sample_mono: Optional[float] = None
        self._last_csv_path: Optional[Path] = None
        self._last_csv_analysis: Optional[Dict[str, Any]] = None
        self.live_auto_apply: bool = False
        self.live_auto_tables: List[str] = ["ve", "ign", "vvt"]
        self.live_auto_interval_sec: float = 2.0
        self._last_live_auto_ts: float = 0.0
        self.autotuner_enabled: bool = False  # OFF by default so connecting to ECU starts in Monitoring Mode
        self.tuning_targets: List[str] = list(ALL_TUNING_TARGETS)
        self.sim_profile: str = "drive_cycle"
        self._sim_t: float = 0.0
        self._last_poll_wall: float = time.monotonic()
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
            dirty_sorted = sorted(self.dirty_pages)
            if "missions" in snap and isinstance(snap["missions"], dict):
                fc = snap["missions"].get("final_checklist")
                if isinstance(fc, dict):
                    fc["dirty_pages"] = dirty_sorted
            proxy = self.proxy
            snap.update({
                "mode": self.mode,
                "port": self.port,
                "connected": self.connected,
                "voice_enabled": self.voice_enabled,
                "voice_available": self.copilot.voice.enabled or True,
                "ecu_signature": self.ecu_signature,
                "burn_count": self.burn_count,
                "ram_write_count": self.ram_write_count,
                "dirty_pages": dirty_sorted,
                "auto_burn": False,  # Strictly disabled by safety policy
                "tcp_proxy": {
                    "host": "127.0.0.1",
                    "port": proxy.tcp_port if proxy else self.tcp_proxy_port,
                    "running": bool(proxy and proxy.is_running),
                    "active_clients": proxy.active_clients if proxy else 0,
                    "bytes_forwarded": proxy.bytes_forwarded if proxy else 0,
                    "rejected_clients": proxy.rejected_clients if proxy else 0,
                    "last_error": proxy.last_error if proxy else None,
                },
                "ai_tuner": {
                    "config": self.ai_brain.public_config(),
                    "history_count": len(self.ai_brain.history),
                },
                "last_error": self.last_error,
                "csv_analysis": copy.deepcopy(self._last_csv_analysis) if self._last_csv_analysis is not None else None,
                "live_auto_apply": self.live_auto_apply,
                "live_auto_tables": list(self.live_auto_tables),
                "live_auto_interval_sec": self.live_auto_interval_sec,
                "autotuner_enabled": self.autotuner_enabled,
                "tuning_targets": list(self.tuning_targets),
                "tuning_presets": {k: list(v) for k, v in TUNING_TARGET_PRESETS.items()},
                "sim_profile": self.sim_profile,
                "recent_changes": list(self.recent_changes),
            })
            return snap

    async def broadcast(self) -> None:
        if not self._ws_clients:
            return
        payload = self.get_status()
        try:
            text = json.dumps(payload, separators=(",", ":"), allow_nan=False)
        except ValueError:
            text = json.dumps(payload, separators=(",", ":"))
        dead: List[WebSocket] = []
        for ws in list(self._ws_clients):
            try:
                await asyncio.wait_for(ws.send_text(text), timeout=0.45)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._ws_clients.discard(ws)

    def set_voice(self, enabled: bool) -> None:
        with self._state_lock:
            self.voice_enabled = enabled
            self.copilot.voice.set_enabled(enabled)

    def _handle_disconnect_on_write_error(self, client: Optional[SpeeduinoCRCClient]) -> None:
        with self._state_lock:
            if client is not None and self.client is client:
                self._session_id += 1
                self.connected = False
                self.live_auto_apply = False
                self.last_error = "ECU desconectada"
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _assert_page15_writable_locked(self, candidate: Optional[M52Page15Config] = None) -> None:
        mt = self.copilot.multitable
        if "2025.01.7" not in (self.ecu_signature or ""):
            raise HTTPException(
                status_code=409,
                detail=f"Page 15 bloqueada nesta ECU ({self.ecu_signature}). Requer firmware 2025.01.7 M52 v3.",
            )
        if mt.page15_writable is not True:
            raise HTTPException(
                status_code=409,
                detail=f"Page 15 bloqueada nesta ECU ({self.ecu_signature}). Grave o firmware 2025.01.7 M52 v3 e carregue Stage A/B antes.",
            )
        if mt.page15_cfg.is_erased_or_uninitialized():
            raise HTTPException(
                status_code=409,
                detail="Page 15 bloqueada: configuração apagada/não inicializada (0x00/0xFF).",
            )
        if candidate is not None and candidate.is_erased_or_uninitialized():
            raise HTTPException(
                status_code=409,
                detail="Page 15 bloqueada: escrita resultaria em configuração apagada/não inicializada (0x00/0xFF).",
            )

    async def _apply_table_ram_locked(self, table_id: str) -> Dict[str, Any]:
        valid = {"itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "ign", "vvt", "all_m52"}
        if table_id not in valid:
            raise HTTPException(status_code=400, detail=f"Unknown table_id '{table_id}'")
        p15_ids = {"itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "all_m52"}
        with self._state_lock:
            if self.mode != 2:
                raise HTTPException(status_code=400, detail="Multi-table RAM writes require Mode 2")
            mt = self.copilot.multitable
            client = self.client if (self.connected and self.client is not None) else None
            if table_id in p15_ids and self.connected:
                self._assert_page15_writable_locked()
            if table_id == "ign" and self.connected and not mt.ign_loaded:
                raise HTTPException(
                    status_code=409,
                    detail="Ignição (Page 3) não carregada da ECU; escrita bloqueada para evitar sobrescrever com placeholder.",
                )
            if table_id == "vvt" and self.connected and not mt.vvt_loaded:
                raise HTTPException(
                    status_code=409,
                    detail="VANOS/VVT (Page 7) não carregado da ECU; escrita bloqueada para evitar sobrescrever com placeholder.",
                )
            props = mt.compute_proposals()["proposed"]
            new_p15 = mt.build_patched_page15(table_id) if table_id in p15_ids else None
            if new_p15 is not None and self.connected:
                self._assert_page15_writable_locked(candidate=new_p15)
            new_ign = props["ign"] if table_id == "ign" else None
            new_vvt = props["vvt"] if table_id == "vvt" else None

        wrote_pages: List[int] = []
        if client is not None:
            try:
                if new_p15 is not None:
                    await asyncio.to_thread(client.write_m52_page15_ram, new_p15)
                    wrote_pages.append(15)
                if new_ign is not None:
                    await asyncio.to_thread(client.write_ign_table_ram, new_ign)
                    wrote_pages.append(3)
                if new_vvt is not None:
                    await asyncio.to_thread(client.write_vvt_table_ram, new_vvt)
                    wrote_pages.append(7)
            except BurnRefused as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except SpeeduinoDisconnected:
                self._handle_disconnect_on_write_error(client)
                raise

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
            self.copilot.missions.notify_ram_apply(table_id)
            for pg in wrote_pages:
                self.ram_write_count += 1
                self.dirty_pages.add(pg)
            dirty_sorted = sorted(self.dirty_pages)
            rw_count = self.ram_write_count
            b_count = self.burn_count

        log_ids = ["itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay"] if table_id == "all_m52" else [table_id]
        for tid in log_ids:
            card = cards_map.get(tid)
            if card:
                for d in (card.get("diffs") or [])[:6]:
                    self.record_change("APPLY", card["name"], card["page"], str(d["label"]), d["old"], d["new"], str(d["delta"]))

        return {
            "ok": True,
            "table_id": table_id,
            "dirty_pages": dirty_sorted,
            "ram_write_count": rw_count,
            "burn_count": b_count,
        }

    async def apply_table_ram(self, table_id: str) -> Dict[str, Any]:
        async with self._op_lock:
            res = await self._apply_table_ram_locked(table_id)
        await self.broadcast()
        return res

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
                pre_ve = [row[:] for row in self.copilot.current_ve_table]
                mt = self.copilot.multitable
                if mt.snapshots:
                    mt_snap = copy.deepcopy(mt.snapshots[-1])
                else:
                    mt_snap = {
                        "ign": [row[:] for row in mt.ign_table],
                        "vvt": [row[:] for row in mt.vvt_table],
                        "page15": copy.deepcopy(mt.page15_cfg),
                    }
                pre_ign = [row[:] for row in mt.ign_table]
                pre_vvt = [row[:] for row in mt.vvt_table]
                pre_p15 = copy.deepcopy(mt.page15_cfg)
                ign_loaded = mt.ign_loaded
                vvt_loaded = mt.vvt_loaded
                client = self.client if (self.mode == 2 and self.connected and self.client is not None) else None
                p15_can_write = bool(
                    mt.page15_writable
                    and "2025.01.7" in (self.ecu_signature or "")
                    and not mt_snap["page15"].is_erased_or_uninitialized()
                    and getattr(client, "och_m52_ok", True)
                )

            written: List[Tuple[str, Any]] = []
            if client is not None:
                ops: List[Tuple[str, Any, Any]] = [("ve", ve_restored, pre_ve)]
                if ign_loaded:
                    ops.append(("ign", mt_snap["ign"], pre_ign))
                if vvt_loaded:
                    ops.append(("vvt", mt_snap["vvt"], pre_vvt))
                if p15_can_write:
                    ops.append(("page15", mt_snap["page15"], pre_p15))

                def _write_one(kind: str, val: Any) -> None:
                    if kind == "ve":
                        client.write_ve_table_ram(val)
                    elif kind == "ign":
                        client.write_ign_table_ram(val)
                    elif kind == "vvt":
                        client.write_vvt_table_ram(val)
                    elif kind == "page15":
                        client.write_m52_page15_ram(val)

                for kind, target_val, pre_val in ops:
                    try:
                        await asyncio.to_thread(_write_one, kind, target_val)
                        written.append((kind, pre_val))
                    except Exception as exc:
                        if isinstance(exc, SpeeduinoDisconnected):
                            self._handle_disconnect_on_write_error(client)
                            raise
                        for rb_kind, rb_val in reversed(written):
                            try:
                                await asyncio.to_thread(_write_one, rb_kind, rb_val)
                            except Exception:
                                pass
                        if isinstance(exc, BurnRefused):
                            raise HTTPException(status_code=409, detail=str(exc)) from exc
                        raise

            with self._state_lock:
                self.ram_write_count += len(written)
                self.copilot.undo_ve()
                self.copilot.multitable.undo()
                rw_count = self.ram_write_count
                dirty_sorted = sorted(self.dirty_pages)
        self.record_change("UNDO", "Todas", 0, "Multi-Tabela", "alterado", "snapshot anterior", "Undo")
        await self.broadcast()
        return {"ok": True, "ram_write_count": rw_count, "dirty_pages": dirty_sorted}

    async def burn_tables_manual(self, confirm: Any, pages: Optional[List[int]] = None) -> Dict[str, Any]:
        if type(confirm) is not bool or confirm is not True:
            raise HTTPException(status_code=400, detail="Manual EEPROM burn requires strict boolean confirm=true")
        async with self._op_lock:
            with self._state_lock:
                if self.mode != 2 or not self.connected or self.client is None:
                    raise HTTPException(status_code=400, detail="Connect ECU in Mode 2 before burning EEPROM")
                client = self.client
                last_s = self.copilot.last_sample
                last_mono = self._last_sample_mono
                cfg_min_ram = int(self.copilot.cfg.min_free_ram_bytes)
                ram_int, age = _validate_fresh_ram(last_s, last_mono, cfg_min_ram)
                target_pages = sorted(set(pages) if pages else (self.dirty_pages or {2}))
                for pg in target_pages:
                    if isinstance(pg, bool) or pg not in (2, 3, 7, 15):
                        raise HTTPException(status_code=400, detail=f"Unsupported burn page {pg}")
                    if pg == 15:
                        self._assert_page15_writable_locked()
            for pg in target_pages:
                try:
                    await asyncio.to_thread(
                        client.burn_page_manual,
                        pg,
                        confirm=True,
                        free_ram_bytes=ram_int,
                        sample_age_s=age,
                    )
                except BurnRefused as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    raise
                with self._state_lock:
                    self.dirty_pages.discard(pg)
                    self.burn_count += 1
            with self._state_lock:
                self.copilot.last_burn_ts = time.time()
                burn_ts = self.copilot.last_burn_ts
                b_count = self.burn_count
        await self.broadcast()
        return {"ok": True, "burned_pages": target_pages, "burn_count": b_count, "last_burn_ts": burn_ts}

    def set_tutorial_phase(self, phase: int) -> None:
        if phase < 1 or phase > 6:
            raise HTTPException(status_code=400, detail="Phase must be between 1 and 6")
        with self._state_lock:
            self.copilot.set_phase_manual(phase)

    def reset_tutorial_phase(self) -> None:
        with self._state_lock:
            self.copilot.reset_current_phase_validation()

    async def _disconnect_locked(self) -> None:
        with self._state_lock:
            self._session_id += 1
            self.connected = False
            self.live_auto_apply = False
            self._last_sample_mono = None
            self.dirty_pages.clear()
            poll_task = self._poll_task
            proxy = self.proxy
            client = self.client
            self._poll_task = None
            self.proxy = None
            self.client = None
        if poll_task is not None and poll_task is not asyncio.current_task():
            poll_task.cancel()
            await asyncio.wait({poll_task}, timeout=2.0)
        if proxy is not None:
            await proxy.stop()
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    async def disconnect(self) -> None:
        async with self._op_lock:
            await self._disconnect_locked()

    async def set_mode(self, mode: int) -> None:
        if mode not in (1, 2, 3):
            raise HTTPException(status_code=400, detail="Mode must be 1, 2, or 3")
        async with self._op_lock:
            if self.mode != mode:
                await self._disconnect_locked()
                with self._state_lock:
                    self.mode = mode
        await self.broadcast()

    async def connect(self, port: str, scenario: str = "drive_cycle") -> None:
        # Retired as a tuning tool: replaying the owner's logs showed it writing the wrong VE row (stale itbLoad), moving the load axis and
        # re-applying what Undo removed. It stays only as the simulator behind the protocol tests.
        if not port.startswith(("sim://", "fake://")):
            raise HTTPException(status_code=409, detail="Este painel não acerta mais o carro. Use o plugin M52 Co-Pilot dentro do TunerStudio (Tools → M52 Co-Pilot).")
        eff_scenario = scenario
        if port == "sim://m52-guided" and scenario == "drive_cycle":
            eff_scenario = "guided_autotune"
        elif port == "sim://m52-guided-fast" and scenario == "drive_cycle":
            eff_scenario = "guided_autotune_fast"
        is_guided_sim = port.startswith("sim://") and eff_scenario in ("guided_autotune", "guided_autotune_fast")

        async with self._op_lock:
            await self._disconnect_locked()
            with self._state_lock:
                self.port = port
                self.sim_profile = eff_scenario if port.startswith("sim://") else "hardware_ecu"
                self.last_error = None
                self._t0 = time.monotonic()
                self._sim_t = 0.0
                self._last_poll_wall = self._t0
                cur_mode = self.mode

            if cur_mode == 3:
                raise HTTPException(status_code=400, detail="Switch to Mode 1 or Mode 2 before connecting ECU")

            try:
                if cur_mode == 2:
                    from copilot.speeduino_protocol import SimulatedSpeeduinoECU

                    sim = SimulatedSpeeduinoECU(scenario=eff_scenario) if port.startswith("sim://") else None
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
                    with self._state_lock:
                        self._session_id += 1
                        session_id = self._session_id
                        self.client = client
                        self.ecu_signature = ecu_sig_str
                        self.dirty_pages.clear()
                        self.recent_changes.clear()
                        if p15_writable and "all_m52" not in self.live_auto_tables:
                            self.live_auto_tables.append("all_m52")
                        # Real ECU & classic sim start in Monitoring Mode (Auto-Tuner OFF);
                        # Guided demo profiles start with Auto-Tuner ON + live RAM tuning so the full progression runs.
                        if is_guided_sim:
                            if not self.tuning_targets:
                                self.tuning_targets = list(ALL_TUNING_TARGETS)
                            self.autotuner_enabled = True
                            self.live_auto_apply = True
                            self._sync_live_tables_from_targets_locked()
                        else:
                            self.autotuner_enabled = False
                            self.live_auto_apply = False
                        self.copilot = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=self.voice_enabled)
                        # Real ECU, classic sim, and study guided sim use manual_confirm (full ROI + coherence review);
                        # guided_autotune_fast uses auto_advance for continuous demo playback.
                        gate_mode = "auto_advance" if eff_scenario == "guided_autotune_fast" else "manual_confirm"
                        self.stage_gate_mode = gate_mode
                        self.copilot.missions.set_stage_gate_mode(gate_mode)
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
                        self.copilot.set_ecu_meta(ecu_sig_str, p15_writable)
                        self.copilot.missions.set_active_targets(self.tuning_targets)
                        self.connected = True
                    self._poll_task = asyncio.create_task(self._poll_loop(session_id))
                elif cur_mode == 1:
                    from copilot.speeduino_protocol import SimulatedSpeeduinoECU

                    sim = SimulatedSpeeduinoECU(scenario=eff_scenario) if port.startswith("sim://") else None
                    with self._state_lock:
                        self._session_id += 1
                        session_id = self._session_id
                    proxy = SerialTCPProxy(
                        port=port,
                        tcp_port=self.tcp_proxy_port,
                        on_sample=lambda s, sid=session_id: self._on_proxy_sample(s, sid),
                        sim_ecu=sim,
                        on_error=lambda m, sid=session_id: self._on_proxy_error(m, sid),
                    )
                    await proxy.start()
                    with self._state_lock:
                        self.proxy = proxy
                        self.ecu_signature = f"TCP Proxy 127.0.0.1:{proxy.tcp_port} -> {port}"
                        self.autotuner_enabled = False
                        self.live_auto_apply = False
                        self.copilot = M52TunerCoPilot(cfg=EngineConfig(), voice_enabled=self.voice_enabled)
                        self.copilot.set_ecu_meta(self.ecu_signature, False)
                        self.copilot.missions.set_active_targets(self.tuning_targets)
                        self.connected = True
                    self._poll_task = asyncio.create_task(self._proxy_broadcast_loop(session_id))
            except HTTPException:
                raise
            except Exception as exc:
                with self._state_lock:
                    self.connected = False
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    err_detail = self.last_error
                await self.broadcast()
                raise HTTPException(status_code=502, detail=err_detail) from exc
        await self.broadcast()

    def _on_proxy_sample(self, sample: TelemetrySample, session_id: Optional[int] = None) -> None:
        with self._state_lock:
            if session_id is not None and self._session_id != session_id:
                return
            self.copilot.process_sample(sample)
            self._last_sample_mono = time.monotonic()

    def _on_proxy_error(self, msg: str, session_id: Optional[int] = None) -> None:
        with self._state_lock:
            if session_id is not None and self._session_id != session_id:
                return
            self.last_error = msg
            self.connected = False
            self.live_auto_apply = False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.call_soon(lambda: None if loop.is_closed() else loop.create_task(self.broadcast()))

    async def _poll_loop(self, session_id: Optional[int] = None) -> None:
        consec_failures = 0
        try:
            while True:
                poll_sleep = 0.1
                with self._state_lock:
                    sid = self._session_id if session_id is None else session_id
                    if self._session_id != sid or not self.connected or self.client is None:
                        break
                    client = self.client
                    now_wall = time.monotonic()
                    sim = getattr(client, "sim_ecu", None)
                    if sim is not None and getattr(sim, "is_guided", False):
                        dt_wall = max(0.01, min(0.25, now_wall - self._last_poll_wall))
                        self._last_poll_wall = now_wall
                        # Cap dt_sim <= 0.16s so transport delay history lookup (<= 0.12s err) never misses
                        dt_sim = min(0.16, dt_wall * float(getattr(sim, "time_scale", 1.0)))
                        self._sim_t += dt_sim
                        t_sec = self._sim_t
                        msnap = self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages))
                        sim.update_guided_state(msnap, sim_t=t_sec)
                        poll_sleep = 0.05 if float(getattr(sim, "time_scale", 1.0)) > 1.5 else 0.1
                    else:
                        self._last_poll_wall = now_wall
                        t_sec = now_wall - self._t0
                try:
                    sample = await asyncio.to_thread(client.read_live_data, t_sec)
                    with self._state_lock:
                        if self._session_id != sid or not self.connected or self.client is not client:
                            break
                        self.copilot.process_sample(sample)
                        self._last_sample_mono = time.monotonic()
                        if not getattr(client, "och_m52_ok", False):
                            self.copilot.multitable.page15_writable = False
                        self.last_error = None
                    consec_failures = 0
                    await self._run_live_auto_apply_tick()
                except SpeeduinoDisconnected:
                    with self._state_lock:
                        if self._session_id != sid:
                            break
                        self.connected = False
                        self.live_auto_apply = False
                        self.last_error = "ECU desconectada"
                    try:
                        client.close()
                    except Exception:
                        pass
                    await self.broadcast()
                    break
                except Exception as exc:
                    consec_failures += 1
                    with self._state_lock:
                        if self._session_id != sid:
                            break
                        self.last_error = str(exc)
                        should_drop = consec_failures >= 5
                        if should_drop:
                            self.connected = False
                            self.live_auto_apply = False
                            self.last_error = "ECU desconectada"
                    if should_drop:
                        try:
                            client.close()
                        except Exception:
                            pass
                        await self.broadcast()
                        break
                # Throttle WS broadcasts to <= 10 Hz (Canvas interpolates smoothly at 60fps!)
                now_b = time.monotonic()
                if (now_b - self._last_broadcast_wall) >= 0.10:
                    self._last_broadcast_wall = now_b
                    await self.broadcast()
                await asyncio.sleep(poll_sleep)
        except asyncio.CancelledError:
            pass

    async def _proxy_broadcast_loop(self, session_id: Optional[int] = None) -> None:
        try:
            while True:
                with self._state_lock:
                    if (session_id is not None and self._session_id != session_id) or not self.connected or self.proxy is None:
                        break
                await self.broadcast()
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            pass

    async def _apply_ve_ram_locked(self) -> Dict[str, Any]:
        with self._state_lock:
            if self.mode != 2:
                raise HTTPException(status_code=400, detail="RAM write is only available in Mode 2 (Standalone Super-AutoTune)")
            target_ve, changes, _ = self.copilot.compute_target_ve_table()
            client = self.client if (self.connected and self.client is not None) else None
        wrote = False
        if client is not None:
            try:
                await asyncio.to_thread(client.write_ve_table_ram, target_ve)
                wrote = True
            except BurnRefused as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except SpeeduinoDisconnected:
                self._handle_disconnect_on_write_error(client)
                raise
        with self._state_lock:
            self.copilot.apply_ve_to_local_state(target_ve, label=f"RAM Clamp ±8% ({len(changes)} cél.)")
            snap_count = len(self.copilot.ve_snapshots)
            if wrote:
                self.ram_write_count += 1
                self.dirty_pages.add(2)
            rw_count = self.ram_write_count
            b_count = self.burn_count
        for c in changes[:12]:
            self.record_change("APPLY", "VE", 2, f"{int(c['load'])}@{int(c['rpm'])}", c["old"], c["new"], f"{c['new']-c['old']:+d}")
        return {
            "ok": True,
            "changed_cells": len(changes),
            "changes": changes,
            "ram_write_count": rw_count,
            "burn_count": b_count,
            "snapshot_count": snap_count,
        }

    async def apply_ve_ram(self) -> Dict[str, Any]:
        async with self._op_lock:
            res = await self._apply_ve_ram_locked()
        await self.broadcast()
        return res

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
                client = self.client if (self.mode == 2 and self.connected and self.client is not None) else None
            wrote = False
            if client is not None:
                try:
                    await asyncio.to_thread(client.write_ve_table_ram, restored)
                    wrote = True
                except BurnRefused as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    raise
            with self._state_lock:
                self.copilot.undo_ve()
                snap_count = len(self.copilot.ve_snapshots)
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(2)
                rw_count = self.ram_write_count
        self.record_change("UNDO", "VE", 2, "Tabela VE", "alterado", "snapshot anterior", "Undo")
        await self.broadcast()
        return {
            "ok": True,
            "snapshot_count": snap_count,
            "ram_write_count": rw_count,
        }

    async def burn_manual(self, confirm: Any) -> Dict[str, Any]:
        if type(confirm) is not bool or confirm is not True:
            raise HTTPException(status_code=400, detail="Manual EEPROM burn requires strict boolean confirm=true")
        async with self._op_lock:
            with self._state_lock:
                if self.mode != 2 or not self.connected or self.client is None:
                    raise HTTPException(status_code=400, detail="Connect ECU in Mode 2 before burning EEPROM")
                client = self.client
                last_s = self.copilot.last_sample
                last_mono = self._last_sample_mono
                cfg_min_ram = int(self.copilot.cfg.min_free_ram_bytes)
            ram_int, age = _validate_fresh_ram(last_s, last_mono, cfg_min_ram)
            try:
                await asyncio.to_thread(
                    client.burn_ve_page_manual,
                    confirm=True,
                    free_ram_bytes=ram_int,
                    sample_age_s=age,
                )
            except BurnRefused as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except SpeeduinoDisconnected:
                self._handle_disconnect_on_write_error(client)
                raise
            with self._state_lock:
                self.dirty_pages.discard(2)
                self.burn_count += 1
                self.copilot.last_burn_ts = time.time()
                burn_ts = self.copilot.last_burn_ts
                b_count = self.burn_count
        await self.broadcast()
        return {"ok": True, "burn_count": b_count, "last_burn_ts": burn_ts}

    async def _edit_cell_ram_locked(self, req: EditCellRequest) -> Dict[str, Any]:
        if req.table_id not in ("ve", "ign", "vvt", "page15"):
            raise HTTPException(status_code=400, detail=f"Unsupported edit table_id '{req.table_id}'")
        with self._state_lock:
            if self.mode != 2:
                raise HTTPException(status_code=400, detail="Live RAM edits require Mode 2")
            client = self.client if (self.connected and self.client is not None) else None

        old_val: Any = None
        new_val: Any = None
        if req.table_id == "ve":
            if req.li is None or req.ri is None or isinstance(req.li, bool) or isinstance(req.ri, bool):
                raise HTTPException(status_code=400, detail="Missing/invalid li/ri for VE cell edit")
            with self._state_lock:
                n_l = len(self.copilot.cfg.load_bins)
                n_r = len(self.copilot.cfg.rpm_bins)
                if not (0 <= req.li < n_l and 0 <= req.ri < n_r):
                    raise HTTPException(status_code=400, detail=f"VE cell out of range: ({req.li}, {req.ri})")
                try:
                    fv = _require_finite(req.value, "value")
                    clamped_ve = max(1, min(255, int(round(fv))))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                ve_copy = [row[:] for row in self.copilot.current_ve_table]
                ve_copy[req.li][req.ri] = clamped_ve
                lbl = f"{int(self.copilot.cfg.load_bins[req.li])}@{int(self.copilot.cfg.rpm_bins[req.ri])}"
            wrote = False
            if client is not None:
                try:
                    await asyncio.to_thread(client.write_ve_table_ram, ve_copy)
                    wrote = True
                except BurnRefused as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    raise
            with self._state_lock:
                try:
                    old_val, new_val = self.copilot.edit_ve_cell(req.li, req.ri, fv)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(2)
            self.record_change("MANUAL", "VE", 2, lbl, old_val, new_val, f"{int(new_val) - int(old_val):+d}")

        elif req.table_id == "ign":
            if req.li is None or req.ri is None or isinstance(req.li, bool) or isinstance(req.ri, bool):
                raise HTTPException(status_code=400, detail="Missing/invalid li/ri for Ignition cell edit")
            with self._state_lock:
                mt = self.copilot.multitable
                if self.connected and not mt.ign_loaded:
                    raise HTTPException(
                        status_code=409,
                        detail="Ignição (Page 3) não carregada da ECU; escrita bloqueada para evitar sobrescrever com placeholder.",
                    )
                if not (0 <= req.li < 16 and 0 <= req.ri < 16):
                    raise HTTPException(status_code=400, detail=f"Ignition cell out of range: ({req.li}, {req.ri})")
                try:
                    fv = _require_finite(req.value, "value")
                    max_ceil = 28 if mt.ign_load_bins[req.li] >= 85.0 else 42
                    clamped_ign = _clamp_int(fv, 6, max_ceil)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                ign_copy = [row[:] for row in mt.ign_table]
                ign_copy[req.li][req.ri] = clamped_ign
                lbl = f"{int(mt.ign_load_bins[req.li])}%@{int(mt.ign_rpm_bins[req.ri])}"
            wrote = False
            if client is not None:
                try:
                    await asyncio.to_thread(client.write_ign_table_ram, ign_copy)
                    wrote = True
                except BurnRefused as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    raise
            with self._state_lock:
                try:
                    old_val, new_val = self.copilot.multitable.edit_ign_cell(req.li, req.ri, fv)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(3)
            self.record_change("MANUAL", "Ignição", 3, lbl, old_val, new_val, f"{int(new_val) - int(old_val):+d}°")

        elif req.table_id == "vvt":
            if req.li is None or req.ri is None or isinstance(req.li, bool) or isinstance(req.ri, bool):
                raise HTTPException(status_code=400, detail="Missing/invalid li/ri for VVT cell edit")
            with self._state_lock:
                mt = self.copilot.multitable
                if self.connected and not mt.vvt_loaded:
                    raise HTTPException(
                        status_code=409,
                        detail="VANOS/VVT (Page 7) não carregado da ECU; escrita bloqueada para evitar sobrescrever com placeholder.",
                    )
                if not (0 <= req.li < 8 and 0 <= req.ri < 8):
                    raise HTTPException(status_code=400, detail=f"VVT cell out of range: ({req.li}, {req.ri})")
                try:
                    fv = _require_finite(req.value, "value")
                    clamped_vvt = round(_clamp_float(fv, 0.0, 100.0) * 2.0) / 2.0
                except (TypeError, ValueError, OverflowError) as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                vvt_copy = [row[:] for row in mt.vvt_table]
                vvt_copy[req.li][req.ri] = clamped_vvt
                lbl = f"L{int(mt.vvt_load_bins[req.li])}@R{int(mt.vvt_rpm_bins[req.ri])}"
            wrote = False
            if client is not None:
                try:
                    await asyncio.to_thread(client.write_vvt_table_ram, vvt_copy)
                    wrote = True
                except BurnRefused as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    raise
            with self._state_lock:
                try:
                    old_val, new_val = self.copilot.multitable.edit_vvt_cell(req.li, req.ri, fv)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(7)
            self.record_change("MANUAL", "VANOS", 7, lbl, old_val, new_val, f"{float(new_val) - float(old_val):+.1f}%")

        else:  # page15
            if not req.field:
                raise HTTPException(status_code=400, detail="Missing field for Page 15 edit")
            if isinstance(req.index, bool):
                raise HTTPException(status_code=400, detail="Invalid bool index for Page 15 edit")
            with self._state_lock:
                mt = self.copilot.multitable
                if self.connected:
                    self._assert_page15_writable_locked()
                p15_copy = copy.deepcopy(mt.page15_cfg)
                try:
                    old_val, new_val = p15_copy.apply_field_edit(req.field, req.value, req.index)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                if self.connected:
                    self._assert_page15_writable_locked(candidate=p15_copy)
            wrote = False
            if client is not None:
                try:
                    await asyncio.to_thread(client.write_m52_page15_ram, p15_copy)
                    wrote = True
                except BurnRefused as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    raise
            with self._state_lock:
                mt = self.copilot.multitable
                mt.push_snapshot(label=f"Manual P15 {req.field}")
                mt.page15_cfg = p15_copy
                if wrote:
                    self.ram_write_count += 1
                    self.dirty_pages.add(15)
            cell_lbl = f"{req.field}[{req.index}]" if req.index is not None else req.field
            self.record_change("MANUAL", "Page 15", 15, cell_lbl, old_val, new_val, "")

        with self._state_lock:
            dirty_sorted = sorted(self.dirty_pages)
            rw_count = self.ram_write_count
            b_count = self.burn_count
        return {
            "ok": True,
            "table_id": req.table_id,
            "old": old_val,
            "new": new_val,
            "dirty_pages": dirty_sorted,
            "ram_write_count": rw_count,
            "burn_count": b_count,
        }

    async def edit_cell_ram(self, req: EditCellRequest) -> Dict[str, Any]:
        async with self._op_lock:
            res = await self._edit_cell_ram_locked(req)
        await self.broadcast()
        return res

    def _sync_live_tables_from_targets_locked(self) -> None:
        tset = set(self.tuning_targets)
        tables: List[str] = []
        for k in ("ve", "ign", "vvt"):
            if k in tset:
                tables.append(k)
        if any(k in tset for k in P15_SUB_TARGETS):
            tables.append("all_m52")
        self.live_auto_tables = tables

    def _sync_targets_from_live_tables_locked(self, tables: List[str]) -> None:
        tset = set(tables)
        targets: List[str] = []
        for k in ("ve", "ign", "vvt"):
            if k in tset:
                targets.append(k)
        if "all_m52" in tset:
            prev_p15 = [k for k in self.tuning_targets if k in P15_SUB_TARGETS]
            targets.extend(prev_p15 if prev_p15 else list(P15_SUB_TARGETS))
        else:
            for k in P15_SUB_TARGETS:
                if k in tset:
                    targets.append(k)
        self.tuning_targets = list(dict.fromkeys(targets))
        self.copilot.missions.set_active_targets(self.tuning_targets)

    async def set_autotuner_config(self, req: AutoTunerConfigRequest) -> Dict[str, Any]:
        valid_targets = set(ALL_TUNING_TARGETS)
        new_targets: Optional[List[str]] = None
        new_enabled: Optional[bool] = req.enabled
        new_live_auto: Optional[bool] = req.live_auto_apply

        if req.preset is not None:
            if req.preset not in TUNING_TARGET_PRESETS:
                raise HTTPException(status_code=400, detail=f"Unknown preset '{req.preset}'")
            new_targets = list(TUNING_TARGET_PRESETS[req.preset])
            if req.preset == "monitor_only":
                new_enabled = False
                new_live_auto = False

        if req.targets is not None:
            bad = [t for t in req.targets if t not in valid_targets]
            if bad:
                raise HTTPException(status_code=400, detail=f"Invalid tuning_targets: {bad}")
            new_targets = list(dict.fromkeys(req.targets))

        async with self._op_lock:
            with self._state_lock:
                if new_targets is not None:
                    self.tuning_targets = new_targets
                    self._sync_live_tables_from_targets_locked()
                    self.copilot.missions.set_active_targets(self.tuning_targets)
                if new_enabled is not None:
                    self.autotuner_enabled = bool(new_enabled)
                    if not self.autotuner_enabled:
                        self.live_auto_apply = False
                if new_live_auto is not None:
                    self.live_auto_apply = bool(new_live_auto) and self.autotuner_enabled
                if not self.tuning_targets:
                    self.live_auto_apply = False
                res = {
                    "ok": True,
                    "autotuner_enabled": self.autotuner_enabled,
                    "tuning_targets": list(self.tuning_targets),
                    "live_auto_apply": self.live_auto_apply,
                    "live_auto_tables": list(self.live_auto_tables),
                }
        await self.broadcast()
        return res

    async def set_live_auto_apply(self, req: LiveAutoApplyRequest) -> Dict[str, Any]:
        valid_tables = {"ve", "ign", "vvt", "all_m52", *P15_SUB_TARGETS}
        new_tables: Optional[List[str]] = None
        new_interval: Optional[float] = None
        if req.tables is not None:
            bad = [t for t in req.tables if t not in valid_tables]
            if bad:
                raise HTTPException(status_code=400, detail=f"Invalid live_auto_tables: {bad}")
            new_tables = list(dict.fromkeys(req.tables))
        if req.interval_sec is not None:
            try:
                iv = _require_finite(req.interval_sec, "interval_sec")
            except (TypeError, ValueError, OverflowError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            new_interval = max(1.5, min(10.0, iv))
        async with self._op_lock:
            with self._state_lock:
                if new_tables is not None:
                    self.live_auto_tables = new_tables
                    self._sync_targets_from_live_tables_locked(new_tables)
                if new_interval is not None:
                    self.live_auto_interval_sec = new_interval
                self.live_auto_apply = bool(req.enabled)
                if self.live_auto_apply:
                    # Enabling live auto-apply implicitly activates master Auto-Tuner (backward compatible)
                    self.autotuner_enabled = True
                    if not self.tuning_targets:
                        self.tuning_targets = list(ALL_TUNING_TARGETS)
                        self._sync_live_tables_from_targets_locked()
                        self.copilot.missions.set_active_targets(self.tuning_targets)
                res = {
                    "ok": True,
                    "autotuner_enabled": self.autotuner_enabled,
                    "tuning_targets": list(self.tuning_targets),
                    "live_auto_apply": self.live_auto_apply,
                    "live_auto_tables": list(self.live_auto_tables),
                    "live_auto_interval_sec": self.live_auto_interval_sec,
                }
        await self.broadcast()
        return res

    async def _run_live_auto_apply_tick(self, force: bool = False) -> int:
        with self._state_lock:
            if not self.live_auto_apply or self.mode != 2 or not self.connected or self.client is None:
                return 0
            now = time.monotonic()
            sim = getattr(self.client, "sim_ecu", None)
            scale = float(getattr(sim, "time_scale", 1.0)) if (sim is not None and getattr(sim, "is_guided", False)) else 1.0
            eff_interval = max(0.5, self.live_auto_interval_sec / max(1.0, scale))
            if not force and (now - self._last_live_auto_ts) < eff_interval:
                return 0

        writes = 0
        async with self._op_lock:
            with self._state_lock:
                if not self.live_auto_apply or self.mode != 2 or not self.connected or self.client is None:
                    return 0
                client = self.client
                last_s = self.copilot.last_sample
                last_mono = self._last_sample_mono
                cfg_min_ram = int(self.copilot.cfg.min_free_ram_bytes)
                crit_clt = float(self.copilot.cfg.critical_clt_alert_c)
                tables_enabled = set(self.live_auto_tables)
                targets_enabled = set(self.tuning_targets)
                try:
                    _validate_fresh_ram(last_s, last_mono, cfg_min_ram)
                except HTTPException:
                    return 0
                if last_s is None or (not math.isfinite(last_s.clt)) or last_s.clt >= crit_clt:
                    return 0
                self._last_live_auto_ts = time.monotonic()

            # 1) VE Table (Page 2)
            if "ve" in tables_enabled:
                with self._state_lock:
                    target_ve, ve_changes, _ = self.copilot.compute_target_ve_table()
                if ve_changes:
                    try:
                        await asyncio.to_thread(client.write_ve_table_ram, target_ve)
                    except SpeeduinoDisconnected:
                        self._handle_disconnect_on_write_error(client)
                        return writes
                    except (BurnRefused, WriteVerifyError, SpeeduinoProtocolError, OSError) as exc:
                        with self._state_lock:
                            self.last_error = str(exc)
                    else:
                        writes += 1
                        with self._state_lock:
                            self.ram_write_count += 1
                            self.dirty_pages.add(2)
                            self.copilot.apply_ve_to_local_state(target_ve, label="Auto-RAM VE", reset_validation=False)
                        for c in ve_changes[:8]:
                            self.record_change("AUTO-RAM", "VE", 2, f"{int(c['load'])}@{int(c['rpm'])}", c["old"], c["new"], f"{c['new'] - c['old']:+d}")

            # 2) Multi-table proposals (Ignição, VANOS, Page 15)
            with self._state_lock:
                mt = self.copilot.multitable
                res = mt.compute_proposals()
                cards_by_id = {c["id"]: c for c in res["cards"]}
                props = res["proposed"]
                ign_loaded = bool(mt.ign_loaded)
                vvt_loaded = bool(mt.vvt_loaded)
                p15_ok = bool(
                    mt.page15_writable is True
                    and "2025.01.7" in (self.ecu_signature or "")
                    and not mt.page15_cfg.is_erased_or_uninitialized()
                    and getattr(client, "och_m52_ok", False)
                )

            if "ign" in tables_enabled and ign_loaded and cards_by_id["ign"]["changed_count"] > 0:
                new_ign = props["ign"]
                try:
                    await asyncio.to_thread(client.write_ign_table_ram, new_ign)
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    return writes
                except (BurnRefused, WriteVerifyError, SpeeduinoProtocolError, OSError) as exc:
                    with self._state_lock:
                        self.last_error = str(exc)
                else:
                    writes += 1
                    with self._state_lock:
                        self.ram_write_count += 1
                        self.dirty_pages.add(3)
                        mt.push_snapshot(label="Auto-RAM Ignição")
                        mt.ign_table = [row[:] for row in new_ign]
                        mt.clear_observations("ign")
                        self.copilot.missions.notify_ram_apply("ign")
                    for d in cards_by_id["ign"]["diffs"][:8]:
                        self.record_change("AUTO-RAM", "Ignição", 3, str(d["label"]), d["old"], d["new"], str(d["delta"]))

            if "vvt" in tables_enabled and vvt_loaded and cards_by_id["vvt"]["changed_count"] > 0:
                new_vvt = props["vvt"]
                try:
                    await asyncio.to_thread(client.write_vvt_table_ram, new_vvt)
                except SpeeduinoDisconnected:
                    self._handle_disconnect_on_write_error(client)
                    return writes
                except (BurnRefused, WriteVerifyError, SpeeduinoProtocolError, OSError) as exc:
                    with self._state_lock:
                        self.last_error = str(exc)
                else:
                    writes += 1
                    with self._state_lock:
                        self.ram_write_count += 1
                        self.dirty_pages.add(7)
                        mt.push_snapshot(label="Auto-RAM VANOS")
                        mt.vvt_table = [row[:] for row in new_vvt]
                        mt.clear_observations("vvt")
                        self.copilot.missions.notify_ram_apply("vvt")
                    for d in cards_by_id["vvt"]["diffs"][:8]:
                        self.record_change("AUTO-RAM", "VANOS", 7, str(d["label"]), d["old"], d["new"], str(d["delta"]))

            if "all_m52" in tables_enabled:
                p15_scoped = [tid for tid in P15_SUB_TARGETS if tid in targets_enabled]
                enabled_p15_ids = p15_scoped if p15_scoped else list(P15_SUB_TARGETS)
            else:
                enabled_p15_ids = [tid for tid in P15_SUB_TARGETS if tid in tables_enabled]
            if enabled_p15_ids and p15_ok:
                changed_p15_ids = [tid for tid in enabled_p15_ids if cards_by_id[tid]["changed_count"] > 0]
                if changed_p15_ids:
                    with self._state_lock:
                        new_p15 = copy.deepcopy(mt.page15_cfg)
                        if "itb_switch" in changed_p15_ids:
                            new_p15.itb_switch_tps_pct = list(props["itb_switch"])
                        if "nl_tps" in changed_p15_ids:
                            new_p15.nl_tps_out_vals_pct = list(props["nl_tps"])
                        if "charge_temp" in changed_p15_ids:
                            new_p15.ct_clt_weight_low, new_p15.ct_clt_weight_high = (
                                list(props["charge_temp"][0]),
                                list(props["charge_temp"][1]),
                            )
                        if "xtau" in changed_p15_ids:
                            new_p15.xtau_puddle_frac, new_p15.xtau_evap_ms, new_p15.xtau_rpm_mult = (
                                list(props["xtau"][0]),
                                list(props["xtau"][1]),
                                list(props["xtau"][2]),
                            )
                        if "ego_delay" in changed_p15_ids:
                            new_p15.ego_delay_ms = list(props["ego_delay"])
                    if not new_p15.is_erased_or_uninitialized():
                        try:
                            await asyncio.to_thread(client.write_m52_page15_ram, new_p15)
                        except SpeeduinoDisconnected:
                            self._handle_disconnect_on_write_error(client)
                            return writes
                        except (BurnRefused, WriteVerifyError, SpeeduinoProtocolError, OSError) as exc:
                            with self._state_lock:
                                self.last_error = str(exc)
                        else:
                            writes += 1
                            with self._state_lock:
                                self.ram_write_count += 1
                                self.dirty_pages.add(15)
                                mt.push_snapshot(label=f"Auto-RAM Page 15 ({','.join(changed_p15_ids)})")
                                mt.page15_cfg = new_p15
                                for tid in changed_p15_ids:
                                    mt.clear_observations(tid)
                                    self.copilot.missions.notify_ram_apply(tid)
                            for tid in changed_p15_ids:
                                c = cards_by_id[tid]
                                for d in (c.get("diffs") or [])[:4]:
                                    self.record_change("AUTO-RAM", c["name"], 15, str(d["label"]), d["old"], d["new"], str(d["delta"]))
        return writes

    def set_mission_focus_cell(self, req: MissionFocusCellRequest) -> Dict[str, Any]:
        with self._state_lock:
            if req.clear or req.li is None or req.ri is None:
                self.copilot.missions.clear_focus_cell()
            else:
                try:
                    self.copilot.missions.set_focus_cell(req.table_id, int(req.li), int(req.ri), self.copilot)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            return self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages))

    def confirm_mission_advance(self, force: bool = False) -> Dict[str, Any]:
        with self._state_lock:
            ok, msg, details = self.copilot.missions.confirm_advance(self.copilot, force_override=bool(force))
            if not ok:
                raise HTTPException(status_code=409, detail=msg)
            return {
                "ok": True,
                "message": msg,
                **details,
                "missions": self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages)),
            }

    def set_mission_gate_mode(self, mode: str) -> Dict[str, Any]:
        with self._state_lock:
            try:
                m = self.copilot.missions.set_stage_gate_mode(mode)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            self.stage_gate_mode = m
            return {
                "ok": True,
                "stage_gate_mode": m,
                "missions": self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages)),
            }

    def get_missions_state(self) -> Dict[str, Any]:
        with self._state_lock:
            return self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages))

    def select_mission_sector(self, sector_id: int) -> Dict[str, Any]:
        with self._state_lock:
            try:
                self.copilot.missions.select_sector(sector_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages))

    def reset_mission_sector(self, sector_id: Optional[int] = None) -> Dict[str, Any]:
        with self._state_lock:
            try:
                self.copilot.missions.reset_sector(sector_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages))

    def reset_all_missions(self) -> Dict[str, Any]:
        with self._state_lock:
            self.copilot.missions.reset_all()
            return self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages))

    def ack_mission_koeo(self, confirm_sensors: bool) -> Dict[str, Any]:
        if type(confirm_sensors) is not bool or confirm_sensors is not True:
            raise HTTPException(status_code=400, detail="KOEO acknowledgement requires strict boolean confirm_sensors=true")
        with self._state_lock:
            ok, msg, details = self.copilot.missions.ack_koeo(self.copilot)
            if not ok:
                raise HTTPException(status_code=409, detail=msg)
            return {
                "ok": True,
                "message": msg,
                **details,
                "missions": self.copilot.missions.snapshot_state(self.copilot, dirty_pages=sorted(self.dirty_pages)),
            }

    def get_ai_config(self) -> Dict[str, Any]:
        with self._state_lock:
            return self.ai_brain.public_config()

    def update_ai_config(self, req: AIConfigRequest) -> Dict[str, Any]:
        with self._state_lock:
            try:
                return self.ai_brain.update_config(
                    provider=req.provider,
                    model=req.model,
                    base_url=req.base_url,
                    api_key=req.api_key,
                    timeout_sec=req.timeout_sec,
                )
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def ai_advise(self, question: Optional[str] = None, include_llm: bool = True) -> Dict[str, Any]:
        with self._state_lock:
            cp = self.copilot
            cp_snap = cp.snapshot_state()
            m_snap = cp.missions.snapshot_state(cp, dirty_pages=sorted(self.dirty_pages))
            meta = {
                "mode": self.mode,
                "connected": self.connected,
                "ecu_signature": self.ecu_signature,
                "dirty_pages": sorted(self.dirty_pages),
            }
        return await asyncio.to_thread(
            self.ai_brain.advise,
            cp,
            cp_snap,
            m_snap,
            meta,
            question,
            bool(include_llm),
            self._state_lock,
        )

    async def apply_ai_action(self, action_id: str, confirm: Any) -> Dict[str, Any]:
        if type(confirm) is not bool or confirm is not True:
            raise HTTPException(status_code=400, detail="AI action execution requires strict boolean confirm=true")
        async with self._op_lock:
            with self._state_lock:
                action = self.ai_brain.find_action(action_id)
                if action is None:
                    raise HTTPException(status_code=404, detail=f"AI action not found: {action_id}")
                if action.get("safety_checked") is not True or action.get("rejected") is True:
                    raise HTTPException(
                        status_code=409,
                        detail=action.get("clamped_or_rejected_reason") or "AI action rejected by safety sanitizer",
                    )
                atype = action.get("type")
                if atype == "set_sector":
                    sid = action.get("sector_id")
                    try:
                        self.copilot.missions.select_sector(sid)
                    except ValueError as exc:
                        raise HTTPException(status_code=400, detail=str(exc)) from exc
                    res: Dict[str, Any] = {
                        "ok": True,
                        "action_id": action_id,
                        "type": atype,
                        "sector_id": sid,
                        "burn_count": self.burn_count,
                    }
                elif atype in ("apply_table", "edit_cell"):
                    if self.mode != 2:
                        raise HTTPException(status_code=400, detail="AI RAM writes require Mode 2")
                    last_s = self.copilot.last_sample
                    last_mono = self._last_sample_mono
                    cfg_min_ram = int(self.copilot.cfg.min_free_ram_bytes)
                    crit_clt = float(self.copilot.cfg.critical_clt_alert_c)
                    _validate_fresh_ram(last_s, last_mono, cfg_min_ram)
                    if last_s is None or (not math.isfinite(last_s.clt)) or last_s.clt >= crit_clt:
                        raise HTTPException(status_code=409, detail=f"Refused: CLT >= {crit_clt:.0f} C")
                    action = sanitize_ai_action(
                        action, 0, self.copilot, self.mode, self.connected, self.ecu_signature, False
                    )
                    if action.get("safety_checked") is not True or action.get("rejected") is True:
                        raise HTTPException(
                            status_code=409,
                            detail=action.get("clamped_or_rejected_reason") or "AI action rejected on re-validation",
                        )
                    res = {}
                else:
                    raise HTTPException(status_code=409, detail=f"AI action type '{atype}' is not executable")

            if atype == "apply_table":
                tid = str(action.get("table_id") or "")
                if tid == "ve":
                    inner = await self._apply_ve_ram_locked()
                else:
                    inner = await self._apply_table_ram_locked(tid)
                res = {"ok": True, "action_id": action_id, "type": atype, "result": inner}
            elif atype == "edit_cell":
                edit_req = EditCellRequest(
                    table_id=str(action.get("table_id") or ""),
                    li=action.get("li"),
                    ri=action.get("ri"),
                    field=action.get("field"),
                    index=action.get("index"),
                    value=action.get("value"),
                )
                inner = await self._edit_cell_ram_locked(edit_req)
                res = {"ok": True, "action_id": action_id, "type": atype, "result": inner}
        await self.broadcast()
        return res

    def get_ai_history(self) -> List[Dict[str, Any]]:
        with self._state_lock:
            return [copy.deepcopy(item) for item in self.ai_brain.history]

    def analyze_csv_bytes(self, filename: str, raw_bytes: bytes) -> Dict[str, Any]:
        if len(raw_bytes) > MAX_CSV_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="CSV file exceeds 20 MiB limit")
        text = raw_bytes.decode("utf-8", errors="ignore")
        lines = text.splitlines()
        if not lines:
            raise HTTPException(status_code=400, detail="Empty CSV file")

        safe_name = Path(filename or "log.csv").name
        if safe_name in ("", ".", ".."):
            safe_name = "log.csv"
        tmp_dir = Path(tempfile.gettempdir()) / "m52_copilot_csv"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        saved_path = tmp_dir / safe_name
        saved_path.write_bytes(raw_bytes)

        header_idx = next((i for i, l in enumerate(lines[:15]) if "RPM" in l and ("Time" in l or "TPS" in l)), 0)
        delim = "\t" if "\t" in lines[header_idx] else (";" if ";" in lines[header_idx] else ",")
        reader = csv.DictReader(lines[header_idx:], delimiter=delim)

        def get_f(row: Dict[str, str], keys: List[str], default: float = 0.0) -> float:
            for k in keys:
                if k in row and row[k] not in (None, ""):
                    try:
                        fv = float(row[k].replace(",", "."))
                        if math.isfinite(fv):
                            return fv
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
        analysis = {
            "filename": safe_name,
            "rows_processed": rows_processed,
            "tuned_cells": snap["tuned_cells"],
            "report": report,
            "sample_cnt": snap["sample_cnt"],
            "smooth_delta": snap["smooth_delta"],
            "itb_switchpoints": snap["itb_switchpoints"],
            "alert_keys": snap["alert_keys"],
        }
        with self._state_lock:
            self._last_csv_path = saved_path
            self._last_csv_analysis = analysis
        return analysis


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


@app.post("/api/autotuner/config")
async def api_autotuner_config(req: AutoTunerConfigRequest):
    return await controller.set_autotuner_config(req)


@app.post("/api/missions/focus-cell")
async def api_missions_focus_cell(req: MissionFocusCellRequest):
    state = controller.set_mission_focus_cell(req)
    await controller.broadcast()
    return {"ok": True, "missions": state}


@app.post("/api/missions/confirm-advance")
async def api_missions_confirm_advance(req: MissionConfirmAdvanceRequest):
    res = controller.confirm_mission_advance(force=req.force)
    await controller.broadcast()
    return res


@app.post("/api/missions/gate-mode")
async def api_missions_gate_mode(req: MissionGateModeRequest):
    res = controller.set_mission_gate_mode(req.mode)
    await controller.broadcast()
    return res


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
    raw = await file.read(MAX_CSV_UPLOAD_BYTES + 1)
    if len(raw) > MAX_CSV_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="CSV file exceeds 20 MiB limit")
    res = controller.analyze_csv_bytes(file.filename or "log.csv", raw)
    await controller.broadcast()
    return res


@app.get("/api/missions/state")
async def api_missions_state():
    return controller.get_missions_state()


@app.post("/api/missions/select-sector")
async def api_missions_select_sector(req: MissionSelectSectorRequest):
    state = controller.select_mission_sector(req.sector_id)
    await controller.broadcast()
    return {"ok": True, "missions": state}


@app.post("/api/missions/reset-sector")
async def api_missions_reset_sector(req: MissionResetSectorRequest):
    state = controller.reset_mission_sector(req.sector_id)
    await controller.broadcast()
    return {"ok": True, "missions": state}


@app.post("/api/missions/reset-all")
async def api_missions_reset_all():
    state = controller.reset_all_missions()
    await controller.broadcast()
    return {"ok": True, "missions": state}


@app.post("/api/missions/ack-koeo")
async def api_missions_ack_koeo(req: MissionAckKoeoRequest):
    res = controller.ack_mission_koeo(req.confirm_sensors)
    await controller.broadcast()
    return res


@app.get("/api/ai-tuner/config")
async def api_ai_tuner_get_config():
    return controller.get_ai_config()


@app.post("/api/ai-tuner/config")
async def api_ai_tuner_set_config(req: AIConfigRequest):
    return controller.update_ai_config(req)


@app.post("/api/ai-tuner/advise")
async def api_ai_tuner_advise(req: AIAdviseRequest):
    return await controller.ai_advise(question=req.question, include_llm=req.include_llm)


@app.post("/api/ai-tuner/apply-action")
async def api_ai_tuner_apply_action(req: AIApplyActionRequest):
    return await controller.apply_ai_action(req.action_id, req.confirm)


@app.get("/api/ai-tuner/history")
async def api_ai_tuner_history():
    return {"history": controller.get_ai_history()}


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
