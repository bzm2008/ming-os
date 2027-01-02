#!/bin/bash
# Never attach to a desktop already in use.
set -euo pipefail
[[ $# == 2 && -x $1 && $EUID != 0 ]] || { echo "Run as a test user: $0 WM EVIDENCE" >&2; exit 2; }
wm=$(realpath "$1")
mkdir -p "$2"
out=$(realpath "$2")
cd "$(dirname "$0")/../../.."
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS XAUTHORITY
export PYTHONDONTWRITEBYTECODE=1
python3 -B tools/qa/windows27/sprites.py "$out"
scratch=$(mktemp -d /tmp/ming-window27.XXXXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
python3 -B assets/ming-cursors27/build.py "$scratch/icons"
export XCURSOR_PATH="$scratch/icons:/usr/share/icons" XCURSOR_THEME=MingJade XCURSOR_SIZE=24
export QT_QPA_PLATFORM=xcb GDK_BACKEND=x11 GSK_RENDERER=cairo NO_AT_BRIDGE=1
export MING_DISPOSABLE_X11=1 XDG_SESSION_TYPE=x11
fail=0
for scene in jade quiet dark-large contrast dual; do
    export HOME="$scratch/$scene"
    export XDG_CONFIG_HOME="$HOME/.config" XDG_RUNTIME_DIR="$HOME/runtime"
    mkdir -m700 -p "$XDG_RUNTIME_DIR" "$out/$scene"
    size=1280x800
    [[ $scene != dual ]] || size=2048x768
    timeout -k 3s 45s xvfb-run -a -s "-screen 0 ${size}x24 -nolisten tcp -noreset" \
        dbus-run-session -- python3 -B tools/qa/windows27/native.py "$wm" "$out/$scene" "$scene" || fail=1
done
exit "$fail"
