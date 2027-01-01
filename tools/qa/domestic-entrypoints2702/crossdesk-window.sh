#!/bin/bash
# Run the actual DEB desktop entry as the isolated ordinary user.
set -Eeuo pipefail
test "$(id -un)" = mingcross && test "$(id -u)" != 0
test -n "${DISPLAY:-}" && test -z "${WAYLAND_DISPLAY:-}"
test "$(find /sys/class/net -mindepth 1 -maxdepth 1 -printf '%f\n')" = lo
mkdir -m700 "$HOME/gui-report"
event="$HOME/gui-report/events"
app=/usr/lib/crossdesk/crossdesk-bin
app_pids() {
    for link in /proc/[0-9]*/exe; do
        if [[ "$(readlink "$link" 2>/dev/null || :)" == "$app" ]]; then
            local pid="${link%/exe}"
            printf '%s\n' "${pid#/proc/}"
        fi
    done
}
touch "$event"
openbox >/dev/null 2>&1 &
wm=$!
trap 'kill "$wm" 2>/dev/null || :' EXIT
for ((i=0;i<50;i++)); do
    if wmctrl -m >/dev/null 2>&1; then break; fi
    sleep .1
done
wmctrl -m >/dev/null 2>&1
test -z "$(app_pids)"
for phase in first reopen; do
    printf '%s\n' "$phase:launch-attempt" >> "$event"
    # No product flags, simulated clicks, account data, servers or approval.
    gtk-launch crossdesk.desktop >/dev/null 2>&1
    pid=
    window=
    for ((i=0;i<60;i++)); do
        while IFS= read -r candidate; do
            [[ "$candidate" =~ ^[0-9]+$ ]] || continue
            mapfile -t windows < <(xdotool search --onlyvisible --pid "$candidate" 2>/dev/null || :)
            for w in "${windows[@]}"; do
                if xdotool getwindowgeometry "$w" 2>/dev/null | grep -Eq 'Geometry: [2-9][0-9]{2,}x[2-9][0-9]{2,}'; then
                    window="$w"
                    pid="$candidate"
                    break
                fi
            done
            [[ -z "$window" ]] || break
        done < <(app_pids)
        [[ -z "$window" ]] || break
        sleep .2
    done
    if [[ -z "$window" ]]; then
        printf '%s\n' "$phase:no-owned-visible-window" >> "$event"
        exit 1
    fi
    test "$(xdotool getwindowpid "$window")" = "$pid"
    test "$(stat -c %u "/proc/$pid")" = "$(id -u)"
    grep -Eq '^NoNewPrivs:[[:space:]]*1$' "/proc/$pid/status"
    sleep 2
    xdotool search --onlyvisible --pid "$pid" | grep -Fx "$window" >/dev/null
    printf '%s\n' "$phase:owned-visible-window" >> "$event"
    if ss -H -lntup | grep -qF 'crossdesk-bin'; then
        printf '%s\n' "$phase:unexpected-listener" >> "$event"
        exit 1
    fi
    wmctrl -ic "$(printf '0x%x' "$window")"
    for ((i=0;i<40;i++)); do
        if [[ -z "$(app_pids)" ]]; then break; fi
        sleep .2
    done
    if [[ -n "$(app_pids)" ]]; then
        printf '%s\n' "$phase:ordinary-close-left-process" >> "$event"
        exit 1
    fi
    printf '%s\n' "$phase:ordinary-close-exited" >> "$event"
done
