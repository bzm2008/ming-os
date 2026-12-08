#!/usr/bin/env bash
set -euo pipefail
test "$(id -u)" = 0
test "$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release)" = trixie
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
test "$(ls -1 /sys/class/net)" = lo
asset=/candidate/assets
lib=/usr/local/lib/ming-os
share=/usr/local/bin
install -d "$lib" "$share"
install -m755 "$asset/ming-settings.py" "$share/ming-settings"
install -m755 "$asset/ming-settings-backend.py" "$lib/ming-settings-backend"
install -m755 "$asset/ming-display-control.py" "$share/ming-display-control"
install -m644 "$asset/ming-ui-tokens.py" "$lib/ming-ui-tokens.py"
install -m644 /candidate/system/ming-ai/ming_sca.py "$lib/ming_sca.py"
install -m755 /candidate/system/ming-ai/sca-account-ui "$share/ming-sca-account"
awk "/^    cat > \/usr\/local\/bin\/ming-control-center << 'MINGCONTROLWRAPPER'/ {see=1; next} /^MINGCONTROLWRAPPER$/ {exit} see" /candidate/modules/03_desktop.sh > "$share/ming-control-center"
test "$(head -1 "$share/ming-control-center")" = '#!/usr/bin/env bash'
grep -Fx 'exec /usr/local/bin/ming-settings "$@"' "$share/ming-control-center"
chmod 755 "$share/ming-control-center"
tmp=$(mktemp -d /tmp/ming-settings-component.XXXXXX)
chmod 711 "$tmp"
install -d -m700 -o65534 -g65534 "$tmp/home" "$tmp/home/run"
exec setpriv --reuid=65534 --regid=65534 --clear-groups env -i     HOME="$tmp/home" XDG_RUNTIME_DIR="$tmp/home/run" XDG_SESSION_TYPE=x11     PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8     GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=atspi PYTHONDONTWRITEBYTECODE=1     dbus-run-session -- xvfb-run -a -s '-screen 0 1280x900x24 -nolisten tcp' bash -ceu '
        openbox >/tmp/ming-settings-openbox.log 2>&1 &
        wm=$!
        trap "kill $wm 2>/dev/null || true" EXIT
        for i in {1..40}; do xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x" && break; sleep .25; done
        xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x"
        python3 -B -u /qa/settings-account-ui.py
    '
