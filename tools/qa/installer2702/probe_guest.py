"""Live QA only. Send bounded focus categories; never subscribe to key events."""
import json
import os
from pathlib import Path
import pwd
import subprocess
import select
import sys
import tty


def guard():
    # Never open a serial device before checking the offline test environment.
    dmi = Path("/sys/class/dmi/id")
    src = Path("/run/live/medium/.disk/qa-focus.py")
    if not (sys.flags.isolated and os.getuid()==os.geteuid()==0
            and src == Path(__file__).resolve() and src.is_file() and not src.is_symlink()
            and (dmi/"sys_vendor").read_text().strip()=="QEMU"
            and (dmi/"product_name").read_text().strip()=="MingQAForm"
            and "boot=live" in Path("/proc/cmdline").read_text().split()
            and Path("/run/live/medium/.disk/ming-installer-lab").is_file()
            and set(os.listdir("/sys/class/net"))=={"lo"} and Path("/dev/ttyS1").is_char_device()):
        raise ValueError("not the offline lab")


def command(args, **kwargs):
    try:
        return subprocess.check_output(args,timeout=1,stdin=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL,**kwargs).decode("utf8","replace").strip()
    except (OSError,subprocess.SubprocessError):
        return ""


def ime(deactivate=False):
    user = pwd.getpwnam("minglive")
    runtime = f"/run/user/{user.pw_uid}"
    env = dict(PATH="/usr/bin:/bin",HOME=user.pw_dir,DISPLAY=os.environ["DISPLAY"],
               XDG_RUNTIME_DIR=runtime, DBUS_SESSION_BUS_ADDRESS=f"unix:path={runtime}/bus")
    options = dict(user=user.pw_uid,group=user.pw_gid,extra_groups=[],env=env)
    if deactivate:
        command(["/usr/bin/fcitx5-remote","-c"],**options)
    raw = command(["/usr/bin/fcitx5-remote","-n"],**options)
    if not raw:
        return "unknown"
    if raw.startswith("keyboard-"):
        return "layout"
    return "pinyin" if "pinyin" in raw else "other"


def prop(d, window, name):
    from Xlib import X
    value = window.get_full_property(d.intern_atom(name), X.AnyPropertyType)
    return int(value.value[0]) if value is not None and len(value.value) else 0


def classify(d, window, pid):
    root = d.screen().root
    if isinstance(window,int):
        if window in (0,1):
            return ("none","pointer")[window]
        window = d.create_resource_object("window",window)
    for _ in range(6):
        if window.id == root.id:
            return "root"
        parts = tuple(name.lower() for name in (window.get_wm_class() or ()))
        if parts:
            if prop(d,window,"_NET_WM_PID") == pid:
                return "installer" if "calamares" in parts else "same_process"
            if any("fcitx" in s or "ming-ime" in s for s in parts):
                return "ime"
            return "other"
        window = window.query_tree().parent
    return "unknown"


def observe(d,pid,request):
    from Xlib import X
    root = d.screen().root
    active = prop(d,root,"_NET_ACTIVE_WINDOW")
    focus = d.get_input_focus().focus
    result = [classify(d,active,pid),classify(d,focus,pid)]
    check_id = prop(d, root, "_NET_SUPPORTING_WM_CHECK")
    known = False
    if check_id > 1:
        wm = d.create_resource_object("window", check_id)
        wm_name = wm.get_full_property(d.intern_atom("_NET_WM_NAME"), X.AnyPropertyType)
        known = bool(wm_name and bytes(wm_name.value) == b"ming-wm"
                     and prop(d, wm, "_NET_SUPPORTING_WM_CHECK") == check_id)
    model = protocol = hint = "unknown"
    if result[0] == "installer":
        target = d.create_resource_object("window",active)
        geo = target.get_geometry()
        model = ("main" if target.get_wm_transient_for() is None and geo.width >= 900
                 and geo.height >= 480 else "secondary")
        hints = target.get_wm_hints()
        if hints and int(hints["flags"]) & 1:
            hint = "input" if hints["input"] else "no_input"
        protocol = "take" if d.intern_atom("WM_TAKE_FOCUS") in (target.get_wm_protocols() or ()) else "no_take"
    # No XGrabKeyboard, window titles, input values or event monitoring.
    visible = False
    for w in root.query_tree().children:
        if w.get_attributes().map_state == X.IsViewable and any(
                "fcitx" in t.lower() or "ming-ime" in t.lower() for t in (w.get_wm_class() or ())):
            visible = True
            break
    keydev = command(["/usr/bin/xinput","list","--name-only"]).lower()
    qt = os.getenv("QT_IM_MODULE","")
    loaded = Path(f"/proc/{pid}/maps").read_text()
    try:
        caps = "on" if d.get_keyboard_control().led_mask & 1 else "off"
    except Exception:
        caps = "unknown"
    shortcuts = "held" if root.query_pointer().mask & (X.ControlMask|X.Mod1Mask|X.Mod4Mask) else "clear"
    result.extend((ime(request==b"L" and result==["installer","installer"]), "visible" if visible else "hidden",
                   "ps2" if "at translated" in keydev else "absent",
                   "usb" if "usb keyboard" in keydev else "absent",
                   qt if qt in ("fcitx","compose","ibus") else "other" if qt else "unset",
                   "fcitx" if "fcitx" in loaded else "ibus" if "ibus" in loaded else "other",
                   caps,shortcuts,"ming" if known else "unverified",model,hint,protocol))
    if request==b"A" and result[0]=="installer" and result[1] in ("none","pointer","root"):
        # A controlled activation request for the verified installer only.
        # Do not set input focus directly or touch another client.
        command(["/usr/bin/wmctrl","-ia",hex(active)])
    return result


def signal(wire, value):
    # COM2 may have pre-Live console bytes, including a partial final line.
    wire.write(b"\nMING-QF2 " + value + b"\n")


def main():
    guard()
    pid = os.getppid()
    with open("/dev/ttyS1","r+b", buffering=0) as wire:
        tty.setraw(wire.fileno())
        try:
            stage = b"build"
            if json.loads(Path("/etc/ming-os-build.json").read_text())["source_commit"] != \
                    "5669ed59e2f33d0004cc076e3dfb1892e824be9c":
                raise ValueError()
            stage = b"geometry"
            if [(Path("/sys/class/block")/dev/"size").read_text().strip() for dev in ("vda","vdb")] != \
                    ["100663296","1048576"]:
                raise ValueError()
            signal(wire,b"guarded")
            stage = b"xlib"
            from Xlib import display
            stage = b"display"
            d = display.Display()
            d.set_error_handler(lambda *_: None)
            signal(wire,b"connected")
        except Exception:
            signal(wire,b"failed "+stage)
            return
        for _ in range(96):
            if not select.select([wire],[],[],90)[0] or os.getppid()!=pid:
                signal(wire,b"failed expired")
                return
            request = wire.read(1)
            if request == b"X":
                return
            if request not in (b"Q",b"L",b"A"):
                # Ignore noise, never interpret arbitrary serial input.
                continue
            if Path(f"/proc/{pid}/exe").resolve() != Path("/usr/bin/calamares").resolve():
                signal(wire,b"failed parent")
                return
            for _ in range(3):
                try:
                    result = observe(d,pid,request)
                    signal(wire,("QF1 "+" ".join(result)).encode("ascii"))
                    break
                except Exception:
                    # XIDs can disappear between individual queries.
                    continue
            else:
                signal(wire,b"failed observation")


if __name__ == "__main__":
    main()
