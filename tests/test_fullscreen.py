import os
import unittest
from unittest.mock import patch

from compositor_fullscreen import WakeFocus, matches, output_state, wait_for_output


class Fullscreen(unittest.TestCase):
    @patch("subprocess.check_output")
    def test_output_states(self, run):
        for text, state in [("NOOP-1 on\n", "standby"), ("HDMI-A-2 on\n", "hdmi"),
                            ("HDMI-A-1 off\n", None), ("DP-1 on\n", None),
                            ("HDMI-A-1 on\nHDMI-A-2 on\n", None), ("", None)]:
            run.return_value = text
            self.assertEqual(output_state(), state)
        run.side_effect = FileNotFoundError
        self.assertIsNone(output_state())

    def test_return_from_standby_only_once(self):
        state = WakeFocus()
        state.change("hdmi", 42, 0)
        state.change("standby", 42, 1)
        self.assertIsNone(state.check(42, 300))
        state.focus_changed(0, 300.4)
        state.change("hdmi", None, 301)
        self.assertIsNone(state.check(0, 301.1))
        self.assertEqual(state.check(0, 301.5), 42)
        self.assertIsNone(state.check(0, 301.6))

    def test_leave_other_windows_and_ambiguous_transitions_alone(self):
        for start, during, after, delay in [
            (None, 0, 0, .4), (42, 9, 0, .4), (42, 42, 9, .4),
            (42, 42, 42, .4), (42, 42, 0, 3)
        ]:
            state = WakeFocus()
            state.change("hdmi", start, 0)
            state.change("standby", start, 1)
            state.focus_changed(during, 3)
            state.focus_changed(after, 4.6)
            state.change("hdmi", after, 5)
            self.assertIsNone(state.check(after, 5+delay))
            self.assertIsNone(state.check(0, 9))

    def test_stale_or_unobserved_focus_loss(self):
        for when in (None, 10):
            state = WakeFocus()
            state.change("hdmi", 42, 0)
            state.change("standby", 42, 1)
            if when:
                state.focus_changed(0, when)
            state.change("hdmi", 0, 300)
            self.assertIsNone(state.check(0, 300.5))

    def test_canceled_window(self):
        state = WakeFocus()
        state.change("hdmi", 42, 0)
        state.change("standby", 42, 1)
        state.cancel()
        state.change("hdmi", 0, 2)
        self.assertIsNone(state.check(0, 2.4))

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
