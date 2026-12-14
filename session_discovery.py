"""Fast wrapper hints with periodic discovery of legacy and direct launches."""

import os
import time
from pathlib import Path


class Discovery:
    def __init__(self, role):
        self.role = role
        self.cached = None
        self.next_scan = 0

    def find(self, match, force=False):
        # Hints are never authoritative. Validate even cached PIDs on every poll.
        if self.cached is not None:
            result = match(self.cached)
            if result:
                return result
            self.cached = None
            force = True
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        for hint in runtime.glob(f"emu-audio.*/{self.role}"):
            try:
                pid = hint.read_text().strip()
            except (OSError, UnicodeError):
                continue
            if pid.isascii() and pid.isdecimal():
                path = Path("/proc") / pid
                result = match(path)
                if result:
                    self.cached = path
                    return result

        now = time.monotonic()
        if force or now >= self.next_scan:
            self.next_scan = now + 30
            for path in Path("/proc").glob("[0-9]*"):
                result = match(path)
                if result:
                    self.cached = path
                    return result
