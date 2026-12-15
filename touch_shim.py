#!/usr/bin/env python3
"""
Unified touch shim for emulators running under Wayland compositors.

Grabs the touchscreen to prevent ghost-click artifacts in SheepShaver,
BasiliskII, and similar SDL-based emulators. Reads the calibration matrix
from display-calibrator's udev rule — no separate calibration needed.

Usage:
    touch_shim.py --window-name SheepShaver
    touch_shim.py --window-name BasiliskII
"""

import sys
import os
import re
import time
import signal
import subprocess
import select
import configparser
import argparse
import glob
from evdev import InputDevice, ecodes

# ── Defaults (overridden by ~/.config/emulator-manager/config.ini) ────────

DEFAULT_DEVICE = ""
DEFAULT_UDEV_RULE = "/etc/udev/rules.d/99-touchscreen-calibration.rules"
DEFAULT_SCREEN_W = 1024          # used only if auto-detect fails
DEFAULT_SCREEN_H = 768
DEFAULT_ROTATION = "auto"        # auto | 0 | 90 | 180 | 270
DEFAULT_TOUCHDOWN_HOLD_MS = 20
DEFAULT_LONG_PRESS_TIME = 2.0
DEFAULT_HOLD_TOLERANCE = 30
DEFAULT_FOCUS_INTERVAL = 0.25
IDLE_BRIDGE_PIDFILE_NAME = "emulator-manager-idle.pid"

# Identity matrix (no transformation)
IDENTITY_MATRIX = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0]


# ── Configuration ───────────────────────────────────────────────────

class Config:
    """Read-only snapshot of configuration values."""

    def __init__(self):
        self.device_path = DEFAULT_DEVICE
        self.udev_rule_path = DEFAULT_UDEV_RULE
        self.screen_w = DEFAULT_SCREEN_W
        self.screen_h = DEFAULT_SCREEN_H
        self.rotation = 0
        self.touchdown_hold_ms = DEFAULT_TOUCHDOWN_HOLD_MS
        self.long_press_time = DEFAULT_LONG_PRESS_TIME
        self.hold_tolerance = DEFAULT_HOLD_TOLERANCE
        self.focus_interval = DEFAULT_FOCUS_INTERVAL
        self.matrix = list(IDENTITY_MATRIX)

    def load(self, path=None):
        """Load from INI file.  Missing file or keys use defaults."""
        if path is None:
            path = os.path.expanduser("~/.config/emulator-manager/config.ini")
        cp = configparser.ConfigParser()
        cp.read(path)  # silently ignores missing file

        dev = "device"
        if cp.has_section(dev):
            self.device_path = cp.get(dev, "path", fallback=self.device_path)
            self.udev_rule_path = cp.get(
                dev, "calibration_rule", fallback=self.udev_rule_path
            )

        # Screen geometry: what XTEST coordinates are measured in.
        # "auto" asks the X server; explicit integers override.
        scr = "screen"
        w_raw = cp.get(scr, "width", fallback="auto") if cp.has_section(scr) else "auto"
        h_raw = cp.get(scr, "height", fallback="auto") if cp.has_section(scr) else "auto"
        rot_raw = (
            cp.get(scr, "rotation", fallback=DEFAULT_ROTATION)
            if cp.has_section(scr) else DEFAULT_ROTATION
        )
        self.screen_w, self.screen_h = resolve_screen_geometry(w_raw, h_raw)
        self.rotation = resolve_rotation(rot_raw)

        beh = "behavior"
        if cp.has_section(beh):
            self.touchdown_hold_ms = cp.getint(
                beh, "touchdown_hold_ms", fallback=self.touchdown_hold_ms
            )
            self.long_press_time = cp.getfloat(
                beh, "long_press_time", fallback=self.long_press_time
            )
            self.hold_tolerance = cp.getint(
                beh, "hold_tolerance", fallback=self.hold_tolerance
            )
            self.focus_interval = cp.getfloat(
                beh, "focus_check_interval", fallback=self.focus_interval
            )

        # Read calibration matrix from display-calibrator's udev rule
        self.matrix = read_calibration_matrix(self.udev_rule_path)
        return self


# ── Screen geometry / rotation detection ────────────────────────────

