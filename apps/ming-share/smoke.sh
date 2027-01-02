#!/bin/bash
# Debian 13 only. Isolate desktop, bus, runtime and all synthetic files.
set -euo pipefail
source_dir=$(cd "$(dirname "$0")" && pwd -P)
output=${1:-${MING_UI_EVIDENCE_DIR:-}}
if [[ -n "$output" ]]; then
    mkdir -p "$output"
    export MING_UI_EVIDENCE_DIR="$(cd "$output" && pwd -P)"
fi
sandbox=$(mktemp -d "${TMPDIR:-/tmp}/ming-share-test.XXXXXXXX")
trap 'python3 -I -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$sandbox"' EXIT
export HOME="$sandbox/home" TMPDIR="$sandbox/tmp" XDG_RUNTIME_DIR="$sandbox/runtime"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache"
export XDG_DATA_HOME="$HOME/.local/share" XDG_STATE_HOME="$HOME/.local/state"
export GTK_A11Y=none GSK_RENDERER=cairo GDK_BACKEND=x11 LANG=C.UTF-8 GSETTINGS_BACKEND=memory
install -d -m700 "$HOME" "$XDG_RUNTIME_DIR" "$TMPDIR"
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$source_dir/ming-share.desktop"
fi
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' dbus-run-session -- \
    /usr/bin/python3 -B -I "$source_dir/smoke.py" "$sandbox"
