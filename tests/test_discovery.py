import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from session_discovery import Discovery

with tempfile.TemporaryDirectory() as runtime, patch.dict(os.environ, XDG_RUNTIME_DIR=runtime):
    session = Path(runtime) / "emu-audio.test"
    session.mkdir()
    for role in ("emulator", "wrapper"):
        d = Discovery(role)
        hint = session / role
        pid = Path("/proc/123")
        other = Path("/proc/456")
        original = Path.glob
        scans = []

        def listing(path, pattern):
            if path == Path("/proc"):
                scans.append(pattern)
                return [other]
            return original(path, pattern)

        with patch.object(Path, "glob", listing):
            running = set()
            def match(path):
                return path if path in running else None

            assert d.find(match) is None
            for bad in ("../123", "456", "", "abc"):
                hint.write_text(bad)
                assert d.find(match) is None
            assert len(scans) == 1
            running.add(pid)
            hint.write_text("123\n")
            assert d.find(match) == pid
            hint.unlink()
            assert d.find(match) == pid
            running.clear()
            assert d.find(match) is None
            assert len(scans) == 2
            running.add(other)
            assert d.find(match) is None
            assert d.find(match, force=True) == other
            d.cached = None
            d.next_scan = 0
            assert d.find(match) == other
print("PASS: idle scans, invalid hints, launch, exit, forced and timed discovery")
