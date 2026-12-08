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


def run(guest):
    gate = R.H.is_live_install_picker
    intro = guest.wait_for("live-rehearsal-picker", gate, 540, prefer=gate)
    if not R.contains(intro, "当前为 Live 模式"):
        raise RuntimeError("unconfirmed Live session; no input emitted")
    guest.click_label("live-rehearsal-picker", ("取消", "Cancel"), .40)
    guest.wait_for("live-rehearsal-desktop", confirmed_live_desktop, 90,
                   prefer=confirmed_live_desktop)
    T.send_keys(guest.qmp, ("ctrl", "alt", "t"))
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
