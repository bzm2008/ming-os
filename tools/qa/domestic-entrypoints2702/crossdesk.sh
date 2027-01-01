#!/bin/bash
# An intentionally narrow Debian/amd64 lifecycle. Not the Ming OS ISO,
# systemd greeter behavior, online remote access, a session or update support.
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C
test -f /.dockerenv && test "$(id -u)" = 0 && test "$(dpkg --print-architecture)" = amd64
test -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" && test "$(find /sys/class/net -mindepth 1 -maxdepth 1 -printf '%f\n')" = lo
test ! -d /run/systemd/system && test -w /proof && test ! -e /proof/result.json
umask 022
mode=${1:-lifecycle}
[[ "$mode" == lifecycle || "$mode" == install-remove ]]
stage=artifact
installed=false
removed=false
gui=false
preserved=false
network=false
finish() {
    rc=$?
    python3 -IB - "$rc" "$stage" "$installed" "$removed" "$gui" "$preserved" "$network" "$mode" <<'PY'
import json, pathlib, re, sys
rc, stage, installed, removed, gui, preserved, network, mode = sys.argv[1:]
events = pathlib.Path("/home/mingcross/gui-report/events")
allowed = re.compile(r"(?:first|reopen):(?:launch-attempt|owned-visible-window|ordinary-close-left-process|ordinary-close-exited|unexpected-listener|no-owned-visible-window)")
# A vendor app has no write access to host data or proof. Export enum-shaped
# facts only, not product logs, session identifiers, files or credentials.
records = []
if events.is_file() and not events.is_symlink() and events.stat().st_size <= 1024:
    records = [line for line in events.read_text(errors="replace").splitlines() if allowed.fullmatch(line)]
r = dict(scope="disposable offline Debian 13 Docker; systemd not running", package="crossdesk",
         version="1.7.14-1-20261228", architecture="amd64", mode=mode, passed=rc == "0", stopped_at=stage,
         exact_apt_install=installed=="true", exact_apt_remove=removed=="true",
         two_native_menu_open_and_normal_exit=gui=="true", user_fixture_preserved=preserved=="true",
         startup_configuration_and_listener_baseline_unchanged=network=="true", events=records,
         online_remote_verified=False, greeter_service_verified=False,
         ming_os_store_verified=False, promote_to_installable=False)
pathlib.Path("/proof/result.json").write_text(json.dumps(r, ensure_ascii=False, indent=2)+"\n")
PY
    exit "$rc"
}
trap finish EXIT
pkg=/input/crossdesk.deb
desktop=/usr/share/applications/crossdesk.desktop
program=/usr/lib/crossdesk/crossdesk-bin
sha=8aa1ef4078267e4dfe9da4e4a4754ccf5473ffdfd276102b5121204767198c59
test "$(stat -c %s "$pkg")" = 25425612
printf '%s  %s\n' "$sha" "$pkg" | sha256sum --check --strict
test "$(dpkg-deb -f "$pkg" Package Version Architecture)" = $'Package: crossdesk\nVersion: 1.7.14-1-20261228\nArchitecture: amd64'
control="$(mktemp -d)"
dpkg-deb --control "$pkg" "$control"
test -z "$(find "$control" -mindepth 1 -type l -print)"
# Match the read-only review of the exact root-executed maintainer scripts.
printf '%s  %s\n' \
    4a18bac9837a5ee3d806252d898a5e823414b3eb5de318017ff02af97fd2e7d9 "$control/postinst" \
    e313ad3fc745b2921ceb836671a87af1310dfef388a1ba233d1698053b89c716 "$control/prerm" | sha256sum --check --strict
test -z "$(find "$control" -type f ! -name control ! -name md5sums ! -name postinst ! -name prerm -print)"

