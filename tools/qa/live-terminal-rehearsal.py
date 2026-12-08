#!/usr/bin/env python3
"""One harmless shell-echo rehearsal on a diskless offline 4 GiB Live guest."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import importlib.util
from PIL import Image, ImageOps

HERE = Path(__file__).resolve().parent
def load_sibling(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

R = load_sibling("stock_install_runner", "stock-install-runner.py")
T = load_sibling("live_terminal_transport", "installed-app-transport.py")


def diskless_command(out, iso, fw):
    return [
        "qemu-system-x86_64", "-machine", "q35,accel=tcg", "-cpu", "max",
        "-m", "4096", "-smp", "4", "-nic", "none", "-nodefaults",
        "-no-reboot", "-display", "none", "-device", "virtio-vga",
        "-device", "qemu-xhci,id=qa_usb", "-device", "usb-tablet", "-qmp", "stdio",
        "-serial", f"file:{out / 'serial.log'}",
        "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={fw / 'OVMF_CODE_4M.fd'}",
        "-drive", f"if=pflash,unit=1,format=raw,file={out / 'vars.fd'}",
        "-cdrom", str(iso), "-boot", "order=d",
    ]


class ObservedGuest(R.Guest):
    def wait_for(self, phase, predicate, seconds, *, prefer=None):
        logged = set()
        def trace(raw):
            note = raw[:900]
            if note and note not in logged and len(logged) < 16:
                logged.add(note)
                print("MING_QA_LIVE_TERMINAL_SAMPLE " + json.dumps(
                    {"phase": phase, "ocr": note}, ensure_ascii=False), flush=True)
            return predicate(raw)
        return super().wait_for(phase, trace, seconds, prefer=prefer)


def confirmed_live_desktop(raw):
    # The actual build hides desktop icons. A notification issued by the
    # stock launcher on chooser exit is also positive, scoped evidence.
    text = R.G.norm(raw)
    if R.H.is_live_install_picker(raw) or R.contains(
        raw, "请先选择安装方式", "当前为 Live 模式", "GNU GRUB",
        "UEFI interactive shell", "Kernel panic",
    ) or R.G.reject_during_error(raw):
        return False
    return R.desktop_icon(raw) or all(marker in text for marker in (
        "mingos安装器", "安装器已关闭", "可从桌面重新打开",
    ))


def dock_hint(raw):
    # Do not accept a lone “终端”, an error, or a partial app name.
    return R.G.norm(raw or "") in {"ming终端", "mingterminal"}


def hover_candidates(w, h):
    # Known centred bottom rail; positions are samples for pointer movement
    # only, never inferred identity or fixed click locations.
    for dy in (28, 49, 17):
        y = h - dy
        for i in range(21):
            x = w // 2 + round((i - 4) * w / 66)
            yield x, y


def move_pointer(qmp, w, h, x, y):
    qmp.query("input-send-event", events=[
        {"type": "abs", "data": {"axis": "x", "value": round(x * 32767 / (w - 1))}},
        {"type": "abs", "data": {"axis": "y", "value": round(y * 32767 / (h - 1))}},
    ])


def read_hover_label(guest, w, h, x, y):
    guest.qmp.query("screendump", filename=str(guest.shot))
    if R.ppm_dimensions(guest.shot) != (w, h):
        raise RuntimeError("display changed during Dock probe")
    full = R.H.scan_frame(guest.shot, 11, budget=5)
    if full and (R.H.is_live_install_picker(full) or R.G.installed_account_intro(full)
                 or R.G.reject_during_error(full) or R.contains(
                     full, "当前为 Live 模式", "GNU GRUB", "UEFI interactive shell", "Kernel panic",
                 )):
        raise RuntimeError("non-desktop screen while hovering; no launcher clicked")
    label = guest.out / "hover-label.png"
    with Image.open(guest.shot) as im:
        # Tooltips sit above the hovered item. Crop only the search band,
        # avoiding the Dock icons themselves and high-resolution wallpaper.
        box = (max(0, x - 70), max(0, y - 92), min(w, x + 70), max(1, y - 11))
        band = ImageOps.autocontrast(im.crop(box).convert("L"))
        band.resize((band.width * 2, band.height * 2)).save(label)
    return R.H.scan_frame(label, 11, budget=5)


def launch_from_dock(guest, capture_label=read_hover_label):
    w, h = R.ppm_dimensions(guest.out / "live-rehearsal-desktop.ppm")
    observed = []
    for x, y in hover_candidates(w, h):
        move_pointer(guest.qmp, w, h, x, y)
        time.sleep(1)
        raw = capture_label(guest, w, h, x, y)
        if raw and raw not in observed and len(observed) < 24:
            observed.append(raw)
        if not dock_hint(raw):
            continue
        # The label must disappear with the pointer away, then reappear on
        # the very same item. This excludes preexisting text and stale hints.
        move_pointer(guest.qmp, w, h, w // 5, h // 2)
        time.sleep(.8)
        if dock_hint(capture_label(guest, w, h, x, y)):
            continue
        move_pointer(guest.qmp, w, h, x, y)
        time.sleep(1.3)
        confirmation = capture_label(guest, w, h, x, y)
        if not dock_hint(confirmation):
            continue
        for down in (True, False):
            guest.qmp.query("input-send-event", events=[
                {"type": "btn", "data": {"button": "left", "down": down}},
            ])
        print("MING_QA_LIVE_TERMINAL_DOCK " + json.dumps({
            "hint": confirmation, "frame": [w, h], "observations": 3,
        }, ensure_ascii=False), flush=True)
        return
    print("MING_QA_LIVE_TERMINAL_DOCK_MISS " + json.dumps(observed, ensure_ascii=False), flush=True)
    raise RuntimeError("no independently confirmed Ming terminal tooltip; no launcher clicked")


def run(guest):
    gate = R.H.is_live_install_picker
    intro = guest.wait_for("live-rehearsal-picker", gate, 540, prefer=gate)
    if not R.contains(intro, "当前为 Live 模式"):
        raise RuntimeError("unconfirmed Live session; no input emitted")
    guest.click_label("live-rehearsal-picker", ("取消", "Cancel"), .40)
    guest.wait_for("live-rehearsal-desktop", confirmed_live_desktop, 90,
                   prefer=confirmed_live_desktop)
    launch_from_dock(guest)
    def terminal(raw):
        return R.G.installed_terminal_prompt(raw)
    raw = guest.wait_for("live-rehearsal-terminal", terminal, 110, prefer=terminal)
    identity = R.G.installed_terminal_identity(raw)
    if identity not in ("user@ming-os:~$", "ming@ming-os:~$"):
        raise RuntimeError("unexpected shell identity; no input emitted")
    R.focus_workload_terminal(guest, identity)
    receipt = lambda raw: (R.G.installed_terminal_identity(raw) == identity
                           and T.confirmed_ready(raw, identity.split("@", 1)[0]))
    time.sleep(1.6)
    T.send_keys(guest.qmp, ("ctrl", "u"))
    T._type_fixed(guest.qmp, T.READY)
    guest.wait_for("live-rehearsal-echo", receipt, 55, prefer=receipt)
    sha = hashlib.sha256((guest.out / "live-rehearsal-echo.ppm").read_bytes()).hexdigest()
    print("MING_QA_LIVE_TERMINAL_PROOF " + json.dumps({
        "scope": "Live terminal echo only; no install, no workload or app outcome",
        "guest_mib": 4096, "target_disk": "none", "network": "none",
        "echo_marker": "MINGQAREADY", "frame_sha256": sha,
    }), flush=True)


def main():
    iso, out = (Path(arg).resolve() for arg in sys.argv[1:])
    out.mkdir(mode=0o700, exist_ok=False)
    fw = Path(os.environ.get("MING_QA_OVMF_DIR", "/usr/share/OVMF"))
    shutil.copyfile(fw / "OVMF_VARS_4M.fd", out / "vars.fd")
    with (out / "qemu.log").open("w") as log:
        proc = subprocess.Popen(diskless_command(out, iso, fw), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=log)
        qmp = R.H.QMP(proc)
        try:
            if "QMP" not in qmp.read(time.monotonic() + 30):
                raise RuntimeError("QMP greeting missing")
            qmp.query("qmp_capabilities")
            mem = qmp.query("query-memory-size-summary")
            if mem["base-memory"] != 4096 * 1024**2 or mem.get("plugged-memory"):
                raise RuntimeError("unexpected memory topology")
            if not (out / "vars.fd").is_file():
                raise RuntimeError("disposable firmware variables missing")
            run(ObservedGuest(qmp, out, proc))
        finally:
            qmp.close()
            R.H.stop(proc)


if __name__ == "__main__":
    main()
