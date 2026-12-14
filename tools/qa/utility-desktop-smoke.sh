#!/bin/bash
# Disposable Debian graphical QA; this is not a full Ming OS boot.
set -euo pipefail
[[ $(id -un) == ming-utility-qa && $HOME == /home/ming-utility-qa ]]
out=${1:?output directory}
[[ $(cat /sys/fs/cgroup/memory.max) == 4294967296 ]]
echo UTILITY_DEBIAN_CONTAINER_MEMORY_LIMIT=4294967296
cd "$HOME"
mkdir -p "$HOME/qa-folder/subfolder"
printf 'Ming utility smoke\n' > "$HOME/qa-folder/fixture.txt"

xfwm4 --compositor=off > "$out/xfwm.log" 2>&1 &
wm=$!
trap 'kill "$wm" 2>/dev/null || :' EXIT
for _ in {1..50}; do
  if xprop -root _NET_SUPPORTING_WM_CHECK | grep -q 'window id #'; then break; fi
  sleep .1
done
xprop -root _NET_SUPPORTING_WM_CHECK | grep 'window id #'

# Invoke the installed XDG entries instead of Python from the source checkout.
gio launch /usr/share/applications/ming-calculator.desktop
calc=$(timeout 20 xdotool search --sync --onlyvisible --name '^铭算计算器$' | head -n1)
xdotool windowactivate --sync "$calc"
test_calc() {
  local expr=$1 expected=$2
  xdotool key --clearmodifiers ctrl+l
  xdotool type --clearmodifiers --delay 45 "$expr"
  xdotool key --clearmodifiers Return
  sleep .3
  xdotool key --clearmodifiers ctrl+a ctrl+c
  [[ $(timeout 4 xclip -o -selection clipboard) == "$expected" ]]
  xdotool key --clearmodifiers Right
}
test_calc '0.1+0.2' '0.3'
test_calc '(12+8)*25%' '5'
unset G_DEBUG
scrot -o "$out/calculator.png"
echo UTILITY_CALCULATOR_INSTALLED_XDG_KEYBOARD_OK

gio mime inode/directory | grep -E '^Default application .*: ming-files[.]desktop$'
gio open "$HOME/qa-folder"
files=$(timeout 20 xdotool search --sync --onlyvisible --name '^Ming 文件$' | head -n1)
fp=$(xdotool getwindowpid "$files")
tr '\0' '\n' < "/proc/$fp/cmdline" | grep -Fx /usr/local/lib/ming-os/ming-files.py
tr '\0' '\n' < "/proc/$fp/cmdline" | grep -F "$HOME/qa-folder"
xdotool windowactivate --sync "$files"
xdotool key --clearmodifiers ctrl+l
dialog=$(timeout 10 xdotool search --sync --onlyvisible --name '^前往位置$' | head -n1)
xdotool windowactivate --sync "$dialog"
xdotool type --clearmodifiers --delay 10 "$HOME/qa-folder/subfolder"
xdotool key --clearmodifiers Return
for _ in {1..50}; do
  if ! xdotool getwindowname "$dialog" >/dev/null 2>&1; then break; fi
  sleep .1
done
if xdotool getwindowname "$dialog" >/dev/null 2>&1; then exit 1; fi
scrot -o "$out/files-location.png"
/usr/local/bin/ming-files --check-runtime
/usr/local/bin/ming-files --self-test "$HOME/qa-folder"
echo UTILITY_FILES_INSTALLED_XDG_AND_GIO_OPERATIONS_OK

cp=$(xdotool getwindowpid "$calc")
for p in "$cp" "$fp"; do
  awk -v pid="$p" '/^(Pss|Rss):/ {print pid, $0}' "/proc/$p/smaps_rollup"
done | tee "$out/process-memory.txt"
echo UTILITY_INSTALLED_DESKTOP_SMOKE_OK
