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
from copilot.m52_multitable_optimizer import M52Page15Config

SERIAL_RC_OK = 0x00
SERIAL_RC_BURN_OK = 0x04
SERIAL_RC_TIMEOUT = 0x80
SERIAL_RC_CRC_ERR = 0x82
SERIAL_RC_UKWN_ERR = 0x83
SERIAL_RC_RANGE_ERR = 0x84
SERIAL_RC_BUSY_ERR = 0x85

SERIAL_BUFFER_SIZE = 264  # AVR serialPayload capacity (256 + 7 + 1, board_avr2560.h)
MIN_FREE_RAM_BYTES = 250  # campaign invariant (never configurable below)
AUTO_BURN = False  # invariant: the driver never burns on its own
SAMPLE_MAX_AGE_S = 2.0
PAGE_SIZES = {
    1: 128, 2: 288, 3: 288, 4: 128, 5: 288, 6: 128, 7: 240, 8: 384,
    9: 192, 10: 192, 11: 288, 12: 192, 13: 128, 14: 288, 15: 256,
}  # == ini_page_sizes (pages.cpp:27)


class SpeeduinoProtocolError(RuntimeError):
    """Raised on framing, CRC32, length-mismatch, or ECU return-code protocol errors."""


class SpeeduinoDisconnected(ConnectionError):
    """Raised when the ECU serial transport fails or is closed."""


class WriteVerifyError(SpeeduinoProtocolError):
    """Raised when post-write RAM read-back does not match the bytes written."""


class BurnRefused(PermissionError):
    """Raised when an EEPROM burn or locked Page 15 write violates safety preconditions."""

CONFIG2_PAGE_NUM = 1
VE_PAGE_NUM = 2
IGN_PAGE_NUM = 3
CONFIG6_PAGE_NUM = 6
VVT_PAGE_NUM = 7
M52_PAGE_NUM = 15

