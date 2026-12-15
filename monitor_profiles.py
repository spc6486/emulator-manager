"""Optional fixed-layout telemetry for validated Linux AArch64 executables."""

import json
import os
from pathlib import Path


def requirements(name):
    ram = "VMBaseDiff" if name == "sheepshaver" else "MEMBaseDiff"
    groups = {
        "ticks": [ram],
        "audio": ["AudioStatus", "audio_frames_per_block", "speaker_mute",
                  "main_mute", "main_volume", "speaker_volume"],
        "samples": [ram, "audio_data", "RAMSize"],
        "mixer": ["audio_mix_buf"],
        "callback": ["audio_wait_start", "audio_callback_waiting",
                     "audio_underrun_count", "audio_stopping"],
        "interrupts": ["InterruptFlags"],
        "serial": ["the_serd_port"],
        "timing": ["tick_wait_count"],
    }
    if name == "basiliskii":
        groups["device"] = ["audio_open"]
    else:
        groups["via"] = ["via_retries"]
    return groups


def select_profile(name, digest, home):
    """User overrides may narrow or disable a bundled profile."""
    if not digest:
        return "generic", (), "executable hash unavailable"
    user = home / ".config/emulator-manager/monitor-profiles" / name / (digest + ".json")
    bundled = Path(__file__).with_name("monitor_profiles.json")
    try:
        try:
            profile = json.loads(user.read_text())
            origin = "user"
        except FileNotFoundError:
            if not bundled.is_file():
                return "generic", (), "unrecognized build"
            profile = json.loads(bundled.read_text())[name].get(digest)
            if profile is None:
                return "generic", (), "unrecognized build"
            origin = "bundled"
        if not isinstance(profile, dict) or set(profile) != {"layout", "groups"}:
            raise ValueError
        groups = profile["groups"]
        if (profile["layout"] != "macemu-aarch64-v1" or not isinstance(groups, list)
                or not all(isinstance(k, str) and k in requirements(name) for k in groups)
                or len(groups) != len(set(groups))):
            raise ValueError
        return origin, groups, "" if groups else "internal checks disabled"
    except (OSError, KeyError, AttributeError, TypeError, ValueError, RecursionError):
        return "generic", (), "invalid or unreadable monitor profile"


def symbols(proc, run):
    exe = proc / "exe"
    with exe.open("rb") as f:
        header = f.read(20)
        st = os.fstat(f.fileno())
    if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\xb7\0":
        raise ValueError("unsupported executable ABI")
    kind = int.from_bytes(header[16:18], "little")
    if kind == 2:
        base = 0
    elif kind == 3:
        # Supported PIEs map the first PT_LOAD at virtual address zero.
        for line in (proc / "maps").read_text().splitlines():
            fields = line.split()
            if (len(fields) >= 5 and int(fields[2], 16) == 0
                    and int(fields[4]) == st.st_ino
                    and tuple(int(x, 16) for x in fields[3].split(":")) ==
                    (os.major(st.st_dev), os.minor(st.st_dev))):
                base = int(fields[0].split("-")[0], 16)
                break
        else:
            raise ValueError("executable mapping unavailable")
    else:
        raise ValueError("unsupported ELF type")
    found = {}
    for line in run(["nm", "-C", str(exe)]).splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[1] in {"b", "B", "d", "D"}:
            found[fields[2]] = base + int(fields[0], 16)
    return found


def detect(proc, name, digest, home, run):
    origin, groups, reason = select_profile(name, digest, home)
    if not groups:
        return origin, {}, {}, reason
    try:
        addresses = symbols(proc, run)
    except (OSError, ValueError) as exc:
        return origin, {}, {}, str(exc)
    required = requirements(name)
    enabled = {k: [addresses[x] for x in required[k]] for k in required if k in groups
               and all(x in addresses for x in required[k])}
    if "audio" not in enabled:
        enabled.pop("mixer", None)
        enabled.pop("samples", None)
    missing = sorted(set(groups) - set(enabled))
    return origin, addresses, enabled, ("missing symbols for " + ", ".join(missing) if missing else "")


def inspect_group(key, addresses, mem, sample, session):
    def get(addr, n=4, endian="little"):
        data = os.pread(mem.fileno(), n, addr)
        if len(data) != n:
            raise ValueError("short read")
        return int.from_bytes(data, endian)

    a = addresses[0]
    if key == "ticks":
        ram = get(a, 8)
        if ram:
            sample["ticks"] = get(ram + 0x16A, 4, "big")
    elif key == "audio":
        _, frames, speaker, main, volume, speaker_volume = addresses
        sample.update(sources=get(a + 16), rate=get(a) >> 16, bits=get(a + 4),
                      channels=get(a + 8), frames=get(frames),
                      muted=bool(get(speaker, 1) or get(main, 1)
                                 or not get(volume) or not get(speaker_volume)))
    elif key == "samples":
        ram, ad, size = get(a, 8), get(addresses[1]), get(addresses[2])
        if ram and ad and ad + 204 <= size and sample.get("sources"):
            info = get(ram + ad + 200, 4, "big")
            if info and info + 24 <= size:
                sample["sample_count"] = get(ram + info + 16, 4, "big")
    elif key == "mixer":
        ptr = get(a, 8)
        if ptr and sample.get("sources") and not sample["muted"] and sample["frames"] >= 256:
            block = os.pread(mem.fileno(), 256, ptr)
            if len(block) != 256:
                raise ValueError("short mixer read")
            sample["mix_changed"] = bool(session.mix and block != session.mix and len(set(block)) > 2)
            session.mix = block
        else:
            session.mix = None
    elif key == "callback":
        sample.update(callback=get(a), waiting=get(addresses[1], 1),
                      underruns=get(addresses[2]), stopping=get(addresses[3], 1))
    elif key == "interrupts":
        sample["irq"] = get(a)
        if session.name == "basiliskii":
            sample["audio_irq"] = bool(sample["irq"] & 16)
    elif key == "device":
        sample["audio_open"] = get(a, 1)
    elif key == "serial":
        port = get(a, 8)
        if port and get(port + 8, 1):
            sample["pending"] = get(port + 10, 1) + 2 * get(port + 16, 1)
    elif key == "timing":
        sample["tick_wait_count"] = get(a, 8)
    elif key == "via":
        sample["via_retries"] = get(a, 8)
