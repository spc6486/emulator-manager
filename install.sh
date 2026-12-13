#!/bin/bash
# ── emulator-manager installer ──────────────────────────────────────
#
# Installs the unified touch shim + tray app for emulators.
#
# Usage:
#   ./install.sh              # install
#   ./install.sh --uninstall  # remove

set -euo pipefail

APP_NAME="emulator-manager"
INSTALL_DIR="/opt/$APP_NAME"
WRAPPER_LINK="/usr/local/bin/emu-wrapper"
CONFIG_DIR="$HOME/.config/$APP_NAME"
ICON_DIR="/usr/share/icons/hicolor/scalable/apps"
DESKTOP_DIR="/usr/share/applications"
AUTOSTART_DIR="/etc/xdg/autostart"
USER_UNIT_DIR="/etc/systemd/user"
IDLE_UNIT="emulator-manager-idle.service"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# ── Uninstall ──

if [[ "${1:-}" == "--uninstall" ]]; then
    echo "Removing $APP_NAME..."
    systemctl --user disable --now "$IDLE_UNIT" 2>/dev/null || true
    sudo systemctl --global disable "$IDLE_UNIT" 2>/dev/null || true
    pkill -f "emulator-manager-tray" 2>/dev/null || true
    pkill -f "idle-bridge.py" 2>/dev/null || true
    pkill -f "touch_shim.py" 2>/dev/null || true
    sudo rm -f "$USER_UNIT_DIR/$IDLE_UNIT"
    systemctl --user daemon-reload 2>/dev/null || true
    sudo rm -rf "$INSTALL_DIR"
    sudo rm -f "$WRAPPER_LINK"
    sudo rm -f "$ICON_DIR/emulator-manager.svg"
    sudo rm -f "$DESKTOP_DIR/$APP_NAME.desktop"
    sudo rm -f "$AUTOSTART_DIR/$APP_NAME.desktop"
    sudo rm -f /etc/sudoers.d/emulator-manager
    sudo rm -f /etc/udev/rules.d/99-uinput.rules
    sudo udevadm control --reload 2>/dev/null || true
    rm -f /tmp/emulator-manager-idle.pid \
          "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/emulator-manager-idle.pid"
    sudo gtk-update-icon-cache /usr/share/icons/hicolor 2>/dev/null || true
    echo "Preserved: ~/.config/$APP_NAME (user config)"
    echo "Uninstall complete."
    exit 0
fi

# ── Install dependencies ──

echo "Checking dependencies..."
NEEDED=""
dpkg -s python3-evdev &>/dev/null || NEEDED="$NEEDED python3-evdev"
dpkg -s python3-gi &>/dev/null || NEEDED="$NEEDED python3-gi"
dpkg -s gir1.2-ayatanaappindicator3-0.1 &>/dev/null || NEEDED="$NEEDED gir1.2-ayatanaappindicator3-0.1"
command -v xdotool &>/dev/null || NEEDED="$NEEDED xdotool"          # XTEST injection, focus, geometry
command -v xset    &>/dev/null || NEEDED="$NEEDED x11-xserver-utils" # DPMS control in wrapper
{ command -v pacat && command -v pactl; } &>/dev/null || NEEDED="$NEEDED pulseaudio-utils"  # HDMI audio keepalive
command -v pkexec  &>/dev/null || NEEDED="$NEEDED policykit-1"       # GUI uninstall prompt

if [[ -n "$NEEDED" ]]; then
    echo "Installing:$NEEDED"
    sudo apt-get update -qq
    sudo apt-get install -y $NEEDED
fi

# Optional: rotation auto-detect prefers wlr-randr on wlroots compositors
if ! command -v wlr-randr &>/dev/null; then
    echo "  Note: wlr-randr not found — touch rotation will be read from xrandr,"
    echo "        or set [screen] rotation in config.ini explicitly."
fi

# Ensure user is in input group
if ! groups | grep -qw input; then
    echo "Adding $(whoami) to input group..."
    sudo usermod -aG input "$(whoami)"
    echo "  Note: log out and back in for group change to take effect"
fi

# ── Ensure uinput is accessible (needed for idle-bridge) ──

UINPUT_RULE="/etc/udev/rules.d/99-uinput.rules"
echo "Creating uinput permissions rule..."
# static_node makes systemd-tmpfiles pre-create the node with these
# permissions at boot, before the module loads — avoids the race where
# the node appears before udev has processed rules.
echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' | sudo tee "$UINPUT_RULE" >/dev/null
sudo udevadm control --reload 2>/dev/null || true
# static_node only takes effect at boot; fix the live node now so the
# service starts immediately.
if [[ -c /dev/uinput ]]; then
    sudo chgrp input /dev/uinput 2>/dev/null || true
    sudo chmod 660 /dev/uinput 2>/dev/null || true
fi
# Clean up artifacts from previous versions
sudo rm -f /etc/sudoers.d/emulator-manager 2>/dev/null || true
rm -f /tmp/emulator-manager-idle.pid 2>/dev/null || true

# ── Install application files ──

