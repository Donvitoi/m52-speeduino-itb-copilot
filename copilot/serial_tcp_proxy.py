#!/usr/bin/env python3
"""
copilot/serial_tcp_proxy.py
Mode 1: Transparent Serial-to-TCP proxy (127.0.0.1:2000) allowing TunerStudio MS + VEAL
to connect simultaneously while M52 Virtual Tuner Co-Pilot passively sniffs CRC32 liveData frames.
"""

from __future__ import annotations

import asyncio
import struct
import threading
import time
import zlib
from collections import deque
from typing import Callable, Deque, Optional

import serial

from copilot.m52_copilot_engine import TelemetrySample
from copilot.speeduino_protocol import SERIAL_RC_OK, SimulatedSpeeduinoECU, decode_live_data, open_safe_serial


class _CRCSniffer:
    """Passive frame parser that extracts 130/134-byte Speeduino liveData replies."""

    def __init__(self, on_sample: Optional[Callable[[TelemetrySample], None]] = None):
        self.on_sample = on_sample
        self._req_buf = bytearray()
        self._resp_buf = bytearray()
        self._pending_cmds: Deque[bytes] = deque(maxlen=64)
        self._t0 = time.monotonic()

    def feed_client_tx(self, data: bytes) -> None:
        self._req_buf.extend(data)
        while len(self._req_buf) >= 2:
            (plen,) = struct.unpack_from(">H", self._req_buf, 0)
            if plen == 0 or plen > 4096:
                del self._req_buf[:1]
                continue
            total = 2 + plen + 4
            if len(self._req_buf) < total:
                break
            payload = bytes(self._req_buf[2:2 + plen])
            (got_crc,) = struct.unpack_from(">I", self._req_buf, 2 + plen)
            del self._req_buf[:total]
            if (zlib.crc32(payload) & 0xFFFFFFFF) == got_crc:
                self._pending_cmds.append(payload[:8])

    def feed_ecu_rx(self, data: bytes) -> None:
        self._resp_buf.extend(data)
        while len(self._resp_buf) >= 2:
            (plen,) = struct.unpack_from(">H", self._resp_buf, 0)
            if plen == 0 or plen > 4096:
                del self._resp_buf[:1]
                continue
            total = 2 + plen + 4
            if len(self._resp_buf) < total:
                break
            payload = bytes(self._resp_buf[2:2 + plen])
            (got_crc,) = struct.unpack_from(">I", self._resp_buf, 2 + plen)
            del self._resp_buf[:total]
            if (zlib.crc32(payload) & 0xFFFFFFFF) != got_crc:
                continue
            cmd = self._pending_cmds.popleft() if self._pending_cmds else b""
            if payload and payload[0] == SERIAL_RC_OK and len(payload) >= 131:
                is_live = cmd.startswith(b"A") or (cmd.startswith(b"r") and len(cmd) >= 3 and cmd[2] == 0x30)
                if is_live and self.on_sample is not None:
                    try:
                        sample = decode_live_data(payload[1:], t_sec=time.monotonic() - self._t0)
                        self.on_sample(sample)
                    except Exception:
                        pass


class SerialTCPProxy:
    """Transparent asyncio TCP bridge at 127.0.0.1:2000 -> Speeduino Serial or SimulatedECU."""

    def __init__(
        self,
        port: str = "sim://m52",
        baudrate: int = 115200,
        host: str = "127.0.0.1",
        tcp_port: int = 2000,
        on_sample: Optional[Callable[[TelemetrySample], None]] = None,
        sim_ecu: Optional[SimulatedSpeeduinoECU] = None,
    ):
        self.port = port
        self.baudrate = baudrate
        self.host = host
        self.tcp_port = tcp_port
        self.on_sample = on_sample
        self.sim_ecu = sim_ecu
        self._ser: Optional[serial.Serial] = None
        self._ser_lock = threading.Lock()
        self._server: Optional[asyncio.AbstractServer] = None
        self.bytes_forwarded = 0
        self.active_clients = 0

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    async def start(self) -> None:
        if self.port.startswith("sim://"):
            if self.sim_ecu is None:
                self.sim_ecu = SimulatedSpeeduinoECU()
        else:
            self._ser = open_safe_serial(self.port, self.baudrate, timeout=0.02)
        self._server = await asyncio.start_server(self._handle_client, self.host, self.tcp_port)
        # Update actual port if caller bound tcp_port=0
        if self._server.sockets:
            self.tcp_port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self._ser is not None:
            try:
                self._ser.close()
            finally:
                self._ser = None

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.active_clients += 1
        sniffer = _CRCSniffer(on_sample=self.on_sample)
        stop_evt = asyncio.Event()

        async def pump_serial_to_tcp() -> None:
            while not stop_evt.is_set():
                if self._ser is not None and self._ser.is_open:
                    def _read_avail() -> bytes:
                        with self._ser_lock:
                            assert self._ser is not None
                            n = self._ser.in_waiting
                            return self._ser.read(n if n > 0 else 1)

                    chunk = await asyncio.to_thread(_read_avail)
                    if chunk:
                        self.bytes_forwarded += len(chunk)
                        sniffer.feed_ecu_rx(chunk)
                        writer.write(chunk)
                        await writer.drain()
                else:
                    await asyncio.sleep(0.02)

        pump_task = asyncio.create_task(pump_serial_to_tcp()) if self._ser is not None else None
        try:
            while not stop_evt.is_set():
                data = await reader.read(4096)
                if not data:
                    break
                self.bytes_forwarded += len(data)
                sniffer.feed_client_tx(data)
                if self.sim_ecu is not None and self._ser is None:
                    reply = self.sim_ecu.exchange_frame(data)
                    if reply:
                        self.bytes_forwarded += len(reply)
                        sniffer.feed_ecu_rx(reply)
                        writer.write(reply)
                        await writer.drain()
                elif self._ser is not None and self._ser.is_open:
                    def _write_ser(buf: bytes) -> None:
                        with self._ser_lock:
                            assert self._ser is not None
                            self._ser.write(buf)
                            self._ser.flush()

                    await asyncio.to_thread(_write_ser, data)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            stop_evt.set()
            if pump_task is not None:
                pump_task.cancel()
                try:
                    await pump_task
                except Exception:
                    pass
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
            self.active_clients = max(0, self.active_clients - 1)
