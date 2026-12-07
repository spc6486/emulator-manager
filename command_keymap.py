"""Manage the emulator-only BookMac Command override."""

import json
import os
from pathlib import Path
import re
import stat
import tempfile


_METADATA = "# emulator-manager previous keyboard preferences: "
_PREFS = {"keycodes", "keycodefile"}
_SDL_DRIVERS = ("x11", "wayland")
_COMMAND = "224 55\n"


def _prefs(lines):
    values = {}
    for line in lines:
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2 and parts[0] in _PREFS:
            values[parts[0]] = parts[1]
    return values


def _read(path):
    return path.read_bytes().decode("utf-8", errors="surrogateescape")


def _atomic_write(path, text):
    path = path.resolve()
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            stream.write(text.encode("utf-8", errors="surrogateescape"))
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _overlay(path, config_dir):
    return Path(config_dir) / f"bookmac-{Path(path).parent.name.lower()}-keycodes"


def _managed_path(path, config_dir, values):
    if values.get("keycodes") != "true":
        return None
    overlay = _overlay(path, config_dir)
    configured = values.get("keycodefile")
    if configured == str(overlay):
        return overlay
    # Recognize the single-key map installed before the Settings option.
    legacy = Path(config_dir) / "bookmac-keycodes"
    if configured == str(legacy) and legacy.is_file():
        entries = [line.strip() for line in _read(legacy).splitlines()
                   if line.strip() and not line.startswith(("#", ";"))]
        if entries == ["sdl x11", "224 55", "sdl wayland", "224 55"]:
            return legacy
    return None


def command_enabled(prefs_path, config_dir):
    path = Path(prefs_path)
    if not path.exists():
        return False
    return _managed_path(path, config_dir, _prefs(_read(path).splitlines())) is not None


def _original_map(values, prefs_path):
    if values.get("keycodes") != "true":
        return ""
    emulator = prefs_path.parent.name
    search_dirs = (Path("/usr/local/share") / emulator, Path("/usr/share") / emulator)
    configured = values.get("keycodefile")
    if configured:
        custom = Path(configured)
        if not custom.is_absolute():
            raise ValueError("Set an absolute path for the existing custom keycode file first.")
        if not custom.is_file():
            raise ValueError(f"The existing custom keycode file is missing: {custom}")
        return _read(custom)
    for name in ("keycodes", "BasiliskII_keycodes"):
        for directory in search_dirs:
            candidate = directory / name
            if candidate.is_file():
                return _read(candidate)
    raise ValueError(f"Could not locate the active {emulator} keycode file.")


def _with_command_mapping(source):
    """Override only SDL scancode 224, retaining backend groups and aliases."""
    result = []
    drivers = set()
    in_section = False
    pending = False
    for line in source.splitlines(keepends=True):
        stripped = line.rstrip("\r\n")
        if stripped.startswith("sdl "):
            drivers.add(stripped[4:])
            in_section = pending = True
        elif in_section and stripped and not stripped.startswith(("#", ";")):
            if pending:
                result.append(_COMMAND)
                pending = False
            match = re.match(r"\s*([+-]?\d+)\s+[+-]?\d+", stripped)
            if match is None:
                in_section = False
            elif int(match[1]) & 255 == 224:
                continue
        result.append(line)
    if result and not result[-1].endswith("\n"):
        result.append("\n")
    if pending:
        result.append(_COMMAND)
    for driver in _SDL_DRIVERS:
        if not any(driver.startswith(alias) for alias in drivers):
            result.extend((f"sdl {driver}\n", _COMMAND))
    return "".join(result)


def set_command_enabled(prefs_path, config_dir, enabled):
    path = Path(prefs_path)
    lines = _read(path).splitlines(keepends=True) if path.exists() else []
    values = _prefs(lines)
    managed = _managed_path(path, config_dir, values)
    if enabled == bool(managed):
        return

    retained = []
    previous = []
    for line in lines:
        parts = line.strip().split(maxsplit=1)
        (previous if parts and parts[0] in _PREFS else retained).append(line)
    if retained and not retained[-1].endswith("\n"):
        retained.append("\n")

    if enabled:
        overlay = _overlay(path, config_dir)
        if overlay.exists() and not _read(overlay).startswith(_METADATA):
            raise ValueError(f"Cannot replace an unmanaged keycode file: {overlay}")
        source = _original_map(values, path)
        metadata = _METADATA + json.dumps(previous) + "\n"
        _atomic_write(overlay, metadata + _with_command_mapping(source))
        retained.extend(("keycodes true\n", f"keycodefile {overlay}\n"))
    elif managed.name == "bookmac-keycodes":
        retained.append("keycodes false\n")
    else:
        header = _read(managed).partition("\n")[0]
        if not header.startswith(_METADATA):
            raise ValueError(f"Cannot restore the previous keycode settings from {managed}")
        original = json.loads(header[len(_METADATA):])
        if not isinstance(original, list) or any(
            not isinstance(line, str)
            or len(line.splitlines()) != 1
            or len(line.split(maxsplit=1)) != 2
            or line.split(maxsplit=1)[0] not in _PREFS
            for line in original
        ):
            raise ValueError(f"Invalid previous keycode settings in {managed}")
        retained.extend(original)

    _atomic_write(path, "".join(retained))
