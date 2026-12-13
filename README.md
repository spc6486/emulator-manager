# Emulator Manager

A system tray launcher for SheepShaver and BasiliskII on Raspberry Pi touchscreen devices. Launch classic Mac emulators with one tap, configure display settings, and automatically work around the input and audio issues that affect these emulators under Wayland.

## What it does

**Launches emulators from the system tray** — tap the tray icon, pick SheepShaver or BasiliskII, and the emulator starts immediately in no-GUI mode. No setup dialogs, no terminal commands. The tray shows which emulator is running and prevents launching a second one simultaneously.

**Configures display settings** — set resolution and fullscreen/windowed mode per emulator from the Settings window. Initial values are read from each emulator's own prefs file (`~/.config/SheepShaver/prefs`, `~/.config/BasiliskII/prefs`) so what you see matches what's already configured.

**Fixes ghost clicks on touchscreens** — when using a touchscreen with SheepShaver or BasiliskII, tapping at a new location causes an unwanted click at the *previous* touch position. This happens because the emulator receives the pointer jump and button press as a single event, interpreting it as a drag from the old position rather than a tap at the new one. The included touch shim intercepts raw touchscreen events and re-injects them with correct sequencing (move first, then click), eliminating these ghost clicks entirely. Positions are emitted once per evdev frame (at `SYN_REPORT`), never per axis event, so a diagonal stroke is never split into an axis-aligned pair — which is what produced right-angle kinks in fast handwriting under the previous per-event emitter. The shim only activates when the emulator window is focused — normal desktop touch input is unaffected.

**Supervises audio** — Each wrapper starts a silent keepalive, checks the output and emulator stream, and can reconnect them after a device or server interruption.

**Protects against input lockout** — if the touch shim crashes while the emulator is running fullscreen, all input would be lost. A watchdog monitors the shim and automatically kills the emulator within two seconds if the shim dies, preventing a situation that would otherwise require SSH or a reboot to recover from.

## Install

```bash
git clone https://github.com/spc6486/emulator-manager.git
cd emulator-manager
chmod +x install.sh
./install.sh
```

The installer handles dependencies, installs to `/opt/emulator-manager/`, and creates autostart and application menu entries. The tray icon appears on next login, or start it now:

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
| `/usr/local/bin/emu-wrapper` | Launcher symlink |
| `~/.config/emulator-manager/config.ini` | User settings |
| `/etc/xdg/autostart/emulator-manager.desktop` | Tray autostart |
| `/etc/systemd/user/emulator-manager-idle.service` | Idle bridge (backlight wake) — starts at session start, restarts on failure |
| `$XDG_RUNTIME_DIR/emulator-manager-idle.pid` | Idle bridge pidfile (shim signals this PID) |
| `/etc/udev/rules.d/99-uinput.rules` | `/dev/uinput` access for the idle bridge |
| `/usr/share/applications/emulator-manager.desktop` | App menu entry |

## Requirements

- Raspberry Pi with a USB touchscreen
- Wayland compositor (labwc, Wayfire, or Sway)
- SheepShaver and/or BasiliskII
- Python 3, python3-gi, python3-evdev, gir1.2-ayatanaappindicator3-0.1
- xdotool, x11-xserver-utils (`xset`), pulseaudio-utils (`pacat`, `pactl`), policykit-1 (`pkexec`)
- wlr-randr (optional — rotation auto-detect on wlroots compositors)

## License

MIT
