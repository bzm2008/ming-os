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
command -v wmctrl >>"$out/source.log"
wmctrl -m >>"$out/wm.log"
wmctrl -lx -p >>"$out/wm.log"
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

# Treat missing/instant feedback as INVALID, not green rendering.
 /usr/bin/python3 - "$out" <<'PY' | tee "$out/visibility-gate.log"
from pathlib import Path
import sys
p = Path(sys.argv[1])
pixels = []
events = {}
for line in (p/'map-and-roi.tsv').read_text().splitlines():
    fields=line.split('\t')
    if fields[0]=='roi':
        pixels.append((float(fields[1]), float(fields[2]), fields[4]))
    elif fields[0]=='event' and fields[4]=='1' and fields[2]=='19':
        events[fields[3]]=[float(fields[1]),None]
    elif fields[0]=='event' and fields[2]=='18' and fields[3] in events:
        if events[fields[3]][1] is None:
            events[fields[3]][1]=float(fields[1])
assert len(events)==2, f'INVALID: expected two feedback XIDs, saw {events}'
for xid,(start,end) in events.items():
    assert end is not None and end-start>0.2, f'INVALID: {xid} unmapped too soon'
    inside=[(a,b,v) for a,b,v in pixels if a>=start and b<=end]
    white=[x for x in inside if x[2]=='(247, 252, 250)']
    black=[x for x in inside if x[2]=='(0, 0, 0)']
    changes=[x for x in inside if x[2]!='(56, 103, 139)']
    around=[x for x in pixels if start-.03<=x[0]<=start+.05]
    print(xid,'map',start,'unmap',end,'firstNonDesktop',changes[:1],
          'firstIntended',white[:1],'whiteCount',len(white),'blackCount',len(black),
          'neighborSamples',around,flush=True)
    assert len(white)>=2, f'INVALID: {xid} intended feedback never visible for two samples'
print("VISIBLE_FEEDBACK_VALID")
PY
