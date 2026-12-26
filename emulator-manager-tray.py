#!/usr/bin/env python3
"""
Emulator Manager — tray app for launching SheepShaver and BasiliskII
with touch-fix shim on Raspberry Pi touchscreen devices.
"""

import os
import sys
import signal
import fcntl
import subprocess
import configparser
import re
import glob
import shlex

from session_discovery import Discovery
from launch_capabilities import detect

from audio_supervisor import sessions

from command_keymap import command_enabled, set_command_enabled

import gi
gi.require_version("Gtk", "3.0")
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
except (ValueError, ImportError):
    AppIndicator = None

from gi.repository import Gtk, GLib, Gdk

APP_ID = "emulator-manager"
INSTALL_DIR = "/opt/emulator-manager"
WRAPPER_PATH = os.path.join(INSTALL_DIR, "emu_wrapper.sh")
ICON_NAME = "emulator-manager"
CONFIG_DIR = os.path.expanduser("~/.config/emulator-manager")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.ini")
LOCK_PATH = os.path.join(CONFIG_DIR, "tray.lock")
UDEV_RULE_DEFAULT = "/etc/udev/rules.d/99-touchscreen-calibration.rules"
VERSION_FILE = os.path.join(INSTALL_DIR, "VERSION")

EMU_PREFS_PATHS = {
    "sheepshaver": os.path.expanduser("~/.config/SheepShaver/prefs"),
    "basilisk": os.path.expanduser("~/.config/BasiliskII/prefs"),
}

EMULATORS = [
    {"key": "sheepshaver", "name": "SheepShaver",
     "window": "SheepShaver",
     "search": ["~/SheepShaver/SheepShaver.bin",
                 "/usr/local/bin/SheepShaver",
                 "/opt/SheepShaver/SheepShaver.bin"]},
    {"key": "basilisk", "name": "BasiliskII",
     "window": "Basilisk II",
     "search": ["~/BasiliskII/BasiliskII.bin",
                 "/usr/local/bin/BasiliskII",
                 "/opt/BasiliskII/BasiliskII.bin"]},
]

SCREEN_RESOLUTIONS = [
    "640x480", "800x600", "832x624", "1024x768",
    "1152x870", "1280x1024", "1600x1200",
]


def get_version():
    try:
        return open(VERSION_FILE).read().strip()
    except FileNotFoundError:
        return "?"


# ── Read emulator prefs ────────────────────────────────────────────

def read_emu_screen(key):
    """Parse the emulator's own prefs file for screen setting.
    Returns (resolution, fullscreen) or (None, None) if not found."""
    path = EMU_PREFS_PATHS.get(key)
    if not path or not os.path.isfile(path):
        return None, None
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line.startswith("screen "):
                    parts = line.split()
                    if len(parts) >= 2:
                        segs = parts[1].split("/")
                        if len(segs) == 3:
                            mode = segs[0]
                            res = f"{segs[1]}x{segs[2]}"
                            return res, mode.lower() == "dga"
    except OSError:
        pass
    return None, None


# ── Singleton ───────────────────────────────────────────────────────

def acquire_lock():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    lock_fd = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"[{APP_ID}] Already running.", file=sys.stderr)
        sys.exit(0)
    return lock_fd


# ── Auto-discover emulators ────────────────────────────────────────

def discover_emulator(emu):
    """Search common paths for an emulator binary. Return path or ''."""
    for pattern in emu["search"]:
        expanded = os.path.expanduser(pattern)
        for path in glob.glob(expanded):
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return ""


# ── Configuration ───────────────────────────────────────────────────

