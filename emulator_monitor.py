"""Linux passive session observer. No emulator control or automatic recovery."""

import argparse
import array
import collections
import configparser
import datetime
import hashlib
import json
import os
import signal
import subprocess as sp
import time
import traceback
from pathlib import Path

from session_discovery import Discovery
import monitor_profiles

HOME = Path.home()
PROFILES = {
    "sheepshaver": (
        "sheepshaver_path",
        "SheepShaver/SheepShaver.bin",
    ),
    "basiliskii": (
        "basilisk_path",
        "BasiliskII/BasiliskII.bin",
    ),
}


def configure(name):
    global NAME, BIN, RUN, STATE, LIVE
    NAME = name
    key, default = PROFILES[name]
    config = configparser.ConfigParser(interpolation=None)
    config.read(HOME / ".config/emulator-manager/config.ini")
    binary = config.get("emulators", key, fallback="").strip()
    BIN = (Path(binary).expanduser() if binary else HOME / default).resolve()
    RUN = Path(os.environ["XDG_RUNTIME_DIR"])
    STATE = HOME / ".local/state" / f"{name}-monitor"
    LIVE = RUN / f"{name}-monitor.json"


GATEWAY = Path("/tmp/emu-serial-gateway.log")
manual = False


def request(*_):
    global manual
    manual = True


def stamp():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    tmp.replace(path)


def text(path, default=""):
    try:
        return path.read_text().strip()
    except OSError:
        return default


def run(cmd, timeout=3):
    try:
        return sp.check_output(
            cmd, stderr=sp.DEVNULL, timeout=timeout, text=True, errors="replace"
        )
    except (OSError, sp.SubprocessError) as e:
        return str(type(e).__name__)


def match_binary(p):
    try:
        if (p / "exe").readlink() == BIN:
            return p
    except OSError:
        pass


def status(pid):
    for f in RUN.glob("emu-audio.*/status.json"):
        try:
            s = json.loads(f.read_text())
            if str(s["emulator"]) == pid:
                s["age"] = round(time.monotonic() - s.pop("updated"), 1)
                s.pop("events", None)
                return s
        except (ValueError, OSError, KeyError):
            pass
    return {}


def threads(p, all_threads=False):
    result = {}
    for t in (p / "task").glob("*"):
        name = text(t / "comm")
        if (
            all_threads
            or t.name == p.name
            or name.startswith(("SDLAudio", "AudioWatchdog"))
        ):
            result[t.name] = [name, text(t / "wchan"), text(t / "schedstat").split()]
    return result


def route(pid):
    def listing(kind):
        return json.loads(run(["pactl", "-f", "json", "list", kind]))

    try:
        stream = next(
            (
                i
                for i in listing("sink-inputs")
                if str(i["properties"].get("application.process.id")) == pid
            ),
            None,
        )
        if not stream:
            return {"stream": "missing"}
        sink = next(i for i in listing("sinks") if i["index"] == stream["sink"])
        return {
            "stream": stream["index"],
            "corked": stream["corked"],
            "muted": stream["mute"] or sink["mute"],
            "sink": sink["name"],
            "state": sink["state"],
            "monitor": sink["monitor_source"],
            "stream_volume": stream["volume"],
            "output_volume": sink["volume"],
        }
    except (ValueError, KeyError, StopIteration, TypeError):
        return {"stream": "unavailable"}


def levels(r):
    # Only this emulator stream and its explicit playback monitor. Never a microphone.
    if (
        not isinstance(r.get("stream"), int)
        or not str(r.get("monitor")).endswith(".monitor")
        or r["muted"]
        or r["corked"]
    ):
        return None
    children = []
    try:
        for flag in [
            "--monitor-stream=" + str(r["stream"]),
            "--device=" + r["monitor"],
        ]:
            children.append(
                sp.Popen(
                    [
                        "timeout",
                        "1.3",
                        "parec",
                        flag,
                        "--raw",
                        "--format=s16le",
                        "--rate=8000",
                        "--channels=1",
                        "--latency-msec=100",
                    ],
                    stdout=sp.PIPE,
                    stderr=sp.DEVNULL,
                )
            )
        out = []
        for child in children:
            values = array.array("h", child.communicate(timeout=3)[0])
            out.append(
                [
                    len(values),
                    sum(abs(x) > 8 for x in values),
                    max(map(abs, values), default=0),
                ]
            )
        return out
    except (OSError, ValueError, sp.SubprocessError):
        return None
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait()


