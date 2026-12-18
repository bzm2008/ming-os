#!/usr/bin/env bash
set -Eeuo pipefail

# OCR must not starve the software-emulated guest on a shared CI runner.
export OMP_THREAD_LIMIT=1

iso_path=${1:?ISO path is required}
disk_path=${2:?qcow2 path is required}
evidence_dir=${3:?evidence directory is required}
online_qa=${MING_STORE_QA_ONLINE:-0}
install_seconds=${MING_STORE_QA_INSTALL_SECONDS:-3900}
if [[ ! "$install_seconds" =~ ^[1-9][0-9]{2,3}$ ]] || (( install_seconds < 600 || install_seconds > 7200 )); then
  echo "invalid installer wait budget" >&2
  exit 2
fi
[[ "$online_qa" == 0 || "$online_qa" == 1 ]] || exit 2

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

cleanup() {
  set +e
  if [[ -n "${qemu_pid:-}" ]] && kill -0 "$qemu_pid" 2>/dev/null; then
    kill "$qemu_pid" 2>/dev/null || true
    wait "$qemu_pid" 2>/dev/null || true
  fi

}
trap cleanup EXIT

# Use one invocation for both launches so disk-only boot cannot drift from
# the already exercised monitor, graphics, and serial options.
launch_guest() {
  local phase=$1 boot=$2
  shift 2
  local -a network=(-nic none)
  if [[ "$online_qa" == 1 && ( "$phase" == installed || "$phase" == disk-command-probe ) ]]; then
    # Start paused; the caller lowers the NIC link before any guest code
    # runs. Only after the real offline first-run flow do we enable it.
    network=(-netdev user,id=storeqa -device virtio-net-pci,netdev=storeqa,id=storeqa-nic)
    if [[ "$phase" == installed ]]; then network+=(-S); fi
  fi
  rm -f -- "$qmp_socket" "$input_socket"
  qemu_log="$evidence_dir/qemu-${phase}.log"
  qemu-system-x86_64 \
    -name "MingOS-QEMU-Store-QA-${phase}" \
    -machine "$vm_machine" -m 4096 -smp 4 -cpu "$vm_cpu" \
    -drive "file=${disk_path},format=qcow2,if=virtio" \
    -boot "order=${boot}" -vga std -display none "${network[@]}" \
    -device qemu-xhci -device usb-tablet \
    -qmp "unix:${input_socket},server=on,wait=off" \
    -monitor "unix:${qmp_socket},server=on,wait=off" \
    -serial "file:${evidence_dir}/serial-${phase}.log" \
    -no-reboot "$@" >"$qemu_log" 2>&1 &
  qemu_pid=$!
}