FUEL_ALGO_OFFSET = 37
IGN_ALGO_OFFSET = 26
VVT_LOAD_SRC_OFFSET = 6
VE_TABLE_BYTES = 256
RPM_BINS_OFFSET = 256
LOAD_BINS_OFFSET = 272
VE_PAGE_SIZE = 288
IGN_PAGE_SIZE = 288
IGN_OFFSET_DEG = 40
VVT_PAGE_SIZE = 240
VVT_TABLE_OFFSET = 80
VVT_TABLE_BYTES = 64
VVT_RPM_OFFSET = 144
VVT_LOAD_OFFSET = 152
M52_PAGE_SIZE = 256
M52_CFG_OFFSET = 106
M52_CFG_SIZE = 94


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
    advance_deg = float(struct.unpack_from("<b", buf, 24)[0])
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
    ign_load = float(struct.unpack_from("<h", buf, 88)[0])
    map_dot = float(struct.unpack_from("<h", buf, 93)[0])
    vvt1_duty = float(buf[98]) * 0.5
    knock_active = bool(buf[127] & (1 << 3)) if len(buf) >= 130 else False
    knock_count = int(buf[128]) if len(buf) >= 130 else 0
    knock_retard = float(buf[129]) if len(buf) >= 130 else 0.0

    m52_itb_load = 0.0
    m52_charge_temp = iat_c
    m52_xtau_corr = 0.0
    m52_flags = 0
    if len(buf) >= 134:
        m52_itb_load = float(buf[130])
        m52_xtau_corr = float(struct.unpack_from("<b", buf, 132)[0])
        m52_flags = int(buf[133])
        # On stock 2025.01.6, bytes 130..133 may come back zero-padded (buf[131]==0 -> -40C)
        if not (buf[131] == 0 and m52_flags == 0 and m52_itb_load == 0.0):
            m52_charge_temp = float(buf[131]) - 40.0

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
        advance_deg=advance_deg,
        ign_load=ign_load,
        knock_count=knock_count,
        knock_retard=knock_retard,
        knock_active=knock_active,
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

        # Page 3 (Ignition 288 B: 16x16 advance+40 + 16 rpmBins + 16 ignLoadBins)
        self.page3_ram = bytearray(IGN_PAGE_SIZE)
        for li in range(16):
            for ri in range(16):
                deg = int(min(36, max(16, 16 + ri * 1.1 - max(0, li - 6) * 1.1)))
                self.page3_ram[li * 16 + ri] = deg + IGN_OFFSET_DEG
        for idx, rv in enumerate(rpm_bins):
            self.page3_ram[RPM_BINS_OFFSET + idx] = rv // 100
        for idx, lv in enumerate(load_bins):
            self.page3_ram[LOAD_BINS_OFFSET + idx] = int(round(lv / 2.0))
        self.page3_eeprom = bytearray(self.page3_ram)

        # Page 6 (128 B): vvtLoadSource = MAP (0)
        self.page6_ram = bytearray(128)

        # Page 7 (240 B): 8x8 VVT (offsets 80..143) + bins (144..159)
        self.page7_ram = bytearray(VVT_PAGE_SIZE)
        vvt_rpms = [900, 1000, 2000, 3000, 4000, 4100, 5000, 6000]
        vvt_loads = [20, 30, 40, 50, 60, 70, 80, 100]
        for li in range(8):
            for ri in range(8):
                on = (li >= 4 and 1 <= ri <= 4)
                self.page7_ram[VVT_TABLE_OFFSET + li * 8 + ri] = 200 if on else 0
        for idx, rv in enumerate(vvt_rpms):
            self.page7_ram[VVT_RPM_OFFSET + idx] = rv // 100
        for idx, lv in enumerate(vvt_loads):
            self.page7_ram[VVT_LOAD_OFFSET + idx] = int(round(lv / 2.0))
        self.page7_eeprom = bytearray(self.page7_ram)

        # Page 15 (256 B): M52 v3 advanced parameters at bytes 106..199
        self.page15_ram = bytearray(M52_PAGE_SIZE)
        self.page15_ram[M52_CFG_OFFSET:M52_CFG_OFFSET + M52_CFG_SIZE] = M52Page15Config().to_bytes()
        self.page15_eeprom = bytearray(self.page15_ram)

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
        struct.pack_into("<h", buf, 88, int(map_kpa))
        struct.pack_into("<h", buf, 93, 0)  # MAPdot
        buf[24] = 22
        buf[98] = 200 if (1500 <= rpm <= 4800 and tps >= 5.0) else 0
        # 4 M52 v3 channels
        buf[130] = int(load)
        buf[131] = int(round(36 + 40))  # Charge temp 36C
        struct.pack_into("<b", buf, 132, 0)
        buf[133] = 0x11 if load >= 50 else 0x10
        return buf

    def handle_payload(self, payload: bytes) -> bytes:
        if not payload or len(payload) > SERIAL_BUFFER_SIZE:
            return bytes([SERIAL_RC_RANGE_ERR])
        cmd = chr(payload[0])
        if cmd == "Q":
            return bytes([SERIAL_RC_OK]) + b"speeduino 202501"
        if cmd == "S":
            return bytes([SERIAL_RC_OK]) + b"Speeduino 2025.01.7"
        if cmd == "A":
            return bytes([SERIAL_RC_OK]) + bytes(self._build_live_bytes())
        if cmd == "r":
            if len(payload) < 7:
                return bytes([SERIAL_RC_RANGE_ERR])
            if payload[2] == 0x30:
                offset = struct.unpack_from("<H", payload, 3)[0]
                length = struct.unpack_from("<H", payload, 5)[0]
                live = self._build_live_bytes()
                if offset + length > len(live):
                    return bytes([SERIAL_RC_RANGE_ERR])
                return bytes([SERIAL_RC_OK]) + bytes(live[offset:offset + length])
            return bytes([SERIAL_RC_UKWN_ERR])
        if cmd == "p":
            if len(payload) < 7:
                return bytes([SERIAL_RC_RANGE_ERR])
            page = struct.unpack_from(">H", payload, 1)[0]
            offset = struct.unpack_from("<H", payload, 3)[0]
            length = struct.unpack_from("<H", payload, 5)[0]
            page_map = {
                CONFIG2_PAGE_NUM: self.page1_ram,
                VE_PAGE_NUM: self.page2_ram,
                IGN_PAGE_NUM: self.page3_ram,
                CONFIG6_PAGE_NUM: self.page6_ram,
                VVT_PAGE_NUM: self.page7_ram,
                M52_PAGE_NUM: self.page15_ram,
            }
            buf = page_map.get(page)
            if buf is not None and offset + length <= len(buf) and (length + 1) <= SERIAL_BUFFER_SIZE:
                return bytes([SERIAL_RC_OK]) + bytes(buf[offset:offset + length])
            return bytes([SERIAL_RC_RANGE_ERR])
        if cmd == "M":
            if len(payload) < 7:
                return bytes([SERIAL_RC_RANGE_ERR])
            page = struct.unpack_from(">H", payload, 1)[0]
            offset = struct.unpack_from("<H", payload, 3)[0]
            length = struct.unpack_from("<H", payload, 5)[0]
            if 7 + length > len(payload):
                return bytes([SERIAL_RC_RANGE_ERR])
            data = payload[7:7 + length]
            ram_map = {
                VE_PAGE_NUM: self.page2_ram,
                IGN_PAGE_NUM: self.page3_ram,
                VVT_PAGE_NUM: self.page7_ram,
                M52_PAGE_NUM: self.page15_ram,
            }
            buf = ram_map.get(page)
            if buf is None or len(data) != length or offset + length > len(buf):
                return bytes([SERIAL_RC_RANGE_ERR])
            buf[offset:offset + length] = data
            self.ram_write_count += 1
            return bytes([SERIAL_RC_OK])
        if cmd == "t":
            if len(payload) < 7:
                return bytes([SERIAL_RC_RANGE_ERR])
            sub = payload[2]
            offset = struct.unpack_from(">H", payload, 3)[0]
            cal_len = struct.unpack_from(">H", payload, 5)[0]
            if 7 + cal_len > len(payload):
                return bytes([SERIAL_RC_RANGE_ERR])
            if sub == 2:  # O2_CALIBRATION_PAGE
                if offset + cal_len > 1024:
                    return bytes([SERIAL_RC_RANGE_ERR])
                return bytes([SERIAL_RC_OK])
            if sub in (0, 1):  # IAT/CLT calibration pages
                return bytes([SERIAL_RC_OK]) if cal_len == 64 else bytes([SERIAL_RC_RANGE_ERR])
            return bytes([SERIAL_RC_RANGE_ERR])
        if cmd == "b":
            if len(payload) < 3:
                return bytes([SERIAL_RC_RANGE_ERR])
            page = struct.unpack_from(">H", payload, 1)[0]
            burn_map = {
                VE_PAGE_NUM: (self.page2_ram, self.page2_eeprom),
                IGN_PAGE_NUM: (self.page3_ram, self.page3_eeprom),
                VVT_PAGE_NUM: (self.page7_ram, self.page7_eeprom),
                M52_PAGE_NUM: (self.page15_ram, self.page15_eeprom),
            }
            pair = burn_map.get(page)
            if pair is None:
                return bytes([SERIAL_RC_RANGE_ERR])
            pair[1][:] = pair[0][:]
            self.burn_count += 1
            return bytes([SERIAL_RC_BURN_OK])
        return bytes([SERIAL_RC_UKWN_ERR])

    def reset_rx(self) -> None:
        with self._lock:
            self._rx_buf.clear()

    def exchange_frame(self, raw_frame: bytes) -> bytes:
        """Process raw wire bytes (used by Mode 1 TCP proxy in simulator mode)."""
        resp_frames = bytearray()
        with self._lock:
            self._rx_buf.extend(raw_frame)
            while len(self._rx_buf) >= 2:
                (plen,) = struct.unpack_from(">H", self._rx_buf, 0)
                if plen == 0 or plen > SERIAL_BUFFER_SIZE:
                    self._rx_buf.clear()
                    resp_frames.extend(encode_crc_frame(bytes([SERIAL_RC_RANGE_ERR])))
                    break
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
        self.signature: str = ""
        self.product: str = ""
        self.is_m52_v3: bool = False
        self.och_m52_ok: bool = False
        self._closed: bool = False

    def open(self) -> None:
        self._closed = False
        self._och_length = 134
        self.signature = ""
        self.product = ""
        self.is_m52_v3 = False
        self.och_m52_ok = False
        if self.port.startswith("sim://"):
            if self.sim_ecu is None:
                self.sim_ecu = SimulatedSpeeduinoECU()
            return
        try:
            self._ser = open_safe_serial(self.port, self.baudrate, self.timeout)
        except Exception as exc:
            raise ConnectionError(f"Cannot open serial port '{self.port}' (close TunerStudio or check USB): {exc}") from exc
        time.sleep(2.2)  # Allow Mega2560 bootloader finish if DTR reset occurred on open
        try:
            self._ser.reset_input_buffer()
        except (serial.SerialException, OSError) as exc:
            self.close()
            raise SpeeduinoDisconnected(f"ECU desconectada: {exc}") from exc

    def close(self) -> None:
        self._closed = True
        if self._ser is not None:
            try:
                self._ser.close()
            finally:
                self._ser = None

    @property
    def is_connected(self) -> bool:
        return (self.sim_ecu is not None and not self._closed) or (self._ser is not None and self._ser.is_open)

    def _read_exact(self, n: int) -> bytes:
        assert self._ser is not None
        out = bytearray()
        deadline = time.monotonic() + self.timeout
        while len(out) < n and time.monotonic() < deadline:
            chunk = self._ser.read(n - len(out))
            if chunk:
                out.extend(chunk)
        return bytes(out)

    def _resync(self) -> None:
        if self._ser is not None and self._ser.is_open:
            time.sleep(0.15)
            self._ser.reset_input_buffer()

    def send_command(self, payload: bytes, expect_len: Optional[int] = None, retries: int = 0) -> bytes:
        frame = encode_crc_frame(payload)
        attempts = max(0, int(retries)) + 1
        cmd_hex = f"0x{payload[0]:02x}" if payload else "empty"
        last_err: Optional[Exception] = None
        with self._lock:
            for attempt in range(attempts):
                try:
                    if self.sim_ecu is not None and self._ser is None:
                        if self._closed:
                            raise SpeeduinoDisconnected("ECU desconectada: simulador fechado")
                        resp_wire = self.sim_ecu.exchange_frame(frame)
                        pos = 0

                        def _sim_read(n: int) -> bytes:
                            nonlocal pos
                            chunk = resp_wire[pos:pos + n]
                            pos += len(chunk)
                            return chunk

                        resp = decode_crc_frame(_sim_read)
                    else:
                        if self._ser is None or not self._ser.is_open:
                            raise SpeeduinoDisconnected("ECU desconectada: porta serial fechada")
                        try:
                            self._ser.reset_input_buffer()
                            self._ser.write(frame)
                            self._ser.flush()
                            resp = decode_crc_frame(self._read_exact)
                        except (TimeoutError, serial.SerialTimeoutException) as exc:
                            raise TimeoutError(str(exc)) from exc
                        except (serial.SerialException, OSError) as exc:
                            self.close()
                            raise SpeeduinoDisconnected(f"ECU desconectada: {exc}") from exc

                    if expect_len is not None and resp and resp[0] == SERIAL_RC_OK and len(resp) != expect_len:
                        raise ValueError(
                            f"Unexpected response length for cmd {cmd_hex}: got {len(resp)}, expected {expect_len}"
                        )
                    return resp
                except (TimeoutError, ValueError) as exc:
                    last_err = exc
                    try:
                        self._resync()
                    except (serial.SerialException, OSError) as rexc:
                        self.close()
                        raise SpeeduinoDisconnected(f"ECU desconectada: {rexc}") from rexc
                    if attempt + 1 >= attempts:
                        raise SpeeduinoProtocolError(str(exc)) from exc
        raise SpeeduinoProtocolError(str(last_err) if last_err else "Protocol error")

    def ping_signature(self) -> Tuple[str, str]:
        q_resp: bytes = b""
        q_expect = 1 + len("speeduino 202501")
        retry_delays = (0.6, 1.2, 1.5, 0.0)
        for attempt, delay in enumerate(retry_delays, 1):
            try:
                q_resp = self.send_command(b"Q", expect_len=q_expect, retries=1)
                if not q_resp or q_resp[0] != SERIAL_RC_OK:
                    raise SpeeduinoProtocolError(f"Unexpected Q response: {q_resp!r}")
                break
            except (TimeoutError, ValueError, RuntimeError):
                if self._ser is None or attempt >= len(retry_delays):
                    raise
                # Wait for Mega2560 bootloader / flush stray 0xF0 / framing noise and retry
                time.sleep(delay)
                try:
                    self._ser.reset_input_buffer()
                except (serial.SerialException, OSError) as exc:
                    self.close()
                    raise SpeeduinoDisconnected(f"ECU desconectada: {exc}") from exc

        try:
            s_resp = self.send_command(b"S", retries=1)
        except (TimeoutError, ValueError, SpeeduinoProtocolError):
            if self._ser is None:
                raise
            time.sleep(0.2)
            try:
                self._ser.reset_input_buffer()
            except (serial.SerialException, OSError) as exc:
                self.close()
                raise SpeeduinoDisconnected(f"ECU desconectada: {exc}") from exc
            s_resp = self.send_command(b"S", retries=1)

        if s_resp and s_resp[0] == SERIAL_RC_OK and len(s_resp) > 65:
            with self._lock:
                try:
                    self._resync()
                except (serial.SerialException, OSError) as exc:
                    self.close()
                    raise SpeeduinoDisconnected(f"ECU desconectada: {exc}") from exc
            raise SpeeduinoProtocolError(f"Unexpected S product length: {len(s_resp) - 1} (> 64)")

        sig = q_resp[1:].decode("ascii", errors="ignore").strip()
        prod = s_resp[1:].decode("ascii", errors="ignore").strip() if s_resp and s_resp[0] == SERIAL_RC_OK else ""
        self.signature = sig
        self.product = prod
        self.is_m52_v3 = (self.signature == "speeduino 202501") and ("2025.01.7" in self.product)
        return sig, prod

    def read_live_data(self, t_sec: float) -> TelemetrySample:
        cmd = b"r\x00\x30" + struct.pack("<HH", 0, self._och_length)
        resp = self.send_command(cmd, expect_len=1 + self._och_length, retries=1)
        if resp and resp[0] == SERIAL_RC_RANGE_ERR and self._och_length == 134:
            # Fallback automatically once to stock 130-byte liveData if ECU runs non-M52 firmware
            self._och_length = 130
            cmd = b"r\x00\x30" + struct.pack("<HH", 0, self._och_length)
            resp = self.send_command(cmd, expect_len=1 + self._och_length, retries=1)
        if not resp or resp[0] != SERIAL_RC_OK:
            raise SpeeduinoProtocolError(f"liveData 'r\\x30' failed: rc=0x{resp[0]:02x}" if resp else "Empty liveData")
        self.och_m52_ok = (self._och_length == 134)
        return decode_live_data(resp[1:], t_sec=t_sec, fuel_load_scale=self._fuel_load_feedback_scale)

    @staticmethod
    def _validate_page_range(page: int, offset: int, length: int) -> None:
        if isinstance(page, bool) or page not in PAGE_SIZES:
            raise ValueError(f"Invalid Speeduino page: {page}")
        if isinstance(offset, bool) or isinstance(length, bool) or offset < 0 or length < 0:
            raise ValueError(f"Invalid page range: page={page}, offset={offset}, length={length}")
        if offset + length > PAGE_SIZES[page]:
            raise ValueError(
                f"Page {page} range out of bounds: offset={offset}, length={length}, size={PAGE_SIZES[page]}"
            )

    def read_page_raw(self, page: int, offset: int, length: int) -> bytes:
        self._validate_page_range(page, offset, length)
        buf = bytearray()
        chunk_size = 64
        pos = 0
        while pos < length:
            ln = min(chunk_size, length - pos)
            cmd = b"p" + struct.pack(">H", page) + struct.pack("<H", offset + pos) + struct.pack("<H", ln)
            resp = self.send_command(cmd, expect_len=ln + 1, retries=1)
            if not resp or resp[0] != SERIAL_RC_OK:
                raise SpeeduinoProtocolError(f"Page {page} read failed at offset {offset + pos}: {resp!r}")
            buf.extend(resp[1:])
            pos += ln
        return bytes(buf)

    def write_page_ram_raw(self, page: int, offset: int, data: bytes, verify: bool = True) -> None:
        raw = bytes(data)
        self._validate_page_range(page, offset, len(raw))
        chunk_size = 64
        pos = 0
        while pos < len(raw):
            chunk = raw[pos:pos + chunk_size]
            cmd = (
                b"M"
                + struct.pack(">H", page)
                + struct.pack("<H", offset + pos)
                + struct.pack("<H", len(chunk))
                + chunk
            )
            resp = self.send_command(cmd, expect_len=1, retries=1)
            if not resp or resp[0] != SERIAL_RC_OK:
                raise SpeeduinoProtocolError(f"Page {page} RAM write failed at offset {offset + pos}: {resp!r}")
            pos += len(chunk)
        if verify and raw:
            readback = self.read_page_raw(page, offset, len(raw))
            if readback != raw:
                for i, (wrote_b, read_b) in enumerate(zip(raw, readback)):
                    if wrote_b != read_b:
                        raise WriteVerifyError(
                            f"page {page} offset {offset + i}: wrote 0x{wrote_b:02x} read 0x{read_b:02x}"
                        )
                raise WriteVerifyError(
                    f"page {page} offset {offset}: length mismatch ({len(raw)} vs {len(readback)})"
                )

    def burn_page_manual(
        self,
        page: int,
        *,
        confirm: bool,
        free_ram_bytes: Optional[int],
        sample_age_s: Optional[float],
    ) -> None:
        """Explicitly burn one page RAM -> EEPROM ('b' command). Only call on explicit user confirmation."""
        if AUTO_BURN:  # defensive: must stay False
            raise BurnRefused("auto_burn must be False")
        if confirm is not True:
            raise BurnRefused("Burn requires explicit confirm=True")
        if (
            free_ram_bytes is None
            or isinstance(free_ram_bytes, bool)
            or sample_age_s is None
            or isinstance(sample_age_s, bool)
        ):
            raise BurnRefused("Burn requires a fresh liveData sample (<= 2 s)")
        try:
            age_val = float(sample_age_s)
        except (TypeError, ValueError) as exc:
            raise BurnRefused("Burn requires a fresh liveData sample (<= 2 s)") from exc
        if math.isnan(age_val) or age_val < 0.0 or age_val > SAMPLE_MAX_AGE_S:
            raise BurnRefused("Burn requires a fresh liveData sample (<= 2 s)")
        try:
            ram_val = int(free_ram_bytes)
        except (TypeError, ValueError) as exc:
            raise BurnRefused("Burn requires a fresh liveData sample (<= 2 s)") from exc
        if ram_val < MIN_FREE_RAM_BYTES:
            raise BurnRefused(f"ECU freeRAM {free_ram_bytes} B < {MIN_FREE_RAM_BYTES} B")
        if isinstance(page, bool) or page not in PAGE_SIZES:
            raise ValueError(f"Invalid Speeduino page: {page}")
        if page == M52_PAGE_NUM and not (self.is_m52_v3 and self.och_m52_ok):
            raise BurnRefused("Page 15 burn locked: firmware 2025.01.7 M52 v3 not confirmed")
        resp = self.send_command(b"b" + struct.pack(">H", page), expect_len=1, retries=0)
        if not resp or resp[0] != SERIAL_RC_BURN_OK or len(resp) != 1:
            raise SpeeduinoProtocolError(f"Manual burn on page {page} failed: {resp!r}")

    def read_ve_page(self) -> Tuple[List[List[int]], List[int], List[int]]:
        """Read Page 2 (288 bytes) + Page 1 fuelAlgorithm: returns (16x16 ve_table, 16 rpm_bins, 16 load_bins)."""
        load_scale = 2.0
        self._fuel_load_feedback_scale = 1.0
        try:
            algo_b = self.read_page_raw(CONFIG2_PAGE_NUM, FUEL_ALGO_OFFSET, 1)
            algo = algo_b[0] & 0x07
            is_map_or_imap = algo in (0, 2)
            load_scale = 2.0 if is_map_or_imap else 0.5
            self._fuel_load_feedback_scale = 1.0 if is_map_or_imap else 0.25
        except Exception:
            load_scale = 2.0
            self._fuel_load_feedback_scale = 1.0

        buf = self.read_page_raw(VE_PAGE_NUM, 0, VE_PAGE_SIZE)
        ve_table = [[int(buf[li * 16 + ri]) for ri in range(16)] for li in range(16)]
        rpm_bins = [int(buf[RPM_BINS_OFFSET + i]) * 100 for i in range(16)]
        load_bins = [int(round(buf[LOAD_BINS_OFFSET + i] * load_scale)) for i in range(16)]
        return ve_table, rpm_bins, load_bins

    def read_ign_page(self) -> Tuple[List[List[int]], List[int], List[float]]:
        """Read Page 3 (288 bytes) + Page 1 ignAlgorithm: returns (16x16 advance deg, 16 rpm_bins, 16 load_bins)."""
        load_scale = 2.0
        try:
            b = self.read_page_raw(CONFIG2_PAGE_NUM, IGN_ALGO_OFFSET, 1)[0]
            algo = (b >> 4) & 0x07
            load_scale = 2.0 if algo in (0, 2) else 0.5
        except Exception:
            load_scale = 2.0
        buf = self.read_page_raw(IGN_PAGE_NUM, 0, IGN_PAGE_SIZE)
        ign_table = [[int(buf[li * 16 + ri]) - IGN_OFFSET_DEG for ri in range(16)] for li in range(16)]
        rpm_bins = [int(buf[RPM_BINS_OFFSET + i]) * 100 for i in range(16)]
        load_bins = [float(round(buf[LOAD_BINS_OFFSET + i] * load_scale, 1)) for i in range(16)]
        return ign_table, rpm_bins, load_bins

    def write_ign_table_ram(self, table_16x16: List[List[int]]) -> None:
        flat = bytes(
            max(0, min(255, int(round(table_16x16[li][ri])) + IGN_OFFSET_DEG))
            for li in range(16) for ri in range(16)
        )
        self.write_page_ram_raw(IGN_PAGE_NUM, 0, flat)

    def read_vvt_page(self) -> Tuple[List[List[float]], List[int], List[float]]:
        """Read Page 7 VVT 8x8 table (offsets 80..159) + Page 6 vvtLoadSource."""
        load_scale = 2.0
        try:
            b = self.read_page_raw(CONFIG6_PAGE_NUM, VVT_LOAD_SRC_OFFSET, 1)[0]
            src = (b >> 2) & 0x03
            load_scale = 2.0 if src == 0 else 0.5
        except Exception:
            load_scale = 2.0
        buf = self.read_page_raw(VVT_PAGE_NUM, VVT_TABLE_OFFSET, 80)
        vvt_table = [[round(buf[li * 8 + ri] * 0.5, 1) for ri in range(8)] for li in range(8)]
        rpm_bins = [int(buf[64 + i]) * 100 for i in range(8)]
        load_bins = [float(round(buf[72 + i] * load_scale, 1)) for i in range(8)]
        return vvt_table, rpm_bins, load_bins

    def write_vvt_table_ram(self, table_8x8: List[List[float]]) -> None:
        flat = bytes(
            max(0, min(200, int(round(table_8x8[li][ri] * 2.0))))
            for li in range(8) for ri in range(8)
        )
        self.write_page_ram_raw(VVT_PAGE_NUM, VVT_TABLE_OFFSET, flat)

    def read_m52_page15(self) -> M52Page15Config:
        raw = self.read_page_raw(M52_PAGE_NUM, M52_CFG_OFFSET, M52_CFG_SIZE)
        return M52Page15Config.from_bytes(raw)

    def write_m52_page15_ram(self, cfg: M52Page15Config) -> None:
        if not (self.is_m52_v3 and self.och_m52_ok):
            raise BurnRefused("Page 15 locked: firmware 2025.01.7 M52 v3 not confirmed")
        self.write_page_ram_raw(M52_PAGE_NUM, M52_CFG_OFFSET, cfg.to_bytes())

    def write_ve_chunk(self, offset: int, data: bytes) -> None:
        """Write bytes to Page 2 RAM ONLY (command 'M'). Does NOT burn EEPROM."""
        if offset < 0 or offset + len(data) > VE_TABLE_BYTES:
            raise ValueError(f"VE RAM write out of bounds: offset={offset}, len={len(data)}")
        self.write_page_ram_raw(VE_PAGE_NUM, offset, data)

    def write_ve_table_ram(self, table_16x16: List[List[int]]) -> None:
        """Write full 16x16 VE table to RAM in 64-byte chunks (NEVER auto-burns)."""
        if len(table_16x16) != 16 or any(len(row) != 16 for row in table_16x16):
            raise ValueError("VE table must be 16x16")
        flat = bytes(max(1, min(255, int(round(table_16x16[li][ri])))) for li in range(16) for ri in range(16))
        self.write_page_ram_raw(VE_PAGE_NUM, 0, flat)

    def burn_ve_page_manual(
        self,
        *,
        confirm: bool,
        free_ram_bytes: Optional[int],
        sample_age_s: Optional[float],
    ) -> None:
        """Explicitly burn Page 2 RAM -> EEPROM ('b' command). Only call on explicit user confirmation."""
        self.burn_page_manual(
            VE_PAGE_NUM,
            confirm=confirm,
            free_ram_bytes=free_ram_bytes,
            sample_age_s=sample_age_s,
        )
