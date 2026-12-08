#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == inner ]]; then
    test "$(id -u)" = 65534
    install -d -m700 "$XDG_RUNTIME_DIR"
    exec dbus-run-session -- xvfb-run -a -s '-screen 0 1440x1000x24 -nolisten tcp' bash -ceu '
        openbox >/tmp/ming-browser-openbox.log 2>&1 & wm=$!
        trap "kill $wm 2>/dev/null || true" EXIT
        for i in {1..40}; do xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x" && break; sleep .25; done
        result=0
        python3 -B -u /qa/component-ordinary-a11y.py "$HOME/ordinary" || result=1
        python3 -B -u /qa/component-start-a11y.py "$HOME/start" || result=1
        exit "$result"
    '
fi
mkdir -p /tmp/ming-browser-stage/system
cp -r /candidate/apps /tmp/ming-browser-stage/
cp -r /candidate/system/ming-ai /tmp/ming-browser-stage/system/
bash /tmp/ming-browser-stage/apps/ming-browser/install.sh --image
awk "/^    cat > \/usr\/local\/bin\/ming-firefox << 'MINGFIREFOX'/ {on=1;next} /^MINGFIREFOX$/ {on=0} on" /candidate/modules/02_apps.sh > /usr/local/bin/ming-firefox
test "$(head -1 /usr/local/bin/ming-firefox)" = '#!/usr/bin/env bash'
chmod 755 /usr/local/bin/ming-firefox
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
test "$(cat /sys/fs/cgroup/memory.swap.max)" = 0
firefox-esr --version
wd=$(mktemp -d /tmp/ming-browser-qa.XXXXXX)
chmod 700 "$wd"
chown 65534:65534 "$wd"
exec setpriv --reuid=65534 --regid=65534 --clear-groups env -i \
  HOME="$wd" PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8 \
  XDG_RUNTIME_DIR="$wd/run" XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 \
  GNOME_ACCESSIBILITY=1 MOZ_CRASHREPORTER_DISABLE=1 PYTHONDONTWRITEBYTECODE=1 \
  bash /qa/component-browser.sh inner
