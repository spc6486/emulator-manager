"""Request fullscreen for one emulator's mapped X11/XWayland windows."""

import os
import select
import subprocess
import sys
import time


def matches(pid, title, owner, name, transient, normal):
    return owner == pid and name == title and not transient and normal


def wait_for_output():
    """Avoid reading the temporary headless output during an HDMI wake."""
    if not os.environ.get("WAYLAND_DISPLAY"):
        return
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        try:
            text = subprocess.check_output(["wlr-randr"], text=True, timeout=1)
        except (OSError, subprocess.SubprocessError):
            return
        if not any(line.startswith("NOOP-") for line in text.splitlines()):
            return
        time.sleep(.2)


def watch(pid, title):
    from Xlib import X, Xatom, display, error, protocol

    d = display.Display()
    root = d.screen().root
    state, fullscreen, owner, name, utf8, kind, normal, supported = map(
        d.intern_atom, ["_NET_WM_STATE", "_NET_WM_STATE_FULLSCREEN", "_NET_WM_PID",
                        "_NET_WM_NAME", "UTF8_STRING", "_NET_WM_WINDOW_TYPE",
                        "_NET_WM_WINDOW_TYPE_NORMAL", "_NET_SUPPORTED"])

    def prop(w, key, typ):
        p = w.get_full_property(key, typ)
        return p.value if p is not None else []

    if fullscreen not in prop(root, supported, Xatom.ATOM):
        sys.exit("Window manager does not advertise fullscreen")
    if pid is None:
        return

    # Watch before enumerating, so fast launches cannot slip between the two.
    root.change_attributes(event_mask=X.SubstructureNotifyMask)
    pending = {}

    def schedule(w):
        pending[w.id] = (w, time.monotonic() + .12, 0)

    def inspect(w, attempt):
        if w.get_attributes().map_state != X.IsViewable:
            return
        ids = prop(w, owner, Xatom.CARDINAL)
        if not len(ids) or ids[0] != pid:
            return
        label = bytes(prop(w, name, utf8)).decode("utf-8", "replace")
        types = prop(w, kind, Xatom.ATOM)
        if not matches(pid, title, ids[0], label, w.get_wm_transient_for(),
                       not len(types) or normal in types):
            return
        if fullscreen in prop(w, state, Xatom.ATOM):
            print(f"Fullscreen confirmed on {w.id}", flush=True)
            return
        if attempt >= 3:
            print(f"Fullscreen not confirmed on {w.id}, leaving window usable", flush=True)
            return
        event = protocol.event.ClientMessage(
            window=w, client_type=state, data=(32, [1, fullscreen, 0, 1, 0]))
        root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()
        pending[w.id] = (w, time.monotonic() + .35, attempt + 1)

    for w in root.query_tree().children:
        schedule(w)
    while True:
        while d.pending_events():
            event = d.next_event()
            if event.type == X.MapNotify and not event.override:
                schedule(event.window)
            elif event.type in (X.UnmapNotify, X.DestroyNotify):
                pending.pop(event.window.id, None)
        for xid, (window, due, attempt) in list(pending.items()):
            if due <= time.monotonic():
                del pending[xid]
                try:
                    inspect(window, attempt)
                except error.BadWindow:
                    pass  # A video-mode change can destroy the window mid-query.
        if not d.pending_events():
            deadline = min((item[1] for item in pending.values()), default=None)
            timeout = None if deadline is None else max(0, deadline - time.monotonic())
            select.select([d], [], [], timeout)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        wait_for_output()
        watch(None, None)
    else:
        watch(int(sys.argv[1]), sys.argv[2])