def resolve_screen_geometry(w_raw, h_raw):
    """Return (width, height) in X screen pixels.

    Explicit integers in config win.  Otherwise ask the X server, which
    is authoritative because XTEST coordinates are in its space.
    """
    try:
        if str(w_raw).strip().lower() != "auto" and str(h_raw).strip().lower() != "auto":
            return int(w_raw), int(h_raw)
    except ValueError:
        pass
    try:
        out = subprocess.run(
            ["xdotool", "getdisplaygeometry"],
            capture_output=True, text=True, timeout=3,
        )
        parts = out.stdout.split()
        if out.returncode == 0 and len(parts) == 2:
            w, h = int(parts[0]), int(parts[1])
            print(f"[shim] Screen geometry from X server: {w}x{h}", flush=True)
            return w, h
    except (subprocess.SubprocessError, ValueError, OSError):
        pass
    print(
        f"[shim] Screen geometry auto-detect failed, using "
        f"{DEFAULT_SCREEN_W}x{DEFAULT_SCREEN_H}",
        flush=True,
    )
    return DEFAULT_SCREEN_W, DEFAULT_SCREEN_H


def resolve_rotation(raw):
    """Return the display rotation in degrees: 0, 90, 180 or 270.

    The calibration matrix maps raw touch into the compositor's touch
    space; XTEST wants post-rotation screen space.  On a rotated output
    those differ by the output transform, so we must apply it here.
    "auto" reads it from wlr-randr (wlroots compositors) or xrandr.
    """
    raw = str(raw).strip().lower()
    if raw != "auto":
        try:
            val = int(raw) % 360
            if val in (0, 90, 180, 270):
                return val
        except ValueError:
            pass
        print(f"[shim] Invalid rotation '{raw}', using 0", flush=True)
        return 0

    # wlroots: "Transform: 180" under an enabled output block
    try:
        out = subprocess.run(
            ["wlr-randr"], capture_output=True, text=True, timeout=3,
        )
        if out.returncode == 0:
            m = re.search(r"^\s*Transform:\s*(\S+)", out.stdout, re.MULTILINE)
            if m:
                token = m.group(1).lower()
                table = {
                    "normal": 0, "0": 0, "90": 90, "180": 180, "270": 270,
                    "flipped": 0, "flipped-90": 90,
                    "flipped-180": 180, "flipped-270": 270,
                }
                if token in table:
                    print(
                        f"[shim] Rotation from wlr-randr: {table[token]}",
                        flush=True,
                    )
                    return table[token]
    except (subprocess.SubprocessError, OSError):
        pass

    # X11 sessions: "HDMI-1 connected primary 1024x768+0+0 inverted (..."
    try:
        out = subprocess.run(
            ["xrandr", "--query"], capture_output=True, text=True, timeout=3,
        )
        if out.returncode == 0:
            m = re.search(
                r"^\S+ connected .*?\d+x\d+\+\d+\+\d+ (normal|left|right|inverted)",
                out.stdout, re.MULTILINE,
            )
            if m:
                table = {"normal": 0, "left": 90, "inverted": 180, "right": 270}
                print(
                    f"[shim] Rotation from xrandr: {table[m.group(1)]}",
                    flush=True,
                )
                return table[m.group(1)]
    except (subprocess.SubprocessError, OSError):
        pass

    print(
        "[shim] Rotation auto-detect failed, using 0 — set "
        "[screen] rotation in config.ini if touch is mirrored",
        flush=True,
    )
    return 0


# ── Calibration matrix ──────────────────────────────────────────────

def read_calibration_matrix(rule_path):
    """Parse LIBINPUT_CALIBRATION_MATRIX from the udev rule file.

    Returns six floats [a, b, c, d, e, f] or the identity matrix
    if the file is missing or unparseable.
    """
    try:
        with open(rule_path) as fh:
            content = fh.read()
        match = re.search(
            r'LIBINPUT_CALIBRATION_MATRIX[^"]*"([^"]+)"', content
        )
        if match:
            values = [float(v) for v in match.group(1).split()]
            if len(values) >= 6:
                print(
                    f"[shim] Calibration matrix: "
                    f"{' '.join(f'{v:.5f}' for v in values[:6])}",
                    flush=True,
                )
                return values[:6]
    except (FileNotFoundError, ValueError, PermissionError) as exc:
        print(f"[shim] Cannot read calibration rule: {exc}", flush=True)

    print("[shim] Using identity matrix (no calibration)", flush=True)
    return list(IDENTITY_MATRIX)


# ── Coordinate transform ───────────────────────────────────────────

