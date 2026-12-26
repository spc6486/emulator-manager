from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launch_capabilities import detect, inspect_image, Support


class LaunchOptions(unittest.TestCase):
    title = "Basilisk II"
    generic = b"\x7fELF\0Basilisk II\0gtk_main\0nogui\0screen\0win/%d/%d\0"
    full = generic + b"dga/%d/%d\0keycodes\0keycodefile\0SDL_CreateWindow\0bmjit\0Enable ARM64 JIT\0"

    def test_partial_and_full(self):
        self.assertEqual(inspect_image(self.generic, self.title), Support(gui=True, screen=True))
        self.assertEqual(inspect_image(self.full, self.title), Support(True, True, True, True, True, True))
        self.assertEqual(inspect_image(self.full, "SheepShaver"), Support())
        self.assertFalse(inspect_image(self.full.replace(b"gtk_main", b"no_editor"), self.title).performance)
        self.assertFalse(inspect_image(self.full.replace(b"keycodefile", b""), self.title).keymap)

    def test_replacement_and_non_executable(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "emulator"
            self.assertEqual(detect(exe, self.title), Support())
            exe.write_bytes(self.full)
            self.assertEqual(detect(exe, self.title), Support())
            exe.chmod(0o700)
            self.assertTrue(detect(exe, self.title).performance)
            exe.write_bytes(self.generic)
            self.assertFalse(detect(exe, self.title).performance)
            exe.write_text("#!/bin/sh\nexit 1\n")
            self.assertEqual(detect(exe, self.title), Support())
