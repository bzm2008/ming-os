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

for command in qemu-system-x86_64 qemu-img convert identify tesseract python3; do
  require_command "$command"
done

test ! -e "$disk_path"
qemu-img create -f qcow2 "$disk_path" 36G >"$evidence_dir/qemu-img-create.log"

qmp_socket="$evidence_dir/qmp.sock"
input_socket="$evidence_dir/input.sock"
serial_log="$evidence_dir/serial-install.log"
qemu_log="$evidence_dir/qemu-install.log"

cleanup() {
  set +e
  if [[ -n "${qemu_pid:-}" ]] && kill -0 "$qemu_pid" 2>/dev/null; then
    kill "$qemu_pid" 2>/dev/null || true
    wait "$qemu_pid" 2>/dev/null || true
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
  -display none \
  -nic none \
  -device qemu-xhci -device usb-tablet \
  -qmp "unix:${input_socket},server=on,wait=off" \
  -monitor "unix:${qmp_socket},server=on,wait=off" \
  -serial "file:${serial_log}" \
  -no-reboot \
  >"$qemu_log" 2>&1 &
qemu_pid=$!

send_monitor_keys() {
  python3 - "$qmp_socket" "$evidence_dir/monitor-keys.log" "$@" <<'PYKEYS'
import socket
import sys
import time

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
        time.sleep(0.32)

with open(log_path, "ab") as evidence:
    evidence.write(b"\n".join(responses) + b"\n")
PYKEYS
}

wait_for_vm_monitor() {
  local deadline=$((SECONDS + 35))
  while (( SECONDS < deadline )); do
    if ! kill -0 "$qemu_pid" 2>/dev/null; then
      echo 'QEMU quit before creating a monitor socket' >&2
      return 1
    fi
    if [[ -S "$input_socket" && -S "$qmp_socket" ]]; then
      return 0
    fi
    sleep 0.2
  done
  echo 'QEMU did not create the expected monitor sockets' >&2
  return 1
}

wait_for_vm_monitor

wait_for_screen_text() {
  local name=$1
  local pattern=$2
  local timeout_seconds=$3
  local interval_seconds=${4:-2}
  local guard=${5:-}
  local deadline=$((SECONDS + timeout_seconds))
  local attempt=0
  while (( SECONDS < deadline )); do
    attempt=$((attempt + 1))
    local capture_name="${name}-${attempt}"
    if ! kill -0 "$qemu_pid" 2>/dev/null; then
      echo "QEMU exited before $name" >&2
      return 1
    fi
    if ! guest_capture "$capture_name" 2>>"$evidence_dir/framebuffer-errors.log"; then
      sleep "$interval_seconds"
      continue
    fi
    local scale=160
    if [[ $(identify -format '%w' "$evidence_dir/${capture_name}.png") -le 800 ]]; then
      scale=250
    fi
    if [[ "$name" == "boot-menu" ]]; then
      tesseract "$evidence_dir/${capture_name}.png" stdout -l eng --psm 11 >"$evidence_dir/${capture_name}.ocr.txt" 2>/dev/null || true
    else
      convert "$evidence_dir/${capture_name}.png" -resize "${scale}%" png:- |
        tesseract stdin stdout -l chi_sim+eng --psm 11 >"$evidence_dir/${capture_name}.ocr.txt" 2>/dev/null || true
      if [[ "$name" == "install-mode" || "$name" == "partition-page" || "$name" == "summary-page" ]]; then
        convert "$evidence_dir/${capture_name}.png" -resize "${scale}%" png:- |
          tesseract stdin stdout -l eng --psm 11 2>/dev/null >>"$evidence_dir/${capture_name}.ocr.txt" || true
      fi
    fi
    if [[ -n "$guard" ]] && ! grep -Eiq "$guard" "$evidence_dir/${capture_name}.ocr.txt"; then
      sleep "$interval_seconds"
      continue
    fi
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

# This image's default BIOS entry starts a Live desktop and opens the
# Ming install-mode chooser automatically. Recognize that actual state.
# Use layout-specific English fragments as well as Chinese OCR. The replay
# observed the chooser at 640x400, where full-Xvfb OCR returned no text.
wait_for_screen_text install-mode '请先选择安装方式|选择安装方式|选择安装模式|Legacy.?CSM|msdos' 540 4 'BIOS[[:space:]]*/[[:space:]]*MBR' || {
  echo "Ming OS Live installer-mode chooser was not detected" >&2
  exit 1
}
printf '%s\n' 'LIVE_INSTALL_MODE_CHOOSER_CAPTURED'
# The GTK chooser starts focused on the first card and orders the second
# (dual boot) and third (legacy BIOS/MBR) cards next. Activate the third
# card because this guest is booted with SeaBIOS, not UEFI.
send_monitor_keys tab tab spc
sleep 8
guest_capture after-legacy-mode || true
wait_for_screen_text partition-page 'MING[- ]BOOT|MING[- ]ROOT[- ]A|引导加载程序' 300 4 '36[.,]00.*(GiB|GIB|GAB|GB)' || {
  echo 'The selected disposable 36 GiB virtual disk layout was not confirmed; no partition action issued' >&2
  exit 1
}
printf '%s\n' 'EMPTY_36G_VIRTUAL_DISK_LAYOUT_CAPTURED'
click_label partition-page 'Next|Newt' footer
sleep 3

wait_for_screen_text summary-page '摘要|概要|summary|将执行以下操作|安装引导程序' 150 3 'Erase disk /dev/vda.*install Ming OS' || {
  echo 'Summary and exact test-disk target could not be confirmed; no install action issued' >&2
  exit 1
}
# Click the actual localized Qt summary row. A distinct warning is
# required before confirming the authorized blank test-disk write.
printf '%s\n' 'INSTALL_SUMMARY_TEST_DISK_CONFIRMED'
click_label summary-page 'Install|安装' summary chi_sim+eng ||
  send_monitor_keys alt-i
sleep 3
if wait_for_screen_text confirm-install '现在开始安装|继续安装[？?]|Install Now|Continue with Installation' 150 3 '无法还原|无法撤销|cannot be undone|able to undo'; then
  printf '%s\n' 'DISK_WRITE_WARNING_CAPTURED'
  click_label confirm-install 'Install Now' dialog ||
    click_label confirm-install '(现在开始|立即|继续|现在|开始|马上)安装' dialog chi_sim+eng ||
    # The confirmed warning's specific Install Now mnemonic, not Return.
    send_monitor_keys alt-i
  guest_capture after-confirmation || true
fi

wait_for_screen_text install-finished '安装完成|安装完毕|installation has finished|installation is complete|finished installing|All done|安装已完成|现在重启' 1800 12 || {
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
rm -f "$qmp_socket" "$input_socket"
qemu-system-x86_64 \
  -name MingOS-QEMU-Store-QA-installed \
  -machine q35,accel=tcg \
  -m 4096 \
  -smp 4 \
  -cpu max \
  -drive "file=${disk_path},format=qcow2,if=virtio" \
  -boot order=c \
  -vga std \
  -display none \
  -nic none \
  -device qemu-xhci -device usb-tablet \
  -qmp "unix:${input_socket},server=on,wait=off" \
  -monitor "unix=${qmp_socket},server=on,wait=off" \
  -serial "file=${evidence_dir}/serial-installed.log" \
  -no-reboot \
  >"$evidence_dir/qemu-installed.log" 2>&1 &
installed_qemu_pid=$!
qemu_pid=$installed_qemu_pid

wait_for_vm_monitor
wait_for_screen_text installed-boot '欢迎使用 *Ming OS|开始设置|应用商店|欢迎回来|创建用户|用户账户|Ming 设置|用户登录|登录' 420 5 || {
  echo 'Newly installed disk did not show a recognized desktop or first-run screen' >&2
  exit 1
}

if kill -0 "$installed_qemu_pid" 2>/dev/null; then
  kill "$installed_qemu_pid" 2>/dev/null || true
  wait "$installed_qemu_pid" 2>/dev/null || true
fi

printf '%s\n' 'DISK_ONLY_DESKTOP_SCREEN_CAPTURED'
qemu-img info "$disk_path" >"$evidence_dir/installed-disk-qemu-img.txt"
printf '%s\n' '{"status":"captured-for-manual-review","claim":"QEMU booted the installed disk without attaching the ISO","evidence":"guest framebuffer screenshots, serial logs, qemu image metadata"}' \
  >"$evidence_dir/install-poc-result.json"
