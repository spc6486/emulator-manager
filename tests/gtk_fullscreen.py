"""Exercise launch settings on a desktop using temporary preferences."""
import importlib.util
from pathlib import Path
import shlex
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
spec = importlib.util.spec_from_file_location("tray", root / "emulator-manager-tray.py")
tray = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tray)
with tempfile.TemporaryDirectory() as directory:
    tray.CONFIG_DIR = directory
    tray.CONFIG_PATH = str(Path(directory) / "config.ini")
    cfg = tray.Config()
    for emu in tray.EMULATORS:
        binary = Path(directory) / emu["key"]
        binary.write_bytes(b"\x7fELF\0" + emu["window"].encode() +
                           b"\0gtk_main\0nogui\0screen\0win/%d/%d\0dga/%d/%d\0SDL_CreateWindow\0")
        binary.chmod(0o700)
        cfg.set_emu_path(emu["key"], str(binary))
    win = tray.SettingsWindow(cfg, lambda: None)
    for emu in tray.EMULATORS:
        key = emu["key"]
        fs, managed = win.fullscreen_checks[key], win.compositor_checks[key]
        assert fs.get_visible() and managed.get_visible()
        path = cfg.emu_path(key)
        win.path_entries[key].set_text("/missing")
        win.win.show_all()
        assert not fs.get_visible() and not managed.get_visible()
        assert not win.nogui_checks[key].get_visible()
        win._collect_values()
        assert "--screen" not in tray.launch_args(cfg, emu, "emu-wrapper")
        assert not tray.launch_args(cfg, emu, "emu-wrapper", settings=True)
        win.path_entries[key].set_text(path)
        win._collect_values()
        assert fs.get_visible() and win.nogui_checks[key].get_visible()
        assert tray.launch_args(cfg, emu, "emu-wrapper", settings=True)[-3:] == ["--", "--nogui", "false"]
        assert not managed.get_active()
        for fullscreen, desktop in [(True, False), (False, True), (True, True)]:
            fs.set_active(fullscreen)
            managed.set_active(desktop)
            win._collect_values()
            args = tray.launch_args(cfg, emu, "emu-wrapper")
            assert args == shlex.split(tray.build_launch_cmd(cfg, emu))
            assert managed.get_sensitive() == fullscreen
            assert ("--compositor-fullscreen" in args) == (fullscreen and desktop)
            assert args[args.index("--screen")+1].startswith("dga/" if fullscreen else "win/")
    cfg.save()
    saved = tray.Config()
    for emu in tray.EMULATORS:
        assert "--compositor-fullscreen" in tray.launch_args(saved, emu, "emu-wrapper")
    win.win.destroy()
print("PASS fullscreen controls, persistence and copied commands")
