#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == inner ]]; then
    test "$(id -u)" = 65534
    install -d -m700 "$XDG_RUNTIME_DIR" "$HOME/.config"
    printf '%s\n' '[Default Applications]' 'inode/directory=ming-files.desktop;' > "$HOME/.config/mimeapps.list"
    exec dbus-run-session -- xvfb-run -a -s '-screen 0 1280x900x24 -nolisten tcp' bash -ceu '
        openbox >/tmp/ming-qa-openbox.log 2>&1 &
        wm=$!
        trap "kill $wm 2>/dev/null || true" EXIT
        for i in {1..40}; do xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x" && break; sleep .25; done
        python3 -B -u /qa/component-utilities.py
    '
fi
src=/candidate
lib=/usr/local/lib/ming-os
share=/usr/share/applications
install -d "$lib/ming-calculator" "$share"
install -m644 "$src"/apps/ming-calculator/{main.py,calculator.py,style.css} "$lib/ming-calculator/"
install -m644 "$src"/assets/{ming-files.py,ming-files-model.py,ming-ui-tokens.py} "$lib/"
install -m644 "$src/apps/ming-calculator/ming-calculator.desktop" "$share/"
awk "/^    cat > \/usr\/local\/bin\/ming-files << 'MINGFILESWRAPPER'/ {on=1;next} /^MINGFILESWRAPPER$/ {on=0} on" "$src/modules/03_desktop.sh" > /usr/local/bin/ming-files
awk "/^    cat > \/usr\/share\/applications\/ming-files.desktop << 'MINGFILESDESKTOP'/ {on=1;next} /^MINGFILESDESKTOP$/ {on=0} on" "$src/modules/03_desktop.sh" > "$share/ming-files.desktop"
test "$(head -1 /usr/local/bin/ming-files)" = '#!/usr/bin/env bash'
grep -Fx 'Exec=/usr/local/bin/ming-files %U' "$share/ming-files.desktop"
chmod 755 /usr/local/bin/ming-files
update-desktop-database "$share"
for f in main.py calculator.py style.css; do cmp "$src/apps/ming-calculator/$f" "$lib/ming-calculator/$f"; done
cmp "$src"/assets/ming-files.py "$lib/ming-files.py"
cat /sys/fs/cgroup/memory.max
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
wd=$(mktemp -d /tmp/ming-ui-qa.XXXXXX)
chmod 700 "$wd"
chown 65534:65534 "$wd"
exec setpriv --reuid=65534 --regid=65534 --clear-groups env -i \
  HOME="$wd" PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8 \
  XDG_RUNTIME_DIR="$wd/run" XDG_SESSION_TYPE=x11 GDK_BACKEND=x11 GSK_RENDERER=cairo \
  NO_AT_BRIDGE=1 GTK_A11Y=none PYTHONDONTWRITEBYTECODE=1 \
  bash /qa/component-utilities.sh inner