def transform(raw_x, raw_y, abs_x_range, abs_y_range, matrix, scr_w, scr_h,
              rotation=0):
    """Map raw evdev coordinates to X screen pixels.

      1. Normalize raw value into 0‑1 using the device's ABS range
      2. Multiply by the 3×2 libinput calibration matrix
      3. Apply the output rotation (matrix output is in the compositor's
         touch space; XTEST is in post-rotation screen space)
      4. Clamp and scale to screen pixels

    Rotations 0 and 180 are verified on hardware.  90/270 follow the
    wl_output convention (counter-clockwise) but are untested here.
    """
    # Normalize
    x_span = abs_x_range[1] - abs_x_range[0]
    y_span = abs_y_range[1] - abs_y_range[0]
    norm_x = (raw_x - abs_x_range[0]) / x_span if x_span else 0.0
    norm_y = (raw_y - abs_y_range[0]) / y_span if y_span else 0.0

    # Matrix multiply  [a b c]   [norm_x]
    #                  [d e f] × [norm_y]
    #                             [  1  ]
    cal_x = matrix[0] * norm_x + matrix[1] * norm_y + matrix[2]
    cal_y = matrix[3] * norm_x + matrix[4] * norm_y + matrix[5]

    # Output rotation
    if rotation == 180:
        cal_x, cal_y = 1.0 - cal_x, 1.0 - cal_y
    elif rotation == 90:
        cal_x, cal_y = cal_y, 1.0 - cal_x
    elif rotation == 270:
        cal_x, cal_y = 1.0 - cal_y, cal_x

    # Clamp and scale
    cal_x = max(0.0, min(1.0, cal_x))
    cal_y = max(0.0, min(1.0, cal_y))

    return int(cal_x * scr_w), int(cal_y * scr_h)


# ── Focus detection ─────────────────────────────────────────────────

def is_window_focused(window_name):
    """Return True if the active X window title contains window_name."""
    try:
        result = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowname"],
            capture_output=True, text=True, timeout=1,
        )
        return window_name in result.stdout.strip()
    except (subprocess.TimeoutExpired, subprocess.SubprocessError):
        return False


# ── Mouse injection helpers ─────────────────────────────────────────

_DEVNULL = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}


