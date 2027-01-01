#!/bin/bash
set -euo pipefail
if [[ ! -f /.dockerenv || "$(id -u)" == 0 || "$(id -un)" != mingmarket || -n ${DISPLAY:-} ||
      -n ${WAYLAND_DISPLAY:-} || ! -d /proof ]]; then
    echo 'Disposable nonroot Debian Xvfb lab required' >&2
    exit 1
fi
cd /code
pattern="${1:-test_ecosystem_market_gtk2702.py}"
case "$pattern" in
    test_ecosystem_market_gtk2702.py|test_ecosystem_holds_gtk2702.py) ;;
    *) echo "Unrecognized bounded test selection" >&2; exit 1 ;;
esac
export MING_MARKET_GTK27=1 GSETTINGS_BACKEND=keyfile GTK_A11Y=none GDK_BACKEND=x11 GSK_RENDERER=cairo GDK_SCALE=1
unset GDK_DPI_SCALE
dpkg-query -W python3-gi libgtk-4-1 libadwaita-1-0 libpango-1.0-0 fonts-noto-cjk > /proof/packages.txt
failed=0
for sample in 1366x768-100 1920x1080-200; do
    export MING_MARKET_SCREEN=${sample%-*} MING_MARKET_TEXT=${sample##*-}
    export MING_MARKET_OUTPUT="/proof/$sample"
    mkdir "$MING_MARKET_OUTPUT"
    home=$(mktemp -d /tmp/ecosystem-market27.XXXXXXXX)
    export HOME="$home" XDG_DATA_HOME="$home/data" XDG_CONFIG_HOME="$home/config" XDG_CACHE_HOME="$home/cache" \
           XDG_STATE_HOME="$home/state" XDG_RUNTIME_DIR="$home/runtime"
    mkdir -m700 "$XDG_DATA_HOME" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_STATE_HOME" "$XDG_RUNTIME_DIR"
    scale=1.0
    [[ "$MING_MARKET_TEXT" == 100 ]] || scale=2.0
    gsettings set org.gnome.desktop.interface text-scaling-factor "$scale"
    timeout --kill-after=5s 260s dbus-run-session -- xvfb-run -a \
        -s "-screen 0 ${MING_MARKET_SCREEN}x24 -dpi 96 -nolisten tcp" \
        python3 -IB -m unittest discover -s tests -p "$pattern" > "$MING_MARKET_OUTPUT/process.log" 2>&1 || failed=1
    rm -rf -- "$home"
done
exit "$failed"
