"""Conservative, read-only probes for Unix macemu launch options."""

from dataclasses import dataclass
from functools import lru_cache
import os
import stat


@dataclass(frozen=True)
class Support:
    gui: bool = False
    screen: bool = False
    fullscreen: bool = False
    compositor: bool = False
    keymap: bool = False
    performance: bool = False


def inspect_image(data, title):
    # Match release strings in stripped builds too. Never execute a path
    # selected in Browse, even with --help, since it could boot a guest.
    def has(value):
        return value.encode() + b"\0" in data

    if not data.startswith(b"\x7fELF") or not has(title):
        return Support()
    gui = has("nogui") and (has("gtk_main") or has("gtk_application_new"))
    screen = has("screen") and has("win/%d/%d")
    fullscreen = screen and has("dga/%d/%d")
    return Support(gui, screen, fullscreen,
                   fullscreen and has("SDL_CreateWindow"),
                   has("keycodes") and has("keycodefile"),
                   gui and has("bmjit") and has("Enable ARM64 JIT"))


@lru_cache(maxsize=16)
def _probe(path, title, identity):
    with open(path, "rb") as f:
        return inspect_image(f.read(64 * 1024 * 1024), title)


def detect(path, title):
    if not path:
        return Support()
    try:
        info = os.stat(path)
        if stat.S_ISREG(info.st_mode) and os.access(path, os.X_OK):
            return _probe(path, title, (info.st_dev, info.st_ino, info.st_size,
                                        info.st_mtime_ns, info.st_ctime_ns))
    except (OSError, ValueError):
        pass
    return Support()
