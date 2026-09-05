#!/usr/bin/env python3
"""
idle-bridge — hold a virtual input device open for the session.

The touch shim grabs the touchscreen exclusively while an emulator is
focused, so evdev-based idle detectors (brightness-control) stop seeing
touches and dim the backlight mid-use.  On SIGUSR1 this process injects
a harmless REL_MISC event through its own uinput device, which those
detectors do see, resetting their idle timer.

Runs as a systemd --user service (see install.sh) so it exists before
any autostart app enumerates input devices.  No display required.

Signals:
    SIGUSR1  inject one idle-reset event
    SIGTERM  remove pidfile and exit
"""
import os
import signal
import sys
import time

DEVICE_NAME = "emulator-manager-idle"


def runtime_dir():
    d = os.environ.get("XDG_RUNTIME_DIR")
    if d and os.path.isdir(d):
        return d
    return f"/run/user/{os.getuid()}"


PIDFILE = os.path.join(runtime_dir(), "emulator-manager-idle.pid")


def log(msg):
    print(f"[idle-bridge] {msg}", file=sys.stderr, flush=True)


def main():
    # Block the signals we handle so sigwait() can pick them up
    # synchronously.  No async handler → no race between "check flag"
    # and "sleep", and no C-extension calls from signal context.
    handled = {signal.SIGUSR1, signal.SIGTERM, signal.SIGINT}
    signal.pthread_sigmask(signal.SIG_BLOCK, handled)

    try:
        from evdev import UInput, ecodes
    except ImportError as exc:
        log(f"python3-evdev not available: {exc}")
        return 1

    # /dev/uinput permissions come from a udev rule with static_node,
    # but retry briefly in case we started before it applied.
    dev = None
    last_exc = None
    for attempt in range(10):
        try:
            dev = UInput({ecodes.EV_REL: [ecodes.REL_MISC]}, name=DEVICE_NAME)
            break
        except (PermissionError, OSError) as exc:
            last_exc = exc
            time.sleep(1)
    if dev is None:
        log(f"cannot open /dev/uinput after 10 attempts: {last_exc}")
        return 1

    try:
        os.makedirs(os.path.dirname(PIDFILE), exist_ok=True)
        with open(PIDFILE, "w") as fh:
            fh.write(str(os.getpid()))
    except OSError as exc:
        log(f"cannot write pidfile {PIDFILE}: {exc}")
        dev.close()
        return 1

    log(f"ready (device {DEVICE_NAME}, pid {os.getpid()})")

    try:
        while True:
            sig = signal.sigwait(handled)
            if sig == signal.SIGUSR1:
                # Value must be non-zero: the kernel drops EV_REL events
                # with value 0 before they reach other readers.
                dev.write(ecodes.EV_REL, ecodes.REL_MISC, 1)
                dev.syn()
            else:
                break
    finally:
        try:
            os.unlink(PIDFILE)
        except OSError:
            pass
        dev.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
