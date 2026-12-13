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
# Prefer hardware acceleration only when the runner exposes a usable KVM
# device. The guest still has the same disk, 4096 MiB, cores, and no NIC.
vm_machine=q35,accel=tcg
vm_cpu=max
if [[ -c /dev/kvm && -r /dev/kvm && -w /dev/kvm ]] &&
   printf 'quit\n' | timeout 7 qemu-system-x86_64 -machine q35,accel=kvm -cpu host \
     -m 128 -nodefaults -display none -nic none -S -monitor stdio >"$evidence_dir/kvm-probe.log" 2>&1; then
  vm_machine=q35,accel=kvm
  vm_cpu=host
fi
printf 'machine=%s cpu=%s memory_mib=4096 cores=4 guest_network=none\n' "$vm_machine" "$vm_cpu" >"$evidence_dir/vm-profile.log"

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
  -machine "$vm_machine" \
  -m 4096 \
  -smp 4 \
  -cpu "$vm_cpu" \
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

# Use the actual guest framebuffer instead of black Xvfb space. QMP reports
# pixel dimensions; only an OCR-confirmed control can be clicked in the guest.
qmp() {
  python3 - "$input_socket" "$@" <<'PYQMP'
import json
from pathlib import Path
import socket
import sys
import time

sock, verb, *args = sys.argv[1:]
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
    conn.settimeout(8)
    conn.connect(sock)
    with conn.makefile("rwb") as stream:
        assert "QMP" in json.loads(stream.readline())

        def call(name, **arguments):
            stream.write((json.dumps({"execute": name, "arguments": arguments}) + "\r\n").encode())
            stream.flush()
            while True:
                result = json.loads(stream.readline())
                if "error" in result:
                    raise RuntimeError(result["error"])
                if "return" in result:
                    return result["return"]

        call("qmp_capabilities")
        if verb == "screen":
            path = Path(args[0]).absolute()
            call("screendump", filename=str(path))
        elif verb == "blockstats":
            snapshot = call("query-blockstats")
            print(json.dumps([{
                "device": row.get("device", ""),
                "read_bytes": row["stats"].get("rd_bytes", 0),
                "written_bytes": row["stats"].get("wr_bytes", 0),
                "write_operations": row["stats"].get("wr_operations", 0),
            } for row in snapshot], separators=(",", ":")))
        elif verb == "click":
            x, y, width, height = map(int, args)
            assert 0 <= x < width and 0 <= y < height
            events = [
                {"type": "abs", "data": {"axis": axis, "value": min(32767, round(32768 * (pixel + .5) / size))}}
                for axis, pixel, size in (("x", x, width), ("y", y, height))
            ]
            call("input-send-event", events=events)
            time.sleep(.15)
            for down in (True, False):
                call("input-send-event", events=[{"type": "btn", "data": {"down": down, "button": "left"}}])
                time.sleep(.12)
        else:
            raise SystemExit("unknown QMP QA action")
PYQMP
}

guest_capture() {
  local name=$1
  qmp screen "$evidence_dir/${name}.ppm" || return 1
  convert "$evidence_dir/${name}.ppm" "$evidence_dir/${name}.png" || return 1
  rm -f "$evidence_dir/${name}.ppm"
}