package_state() { dpkg-query -W -f='${binary:Package}\t${Version}\t${db:Status-Abbrev}\n' | sort; }
config_state() {
    # /usr/lib contains delivered unit templates. Recognize their presence,
    # while asserting no system enablement, user autostart or trusted source changes.
    for key in /etc/systemd/system /etc/xdg/autostart /etc/apt/sources.list.d /etc/apt/trusted.gpg.d /home/mingcross/.config/autostart; do
        [[ -d "$key" ]] || continue
        find "$key" -type f -print0 | sort -z | xargs -0r sha256sum
        find "$key" -type l -printf '%p => %l\n' | sort
    done
}
runuser -u mingcross -- mkdir -m700 /home/mingcross/Documents
printf 'Synthetic data stays after removal.\n' | runuser -u mingcross -- tee /home/mingcross/Documents/keep.txt >/dev/null
sample="$(sha256sum /home/mingcross/Documents/keep.txt)"
before="$(package_state)"
configuration="$(config_state)"
listeners="$(ss -H -lntup | sort)"
before_units="$(find /usr/lib/systemd/system -maxdepth 1 -name 'crossdesk*' -print)"
test -z "$before_units" && test ! -e "$desktop" && test ! -e "$program"
stage=install-plan
apt-get --simulate --no-download --no-install-recommends install "$pkg" > /tmp/install-plan
test "$(awk '/^Inst /{print $2}' /tmp/install-plan)" = crossdesk
test -z "$(grep -E '^Remv |^Purg ' /tmp/install-plan || :)"
stage=install
DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends install "$pkg"
test "$(dpkg-query -W -f='${Version}\t${Architecture}\t${db:Status-Abbrev}' crossdesk)" = $'1.7.14-1-20261228\tamd64\tii '
for entry in "$desktop" "$program" /usr/bin/crossdesk; do
    test -f "$entry" && test ! -L "$entry"
    test "$(dpkg-query -S "$entry")" = "crossdesk: $entry"
done
printf '%s  %s\n' \
    51628c757a15dcb5feb39859e16719f068a140d636427d68c6c92e6cbef78dfe "$desktop" \
    ca709e887a50968fe98be81499d25d84c53444fe8b3be9ecec999615e4eaed7c /usr/bin/crossdesk |
    sha256sum --check --strict
test -z "$(pgrep -x crossdesk-bin || :)"
test -f /usr/lib/systemd/system/crossdesk-x11-login@.service
test -f /usr/lib/systemd/system/crossdesk-x11-profile.socket
test "$configuration" = "$(config_state)" && test "$listeners" = "$(ss -H -lntup | sort)"
installed=true
stage=desktop-session
if [[ "$mode" == lifecycle ]] && runuser -u mingcross -- env -i HOME=/home/mingcross PATH=/usr/bin:/bin LANG=C.UTF-8 \
    timeout --kill-after=5s 65s dbus-run-session -- xvfb-run -a \
    -s '-screen 0 1366x768x24 -nolisten tcp' bash /qa/crossdesk-window.sh; then
    gui=true
fi
stage=exit-boundary
# If the program is still running, stop and report partial. Docker disposes
# the fixture; a forced cleanup is never counted as a normal user exit.
test -z "$(pgrep -x crossdesk-bin || :)"
test "$configuration" = "$(config_state)" && test "$listeners" = "$(ss -H -lntup | sort)"
stage=remove-plan
apt-get --simulate --no-download remove crossdesk > /tmp/remove-plan
test "$(awk '/^Remv /{print $2}' /tmp/remove-plan)" = crossdesk
test -z "$(grep -E '^Inst |^Purg ' /tmp/remove-plan || :)"
stage=remove
DEBIAN_FRONTEND=noninteractive apt-get -y --no-download remove crossdesk
test ! -e "$desktop" && test ! -e "$program" && test ! -e /usr/bin/crossdesk
test "$before" = "$(package_state)"
test -z "$(dpkg --audit)"
test "$(find /usr/lib/systemd/system -maxdepth 1 -name 'crossdesk*' -print)" = "$before_units"
removed=true
test "$sample" = "$(sha256sum /home/mingcross/Documents/keep.txt)"
preserved=true
test "$configuration" = "$(config_state)" && test "$listeners" = "$(ss -H -lntup | sort)"
test "$(find /sys/class/net -mindepth 1 -maxdepth 1 -printf '%f\n')" = lo
network=true
stage=review
[[ "$mode" != lifecycle || "$gui" == true ]]
stage=complete
