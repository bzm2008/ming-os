#!/bin/bash
set -euo pipefail
test -f /.dockerenv && test "$(id -un)" = mingmarket && test "$(id -u)" != 0
test -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" && test -d /proof
cd /code
export MING_MARKET_GTK27=1 GSETTINGS_BACKEND=keyfile GTK_A11Y=none GDK_BACKEND=x11 GSK_RENDERER=cairo GDK_SCALE=1
unset GDK_DPI_SCALE
for screen in 1366x768-100 1920x1080-200; do
    export MING_MARKET_SCREEN=${screen%-*} MING_MARKET_TEXT=${screen##*-} MING_MARKET_OUTPUT="/proof/$screen"
    home=$(mktemp -d /tmp/domestic-market.XXXXXXXX)
    export HOME="$home" XDG_DATA_HOME="$home/data" XDG_CONFIG_HOME="$home/config" XDG_CACHE_HOME="$home/cache" \
        XDG_STATE_HOME="$home/state" XDG_RUNTIME_DIR="$home/runtime"
    mkdir -m700 "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_STATE_HOME" "$XDG_RUNTIME_DIR" "$MING_MARKET_OUTPUT"
    gsettings set org.gnome.desktop.interface text-scaling-factor "$((MING_MARKET_TEXT/100)).0"
    timeout --kill-after=5s 230s dbus-run-session -- xvfb-run -a \
        -s "-screen 0 ${MING_MARKET_SCREEN}x24 -dpi 96 -nolisten tcp" \
        python3 -IB -m unittest discover -s tests -p test_domestic_entrypoints_gtk2702.py 2>&1 | tee "$MING_MARKET_OUTPUT/process.log"
done
python3 -IB - <<'PY'
import json
from pathlib import Path
cases = ("1366x768-100", "1920x1080-200")
for screen in cases:
    r = json.loads(Path("/proof", screen, "result.json").read_bytes())
    assert r["functional_checks_passed"] and r["forbidden_calls_observed"] == 0
    assert set(r["details"]) == {"qwenwork", "qwenwork-web", "crossdesk", "tonghuashun-data"}
    assert len(r["queries"]) == 3
    assert all(not detail["actually_installed"] for detail in r["details"].values())
    print(screen, "3 genuine search inputs, 4 official-only actions, 0 installation/network calls")
PY
