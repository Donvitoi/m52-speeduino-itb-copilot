#!/usr/bin/env python3
"""
tests/test_serial_recovery.py

Host-model audit of speeduino-m52-adv/speeduino/comms.cpp:501-599 (M52_ADV_FORK).
For each representative request (live 'r', page read 'p', page write 'M', burn 'b'),
drops, duplicates, or inserts 1 byte at EVERY position on the wire, then verifies
that after at most 1000 ms (SERIAL_TIMEOUT = 400 ms) the ECU accepts and executes a
clean follow-up CRC32 request.
"""

from __future__ import annotations

import struct
import unittest
import zlib
from typing import List, Tuple

SERIAL_INACTIVE = 0
SERIAL_RECEIVE_INPROGRESS = 1
SERIAL_COMMAND_INPROGRESS_LEGACY = 2
SERIAL_TIMEOUT_MS = 400
SERIAL_BUFFER_SIZE = 264  # board_avr2560.h:18


def encode_frame(payload: bytes) -> bytes:
    crc = zlib.crc32(payload) & 0xFFFFFFFF
    return struct.pack(">H", len(payload)) + payload + struct.pack(">I", crc)


class CommsModel:
    """Faithful line-by-line state machine model of M52_ADV_FORK serialReceive()."""

    def __init__(self, allow_legacy: bool = False) -> None:
        self.rx: bytearray = bytearray()
        self.status = SERIAL_INACTIVE
        self.payload_len = 0
        self.bytes_rx = 0
        self.payload = bytearray(SERIAL_BUFFER_SIZE)
        self.rx_start_ms = 0
        self.now_ms = 0
        self.allow_legacy = allow_legacy
        self.legacy_cmd = 0
        self.legacy_needed = 0
        self.processed: List[bytes] = []
        self.errors: List[str] = []
        self.legacy_hits: List[int] = []

    def is_timeout(self) -> bool:
        return (self.now_ms - self.rx_start_ms) > SERIAL_TIMEOUT_MS

    def feed(self, data: bytes) -> None:
        self.rx.extend(data)

    def _read(self) -> int:
        b = self.rx[0]
        del self.rx[0]
        return b

    def _flush(self) -> None:
        self.rx.clear()

    def _step_legacy(self) -> None:
        # comms_legacy.cpp:58 resets serialReceiveStartTime = millis() on every call and has NO timeout.
        self.rx_start_ms = self.now_ms
        if self.status == SERIAL_INACTIVE:
            self.legacy_cmd = self._read()
            self.legacy_hits.append(self.legacy_cmd)
            # Byte counts from comms_legacy.cpp: 'a'=2, 'd'=2, 'E'=2, 'p'=6, 'r'=6
            needed_map = {ord("a"): 2, ord("d"): 2, ord("E"): 2, ord("p"): 6, ord("r"): 6}
            self.legacy_needed = needed_map.get(self.legacy_cmd, 0)
            if self.legacy_needed > 0:
                self.status = SERIAL_COMMAND_INPROGRESS_LEGACY
        if self.status == SERIAL_COMMAND_INPROGRESS_LEGACY:
            if len(self.rx) >= self.legacy_needed:
                for _ in range(self.legacy_needed):
                    self._read()
                self.legacy_needed = 0
                self.status = SERIAL_INACTIVE

    def step(self, dt_ms: int = 1) -> None:
        self.now_ms += dt_ms

        if self.status == SERIAL_COMMAND_INPROGRESS_LEGACY:
            # comms.cpp:491 returns directly after legacySerialCommand() without checking isRxTimeout()!
            self._step_legacy()
            return

        if len(self.rx) > 0 and self.status == SERIAL_INACTIVE:
            high_byte = self.rx[0]
            if high_byte == 0xF0:
                self._read()
                return
            if high_byte == ord("F"):
                # comms_legacy.cpp:128 prints "002" immediately, stays SERIAL_INACTIVE
                self._read()
                return
            if (((ord("A") <= high_byte <= ord("z")) or high_byte == ord("?")) and self.allow_legacy):
                # Legacy mode only exists prior to the first valid CRC32 packet
                self._step_legacy()
                return
            self.rx_start_ms = self.now_ms
            self.payload_len = 0
            self.bytes_rx = 0
            self.status = SERIAL_RECEIVE_INPROGRESS

        while len(self.rx) > 0 and self.status == SERIAL_RECEIVE_INPROGRESS:
            if self.payload_len == 0:
                if len(self.rx) < 2:
                    break
                self.payload_len = (self._read() << 8) | self._read()
                if self.payload_len == 0 or self.payload_len > SERIAL_BUFFER_SIZE:
                    self.status = SERIAL_INACTIVE
                    self._flush()
                    self.errors.append("RANGE_ERR")
                    return
            elif self.bytes_rx < self.payload_len:
                self.payload[self.bytes_rx] = self._read()
                self.bytes_rx += 1
            else:
                if len(self.rx) < 4:
                    break
                incoming_crc = (self._read() << 24) | (self._read() << 16) | (self._read() << 8) | self._read()
                self.status = SERIAL_INACTIVE
                body = bytes(self.payload[: self.payload_len])
                calc_crc = zlib.crc32(body) & 0xFFFFFFFF
                if incoming_crc == calc_crc:
                    self.processed.append(body)
                    self.allow_legacy = False
                else:
                    self.errors.append("CRC_ERR")
                    self._flush()

        if self.status == SERIAL_RECEIVE_INPROGRESS and self.is_timeout():
            self.status = SERIAL_INACTIVE
            self._flush()
            self.errors.append("TIMEOUT")

    def pump(self, total_ms: int, step_ms: int = 1) -> None:
        for _ in range(total_ms // step_ms):
            self.step(step_ms)


def _sample_requests() -> List[Tuple[str, bytes]]:
    return [
        ("r_live", b"r\x00\x30\x00\x00\x86\x00"),
        ("p_page_read", b"p\x00\x02\x00\x00\x10\x00"),
        ("M_page_write", b"M\x00\x02\x00\x00\x04\x00\x11\x22\x33\x44"),
        ("b_burn", b"b\x00\x02"),
    ]


class SerialRecoveryTest(unittest.TestCase):
    def _assert_recovers(self, corrupted: bytes, label: str) -> None:
        ecu = CommsModel(allow_legacy=False)
        ecu.feed(corrupted)
        ecu.pump(600)
        # Ensure we didn't get stuck and accept a valid request within <= 1000 ms total
        ecu.processed.clear()
        clean_payload = b"r\x00\x30\x00\x00\x86\x00"
        ecu.feed(encode_frame(clean_payload))
        ecu.pump(400)
        self.assertEqual(ecu.status, SERIAL_INACTIVE, f"Stuck state after {label}")
        self.assertEqual(ecu.processed, [clean_payload], f"Failed to recover after {label}")

    def test_drop_single_byte_every_position(self) -> None:
        for name, payload in _sample_requests():
            wire = encode_frame(payload)
            for i in range(len(wire)):
                corrupted = wire[:i] + wire[i + 1 :]
                self._assert_recovers(corrupted, f"{name}:drop@{i}")

    def test_duplicate_single_byte_every_position(self) -> None:
        for name, payload in _sample_requests():
            wire = encode_frame(payload)
            for i in range(len(wire)):
                corrupted = wire[:i] + wire[i : i + 1] + wire[i:]
                self._assert_recovers(corrupted, f"{name}:dup@{i}")

    def test_insert_single_byte_every_position(self) -> None:
        for name, payload in _sample_requests():
            wire = encode_frame(payload)
            for i in range(len(wire) + 1):
                for ins in (0x00, 0x46, 0x5A, 0xF0, 0xFF):
                    corrupted = wire[:i] + bytes([ins]) + wire[i:]
                    self._assert_recovers(corrupted, f"{name}:ins(0x{ins:02X})@{i}")

    def test_back_to_back_valid_requests_after_error(self) -> None:
        ecu = CommsModel(allow_legacy=False)
        # Send truncated frame followed by clean frame after timeout
        good = b"p\x00\x02\x00\x00\x08\x00"
        wire = encode_frame(good)
        ecu.feed(wire[:-2])
        ecu.pump(450)
        self.assertIn("TIMEOUT", ecu.errors)
        ecu.feed(wire)
        ecu.pump(10)
        self.assertEqual(ecu.processed, [good])

    def test_legacy_window_stray_bytes_before_first_crc_frame(self) -> None:
        """Documents pre-CRC32 window (right after boot/DTR reset):
        comms_legacy.cpp:58 resets rx timeout every call and has NO timeout for a/d/E/p/r.
        A lone stray byte leaves the ECU in SERIAL_COMMAND_INPROGRESS_LEGACY until N bytes arrive;
        once N bytes arrive (e.g. from a subsequent CRC32 frame), those bytes are swallowed and the
        ECU returns to SERIAL_INACTIVE (still with allow_legacy=True until a clean CRC32 succeeds)."""
        for stray, needed in ((b"a", 2), (b"E", 2), (b"p", 6), (b"r", 6)):
            ecu = CommsModel(allow_legacy=True)
            ecu.feed(stray)
            ecu.pump(1000)
            # Still stuck waiting for `needed` bytes — NO timeout fired!
            self.assertEqual(ecu.status, SERIAL_COMMAND_INPROGRESS_LEGACY, f"stray {stray!r} should hold legacy state")
            self.assertEqual(ecu.errors, [], f"stray {stray!r} has no timeout in comms_legacy.cpp")
            # Feeding `needed` padding bytes frees the parser; then a valid CRC32 frame succeeds and locks out legacy mode
            ecu.feed(b"\x00" * needed)
            ecu.pump(5)
            self.assertEqual(ecu.status, SERIAL_INACTIVE)
            clean = b"r\x00\x30\x00\x00\x86\x00"
            ecu.feed(encode_frame(clean))
            ecu.pump(50)
            self.assertEqual(ecu.processed, [clean])
            self.assertFalse(ecu.allow_legacy, "First valid CRC32 command must clear allow_legacy")


if __name__ == "__main__":
    unittest.main()
