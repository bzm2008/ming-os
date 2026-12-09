#!/usr/bin/env bash
set -euo pipefail
test "$(id -u)" = 0
test "$(sed -n 's/^VERSION_CODENAME=//p' /etc/os-release)" = trixie
test "$(cat /sys/fs/cgroup/memory.max)" = 4294967296
# Requires the outer runner's network-isolated disposable container, not a host.
test "$(ls -1 /sys/class/net)" = lo
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
work=$(mktemp -d /tmp/ming-checksum-qa.XXXXXX)
chmod 0711 "$work"
install -d -m700 -o65534 -g65534 "$work/home"
src=/candidate/apps/ming-checksum
test -f "$src/core.py"
(cd "$src"; python3 -B -m unittest -q test_core.py)
bash "$src/build-deb.sh" "$work"
deb="$work/ming-checksum_0.1.0_all.deb"
test "$(dpkg-deb -f "$deb" Package)" = ming-checksum
test "$(dpkg-deb -f "$deb" Version)" = 0.1.0
if dpkg-query -W ming-checksum >/dev/null 2>&1; then exit 1; fi
dpkg -i "$deb"
test "$(dpkg-query -W -f '${Status}' ming-checksum)" = 'install ok installed'
cmp "$src/app.py" /usr/share/ming-checksum/app.py
cmp "$src/core.py" /usr/share/ming-checksum/core.py
cmp "$src/ming-checksum.desktop" /usr/share/applications/ming-checksum.desktop
desktop-file-validate /usr/share/applications/ming-checksum.desktop
update-desktop-database /usr/share/applications
echo MING_QA_CHECKSUM_DPKG_INSTALLED
src=/candidate
lib=/usr/local/lib/ming-os
share=/usr/share/applications
install -d "$lib" "$share" /usr/local/bin
install -m644 "$src"/assets/{ming-files.py,ming-files-model.py,ming-ui-tokens.py} "$lib/"
awk "/^    cat > \/usr\/local\/bin\/ming-files << 'MINGFILESWRAPPER'/ {on=1;next} /^MINGFILESWRAPPER$/ {on=0} on" "$src/modules/03_desktop.sh" > /usr/local/bin/ming-files
awk "/^    cat > \/usr\/share\/applications\/ming-files.desktop << 'MINGFILESDESKTOP'/ {on=1;next} /^MINGFILESDESKTOP$/ {on=0} on" "$src/modules/03_desktop.sh" > "$share/ming-files.desktop"
test "$(head -1 /usr/local/bin/ming-files)" = '#!/usr/bin/env bash'
grep -Fx 'Exec=/usr/local/bin/ming-files %U' "$share/ming-files.desktop"
chmod 755 /usr/local/bin/ming-files
cmp "$src"/assets/ming-files.py "$lib/ming-files.py"
desktop-file-validate "$share/ming-files.desktop"
update-desktop-database "$share"
as_user() {
    setpriv --reuid=65534 --regid=65534 --clear-groups env -i HOME="$work/home"       XDG_RUNTIME_DIR="$work/home/run" XDG_SESSION_TYPE=x11 GDK_BACKEND=x11       LANG=C.UTF-8 LC_ALL=C.UTF-8 GTK_A11Y=atspi PYTHONDONTWRITEBYTECODE=1       GSK_RENDERER=cairo PATH=/usr/local/bin:/usr/bin:/bin "$@"
}
as_user mkdir -m700 "$work/home/run"
set +e
as_user dbus-run-session -- xvfb-run -a -s '-screen 0 1920x1080x24 -nolisten tcp' bash -ceu '
    openbox >/tmp/ming-checksum-openbox.log 2>&1 &
    wm=$!
    trap "kill $wm 2>/dev/null || true" EXIT
    for i in {1..40}; do
        xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x" && break
        sleep .25
    done
    xprop -root _NET_SUPPORTING_WM_CHECK | grep -q "0x"
    gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus --method org.a11y.Bus.GetAddress >/dev/null
    python3 -B -u /qa/check-ming-files-drag.py
'
result=$?
set -e
dpkg --purge ming-checksum
for owned in /usr/bin/ming-checksum /usr/share/applications/ming-checksum.desktop   /usr/share/ming-checksum/app.py /usr/share/ming-checksum/core.py   /usr/share/icons/hicolor/scalable/apps/ming-checksum.svg; do test ! -e "$owned"; done
update-desktop-database /usr/share/applications
as_user dbus-run-session -- python3 -B -c 'from gi.repository import Gio; assert all(a.get_id() != "ming-checksum.desktop" for a in Gio.AppInfo.get_all())'
echo MING_QA_CHECKSUM_DPKG_REMOVED
exit "$result"