class Config:
    def __init__(self):
        self.cp = configparser.ConfigParser()
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if os.path.exists(CONFIG_PATH):
            self.cp.read(CONFIG_PATH)
        self._ensure_sections()
        self._auto_discover()
        self.save()

    def _ensure_sections(self):
        for section in ("emulators", "behavior", "ui", "audio"):
            if not self.cp.has_section(section):
                self.cp.add_section(section)
        # Drop settings from earlier versions that no longer do anything
        if self.cp.has_option("behavior", "click_delay_ms"):
            self.cp.remove_option("behavior", "click_delay_ms")
        for emu in EMULATORS:
            sect = f"launch.{emu['key']}"
            if not self.cp.has_section(sect):
                self.cp.add_section(sect)
                # Seed from emulator prefs if available
                res, fs = read_emu_screen(emu["key"])
                self.cp.set(sect, "nogui", "true")
                self.cp.set(sect, "screen_res", res or "1024x768")
                self.cp.set(sect, "fullscreen",
                            str(fs).lower() if fs is not None else "false")
        defaults = {
            ("audio", "auto_recover", "true"),
            ("audio", "diagnostics", "true"),
            ("audio", "interval", "5"),
            ("behavior", "touchdown_hold_ms", "20"),
            ("behavior", "long_press_time", "2.0"),
            ("behavior", "hold_tolerance", "30"),
            ("behavior", "focus_check_interval", "0.25"),
            ("ui", "show_tray", "true"),
        }
        for section, key, val in defaults:
            if not self.cp.has_option(section, key):
                self.cp.set(section, key, val)

    def _auto_discover(self):
        for emu in EMULATORS:
            key = f"{emu['key']}_path"
            current = self.cp.get("emulators", key, fallback="")
            if not current or not os.path.isfile(current):
                found = discover_emulator(emu)
                if found:
                    self.cp.set("emulators", key, found)
                    print(f"[{APP_ID}] Found {emu['name']}: {found}")
                elif not current:
                    self.cp.set("emulators", key, "")

    def load(self):
        self.cp.read(CONFIG_PATH)

    def save(self):
        with open(CONFIG_PATH, "w") as fh:
            self.cp.write(fh)

    def get(self, section, key, fallback=None):
        return self.cp.get(section, key, fallback=fallback)

    def getfloat(self, section, key, fallback=0.0):
        return self.cp.getfloat(section, key, fallback=fallback)

    def getint(self, section, key, fallback=0):
        return self.cp.getint(section, key, fallback=fallback)

    def getbool(self, section, key, fallback=True):
        return self.cp.getboolean(section, key, fallback=fallback)

    def set(self, section, key, value):
        if not self.cp.has_section(section):
            self.cp.add_section(section)
        self.cp.set(section, key, str(value))

    def emu_path(self, key):
        raw = self.get("emulators", f"{key}_path", fallback="")
        return os.path.expanduser(raw) if raw else ""

    def set_emu_path(self, key, path):
        self.set("emulators", f"{key}_path", path)

    @property
    def show_tray(self):
        return self.getbool("ui", "show_tray", fallback=True)

    def launch_section(self, key):
        return f"launch.{key}"

    def get_screen_string(self, key):
        sect = self.launch_section(key)
        res = self.get(sect, "screen_res", fallback="1024x768")
        fs = self.getbool(sect, "fullscreen", fallback=False)
        prefix = "dga" if fs else "win"
        return f"{prefix}/{res.replace('x', '/')}"


# ── Calibration helper ──────────────────────────────────────────────

def read_calibration_info():
    try:
        content = open(UDEV_RULE_DEFAULT).read()
        match = re.search(
            r'LIBINPUT_CALIBRATION_MATRIX[^"]*"([^"]+)"', content
        )
        if match:
            vals = match.group(1).split()
            short = [f"{float(v):.3f}" for v in vals[:6]]
            row1 = f"{short[0]}  {short[1]}  {short[2]}"
            row2 = f"{short[3]}  {short[4]}  {short[5]}"
            return row1, row2, True
    except (FileNotFoundError, ValueError, PermissionError):
        pass
    return "1.000  0.000  0.000", "0.000  1.000  0.000", False


# ── Build launch command ────────────────────────────────────────────

def launch_args(config, emu, wrapper, settings=False):
    key = emu["key"]
    binary = config.emu_path(key)
    parts = [wrapper, "--binary", binary, "--window-name", emu["window"]]
    sect = config.launch_section(key)
    support = detect(binary, emu["window"])
    if settings and not support.gui:
        return []
    if support.gui and not settings and config.getbool(sect, "nogui", fallback=True):
        parts.append("--nogui")
    screen = config.get_screen_string(key) if support.screen else ""
    if screen.startswith("dga/") and not support.fullscreen:
        screen = "win/" + screen[4:]
    if screen:
        parts.extend(["--screen", screen])
    if (support.compositor and screen.startswith("dga/")
            and config.getbool(sect, "compositor_fullscreen", fallback=False)):
        parts.append("--compositor-fullscreen")
    if settings:
        parts.extend(["--", "--nogui", "false"])
    return parts


def build_launch_cmd(config, emu):
    return shlex.join(launch_args(config, emu, "emu-wrapper"))