# A control must be uniquely detected on its fresh guest screenshot. Restrict
# main navigation controls to the footer; confirmation controls are in a dialog.
click_label() {
  local name=$1 wanted=$2 region=$3 lang=${4:-eng}
  local shot="$evidence_dir/${name}.png"
  local size coords
  size=$(identify -format '%w %h' "$shot")
  convert "$shot" -resize 250% png:- | tesseract stdin stdout -l "$lang" --psm 11 tsv 2>/dev/null >"$evidence_dir/${name}.buttons.tsv"
  local -a pixels dimensions
  coords=$(python3 - "$evidence_dir/${name}.buttons.tsv" "$wanted" "$region" $size <<'PYWORDS'
import csv
import re
import sys

path, wanted, region, width, height = sys.argv[1:]
width, height = int(width), int(height)
with open(path) as f:
    rows = list(csv.DictReader(f, delimiter="\t"))
lines = {}
for row in rows:
    if row["level"] != "5" or not (row["text"] or "").strip():
        continue
    key = tuple(row[k] for k in ("page_num", "block_num", "par_num", "line_num"))
    lines.setdefault(key, []).append(row)
# The installer window can be smaller than the framebuffer. Use its
# actual Cancel button as a row anchor instead of guessing screen edges.
def center(run):
    x0, y0 = min(int(w["left"]) for w in run), min(int(w["top"]) for w in run)
    x1 = max(int(w["left"]) + int(w["width"]) for w in run)
    y1 = max(int(w["top"]) + int(w["height"]) for w in run)
    return round((x0 + x1) / 5), round((y0 + y1) / 5)

def spans(words):
    for start in range(len(words)):
        for count in range(1, min(5, len(words) - start) + 1):
            yield words[start:start + count]

def label(run):
    value = " ".join(w["text"].strip() for w in run)
    return re.sub(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])", "", value)

cancel = [center(run) for line in lines.values() for run in spans(line)
          if re.fullmatch(r"Cancel|取消|Go Back|返回", label(run), re.I)]
matches = []
for words in lines.values():
        for run in spans(words):
            if not re.fullmatch(wanted, label(run), re.I):
                continue
            x, y = center(run)
            if region in ("footer", "summary"):
                ok = any(abs(y - cy) <= 10 and 15 <= cx - x <= 170 for cx, cy in cancel)
            else:
                ok = (.14 * width < x < .9 * width and .12 * height < y < .82 * height
                      and any(abs(y - cy) <= 12 and 20 <= abs(x - cx) <= 230 for cx, cy in cancel))
            if ok:
                matches.append((x, y))
if region == "summary" and not matches:
    # In the verified Qt summary the three buttons are the same width and
    # evenly spaced. If OCR mangles 安装, use the actual Back and Cancel
    # row anchors and click strictly between them. Never apply this to
    # other pages or dialogs.
    back = [center(run) for line in lines.values() for run in spans(line)
            if re.fullmatch(r"Back|后退|退\s*\(B\)|\(B\)", label(run), re.I)]
    choices = {(round((bx + cx) / 2) - 6, round((by + cy) / 2))
               for bx, by in back for cx, cy in cancel
               if abs(by - cy) <= 8 and 145 <= cx - bx <= 240 and cy >= .62 * height}
    if choices and max(x for x, _ in choices) - min(x for x, _ in choices) <= 14 and max(y for _, y in choices) - min(y for _, y in choices) <= 6:
        matches = [(round(sum(x for x, _ in choices) / len(choices)), round(sum(y for _, y in choices) / len(choices)))]
if len(matches) != 1:
    raise SystemExit(f"expected one {wanted!r} in {region}, found {matches!r}")
print(*matches[0])
PYWORDS
) || return 1
  read -r -a pixels <<< "$coords"
  read -r -a dimensions <<< "$size"
  printf '%s %s at %s\n' "$name" "$wanted" "$coords" >>"$evidence_dir/clicks.log"
  qmp click "${pixels[@]}" "${dimensions[@]}"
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

# Missing helpers are a harness failure, not a guest boot timeout.
for helper in qmp guest_capture click_label; do
  declare -F "$helper" >/dev/null || { echo "missing harness helper: $helper" >&2; exit 2; }
done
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
    if [[ "$name" == "install-finished" ]]; then
      printf '%s ' "$(date -u +%FT%TZ)" >>"$evidence_dir/install-blockstats.log"
      qmp blockstats >>"$evidence_dir/install-blockstats.log" 2>>"$evidence_dir/framebuffer-errors.log" || true
    fi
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
    if [[ "$name" == "install-finished" ]] &&
       grep -Eiq '安装失败|Installation Failed|错误的主脚本文件' "$evidence_dir/${capture_name}.ocr.txt"; then
      cp "$evidence_dir/${capture_name}.png" "$evidence_dir/install-failed.png"
      cp "$evidence_dir/${capture_name}.ocr.txt" "$evidence_dir/install-failed.ocr.txt"
      echo 'Calamares reported installation failure; see the captured guest screen' >&2
      return 2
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

wait_for_screen_text install-finished '安装完成|安装完毕|installation has finished|installation is complete|finished installing|All done|安装已完成|安装成功|现在重启' 3900 20 || {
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
  -machine "$vm_machine" \
  -m 4096 \
  -smp 4 \
  -cpu "$vm_cpu" \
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