stop_guest() {
  if kill -0 "$qemu_pid" 2>/dev/null; then
    kill "$qemu_pid" 2>/dev/null || true
  fi
  wait "$qemu_pid" 2>/dev/null || true
}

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
  python3 - "$input_socket" "$@" 3<&0 <<'PYQMP'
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

        def call(command, **arguments):
            stream.write((json.dumps({"execute": command, "arguments": arguments}) + "\r\n").encode())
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
        elif verb == "disk-only":
            drives = call("query-block")
            inserted = [row["inserted"] for row in drives if row.get("inserted")]
            if len(inserted) != 1 or inserted[0].get("drv") != "qcow2":
                raise RuntimeError("expected only the qcow2 boot disk and no optical media")
            print("one qcow2 disk; no optical media inserted")
        elif verb in ("network-up", "network-down"):
            call("set_link", name="storeqa-nic", up=verb == "network-up")
        elif verb == "keep-screen-awake":
            # Absolute motion was not enough to reset this guest's idle timer.
            # An unchorded Shift presses no control and types no characters.
            call("send-key", keys=[{"type": "qcode", "data": "shift"}], **{"hold-time": 55})
        elif verb == "continue":
            call("cont")
        elif verb == "powerdown":
            call("system_powerdown")
        elif verb == "secret":
            import os
            import re
            with os.fdopen(3, "r", encoding="ascii") as secret_file:
                secret = secret_file.read()
            if not re.fullmatch(r"[a-f0-9]{32}", secret):
                raise RuntimeError("invalid ephemeral QA password input")
            for key in secret + "\n":
                call("send-key", keys=[{"type": "qcode", "data": "ret" if key == "\n" else key}], **{"hold-time": 55})
                time.sleep(.09)
        elif verb == "blockstats":
            snapshot = call("query-blockstats")
            print(json.dumps([{
                "device": row.get("device", ""),
                "read_bytes": row["stats"].get("rd_bytes", 0),
                "written_bytes": row["stats"].get("wr_bytes", 0),
                "write_operations": row["stats"].get("wr_operations", 0),
            } for row in snapshot], separators=(",", ":")))
        elif verb in ("click", "double-click", "store-launch-sequence", "drawer-launch-sequence"):
            x, y, width, height = map(int, args[:4])
            assert 0 <= x < width and 0 <= y < height
            events = [
                {"type": "abs", "data": {"axis": axis, "value": min(32767, round(32768 * (pixel + .5) / size))}}
                for axis, pixel, size in (("x", x, width), ("y", y, height))
            ]
            call("input-send-event", events=events)
            time.sleep(.15)
            double = verb in ("double-click", "store-launch-sequence")
            if verb in ("store-launch-sequence", "drawer-launch-sequence"):
                import hashlib
                frames = Path(args[4]).absolute()
                baseline = frames / "frame-pre.ppm"
                call("screendump", filename=str(baseline))
                baseline_digest = hashlib.sha256(baseline.read_bytes()).hexdigest()
                print(f"pre-click\t{time.monotonic():.7f}\t{baseline_digest}", flush=True)
            count = 2 if double else 1
            for index in range(count):
                for down in (True, False):
                    call("input-send-event", events=[{"type": "btn", "data": {"down": down, "button": "left"}}])
                    if verb not in ("store-launch-sequence", "drawer-launch-sequence") or index < count - 1 or down:
                        time.sleep(.07 if double else .12)
            if verb in ("store-launch-sequence", "drawer-launch-sequence"):
                begin = time.monotonic()
                print(f"mouse-release\t{begin:.7f}", flush=True)
                previous = baseline_digest
                number = 0
                while time.monotonic() - begin < 45:
                    before = time.monotonic()
                    scratch = frames / "current.ppm"
                    call("screendump", filename=str(scratch))
                    digest = hashlib.sha256(scratch.read_bytes()).hexdigest()
                    shown = time.monotonic()
                    if digest != previous:
                        name = f"frame-{number:04d}.ppm"
                        scratch.rename(frames / name)
                    else:
                        name = "-"
                        scratch.unlink()
                    print(f"{name}\t{before-begin:.4f}\t{shown-begin:.4f}\t{digest}", flush=True)
                    previous = digest
                    number += 1
                    interval = .045
                    time.sleep(max(0., interval - (time.monotonic() - before)))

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
  local name=$1 wanted=$2 region=$3 lang=${4:-eng} view=${5:-center}
  local shot="$evidence_dir/${name}.png"
  local size coords x_offset=0 y_offset=0 scale=250 psm=11
  size=$(identify -format '%w %h' "$shot")
  local -a pixels dimensions crop=()
  read -r -a dimensions <<< "$size"
  if [[ "$region" == store-sidebar || "$region" == store-search || "$region" == store-action-* ]]; then
    # First locate the unique real title in the top strip, then crop the
    # sidebar or source card relative to it. Full-frame OCR loses small gray text.
    local title_file="$evidence_dir/${name}.store-title.tsv"
    convert "$shot" -crop "${dimensions[0]}x155+0+0" +repage -resize 250% png:- |
      timeout 15s tesseract stdin stdout -l "$lang" --psm 11 tsv 2>/dev/null >"$title_file" || return 1
    local window_origin
    window_origin=$(python3 - "$title_file" <<'PYTITLE'
import csv,re,sys
groups={}
for row in csv.DictReader(open(sys.argv[1]),delimiter='\t'):
    if row['level']=='5' and row['text'].strip():
        key=tuple(row[k] for k in ('block_num','par_num','line_num'))
        groups.setdefault(key,[]).append(row)
centers=[]
for words in groups.values():
    for i in range(len(words)):
        for j in range(i+1,len(words)+1):
            selected=words[i:j]
            if re.sub(r'\s+','',''.join(w['text'] for w in selected)) != 'Ming应用商店':
                continue
            left=min(int(w['left']) for w in selected)
            right=max(int(w['left'])+int(w['width']) for w in selected)
            top=min(int(w["top"]) for w in selected)
            bottom=max(int(w["top"])+int(w["height"]) for w in selected)
            centers.append((round((left+right)/5), round((top+bottom)/5)))
if len(set(centers)) != 1:
    raise SystemExit('expected one Ming Store window title')
# The shipped Store window is 980px wide in the 1280x800 QA guest.
x,y = centers[0]
print(max(0,x-490+7),max(0,y-28))
PYTITLE
) || return 1
    [[ "${dimensions[0]}" == 1280 && "${dimensions[1]}" == 800 ]] || return 1
    read -r x_offset y_offset <<< "$window_origin"
    if [[ "$region" == store-sidebar ]]; then
      y_offset=$((y_offset + 105))
      crop=(-crop "205x330+${x_offset}+${y_offset}" +repage)
      scale=350
      psm=6
    elif [[ "$region" == store-action-* ]]; then
      if [[ "$region" == store-action-debian ]]; then
        # A plain Debian card can be beside its header on the first row.
        x_offset=$((x_offset + 248))
        y_offset=$((y_offset + 108))
        crop=(-crop "725x420+${x_offset}+${y_offset}" +repage)
        scale=280
      else
        x_offset=$((x_offset + 235))
        y_offset=$((y_offset + 230))
        crop=(-crop "330x240+${x_offset}+${y_offset}" +repage -colorspace gray -contrast-stretch 1%x1%)
        scale=350
      fi
      psm=11
    else
      # Curated search starts near the left edge; Home has controls before it.
      x_offset=$((x_offset + 12))
      y_offset=$((y_offset + 58))
      crop=(-crop "400x38+${x_offset}+${y_offset}" +repage)
      scale=360
      psm=7
    fi
  elif [[ ( "$region" == oobe || "$region" == store-* ) && "$view" == full ]]; then
    # Use the same full-frame scale as the successful page text check.
    scale=160
  elif [[ "$region" == oobe ]]; then
    # Centered Welcome controls are small on the full desktop framebuffer.
    # Crop to the dialog and translate detected positions back to the guest.
    x_offset=$((dimensions[0] * 24 / 100))
    y_offset=$((dimensions[1] * 13 / 100))
    crop=(-crop "$((dimensions[0] * 52 / 100))x$((dimensions[1] * 65 / 100))+${x_offset}+${y_offset}" +repage)
    scale=300
  fi
  convert "$shot" "${crop[@]}" -resize "${scale}%" png:- |
    timeout 15s tesseract stdin stdout -l "$lang" --psm "$psm" tsv 2>/dev/null >"$evidence_dir/${name}.buttons.tsv" || return 1
  coords=$(python3 - "$evidence_dir/${name}.buttons.tsv" "$wanted" "$region" "${dimensions[@]}" "$x_offset" "$y_offset" "$scale" <<'PYWORDS'
import csv
import re
import sys

path, wanted, region, width, height, x_offset, y_offset, scale = sys.argv[1:]
width, height, x_offset, y_offset, scale = map(int, (width, height, x_offset, y_offset, scale))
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
    return (x_offset + round((x0 + x1) * 50 / scale),
            y_offset + round((y0 + y1) * 50 / scale))

def spans(words):
    for start in range(len(words)):
        maximum = 12 if region == "store-search" else 8 if region == "oobe" or region.startswith("store-action-") else 5
        for count in range(1, min(maximum, len(words) - start) + 1):
            yield words[start:start + count]

def label(run):
    value = " ".join(w["text"].strip() for w in run)
    return re.sub(r"(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])", "", value)

cancel = [center(run) for line in lines.values() for run in spans(line)
          if re.fullmatch(r"Cancel|取消|Go Back|返回", label(run), re.I)]
source_labels = {"store-action-spark": r"星火软件源",
                 "store-action-debian": r"Debian\s*/\s*Ming"}
source_pattern = source_labels.get(region)
sources = [center(run) for line in lines.values() for run in spans(line)
           if source_pattern and re.fullmatch(source_pattern, label(run), re.I)]
home_titles = [center(run) for line in lines.values() for run in spans(line)
               if region == "store-sidebar" and label(run) == "首页"]
card_subtitles = [center(run) for line in lines.values() for run in spans(line)
                  if region in ("store-home-card", "store-catalog-card")
                  and label(run) == "查看安装来源"]
matches = []
for words in lines.values():
        for run in spans(words):
            if not re.fullmatch(wanted, label(run), re.I):
                continue
            x, y = center(run)
            if region in ("footer", "summary"):
                ok = any(abs(y - cy) <= 10 and 15 <= cx - x <= 170 for cx, cy in cancel)
            elif region == "mode-card":
                # Select the actual BIOS/MBR card on a recognized chooser,
                # not a focused default or any position guessed in advance.
                ok = (.01 * width < x < .82 * width and .20 * height < y < .94 * height)
            elif region == "oobe":
                ok = (.15 * width < x < .85 * width and .18 * height < y < .86 * height)
            elif region == "dock-drawer":
                ok = (.06 * width < x < .2 * width and .88 * height < y < .99 * height)
            elif region == "drawer-search":
                ok = (.12 * width < x < .84 * width and .18 * height < y < .82 * height)
            elif region == "store-drawer":
                ok = (.09 * width < x < .91 * width and .24 * height < y < .86 * height)
            elif region == "installer-failure-log":
                ok = (.13 * width < x < .88 * width and .20 * height < y < .92 * height)
            elif region == "store-pinned":
                ok = (674 < x < 766 and 192 < y < 290)
            elif region == "store-desktop":
                ok = (0 < x < .6 * width and .05 * height < y < .60 * height)
            elif region == "store-home-card":
                ok = (.18 * width < x < .98 * width and .28 * height < y < .82 * height
                      and any(-.08 * width < sx - x < .09 * width and 8 < sy - y < .06 * height
                              for sx, sy in card_subtitles))
            elif region == "store-catalog-card":
                ok = (.18 * width < x < .98 * width and .13 * height < y < .82 * height
                      and any(-.08 * width < sx - x < .09 * width and 8 < sy - y < .06 * height
                              for sx, sy in card_subtitles))
            elif region in source_labels:
                # The Store lays out the two cards inside its window, not
                # against the guest screen edge. Require a unique Install
                # control beside the expected provider, not just the text
                # 安装 anywhere (e.g. in the compatibility note or sidebar).
                if region == "store-action-debian":
                    # The actual button is on the card title line. The
                    # explanatory "首次安装..." is on the provider subtitle
                    # baseline and can be recognized as a standalone 安装.
                    ok = (.18 * width < x < .97 * width and .13 * height < y < .82 * height
                          and any(.035 * width <= x - sx <= .34 * width
                                  and 6 <= sy - y <= 24 for sx, sy in sources))
                else:
                    ok = (.18 * width < x < .97 * width and .13 * height < y < .82 * height
                          and any(.035 * width <= x - sx <= .21 * width
                                  and abs(sy - y) <= .031 * height for sx, sy in sources))
            elif region == "store-sidebar":
                ok = any(abs(x - hx) < .045 * width and 15 < y - hy < .11 * height
                         for hx, hy in home_titles)
            elif region == "store-search":
                ok = (x_offset < x < x_offset + 400 and y_offset < y < y_offset + 38)
            else:
                ok = (.14 * width < x < .9 * width and .12 * height < y < .82 * height
                      and any(abs(y - cy) <= 12 and 20 <= abs(x - cx) <= 230 for cx, cy in cancel))
            if ok:
                matches.append((x, y))
if region in ("store-desktop", "store-drawer", "store-pinned") and not matches:
    # Xfdesktop wraps the real launcher label into two separate OCR lines.
    # Require aligned halves in the icon grid rather than fixed coordinates.
    first = [center(run) for line in lines.values() for run in spans(line)
             if re.fullmatch(r"Ming ?应用", label(run), re.I)]
    second = [center(run) for line in lines.values() for run in spans(line)
              if label(run) == "商店"]
    matches = list({(sx, round((fy + sy) / 2))
                    for fx, fy in first for sx, sy in second
                    if 0 < sx < .6 * width and .05 * height < fy < .60 * height
                    and abs(sx - fx) <= 18 and 10 <= sy - fy <= 28})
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
  printf '%s %s at %s\n' "$name" "$wanted" "$coords" >>"$evidence_dir/clicks.log"
  if [[ "$region" == store-pinned || "$region" == store-desktop || "$region" == store-drawer ]]; then
    local frames="$evidence_dir/installed-store-launch-sequence" ppm verb=store-launch-sequence
    [[ "$region" != store-drawer ]] || verb=drawer-launch-sequence
    mkdir -p "$frames"
    qmp "$verb" "${pixels[@]}" "${dimensions[@]}" "$frames" >"$frames/seconds-since-click.tsv" || return 1
    for ppm in "$frames"/frame-*.ppm; do
      convert "$ppm" "${ppm%.ppm}.png" && rm -f "$ppm" || return 1
    done
  else
    qmp click "${pixels[@]}" "${dimensions[@]}"
  fi
}

