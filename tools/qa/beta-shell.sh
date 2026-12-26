#!/bin/bash
# The caller is a disposable non-root desktop user inside Debian CI.
set -euo pipefail
[[ -f /.dockerenv && $EUID != 0 && ${MING_DISPOSABLE_X11:-} == 1 && -z ${DISPLAY:-} ]]
export GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none
export PYTHONDONTWRITEBYTECODE=1 MING_SESSION_DISABLE_POWER_SYSCALL=1
root=${MING_UI_EVIDENCE_DIR:?}
failed=0
for dim in 1024x768 1280x800; do
    mkdir -p "$root/$dim"
    MING_UI_EVIDENCE_DIR="$root/$dim" xvfb-run -a -s "-screen 0 ${dim}x24" dbus-run-session -- \
        bash -ec 'ming-wm & wm=$!; trap "kill $wm 2>/dev/null || true" EXIT; sleep 1; python3 desktop/shell/tests/desktop_grid27.py' || failed=1
done
python3 desktop/shell/tests/fullscreen27.py || failed=1
python3 desktop/shell/tests/clipboard27.py || failed=1
python3 desktop/shell/tests/search27.py || failed=1
xvfb-run -a -s '-screen 0 1024x768x24' dbus-run-session -- python3 -B -m unittest discover -s tests -p 'test_ming_search*.py' || failed=1
xvfb-run -a -s '-screen 0 1024x768x24' dbus-run-session -- python3 -B -m unittest discover -s tests -p 'test_update_inbox*.py' || failed=1
exit "$failed"
