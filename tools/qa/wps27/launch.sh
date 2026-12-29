#!/bin/sh
# Only fixed tokens leave the supervision path. Keep Xauthority and D-Bus private.
set -eu
case "$1" in offline) budget=82s ;; official) budget=378s ;; *) exit 2 ;; esac
case "$2" in
    container)
        echo WPS27@container
        test "$(id -u)" = 1000
        test "$HOME" = /home/qa
        test "$(stat -c '%u:%g:%a' "$HOME")" = 1000:1000:700
        export XDG_RUNTIME_DIR="$HOME/runtime"
        mkdir -m700 "$XDG_RUNTIME_DIR"
        echo WPS27@private_home
        exec xvfb-run -a -s '-screen 0 1680x1050x24 -nolisten tcp' /bin/sh /qa/launch.sh "$1" display
        ;;
    display)
        echo WPS27@display
        exec dbus-run-session -- /bin/sh /qa/launch.sh "$1" desktop
        ;;
    desktop)
        echo WPS27@desktop
        # Use a window manager to give the Firefox client normal placement
        # and focus. The test never moves it or forces it to the foreground.
        openbox >/dev/null 2>&1 &
        wm=$!
        trap 'kill "$wm" 2>/dev/null || true' EXIT
        rc=0
        timeout -k 3s "$budget" python3 -IB /qa/site.py "$1" || rc=$?
        case "$rc" in
            124|137) echo WPS27@session_timeout ;;
            *) echo WPS27@session_exit ;;
        esac
        exit "$rc"
        ;;
    *) exit 2 ;;
esac
