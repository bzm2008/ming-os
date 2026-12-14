#!/bin/bash
# Disposable CI account only. No desktop session or permission store is reused.
set -euo pipefail
out=${1:?evidence directory required}
test "$(id -un)" = ming-qa
test "$XDG_RUNTIME_DIR" = /home/ming-qa/run
test -z "${DISPLAY:-}"
export XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=sway
export XDG_CONFIG_HOME=$HOME/.config
export WLR_BACKENDS=headless WLR_HEADLESS_OUTPUTS=1 WLR_RENDERER=pixman
export WLR_LIBINPUT_NO_DEVICES=1
mkdir -p "$XDG_CONFIG_HOME"/{xdg-desktop-portal,xdg-desktop-portal-wlr}
cat > "$XDG_CONFIG_HOME/xdg-desktop-portal/sway-portals.conf" <<'EOF'
[preferred]
default=none
org.freedesktop.impl.portal.ScreenCast=wlr
EOF
# This is a real fullscreen chooser. It cannot auto-select the sole output.
cat > "$XDG_CONFIG_HOME/xdg-desktop-portal-wlr/sway" <<'EOF'
[screencast]
chooser_type=simple
chooser_cmd=slurp -f %o -or
EOF
printf '%s\n' 'xwayland disable' 'output HEADLESS-1 resolution 640x480' \
    'output HEADLESS-1 bg #a92222 solid_color' > "$HOME/sway-qa.conf"
pids=()
trap 'if (( ${#pids[@]} )); then kill "${pids[@]}" 2>/dev/null || :; fi' EXIT
sway -d -c "$HOME/sway-qa.conf" > "$out/sway.log" 2>&1 & pids+=("$!")
shopt -s nullglob
for i in {1..100}; do
    sockets=("$XDG_RUNTIME_DIR"/wayland-*)
    sways=("$XDG_RUNTIME_DIR"/sway-ipc.*.sock)
    if (( ${#sways[@]} )) && [[ -S ${sockets[0]:-} ]]; then break; fi
    kill -0 "${pids[0]}"
    sleep .1
done
[[ -S ${sockets[0]:-} && -S ${sways[0]:-} ]]
export WAYLAND_DISPLAY=${sockets[0]##*/} SWAYSOCK=${sways[0]}
dbus-update-activation-environment WAYLAND_DISPLAY XDG_CURRENT_DESKTOP XDG_SESSION_TYPE XDG_CONFIG_HOME
swaymsg -t get_outputs -r | tee "$out/outputs.json"
pipewire > "$out/pipewire.log" 2>&1 & pids+=("$!")
for i in {1..100}; do
    [[ -S "$XDG_RUNTIME_DIR/pipewire-0" ]] && break
    kill -0 "${pids[1]}"
    sleep .1
done
[[ -S "$XDG_RUNTIME_DIR/pipewire-0" ]]
backend=$(dpkg -L xdg-desktop-portal-wlr | grep -E '/xdg-desktop-portal-wlr$' | while read -r p; do [[ -f "$p" && -x "$p" ]] && printf '%s\n' "$p" || :; done)
frontend=$(dpkg -L xdg-desktop-portal | grep -E '/xdg-desktop-portal$' | while read -r p; do [[ -f "$p" && -x "$p" ]] && printf '%s\n' "$p" || :; done)
"$backend" -l DEBUG > "$out/portal-wlr.log" 2>&1 & pids+=("$!")
gdbus wait --session --timeout 10 org.freedesktop.impl.portal.desktop.wlr
"$frontend" -v > "$out/portal.log" 2>&1 & pids+=("$!")
gdbus wait --session --timeout 10 org.freedesktop.portal.Desktop
PYTHONPATH="$PWD/apps/ming-recorder" /usr/bin/python3 tools/qa/recorder-wayland-smoke.py "$out" | tee "$out/result.txt"
