#!/usr/bin/env bash
# Run only in the network-isolated Debian 13 test container.
set -euo pipefail
assets="${1:?checkout assets directory required}"
driver="${2:?native driver path required}"
out="${3:?screenshot output directory required}"
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
test "$(ls -1 /sys/class/net)" = lo
test "$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release)" = trixie
test "$(id -u)" -ne 0
export PYTHONDONTWRITEBYTECODE=1 MING_TASKBAR_MODE=1 LC_ALL=C.UTF-8 GTK_A11Y=always
export HOME="$(mktemp -d)" XDG_SESSION_TYPE=x11 XDG_DATA_DIRS=/usr/local/share:/usr/share
export XDG_RUNTIME_DIR="$HOME/runtime" XDG_CONFIG_HOME="$HOME/.config" XDG_DATA_HOME="$HOME/.local/share"
mkdir -p "$out" "$XDG_DATA_HOME/applications"
install -d -m 0700 "$XDG_RUNTIME_DIR"
for name in ming-settings ming-files ming-recorder; do
    printf '%s\n' '[Desktop Entry]' 'Type=Application' "Name=QA $name" \
        "Exec=/usr/bin/touch $HOME/$name-launched" 'Icon=applications-utilities' > "$XDG_DATA_HOME/applications/$name.desktop"
done
for res in 1280x800 320x480; do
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
        /usr/bin/python3 "$1" "$2" "$3" "$4"
    ' _ "$driver" "$assets" "$res" "$out"
done
