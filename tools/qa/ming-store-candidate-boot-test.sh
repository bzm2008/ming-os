#!/usr/bin/env bash
set -Eeuo pipefail

iso_path=${1:?ISO path is required}
disk_path=${2:?qcow2 path is required}
evidence_dir=${3:?evidence directory is required}

mkdir -p "$evidence_dir"

require_command() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "missing command: $1" >&2
    exit 2
  }
}

for command in qemu-system-x86_64 qemu-img Xvfb xdotool wmctrl import tesseract; do
  require_command "$command"
done

test ! -e "$disk_path"
qemu-img create -f qcow2 "$disk_path" 36G >"$evidence_dir/qemu-img-create.log"

display_number=${DISPLAY_NUMBER:-99}
display=":${display_number}"
export DISPLAY="$display"
Xvfb "$display" -screen 0 1280x800x24 -ac >"$evidence_dir/xvfb.log" 2>&1 &
xvfb_pid=$!

qmp_socket="$evidence_dir/qmp.sock"
serial_log="$evidence_dir/serial-install.log"
qemu_log="$evidence_dir/qemu-install.log"

cleanup() {
  set +e
  if [[ -n "${qemu_pid:-}" ]] && kill -0 "$qemu_pid" 2>/dev/null; then
    kill "$qemu_pid" 2>/dev/null || true
    wait "$qemu_pid" 2>/dev/null || true
  fi
  if [[ -n "${xvfb_pid:-}" ]] && kill -0 "$xvfb_pid" 2>/dev/null; then
    kill "$xvfb_pid" 2>/dev/null || true
    wait "$xvfb_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT

qemu-system-x86_64 \
  -name MingOS-QEMU-Store-QA \
  -machine q35,accel=tcg \
  -m 4096 \
  -smp 4 \
  -cpu max \
  -drive "file=${disk_path},format=qcow2,if=virtio" \
  -cdrom "$iso_path" \
  -boot order=d \
  -vga std \
  -display gtk,zoom-to-fit=on \
  -nic none \
  -monitor "unix:${qmp_socket},server=on,wait=off" \
  -serial "file:${serial_log}" \
  -no-reboot \
  >"$qemu_log" 2>&1 &
qemu_pid=$!

wait_for_qemu_window() {
  local deadline=$((SECONDS + ${1:-120}))
  while (( SECONDS < deadline )); do
    local window
    # GitHub's Xvfb runner does not provide a window manager, so wmctrl may
    # have no _NET_CLIENT_LIST even while the GTK QEMU window is visible.
    window=$(xdotool search --onlyvisible --name 'MingOS-QEMU-Store-QA' 2>/dev/null | head -n 1 || true)
    if [[ -z "$window" ]]; then
      window=$(xdotool search --onlyvisible --class 'qemu-system-x86_64' 2>/dev/null | head -n 1 || true)
    fi
    if [[ -z "$window" ]]; then
      window=$(wmctrl -lx 2>/dev/null | awk 'tolower($0) ~ /mingos|qemu/ {print $1; exit}' || true)
    fi
    if [[ -n "$window" ]]; then
      printf '%s\n' "$window"
      return 0
    fi
    sleep 2
  done
  return 1
}

capture() {
  local name=$1
  import -window root "$evidence_dir/${name}.png" 2>"$evidence_dir/${name}.import.log" || true
  wmctrl -lx >"$evidence_dir/${name}.windows.txt" 2>&1 || true
}

send_monitor_keys() {
  python3 - "$qmp_socket" "$evidence_dir/monitor-keys.log" "$@" <<'PYKEYS'
import socket
import sys

monitor_path, log_path, *keys = sys.argv[1:]
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as monitor:
    monitor.connect(monitor_path)
    monitor.settimeout(5)

    def read_prompt():
        response = bytearray()
        while b"(qemu) " not in response:
            chunk = monitor.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
        return bytes(response)

    responses = [read_prompt()]
    for key in keys:
        monitor.sendall(f"sendkey {key}\n".encode())
        responses.append(read_prompt())

with open(log_path, "ab") as evidence:
    evidence.write(b"\n".join(responses) + b"\n")
PYKEYS
}

qemu_window=$(wait_for_qemu_window 180) || {
  capture qemu-window-timeout
  echo "QEMU window did not appear" >&2
  exit 1
}

wait_for_screen_text() {
  local name=$1
  local pattern=$2
  local timeout_seconds=$3
  local interval_seconds=${4:-2}
  local deadline=$((SECONDS + timeout_seconds))
  local attempt=0
  while (( SECONDS < deadline )); do
    attempt=$((attempt + 1))
    local capture_name="${name}-${attempt}"
    capture "$capture_name"
    tesseract "$evidence_dir/${capture_name}.png" stdout -l chi_sim+eng 2>/dev/null \
      >"$evidence_dir/${capture_name}.ocr.txt" || true
    if grep -Eiq "$pattern" "$evidence_dir/${capture_name}.ocr.txt" ||
       tr -d '[:blank:]' <"$evidence_dir/${capture_name}.ocr.txt" | grep -Eiq "$(printf '%s' "$pattern" | tr -d '[:blank:]')"; then
      cp "$evidence_dir/${capture_name}.png" "$evidence_dir/${name}.png"
      cp "$evidence_dir/${capture_name}.ocr.txt" "$evidence_dir/${name}.ocr.txt"
      return 0
    fi
    sleep "$interval_seconds"
  done
  return 1
}

wait_for_screen_text boot-menu 'Ming OS Boot Menu|Boot / Install Ming OS|Try Ming|Automatic boot in' 95 1 || {
  echo "Ming OS ISO boot menu text was not detected" >&2
  exit 1
}

# The direct installer entries render a black display under QEMU's emulated
# VGA device. Let the default Live Mode boot, then use Ming's real desktop
# installer icon. This follows the same supported path as a user clicking it.
wait_for_screen_text live-desktop '欢迎使用 *Ming OS|开始设置' 540 4 || {
  echo "Ming OS Live desktop was not detected" >&2
  exit 1
}
capture live-desktop
send_monitor_keys ret
wait_for_screen_text welcome-network '连接到网络' 30 1 || {
  echo "Ming OS first-run network step was not detected" >&2
  exit 1
}
send_monitor_keys tab
sleep 1
send_monitor_keys ret
wait_for_screen_text welcome-finished '一切就绪' 30 1 || {
  echo "Ming OS first-run completion step was not detected" >&2
  exit 1
}
send_monitor_keys tab ret
sleep 20
capture live-desktop-ready
{
  xdotool getwindowgeometry --shell "$qemu_window"
  xdotool getmouselocation --shell
  xdotool windowfocus --sync "$qemu_window"
  xdotool mousemove --sync 35 132
  xdotool getmouselocation --shell
  xdotool getactivewindow
} >"$evidence_dir/installer-click-input.log" 2>&1
xdotool click --repeat 2 --delay 250 1
capture installer-launch-clicked
sleep 2

wait_for_screen_text install-mode '选择安装模式|安装方式|install mode' 240 || {
  echo "Ming OS installer mode chooser text was not detected" >&2
  exit 1
}
send_monitor_keys ret
wait_for_screen_text partition-page '分区|partition|整盘' 180 4 || {
  echo 'Partition page could not be confirmed; no partition action issued' >&2
  exit 1
}

# The Ming installer presents a mode chooser first. Its default is the whole-disk
# A/B installation mode, and Enter is the documented keyboard action for it.
# Calamares shows the partition and summary pages in order. The live launcher
# selects the blank-disk A/B card. Advance once to review the summary, then once
# to start installation. During installation the script only captures evidence.
send_monitor_keys ret
wait_for_screen_text summary-page '摘要|概要|summary|即将安装' 120 3 || {
  echo 'Summary page could not be confirmed; no install action issued' >&2
  exit 1
}
send_monitor_keys ret

wait_for_screen_text install-finished '安装完成|安装完毕|installation has finished|finished installing' 1800 12 || {
  echo 'Installer completion not confirmed; refusing to count or boot an incomplete disk' >&2
  exit 1
}
printf '%s\n' 'INSTALLER_COMPLETION_SCREEN_CAPTURED'

if kill -0 "$qemu_pid" 2>/dev/null; then
  kill "$qemu_pid" 2>/dev/null || true
  wait "$qemu_pid" 2>/dev/null || true
fi

# Boot the installed disk without the ISO. This is a separate QEMU process so
# a successful Live session cannot be mistaken for an installed-system boot.
rm -f "$qmp_socket"
qemu-system-x86_64 \
  -name MingOS-QEMU-Store-QA-installed \
  -machine q35,accel=tcg \
  -m 4096 \
  -smp 4 \
  -cpu max \
  -drive "file=${disk_path},format=qcow2,if=virtio" \
  -boot order=c \
  -vga std \
  -display gtk,zoom-to-fit=on \
  -nic none \
  -monitor "unix=${qmp_socket},server=on,wait=off" \
  -serial "file=${evidence_dir}/serial-installed.log" \
  -no-reboot \
  >"$evidence_dir/qemu-installed.log" 2>&1 &
installed_qemu_pid=$!
qemu_pid=$installed_qemu_pid

installed_window=$(wait_for_qemu_window 180) || {
  capture installed-window-timeout
  echo "installed-system QEMU window did not appear" >&2
  exit 1
}
wait_for_screen_text installed-boot '欢迎使用 *Ming OS|开始设置|应用商店|欢迎回来|创建用户|用户账户' 300 5 || {
  echo 'Newly installed disk did not show a recognized desktop or first-run screen' >&2
  exit 1
}

if kill -0 "$installed_qemu_pid" 2>/dev/null; then
  kill "$installed_qemu_pid" 2>/dev/null || true
  wait "$installed_qemu_pid" 2>/dev/null || true
fi

printf '%s\n' 'DISK_ONLY_DESKTOP_SCREEN_CAPTURED'
qemu-img info "$disk_path" >"$evidence_dir/installed-disk-qemu-img.txt"
printf '%s\n' '{"status":"captured-for-manual-review","claim":"QEMU booted the installed disk without attaching the ISO","evidence":"screenshots, window lists, serial logs, qemu image metadata"}' \
  >"$evidence_dir/install-poc-result.json"
