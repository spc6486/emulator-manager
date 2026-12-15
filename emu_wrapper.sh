#!/bin/bash
# ── Shared emulator wrapper ─────────────────────────────────────────
#
# Starts the touch shim alongside any emulator.  Handles compositor
# detection, DISPLAY/XAUTHORITY setup, audio fix, and clean shutdown.
#
# Usage:
#   /opt/emulator-manager/emu_wrapper.sh \
#       --binary /home/pi/SheepShaver/SheepShaver.bin \
#       --window-name SheepShaver \
#       [--nogui] [--screen win/1024/768] \
#       [-- extra emulator args]

set -euo pipefail

HELPER_DIR=$(dirname "$(readlink -f "$0")")
SHIM="$HELPER_DIR/touch_shim.py"
SHIM_PID=""
EMU_PID=""
WATCHDOG_PID=""
AUDIO_PID=""
AUDIO_DIR=""
EMU_BINARY=""
WINDOW_NAME=""
NOGUI=false
SCREEN=""
COMPOSITOR=false
FULLSCREEN_PID=""
EMU_ARGS=()

# ── Parse arguments ──

while [[ $# -gt 0 ]]; do
    case "$1" in
        --binary)      EMU_BINARY="$2"; shift 2 ;;
        --window-name) WINDOW_NAME="$2"; shift 2 ;;
        --compositor-fullscreen) COMPOSITOR=true; shift ;;
        --nogui)       NOGUI=true; shift ;;
        --screen)      SCREEN="$2"; shift 2 ;;
        --)            shift; EMU_ARGS=("$@"); break ;;
        *)             EMU_ARGS+=("$1"); shift ;;
    esac
done

if [[ -z "$EMU_BINARY" || -z "$WINDOW_NAME" ]]; then
    echo "Usage: emu_wrapper.sh --binary /path/to/emu --window-name Name [options]"
    exit 1
fi

if [[ ! -x "$EMU_BINARY" ]]; then
    echo "[wrapper] Error: $EMU_BINARY not found or not executable"
    exit 1
fi

# ── Locate the graphical session (only needed when run from SSH) ──
#
# Launched from the tray or kiosk-manager these are already set.  From a
# shell we look in the user's systemd environment (compositors import
# their display variables there), then probe the sockets directly.  We
# deliberately do not read another process's /proc/PID/environ: that is
# its environment at exec time, not what it exports to its children.

detect_display() {
    export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

    if [[ -z "${DISPLAY:-}" || -z "${WAYLAND_DISPLAY:-}" ]] && command -v systemctl >/dev/null 2>&1; then
        local envdump
        envdump=$(systemctl --user show-environment 2>/dev/null || true)
        [[ -z "${DISPLAY:-}" ]]         && DISPLAY=$(sed -n 's/^DISPLAY=//p'         <<<"$envdump" | head -n1)
        [[ -z "${WAYLAND_DISPLAY:-}" ]] && WAYLAND_DISPLAY=$(sed -n 's/^WAYLAND_DISPLAY=//p' <<<"$envdump" | head -n1)
        [[ -z "${XAUTHORITY:-}" ]]      && XAUTHORITY=$(sed -n 's/^XAUTHORITY=//p'      <<<"$envdump" | head -n1)
    fi

    # Wayland socket (needed by wlr-randr for rotation auto-detect)
    if [[ -z "${WAYLAND_DISPLAY:-}" ]]; then
        local s
        for s in "$XDG_RUNTIME_DIR"/wayland-[0-9]*; do
            [[ -S "$s" ]] || continue          # skips wayland-0.lock
            WAYLAND_DISPLAY="${s##*/}"
            break
        done
    fi

    # X socket — verify it actually answers before trusting it
    if [[ -z "${DISPLAY:-}" ]]; then
        local sock cand
        for sock in /tmp/.X11-unix/X[0-9]*; do
            [[ -S "$sock" ]] || continue
            cand=":${sock##*/X}"
            if DISPLAY="$cand" xset q >/dev/null 2>&1; then
                DISPLAY="$cand"
                break
            fi
        done
    fi

    export DISPLAY="${DISPLAY:-:0}"
    [[ -n "${WAYLAND_DISPLAY:-}" ]] && export WAYLAND_DISPLAY
    if [[ -n "${XAUTHORITY:-}" ]]; then
        export XAUTHORITY
    elif [[ -f "$HOME/.Xauthority" ]]; then
        export XAUTHORITY="$HOME/.Xauthority"
    fi
}

detect_display
echo "[wrapper] DISPLAY=$DISPLAY WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-<unset>}"

# ── Cleanup on exit ──

