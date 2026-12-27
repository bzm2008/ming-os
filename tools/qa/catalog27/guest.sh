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
# The environment and home are newly created; no host display, audio, keyring or account.
set +e
timeout --kill-after=5s 95s runuser -u catalogfixture -- env -i \
  HOME=/home/catalogfixture USER=catalogfixture LOGNAME=catalogfixture PATH=/usr/bin:/bin \
  LANG=C.UTF-8 XDG_RUNTIME_DIR=/tmp/catalog-runtime XDG_SESSION_TYPE=x11 \
  QT_QPA_PLATFORM=xcb QT_QUICK_BACKEND=software LIBGL_ALWAYS_SOFTWARE=1 \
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
