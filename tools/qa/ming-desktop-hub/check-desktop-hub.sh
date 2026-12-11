#!/usr/bin/env bash
set -euo pipefail
assets="$(realpath "${1:?assets directory}")"
driver="$(realpath "${2:?test driver}")"
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
test "$(cat /sys/fs/cgroup/memory.swap.max)" = 0
test "$(ls -1 /sys/class/net)" = lo
test "$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release)" = trixie
test "$(id -u)" -ne 0
test -x /usr/local/bin/ming-launch
cmp -s "$assets/ming-launch.py" /usr/local/bin/ming-launch
cmp -s "$assets/ming-shell-common.py" /usr/local/bin/ming-shell-common.py
export PYTHONDONTWRITEBYTECODE=1 MING_TASKBAR_MODE=1 LC_ALL=C.UTF-8 GTK_A11Y=always NO_AT_BRIDGE=0
export XDG_SESSION_TYPE=x11 MING_REDUCED_MOTION=1
export MING_QA_ASSETS="$assets"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
overall=0
for res in 1280x800 320x480; do
    export HOME="$work/$res" XDG_CONFIG_HOME="$work/$res/config" XDG_DATA_HOME="$work/$res/.local/share"
    export XDG_RUNTIME_DIR="$work/$res/runtime" XDG_DATA_DIRS=/usr/local/share:/usr/share
    export PATH="$work/$res/bin:$PATH"
    mkdir -p "$HOME/bin" "$XDG_DATA_HOME/applications"
    install -d -m 0700 "$XDG_RUNTIME_DIR"
    for entry in ming-app-drawer ming-control-center; do
        case "$entry" in
            ming-app-drawer) file=ming-app-drawer.py;;
            ming-control-center) file=ming-settings.py;;
        esac
        if test "$entry" = ming-control-center; then
            printf '%s\n' '#!/bin/sh' ': >> "$HOME/qa-settings.invoked"' \
                "exec env GTK_A11Y=atspi /usr/bin/python3 -u \"\$MING_QA_ASSETS/$file\" \"\$@\" 2>>\"\$HOME/qa-settings.stderr\"" > "$HOME/bin/$entry"
        else
            printf '%s\n' '#!/bin/sh' "exec /usr/bin/python3 -u \"\$MING_QA_ASSETS/$file\" \"\$@\"" > "$HOME/bin/$entry"
        fi
        chmod 0755 "$HOME/bin/$entry"
    done
    cat > "$XDG_DATA_HOME/applications/ming-settings.desktop" <<'DESKTOP'
[Desktop Entry]
Version=1.0
Type=Application
Name=设置
Exec=ming-control-center
Icon=preferences-system-symbolic
Categories=Settings;
Terminal=false
DESKTOP
    cat > "$XDG_DATA_HOME/applications/ming-qa-sample.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=校验测试样例
Comment=mingqa-kbd-fixture
Exec=/usr/bin/touch $HOME/sample-launched
Icon=utilities-terminal
Categories=Utility;
Terminal=false
EOF
    dbus-run-session -- xvfb-run --auto-servernum --server-args="-screen 0 ${res}x24 -nolisten tcp" bash -c '
        set -euo pipefail
        openbox >/dev/null 2>&1 &
        wm=$!
        trap "kill $wm 2>/dev/null || true" EXIT
        for _ in {1..40}; do
            xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x" && break
            sleep .1
        done
        xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x"
        /usr/bin/python3 -B "$1" "$2" "$3"
    ' _ "$driver" "$assets" "$res" || overall=1
done
exit "$overall"
