#!/usr/bin/env python3
"""
copilot/speeduino_protocol.py
Speeduino 202501.7 CRC32 Serial Protocol ('002') driver + 134-byte liveData decoder
+ SimulatedSpeeduinoECU for offline validation & demo mode.

Verified against Speeduino 202501.7 (comms.cpp & reference/speeduino.ini):
- Envelope: uint16 BE length + payload + uint32 BE crc32(payload)
- Commands:
  - 'Q': codeVersion -> [0x00, b"speeduino 202501"]
  - 'S': productString -> [0x00, b"Speeduino 2025.01.7"]
  - 'A': liveData -> [0x00] + 130 or 134 bytes
  - 'p': pageRead -> b'p' + >H(page) + <H(offset) + <H(length)
  - 'M': pageChunkWrite (RAM ONLY) -> b'M' + >H(page) + <H(offset) + <H(length) + data
  - 'b': burnPage (EEPROM) -> b'b' + >H(page) -> [0x04] (SERIAL_RC_BURN_OK)
"""

from __future__ import annotations

import math
import struct
import threading
import time
import zlib
from typing import Callable, List, Optional, Tuple

try:
    import termios
except ImportError:
    termios = None  # type: ignore[assignment]

import serial
from serial.tools import list_ports

from copilot.m52_copilot_engine import TelemetrySample

SERIAL_RC_OK = 0x00
SERIAL_RC_BURN_OK = 0x04
SERIAL_RC_TIMEOUT = 0x80
SERIAL_RC_CRC_ERR = 0x82
SERIAL_RC_UKWN_ERR = 0x83
SERIAL_RC_RANGE_ERR = 0x84
SERIAL_RC_BUSY_ERR = 0x85

VE_PAGE_NUM = 2
CONFIG2_PAGE_NUM = 1
FUEL_ALGO_OFFSET = 37
VE_TABLE_BYTES = 256
RPM_BINS_OFFSET = 256
LOAD_BINS_OFFSET = 272
VE_PAGE_SIZE = 288


def encode_crc_frame(payload: bytes) -> bytes:
    """Wrap payload in Speeduino 202501.7 CRC32 envelope (>H len + payload + >I crc32)."""
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    return struct.pack(">H", len(payload)) + payload + struct.pack(">I", crc)


def decode_crc_frame(read_exact: Callable[[int], bytes]) -> bytes:
    """Read and validate one Speeduino CRC32 envelope."""
    hdr = read_exact(2)
    if len(hdr) != 2:
        raise TimeoutError("Timed out reading Speeduino frame length")
    (length,) = struct.unpack(">H", hdr)
    if length == 0 or length > 4096:
        raise ValueError(f"Invalid Speeduino frame length: {length} (hdr={hdr.hex()})")
    payload = read_exact(length)
    if len(payload) != length:
        raise TimeoutError(f"Timed out reading payload ({len(payload)}/{length})")
    crc_raw = read_exact(4)
    if len(crc_raw) != 4:
        raise TimeoutError("Timed out reading Speeduino frame CRC32")
    (got_crc,) = struct.unpack(">I", crc_raw)
    exp_crc = zlib.crc32(payload) & 0xFFFFFFFF
    if got_crc != exp_crc:
        raise ValueError(f"CRC32 mismatch: got=0x{got_crc:08x}, expected=0x{exp_crc:08x}")
    return payload


