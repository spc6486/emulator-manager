import os
import unittest
from unittest.mock import patch

from compositor_fullscreen import matches, wait_for_output


class Fullscreen(unittest.TestCase):
    def test_only_emulator_main_window(self):
        self.assertTrue(matches(8, "Basilisk II", 8, "Basilisk II", None, True))
        for pid, name, transient, normal in [
            (9, "Basilisk II", None, True), (8, "Preferences", None, True),
            (8, "Basilisk II", 23, True), (8, "Basilisk II", None, False)
        ]:
            self.assertFalse(matches(8, "Basilisk II", pid, name, transient, normal))

    @patch.dict(os.environ, WAYLAND_DISPLAY="wayland-0")
    @patch("subprocess.check_output", side_effect=["NOOP-1\n", "HDMI-A-1\n"])
    def test_waking(self, query):
        wait_for_output()
        self.assertEqual(query.call_count, 2)

    @patch.dict(os.environ, WAYLAND_DISPLAY="wayland-0")
    @patch("subprocess.check_output", side_effect=FileNotFoundError())
    def test_no_wlr_randr(self, query):
        wait_for_output()
        query.assert_called_once()