wait_for_vm_monitor() {
  local deadline=$((SECONDS + 35))
  while (( SECONDS < deadline )); do
    if ! kill -0 "$qemu_pid" 2>/dev/null; then
      echo 'QEMU quit before creating a monitor socket' >&2
      tail -30 "$qemu_log" >&2 || true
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

# Fail fast before spending an hour on unpackfs: execute the actual installed
# disk launch path paused, verify QMP and media state, then use the same disk
# for the normal install. This probe never executes guest code.
launch_guest disk-command-probe c -S
wait_for_vm_monitor
qmp disk-only >"$evidence_dir/disk-command-probe.txt"
if [[ "$online_qa" == 1 ]]; then
  # Probe both real QMP commands on a paused emulator, before writing the disk.
  qmp network-down
  qmp network-up
  qmp network-down
  printf '%s\n' 'STORE_ONLINE_QMP_LINK_PROBE_PASSED'
fi
stop_guest
launch_guest install d -cdrom "$iso_path"
wait_for_vm_monitor

wait_for_screen_text() {
  local name=$1
  local pattern=$2
  local timeout_seconds=$3
  local interval_seconds=${4:-2}
  local guard=${5:-}
  local deadline=$((SECONDS + timeout_seconds))
  local attempt=0 last_keep_awake=-60
  while (( SECONDS < deadline )); do
    attempt=$((attempt + 1))
    local capture_name="${name}-${attempt}"
    case "$name" in
      spark-wechat-installed|debian-geany-next|debian-geany-installed|debian-geany-card)
        if (( SECONDS - last_keep_awake >= 30 )); then
          qmp keep-screen-awake >/dev/null || return 1
          last_keep_awake=$SECONDS
        fi;;
    esac
    if [[ "$name" == "install-finished" || "$name" == "installed-boot" ]]; then
      local stats="$evidence_dir/$([[ "$name" == "install-finished" ]] && echo install || echo boot)-blockstats.log"
      printf '%s ' "$(date -u +%FT%TZ)" >>"$stats"
      qmp blockstats >>"$stats" 2>>"$evidence_dir/framebuffer-errors.log" || true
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
      timeout 15s tesseract "$evidence_dir/${capture_name}.png" stdout -l eng --psm 11 >"$evidence_dir/${capture_name}.ocr.txt" 2>/dev/null || true
    elif [[ "$name" == "installed-store-terminal" ]]; then
      # The visible prompt is in the upper left. Full-frame sparse OCR
      # misses its small light-on-dark text against the wallpaper.
      convert "$evidence_dir/${capture_name}.png" -crop 65%x24%+0+0 +repage \
        -colorspace gray -negate -contrast-stretch 2%x2% -resize 225% png:- |
        timeout 15s tesseract stdin stdout -l eng --psm 6 >"$evidence_dir/${capture_name}.ocr.txt" 2>/dev/null || true
    else
      convert "$evidence_dir/${capture_name}.png" -resize "${scale}%" png:- |
        timeout 15s tesseract stdin stdout -l chi_sim+eng --psm 11 >"$evidence_dir/${capture_name}.ocr.txt" 2>/dev/null || true
      if [[ "$name" == debian-geany-installed ]]; then
        # The success subtitle is too small for full-frame sparse OCR.
        # A direct launcher and the terminal fallback differ by 300 px.
        local result_x
        for result_x in 345 645; do
          convert "$evidence_dir/${capture_name}.png" -crop "390x110+${result_x}+110" +repage -resize 250% png:- |
            timeout 15s tesseract stdin stdout -l chi_sim+eng --psm 11 \
              2>/dev/null >>"$evidence_dir/${capture_name}.ocr.txt" || true
        done
      fi
      if [[ "$name" == admin-handoff ]]; then
        # Read the real LXPolkit dialog separately from the smaller full-frame text.
        for psm in 6 11; do
          convert "$evidence_dir/${capture_name}.png" -gravity Center \
            -crop '42%x18%+0-28' +repage -resize 240% png:- |
            timeout 15s tesseract stdin stdout -l chi_sim+eng --psm "$psm" \
              2>/dev/null >>"$evidence_dir/${capture_name}.ocr.txt" || true
        done
      fi
      if [[ "$name" == "install-mode" || "$name" == "partition-page" || "$name" == "partition-retry" || "$name" == "summary-page" ]]; then
        convert "$evidence_dir/${capture_name}.png" -resize "${scale}%" png:- |
          timeout 15s tesseract stdin stdout -l eng --psm 11 2>/dev/null >>"$evidence_dir/${capture_name}.ocr.txt" || true
      fi
    fi
    if [[ "$name" == admin-* ]] &&
       grep -Eiq '管理员初始化未成功|管理员状态回读失败' "$evidence_dir/${capture_name}.ocr.txt"; then
      cp "$evidence_dir/${capture_name}.png" "$evidence_dir/installed-oobe-failed.png"
      cp "$evidence_dir/${capture_name}.ocr.txt" "$evidence_dir/installed-oobe-failed.ocr.txt"
      echo 'Installed account setup reported a failure; preserving desktop and diagnostic evidence' >&2
      return 2
    fi
    if [[ "$name" == "install-finished" ]] &&
       grep -Eiq '安装失败|Installation Failed|错误的主脚本文件' "$evidence_dir/${capture_name}.ocr.txt"; then
      cp "$evidence_dir/${capture_name}.png" "$evidence_dir/install-failed.png"
      cp "$evidence_dir/${capture_name}.ocr.txt" "$evidence_dir/install-failed.ocr.txt"
      echo 'Calamares reported installation failure; see the captured guest screen' >&2
      return 2
    fi
    if [[ -n "$guard" ]] &&
       ! grep -Eiq "$guard" "$evidence_dir/${capture_name}.ocr.txt" &&
       ! tr -d '[:blank:]' <"$evidence_dir/${capture_name}.ocr.txt" |
         grep -Eiq "$(printf '%s' "$guard" | tr -d '[:blank:]')"; then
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
# Card clicks commit the explicit mode in Gtk; keyboard traversal does not
# preserve the intended selection when a fresh Live window takes focus.
click_label install-mode 'BIOS\s*/\s*MBR' mode-card eng ||
  click_label install-mode 'BIOS\s*/\s*MBR' mode-card chi_sim+eng || {
    echo 'A unique BIOS/MBR card was not detected; no install mode selected' >&2
    exit 1
  }
sleep 8
guest_capture after-legacy-mode || true
wait_for_screen_text partition-page 'MING[- ]BOOT|MING[- ]ROOT[- ]A|引导加载程序' 300 4 '36[.,]00.*(GiB|GIB|GAB|GB)' || {
  echo 'The selected disposable 36 GiB virtual disk layout was not confirmed; no partition action issued' >&2
  exit 1
}
printf '%s\n' 'EMPTY_36G_VIRTUAL_DISK_LAYOUT_CAPTURED'
click_label partition-page 'Next|Newt' footer
sleep 3

wait_install_summary() {
  wait_for_screen_text summary-page '摘要|概要|summary|将执行以下操作|安装引导程序' "$1" 3 'Erase disk /dev/vda.*install Ming OS'
}
if ! wait_install_summary 18; then
  # On a newly mapped Calamares window a pointer press may only focus it.
  # Retry the partition page's visible Next mnemonic once, only if the
  # freshly read framebuffer still proves the same disposable disk, labels
  # and partition step. The final summary's exact target remains mandatory.
  wait_for_screen_text partition-retry 'MING[- ]BOOT|MING[- ]ROOT[- ]A' 22 3 '/dev/vda' &&
    grep -Eiq '/dev/vda' "$evidence_dir/partition-retry.ocr.txt" &&
    grep -Eiq '(36[.,]00).*(GiB|GIB|GAB|GB)' "$evidence_dir/partition-retry.ocr.txt" &&
    grep -Eiq '(^|[[:space:]])(Next|Newt)($|[[:space:]])' "$evidence_dir/partition-retry.ocr.txt" &&
    send_monitor_keys alt-n
  if ! wait_install_summary 105; then
    echo 'Summary and exact test-disk target could not be confirmed; no install action issued' >&2
    exit 1
  fi
fi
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

wait_for_screen_text install-finished '安装完成|安装完毕|installation has finished|installation is complete|finished installing|All done|安装已完成|安装成功|现在重启' "$install_seconds" 20 || {
  if [[ -s "$evidence_dir/install-failed.png" ]]; then
    if click_label install-failed '查看日志|View Log|Show Log' installer-failure-log chi_sim+eng; then
      sleep 3
      if guest_capture install-failure-log; then
        timeout 18 tesseract "$evidence_dir/install-failure-log.png" stdout -l chi_sim+eng --psm 11 >"$evidence_dir/install-expanded.ocr.txt" 2>/dev/null || true
        rm -f "$evidence_dir/install-failure-log.png"
      fi
    fi
  else
    guest_capture install-last-safe || true
  fi
  echo 'Installer completion not confirmed; refusing to count or boot an incomplete disk' >&2
  exit 1
}
printf '%s\n' 'INSTALLER_COMPLETION_SCREEN_CAPTURED'

stop_guest

# Separate no-ISO process plus a positive framebuffer marker. No Live image
# can satisfy this boot phase.
prepare_disposable_pin() {
# This workflow prepares exactly one visible QA tile on the disposable
# user home; the operating system tree and installed shortcut stay untouched.
pin_dir=$(mktemp -d)
guestfish_cmd=(sudo env LIBGUESTFS_BACKEND=direct timeout 300 guestfish --ro -a "$disk_path" -m /dev/sda2)
"${guestfish_cmd[@]}" <<EOF
download /usr/share/applications/ming-store.desktop $pin_dir/installed-store.desktop
mount-ro /dev/sda4 /home
stat /home/user
-download /home/user/.config/ming-os/desktop-layout.json $pin_dir/prior-layout.json
EOF
"${guestfish_cmd[@]}" <<'EOF' >"$pin_dir/owner"
mount-ro /dev/sda4 /home
stat /home/user
EOF
uid=$(awk -F ': ' '$1=="uid"{print $2}' "$pin_dir/owner")
gid=$(awk -F ': ' '$1=="gid"{print $2}' "$pin_dir/owner")
[[ "$uid" =~ ^[1-9][0-9]{2,5}$ && "$gid" =~ ^[1-9][0-9]{2,5}$ ]]
sudo cat "$pin_dir/installed-store.desktop" >/dev/null
# Read only the downloaded launcher and disposable layout; the host QA has
# no access to any external home or existing user workspace.
sudo python3 tools/qa/ming-pin-installed-store.py "$pin_dir" | tee "$evidence_dir/pinned-entry-proof.log"
sudo env LIBGUESTFS_BACKEND=direct timeout 300 guestfish --rw -a "$disk_path" -m /dev/sda2 <<EOF
mount /dev/sda4 /home
mkdir-p /home/user/.config/ming-os
chown $uid $gid /home/user/.config
chown $uid $gid /home/user/.config/ming-os
upload $pin_dir/qa-layout.json /home/user/.config/ming-os/desktop-layout.json
chown $uid $gid /home/user/.config/ming-os/desktop-layout.json
chmod 0600 /home/user/.config/ming-os/desktop-layout.json
download /home/user/.config/ming-os/desktop-layout.json $pin_dir/observed-layout.json
EOF
sudo cmp "$pin_dir/qa-layout.json" "$pin_dir/observed-layout.json"
printf '%s\n' 'QA_PINNED_HOME_LAYOUT_BYTES_CONFIRMED' | tee -a "$evidence_dir/pinned-entry-proof.log"
sudo rm -rf -- "$pin_dir"

}
launch_guest installed c
wait_for_vm_monitor
qmp disk-only >"$evidence_dir/installed-media.txt"
if [[ "$online_qa" == 1 ]]; then
  qmp network-down
  qmp continue
  printf '%s\n' 'INSTALLED_QA_WIRED_LINK_DOWN_BEFORE_BOOT'
fi
qemu-img info -U "$disk_path" >"$evidence_dir/installed-disk-qemu-img.txt"
wait_for_screen_text installed-boot '欢迎使用 *Ming OS|开始设置|应用商店|欢迎回来|创建用户|用户账户|设置账户|显示名称|用户登录' 780 8 || {
  guest_capture installed-last-screen || true
  echo 'Newly installed disk did not show a recognized desktop or first-run screen' >&2
  exit 1
}
printf '%s\n' 'DISK_ONLY_SESSION_SCREEN_CAPTURED'
printf '%s\n' '{"status":"disk-boot-captured","evidence":"disk-only media manifest and guest screen"}' >"$evidence_dir/install-poc-result.json"

# Continue only on visible first-run controls in the isolated offline guest.
# The generated one-use password travels through QMP stdin, never artifact
# logs, files or shell arguments. The captured dialogs show masked fields.
is_first_run_name_auth_prompt() {
  # Do not type an administrator password into an unrelated policy prompt.
  # The actual first-run helper runs chfn -f for this disposable guest user.
  grep -Eiq '需要授权.*超级用户.*chfn[[:space:]]+-f.*\buser\b' "$1" &&
    # A focused entry's blinking caret can be OCR'd as a trailing pipe.
    grep -Eq '^[[:blank:]]*密[[:blank:]]*码[[:blank:]]*[:：]?[[:blank:]]*[|｜]?[[:blank:]]*$' "$1"
}

finish_first_run() {
  if grep -Eiq '设置[[:space:]]*账户|显示[[:space:]]*名称' "$evidence_dir/installed-boot.ocr.txt"; then
    local secret
    secret=$(python3 -c 'import secrets; print(secrets.token_hex(16))') || return 1
    click_label installed-boot 'OK|确定' dialog chi_sim+eng || return 1
    wait_for_screen_text admin-first '请输入.*管理员密码' 110 4 '管理员初始化|第.?1.?次' || return 1
    printf '%s' "$secret" | qmp secret || return 1
    wait_for_screen_text admin-second '再次输入.*密码' 90 4 '管理员初始化|第.?2.?次' || return 1
    printf '%s' "$secret" | qmp secret || return 1
    if [[ "$online_qa" == 1 ]]; then
      store_qa_secret=$secret
    fi
    # With a working graphical agent, the first-account flow can also ask
    # to authorize the actual display-name update. This precedes Welcome.
    local handoff='本机管理员已建立|管理操作会要求|欢迎使用[[:space:]]*Ming[[:space:]]*OS'
    wait_for_screen_text admin-handoff "${handoff}|需要授权.*超级用户.*chfn[[:space:]]+-f" 120 4 || return 1
    if is_first_run_name_auth_prompt "$evidence_dir/admin-handoff.ocr.txt"; then
      cp "$evidence_dir/admin-handoff.png" "$evidence_dir/first-account-name-auth.png"
      printf '%s\n' 'FIRST_ACCOUNT_GRAPHICAL_NAME_AUTH_CAPTURED'
      printf '%s' "$secret" | qmp secret || return 1
      wait_for_screen_text admin-handoff "$handoff" 140 4 || return 1
    elif ! grep -Eiq -- "$handoff" "$evidence_dir/admin-handoff.ocr.txt"; then
      echo 'First-run authorization prompt did not match the expected display-name command and password field' >&2
      return 1
    fi
    unset secret
    if ! grep -Eiq '欢迎使用 *MingOS' < <(tr -d '[:blank:]' <"$evidence_dir/admin-handoff.ocr.txt"); then
      if ! click_label admin-handoff '开始使用' oobe chi_sim+eng; then send_monitor_keys ret || return 1; fi
    fi
    printf '%s\n' 'FIRST_ACCOUNT_HANDOFF_CAPTURED'
  fi
  if grep -Eiq '应用商店' "$evidence_dir/installed-boot.ocr.txt" &&
     ! grep -Eiq '开始设置|显示名称|设置账户|创建用户|用户登录' "$evidence_dir/installed-boot.ocr.txt"; then
    return 0
  fi
  wait_for_screen_text welcome-start '欢迎使用[[:space:]]*Ming[[:space:]]*OS' 130 4 '让电脑更简单|让人人都会用' || return 1
  if ! click_label welcome-start '开始设置' oobe chi_sim+eng; then send_monitor_keys ret || return 1; fi
  wait_for_screen_text welcome-offline '跳过.?稍后设置' 90 4 '连接到网络|连接 Wi-Fi' || return 1
  # The default focused control is Connect, not Skip. Require a unique
  # visible Skip label, trying the recognized full-frame scale if needed.
  click_label welcome-offline '跳过\s*[，,、]?\s*稍后设置' oobe chi_sim+eng full ||
    click_label welcome-offline '跳过\s*[，,、]?\s*稍后设置' oobe chi_sim+eng || return 1
  # The final title and its Dock subtitle independently identify this exact
  # page even when the small text on the focused button is not read.
  wait_for_screen_text welcome-ready '一切就绪' 90 4 '底部[[:space:]]*Dock|找到常用应用' || return 1
  if ! click_label welcome-ready '开始使用 *Ming OS' oobe chi_sim+eng &&
     ! click_label welcome-ready '开始使用 *Ming OS' oobe chi_sim+eng full; then
    # This known final page has just one button, focused by the GTK app.
    send_monitor_keys ret || return 1
  fi
}
open_store_on_installed_desktop() {
  local mode=$1 deadline=$((SECONDS + 90)) region marker
  if [[ "$mode" == stock ]]; then
    region=store-desktop
    marker=INSTALLED_STORE_OPENED_FROM_DESKTOP_ICON
  else
    region=store-pinned
    marker=INSTALLED_STORE_OPENED_FROM_QA_PINNED_MING_DESKTOP_TILE
  fi
  while (( SECONDS < deadline )); do
    guest_capture installed-store-launcher || return 1
    if click_label installed-store-launcher 'Ming ?应用商店' "$region" chi_sim+eng; then
      if wait_for_screen_text installed-store '搜索软件|刷新目录' 45 3 'Ming 应用商店|精选|首页'; then
        printf '%s\n' "$marker"
        return 0
      fi
      echo 'Store label was actually double-clicked; no recognized home; do not relaunch' >&2
      return 1
    fi
    if [[ -s "$evidence_dir/installed-store-launch-sequence/seconds-since-click.tsv" ]]; then
      echo 'A launch capture already began; do not relaunch' >&2
      return 1
    fi
    sleep 4
  done
  return 2
}

if ! finish_first_run; then
  guest_capture installed-last-screen || true
  echo 'Disk boot evidence saved; first-run controls or account setup need review' >&2
  exit 1
fi

# The account completion dialog can have been behind Welcome. If visible,
# acknowledge it now so the delivered desktop frame has no setup overlay.
if wait_for_screen_text account-ack '本机管理员已建立|管理操作会要求' 12 2; then
  click_label account-ack '开始使用' oobe chi_sim+eng ||
    click_label account-ack '开始使用' oobe chi_sim+eng full ||
    send_monitor_keys ret
fi
sleep 8
guest_capture installed-desktop
if open_store_on_installed_desktop stock; then
  :
else
  status=$?
  guest_capture installed-last-screen || true
  if (( status != 2 )); then
    echo 'Stock launch attempted but not verified; keep timeline without relaunching' >&2
    exit 1
  fi
  cp "$evidence_dir/installed-store-launcher.png" "$evidence_dir/installed-stock-icon-not-confirmed.png"
  printf '%s\n' 'DEFAULT_DESKTOP_STORE_ICON_NOT_CONFIRMED'
  stop_guest
  prepare_disposable_pin
  launch_guest installed c
  wait_for_vm_monitor
  qmp disk-only >"$evidence_dir/installed-replay-after-pin-media.txt"
  wait_for_screen_text installed-after-pin 'Ming|应用商店' 780 8 || {
    guest_capture installed-last-screen || true
    echo 'The same installed disk did not return to visible desktop after the QA pin'
    exit 1
  }
  open_store_on_installed_desktop pinned || {
    guest_capture installed-last-screen || true
    echo 'QA-pinned Store tile not verified'
    exit 1
  }
fi
printf '%s\n' 'DISK_ONLY_DESKTOP_AND_STORE_CAPTURED'
# This smoke comes after visual capture. It cannot turn a failed first-frame
# result into a pass, and never clicks Install or enters authentication.
if click_label installed-store '搜索软件' store-search chi_sim+eng; then
  send_monitor_keys g e a n y
  if wait_for_screen_text master-store-search 'Geany' 45 3 '^[[:space:]]*安装[[:space:]]*$' &&
     [[ "$(grep -Eic '(^|[^a-z])geany([^a-z]|$)' "$evidence_dir/master-store-search.ocr.txt")" -ge 2 ]]; then
    printf '%s\n' 'STORE_SEARCH_RESULT_AND_INSTALL_ENTRY_VISIBLE_NO_TRANSACTION'
  else
    printf '%s\n' 'STORE_SEARCH_INSTALL_ENTRY_UNVERIFIED'
    guest_capture master-store-search-last || true
  fi
else
  printf '%s\n' 'STORE_SEARCH_INSTALL_ENTRY_UNVERIFIED'
  guest_capture master-store-search-last || true
fi
printf '%s\n' '{"status":"captured-for-manual-review","evidence":"disk-only boot, installed desktop, and native store frames"}' >"$evidence_dir/install-poc-result.json"
if [[ "$online_qa" == 1 ]]; then
  # This helper is a source-controlled runner script, not read from the guest.
  source "$(dirname -- "${BASH_SOURCE[0]}")/ming-store-installed-online.sh"
  run_online_store_qa
  unset store_qa_secret
  # Allow a clean write-back before the runner reads dpkg and the app journal.
  qmp powerdown
  shutdown_deadline=$((SECONDS + 120))
  while kill -0 "$qemu_pid" 2>/dev/null && (( SECONDS < shutdown_deadline )); do sleep 2; done
  if kill -0 "$qemu_pid" 2>/dev/null; then
    echo 'Installed guest did not power down cleanly after online transactions' >&2
    exit 1
  fi
  wait "$qemu_pid"
fi
stop_guest
