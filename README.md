# Emulator Manager

A system tray launcher for SheepShaver and BasiliskII on Raspberry Pi touchscreen devices. Launch classic Mac emulators with one tap, configure display settings, and automatically work around the input and audio issues that affect these emulators under Wayland.

## Changes in 2.10.0

Each emulator has its own launch controls. Manager reads the selected Linux
executable for GTK, screen mode, SDL2 and keycode support without running it.
Missing executables disappear from the launch menu. Paths remain editable
in Settings. Unknown builds and launcher scripts get a plain launch without
unverified emulator flags. Use the actual executable for feature detection.
The clipboard command uses the same checks as Launch.

Choose **SheepShaver Settings (Performance)** or **BasiliskII Settings
(Performance)** from the tray for a detected BookMac build. This opens the
native editor even with **No GUI** selected. Open **Performance** and use
**File → Save** or **Start**. Generic GTK builds get a Settings entry without
the Performance label. The editor owns all tuning preferences. Manager
never writes those values. Host touchscreen and audio supervision remain
independent of the guest translator.

## Changes in 2.9.0

On supported builds, monitors can flag a busy guest whose display stops
changing even while audio and timers continue. SheepShaver diagnostics
also record interrupt stalls and PowerPC state when available. These
checks never restart the guest. Generic builds retain the existing
playback and process checks. See [display progress](#display-progress-and-stalled-guests).

## Changes in 2.8.0

Session monitors now detect available thread, supervisor and playback
checks automatically. Generic installations can monitor playback without
a memory profile. Validated BookMac builds retain internal diagnostics and
expose timing counters where available. See [optional profiles](#automatic-detection-and-optional-profiles)
to restrict checks or add a verified build. Direct launches no longer
raise a supervisor warning solely because the wrapper was never present.

## Changes in 2.7.0

### Desktop-managed fullscreen

On an X11 or XWayland emulator, select **Fullscreen** and **Let the desktop
manage fullscreen (VNC)** for each emulator you want to use. Apply the
settings and relaunch. Existing configurations keep native fullscreen by
default. For a kiosk or shell script, copy the updated launch command or use

```sh
emu-wrapper --binary /path/to/BasiliskII.bin --window-name "Basilisk II" --nogui --screen dga/640/480 --compositor-fullscreen
```

The wrapper starts the requested guest resolution in a window. The desktop
then presents it fullscreen. This avoids SDL's fullscreen mouse grab.
A helper watches window map events for this process and title, including
replacement windows created by color-depth changes. It ignores dialogs and
sleeps between events. If the desktop lacks fullscreen support, the wrapper
keeps native fullscreen. If a later request fails, the window remains usable.

On a single HDMI display with XWayland, RandR and `wlopm`, the helper
also watches for the compositor replacing HDMI with a temporary `NOOP-`
output during standby. On return it requests focus once if the same
emulator window was active at standby, is still visible and fullscreen,
and the active window just cleared. Switching to another X window,
unmapping the guest, a stale loss of focus or an ambiguous output
configuration cancels recovery. No click is generated. Output checks
run on display changes without polling while asleep.

To verify, leave the guest in front, let HDMI enter standby, then wake
with the keyboard. Before touching the screen, compare the PID reported
by `xdotool getactivewindow getwindowpid` with the emulator PID and check
for a fresh touchscreen grab. Also test with a different application
in front. A compositor may decline an activation request.
The option has no effect on windowed launches. Select **No GUI** for
predictable startup when the emulator's own preferences dialog overrides
command-line display settings.

Use absolute pointer mode in your VNC viewer. Leave the physical display's
rotation, margins and calibration in place. On a single Wayland output the
touch shim sends calibrated positions through the Wayland virtual pointer
protocol. This avoids losing absolute VNC tracking after an X11 pointer warp.
Clicks still use XTEST. Multiple outputs, missing protocol support or a lost
helper fall back to XTEST movement, where switching between touch and VNC
may still require relaunching the guest. Disable the checkbox to revert.

The installer uses python3-xlib and builds a small local helper with a C
compiler, libwayland-dev and wayland-scanner. The protocol XML comes from
[wlr-protocols](https://github.com/swaywm/wlr-protocols/blob/master/unstable/wlr-virtual-pointer-unstable-v1.xml)
and retains its license. The option does not configure a VNC server or
change the local display refresh rate.

Check with `python3 -B -m unittest discover -s tests` and, in a desktop
session, `python3 -B tests/gtk_fullscreen.py`. Verify pointer tracking at
the corners and center before and after switching color depth and returning
to Finder. Test pen input followed by remote mouse movement.

## Changes in 2.6.0

The tray and diagnostic services use validated process IDs from the wrapper
to reduce CPU use while waiting for an emulator. The installer now includes
`session_discovery.py`. Upgrade the wrapper, tray and monitors together.
Audio supervision and active monitoring keep their existing intervals.

## What it does

**Launches emulators from the system tray** — tap the tray icon, pick SheepShaver or BasiliskII, and the emulator starts immediately in no-GUI mode. No setup dialogs, no terminal commands. The tray shows which emulator is running and prevents launching a second one simultaneously.

**Configures display settings** — set resolution and fullscreen/windowed mode per emulator from the Settings window. Initial values are read from each emulator's own prefs file (`~/.config/SheepShaver/prefs`, `~/.config/BasiliskII/prefs`) so what you see matches what's already configured.

**Fixes ghost clicks on touchscreens** — when using a touchscreen with SheepShaver or BasiliskII, tapping at a new location causes an unwanted click at the *previous* touch position. This happens because the emulator receives the pointer jump and button press as a single event, interpreting it as a drag from the old position rather than a tap at the new one. The included touch shim intercepts raw touchscreen events and re-injects them with correct sequencing (move first, then click), eliminating these ghost clicks entirely. Positions are emitted once per evdev frame (at `SYN_REPORT`), never per axis event, so a diagonal stroke is never split into an axis-aligned pair — which is what produced right-angle kinks in fast handwriting under the previous per-event emitter. The shim only activates when the emulator window is focused — normal desktop touch input is unaffected.

**Supervises audio** — Each wrapper starts a silent keepalive, checks the output and emulator stream, and can reconnect them after a device or server interruption.

**Protects against input lockout** — if the touch shim crashes while the emulator is running fullscreen, all input would be lost. A watchdog monitors the shim and automatically kills the emulator within two seconds if the shim dies, preventing a situation that would otherwise require SSH or a reboot to recover from.

## Install

Run the installer as your desktop user. It uses sudo for system files. For an upgrade, quit both emulators, update the checkout and rerun `./install.sh`. The installer enables two diagnostic services for that account. It replaces the original unmodified BookMac units in place and leaves their old scripts inactive. Resolve any custom unit conflicts before upgrading.

```bash
git clone https://github.com/spc6486/emulator-manager.git
cd emulator-manager
chmod +x install.sh
./install.sh
```

The installer handles dependencies, installs to `/opt/emulator-manager/`, and creates autostart and application menu entries. After upgrading, quit any old tray instance. Log in again or start the new tray manually.

```bash
python3 /opt/emulator-manager/emulator-manager-tray.py &
```

## Uninstall

From the application menu (Emulator Manager → Uninstall), or:

```bash
/opt/emulator-manager/install.sh --uninstall
```

## Settings

Open from the tray icon or from the application menu under Preferences.

### Emulators tab

Per emulator: binary path (auto-discovered on first run), Open folder button to access the emulator's directory for ROM and prefs editing, Copy launch command for pasting into kiosk-manager or scripts, fullscreen toggle, and resolution dropdown.

**Use Left Ctrl as Mac Command** maps Left Control to Mac Command inside the selected emulator. Quit that emulator before applying the change. It takes effect on its next launch from the tray or Kiosk Manager. Emulator Manager keeps the original keycode file and uses a copy with just that scancode overridden. Switching the option off restores the previous keycode preferences.

### Touch tab

Adjustable behavior for the touch shim: touch-down hold (the gap between moving the pointer and pressing the button), hold-to-double-click timing, finger wobble allowance, and focus check responsiveness. Also displays the current calibration matrix from [display-calibrator](https://github.com/spc6486/display-calibrator) if installed.

### Audio tab

The Audio tab shows the current session’s keepalive, start count, emulator stream and output. “Connected” describes routing. The guest may be silent. “Possible SDL stall” means the SDL audio thread has made no scheduling progress for at least 15 seconds while the stream was connected. This warning alone never triggers recovery.

- **Recover Audio** restarts the session’s silent stream and requests the current default output for its visible playback stream. It works with automatic recovery disabled.
- **Automatically recover the audio connection** retries failed keepalives with backoff up to 60 seconds. It follows intentional routing changes and attempts to restore the previous output when it returns. A guest that drops its stream entirely may need to reopen its audio device.
- **Check interval** defaults to 5 seconds (2–30). Apply changes during playback. The supervisor reads them on its next check.
- **Keep the last 40 audio events this session** records status changes in a private runtime file. Hover over the status for the path, or inspect `$XDG_RUNTIME_DIR/emu-audio.*/status.json`. The file contains no audio samples and is removed at exit.

The wrapper uses `pacat` and `pactl` with JSON support. Audio recovery leaves system volume, global audio services and guest processes alone. Kiosk Manager retains control of emulator restarts and receives the emulator exit code.

## Freeze and audio diagnostics

Two low-priority systemd user services share `emulator_monitor.py`. Each samples a running session roughly every two seconds. The tray and Kiosk Manager can launch the emulator as usual. Only the wrapper supervises audio recovery. The monitors never restart a guest or change routing.

The services read `sheepshaver_path` and `basilisk_path` from the settings file at startup. Restart the relevant service after changing a path. For a live check or manual incident report, substitute `basiliskii` for `sheepshaver` as needed.

```bash
name=sheepshaver
systemctl --user status "$name-monitor.service"
cat "$XDG_RUNTIME_DIR/$name-monitor.json"
journalctl --user -u "$name-monitor.service" -n 20
# While the emulator is running, request a report including thread stacks
systemctl --user kill --kill-whom=main --signal=USR1 "$name-monitor.service"
ls -lt "$HOME/.local/state/$name-monitor/"
```

- A waiting service has no matching process. During playback check `manager`, `issues` and the most recent `levels` in report history. Each levels pair describes the emulator stream and sink monitor, in that order. Each triple gives sample count, count above the noise threshold and peak magnitude. Other applications can contribute to sink levels. These checks cannot verify sound at the speakers.
- During suspected playback, probes run at most once every 12 seconds unless requested manually. Two failed probes or three silent probes after audible playback can flag a possible dropout. Intentional silence can look similar. Automatic reports start after 35 seconds with a five-minute cooldown per issue. Serious stalls and manual captures may briefly pause emulation while GDB collects stacks.
- Reports retain up to 90 recent observations each. The newest 12 incidents and 3 completed sessions per emulator remain in private local storage across upgrades and uninstall. They can include paths, stack traces and device metadata. No audio recordings are saved. The tray's audio event setting is independent.
- To opt out, run `systemctl --user disable --now sheepshaver-monitor basiliskii-monitor`. Use `enable --now` to resume. Reinstallation enables both. Uninstall removes the managed units for the installing account.

The wrapper publishes its PID and the emulator PID in its private
`$XDG_RUNTIME_DIR/emu-audio.*/` directory. The tray checks the wrapper command
line every two seconds and waiting monitors check the executable every five
seconds. Stale PID files alone cannot establish a session. Legacy wrappers
and direct emulator launches without hints may take up to about 30 seconds
to discover. The tray checks for wrappers again before launching, and
a manual diagnostic request forces discovery. Active monitoring is unchanged.

Run `python3 tests/test_discovery.py` to check session lookup and fallback.
Run `python3 tests/test_monitor.py` from the checkout to replay stalls, silence, recovery and report suppression without an emulator.

### Automatic detection and optional profiles

The monitor matches the actual executable at the configured emulator path.
Point `sheepshaver_path` or `basilisk_path` at the executable when using
a custom install. A shell launcher may run a different executable.

Each live status sample and history record includes the executable SHA-256
(`build`), profile source (`generic`, `bundled` or `user`), available
`capabilities` and enabled `internal` checks. The `telemetry` field explains
a fallback or partial failure. A waiting service reports just its state and time.

* Generic builds get process and thread progress, wrapper health when present,
  and periodic PulseAudio or PipeWire playback checks where supported.
  The monitor probes the matched stream and playback sink about every 12
  seconds. A repeatedly active stream with a silent sink can signal a problem.
  Without guest context, silence on both paths can be intentional. A direct
  launch has no supervisor requirement until a supervisor has been seen.
* Internal reads require a validated layout, matching emulator and exact
  binary hash. `monitor_profiles.json` includes the original and timing
  BookMac builds. `monitor_profiles.py` checks the ELF architecture, resolves
  the load address and discovers supported symbol groups once per session.
  Missing symbols, stripped executables or restricted memory access leave
  external checks running. The monitor never infers structure offsets from
  matching names. Rebuilding can change the hash.
* A profile may enable `ticks`, `audio`, `samples`, `mixer`, `callback`,
  `interrupts`, `serial`, `timing`, SheepShaver's `via`, `native_returns`,
  `timer_retries`, `ppc_state` or Basilisk II's
  `device`. Samples and mixer require audio. Timing exposes the number of
  attempted waits. VIA counts deferred interrupt retries. Inspect the live
  fields and verify that they advance during appropriate workloads.

The SheepShaver stability build (SHA-256 `80840c7511956e9dcc239e781f0335d60deffb46f5d5cd352a71613b05ae3ced`)
reports `timer_irq_retries` when an outstanding timer notification needs
to be sent again. A retry alone does not establish a freeze. Check guest
tick progress and pending interrupts alongside the counter.

The SheepShaver synchronized SDL2 framebuffer build (SHA-256
`ae178f927394ab61cd96c49af0e1ce5d9d099adcc9810001a3ba6b2cc105aa4b`)
uses the same diagnostic groups as the stability build. This profile
applies to the exact interpreter binary. Rebuilt binaries and experimental
JIT builds need separate layout verification for PowerPC register reads.
After a mode change, verify that the live report shows `profile` set to
`bundled`, advancing `ticks`, and changing `guest_pc` and `display_changed`
during active rendering.

#### Display progress and stalled guests

For validated builds, the optional `display` group samples
the SDL shadow buffer at the regular monitor interval. With multiple
audio sources it checks the whole buffer up to 4 MiB. Otherwise it samples
16 small regions (4 KiB total). Only `display_changed` is written to diagnostics.
The monitor discards pixels and keeps the previous digest in memory.
Mode changes, missing samples and long sampling gaps reset the check.

`possible-guest-stall` needs two changes during sustained main-thread
load of at least 70% of one CPU, at least two unmuted guest sources and
then 20 seconds of unchanged display samples under the same load.
The warning can occur on a busy paused screen. It saves a diagnostic
without attaching a debugger on its own and never restarts a guest.
Sparse changes outside the sampled regions, muted games and early
startup stalls can escape this check. Tick and audio checks still run.

The bundled profiles include the tested Linux ARM64 binaries from
[BookMac 1.0.0](https://github.com/spc6486/macemu/blob/bookmac/BOOKMAC.md).
Changing Performance settings does not change the executable hash.
Locally rebuilt binaries need independent validation.

The validated SheepShaver timing and combined builds also have a hash-restricted
`ppc_state` group for guest PC, link register, special flags, mode, ROM offset when
applicable and interrupt nesting. These
are asynchronous samples. A repeated PC alone cannot establish a hang.
`guest-interrupt-stall` requires at least eight seconds of stopped ticks
with high CPU, positive interrupt nesting and pending requests. It uses
the existing rate-limited stack capture. No interrupt state is changed.
A pending SheepShaver audio interrupt is considered stuck only with
sustained callback waiting and active audio. The monitor remains usable
without any of these groups.


The BookMac SheepShaver native-return build adds `native_return_repairs`
to session diagnostics. A rising count means the emulator restored a
stale 68K context after returning from a native interrupt. Compare its
delta with guest progress. The monitor never changes the context.

#### Per-user overrides

Use `sha256sum /path/to/executable` to identify the installed binary.
An optional file at
`~/.config/emulator-manager/monitor-profiles/<emulator>/<sha256>.json`
takes precedence over the bundled entry. Use `sheepshaver` or `basiliskii`
and the full lowercase digest. The monitor reads it when a new session starts.
For example, a validated BookMac build can limit checks to timing and ticks.

```json
{"layout":"macemu-aarch64-v1","groups":["ticks","timing"]}
```

An empty groups list disables internal checks for that build. Malformed
overrides fall back to generic monitoring. Remove the file and relaunch to
restore bundled detection. Overrides survive upgrades. Only use this layout
after independently verifying the requested symbols, widths, structure
offsets and memory mapping against the build. Other layouts require a
reviewed decoder. Arbitrary addresses and commands are unsupported.

Run `python3 -B tests/test_profiles.py` for profile and fallback tests.


## CLI usage

Launch emulators directly without the tray app:

```bash
emu-wrapper --binary /path/to/SheepShaver.bin --window-name SheepShaver --nogui --screen win/1024/768
emu-wrapper --binary /path/to/BasiliskII.bin --window-name "Basilisk II" --nogui
```

## Configuration

Settings are stored at `~/.config/emulator-manager/config.ini`. Changes made in the Settings window take effect on Apply. Touch shim settings can also be reloaded without restarting: `pkill -HUP -f touch_shim.py`.

Two shim-only settings live under `[screen]` and are not in the UI:

- `width` / `height` — X screen size, the space XTEST pointer coordinates use. `auto` (default) asks the X server.
- `rotation` — `auto` (default), `0`, `90`, `180` or `270`. The calibration matrix maps raw touch into the compositor's space; a rotated output needs the same rotation applied before injection. `auto` reads it from `wlr-randr` or `xrandr`. If touch is mirrored inside the emulator but correct on the desktop, set this explicitly.

## Files

| Path | Purpose |
|------|---------|
| `/opt/emulator-manager/` | Application files |
| `$XDG_RUNTIME_DIR/emu-audio.*/{wrapper,emulator}` | Session PID files removed on wrapper exit |
| `/usr/local/bin/emu-wrapper` | Launcher symlink |
| `~/.config/emulator-manager/config.ini` | User settings |
| `/etc/xdg/autostart/emulator-manager.desktop` | Tray autostart |
| `/etc/systemd/user/emulator-manager-idle.service` | Idle bridge (backlight wake) — starts at session start, restarts on failure |
| `$XDG_RUNTIME_DIR/emulator-manager-idle.pid` | Idle bridge pidfile (shim signals this PID) |
| `~/.config/systemd/user/{sheepshaver,basiliskii}-monitor.service` | Per-user diagnostic services |
| `/etc/udev/rules.d/99-uinput.rules` | `/dev/uinput` access for the idle bridge |
| `/usr/share/applications/emulator-manager.desktop` | App menu entry |

## Requirements

- Raspberry Pi with a USB touchscreen
- Wayland compositor (labwc, Wayfire, or Sway)
- SheepShaver and/or BasiliskII
- Python 3, python3-gi, python3-evdev, gir1.2-ayatanaappindicator3-0.1
- xdotool, x11-xserver-utils (`xset`), pulseaudio-utils (`pacat`, `pactl`), policykit-1 (`pkexec`)
- Linux procfs, systemd user session, binutils, GDB, pipewire-bin and pulseaudio-utils (`parec`) for diagnostics
- wlr-randr (optional — rotation auto-detect on wlroots compositors)

## License

MIT
