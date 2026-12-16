import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import emulator_monitor as m
import monitor_profiles as profiles


class Motion(unittest.TestCase):
    def test_hot_stall(self):
        for rate, sources, movement, expected in (
            (.94, 5, True, True), (.1, 5, True, False),
            (.95, 1, True, False), (.95, 5, False, False)
        ):
            watch = m.Watch()
            for i in range(10):
                s = dict(manager={}, ticks=i*300, callback=i*5000, sources=sources,
                         main_cpu_ns=int(i*5e9*rate), display_changed=movement and i < 3)
                flags = watch.check(s, i*5)
                self.assertEqual("possible-guest-stall" in flags, expected and i >= 7)
            s["display_changed"] = True
            self.assertNotIn("possible-guest-stall", watch.check(s, 50))
            del s["display_changed"]
            self.assertNotIn("possible-guest-stall", watch.check(s, 55))

    def test_shadow(self):
        session = SimpleNamespace()
        with tempfile.TemporaryFile() as f:
            f.write((64).to_bytes(8,"little")+(4096).to_bytes(4,"little"))
            f.truncate(4160)
            f.flush()
            def sample():
                d = {}
                profiles.inspect_group("display", [0,8], f, d, session)
                return d
            self.assertEqual(sample(), {})
            self.assertEqual(sample(), {"display_changed":False})
            os.pwrite(f.fileno(), b"x", 1700)
            self.assertEqual(sample(), {"display_changed":True})
            os.pwrite(f.fileno(), bytes(8), 0)
            self.assertEqual(sample(), {})

    def test_duke_stall(self):
        watch = m.Watch()
        with tempfile.TemporaryFile() as f:
            f.write((112).to_bytes(4, "little"))
            f.flush()
            for i in range(14):
                s = dict(manager={}, ticks=2314, waiting=1, sources=4,
                         callback=70571+i*2000, underruns=242+i*16)
                profiles.inspect_group("interrupts",[0],f,s,SimpleNamespace(name="sheepshaver"))
                issues = watch.check(s, 2*i)
            self.assertIn("audio-irq-pending", issues)
            self.assertIn("guest-ticks-stopped", issues)
            self.assertIn("audio-underruns", issues)
            self.assertNotIn("audio-callback-stopped", issues)

    def test_small_sprite_and_mode_change(self):
        with tempfile.TemporaryFile() as f:
            f.write((64).to_bytes(8,"little")+(65536).to_bytes(4,"little"))
            f.truncate(65600)
            f.flush()
            session = SimpleNamespace()
            def sample(count):
                s = {"sources":count}
                profiles.inspect_group("display",[0,8],f,s,session)
                return s.get("display_changed")
            self.assertIsNone(sample(1))
            self.assertIsNone(sample(2))
            self.assertFalse(sample(2))
            os.pwrite(f.fileno(), b"x", 65)
            self.assertTrue(sample(2))
            self.assertIsNone(sample(1))

    def test_disabled_interrupt_loop(self):
        watch = m.Watch()
        for i in range(7):
            sample = dict(manager={}, main_cpu_ns=i*1900000000, ticks=2098,
                          irq=112, irq_nest=1, guest_pc=0x50310ea0+(i%2)*4)
            issues = watch.check(sample, 2*i)
            self.assertEqual("guest-interrupt-stall" in issues, i >= 5)
        sample["irq_nest"] = 0
        sample["main_cpu_ns"] += 1900000000
        self.assertNotIn("guest-interrupt-stall", watch.check(sample, 14))
