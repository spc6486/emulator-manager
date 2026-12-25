import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import emulator_monitor as monitor
import monitor_profiles as profiles


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.name = "sheepshaver"
        self.digest = "2277f2114d3ee0129c0d10efa57252239b860a8cbc5442b8286ed245782054f6"
        self.path = (self.home / ".config/emulator-manager/monitor-profiles" /
                     self.name / (self.digest + ".json"))
        self.path.parent.mkdir(parents=True)

    def write(self, groups):
        self.path.write_text(json.dumps(dict(layout="macemu-aarch64-v1", groups=groups)))

    def select(self):
        return profiles.select_profile(self.name, self.digest, self.home)

    def test_atomic_timer_build(self):
        digest = "80840c7511956e9dcc239e781f0335d60deffb46f5d5cd352a71613b05ae3ced"
        syms = {key: 256 for names in profiles.requirements(self.name).values() for key in names}
        with patch.object(profiles, "symbols", return_value=syms):
            origin, _, groups, reason = profiles.detect(None, self.name, digest, self.home, None)
        self.assertEqual(origin, "bundled")
        self.assertEqual(set(groups), set(profiles.requirements(self.name)))
        self.assertFalse(reason)
        with tempfile.TemporaryFile() as f:
            f.write((2**32+3).to_bytes(8, "little"))
            f.flush()
            sample = {}
            profiles.inspect_group("timer_retries", [0], f, sample, None)
            self.assertEqual(sample["timer_irq_retries"], 2**32+3)

    def test_bookmac_combined_profiles(self):
        for name, digest in (
            ("sheepshaver", "34fd3d53c1ecb6eec304bdaa1d2c6425f84e867c017df52e1326971618d240b8"),
            ("basiliskii", "a2f3c6c7d7ddbfe334220a2ceaddd34a83ee54f61d518e18eb605c9febbf60d7"),
        ):
            required = profiles.requirements(name)
            syms = {symbol: 256 for names in required.values() for symbol in names}
            with self.subTest(name=name), patch.object(profiles, "symbols", return_value=syms):
                origin, _, groups, reason = profiles.detect(None, name, digest, self.home, None)
                self.assertEqual(origin, "bundled")
                self.assertEqual(set(groups), set(required))
                self.assertFalse(reason)

    def test_synchronized_framebuffer_build(self):
        digest = "ae178f927394ab61cd96c49af0e1ce5d9d099adcc9810001a3ba6b2cc105aa4b"
        required = profiles.requirements(self.name)
        syms = {key: 256 for names in required.values() for key in names}
        with patch.object(profiles, "symbols", return_value=syms):
            origin, _, groups, reason = profiles.detect(None, self.name, digest, self.home, None)
            self.assertEqual(origin, "bundled")
            self.assertEqual(set(groups), set(required))
            self.assertFalse(reason)
            # A profile next to a similar executable cannot enable register reads.
            other = "0" + digest[1:]
            self.path.with_name(other + ".json").write_text(json.dumps(
                dict(layout="macemu-aarch64-v1", groups=["ppc_state", "display"])))
            origin, _, groups, reason = profiles.detect(None, self.name, other, self.home, None)
            self.assertEqual(origin, "user")
            self.assertEqual(set(groups), {"display"})
            self.assertIn("ppc_state", reason)

    def test_native_return_build(self):
        groups = profiles.select_profile(self.name, "93d5e819b5dad6abcb3d89fc6eac796a7afdbcc51a63d8f9d86561ca9f28a82e", self.home)[1]
        self.assertIn("native_returns", groups)
        self.assertIn("ppc_state", groups)
        self.assertNotIn("native_returns", self.select()[1])

    def test_bundled_and_disabled(self):
        self.assertIn("via", self.select()[1])
        self.assertIn("timing", profiles.select_profile(
            "basiliskii", "9578a0090fd6a928aa00c614772b1f72929f3a9bcc6ed635ed6eaadfe568d6e6",
            self.home)[1])
        self.assertNotIn("callback", profiles.select_profile(
            "basiliskii", "574a551d90f984646860fb11402a4217797c38609f8de55a7e356a2c86ecad6f",
            self.home)[1])
        self.write([])
        self.assertEqual(self.select()[:2], ("user", []))

    def test_no_implicit_trust(self):
        with patch.object(profiles, "symbols") as lookup:
            for name, digest in [("basiliskii", self.digest), (self.name, "0"*64),
                                 (self.name, None)]:
                self.assertFalse(profiles.detect(None, name, digest, self.home, None)[2])
            lookup.assert_not_called()
        self.write(["ticks", "invalid"])
        self.assertFalse(self.select()[1])
        self.path.write_text("{")
        self.assertFalse(self.select()[1])
        self.path.write_text('{"layout":"macemu-aarch64-v1","groups":["ticks"],"address":1}')
        self.assertFalse(self.select()[1])

    def test_partial_symbols_and_missing_tools(self):
        self.write(["ticks", "serial", "mixer"])
        with patch.object(profiles, "symbols", return_value={"the_serd_port": 512}):
            origin, _, groups, reason = profiles.detect(
                None, self.name, self.digest, self.home, None)
        self.assertEqual(origin, "user")
        self.assertEqual(groups, {"serial": [512]})
        self.assertIn("ticks", reason)
        with patch.object(profiles, "symbols", side_effect=PermissionError("denied")):
            self.assertFalse(profiles.detect(None, self.name, self.digest, self.home, None)[2])

    def test_real_elf_layout_checks(self):
        exe = self.home / "exe"
        exe.write_bytes(b"not an ELF file")
        with self.assertRaises(ValueError):
            profiles.symbols(self.home, None)
        for kind in [2, 3]:
            exe.write_bytes(b"\x7fELF\x02\x01" + bytes(10) + bytes([kind, 0, 183, 0]))
            st = exe.stat()
            dev = f"{os.major(st.st_dev):x}:{os.minor(st.st_dev):x}"
            (self.home / "maps").write_text(f"1000-2000 r--p 0 {dev} {st.st_ino} exe")
            result = profiles.symbols(self.home, lambda cmd: "0100 B AudioStatus\n0200 T code")
            self.assertEqual(result, {"AudioStatus": 256 if kind == 2 else 4352})

    def test_unreadable_group_preserves_other_checks(self):
        session = monitor.Session.__new__(monitor.Session)
        session.name, session.p = self.name, self.home
        session.profile, session.reason, session.build = "user", "", self.digest
        session.groups = {"serial": [900], "timing": [0]}
        (self.home / "mem").write_bytes((23).to_bytes(8, "little"))
        sample = {}
        session.inspect(sample)
        self.assertEqual(sample["tick_wait_count"], 23)
        self.assertEqual(sample["internal"], ["timing"])
        self.assertIn("serial", sample["telemetry"])

    def test_capture_respects_partial_profiles(self):
        proc = self.home / "123"
        proc.mkdir()
        (proc / "status").write_text("TracerPid: 0")
        session = monitor.Session.__new__(monitor.Session)
        session.pid, session.p, session.build = "123", proc, self.digest
        session.alive = lambda: True
        for allowed in ([], ["audio"], ["serial"]):
            session.history = [{"internal": allowed}]
            with patch.object(monitor, "STATE", self.home, create=True), \
                    patch.object(monitor, "run", return_value="") as run:
                session.capture(["manual"], 10, stacks=True)
            command = run.call_args_list[0].args[0]
            self.assertIn("thread apply all bt 18", command)
            self.assertEqual("p AudioStatus" in command, "audio" in allowed)
            self.assertEqual("p/x *the_serd_port[0]" in command, "serial" in allowed)
            self.assertNotIn("p/x audio_data", command)

    def test_generic_direct_launch_and_audio(self):
        watch = monitor.Watch()
        for n in range(40):
            self.assertFalse(watch.check({"manager": {}, "main": n}, n))
        watch.check({"manager": {"stream": "Connected"}}, 41)
        watch.check({"manager": {}}, 42)
        self.assertIn("supervisor-stale", watch.check({"manager": {}}, 74))
        watch = monitor.Watch()
        sample = {"manager": {}, "levels": [[8000, 0, 0], [8000, 0, 0]]}
        for n in range(5):
            self.assertFalse(watch.check(sample, n*12))
        sample["levels"][0][1] = 7000
        watch.check(sample, 60)
        self.assertIn("possible-silent-output", watch.check(sample, 72))


if __name__ == "__main__":
    unittest.main()