# ── Emulator process ────────────────────────────────────────────────

WINDOW_TO_KEY = {e["window"]: e["key"] for e in EMULATORS}


wrappers = Discovery("wrapper")


def match_wrapper(pid_dir):
    try:
        with open(os.path.join(pid_dir, "cmdline"), "rb") as fh:
            argv = [a.decode(errors="replace")
                    for a in fh.read().split(b"\0") if a]
    except OSError:
        return None
    if len(argv) < 2:
        return None
    if not any(a.endswith(("emu_wrapper.sh", "emu-wrapper"))
               for a in argv[:2]):
        return None
    try:
        name = argv[argv.index("--window-name") + 1]
    except (ValueError, IndexError):
        return None
    key = WINDOW_TO_KEY.get(name)
    if key:
        return key
    return None


def find_external_emulator(force=True):
    return wrappers.find(match_wrapper, force=force)


class EmulatorProcess:
    def __init__(self):
        self.proc = None
        self.running_key = None
        self.external_key = None

    @property
    def is_running(self):
        return self.proc is not None and self.proc.poll() is None

    def refresh_external(self, force=True):
        """Update external_key; returns True if it changed."""
        new = find_external_emulator(force)
        changed = new != self.external_key
        self.external_key = new
        return changed

    @property
    def active_key(self):
        """Key of whatever is running, ours or not."""
        if self.is_running:
            return self.running_key
        return self.external_key

    def launch(self, config, emu, settings=False):
        if self.is_running or self.external_key:
            return False
        key = emu["key"]
        cmd = launch_args(config, emu, WRAPPER_PATH, settings)
        if not cmd:
            return False
        try:
            self.proc = subprocess.Popen(cmd, start_new_session=False)
            self.running_key = key
            return True
        except Exception as exc:
            print(f"[{APP_ID}] Launch failed: {exc}", file=sys.stderr)
            return False

    def check(self):
        if self.proc is None:
            return False
        if self.proc.poll() is not None:
            self.proc = None
            self.running_key = None
            return False
        return True


# ── Settings window (Gtk.Window, matches display-calibrator) ────────

