#!/bin/bash
set -Eeuo pipefail
out=$1
export XDG_RUNTIME_DIR="$(mktemp -d)"
chmod 700 "$XDG_RUNTIME_DIR"
mkdir -p "$HOME/.local/share/applications"
cat >"$HOME/.local/share/applications/ming-store-fixture.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Ming Store fixture
Exec=/usr/bin/sleep 8
Icon=application-x-executable
Terminal=false
EOF
printf '%s  %s\n' f4bc177e672c150846ac03b25955378265953aea64b6367d3993f025e278008d assets/ming-launch.py | sha256sum -c | tee "$out/source.log"
dpkg-query -W libgtk-4-1 xvfb xfwm4 >>"$out/source.log"
unset GSK_RENDERER
export MING_REDUCED_MOTION=1
xfwm4 --compositor=off >"$out/xfwm.log" 2>&1 &
wm=$!
trap 'kill "$wm" "${broker:-}" "${observer:-}" 2>/dev/null || true' EXIT
for i in {1..40}; do
    xprop -root _NET_SUPPORTING_WM_CHECK | grep -Eq '0x[1-9a-f]' && break
    sleep .1
done
xprop -root _NET_SUPPORTING_WM_CHECK | grep -E '0x[1-9a-f]' | tee "$out/wm.log"
xsetroot -solid '#38678B'
/usr/bin/python3 tools/qa/ming-feedback-xfwm-observer.py "$out" >"$out/map-and-roi.tsv" &
observer=$!
for i in {1..30}; do [[ -e "$out/observer.ready" ]] && break; sleep .05; done
test -f "$out/observer.ready"
 /usr/bin/python3 tools/qa/ming-feedback-xfwm-fixture.py assets/ming-launch.py >"$out/broker.log" 2>&1 &
broker=$!
for i in {1..40}; do
    find "$XDG_RUNTIME_DIR" -type s -name '*launch*' | grep -q . && break
    sleep .1
done
kill -0 "$broker"
/usr/bin/python3 tools/qa/ming-feedback-xfwm-fixture.py assets/ming-launch.py "$HOME/.local/share/applications/ming-store-fixture.desktop" | tee "$out/ipc.log"
sleep 5
kill -0 "$broker"
/usr/bin/python3 tools/qa/ming-feedback-xfwm-fixture.py assets/ming-launch.py "$HOME/.local/share/applications/ming-store-fixture.desktop" | tee -a "$out/ipc.log"
wait "$observer"
test "$(grep -c '^BEFORE_MAP' "$out/broker.log")" -eq 2
