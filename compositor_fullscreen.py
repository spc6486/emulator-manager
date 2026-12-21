"""Request fullscreen for one emulator's mapped X11/XWayland windows."""

import os
import select
import shutil
import subprocess
import sys
import time


def matches(pid, title, owner, name, transient, normal):
    return owner == pid and name == title and not transient and normal


def output_state():
    """Recognize only the single-output HDMI / headless handoff."""
    try:
        lines = subprocess.check_output(["wlopm"], text=True, timeout=1).splitlines()
    except (OSError, subprocess.SubprocessError):
        return None
    if len(lines) == 1 and lines[0].endswith(" on"):
        if lines[0].startswith("NOOP-"):
            return "standby"
        if lines[0].startswith("HDMI-"):
            return "hdmi"
    return None


class WakeFocus:
    """Remember one active fullscreen window for a single output transition."""

    def __init__(self):
        self.cancel()
        self.output = None

    def change(self, output, active, now):
        previous, self.output = self.output, output
        if previous == output:
            return
        if previous == "hdmi" and output == "standby":
            self.cancel()
            self.target = active
        elif previous == "standby" and output == "hdmi" and self.target:
            self.due = now + .35
        else:
            self.cancel()

    def cancel(self):
        self.target = self.due = self.lost = None

    def focus_changed(self, active, now):
        if active == self.target:
            self.lost = None
        elif active:
            self.cancel()
        elif self.lost is None:
            self.lost = now

    def check(self, active, now):
        if self.due is not None and now >= self.due:
            target, due, lost = self.target, self.due, self.lost
            self.cancel()
            if not active and lost is not None and now - lost < 2.5 and now - due < 1:
                return target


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
    from Xlib.ext import randr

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
    active_atom = d.intern_atom("_NET_ACTIVE_WINDOW")
    wake = WakeFocus()
    changes = ()
    if (os.environ.get("WAYLAND_DISPLAY") and shutil.which("wlopm")
            and d.has_extension("RANDR") and active_atom in prop(root, supported, Xatom.ATOM)):
        # python-xlib creates per-display event classes. Match their wire
        # numbers relative to this server's RandR base instead of isinstance.
        first = d.query_extension("RANDR").first_event
        changes = (first + randr.RRScreenChangeNotify, first + randr.RRNotify)
        root.xrandr_select_input(randr.RRScreenChangeNotifyMask | randr.RROutputChangeNotifyMask)
        wake.output = output_state()
    root.change_attributes(event_mask=X.SubstructureNotifyMask |
                           (X.PropertyChangeMask if changes else 0))
    pending = {}
    output_due = None

    def schedule(w):
        pending[w.id] = (w, time.monotonic() + .12, 0)

    def eligible(w):
        if w.get_attributes().map_state != X.IsViewable:
            return False
        ids = prop(w, owner, Xatom.CARDINAL)
        if not len(ids) or ids[0] != pid:
            return False
        label = bytes(prop(w, name, utf8)).decode("utf-8", "replace")
        types = prop(w, kind, Xatom.ATOM)
        return matches(pid, title, ids[0], label, w.get_wm_transient_for(),
                       not len(types) or normal in types)

    def active_id():
        value = prop(root, active_atom, Xatom.WINDOW)
        return int(value[0]) if len(value) else 0

    def fullscreen_window(xid):
        if xid:
            w = d.create_resource_object("window", xid)
            try:
                if eligible(w) and fullscreen in prop(w, state, Xatom.ATOM):
                    return w
            except error.BadWindow:
                pass

    def inspect(w, attempt):
        if not eligible(w):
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
                if event.window.id == wake.target:
                    wake.cancel()
            elif event.type in changes:
                # Coalesce the disconnect/connect burst, without polling in standby.
                output_due = time.monotonic() + .15
            elif (wake.target and event.type == X.PropertyNotify
                  and event.atom == active_atom):
                wake.focus_changed(active_id(), time.monotonic())
        if output_due is not None and time.monotonic() >= output_due:
            output_due = None
            output = output_state()
            current = active_id()
            wake.change(output, current if fullscreen_window(current) else None, time.monotonic())
        if wake.due is not None and time.monotonic() >= wake.due:
            target = wake.check(active_id(), time.monotonic())
            w = fullscreen_window(target)
            if w and output_state() == "hdmi" and not active_id():
                event = protocol.event.ClientMessage(
                    window=w, client_type=active_atom, data=(32, [1, X.CurrentTime, 0, 0, 0]))
                root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
                d.flush()
                print(f"Requested fullscreen focus after HDMI wake on {w.id}", flush=True)
        for xid, (window, due, attempt) in list(pending.items()):
            if due <= time.monotonic():
                del pending[xid]
                try:
                    inspect(window, attempt)
                except error.BadWindow:
                    pass  # A video-mode change can destroy the window mid-query.
        if not d.pending_events():
            deadlines = [item[1] for item in pending.values()]
            deadline = min(deadlines + [t for t in (output_due, wake.due) if t is not None],
                           default=None)
            timeout = None if deadline is None else max(0, deadline - time.monotonic())
            select.select([d], [], [], timeout)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        wait_for_output()
        watch(None, None)
    else:
        watch(int(sys.argv[1]), sys.argv[2])