def decode_live_data(buf: bytes, t_sec: float, fuel_load_scale: float = 1.0) -> TelemetrySample:
    """Decode Speeduino 202501.7 liveData (130 base bytes + optional 4 M52 v3 bytes)."""
    if len(buf) < 100:
        raise ValueError(f"liveData buffer too short: {len(buf)} bytes")

    status1 = buf[1]
    dfco_active = bool(status1 & (1 << 4))  # BIT_STATUS1_DFCO
    map_kpa = float(struct.unpack_from("<H", buf, 4)[0])
    iat_c = float(buf[6]) - 40.0
    clt_c = float(buf[7]) - 40.0
    battery_v = float(buf[9]) * 0.1
    afr = float(buf[10]) * 0.1
    ego_corr = float(buf[11])
    rpm = float(struct.unpack_from("<H", buf, 14)[0])
    accel_enrich = float(buf[16]) * 2.0
    ve_current = float(buf[19])
    afr_target = float(buf[21]) * 0.1
    tps_dot = float(struct.unpack_from("<h", buf, 22)[0])
    tps = float(buf[25]) * 0.5
    free_ram_bytes = int(struct.unpack_from("<H", buf, 28)[0])
    status2 = buf[32]
    hard_limit_active = bool(status2 & (1 << 2))
    soft_limit_active = bool(status2 & (1 << 3))
    has_sync = bool(status2 & (1 << 7))
    rpm_dot = float(struct.unpack_from("<h", buf, 33)[0])
    baro_kpa = float(buf[41])
    tps_adc = int(buf[74])
    pw1_ms = float(struct.unpack_from("<H", buf, 76)[0]) * 0.001
    status3 = buf[84]
    reset_prevent_active = bool(status3 & (1 << 0))
    fuel_load = float(struct.unpack_from("<h", buf, 86)[0]) * fuel_load_scale
    map_dot = float(struct.unpack_from("<h", buf, 93)[0])
    vvt1_duty = float(buf[98]) * 0.5

    m52_itb_load = 0.0
    m52_charge_temp = iat_c
    m52_xtau_corr = 0.0
    m52_flags = 0
    if len(buf) >= 134:
        m52_itb_load = float(buf[130])
        m52_charge_temp = float(buf[131]) - 40.0
        m52_xtau_corr = float(struct.unpack_from("<b", buf, 132)[0])
        m52_flags = int(buf[133])

    return TelemetrySample(
        t_sec=t_sec,
        rpm=rpm,
        map_kpa=map_kpa,
        baro_kpa=baro_kpa if baro_kpa >= 40.0 else 92.0,
        tps=tps,
        afr=afr if afr > 0 else 14.7,
        afr_target=afr_target if afr_target > 0 else 14.7,
        clt=clt_c,
        iat=iat_c,
        load=m52_itb_load if len(buf) >= 134 and m52_itb_load > 0 else fuel_load,
        ve_current=ve_current,
        pw_ms=pw1_ms,
        dfco_active=dfco_active or (pw1_ms <= 0.15 and rpm > 1400 and tps < 2.0),
        ego_corr=ego_corr,
        accel_enrich=accel_enrich,
        vvt_duty=vvt1_duty,
        battery_v=battery_v,
        tps_dot=tps_dot,
        map_dot=map_dot,
        rpm_dot=rpm_dot,
        soft_limit_active=soft_limit_active,
        hard_limit_active=hard_limit_active,
        tps_adc=tps_adc,
        reset_prevent_active=reset_prevent_active,
        has_sync=has_sync,
        m52_itb_load=m52_itb_load,
        m52_charge_temp=m52_charge_temp,
        m52_xtau_corr_pct=m52_xtau_corr,
        m52_status_flags=m52_flags,
        free_ram_bytes=free_ram_bytes,
    )


def open_safe_serial(port: str, baudrate: int, timeout: float) -> serial.Serial:
    """Open serial port with standard DTR/RTS (required by BlackBoard Mega) and clear HUPCL so close() will not reset Mega2560."""
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = baudrate
    ser.timeout = timeout
    ser.dtr = True
    ser.rts = True
    ser.open()
    if termios is not None:
        try:
            fd = ser.fileno()
            attrs = termios.tcgetattr(fd)
            attrs[2] = attrs[2] & ~termios.HUPCL
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
        except Exception:
            pass
    return ser


def list_serial_ports() -> List[dict]:
    """List available macOS serial ports + built-in simulator option."""
    ports = [{"device": "sim://m52", "description": "Simulador M52B28 ITB Offline (202501.7 CRC32)"}]
    for p in sorted(list_ports.comports(), key=lambda x: x.device):
        ports.append({"device": p.device, "description": p.description or p.device})
    return ports