class Pointer:
    """Use compositor coordinates when enabled, otherwise retain XTEST."""

    def __init__(self, cfg, managed):
        self.width, self.height = cfg.screen_w, cfg.screen_h
        self.child = None
        if managed and os.environ.get("WAYLAND_DISPLAY"):
            try:
                self.child = subprocess.Popen(
                    [os.path.join(os.path.dirname(os.path.realpath(__file__)), "wayland-pointer")],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                self._expect("ready")
                print("[shim] Wayland absolute pointer ready", flush=True)
            except OSError:
                self.close()
                print("[shim] Wayland pointer unavailable, using XTEST", flush=True)

    def _expect(self, message):
        stream = self.child.stdout
        if not select.select([stream], [], [], .5)[0] or stream.readline().strip() != message:
            raise OSError("Wayland pointer did not respond")

    def move(self, x, y):
        if self.child:
            try:
                print(x, y, self.width, self.height, file=self.child.stdin, flush=True)
                self._expect("ok")
                return
            except OSError:
                self.close()
                print("[shim] Pointer lost, falling back to XTEST", flush=True)
        subprocess.run(["xdotool", "mousemove", str(x), str(y)], **_DEVNULL)

    def close(self):
        if self.child:
            self.child.kill()
            self.child.wait()
            self.child.stdout.close()
            try:
                self.child.stdin.close()
            except OSError:
                pass
            self.child = None


def mouse_down():
    subprocess.run(["xdotool", "mousedown", "1"], **_DEVNULL)


def mouse_up():
    subprocess.run(["xdotool", "mouseup", "1"], **_DEVNULL)


def mouse_double_click():
    subprocess.run(
        ["xdotool", "click", "--repeat", "2", "--delay", "100", "1"],
        **_DEVNULL,
    )


# ── Main loop ───────────────────────────────────────────────────────

def run(cfg, window_name, mouse_move):
    """Main event loop: grab, transform, inject."""

    # Open the touchscreen device — try configured path, then auto-detect
    ts = None
    if cfg.device_path:
        try:
            ts = InputDevice(cfg.device_path)
        except Exception:
            print(
                f"[shim] Configured device not found: {cfg.device_path}",
                flush=True,
            )

    if ts is None:
        # Auto-detect: search by-id for SingWon or any CTP touch panel
        for pattern in ["/dev/input/by-id/*SingWon*event*",
                        "/dev/input/by-id/*CTP*event*"]:
            for path in sorted(glob.glob(pattern)):
                if "-kbd" in path:
                    continue
                try:
                    ts = InputDevice(path)
                    print(f"[shim] Auto-detected: {path}", flush=True)
                    break
                except Exception:
                    continue
            if ts:
                break

    if ts is None:
        # Last resort: scan all event devices for multitouch capability
        for path in sorted(glob.glob("/dev/input/event*")):
            try:
                dev = InputDevice(path)
                caps = dev.capabilities(absinfo=False)
                if ecodes.EV_ABS in caps:
                    if ecodes.ABS_MT_POSITION_X in caps[ecodes.EV_ABS]:
                        ts = dev
                        print(
                            f"[shim] Found touch device: {path} ({dev.name})",
                            flush=True,
                        )
                        break
            except Exception:
                continue

    if ts is None:
        print("[shim] No touchscreen found", file=sys.stderr)
        sys.exit(1)

    # ── Which axes to follow ──
    # If the device reports legacy ABS_X/ABS_Y, use only those: the kernel's
    # MT pointer emulation already synthesizes them (plus BTN_TOUCH) from the
    # oldest live contact, which is exactly the single-contact tracking we
    # want.  Only fall back to ABS_MT_* slot tracking when legacy axes are
    # absent.  This also stops a second finger from corrupting the position.
    dev_caps = ts.capabilities(absinfo=False).get(ecodes.EV_ABS, [])
    use_legacy = ecodes.ABS_X in dev_caps and ecodes.ABS_Y in dev_caps
    if use_legacy:
        code_x, code_y = ecodes.ABS_X, ecodes.ABS_Y
    else:
        code_x, code_y = ecodes.ABS_MT_POSITION_X, ecodes.ABS_MT_POSITION_Y
    try:
        abs_x = ts.absinfo(code_x)
        abs_y = ts.absinfo(code_y)
        abs_x_range = (abs_x.min, abs_x.max)
        abs_y_range = (abs_y.min, abs_y.max)
    except Exception:
        print("[shim] Cannot read ABS range, using 0-1023/0-767", flush=True)
        abs_x_range = (0, 1023)
        abs_y_range = (0, 767)
    print(
        "[shim] Axis source: "
        + ("ABS_X/ABS_Y (kernel pointer emulation)" if use_legacy
           else "ABS_MT_POSITION_* (slot tracking)"),
        flush=True,
    )

    print(
        f"[shim] Device: {ts.name}",
        f"\n[shim] ABS X: {abs_x_range[0]}..{abs_x_range[1]}",
        f"  ABS Y: {abs_y_range[0]}..{abs_y_range[1]}",
        f"\n[shim] Screen: {cfg.screen_w}x{cfg.screen_h}"
        f"  rotation {cfg.rotation}°",
        f"\n[shim] Touch-down hold: {cfg.touchdown_hold_ms} ms",
        f"\n[shim] Window: {window_name}",
        flush=True,
    )

    # ── SIGHUP handler: reload config + matrix ──
    def handle_sighup(signum, frame):
        nonlocal cfg
        print("[shim] SIGHUP — reloading config", flush=True)
        cfg = Config()
        cfg.load()

    signal.signal(signal.SIGHUP, handle_sighup)

    # ── State ──
    grabbed = False
    touch_down = False
    button_pressed = False
    cur_x = 0
    cur_y = 0
    screen_x = 0
    screen_y = 0
    touch_start_time = None
    touch_start_x = None
    touch_start_y = None
    max_movement = 0
    last_focus_check = 0.0
    # Frame assembly (evdev delivers a frame as N events + SYN_REPORT)
    frame_moved = False        # a coordinate changed in this frame
    pending_touch = None       # 1 / 0 / None: BTN_TOUCH seen this frame
    dropped = False            # SYN_DROPPED seen; resync at next SYN_REPORT
    # MT slot tracking (only when use_legacy is False)
    mt_slot = 0                # slot the next ABS_MT_* events refer to
    mt_tracked = None          # slot we are following, or None

    def do_grab():
        nonlocal grabbed
        if not grabbed:
            try:
                ts.grab()
                grabbed = True
                print("[shim] Grabbed touchscreen", flush=True)
            except OSError:
                pass

    def do_ungrab():
        nonlocal grabbed
        if grabbed:
            try:
                ts.ungrab()
                grabbed = False
                print("[shim] Released touchscreen", flush=True)
            except OSError:
                pass

    # ── Idle reset: signal idle-bridge to inject an event ──
    # idle-bridge.py holds a UInput device open. On SIGUSR1 it injects
    # a no-op event that brightness-control sees, resetting idle timer.
    #
    # SIGUSR1's default disposition is "terminate", so we never signal a
    # PID without first confirming it is actually idle-bridge — a stale
    # pidfile plus PID reuse would otherwise kill an unrelated process.
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    idle_pidfile = os.path.join(runtime_dir, IDLE_BRIDGE_PIDFILE_NAME)
    idle_state = {"pid": None, "warned": False}

    def _is_idle_bridge(pid):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                return b"idle-bridge" in fh.read()
        except OSError:
            return False

    def _lookup_idle_bridge():
        try:
            with open(idle_pidfile) as fh:
                pid = int(fh.read().strip())
        except (OSError, ValueError):
            return None
        return pid if _is_idle_bridge(pid) else None

    idle_state["pid"] = _lookup_idle_bridge()
    if idle_state["pid"]:
        print(
            f"[shim] Idle reset via idle-bridge (pid {idle_state['pid']})",
            flush=True,
        )
    else:
        idle_state["warned"] = True
        print("[shim] Warning: idle-bridge not running — "
              "backlight may dim during use", flush=True)

    def poke_idle():
        """Signal idle-bridge to inject an input event (self-healing)."""
        pid = idle_state["pid"]
        if pid is None or not _is_idle_bridge(pid):
            # idle-bridge may have been restarted; re-read its pidfile
            pid = _lookup_idle_bridge()
            idle_state["pid"] = pid
            if pid is None:
                if not idle_state["warned"]:
                    idle_state["warned"] = True
                    print("[shim] idle-bridge not available", flush=True)
                return
            idle_state["warned"] = False
        try:
            os.kill(pid, signal.SIGUSR1)
        except OSError:
            idle_state["pid"] = None

    print("[shim] Running — waiting for focus", flush=True)

    # ── SIGTERM handler: ungrab and exit cleanly ──
    def handle_sigterm(signum, frame):
        nonlocal button_pressed
        print("[shim] SIGTERM — releasing grab and exiting", flush=True)
        do_ungrab()
        if button_pressed:
            mouse_up()
            button_pressed = False
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_sigterm)

    try:
        while True:
            # ── Focus check ──
            now = time.monotonic()
            if now - last_focus_check >= cfg.focus_interval:
                last_focus_check = now
                focused = is_window_focused(window_name)
                if focused:
                    do_grab()
                elif not touch_down:
                    # Only ungrab if finger isn't currently down
                    do_ungrab()

            # ── Poll for events (non-blocking with timeout) ──
            r, _, _ = select.select([ts.fd], [], [], cfg.focus_interval)
            if not r:
                continue

            for ev in ts.read():
                # ═══ SYN: frame boundaries and overflow ═══
                if ev.type == ecodes.EV_SYN:
                    if ev.code == ecodes.SYN_DROPPED:
                        # Kernel buffer overflowed; what follows until the
                        # next SYN_REPORT is partial.  Resync there.
                        dropped = True
                        frame_moved = False
                        pending_touch = None
                        continue
                    if ev.code != ecodes.SYN_REPORT:
                        continue

                    if dropped:
                        dropped = False
                        try:
                            cur_x = ts.absinfo(code_x).value
                            cur_y = ts.absinfo(code_y).value
                            down_now = ecodes.BTN_TOUCH in ts.active_keys()
                        except Exception:
                            down_now = touch_down
                        print("[shim] SYN_DROPPED — resynced from device",
                              flush=True)
                        frame_moved = True
                        if down_now != touch_down:
                            pending_touch = 1 if down_now else 0

                    # ── Touch down: act on the frame's final position ──
                    if pending_touch == 1 and grabbed and not touch_down:
                        screen_x, screen_y = transform(
                            cur_x, cur_y, abs_x_range, abs_y_range,
                            cfg.matrix, cfg.screen_w, cfg.screen_h,
                            cfg.rotation,
                        )
                        # Move first, hold, then press: keeps the press in
                        # a later 60 Hz emulator drain than the move.
                        mouse_move(screen_x, screen_y)
                        time.sleep(cfg.touchdown_hold_ms / 1000.0)
                        mouse_down()
                        touch_down = True
                        button_pressed = True
                        touch_start_time = time.monotonic()
                        touch_start_x = screen_x
                        touch_start_y = screen_y
                        max_movement = 0
                        poke_idle()

                    # ── Touch up ──
                    elif pending_touch == 0 and touch_down:
                        if button_pressed:
                            mouse_up()
                            if touch_start_time is not None:
                                held = time.monotonic() - touch_start_time
                                if (
                                    held >= cfg.long_press_time
                                    and max_movement <= cfg.hold_tolerance
                                ):
                                    time.sleep(0.05)
                                    mouse_double_click()
                                    print(
                                        f"[shim] Long press "
                                        f"({held:.1f}s) → double-click",
                                        flush=True,
                                    )
                            button_pressed = False
                        touch_down = False
                        touch_start_time = None
                        touch_start_x = None
                        touch_start_y = None
                        max_movement = 0

                    # ── Motion: one whole position per frame ──
                    elif frame_moved and grabbed and touch_down and button_pressed:
                        sx, sy = transform(
                            cur_x, cur_y, abs_x_range, abs_y_range,
                            cfg.matrix, cfg.screen_w, cfg.screen_h,
                            cfg.rotation,
                        )
                        if (sx, sy) != (screen_x, screen_y):
                            mouse_move(sx, sy)
                            screen_x, screen_y = sx, sy
                            if touch_start_x is not None:
                                dx = abs(screen_x - touch_start_x)
                                dy = abs(screen_y - touch_start_y)
                                max_movement = max(max_movement, dx + dy)

                    frame_moved = False
                    pending_touch = None
                    continue

                if dropped:
                    continue   # ignore partial data until SYN_REPORT

                # ═══ ABS: accumulate; never emit here ═══
                if ev.type == ecodes.EV_ABS:
                    if use_legacy:
                        if ev.code == code_x:
                            if ev.value != cur_x:
                                cur_x = ev.value
                                frame_moved = True
                        elif ev.code == code_y:
                            if ev.value != cur_y:
                                cur_y = ev.value
                                frame_moved = True
                        # ABS_MT_* ignored: the kernel already folded the
                        # oldest contact into ABS_X/ABS_Y for us.
                    else:
                        if ev.code == ecodes.ABS_MT_SLOT:
                            mt_slot = ev.value
                        elif ev.code == ecodes.ABS_MT_TRACKING_ID:
                            if ev.value >= 0 and mt_tracked is None:
                                mt_tracked = mt_slot      # first contact
                                pending_touch = 1
                            elif ev.value < 0 and mt_slot == mt_tracked:
                                mt_tracked = None
                                pending_touch = 0
                        elif mt_slot == mt_tracked:
                            if ev.code == code_x and ev.value != cur_x:
                                cur_x = ev.value
                                frame_moved = True
                            elif ev.code == code_y and ev.value != cur_y:
                                cur_y = ev.value
                                frame_moved = True

                # ═══ BTN_TOUCH: note it; act at SYN_REPORT ═══
                elif (
                    use_legacy
                    and ev.type == ecodes.EV_KEY
                    and ev.code == ecodes.BTN_TOUCH
                ):
                    pending_touch = 1 if ev.value else 0

    except KeyboardInterrupt:
        print("\n[shim] Interrupted", flush=True)
    finally:
        # Always release the device
        do_ungrab()
        # Release any held button
        if button_pressed:
            mouse_up()
        print("[shim] Exiting", flush=True)


# ── Entry point ─────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Touch shim for emulators under Wayland"
    )
    parser.add_argument(
        "--window-name", required=True,
        help="Emulator window title to match for focus-aware grab",
    )
    parser.add_argument(
        "--config",
        help="Path to config.ini (default: ~/.config/emulator-manager/config.ini)",
    )
    parser.add_argument("--compositor-fullscreen", action="store_true")
    args = parser.parse_args()

    cfg = Config()
    cfg.load(args.config)

    pointer = Pointer(cfg, args.compositor_fullscreen)
    try:
        run(cfg, args.window_name, pointer.move)
    finally:
        pointer.close()


if __name__ == "__main__":
    main()
