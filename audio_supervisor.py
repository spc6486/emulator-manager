"""Per-wrapper audio supervision. No emulator or audio-server restarts."""
import configparser
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from collections import deque
from threading import Event

RUNTIME = Path(os.getenv("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
CONFIG = Path.home() / ".config/emulator-manager/config.ini"


def settings():
    config = configparser.ConfigParser(interpolation=None)
    config.read(CONFIG)
    return (config.getboolean("audio", "auto_recover", fallback=True),
            config.getboolean("audio", "diagnostics", fallback=True),
            max(2, min(30, config.getint("audio", "interval", fallback=5))))


def sessions():
    for folder in RUNTIME.glob("emu-audio.*"):
        try:
            state = json.loads((folder / "status.json").read_text())
            age = time.monotonic() - state["updated"]
            if 0 <= age < state["interval"] + 15 and Path("/proc", str(state["supervisor"])).exists():
                yield folder, state
        except (OSError, ValueError, KeyError):
            continue


def pactl(*args):
    return subprocess.check_output(
        ["pactl", *args], text=True, timeout=2, stderr=subprocess.DEVNULL
    ).strip()


def audio_progress(pid):
    """Look for a sleeping SDL callback, even when the guest still runs."""
    for task in (Path("/proc") / pid / "task").glob("*"):
        try:
            if (task / "comm").read_text().startswith("SDLAudio"):
                return (task.name, (task / "schedstat").read_text().split()[2])
        except (OSError, IndexError):
            continue
    return None


class Supervisor:
    def __init__(self, folder):
        self.folder = folder
        self.child = None
        self.starts = 0
        self.retry_at = 0
        self.backoff = 2
        self.events = deque(maxlen=40)
        self.previous = None
        self.progress = None
        self.last_change = time.monotonic()
        self.route = None
        self.route_missing = False
        self.server_lost = False
        self.bad_since = None
        self.auto, self.diagnostics, self.interval = True, True, 5

    def stop_child(self):
        if self.child and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        self.child = None

    def start(self):
        self.stop_child()
        self.retry_at = time.monotonic() + self.backoff
        self.backoff = min(60, self.backoff * 2)
        self.starts += 1
        with open("/dev/zero", "rb") as silence:
            self.child = subprocess.Popen(
                ["pacat", "--playback", "--format=s16le", "--rate=44100",
                 "--channels=2", "--volume=0", "--client-name=Emulator Manager"],
                stdin=silence, stderr=subprocess.DEVNULL)
        self.bad_since = None

    def route_streams(self, sinks, guest, keep, manual):
        output = sinks.get(guest["sink"]) if guest else None
        available = {s["name"]: s for s in sinks.values()}
        if manual:
            self.route = pactl("get-default-sink")
        elif self.route is None:
            target = sinks.get(keep["sink"]) if keep else None
            self.route = (output or target or {}).get("name")

        if self.route and self.route not in available:
            self.route_missing = True
            return
        if manual or (self.auto and (self.route_missing or self.server_lost)):
            # Restore only this session's streams after device or server loss.
            for item in (guest, keep):
                if item and self.route and item["sink"] != available[self.route]["index"]:
                    pactl("move-sink-input", str(item["index"]), self.route)
            self.route_missing = False
        elif output and not self.route_missing:
            # Follow intentional output changes made by the user.
            self.route = output["name"]
            if self.auto and keep and keep["sink"] != output["index"]:
                pactl("move-sink-input", str(keep["index"]), self.route)
        self.server_lost = False

    def inspect(self, pid, manual):
        sinks = {s["index"]: s for s in json.loads(pactl("-f", "json", "list", "sinks"))}
        inputs = json.loads(pactl("-f", "json", "list", "sink-inputs"))

        def stream(process):
            return next((s for s in inputs if process and
                         str(s["properties"].get("application.process.id")) == process), None)

        alive = self.child and self.child.poll() is None
        keep = stream(str(self.child.pid)) if alive else None
        guest = stream(pid)
        output = sinks.get(guest["sink"]) if guest else None
        target = sinks.get(keep["sink"]) if keep else None
        self.route_streams(sinks, guest, keep, manual)

        now = time.monotonic()
        healthy = target and target["state"] == "RUNNING" and not keep["corked"]
        if healthy:
            self.backoff = 2
            self.bad_since = None
        elif alive:
            self.bad_since = self.bad_since or now
            if self.auto and now - self.bad_since >= 15 and now >= self.retry_at:
                self.start()
        keep_status = "Stopped"
        if self.child and self.child.poll() is None:
            keep_status = "Running" if healthy else "Connecting"
        stream_status = "No stream"
        if guest:
            stream_status = "Paused" if guest["corked"] else "Connected"
            if guest["mute"]:
                stream_status = "Muted"
        progress = audio_progress(pid) if pid and stream_status == "Connected" else None
        if not progress or progress != self.progress:
            self.last_change = now
        elif now - self.last_change >= 15:
            stream_status = "Possible SDL stall"
        self.progress = progress
        sink = output or target
        status = "No output"
        if sink:
            status = sink["description"] + " · " + sink["state"].lower()
            if sink["mute"]:
                status += " · muted"
        if self.route_missing:
            status += " · previous output missing"
        return keep_status, stream_status, status

    def tick(self):
        try:
            self.auto, self.diagnostics, self.interval = settings()
        except (ValueError, configparser.Error, OSError):
            pass  # Keep the last valid settings while the tray writes config.ini.
        request = self.folder / "recover"
        manual = request.exists()
        if manual:
            request.unlink(missing_ok=True)
        pid_file = self.folder / "emulator"
        pid = pid_file.read_text().strip() if pid_file.exists() else ""
        try:
            stopped = not self.child or self.child.poll() is not None
            if manual or not self.starts or (self.auto and stopped and time.monotonic() >= self.retry_at):
                self.start()
            status = self.inspect(pid, manual)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            self.server_lost = True
            status = ("Unverified", "Unknown", "Audio unavailable · " + type(exc).__name__)
        summary = (*status, self.starts)
        if not self.diagnostics:
            self.events.clear()
        elif not self.events or summary != self.previous or manual:
            self.events.append([time.strftime("%Y-%m-%d %H:%M:%S"), *summary])
        self.previous = summary
        state = dict(supervisor=os.getpid(), updated=time.monotonic(), interval=self.interval, emulator=pid,
                     keepalive=status[0], stream=status[1], output=status[2],
                     starts=self.starts, events=list(self.events))
        tmp = self.folder / "status.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.folder / "status.json")


def main():
    supervisor = Supervisor(Path(sys.argv[1]))
    done = Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    parent = os.getppid()
    try:
        while parent != 1 and os.getppid() == parent and not done.is_set():
            supervisor.tick()
            for _ in range(supervisor.interval):
                if done.wait(1) or os.getppid() != parent or (supervisor.folder / "recover").exists():
                    break
    finally:
        supervisor.stop_child()


if __name__ == "__main__":
    main()
