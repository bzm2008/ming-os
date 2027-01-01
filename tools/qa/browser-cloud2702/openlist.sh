#!/usr/bin/env bash
# Fixed OpenList 0.9.1 Debian laboratory. Nothing is installed on the host.
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C
test -f /.dockerenv && test "$(id -u)" = 0 && test "$(dpkg --print-architecture)" = amd64
test -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}"
test "$(find /sys/class/net -mindepth 1 -maxdepth 1 -printf '%f\n')" = lo
test -w /proof && test ! -e /proof/openlist-result.json
# The host owns the private proof directory. Only public QA facts are written.
umask 022
exec > >(tee /proof/lab.log) 2>&1
trap 'printf "lab stopped on line %s\n" "$LINENO" >&2' ERR
pkg=/input/OpenList-Desktop_0.9.1_amd64.deb
id=open-list-desktop
version=0.9.1
desktop=/usr/share/applications/OpenList-Desktop.desktop
program=/usr/bin/openlist-desktop
printf '%s  %s\n' d9591b8c2970a8ad5c2ae1d50873545b260ccba1ac47fbc5ad1972d038242534 "$pkg" |
    sha256sum --check --strict
test "$(stat -c %s "$pkg")" = 52863000
test "$(dpkg-deb -f "$pkg" Package)" = "$id"
test "$(dpkg-deb -f "$pkg" Version)" = "$version"
test "$(dpkg-deb -f "$pkg" Architecture)" = amd64
control="$(mktemp -d)"
dpkg-deb --control "$pkg" "$control"
test "$(find "$control" -mindepth 1 -maxdepth 1 -type f -printf '%f\n' | sort)" = $'control\nmd5sums'
test "$(find "$control" -mindepth 1 -type l | wc -l)" = 0
test -s /etc/ssl/certs/ca-certificates.crt
dpkg-query -W ca-certificates openssl libayatana-appindicator3-1 libwebkit2gtk-4.1-0 libgtk-3-0t64     > /proof/debian-dependencies.tsv
baseline="$(dpkg-query -W -f='${binary:Package}\t${Version}\t${db:Status-Abbrev}\n' | sort)"
test -z "$(dpkg-query -W "$id" 2>/dev/null || :)"
test -z "$(command -v openlist || :)"
test ! -e "$desktop"
test ! -e "$program"
runuser -u mingmarket -- mkdir -m 700 /home/mingmarket/Documents
printf '%s\n' 'Ming OS QA fixture, no user data.' |
    runuser -u mingmarket -- tee /home/mingmarket/Documents/keep.txt >/dev/null
marker="$(sha256sum /home/mingmarket/Documents/keep.txt)"
snapshot() {
    for key in /etc/apt/sources.list.d /etc/apt/trusted.gpg.d /etc/xdg/autostart /etc/systemd/system /usr/lib/systemd/system; do
        if test -d "$key"; then
            find "$key" -type f -print0 | sort -z | xargs -0r sha256sum
            find "$key" -type l -printf '%p => %l\n' | sort
        fi
    done
}
before="$(snapshot)"
listeners="$(ss -H -ltunp | sort)"
apt-get --simulate --no-download --no-install-recommends install "$pkg" > /proof/install-simulation.txt
test "$(awk '/^Inst /{print $2}' /proof/install-simulation.txt)" = "$id"
test -z "$(grep -E '^Remv |^Purg ' /proof/install-simulation.txt || :)"
# apt --no-download suppresses even its local file acquire worker. The network
# namespace has already been checked and only this exact local package is in the plan.
DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends install "$pkg"
test "$(dpkg-query -W -f='${Version}\t${Architecture}\t${db:Status-Abbrev}' "$id")" = $'0.9.1\tamd64\tii '
test "$(dpkg-query -S "$desktop")" = "$id: $desktop"
test "$(dpkg-query -S "$program")" = "$id: $program"
test "$(stat -c '%u:%g:%a:%h' "$desktop")" = '0:0:644:1'
test "$(stat -c '%u:%g:%a:%h' "$program")" = '0:0:755:1'
test "$(realpath "$desktop")" = "$desktop"
test "$(realpath "$program")" = "$program"
printf '%s  %s\n' 4e62418bbbae31a6156a242ff61132279dfb4d6f56df09d57f764b2c6c2c2c03 "$desktop"     618534866bd183d9893202257eb30df65651dd44a014661a8b8627ad566c0236 "$program" |
    sha256sum --check --strict
test "$before" = "$(snapshot)"
test "$listeners" = "$(ss -H -ltunp | sort)"
test -z "$(pgrep -f '^(/usr/bin/)?openlist( |$)' || :)"
test -z "$(pgrep -f '^(/usr/bin/)?openlist-desktop( |$)' || :)"
printf '%s\n' 'report: exact package and launcher installed, no new listener'
launch=0
if runuser -u mingmarket -- env -i HOME=/home/mingmarket PATH=/usr/bin:/bin LANG=C.UTF-8     timeout --kill-after=5s 50s dbus-run-session -- xvfb-run -a       -s '-screen 0 1366x768x24 -nolisten tcp' bash /qa/openlist-window.sh; then
    launch=1
fi
# Never continue to other app actions after a safety problem. No network service
# or browser session is started. The disposable mount includes no user data.
test "$listeners" = "$(ss -H -ltunp | sort)"
test -z "$(pgrep -f '^(/usr/bin/)?openlist( |$)' || :)"
test -z "$(pgrep -f '^(/usr/bin/)?openlist-desktop( |$)' || :)"
apt-get --simulate --no-download remove "$id" > /proof/remove-simulation.txt
test "$(awk '/^Remv /{print $2}' /proof/remove-simulation.txt)" = "$id"
test -z "$(grep -E '^Inst |^Purg ' /proof/remove-simulation.txt || :)"
DEBIAN_FRONTEND=noninteractive apt-get -y --no-download remove "$id"
test ! -e "$desktop" && test ! -e "$program" && test ! -e /usr/bin/openlist
test "$baseline" = "$(dpkg-query -W -f='${binary:Package}\t${Version}\t${db:Status-Abbrev}\n' | sort)"
test "$before" = "$(snapshot)"
test "$marker" = "$(sha256sum /home/mingmarket/Documents/keep.txt)"
test ! -e /home/mingmarket/.local/share/applications/OpenList-Desktop.desktop
test ! -e /home/mingmarket/.config/autostart/OpenList-Desktop.desktop
test "$(find /sys/class/net -mindepth 1 -maxdepth 1 -printf '%f\n')" = lo
python3 -IB - "$launch" <<'PY'
import json, pathlib, sys
report = dict(package="open-list-desktop", version="0.9.1", architecture="amd64",
    debian="13", no_external_network=True, apt_install=True, apt_remove=True,
    verified_launcher_sha256=True, root_service_state_unchanged=True,
    no_listening_process=True, home_fixture_preserved=True, displayed=sys.argv[1]=="1",
    release_store_verified=False, auth_or_cloud_verified=False, store_hold_retained=True)
pathlib.Path("/proof/openlist-result.json").write_text(json.dumps(report, indent=2)+"\n")
PY
test "$launch" = 1
