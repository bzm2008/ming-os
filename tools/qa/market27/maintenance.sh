#!/bin/bash
set -euo pipefail
test -f /.dockerenv && test "$(id -u)" != 0 && test "$(id -un)" = mingmarket
test -d /proof && test -z "${DISPLAY:-}" && test -z "${WAYLAND_DISPLAY:-}"
export GSETTINGS_BACKEND=keyfile GTK_A11Y=none GDK_BACKEND=x11 GSK_RENDERER=cairo GDK_SCALE=1
unset ADW_DEBUG_HIGH_CONTRAST ADW_DEBUG_COLOR_SCHEME GTK_THEME GDK_DPI_SCALE
cd /code
failed=0
for CASE in 1366x768-100 1366x768-125 1366x768-150 1366x768-200 1920x1080-200; do
    export CASE
    export HOME="$(mktemp -d /tmp/isolated-store.XXXXXXXX)"
    export XDG_DATA_HOME="$HOME/data" XDG_CONFIG_HOME="$HOME/config" XDG_CACHE_HOME="$HOME/cache"
    export XDG_STATE_HOME="$HOME/state" XDG_RUNTIME_DIR="$HOME/runtime"
    mkdir -m700 "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_STATE_HOME" "$XDG_RUNTIME_DIR"
    case "$CASE" in
        *-100) scale=1.0 ;;
        *-125) scale=1.25 ;;
        *-150) scale=1.5 ;;
        *-200) scale=2.0 ;;
        *) exit 1 ;;
    esac
    gsettings set org.gnome.desktop.interface text-scaling-factor "$scale"
    timeout --kill-after=5s 120s dbus-run-session -- xvfb-run -a \
        -s "-screen 0 ${CASE%-*}x24 -dpi 96 -nolisten tcp" \
        bash -ceu 'openbox >/dev/null 2>&1 & manager=$!
            trap "kill $manager 2>/dev/null || true" EXIT
            python3 -IB tools/qa/market27/maintenance.py' || failed=1
done
exit "$failed"