class SimulatedSpeeduinoECU:
    """
    Stateful Speeduino 202501.7 M52 v3 simulator speaking the exact CRC32 binary protocol.
    Supports liveData (134 bytes), Page 2 VE RAM read/write, and strictly manual Burn counter.
    """

    def __init__(self, scenario: str = "drive_cycle"):
        self.scenario = scenario
        self.t0 = time.monotonic()
        self.burn_count = 0
        self.ram_write_count = 0
        self._rx_buf = bytearray()
        self._lock = threading.Lock()

        # Initialize Page 1 (128 bytes) with fuelAlgorithm = 0 (MAP -> fuelLoadRes = 2.0)
        self.page1_ram = bytearray(128)
        self.page1_ram[FUEL_ALGO_OFFSET] = 0

        # Initialize Page 2 (288 bytes): 16x16 VE + 16 rpmBins (/100) + 16 loadBins (scaled /2 for MAP)
        self.page2_ram = bytearray(VE_PAGE_SIZE)
        for li in range(16):
            for ri in range(16):
                base_ve = int(min(130, max(28, 34 + li * 4.5 + ri * 1.4)))
                self.page2_ram[li * 16 + ri] = base_ve
        rpm_bins = [500, 800, 1100, 1400, 1800, 2200, 2600, 3000, 3500, 4000, 4500, 5000, 5500, 6000, 6500, 6800]
        load_bins = [16, 20, 24, 30, 36, 40, 46, 50, 56, 62, 68, 76, 82, 88, 94, 100]
        for idx, rv in enumerate(rpm_bins):
            self.page2_ram[RPM_BINS_OFFSET + idx] = rv // 100
        for idx, lv in enumerate(load_bins):
            self.page2_ram[LOAD_BINS_OFFSET + idx] = int(round(lv / 2.0))
        self.page2_eeprom = bytearray(self.page2_ram)

    def _build_live_bytes(self) -> bytearray:
        t = time.monotonic() - self.t0
        phase = t % 24.0
        if self.scenario == "lean_danger_test":
            rpm, map_kpa, tps, load, afr, target, clt, batt, pw_uS, dfco = (
                4800, 91, 45.0, 78, 14.1, 12.6, 86.0, 13.8, 5800, False
            )
        elif self.scenario == "cutoff_test":
            rpm, map_kpa, tps, load, afr, target, clt, batt, pw_uS, dfco = (
                3800, 22, 0.0, 70, 17.2, 14.7, 86.0, 13.8, 0, True
            )
        elif phase < 5.0:
            # Idle
            rpm = 840 + 18 * math.sin(t * 2.0)
            map_kpa, tps, load, afr, target, clt, batt, pw_uS, dfco = (
                34, 0.5, 22, 14.6, 14.7, 84.0, 13.9, 2350, False
            )
        elif phase < 10.0:
            # Cruise 3rd gear
            rpm = 2600 + 200 * math.sin(t)
            map_kpa, tps, load, afr, target, clt, batt, pw_uS, dfco = (
                62, 12.0, 44, 14.4, 14.7, 86.0, 13.9, 3600, False
            )
        elif phase < 15.0:
            # WOT pull up to 6400 RPM (safe)
            frac = (phase - 10.0) / 5.0
            rpm = 2800 + frac * 3650
            map_kpa, tps, load, afr, target, clt, batt, pw_uS, dfco = (
                91, 72.0, 88, 12.4, 12.5, 88.0, 13.8, 9200, False
            )
        elif phase < 19.0:
            # DFCO overrun cutoff (AFR rises to 17.2, PW=0 -> must NOT alarm!)
            rpm = 4200 - (phase - 15.0) * 450
            map_kpa, tps, load, afr, target, clt, batt, pw_uS, dfco = (
                22, 0.0, 20, 17.2, 14.7, 87.0, 13.9, 0, True
            )
        else:
            # Mid-load steady
            rpm = 3500
            map_kpa, tps, load, afr, target, clt, batt, pw_uS, dfco = (
                76, 18.0, 56, 13.6, 13.8, 86.0, 13.9, 4800, False
            )

        buf = bytearray(134)
        buf[0] = int(t) & 0xFF
        buf[1] = (1 << 4) if dfco else 0
        struct.pack_into("<H", buf, 4, int(map_kpa))
        buf[6] = int(34 + 40)  # IAT 34C
        buf[7] = int(clt + 40)
        buf[9] = int(round(batt * 10))
        buf[10] = int(round(afr * 10))
        buf[11] = 100
        struct.pack_into("<H", buf, 14, int(rpm))
        buf[16] = 50  # 100% AE
        buf[19] = int(self.page2_ram[min(15, max(0, int(load // 7))) * 16 + min(15, max(0, int(rpm // 450)))])
        buf[21] = int(round(target * 10))
        struct.pack_into("<h", buf, 22, 0)
        buf[25] = int(round(tps * 2))
        struct.pack_into("<H", buf, 28, 760)  # ECU freeRAM bytes
        buf[32] = (1 << 7) | ((1 << 3) if rpm >= 6650 else 0) | ((1 << 2) if rpm >= 6800 else 0)
        buf[41] = 92  # Sao Paulo Baro
        buf[74] = max(45, min(240, int(round(240.0 - (tps / 100.0) * (240.0 - 45.0)))))  # Inverted BMW TPS ADC
        struct.pack_into("<H", buf, 76, int(pw_uS))
        buf[84] = 0x01  # resetLockOn
        struct.pack_into("<h", buf, 86, int(load))
        struct.pack_into("<h", buf, 93, 0)  # MAPdot
        buf[98] = 200 if (1500 <= rpm <= 4800 and tps >= 5.0) else 0
        # 4 M52 v3 channels
        buf[130] = int(load)
        buf[131] = int(round(36 + 40))  # Charge temp 36C
        struct.pack_into("<b", buf, 132, 0)
        buf[133] = 0x11 if load >= 50 else 0x10
        return buf

    def handle_payload(self, payload: bytes) -> bytes:
        cmd = chr(payload[0]) if payload else ""
        if cmd == "Q":
            return bytes([SERIAL_RC_OK]) + b"speeduino 202501"
        if cmd == "S":
            return bytes([SERIAL_RC_OK]) + b"Speeduino 2025.01.7"
        if cmd == "A":
            return bytes([SERIAL_RC_OK]) + bytes(self._build_live_bytes())
        if cmd == "r" and len(payload) >= 7 and payload[2] == 0x30:
            offset = struct.unpack_from("<H", payload, 3)[0]
            length = struct.unpack_from("<H", payload, 5)[0]
            live = self._build_live_bytes()
            if offset + length > len(live):
                return bytes([SERIAL_RC_RANGE_ERR])
            return bytes([SERIAL_RC_OK]) + bytes(live[offset:offset + length])
        if cmd == "p" and len(payload) >= 7:
            page = struct.unpack_from(">H", payload, 1)[0]
            offset = struct.unpack_from("<H", payload, 3)[0]
            length = struct.unpack_from("<H", payload, 5)[0]
            if page == CONFIG2_PAGE_NUM and offset + length <= len(self.page1_ram):
                return bytes([SERIAL_RC_OK]) + bytes(self.page1_ram[offset:offset + length])
            if page == VE_PAGE_NUM and offset + length <= VE_PAGE_SIZE:
                return bytes([SERIAL_RC_OK]) + bytes(self.page2_ram[offset:offset + length])
            return bytes([SERIAL_RC_RANGE_ERR])
        if cmd == "M" and len(payload) >= 7:
            page = struct.unpack_from(">H", payload, 1)[0]
            offset = struct.unpack_from("<H", payload, 3)[0]
            length = struct.unpack_from("<H", payload, 5)[0]
            data = payload[7:7 + length]
            if page != VE_PAGE_NUM or len(data) != length or offset + length > VE_PAGE_SIZE:
                return bytes([SERIAL_RC_RANGE_ERR])
            self.page2_ram[offset:offset + length] = data
            self.ram_write_count += 1
            return bytes([SERIAL_RC_OK])
        if cmd == "b" and len(payload) >= 3:
            page = struct.unpack_from(">H", payload, 1)[0]
            if page != VE_PAGE_NUM:
                return bytes([SERIAL_RC_RANGE_ERR])
            self.page2_eeprom[:] = self.page2_ram[:]
            self.burn_count += 1
            return bytes([SERIAL_RC_BURN_OK])
        return bytes([SERIAL_RC_UKWN_ERR])

    def exchange_frame(self, raw_frame: bytes) -> bytes:
        """Process raw wire bytes (used by Mode 1 TCP proxy in simulator mode)."""
        idx = 0
        resp_frames = bytearray()
        with self._lock:
            self._rx_buf.extend(raw_frame)
            while len(self._rx_buf) >= 2:
                (plen,) = struct.unpack_from(">H", self._rx_buf, 0)
                total = 2 + plen + 4
                if len(self._rx_buf) < total:
                    break
                payload = bytes(self._rx_buf[2:2 + plen])
                (got_crc,) = struct.unpack_from(">I", self._rx_buf, 2 + plen)
                del self._rx_buf[:total]
                if (zlib.crc32(payload) & 0xFFFFFFFF) != got_crc:
                    resp_frames.extend(encode_crc_frame(bytes([SERIAL_RC_CRC_ERR])))
                else:
                    resp_frames.extend(encode_crc_frame(self.handle_payload(payload)))
                idx += 1
        return bytes(resp_frames)


class SpeeduinoCRCClient:
    """Thread-safe Speeduino 202501.7 CRC32 client supporting pyserial and SimulatedSpeeduinoECU."""

    def __init__(
        self,
        port: str = "sim://m52",
        baudrate: int = 115200,
        timeout: float = 0.8,
        sim_ecu: Optional[SimulatedSpeeduinoECU] = None,
    ):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self._lock = threading.Lock()
        self._ser: Optional[serial.Serial] = None
        self.sim_ecu: Optional[SimulatedSpeeduinoECU] = sim_ecu
        self._och_length: int = 134
        self._fuel_load_feedback_scale: float = 1.0

    def open(self) -> None:
        if self.port.startswith("sim://"):
            if self.sim_ecu is None:
                self.sim_ecu = SimulatedSpeeduinoECU()
            return
        try:
            self._ser = open_safe_serial(self.port, self.baudrate, self.timeout)
        except Exception as exc:
            raise ConnectionError(f"Cannot open serial port '{self.port}' (close TunerStudio or check USB): {exc}") from exc
        time.sleep(2.2)  # Allow Mega2560 bootloader finish if DTR reset occurred on open
        self._ser.reset_input_buffer()

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            finally:
                self._ser = None

    @property
    def is_connected(self) -> bool:
        return self.sim_ecu is not None or (self._ser is not None and self._ser.is_open)

    def _read_exact(self, n: int) -> bytes:
        assert self._ser is not None
        out = bytearray()
        deadline = time.monotonic() + self.timeout
        while len(out) < n and time.monotonic() < deadline:
            chunk = self._ser.read(n - len(out))
            if chunk:
                out.extend(chunk)
        return bytes(out)

    def send_command(self, payload: bytes) -> bytes:
        frame = encode_crc_frame(payload)
        with self._lock:
            if self.sim_ecu is not None and self._ser is None:
                resp_wire = self.sim_ecu.exchange_frame(frame)
                pos = 0

                def _sim_read(n: int) -> bytes:
                    nonlocal pos
                    chunk = resp_wire[pos:pos + n]
                    pos += len(chunk)
                    return chunk

                return decode_crc_frame(_sim_read)
            if self._ser is None or not self._ser.is_open:
                raise ConnectionError("Serial port is not open")
            self._ser.reset_input_buffer()
            self._ser.write(frame)
            self._ser.flush()
            return decode_crc_frame(self._read_exact)

    def ping_signature(self) -> Tuple[str, str]:
        q_resp: bytes = b""
        retry_delays = (0.6, 1.2, 1.5, 0.0)
        for attempt, delay in enumerate(retry_delays, 1):
            try:
                q_resp = self.send_command(b"Q")
                if not q_resp or q_resp[0] != SERIAL_RC_OK:
                    raise RuntimeError(f"Unexpected Q response: {q_resp!r}")
                break
            except (TimeoutError, ValueError, RuntimeError):
                if self._ser is None or attempt >= len(retry_delays):
                    raise
                # Wait for Mega2560 bootloader / flush stray 0xF0 / framing noise and retry
                time.sleep(delay)
                self._ser.reset_input_buffer()

        try:
            s_resp = self.send_command(b"S")
        except (TimeoutError, ValueError):
            if self._ser is None:
                raise
            time.sleep(0.2)
            self._ser.reset_input_buffer()
            s_resp = self.send_command(b"S")

        sig = q_resp[1:].decode("ascii", errors="ignore").strip()
        prod = s_resp[1:].decode("ascii", errors="ignore").strip() if s_resp and s_resp[0] == SERIAL_RC_OK else ""
        return sig, prod

    def read_live_data(self, t_sec: float) -> TelemetrySample:
        cmd = b"r\x00\x30" + struct.pack("<HH", 0, self._och_length)
        resp = self.send_command(cmd)
        if resp and resp[0] == SERIAL_RC_RANGE_ERR and self._och_length == 134:
            # Fallback automatically once to stock 130-byte liveData if ECU runs non-M52 firmware
            self._och_length = 130
            cmd = b"r\x00\x30" + struct.pack("<HH", 0, self._och_length)
            resp = self.send_command(cmd)
        if not resp or resp[0] != SERIAL_RC_OK:
            raise RuntimeError(f"liveData 'r\\x30' failed: rc=0x{resp[0]:02x}" if resp else "Empty liveData")
        return decode_live_data(resp[1:], t_sec=t_sec, fuel_load_scale=self._fuel_load_feedback_scale)

    def read_ve_page(self) -> Tuple[List[List[int]], List[int], List[int]]:
        """Read Page 2 (288 bytes) + Page 1 fuelAlgorithm: returns (16x16 ve_table, 16 rpm_bins, 16 load_bins)."""
        load_scale = 2.0
        self._fuel_load_feedback_scale = 1.0
        try:
            algo_cmd = b"p" + struct.pack(">H", CONFIG2_PAGE_NUM) + struct.pack("<H", FUEL_ALGO_OFFSET) + struct.pack("<H", 1)
            algo_resp = self.send_command(algo_cmd)
            if algo_resp and algo_resp[0] == SERIAL_RC_OK and len(algo_resp) >= 2:
                algo = algo_resp[1] & 0x07
                is_map_or_imap = algo in (0, 2)
                load_scale = 2.0 if is_map_or_imap else 0.5
                self._fuel_load_feedback_scale = 1.0 if is_map_or_imap else 0.25
        except Exception:
            load_scale = 2.0
            self._fuel_load_feedback_scale = 1.0

        buf = bytearray()
        chunk_size = 64
        for offset in range(0, VE_PAGE_SIZE, chunk_size):
            ln = min(chunk_size, VE_PAGE_SIZE - offset)
            cmd = b"p" + struct.pack(">H", VE_PAGE_NUM) + struct.pack("<H", offset) + struct.pack("<H", ln)
            resp = self.send_command(cmd)
            if not resp or resp[0] != SERIAL_RC_OK:
                raise RuntimeError(f"Page read failed at offset {offset}: {resp!r}")
            buf.extend(resp[1:])
        ve_table = [[int(buf[li * 16 + ri]) for ri in range(16)] for li in range(16)]
        rpm_bins = [int(buf[RPM_BINS_OFFSET + i]) * 100 for i in range(16)]
        load_bins = [int(round(buf[LOAD_BINS_OFFSET + i] * load_scale)) for i in range(16)]
        return ve_table, rpm_bins, load_bins

    def write_ve_chunk(self, offset: int, data: bytes) -> None:
        """Write bytes to Page 2 RAM ONLY (command 'M'). Does NOT burn EEPROM."""
        if offset < 0 or offset + len(data) > VE_TABLE_BYTES:
            raise ValueError(f"VE RAM write out of bounds: offset={offset}, len={len(data)}")
        cmd = (
            b"M"
            + struct.pack(">H", VE_PAGE_NUM)
            + struct.pack("<H", offset)
            + struct.pack("<H", len(data))
            + data
        )
        resp = self.send_command(cmd)
        if not resp or resp[0] != SERIAL_RC_OK:
            raise RuntimeError(f"VE RAM write failed at offset {offset}: {resp!r}")

    def write_ve_table_ram(self, table_16x16: List[List[int]]) -> None:
        """Write full 16x16 VE table to RAM in 64-byte chunks (NEVER auto-burns)."""
        if len(table_16x16) != 16 or any(len(row) != 16 for row in table_16x16):
            raise ValueError("VE table must be 16x16")
        flat = bytes(max(1, min(255, int(round(table_16x16[li][ri])))) for li in range(16) for ri in range(16))
        for offset in range(0, VE_TABLE_BYTES, 64):
            self.write_ve_chunk(offset, flat[offset:offset + 64])

    def burn_ve_page_manual(self) -> None:
        """Explicitly burn Page 2 RAM -> EEPROM ('b' command). Only call on explicit user confirmation."""
        cmd = b"b" + struct.pack(">H", VE_PAGE_NUM)
        resp = self.send_command(cmd)
        if not resp or resp[0] != SERIAL_RC_BURN_OK:
            raise RuntimeError(f"Manual burn failed: {resp!r}")