class SettingsWindow:
    def __init__(self, config, on_apply_cb):
        self.config = config
        self.on_apply_cb = on_apply_cb
        self.win = Gtk.Window(
            title="Emulator Manager", default_width=440
        )
        self.win.set_position(Gtk.WindowPosition.CENTER)
        self.win.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        outer.set_margin_start(8)
        outer.set_margin_end(8)
        outer.set_margin_top(6)
        outer.set_margin_bottom(6)
        self.win.add(outer)

        header = Gtk.Label()
        header.set_markup(
            f"<big><b>Emulator Manager</b></big>  "
            f"<small>v{get_version()}</small>"
        )
        header.set_xalign(0)
        outer.pack_start(header, False, False, 0)

        notebook = Gtk.Notebook()
        outer.pack_start(notebook, True, True, 4)

        # ═══ Tab 1: Emulators ═══
        emu_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        emu_page.set_margin_start(12)
        emu_page.set_margin_end(12)
        emu_page.set_margin_top(8)
        emu_page.set_margin_bottom(8)

        self.path_entries = {}
        self.nogui_checks = {}
        self.fullscreen_checks = {}
        self.compositor_checks = {}
        self.res_combos = {}
        self.command_checks = {}
        self.command_states = {}

        for emu in EMULATORS:
            frame = Gtk.Frame()
            frame.set_shadow_type(Gtk.ShadowType.NONE)
            fbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            fbox.set_margin_start(8)
            fbox.set_margin_end(8)
            fbox.set_margin_top(4)
            fbox.set_margin_bottom(4)

            lbl = Gtk.Label()
            lbl.set_markup(f"<b>{emu['name']}</b>")
            lbl.set_xalign(0)
            fbox.pack_start(lbl, False, False, 0)

            # Binary path row
            hbox = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=6
            )
            entry = Gtk.Entry()
            entry.set_text(config.emu_path(emu["key"]))
            entry.set_hexpand(True)
            self.path_entries[emu["key"]] = entry
            hbox.pack_start(entry, True, True, 0)

            browse_btn = Gtk.Button(label="Browse\u2026")
            browse_btn.connect("clicked", self._on_browse, entry)
            hbox.pack_start(browse_btn, False, False, 0)
            fbox.pack_start(hbox, False, False, 0)

            # Open folder + Copy launch command
            action_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=6
            )
            open_btn = Gtk.Button(label="Open folder")
            open_btn.set_tooltip_text(
                "Open the emulator's directory in the file manager"
            )
            open_btn.connect("clicked", self._on_open_folder, entry)
            action_box.pack_start(open_btn, False, False, 0)

            copy_btn = Gtk.Button(label="Copy launch command")
            copy_btn.set_tooltip_text(
                "Copy CLI command for kiosk-manager or scripts"
            )
            copy_btn.connect(
                "clicked", self._on_copy_command, emu
            )
            action_box.pack_start(copy_btn, False, False, 0)
            fbox.pack_start(action_box, False, False, 0)

            # Launch options — single compact row
            sect = config.launch_section(emu["key"])

            opt_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )

            nogui_chk = Gtk.CheckButton(label="No GUI")
            nogui_chk.set_active(
                config.getbool(sect, "nogui", fallback=True)
            )
            self.nogui_checks[emu["key"]] = nogui_chk
            opt_box.pack_start(nogui_chk, False, False, 0)

            fs_chk = Gtk.CheckButton(label="Fullscreen")
            fs_chk.set_active(
                config.getbool(sect, "fullscreen", fallback=False)
            )
            self.fullscreen_checks[emu["key"]] = fs_chk
            opt_box.pack_start(fs_chk, False, False, 0)

            res_combo = Gtk.ComboBoxText()
            current_res = config.get(
                sect, "screen_res", fallback="1024x768"
            )
            choices = list(SCREEN_RESOLUTIONS)
            if current_res not in choices:
                # Seeded from the emulator's prefs; keep it selectable
                choices.insert(0, current_res)
            for res in choices:
                res_combo.append_text(res)
            res_combo.set_active(choices.index(current_res))
            self.res_combos[emu["key"]] = res_combo
            opt_box.pack_end(res_combo, False, False, 0)

            res_lbl = Gtk.Label(label="Res:")
            opt_box.pack_end(res_lbl, False, False, 0)

            fbox.pack_start(opt_box, False, False, 0)
            managed = Gtk.CheckButton(label="Let the desktop manage fullscreen (VNC)")
            managed.set_active(config.getbool(sect, "compositor_fullscreen", fallback=False))
            managed.set_sensitive(fs_chk.get_active())
            fs_chk.connect("toggled", lambda toggle, box: box.set_sensitive(toggle.get_active()), managed)
            self.compositor_checks[emu["key"]] = managed
            fbox.pack_start(managed, False, False, 0)

            key = emu["key"]
            command_check = Gtk.CheckButton(label="Use Left Ctrl as Mac Command")
            command_check.set_tooltip_text(
                "Map Left Control to Mac Command for this emulator."
            )
            try:
                enabled = command_enabled(EMU_PREFS_PATHS[key], CONFIG_DIR)
            except OSError as error:
                command_check.set_sensitive(False)
                command_check.set_tooltip_text(str(error))
            else:
                command_check.set_active(enabled)
                self.command_checks[key] = command_check
                self.command_states[key] = enabled
            fbox.pack_start(command_check, False, False, 0)

            widgets = {
                "gui": (nogui_chk,),
                "screen": (res_combo, res_lbl),
                "fullscreen": (fs_chk,),
                "compositor": (managed,),
                "keymap": (command_check,),
            }
            entry.connect("changed", self._refresh_options, emu, widgets, copy_btn)
            self._refresh_options(entry, emu, widgets, copy_btn)
            frame.add(fbox)
            emu_page.pack_start(frame, False, False, 0)

        notebook.append_page(emu_page, Gtk.Label(label="Emulators"))

        # ═══ Tab 2: Touch ═══
        touch_page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=4
        )
        touch_page.set_margin_start(12)
        touch_page.set_margin_end(12)
        touch_page.set_margin_top(8)
        touch_page.set_margin_bottom(8)

        self.touchdown_hold = self._setting_row(
            touch_page,
            "Touch-down hold",
            "Gap between moving the pointer and pressing\n"
            "the button, so the tap lands where you touched",
            config.getint("behavior", "touchdown_hold_ms", fallback=20),
            0, 100, 5, 0, "ms",
        )
        self.long_press = self._setting_row(
            touch_page,
            "Hold to double-click",
            "How long to hold your finger in one\n"
            "spot to open a file or folder",
            config.getfloat("behavior", "long_press_time", fallback=2.0),
            0.5, 5.0, 0.1, 1, "sec",
        )
        self.hold_tol = self._setting_row(
            touch_page,
            "Finger wobble allowance",
            "How much your finger can drift while\n"
            "holding and still count as a double-click",
            config.getint("behavior", "hold_tolerance", fallback=30),
            5, 100, 5, 0, "px",
        )
        self.focus_int = self._setting_row(
            touch_page,
            "Responsiveness",
            "How quickly the shim reacts when you\n"
            "switch to or from the emulator window",
            config.getfloat(
                "behavior", "focus_check_interval", fallback=0.25
            ),
            0.05, 1.0, 0.05, 2, "sec",
        )

        # Calibration status
        touch_page.pack_start(Gtk.Separator(), False, False, 4)

        cal_label = Gtk.Label()
        cal_label.set_markup(
            '<span size="small" weight="bold" foreground="gray">'
            "CALIBRATION</span>"
        )
        cal_label.set_xalign(0)
        touch_page.pack_start(cal_label, False, False, 4)

        row1, row2, found = read_calibration_info()

        cal_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        matrix_label = Gtk.Label()
        matrix_label.set_markup(
            f'<span font_family="monospace" size="small">'
            f"{row1}\n{row2}</span>"
        )
        matrix_label.set_xalign(0)
        matrix_label.set_selectable(True)
        cal_box.pack_start(matrix_label, True, True, 0)

        status = Gtk.Label()
        if found:
            status.set_markup(
                '<span foreground="#639922" size="small">'
                "\u25cf Linked</span>"
            )
        else:
            status.set_markup(
                '<span foreground="#BA7517" size="small">'
                "\u25cf Not found</span>"
            )
        cal_box.pack_end(status, False, False, 0)
        touch_page.pack_start(cal_box, False, False, 0)

        hint = Gtk.Label()
        if found:
            hint.set_markup(
                '<span size="x-small" foreground="gray">'
                "Managed by Display Calibrator.</span>"
            )
        else:
            hint.set_markup(
                '<span size="x-small" foreground="gray">'
                "No calibration rule found. Install Display\n"
                "Calibrator or create a udev rule manually.</span>"
            )
        hint.set_xalign(0)
        hint.set_line_wrap(True)
        touch_page.pack_start(hint, False, False, 0)

        notebook.append_page(touch_page, Gtk.Label(label="Touch"))

        # ═══ Tab 3: Audio ═══
        audio_page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=4
        )
        audio_page.set_margin_start(12)
        audio_page.set_margin_end(12)
        audio_page.set_margin_top(8)
        audio_page.set_margin_bottom(8)

        self.audio_status = Gtk.Label(xalign=0)
        self.audio_status.set_line_wrap(True)
        self.audio_status.set_max_width_chars(48)
        audio_page.pack_start(self.audio_status, False, False, 4)
        self.recover = Gtk.Button(label="Recover Audio")
        self.recover.set_tooltip_text(
            "Restart the keepalive and route this emulator to the default output")
        self.recover.connect("clicked", self._recover_audio)
        audio_page.pack_start(self.recover, False, False, 4)
        self.auto_audio = Gtk.CheckButton(label="Automatically recover the audio connection")
        self.auto_audio.set_active(config.getbool("audio", "auto_recover"))
        self.audio_history = Gtk.CheckButton(label="Keep the last 40 audio events this session")
        self.audio_history.set_active(config.getbool("audio", "diagnostics"))
        for check in (self.auto_audio, self.audio_history):
            audio_page.pack_start(check, False, False, 0)
        self.audio_interval = self._setting_row(
            audio_page, "Check interval", "Audio status and recovery checks",
            config.getint("audio", "interval", 5), 2, 30, 1, 0, "sec")
        self._refresh_audio()

        notebook.append_page(audio_page, Gtk.Label(label="Audio"))

        # ── Bottom bar (matches display-calibrator) ──
        bottom = Gtk.Box(spacing=8)
        bottom.set_margin_top(4)

        self.tray_check = Gtk.CheckButton(label="Tray icon")
        self.tray_check.set_active(config.show_tray)
        self.tray_check.set_tooltip_text("Show system tray icon on login")
        bottom.pack_start(self.tray_check, False, False, 0)

        self._status_label = Gtk.Label(label="")
        self._status_label.get_style_context().add_class("dim-label")
        bottom.pack_start(self._status_label, False, False, 4)

        btn_apply = Gtk.Button(label="Apply")
        btn_apply.get_style_context().add_class("suggested-action")
        btn_apply.connect("clicked", self._on_apply)
        bottom.pack_end(btn_apply, False, False, 0)

        btn_close = Gtk.Button(label="Close")
        btn_close.connect("clicked", lambda _: self.win.destroy())
        bottom.pack_end(btn_close, False, False, 0)

        outer.pack_end(bottom, False, False, 0)

        self.win.show_all()

    def _refresh_audio(self):
        active = list(sessions())
        self.recover.set_sensitive(len(active) == 1)
        if len(active) == 1:
            folder, state = active[0]
            self.audio_status.set_text(
                f"Keepalive   {state['keepalive']}   ·   Starts   {state['starts']}\n"
                f"Emulator   {state['stream']}\nOutput   {state['output']}")
            self.audio_status.set_tooltip_text(str(folder / "status.json"))
        else:
            self.audio_status.set_text("Multiple sessions" if active else "No active audio monitor")
            self.audio_status.set_tooltip_text(None)
        self._later(1500, self._refresh_audio)

    def _recover_audio(self, _):
        active = list(sessions())
        if len(active) == 1:
            try:
                (active[0][0] / "recover").touch()
                self._show_status("Audio recovery requested")
                return
            except OSError:
                pass
        self._show_status("Audio monitor unavailable")

    def _setting_row(self, parent, title, hint, value,
                     lo, hi, step, digits, unit):
        vbox = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        vbox.set_margin_top(4)
        vbox.set_margin_bottom(4)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t = Gtk.Label(label=title)
        t.set_xalign(0)
        left.pack_start(t, False, False, 0)
        h = Gtk.Label()
        h.set_markup(
            f'<span size="small" foreground="gray">{hint}</span>'
        )
        h.set_xalign(0)
        left.pack_start(h, False, False, 0)
        vbox.pack_start(left, True, True, 0)

        adj = Gtk.Adjustment(
            value=value, lower=lo, upper=hi,
            step_increment=step, page_increment=step * 10,
        )
        spin = Gtk.SpinButton(adjustment=adj, digits=digits)
        spin.set_width_chars(5)
        vbox.pack_end(spin, False, False, 0)

        unit_lbl = Gtk.Label()
        unit_lbl.set_markup(
            f'<span size="small" foreground="gray">{unit}</span>'
        )
        unit_lbl.set_width_chars(3)
        vbox.pack_end(unit_lbl, False, False, 0)

        parent.pack_start(vbox, False, False, 0)
        parent.pack_start(Gtk.Separator(), False, False, 0)
        return spin

    def _later(self, delay_ms, fn):
        """One-shot timeout that is cancelled if the window closes first.
        Without this, a callback can fire on a destroyed widget."""
        if not hasattr(self, "_pending"):
            self._pending = set()
            self.win.connect("destroy", self._cancel_pending)

        def wrapped():
            self._pending.discard(tag_holder[0])
            fn()
            return False

        tag_holder = [None]
        tag_holder[0] = GLib.timeout_add(delay_ms, wrapped)
        self._pending.add(tag_holder[0])

    def _cancel_pending(self, *_):
        for tag in list(getattr(self, "_pending", ())):
            GLib.source_remove(tag)
        self._pending = set()

    def _show_status(self, text, timeout_ms=2000):
        self._status_label.set_text(text)
        self._later(timeout_ms, lambda: self._status_label.set_text(""))

    @staticmethod
    def _refresh_options(entry, emu, widgets, copy_btn):
        path = os.path.expanduser(entry.get_text())
        support = detect(path, emu["window"])
        for feature, controls in widgets.items():
            for control in controls:
                visible = getattr(support, feature)
                control.set_no_show_all(not visible)
                control.set_visible(visible)
        copy_btn.set_sensitive(os.path.isfile(path) and os.access(path, os.X_OK))

    def _on_browse(self, button, entry):
        dialog = Gtk.FileChooserDialog(
            title="Select emulator binary",
            parent=self.win,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            "Cancel", Gtk.ResponseType.CANCEL,
            "Open", Gtk.ResponseType.OK,
        )
        current = entry.get_text()
        if current and os.path.isdir(os.path.dirname(current)):
            dialog.set_current_folder(os.path.dirname(current))
        if dialog.run() == Gtk.ResponseType.OK:
            entry.set_text(dialog.get_filename())
        dialog.destroy()

    def _on_open_folder(self, button, entry):
        path = entry.get_text().strip()
        if path:
            folder = os.path.dirname(os.path.expanduser(path))
        else:
            folder = os.path.expanduser("~")
        if not os.path.isdir(folder):
            folder = os.path.expanduser("~")
        try:
            subprocess.Popen(
                ["xdg-open", folder],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception as e:
            print(f"[{APP_ID}] Open folder: {e}", file=sys.stderr)

    def _on_copy_command(self, button, emu):
        # Collect current values first
        self._collect_values()
        cmd = build_launch_cmd(self.config, emu)
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(cmd, -1)
        clipboard.store()
        orig = button.get_label()
        button.set_label("Copied!")
        self._later(1500, lambda: button.set_label(orig))

    def _collect_values(self):
        self.config.set("audio", "auto_recover", self.auto_audio.get_active())
        self.config.set("audio", "diagnostics", self.audio_history.get_active())
        self.config.set("audio", "interval", self.audio_interval.get_value_as_int())
        """Read all widget values into config without saving."""
        for emu in EMULATORS:
            key = emu["key"]
            self.config.set_emu_path(
                key, self.path_entries[key].get_text()
            )
            sect = self.config.launch_section(key)
            self.config.set(
                sect, "nogui",
                str(self.nogui_checks[key].get_active()).lower()
            )
            self.config.set(
                sect, "fullscreen",
                str(self.fullscreen_checks[key].get_active()).lower()
            )
            self.config.set(sect, "compositor_fullscreen",
                            str(self.compositor_checks[key].get_active()).lower())
            self.config.set(
                sect, "screen_res",
                self.res_combos[key].get_active_text() or "1024x768"
            )
        self.config.set(
            "behavior", "touchdown_hold_ms",
            int(self.touchdown_hold.get_value())
        )
        self.config.set(
            "behavior", "long_press_time",
            round(self.long_press.get_value(), 1)
        )
        self.config.set(
            "behavior", "hold_tolerance",
            int(self.hold_tol.get_value())
        )
        self.config.set(
            "behavior", "focus_check_interval",
            round(self.focus_int.get_value(), 2)
        )
        self.config.set(
            "ui", "show_tray", self.tray_check.get_active()
        )

    def _on_apply(self, _):
        changes = {
            key: check.get_active()
            for key, check in self.command_checks.items()
            if check.get_visible() and check.get_active() != self.command_states[key]
        }
        running = find_external_emulator() if changes else None
        if running in changes:
            self._show_status("Quit the emulator before changing its Command key.", 5000)
            return
        for key, enabled in changes.items():
            try:
                set_command_enabled(EMU_PREFS_PATHS[key], CONFIG_DIR, enabled)
            except (OSError, ValueError) as error:
                self._show_status(str(error), 8000)
                return
            self.command_states[key] = enabled
        self._collect_values()
        self.on_apply_cb()
        self._show_status("Saved")


# ── Tray application ───────────────────────────────────────────────

class EmulatorManagerApp:
    def __init__(self):
        self.config = Config()
        self.emu = EmulatorProcess()
        self.indicator = None
        self.menu = None
        self.menu_items = {}
        self._poll_tag = None
        self._settings_win = None

        self.emu.refresh_external()   # kiosk-manager may already have one up
        self._build_indicator()
        self._build_menu()
        self._start_poll()

    def _build_indicator(self):
        if AppIndicator is None:
            return
        self.indicator = AppIndicator.Indicator.new(
            APP_ID, ICON_NAME,
            AppIndicator.IndicatorCategory.APPLICATION_STATUS,
        )
        # Fallback theme path for hicolor cache miss
        self.indicator.set_icon_theme_path(INSTALL_DIR)
        if self.config.show_tray:
            self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        else:
            self.indicator.set_status(AppIndicator.IndicatorStatus.PASSIVE)

    def _build_menu(self):
        self.menu = Gtk.Menu()
        self.menu_items = {}
        self.editor_items = {}

        # Plain-label items only: the tray menu is exported over
        # StatusNotifier/dbusmenu, which carries label, icon, sensitivity
        # and toggle state — not arbitrary child widgets.  Status text
        # goes into the label itself so every panel renders it.
        for emu in EMULATORS:
            item = Gtk.MenuItem(label=emu["name"])
            item.connect("activate", self._on_launch, emu)
            self.menu.append(item)
            self.menu_items[emu["key"]] = item

        for emu in EMULATORS:
            item = Gtk.MenuItem()
            item.connect("activate", self._on_launch, emu, True)
            self.menu.append(item)
            self.editor_items[emu["key"]] = item

        self.menu.append(Gtk.SeparatorMenuItem())

        self.status_item = Gtk.MenuItem(label="Shim: Idle")
        self.status_item.set_sensitive(False)
        self.menu.append(self.status_item)

        self.menu.append(Gtk.SeparatorMenuItem())

        settings_item = Gtk.MenuItem(label="Settings\u2026")
        settings_item.connect("activate", self._on_settings)
        self.menu.append(settings_item)

        self.menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="Quit")
        quit_item.connect("activate", self._on_quit)
        self.menu.append(quit_item)

        self.menu.show_all()
        if self.indicator:
            self.indicator.set_menu(self.menu)
        self._update_menu_state()

    def _update_menu_state(self):
        active = self.emu.active_key
        for emu in EMULATORS:
            item = self.menu_items[emu["key"]]
            path = self.config.emu_path(emu["key"])
            path_exists = bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)
            support = detect(path, emu["window"])
            editor = self.editor_items[emu["key"]]
            label = "Settings (Performance)" if support.performance else "Settings"
            editor.set_label(f"{emu['name']} {label}…")
            editor.set_visible(support.gui)
            editor.set_sensitive(not active)
            item.set_visible(path_exists or active == emu["key"])

            if active == emu["key"]:
                item.set_label(f"{emu['name']} \u2014 Running")
                item.set_sensitive(False)
            elif active:
                item.set_label(emu["name"])
                item.set_sensitive(False)
            elif not path_exists:
                item.set_label(f"{emu['name']} (not found)")
                item.set_sensitive(False)
            else:
                item.set_label(emu["name"])
                item.set_sensitive(True)

        if active:
            name = next(
                (e["name"] for e in EMULATORS if e["key"] == active), "?"
            )
            self.status_item.set_label(f"Shim: Active ({name})")
        else:
            self.status_item.set_label("Shim: Idle")

    def _start_poll(self):
        if self._poll_tag:
            GLib.source_remove(self._poll_tag)
        self._poll_tag = GLib.timeout_add_seconds(2, self._poll_tick)

    def _poll_tick(self):
        changed = False
        if self.emu.running_key is not None and not self.emu.check():
            changed = True
        if self.emu.refresh_external(force=False):
            changed = True
        if changed:
            self._update_menu_state()
        return True

    def _on_launch(self, menu_item, emu, settings=False):
        path = self.config.emu_path(emu["key"])
        if not path or not os.path.isfile(path):
            dialog = Gtk.MessageDialog(
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.OK,
                text=f"{emu['name']} not found",
                secondary_text=(
                    f"Binary not found at:\n{path}\n\n"
                    "Use Settings to set the correct path."
                ),
            )
            dialog.run()
            dialog.destroy()
            return
        self.emu.refresh_external()
        if self.emu.active_key:
            self._update_menu_state()
            return
        if self.emu.launch(self.config, emu, settings):
            self._update_menu_state()
            GLib.timeout_add(500, lambda: (self._poll_tick(), False)[1])

    def _on_settings(self, _):
        if self._settings_win:
            self._settings_win.win.present()
            return
        sw = SettingsWindow(self.config, self._apply_settings)
        sw.win.connect("destroy", lambda _: self._on_settings_closed())
        self._settings_win = sw

    def _on_settings_closed(self):
        self._settings_win = None

    def _apply_settings(self):
        self.config.save()
        if self.indicator:
            status = (
                AppIndicator.IndicatorStatus.ACTIVE
                if self.config.show_tray
                else AppIndicator.IndicatorStatus.PASSIVE
            )
            self.indicator.set_status(status)
        self._update_menu_state()
        # The shim's process name is "python3"; match on its cmdline.
        subprocess.run(
            ["pkill", "-HUP", "-f", "touch_shim.py"],
            capture_output=True,
        )

    def _on_quit(self, menu_item):
        Gtk.main_quit()

    def run(self):
        Gtk.main()


# ── Entry point ─────────────────────────────────────────────────────

def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    lock_fd = acquire_lock()  # noqa: F841

    if "--show-tray" in sys.argv:
        cfg = Config()
        cfg.set("ui", "show_tray", True)
        cfg.save()

    app = EmulatorManagerApp()
    app.run()


if __name__ == "__main__":
    main()
