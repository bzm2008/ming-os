#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == inner ]]; then
    test "$(id -u)" = 65534
    install -d -m700 "$XDG_RUNTIME_DIR"
    exec dbus-run-session -- xvfb-run -a -s '-screen 0 1280x800x24 -nolisten tcp' bash -ceu '
        openbox >"$HOME/wm.log" 2>&1 & wm=$!
        trap "pulseaudio -k 2>/dev/null || true; kill $wm 2>/dev/null || true" EXIT
        for i in {1..40}; do xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x" && break; sleep .25; done
        pulseaudio --start --exit-idle-time=-1 --log-target="file:$HOME/pulse.log"
        pactl info | grep -E "^Server Name: "
        result=0
        python3 -B -u /qa/component-capture-ab.py "$HOME/ab" || result=1
        python3 -B -u /qa/component-recorder.py "$HOME/recorder" || result=1
        exit "$result"
    '
fi
dest=/usr/local/lib/ming-os/ming-recorder
install -d "$dest"
cp -r /candidate/apps/ming-recorder/lib "$dest/"
cmp /candidate/apps/ming-recorder/lib/capture.py "$dest/lib/capture.py"
cmp /candidate/apps/ming-recorder/lib/screenshot.py "$dest/lib/screenshot.py"
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
test "$(cat /sys/fs/cgroup/memory.swap.max)" = 0
wd=$(mktemp -d /tmp/ming-recorder-qa.XXXXXX)
chmod 700 "$wd"
chown 65534:65534 "$wd"
exec setpriv --reuid=65534 --regid=65534 --clear-groups env -i \
  HOME="$wd" PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8 \
  XDG_RUNTIME_DIR="$wd/run" XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 GSK_RENDERER=cairo \
  NO_AT_BRIDGE=1 GTK_A11Y=none PYTHONDONTWRITEBYTECODE=1 \
  bash /qa/component-recorder.sh inner