echo "Installing to $INSTALL_DIR..."
sudo mkdir -p "$INSTALL_DIR"
sudo cp "$SCRIPT_DIR/touch_shim.py"      "$INSTALL_DIR/"
sudo cp "$SCRIPT_DIR/idle-bridge.py"     "$INSTALL_DIR/"
sudo cp "$SCRIPT_DIR/emulator-manager-tray.py" "$INSTALL_DIR/"
sudo cp "$SCRIPT_DIR/audio_supervisor.py" "$INSTALL_DIR/"
sudo cp "$SCRIPT_DIR/command_keymap.py"    "$INSTALL_DIR/"
sudo cp "$SCRIPT_DIR/emu_wrapper.sh"     "$INSTALL_DIR/"
sudo cp "$SCRIPT_DIR/VERSION"            "$INSTALL_DIR/"
sudo chmod +x "$INSTALL_DIR/touch_shim.py"
sudo chmod +x "$INSTALL_DIR/idle-bridge.py"
sudo chmod +x "$INSTALL_DIR/emulator-manager-tray.py"
sudo chmod +x "$INSTALL_DIR/emu_wrapper.sh"

# ── Create launcher symlink ──

echo "Creating $WRAPPER_LINK..."
sudo rm -f "$WRAPPER_LINK"
sudo ln -s "$INSTALL_DIR/emu_wrapper.sh" "$WRAPPER_LINK"

# ── Install icon ──

echo "Installing icon..."
sudo mkdir -p "$ICON_DIR"
if [[ -f "$SCRIPT_DIR/emulator-manager.svg" ]]; then
    sudo cp "$SCRIPT_DIR/emulator-manager.svg" "$ICON_DIR/"
    # The tray also registers INSTALL_DIR as a fallback icon path
    sudo cp "$SCRIPT_DIR/emulator-manager.svg" "$INSTALL_DIR/"
else
    echo "  Warning: emulator-manager.svg not found in $SCRIPT_DIR"
fi
sudo gtk-update-icon-cache /usr/share/icons/hicolor 2>/dev/null || true

# ── Desktop entry (app menu) ──

echo "Creating desktop entry..."
sudo tee "$DESKTOP_DIR/$APP_NAME.desktop" >/dev/null <<EOF
[Desktop Entry]
Name=Emulator Manager
Comment=Touch shim and launcher for Mac emulators
Exec=/usr/bin/python3 $INSTALL_DIR/emulator-manager-tray.py --show-tray
Icon=$APP_NAME
Type=Application
Categories=Settings;
Actions=Uninstall;

[Desktop Action Uninstall]
Name=Uninstall Emulator Manager
Exec=pkexec $INSTALL_DIR/install.sh --uninstall
EOF

# ── Autostart ──

# idle-bridge runs as a systemd --user service.  It needs no display, so
# it can start at the very beginning of the user session — before any
# XDG-autostart app (brightness-control) enumerates input devices — and
# systemd restarts it if it ever dies.  This replaces the earlier
# "idle-bridge & sleep 3 && tray" chain, whose ordering was by timing.
echo "Installing $IDLE_UNIT..."
sudo mkdir -p "$USER_UNIT_DIR"
sudo tee "$USER_UNIT_DIR/$IDLE_UNIT" >/dev/null <<EOF
[Unit]
Description=Emulator Manager idle bridge (virtual input device for backlight wake)
Documentation=https://github.com/spc6486/emulator-manager
StartLimitIntervalSec=120
StartLimitBurst=3

[Service]
Type=simple
ExecStart=/usr/bin/python3 $INSTALL_DIR/idle-bridge.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
# --global: enabled for every user account (matches the system-wide
# install).  Then start it for the current user right away.
sudo systemctl --global enable "$IDLE_UNIT" 2>/dev/null || true
pkill -f "idle-bridge.py" 2>/dev/null || true   # any copy from the old autostart
if systemctl --user daemon-reload 2>/dev/null; then
    systemctl --user restart "$IDLE_UNIT" 2>/dev/null || \
        echo "  Note: could not start $IDLE_UNIT now; it will start at next login."
else
    echo "  Note: no user systemd instance in this shell; $IDLE_UNIT starts at next login."
fi

echo "Creating autostart entry..."
# The tray needs the panel's StatusNotifier host; a short delay lets
# the panel come up first.  exec so the shell doesn't linger.
sudo tee "$AUTOSTART_DIR/$APP_NAME.desktop" >/dev/null <<EOF
[Desktop Entry]
Name=Emulator Manager
Exec=sh -c "sleep 3; exec /usr/bin/python3 $INSTALL_DIR/emulator-manager-tray.py"
Type=Application
NoDisplay=true
X-GNOME-Autostart-enabled=true
EOF

# ── Create user config (if not exists) ──

if [[ ! -f "$CONFIG_DIR/config.ini" ]]; then
    echo "Creating default config at $CONFIG_DIR/config.ini..."
    mkdir -p "$CONFIG_DIR"
    cp "$SCRIPT_DIR/config.ini.default" "$CONFIG_DIR/config.ini"
else
    echo "Config exists at $CONFIG_DIR/config.ini — preserved."
fi

# ── Copy install.sh for uninstall support ──

sudo cp "$SCRIPT_DIR/install.sh" "$INSTALL_DIR/"
sudo chmod +x "$INSTALL_DIR/install.sh"

# ── Summary ──

echo ""
echo "═══ $APP_NAME installed ═══"
echo ""
echo "  Application:  $INSTALL_DIR/"
echo "  Config:       $CONFIG_DIR/config.ini"
echo "  Idle bridge:  systemctl --user status $IDLE_UNIT"
echo "  Tray icon:    appears in system tray on next login"
echo "  App menu:     Settings → Emulator Manager"
echo ""
echo "  Start now:    python3 $INSTALL_DIR/emulator-manager-tray.py &"
echo "  Kiosk usage:  emu-wrapper --binary /path/to/emu --window-name Name"
