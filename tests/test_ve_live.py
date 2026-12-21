"""Independent virtual projection tests. No physical serial transport."""

import struct
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from copilot.ve_studio.analysis import Session
from copilot.ve_studio.demo import sample
from copilot.ve_studio.live import VirtualVE
from copilot.ve_studio.runner import Job
from copilot.ve_studio.sources import REQUIRED, Tune

BASE = Path(__file__).resolve().parents[1] / "dist/M52_StageB_ITB_Blended.msq"


def recording(tune, xml, count=360):
    names = (*REQUIRED, "Engine Prot. RPM", "Engine Prot. CLT")
    header = bytearray()
    for name in names:
        f = bytearray(89)
        f[0] = 7
        f[1 : 1 + len(name)] = name.encode("ascii")
        struct.pack_into(">ff", f, 46, 1.0, 0.0)
        header.extend(f)
    info = (
        b"Speeduino 2025.01.7\nNEW_INFO_PROVIDER,LogStart_MAIN_TUNE,Type:msqVisible:falseLength:"
        + str(len(xml)).encode()
        + b"\n"
        + xml
        + b"\0"
    )
    if not xml:
        info = b"Speeduino 2025.01.7\n"
    start = 24 + len(header)
    raw = bytearray(
        struct.pack(">6sHIIIHH", b"MLVLG\0", 2, 0, start, start + len(info), 4 * len(names), len(names))
        + header
        + info
    )
    for i in range(count):
        row = sample(tune, i * 0.08, 2000 if i % 120 < 65 else 2700, 40, 0.04 if i % 120 < 65 else 0.0)
        payload = struct.pack(">" + str(len(names)) + "f", *(row.get(k, 0) for k in names))
        raw.extend(b"\0" * 4 + payload + bytes((sum(payload) % 256,)))
    return raw


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.tune = Tune.read(BASE)

    def test_next_mlg_skips_existing_and_applies_only_in_memory(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder / "old.mlg").write_bytes(b"old")
            job = Job.next_recording(self.tune, folder)
            frames = []

            def emit(r):
                frames.append(r)
                if r.waiting_for_log:
                    (folder / "new.mlg").write_bytes(recording(self.tune, BASE.read_bytes()))
                else:
                    job.stop.set()

            report = job.run(emit)
            self.assertEqual(report.total, 360)
            self.assertEqual(report.source, "new.mlg")
            self.assertEqual(report.virtual_changes, ((85, 76),))
            self.assertFalse(frames[-1].finalized)
            self.assertEqual(job.virtual.values, self.tune.ve)
            self.assertEqual(job.virtual.updates, 1)
            self.assertEqual(Tune.read(BASE), self.tune)

    def test_snapshot_mismatch_never_applies(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "new.mlg"
            xml = BASE.read_bytes().replace(b"Prevent When Running", b"Disabled")
            p.write_bytes(recording(self.tune, xml))
            job = Job(self.tune, [p], True)
            r = job.run(lambda _: job.stop.set())
            self.assertTrue(any("resetControl" in msg for msg in r.warnings))
            self.assertEqual(r.changed, [])
            self.assertEqual(job.virtual.updates, 0)

    def test_no_header_or_snapshot_blocks_manual_follow(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "unverified.mlg"
            missing = recording(self.tune, b"")
            versionless = recording(self.tune, BASE.read_bytes()).replace(
                b"Speeduino 2025.01.7", b"Xpeeduino 2025.01.7", 1
            )
            for bad in (missing, versionless):
                p.write_bytes(bad)
                job = Job(self.tune, [p], True)
                rep = job.run(lambda _, run=job: run.stop.set())
                self.assertFalse(rep.changed)
                self.assertTrue(rep.warnings)
                self.assertEqual(job.virtual.updates, 0)

    def test_partial_or_unread_tail_does_not_populate_shadow(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "delayed.mlg"
            for blob in (
                recording(self.tune, BASE.read_bytes(), 600),
                recording(self.tune, BASE.read_bytes())[:-1],
            ):
                p.write_bytes(blob)
                job = Job(self.tune, [p], True)
                previews = []

                def on_frame(r, frames=previews, run=job):
                    frames.append(r)
                    run.stop.set()

                job.run(on_frame)
                self.assertFalse(previews[0].at_tail)
                self.assertFalse(previews[0].virtual_changes)

    def test_do_not_auto_choose_two_new_logs(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            job = Job.next_recording(self.tune, folder)
            (folder / "a.mlg").touch()
            (folder / "b.mlg").touch()
            with self.assertRaisesRegex(ValueError, "Mais de um log"):
                job.run()
            self.assertEqual(job.virtual.updates, 0)

    def test_four_corner_episode_is_not_a_vote(self):
        s = Session(self.tune)
        s.start_log("idle", self.tune.version)
        for i in range(80):
            s.observe(sample(self.tune, 0.08 * i, 2350, 43, -0.05))
        r = s.fit()
        self.assertEqual(r.accepted, 0)
        self.assertEqual(r.changed, [])
        self.assertTrue(any("Entre nós" in e.label for e in r.episodes))
        self.assertTrue(all(c.visits == 0 for c in r.cells))

    def test_virtual_rollback_and_no_compounding(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "live.mlg"
            p.write_bytes(recording(self.tune, BASE.read_bytes()))
            r = Job(self.tune, [p]).run()
            bank = VirtualVE(self.tune)
            self.assertEqual(bank.refresh(r)[85], 76)
            self.assertEqual(bank.refresh(r)[85], 76)
            self.assertEqual(bank.updates, 1)
            self.assertEqual(bank.refresh(replace(r, warnings=("CLT",))), self.tune.ve)
            self.assertEqual(bank.refresh(replace(r, demo=True)), self.tune.ve)

    def test_synthetic_loop_on_copilot_simulator_only(self):
        try:
            import serial  # noqa: F401
        except ImportError:
            self.skipTest("pyserial required for the in-memory Co-Pilot mock")
        from copilot.speeduino_protocol import SimulatedSpeeduinoECU, SpeeduinoCRCClient

        sim = SimulatedSpeeduinoECU()
        sim.page2_ram[:256] = bytes(self.tune.ve)
        sim.page2_ram[256:272] = bytes(x // 100 for x in self.tune.rpm)
        sim.page2_ram[272:288] = bytes(x // 2 for x in self.tune.load)
        original = bytes(sim.page2_ram)
        before = bytes(sim.page2_eeprom)
        client = SpeeduinoCRCClient(port="sim://m52", sim_ecu=sim)
        client.open()
        self.addCleanup(client.close)
        self.assertIs(client.sim_ecu, sim)
        self.assertEqual(client.read_ve_page()[0][5][5], 74)
        s = Session(self.tune)
        bank = VirtualVE(self.tune)
        for i in range(360):
            stable = i % 120 < 65
            error = (76.96 / sim.page2_ram[85] - 1) if stable else 0
            s.observe(sample(self.tune, i * 0.08, 2000 if stable else 2700, 40, error))
            if not i % 10:
                # Each generated sample is the most recent available in this simulator.
                proposed = bank.refresh(replace(s.fit(), at_tail=True))
                if proposed != self.tune.ve:
                    self.assertGreaterEqual(i, 240)
                    self.assertEqual([k for k in range(256) if proposed[k] != original[k]], [85])
                    client.write_ve_chunk(85, bytes([proposed[85]]))
                    self.assertEqual(client.read_ve_page()[0][5][5], 76)
                    self.assertLess(abs(76.96 / sim.page2_ram[85] - 1), abs(76.96 / original[85] - 1))
                    break
        self.assertEqual(sim.page2_ram[85], 76)
        client.write_ve_chunk(85, original[85:86])
        self.assertEqual(bytes(sim.page2_ram), original)
        self.assertEqual(bytes(sim.page2_eeprom), before)
        self.assertEqual(sim.burn_count, 0)
