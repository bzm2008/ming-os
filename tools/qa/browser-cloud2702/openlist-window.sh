#!/usr/bin/env bash
set -Eeuo pipefail
trap 'printf "window stopped on line %s\n" "$LINENO" >&2' ERR
test "$(id -un)" = mingmarket
test -n "${DISPLAY:-}" && test -z "${WAYLAND_DISPLAY:-}"
test -z "${WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS:-}"
test "$(find /sys/class/net -mindepth 1 -maxdepth 1 -printf '%f\n')" = lo

# Exercise the package's actual desktop action, never a custom argument or a
# sandbox bypass. Interact with no vendor content or account permissions.
app_pids() {
    for link in /proc/[0-9]*/exe; do
        if test "$(readlink "$link" 2>/dev/null || :)" = /usr/bin/openlist-desktop; then
            pid="${link%/exe}"; printf '%s\n' "${pid#/proc/}"
        fi
    done
}
cleanup() {
    while read -r app; do
        test -n "$app" && kill -TERM "$app" 2>/dev/null || :
    done <<< "$(app_pids)"
    for ((try=0;try<30;try++)); do
        test -n "$(app_pids)" || break
        sleep 0.1
    done
}
trap cleanup EXIT
gtk-launch OpenList-Desktop
for ((try=0;try<20;try++)); do
    test -z "$(app_pids)" || break
    sleep 0.2
done
pid="$(app_pids)"
[[ "$pid" =~ ^[0-9]+$ ]]
test "$(readlink -f "/proc/$pid/exe")" = /usr/bin/openlist-desktop
windows="$(timeout 15s xdotool search --sync --onlyvisible --pid "$pid")"
window="${windows%%$'\n'*}"
test -n "$window"
test "$(xdotool getwindowpid "$window")" = "$pid"
for ((i=0;i<5;i++)); do
    xdotool getwindowgeometry "$window" | grep -Eq 'Geometry: [2-9][0-9]{2,}x[2-9][0-9]{2,}'
    test "$(readlink -f "/proc/$pid/exe")" = /usr/bin/openlist-desktop
    test -z "$(pgrep -f '^(/usr/bin/)?openlist( |$)' || :)"
    sleep 0.2
done
# Do not accept a window while its WebKit child has weakened restrictions.
# Identify the fresh web process by process tree from the native desktop app.
python3 -IB - "$pid" <<'PY'
import pathlib, sys
root = int(sys.argv[1])
processes = {}
for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
    try:
        text = stat.read_text()
        name, tail = text[text.find("(")+1:].rsplit(")", 1)
        processes[int(stat.parent.name)] = (name, int(tail.split()[1]))
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        pass
def descend(pid, seen):
    for child, (_, parent) in processes.items():
        if parent == pid and child not in seen:
            seen.add(child)
            descend(child, seen)
children = set()
descend(root, children)
renderers = [p for p in sorted(children) if processes[p][0].lower().startswith(("webkitweb", "webkit web"))]
assert renderers, "no actual WebKit web process for the visible window"
for pid in renderers:
    status = dict(line.split(":",1) for line in pathlib.Path("/proc",str(pid),"status").read_text().splitlines() if ":" in line)
    assert status["NoNewPrivs"].strip()=="1" and status["Seccomp"].strip()=="2"
print("Verified visible publisher window and filtered WebKit children:", len(renderers))
PY
cleanup
trap - EXIT
test -z "$(app_pids)"
