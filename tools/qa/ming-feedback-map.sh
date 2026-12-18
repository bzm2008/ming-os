#!/bin/bash
set -Eeuo pipefail
out=$1
# Exact packaged launcher match, not a claim that this is the installed VM:
printf '%s  %s\n' f4bc177e672c150846ac03b25955378265953aea64b6367d3993f025e278008d assets/ming-launch.py | sha256sum -c | tee "$out/source.log"
dpkg-query -W libgtk-4-1 xvfb python3-xlib >>"$out/source.log"
unset GSK_RENDERER
/usr/bin/python3 tools/qa/ming-feedback-map-observer.py "$out" >"$out/map-and-roi.tsv" &
observer=$!
trap 'kill "$observer" 2>/dev/null || true' EXIT
for i in {1..30}; do
    [[ -e "$out/observer.ready" ]] && break
    sleep .05
done
test -f "$out/observer.ready"
/usr/bin/python3 tools/qa/ming-feedback-map-fixture.py assets/ming-launch.py >"$out/fixture.log" 2>&1
wait "$observer"