class Watch:
    def __init__(self):
        self.since = {}
        self.previous = {}
        self.misses = 0
        self.probe_time = 0
        self.sounding_sources = 0
        self.quiet = 0
        self.saw_sdl = False
        self.saw_manager = False
        self.motion = 0
        self.cpu_sample = None

    def check(self, s, now):
        issues = []

        def long(name, bad, seconds=20):
            if not bad:
                self.since.pop(name, None)
            elif now - self.since.setdefault(name, now) >= seconds:
                issues.append(name)

        def steady(key, active=True):
            v = s.get(key)
            prev = self.previous.get(key)
            self.previous[key] = v
            return active and v is not None and v == prev

        m = s["manager"]
        self.saw_manager |= bool(m)
        active = s.get("sources", 0) > 0 and not s.get("muted")
        # A hot guest can keep ticking and servicing audio after gameplay
        # stops. Require prior motion and continuous load, never just quiet.
        changed = s.get("display_changed")
        cpu = s.get("main_cpu_ns")
        busy = False
        if cpu is not None and self.cpu_sample:
            before, when = self.cpu_sample
            if 0 < now-when <= 12:
                busy = cpu-before >= 0.70 * (now-when) * 1e9
        self.cpu_sample = (cpu, now) if cpu is not None else None
        if changed is None or not busy or not active or s.get("sources", 0) < 2:
            self.motion = 0
        elif changed:
            self.motion = min(2, self.motion + 1)
        long("possible-guest-stall", self.motion >= 2 and changed is False, 20)
        stopped = steady("ticks")
        long("guest-ticks-stopped", stopped)
        long("guest-interrupt-stall", stopped and busy and
             0 < s.get("irq_nest", 0) < 0x80000000 and bool(s.get("irq")), 8)
        long("main-thread-stopped", steady("main"))
        self.saw_sdl |= "sdl" in s
        long("SDL-missing", self.saw_sdl and "sdl" not in s)
        long(
            "SDL-stopped", steady("sdl") or m.get("stream") == "Possible SDL stall", 16
        )
        long("audio-callback-stopped", steady("callback", active))
        long("audio-underruns", s.get("underruns", 0) > 0)
        long("audio-irq-pending", active and s.get("audio_irq"))
        long("audio-device-closed", s.get("audio_open") == 0 and self.saw_sdl)
        long("serial-stuck", bool(s.get("pending")))
        long(
            "audio-route",
            m.get("stream") in ["No stream", "Unknown"]
            or m.get("keepalive") in ["Stopped", "Unverified"]
            or (active and m.get("stream") == "Paused")
            or "suspended" in m.get("output", ""),
            20,
        )
        long(
            "supervisor-stale",
            self.saw_manager and (not m or m.get("age", 0) > max(20, m.get("interval", 5) * 3)),
            30,
        )
        # Gateway suppresses routine success logs after two minutes. Age is context only.
        # Finder keeps one idle source open after a game quits.
        ended = (
            s.get("sample_count", 0) == 0
            and s.get("sources", 0) < self.sounding_sources
        )
        if ("sources" in s and not active) or ended or now - self.probe_time > 45:
            self.misses = 0
        # Follow up after a sounding mix stops changing, even if SDL still runs.
        if not active or ended or now - self.probe_time > 60:
            self.sounding_sources = 0
            self.quiet = 0
        if "levels" in s:
            self.probe_time = now
            pair = s["levels"]
            if pair and min(v[0] for v in pair) > 4000:
                if pair[0][1] > 300 and active:
                    self.sounding_sources = s["sources"]
                    self.quiet = 0
                elif self.sounding_sources and pair[0][1] == 0:
                    self.quiet += 1
                    if self.quiet >= 3:
                        issues.append("playback-went-quiet")
                        self.sounding_sources = 0
                bad = (
                    ((active or "sources" not in s) and pair[0][1] > 300 and pair[1][1] == 0)
                    or (active and s.get("mix_changed") and pair[0][1] == 0)
                )
                self.misses = self.misses + 1 if bad else 0
            elif not active or s["route"].get("muted") or s["route"].get("corked"):
                self.sounding_sources = 0
                self.misses = 0
            else:
                # Too few samples can indicate that the stream itself stopped.
                self.misses += 1
        if self.misses >= 2:
            issues.append("possible-silent-output")
        return issues


