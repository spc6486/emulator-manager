import sys
import importlib.util
import json
import os
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("XDG_RUNTIME_DIR", "/tmp")
spec = importlib.util.spec_from_file_location(
    "monitor", Path(__file__).resolve().parents[1] / "emulator_monitor.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
with tempfile.TemporaryDirectory() as root:
    m.HOME = Path(root)
    for name in m.PROFILES:
        m.configure(name)
        assert m.LIVE.name == name + "-monitor.json"
        assert m.STATE.name == name + "-monitor"
        assert m.BIN.name == m.PROFILES[name][1].split("/")[-1]
        dummy = m.Session.__new__(m.Session)
        dummy.build = "test"
        dummy.groups = {}
        dummy.profile = "generic"
        dummy.reason = "unrecognized build"
        sample_data = {}
        dummy.inspect(sample_data)
        assert "telemetry" in sample_data


def base(i):
    return {
        "manager": {"stream": "Connected", "keepalive": "Running"},
        "ticks": i,
        "main": i,
        "sdl": i,
        "callback": i,
        "sources": 1,
    }


def replay(change, expect):
    w = m.Watch()
    for i in range(0, 42, 2):
        s = base(i)
        s.update(change)
        reasons = w.check(s, i)
        if i < 16:
            assert not reasons
    assert reasons == expect, (change, reasons)


replay({}, [])
replay({"underruns": 1}, ["audio-underruns"])
replay({"callback": 123}, ["audio-callback-stopped"])
replay({"audio_open": 0}, ["audio-device-closed"])
replay({"gateway_age": 800}, [])
for k, r in [
    ("ticks", "guest-ticks-stopped"),
    ("main", "main-thread-stopped"),
    ("sdl", "SDL-stopped"),
    ("audio_irq", "audio-irq-pending"),
    ("pending", "serial-stuck"),
]:
    replay({k: 1}, [r])
replay({"audio_irq": 1, "sources": 0}, [])
replay({"manager": {"stream": "No stream"}}, ["audio-route"])


def sample(i, a, b, mix=False):
    return dict(base(i), levels=[[8000, a, 500], [8000, b, 500]], mix_changed=mix)


w = m.Watch()
assert not w.check(sample(0, 1000, 0), 0)
assert "possible-silent-output" in w.check(sample(16, 1000, 0), 16)
assert not w.check(sample(32, 1000, 1000), 32)
for t in [48, 64]:
    assert not w.check(sample(t, 0, 0), t)
assert w.check(sample(80, 0, 0), 80) == ["playback-went-quiet"]
assert not w.check(sample(96, 0, 0), 96)
w = m.Watch()
for i in range(0, 72, 12):
    assert not w.check(sample(i, 0, 0), i)
for i in [72, 84]:
    issues = w.check(sample(i, 0, 0, True), i)
assert "possible-silent-output" in issues
assert not w.check(sample(96, 1000, 900, True), 96)
for i in [108, 120]:
    assert not w.check(dict(base(i), levels=None, route={"muted": True}), i)
for i in [132, 144]:
    issues = w.check(dict(base(i), levels=[[0, 0, 0], [0, 0, 0]], route={}), i)
assert "possible-silent-output" in issues
w = m.Watch()
assert not w.check(dict(sample(0, 1000, 1000), sources=5, sample_count=4096), 0)
for i in range(12, 72, 12):
    assert not w.check(dict(sample(i, 0, 0), sources=1, sample_count=0), i)
assert not w.sounding_sources
# SheepShaver may have no readable stream info after quitting.
assert not w.check(dict(sample(72, 1000, 1000), sources=5), 72)
assert not w.check(sample(84, 0, 0), 84)
assert not w.sounding_sources
with tempfile.TemporaryDirectory() as d:
    m.STATE = Path(d)
    m.LIVE = m.STATE / "live.json"
    m.status = lambda pid: base(1)["manager"]
    m.threads = lambda p: {}
    t = m.Session.__new__(m.Session)
    t.p = m.STATE
    t.pid = "mock"
    t.build = "mock"
    t.start = m.time.monotonic() - 100
    t.last = {}
    t.history = []
    t.can_sample = False
    t.last_route = {}
    t.watch = m.Watch()
    t.probe = 0
    t.inspect = lambda s: s.update(ticks=42)
    t.alive = lambda: False
    t.tick(False)
    t.watch.since["guest-ticks-stopped"] = m.time.monotonic() - 30
    t.tick(False)
    t.tick(False)
    files = list(m.STATE.glob("incident-*"))
    assert len(files) == 1 and json.loads(files[0].read_text())["reason"] == [
        "guest-ticks-stopped"
    ]
    t.watch = m.Watch()
    t.probe = 0
    t.inspect = lambda s: s.update(sources=3, mix_changed=True)
    m.route = lambda pid: {}
    m.levels = lambda r: [[8000, 7700, 600], [8000, 0, 0]]
    t.tick(False)
    t.probe = 0
    t.tick(False)
    assert any(
        json.loads(f.read_text())["reason"] == ["possible-silent-output"]
        for f in m.STATE.glob("incident-*")
    )
print(
    "PASS: timers, normal idle, stream loss, silence, recovery, automatic capture and cooldown"
)
