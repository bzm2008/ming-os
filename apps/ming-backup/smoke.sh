#!/bin/bash
# Isolated native Debian smoke. No host profile, service or actual removable media.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd -P)
out=${1:-${MING_UI_EVIDENCE_DIR:-}}
if [[ -n "$out" ]]; then
    mkdir -p "$out"
    export MING_UI_EVIDENCE_DIR="$(cd "$out" && pwd -P)"
fi
sandbox=$(mktemp -d "${TMPDIR:-/tmp}/ming-backup-test.XXXXXXXX")
trap 'python3 -I -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$sandbox"' EXIT
export HOME="$sandbox/home" XDG_RUNTIME_DIR="$sandbox/runtime"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache"
export XDG_DATA_HOME="$HOME/.local/share" XDG_STATE_HOME="$HOME/.local/state"
export GTK_A11Y=none GSK_RENDERER=cairo GDK_BACKEND=x11 LANG=C.UTF-8 GSETTINGS_BACKEND=memory
install -d -m700 "$HOME" "$XDG_RUNTIME_DIR"
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$here/ming-backup.desktop" "$here/ming-migrate.desktop"
fi
xvfb-run -a -s '-screen 0 1024x768x24' dbus-run-session -- \
    /usr/bin/python3 -B -I "$here/smoke.py" "$sandbox"