class Session:
    def __init__(self, p):
        self.p = p
        self.pid = p.name
        self.start = time.monotonic()
        self.identity = text(p / "stat").split()[21]
        self.name = NAME
        try:
            digest = hashlib.sha256()
            with (p / "exe").open("rb") as binary:
                for chunk in iter(lambda: binary.read(262144), b""):
                    digest.update(chunk)
            self.build = digest.hexdigest()
        except OSError:
            self.build = None
        self.history = collections.deque(maxlen=90)
        self.watch = Watch()
        self.last = {}
        self.mix = None
        self.probe = 0
        self.profile, self.addr, self.groups, self.reason = monitor_profiles.detect(
            p, NAME, self.build, HOME, run
        )
        self.last_route = {}
        self.can_sample = False
        print(stamp(), "monitoring", self.pid, self.build, self.profile, sorted(self.groups), self.reason)

    def alive(self):
        try:
            return (self.p / "exe").readlink() == BIN and text(self.p / "stat").split()[
                21
            ] == self.identity
        except (OSError, IndexError):
            return False

    def inspect(self, s):
        s.update(build=self.build, profile=self.profile, internal=[])
        if self.reason:
            s["telemetry"] = self.reason
        if not self.groups:
            return
        failures = []
        with (self.p / "mem").open("rb", buffering=0) as mem:
            for group, addresses in self.groups.items():
                try:
                    monitor_profiles.inspect_group(group, addresses, mem, s, self)
                    s["internal"].append(group)
                except (OSError, ValueError, OverflowError):
                    failures.append(group)
        if failures:
            s["telemetry"] = "; ".join(filter(None, [
                self.reason, "read failed for " + ", ".join(failures)
            ]))

    def capture(self, why, now, stacks=False):
        data = {
            "time": stamp(),
            "pid": self.pid,
            "build": self.build,
            "reason": why,
            "history": list(self.history),
        }
        if self.alive():
            data["threads"] = threads(self.p, True)
            if stacks and any(
                line.split() == ["TracerPid:", "0"]
                for line in text(self.p / "status").splitlines()
            ):
                # Limit pauses to serious stalls or explicitly requested diagnostics.
                cmd = [
                    "gdb",
                    "-q",
                    "-nx",
                    "-batch",
                    "-iex",
                    "set auto-load off",
                    "-iex",
                    "set debuginfod enabled off",
                    "-p",
                    self.pid,
                    "-ex",
                    "set print frame-arguments none",
                    "-ex",
                    "thread apply all bt 18",
                ]
                # Respect partial profiles even during a manual capture.
                for group, expr in (("audio", "p AudioStatus"),
                                    ("samples", "p/x audio_data"),
                                    ("serial", "p/x *the_serd_port[0]")):
                    if self.history and group in self.history[-1].get("internal", []):
                        cmd.extend(["-ex", expr])
                cmd.extend(["-ex", "detach"])
                data["stacks"] = run(cmd, 9)[:70000]
            data["route"] = route(self.pid)
            data["pressure"] = {
                k: text(Path("/proc/pressure") / k) for k in ("cpu", "memory", "io")
            }
            data["pipewire"] = [
                line
                for line in run(["pw-top", "-b", "-n", "2"], 4).splitlines()
                if any(
                    k in line.lower()
                    for k in (NAME, "alsa_output", "quant", "dummy-driver")
                )
            ][-25:]
            data["temperature"] = text(Path("/sys/class/thermal/thermal_zone0/temp"))
            data["throttling"] = run(["vcgencmd", "get_throttled"]).strip()
        kind = "session" if why == ["session-ended"] else "incident"
        path = STATE / f"{kind}-{time.time_ns()}-{self.pid}.json"
        write(path, data)
        for old in sorted(STATE.glob(kind + "-*.json"))[
            : -(12 if kind == "incident" else 3)
        ]:
            old.unlink(missing_ok=True)
        print(stamp(), why, path)

    def tick(self, forced):
        now = time.monotonic()
        s = {
            "time": stamp(),
            "pid": self.pid,
            "manager": status(self.pid),
            "threads": threads(self.p),
        }
        for tid, (name, _, stat) in s["threads"].items():
            if len(stat) == 3:
                if tid == self.pid:
                    s["main"] = stat[2]
                    if stat[0].isdigit():
                        s["main_cpu_ns"] = int(stat[0])
                if name.startswith("SDLAudio"):
                    s["sdl"] = stat[2]
        try:
            s["gateway_age"] = int(time.time() - GATEWAY.stat().st_mtime)
        except OSError:
            pass
        try:
            self.inspect(s)
        except (OSError, KeyError, ValueError, OverflowError) as e:
            s["telemetry"] = str(e)
        # Without a mixer profile, sample only the matched playback route.
        # Quiet guest audio alone cannot establish that playback was expected.
        generic_audio = "sources" not in s or not {"samples", "mixer"}.intersection(s.get("internal", []))
        if forced or (
            (
                generic_audio
                or s.get("mix_changed")
                or (s.get("sample_count") and not s.get("muted"))
                or self.watch.sounding_sources
                or self.watch.misses
            )
            and now >= self.probe
        ):
            self.probe = now + 12
            s["route"] = route(self.pid)
            s["levels"] = levels(s["route"])
            self.last_route = s["route"]
        caps = list(s.get("internal", []))
        if s["threads"]:
            caps.append("threads")
        if s["manager"]:
            caps.append("supervisor")
        if isinstance(self.last_route.get("stream"), int):
            caps.append("audio_route")
        if "levels" in s:
            self.can_sample = bool(s["levels"])
        if self.can_sample:
            caps.append("audio_levels")
        s["capabilities"] = caps
        s["issues"] = self.watch.check(s, now)
        self.history.append(s)
        write(LIVE, s)
        alerts = [
            k
            for k in s["issues"]
            if now - self.start >= 35 and now - self.last.get(k, -1000) > 300
        ]
        if forced or alerts:
            for k in alerts:
                self.last[k] = now
            serious = {
                "guest-ticks-stopped",
                "guest-interrupt-stall",
                "main-thread-stopped",
                "SDL-stopped",
                "audio-irq-pending",
                "SDL-missing",
                "serial-stuck",
                "audio-callback-stopped",
                "audio-underruns",
            }
            self.capture(
                ["manual"] if forced else alerts,
                now,
                forced or bool(serious.intersection(alerts)),
            )


def main():
    global manual
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("emulator", choices=PROFILES)
    configure(parser.parse_args().emulator)
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    signal.signal(signal.SIGUSR1, request)
    discovery = Discovery("emulator")
    current = None
    write(LIVE, {"state": "waiting", "time": stamp()})
    while True:
        try:
            if current and not current.alive():
                ended, current = current, None
                ended.capture(["session-ended"], time.monotonic())
                write(LIVE, {"state": "waiting", "time": stamp()})
            if not current:
                p = discovery.find(match_binary, force=manual)
                if p:
                    current = Session(p)
            forced, manual = manual, False
            if current:
                current.tick(forced)
        except (OSError, ValueError, IndexError, KeyError, OverflowError):
            traceback.print_exc()
        time.sleep(2 if current else 5)


if __name__ == "__main__":
    main()
