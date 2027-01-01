"""One disposable Live session. Stop on the manual identity page, before credentials."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manual import Lab, forward_button, require, show_manual_table
from manual_accept import accept_editor, make_fixture
from manual_form import move, private_frame, page_state, name_box, color, read_identity
from chooser import assign_mount
from media import media

OWNERS = ("installer", "same_process", "ime", "other", "unknown", "pointer", "root", "none")
VALUES = dict(active=OWNERS, focus=OWNERS, engine=("unknown","layout","pinyin","other"),
              ime_window=("visible","hidden"), legacy=("ps2","absent"), added=("usb","absent"),
              qt_env=("fcitx","compose","ibus","other","unset"), qt_library=("fcitx","ibus","other"),
              caps=("on","off","unknown"), modifiers=("held","clear"))


def decode(raw):
    tokens = raw.strip().split()
    require(len(tokens)==len(VALUES)+1 and tokens[0]==b"QF1", "bad focus receipt")
    output = {}
    for (key,allowed),token in zip(VALUES.items(),tokens[1:]):
        require(token in (s.encode() for s in allowed), "invalid focus category")
        output[key] = token.decode("ascii")
    return output


def query(channel, request=b"Q"):
    require(request in (b"Q", b"A", b"L"), "invalid operation")
    channel.write(request)
    raw = channel.readline(192)
    if raw.strip()==b"QF1 unavailable":
        channel.write(b"Q")
        raw = channel.readline(192)
    return decode(raw)


def has_target(snapshot):
    return snapshot["active"] == "installer" and snapshot["focus"] in ("installer","same_process")


def field(vm, box):
    frame = private_frame(vm)
    require(page_state(frame)["step"] == "user", "not on synthetic user page")
    try:
        if name_box(frame)==box:
            return "first"
    except RuntimeError:
        pass
    x,y = box[:2]
    if color(frame,(x-4,y+54,x+213,y+94),(38,112,158),5)[1]>280:
        return "second"
    return "other"


def focus_first(vm,box):
    require(page_state(private_frame(vm))["step"]=="user", "unexpected page before focus")
    vm.click(box[0]+90,box[1]+12)
    move(vm,1211,681)
    require(field(vm,box)=="first", "identity field not focused")


def send(vm, method, chord):
    if method=="input-send-event":
        vm.key(chord)
    else:
        require(method=="send-key","unexpected keyboard transport")
        keys = [dict(type="qcode",data=key) for key in chord.split("+")]
        vm.call("send-key",keys=keys,**{"hold-time":65})
        time.sleep(.18)


def trial(vm, box, channel, hardware, method):
    row = dict(hardware=hardware, method=method)
    vm.report["trials"].append(row)
    focus_first(vm,box)
    before = row["start"] = query(channel)
    # A lock state round trip tests whether X sees that keyboard at all.
    # Do not monitor event streams. The only keys sent here are lab inputs.
    if before["active"]=="installer" and before["caps"]=="off":
        send(vm,method,"caps_lock")
        time.sleep(.22)
        row["caps_changed"] = query(channel)["caps"]=="on"
        send(vm,method,"caps_lock")
        time.sleep(.22)
        row["caps_restored"] = query(channel)["caps"]=="off"
    if before["active"]!="installer" or before["focus"] in ("other","ime","unknown") or before["modifiers"]!="clear":
        row["result"]="no_confirmed_focus"
        return
    send(vm,method,"tab")
    time.sleep(.4)
    row["after_tab"] = field(vm,box)
    row["tab_owner"] = query(channel)
    focus_first(vm,box)
    refocused = row["refocused"] = query(channel)
    if not has_target(refocused) or refocused["modifiers"]!="clear":
        row["result"]="lost_focus"
        return
    send(vm,method,"ctrl+a")
    send(vm,method,"backspace")
    time.sleep(.3)
    empty = read_identity(private_frame(vm),box)
    row["cleared"] = not any(mark["pixels"] for mark in empty["marks"])
    if not row["cleared"]:
        row["result"]="not_cleared"
        return
    for char in "mingtester":
        send(vm,method,char)
    time.sleep(.4)
    row["end"] = query(channel)
    sampled = read_identity(private_frame(vm),box)
    row["positive_marks"] = [m["valid"] for m in sampled["marks"]]
    row["result"] = "confirmed" if sampled["verified"] else (
        "unverified_edit" if sampled["marks"][0]["pixels"] else "no_commit")
    # No images, field contents, key traces, or raw monitor records exported.


def probe(vm, iso):
    vm.report["phase"] = "boot"
    vm.boot("live",iso)
    path = vm.work/"focus.sock"
    require(path.is_socket() and path.resolve()==path, "missing private observer")
    with socket.socket(socket.AF_UNIX) as wire:
        wire.settimeout(9)
        wire.connect(str(path))
        with wire.makefile("rwb",buffering=0) as channel:
            vm.report["phase"] = "manual_table"
            show_manual_table(vm)
            vm.report["phase"] = "guest_handshake"
            require(channel.readline(64).strip()==b"QF1 guarded", "guest observer guard not seen")
            vm.report["guest_guard"] = True
            require(channel.readline(64).strip()==b"QF1 connected", "X11 unavailable")
            vm.report["connected"] = True
            vm.report["phase"] = "esp"
            vm.report["before_esp"] = query(channel)
            assign_mount(vm,1,accept_editor)
            vm.report["after_esp"] = query(channel)
            vm.report["phase"] = "root"
            assign_mount(vm,3,accept_editor)
            vm.report["after_root"] = query(channel)
            vm.report["phase"] = "form"
            vm.click(*forward_button(vm,"root-next"))
            vm.wait("account",r"密码|password",25,1)
            move(vm,1211,681)
            initial = private_frame(vm)
            require(page_state(initial)["step"]=="user", "expected manual account page")
            box = name_box(initial)
            vm.report["initial"] = query(channel)
            vm.report["initial_box"] = box
            for method in ("input-send-event","send-key"):
                trial(vm,box,channel,"default",method)
            vm.report["phase"] = "hotplug"
            vm.call("device_add",driver="usb-kbd",id="qa-kbd",bus="qa-ctrl.0")
            for _ in range(8):
                time.sleep(.65)
                vm.report["after_hotplug"] = query(channel)
                if vm.report["after_hotplug"]["added"]=="usb":
                    break
            for method in ("input-send-event","send-key"):
                trial(vm,box,channel,"usb_added",method)
            if not any(row["result"]=="confirmed" for row in vm.report["trials"]):
                # Request ordinary WM activation only if Calamares is the
                # active application but X focus is missing, then check again.
                query(channel,b"A")
                time.sleep(.6)
                vm.report["after_activation"] = query(channel)
                trial(vm,box,channel,"activation","send-key")
                if has_target(query(channel)):
                    query(channel,b"L")
                    time.sleep(.6)
                    vm.report["after_ime_close"] = query(channel)
                    trial(vm,box,channel,"ime_close","send-key")
            channel.write(b"X")
    require(vm.report["after_hotplug"]["added"]=="usb", "no guest USB keyboard enumeration")
    vm.report["diagnostic_complete"] = True
    vm.report["phase"] = "completed"


def main():
    require(len(sys.argv)==3 and sys.argv[2]=="remaster", "only the one-shot remaster")
    temp = Path(sys.argv[1])
    iso, receipt = media(temp,"remaster",diagnostic=True)
    out = temp/"manual-input"
    out.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(dir="/tmp",prefix="ming27-input-probe-") as scratch:
        work = Path(scratch)
        private = work/"private"
        private.mkdir(mode=0o700)
        vm = Lab(work, private, "uefi")
        vm.bound_iso = iso
        vm.input_probe = True
        vm.report = dict(passed=False, diagnostic_complete=False, installation_confirmed=False,
                         password_generated=False, source=receipt, trials=[], untouched=[])
        original = []
        try:
            original = make_fixture(vm)
            probe(vm, iso)
        except Exception as exc:
            vm.report["stopped"] = type(exc).__name__
            raise RuntimeError("input diagnostic incomplete; inspect sanitized report") from None
        finally:
            vm.stop()
            try:
                for before, after in zip(original,(vm.disk,vm.disposable_other)):
                    require(all(p.is_file() and p.parent==work and p.resolve()==p and p.stat().st_nlink==1
                                for p in (before,after)), "unexpected comparison target")
                    compared = subprocess.run(["qemu-img","compare","-f","qcow2","-F","qcow2",str(before),str(after)],
                                              timeout=130,stdin=subprocess.DEVNULL)
                    vm.report["untouched"].append(compared.returncode==0)
            finally:
                (out/"report.json").write_text(json.dumps(vm.report, indent=2)+"\n")
    require(vm.report["untouched"]==[True,True],"unexpected disk changes")


if __name__=="__main__":
    main()
