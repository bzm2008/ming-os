#!/bin/bash
# Debian 13. Test in an isolated session with synthetic local content.
set -euo pipefail
source_dir=$(cd "$(dirname "$0")" && pwd -P)
output=${1:-${MING_UI_EVIDENCE_DIR:-}}
if [[ -n "$output" ]]; then
    mkdir -p "$output"
    export MING_UI_EVIDENCE_DIR="$(cd "$output" && pwd -P)"
fi
sandbox=$(mktemp -d "${TMPDIR:-/tmp}/ming-tools-test.XXXXXXXX")
trap 'python3 -I -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$sandbox"' EXIT
export HOME="$sandbox/home" XDG_RUNTIME_DIR="$sandbox/runtime" XDG_CONFIG_HOME="$sandbox/home/.config"
export XDG_CACHE_HOME="$HOME/.cache" XDG_DATA_HOME="$HOME/.local/share" XDG_STATE_HOME="$HOME/.local/state"
export GTK_A11Y=none GSK_RENDERER=cairo GDK_BACKEND=x11 LANG=C.UTF-8 GSETTINGS_BACKEND=memory
if locale -a | grep -iq '^zh_CN\.utf8$'; then export LANG=zh_CN.UTF-8; fi
install -d -m700 "$HOME" "$XDG_RUNTIME_DIR"
if command -v desktop-file-validate >/dev/null; then
    desktop-file-validate "$source_dir"/ming-*.desktop
fi
for resolution in 1024x768 1280x800; do
    xvfb-run -a -s "-screen 0 ${resolution}x24" dbus-run-session -- \
        /usr/bin/python3 -B -I "$source_dir/smoke.py" "$sandbox" "$resolution"
done
