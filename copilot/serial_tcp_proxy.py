#!/usr/bin/env python3
"""
copilot/serial_tcp_proxy.py
Mode 1: Transparent Serial-to-TCP proxy (127.0.0.1:2000) allowing TunerStudio MS + VEAL
to connect simultaneously while M52 Virtual Tuner Co-Pilot passively sniffs CRC32 liveData frames.
"""

from __future__ import annotations

import asyncio
import socket
import struct
import threading
import time
import zlib
from collections import deque
from typing import Callable, Deque, Optional

import serial

from copilot.m52_copilot_engine import TelemetrySample
from copilot.speeduino_protocol import SERIAL_RC_OK, SimulatedSpeeduinoECU, decode_live_data, open_safe_serial

MAX_SNIFF_BUF = 16384
_SNIFF_KEEP = 4102
_ALLOWED_HOSTS = ("127.0.0.1", "localhost")


class _CRCSniffer:
    """Passive frame parser that extracts 130/134-byte Speeduino liveData replies."""

    MAX_SNIFF_BUF = MAX_SNIFF_BUF

    def __init__(
        self,
        on_sample: Optional[Callable[[TelemetrySample], None]] = None,
        t0: Optional[float] = None,
    ):
        self.on_sample = on_sample
        self._req_buf = bytearray()
        self._resp_buf = bytearray()
        self._pending_cmds: Deque[bytes] = deque(maxlen=64)
        self._t0 = time.monotonic() if t0 is None else t0

    @staticmethod
    def _append_bounded(buf: bytearray, data: bytes) -> None:
        if len(data) > MAX_SNIFF_BUF:
            buf[:] = data[-_SNIFF_KEEP:]
            return
        buf.extend(data)
        if len(buf) > MAX_SNIFF_BUF:
            del buf[:-_SNIFF_KEEP]

    def feed_client_tx(self, data: bytes) -> None:
        buf = self._req_buf
        self._append_bounded(buf, data)
        while len(buf) >= 2:
            (plen,) = struct.unpack_from(">H", buf, 0)
            if plen == 0 or plen > 4096:
                del buf[:1]
                continue
            total = 2 + plen + 4
            if len(buf) < total:
                break
            (got_crc,) = struct.unpack_from(">I", buf, 2 + plen)
            with memoryview(buf) as mv, mv[2:2 + plen] as sub:
                crc_ok = (zlib.crc32(sub) & 0xFFFFFFFF) == got_crc
            if not crc_ok:
                del buf[:1]
                continue
            payload = bytes(buf[2:2 + plen])
            del buf[:total]
            self._pending_cmds.append(payload[:7])

    def feed_ecu_rx(self, data: bytes) -> None:
        buf = self._resp_buf
        self._append_bounded(buf, data)
        while len(buf) >= 2:
            (plen,) = struct.unpack_from(">H", buf, 0)
            if plen == 0 or plen > 4096:
                del buf[:1]
                continue
            total = 2 + plen + 4
            if len(buf) < total:
                break
            (got_crc,) = struct.unpack_from(">I", buf, 2 + plen)
            with memoryview(buf) as mv, mv[2:2 + plen] as sub:
                crc_ok = (zlib.crc32(sub) & 0xFFFFFFFF) == got_crc
            if not crc_ok:
                del buf[:1]
                continue
            payload = bytes(buf[2:2 + plen])
            del buf[:total]
            cmd = self._pending_cmds.popleft() if self._pending_cmds else b""
            if not cmd or not payload or payload[0] != SERIAL_RC_OK or self.on_sample is None:
                continue
            is_live = False
            if cmd == b"A" and len(payload) in (131, 135):
                is_live = True
            elif len(cmd) == 7 and cmd[0] == ord("r") and cmd[2] == 0x30:
                offset, length = struct.unpack_from("<HH", cmd, 3)
                if offset == 0 and length in (130, 134) and len(payload) == 1 + length:
                    is_live = True
            if is_live:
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
        on_error: Optional[Callable[[str], None]] = None,
    ):
        if host not in _ALLOWED_HOSTS:
            raise ValueError(f"SerialTCPProxy only allows loopback host (127.0.0.1/localhost), got {host!r}")
        self.port = port
        self.baudrate = baudrate
        self.host = host
        self.tcp_port = tcp_port
        self.on_sample = on_sample
        self.sim_ecu = sim_ecu
        self.on_error = on_error
        self._ser: Optional[serial.Serial] = None
        self._ser_lock = threading.Lock()
        self._server: Optional[asyncio.AbstractServer] = None
        self._client_writer: Optional[asyncio.StreamWriter] = None
        self._client_task: Optional[asyncio.Task] = None
        self._stopping = False
        self._faulted = False
        self._t0 = time.monotonic()
        self.bytes_forwarded = 0
        self.active_clients = 0
        self.rejected_clients = 0
        self.last_error: Optional[str] = None

    @property
    def is_running(self) -> bool:
        return (
            not self._stopping
            and not self._faulted
            and self._server is not None
            and self._server.is_serving()
        )

    def _on_serial_fault(self, exc: BaseException) -> None:
        if self._stopping or self._faulted:
            return
        self._faulted = True
        self.last_error = f"ECU serial lost: {type(exc).__name__}: {exc}"
        if self.on_error is not None:
            try:
                self.on_error(self.last_error)
            except Exception:
                pass

    async def start(self) -> None:
        if self.host not in _ALLOWED_HOSTS:
            raise ValueError(f"SerialTCPProxy only allows loopback host (127.0.0.1/localhost), got {self.host!r}")
        self._stopping = False
        self._faulted = False
        self.last_error = None
        if self.port.startswith("sim://"):
            if self.sim_ecu is None:
                self.sim_ecu = SimulatedSpeeduinoECU()
        else:
            self._ser = open_safe_serial(self.port, self.baudrate, timeout=0.02)
        try:
            self._server = await asyncio.start_server(self._handle_client, self.host, self.tcp_port)
        except Exception:
            with self._ser_lock:
                if self._ser is not None:
                    try:
                        self._ser.close()
                    finally:
                        self._ser = None
            raise
        # Update actual port if caller bound tcp_port=0
        if self._server.sockets:
            self.tcp_port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self._stopping = True
        server = self._server
        if server is not None:
            server.close()  # stop accepting
        task, writer = self._client_task, self._client_writer
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass
            try:
                transport = writer.transport
                if transport is not None and transport.get_write_buffer_size() > 0:
                    transport.abort()
            except Exception:
                pass
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.wait({task}, timeout=2.0)
            if not task.done() and writer is not None:
                try:
                    transport = writer.transport
                    if transport is not None:
                        transport.abort()
                except Exception:
                    pass
        if server is not None:
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=1.5)
            except (asyncio.TimeoutError, Exception):
                pass
            self._server = None

        def _close_ser() -> None:
            acquired = self._ser_lock.acquire(timeout=1.0)
            try:
                ser = self._ser
                self._ser = None
                if ser is not None:
                    try:
                        ser.close()
                    except Exception:
                        pass
            finally:
                if acquired:
                    self._ser_lock.release()

        try:
            await asyncio.wait_for(asyncio.to_thread(_close_ser), timeout=1.2)
        except (asyncio.TimeoutError, Exception):
            pass

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._stopping or self._faulted or self._client_writer is not None:
            self.rejected_clients += 1
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
            except Exception:
                pass
            return
        client_task = asyncio.current_task()
        self._client_writer = writer
        self._client_task = client_task
        try:
            sock = writer.get_extra_info("socket")
            if sock is not None:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass

        sniffer = _CRCSniffer(on_sample=self.on_sample, t0=self._t0)
        stop_evt = asyncio.Event()
        pump_task: Optional[asyncio.Task] = None

        def _abort_session() -> None:
            if not stop_evt.is_set():
                stop_evt.set()
                if client_task is not None and not client_task.done():
                    client_task.cancel()

        async def pump_serial_to_tcp() -> None:
            while not stop_evt.is_set() and not self._stopping:
                ser = self._ser
                if ser is None:
                    _abort_session()
                    break

                def _read_avail(s: serial.Serial) -> Optional[bytes]:
                    with self._ser_lock:
                        if self._stopping or self._ser is not s or not s.is_open:
                            return None
                        n = s.in_waiting
                        return s.read(n if n > 0 else 1)

                try:
                    chunk = await asyncio.to_thread(_read_avail, ser)
                except (TimeoutError, serial.SerialTimeoutException):
                    continue
                except (serial.SerialException, OSError) as exc:
                    self._on_serial_fault(exc)
                    _abort_session()
                    break

                if chunk is None:
                    _abort_session()
                    break
                if chunk:
                    if stop_evt.is_set() or self._stopping or writer.is_closing():
                        _abort_session()
                        break
                    self.bytes_forwarded += len(chunk)
                    try:
                        sniffer.feed_ecu_rx(chunk)
                    except Exception:
                        pass
                    try:
                        writer.write(chunk)
                        await writer.drain()
                    except (ConnectionError, OSError):
                        _abort_session()
                        break

        try:
            # X2: discard stale ECU RX bytes received before this client connected
            if self._ser is not None:
                ser = self._ser

                def _flush_rx(s: serial.Serial) -> str:
                    if not self._ser_lock.acquire(timeout=1.0):
                        return "lock_timeout"
                    try:
                        if self._stopping or self._ser is not s or not s.is_open:
                            return "closed"
                        s.reset_input_buffer()
                        return "ok"
                    finally:
                        self._ser_lock.release()

                try:
                    flush_rc = await asyncio.wait_for(asyncio.to_thread(_flush_rx, ser), timeout=1.5)
                except (asyncio.TimeoutError, serial.SerialException, OSError) as exc:
                    self._on_serial_fault(exc)
                    return
                if flush_rc == "lock_timeout":
                    self._on_serial_fault(TimeoutError("serial lock busy during pre-session RX flush"))
                    return
                if flush_rc != "ok":
                    return
            elif self.sim_ecu is not None:
                self.sim_ecu.reset_rx()

            self.active_clients = 1
            if self._ser is not None:
                pump_task = asyncio.create_task(pump_serial_to_tcp())

            while not stop_evt.is_set() and not self._stopping:
                data = await reader.read(4096)
                if not data or stop_evt.is_set() or self._stopping:
                    break
                self.bytes_forwarded += len(data)
                try:
                    sniffer.feed_client_tx(data)
                except Exception:
                    pass
                if self.sim_ecu is not None and self._ser is None:
                    reply = self.sim_ecu.exchange_frame(data)
                    if reply:
                        self.bytes_forwarded += len(reply)
                        try:
                            sniffer.feed_ecu_rx(reply)
                        except Exception:
                            pass
                        writer.write(reply)
                        await writer.drain()
                elif self._ser is not None:
                    ser = self._ser

                    def _write_ser(s: serial.Serial, buf: bytes) -> bool:
                        with self._ser_lock:
                            if self._stopping or self._ser is not s or not s.is_open:
                                return False
                            s.write(buf)
                            s.flush()
                            return True

                    try:
                        wrote = await asyncio.to_thread(_write_ser, ser, data)
                    except (TimeoutError, serial.SerialTimeoutException):
                        continue
                    except (serial.SerialException, OSError) as exc:
                        self._on_serial_fault(exc)
                        stop_evt.set()
                        break
                    if not wrote:
                        break
                else:
                    break
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            try:
                stop_evt.set()
                if pump_task is not None:
                    pump_task.cancel()
                    try:
                        await asyncio.wait_for(pump_task, timeout=1.0)
                    except (asyncio.CancelledError, Exception):
                        pass
                try:
                    transport = writer.transport
                    if (
                        (self._stopping or self._faulted)
                        and transport is not None
                        and transport.get_write_buffer_size() > 0
                    ):
                        transport.abort()
                    else:
                        writer.close()
                        await asyncio.wait_for(writer.wait_closed(), timeout=0.5)
                except (asyncio.CancelledError, Exception):
                    try:
                        transport = writer.transport
                        if transport is not None:
                            transport.abort()
                    except Exception:
                        pass
            finally:
                if self._client_writer is writer:
                    self._client_writer = None
                    self._client_task = None
                    self.active_clients = 0
