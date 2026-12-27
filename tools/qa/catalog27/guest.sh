#!/bin/bash
set -euo pipefail
test "$(dpkg --print-architecture)" = amd64
test -n "$PACKAGE"
desktop="/usr/share/applications/$PACKAGE.desktop"
version=$(dpkg-query -W -f='${Version}' "$PACKAGE")
arch=$(dpkg-query -W -f='${Architecture}' "$PACKAGE")
candidate=$(apt-cache policy "$PACKAGE" | awk '/Candidate:/ {print $2}')
status=$(dpkg-query -W -f='${db:Status-Status}' "$PACKAGE")
owned=false
if dpkg-query -L "$PACKAGE" | grep -Fx "$desktop" >/dev/null && test -f "$desktop"; then
  owned=true
fi
install -d -m700 -o catalogfixture -g catalogfixture /tmp/catalog-runtime
install -d -m700 -o catalogfixture -g catalogfixture /evidence
# These are container-private buses with normal Debian policy. No host sockets.
install -d -m755 /run/dbus
if ! test -s /etc/machine-id; then
  dbus-uuidgen > /etc/machine-id
fi
dbus-uuidgen --ensure=/etc/machine-id
dbus-daemon --system --fork
# The environment and home are newly created; no host display, audio, keyring or account.
set +e
timeout --kill-after=5s 95s runuser -u catalogfixture -- env -i \
  HOME=/home/catalogfixture USER=catalogfixture LOGNAME=catalogfixture PATH=/usr/bin:/bin \
  LANG=zh_CN.UTF-8 XDG_RUNTIME_DIR=/tmp/catalog-runtime XDG_SESSION_TYPE=x11 \
  XDG_CURRENT_DESKTOP=Ming XDG_SESSION_DESKTOP=ming DESKTOP_SESSION=ming \
  LIBGL_ALWAYS_SOFTWARE=1 \
  xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' \
  dbus-run-session -- python3 /opt/catalog/session.py "$PACKAGE" "$desktop" /evidence
session_rc=$?
set -e
# Terminate leftover processes of this disposable UID before package removal.
pkill -u 10001 2>/dev/null || true
removed=false
if DEBIAN_FRONTEND=noninteractive apt-get purge -yq --no-download "$PACKAGE"; then
  after=$(dpkg-query -W -f='${db:Status-Status}' "$PACKAGE" 2>/dev/null || true)
  if [[ -z "$after" || "$after" == not-installed ]] && ! test -e "$desktop"; then
    removed=true
  fi
fi
python3 - "$PACKAGE" "$version" "$arch" "$candidate" "$status" "$owned" "$session_rc" "$removed" <<'PY'
import json
import pathlib
import subprocess
import sys

package, version, arch, candidate, status, owned, session_rc, removed = sys.argv[1:]
evidence = pathlib.Path("/evidence")
try:
    session = json.loads((evidence / "session.json").read_text())
except (OSError, ValueError):
    session = {"launch_passed": False, "stage": "session-report-unavailable"}
result = {
    "package": package,
    "version": version,
    "architecture": arch,
    "signed_apt_candidate": candidate,
    "apt_sources": ["Debian trixie", "Debian trixie-updates", "Debian trixie-security"],
    "apt_install_passed": status == "installed" and version == candidate and arch == "amd64",
    "owned_catalog_desktop_entry": owned == "true",
    "session_exit_code": int(session_rc),
    "session": session,
    "runtime_dependency_versions": {
        name: subprocess.run(
            ["dpkg-query", "-W", "-f=${Version}", name],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
            check=False,
        ).stdout.strip()
        for name in (
            "libdtkcore5", "libdtkgui5", "libdtkwidget5", "qt5dxcb-plugin",
            "libqt5core5t64", "libqt5gui5t64", "fonts-noto-cjk", "locales",
            "dbus", "libgl1-mesa-dri", "gstreamer1.0-plugins-base",
        )
    },
    "package_removal_passed": removed == "true",
}
result["passed"] = (
    result["apt_install_passed"] and result["owned_catalog_desktop_entry"]
    and result["session_exit_code"] == 0 and session.get("launch_passed") is True
    and result["package_removal_passed"]
)
(evidence / "report.json").write_text(json.dumps(result, indent=2) + "\n")
sys.exit(0 if result["passed"] else 1)
PY