cleanup() {
    echo "[wrapper] Cleaning up..."
    if [[ -n "$FULLSCREEN_PID" ]]; then
        kill "$FULLSCREEN_PID" 2>/dev/null || true
        wait "$FULLSCREEN_PID" 2>/dev/null || true
    fi
    if [[ -n "$WATCHDOG_PID" ]]; then
        kill "$WATCHDOG_PID" 2>/dev/null || true
    fi
    if [[ -n "$AUDIO_PID" ]]; then
        kill "$AUDIO_PID" 2>/dev/null || true
        wait "$AUDIO_PID" 2>/dev/null || true
    fi
    if [[ -n "$AUDIO_DIR" ]]; then
        rm -f -- "$AUDIO_DIR"/{wrapper,emulator,recover,status.json,status.tmp} || true
        rmdir -- "$AUDIO_DIR" 2>/dev/null || true
    fi
    if [[ -n "$SHIM_PID" ]]; then
        kill "$SHIM_PID" 2>/dev/null || true
        sleep 0.5
        if kill -0 "$SHIM_PID" 2>/dev/null; then
            echo "[wrapper] Shim didn't exit cleanly — sending SIGKILL"
            kill -9 "$SHIM_PID" 2>/dev/null || true
        fi
        wait "$SHIM_PID" 2>/dev/null || true
    fi
    if [[ -n "$EMU_PID" ]]; then
        kill "$EMU_PID" 2>/dev/null || true
        wait "$EMU_PID" 2>/dev/null || true
    fi
    # Close stale DGA fullscreen windows
    xdotool search --name "$WINDOW_NAME" windowclose 2>/dev/null || true
    xset s on +dpms 2>/dev/null || true
    echo "[wrapper] Done."
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# Audio is optional. Kiosk Manager must see only the emulator's exit status.
if AUDIO_DIR=$(mktemp -d "$XDG_RUNTIME_DIR/emu-audio.XXXXXXXX"); then
    echo "$$" > "$AUDIO_DIR/wrapper" || true
    helper=$(dirname "$(readlink -f "$0")")/audio_supervisor.py
    /usr/bin/python3 "$helper" "$AUDIO_DIR" &
    AUDIO_PID=$!
else
    echo "[wrapper] Audio supervision unavailable" >&2
fi

# ── Disable screensaver / DPMS while emulator runs ──

xset s off -dpms 2>/dev/null || true

if [[ "$COMPOSITOR" == true && "$SCREEN" == dga/* ]]; then
    fullscreen_helper=$(dirname "$(readlink -f "$0")")/compositor_fullscreen.py
    if timeout 6 /usr/bin/python3 "$fullscreen_helper" --check; then
        SCREEN="win/${SCREEN#dga/}"
    else
        echo "[wrapper] Compositor unavailable, keeping native fullscreen" >&2
        COMPOSITOR=false
    fi
else
    COMPOSITOR=false
fi

# ── Start the touch shim ──

if [[ -x "$SHIM" ]]; then
    echo "[wrapper] Starting touch shim (window: $WINDOW_NAME)"
    shim_args=(--window-name "$WINDOW_NAME")
    if [[ "$COMPOSITOR" == true ]]; then
        shim_args+=(--compositor-fullscreen)
    fi
    /usr/bin/python3 "$SHIM" "${shim_args[@]}" &
    SHIM_PID=$!
    sleep 0.5
else
    echo "[wrapper] Warning: touch shim not found at $SHIM"
fi

# ── Build emulator command ──

EMU_CMD=("$EMU_BINARY")
[[ "$NOGUI" == "true" ]] && EMU_CMD+=(--nogui true)
[[ -n "$SCREEN" ]] && EMU_CMD+=(--screen "$SCREEN")
EMU_CMD+=("${EMU_ARGS[@]}")

# ── Launch the emulator ──

echo "[wrapper] Starting ${EMU_CMD[*]}"
"${EMU_CMD[@]}" &
EMU_PID=$!
if [[ "$COMPOSITOR" == true ]]; then
    /usr/bin/python3 "$fullscreen_helper" "$EMU_PID" "$WINDOW_NAME" &
    FULLSCREEN_PID=$!
fi
if [[ -n "$AUDIO_DIR" ]]; then
    echo "$EMU_PID" > "$AUDIO_DIR/emulator" || true
fi

# ── Watchdog: kill emulator if shim dies (prevents input lockout) ──

if [[ -n "$SHIM_PID" ]]; then
    (
        while kill -0 "$SHIM_PID" 2>/dev/null; do
            sleep 2
        done
        if kill -0 "$EMU_PID" 2>/dev/null; then
            echo "[wrapper] Shim died — killing emulator to prevent input lockout"
            kill "$EMU_PID" 2>/dev/null
        fi
    ) &
    WATCHDOG_PID=$!
fi

emu_status=0
wait "$EMU_PID" || emu_status=$?
EMU_PID=""   # already reaped; cleanup must not kill a reused PID

echo "[wrapper] Emulator exited (status $emu_status)."
exit "$emu_status"
