#!/usr/bin/env bash
set -euo pipefail
test "$(id -u)" = 0
test "$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release)" = trixie
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
test "$(ls -1 /sys/class/net)" = lo
d=$(mktemp -d /tmp/ming-yad-component.XXXXXX)
mkdir -m 700 "$d/home" "$d/home/run"
chown 65534:65534 "$d/home" "$d/home/run"
chmod 711 "$d"
exec setpriv --reuid=65534 --regid=65534 --clear-groups env -i   HOME="$d/home" XDG_RUNTIME_DIR="$d/home/run" XDG_SESSION_TYPE=x11   PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8   GDK_BACKEND=x11 GTK_A11Y=always PYTHONDONTWRITEBYTECODE=1   dbus-run-session -- xvfb-run -a -s '-screen 0 1280x900x24 -nolisten tcp' bash -ceu '
    openbox >/tmp/ming-yad-openbox.log 2>&1 &
    wm=$!
    trap "kill $wm 2>/dev/null || true" EXIT
    for i in {1..40}; do xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x" && break; sleep .25; done
    xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x"
    for input in keyboard_exact_focus mouse_dwell; do
      MING_QA_YAD_METHOD="$input" python3 -B -u /qa/check-yad-account-name.py
    done
  '
