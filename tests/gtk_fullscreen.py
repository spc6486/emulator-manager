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
    win = tray.SettingsWindow(cfg, lambda: None)
    for emu in tray.EMULATORS:
        key = emu["key"]
        fs, managed = win.fullscreen_checks[key], win.compositor_checks[key]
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
