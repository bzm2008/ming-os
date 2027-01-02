"""Fresh release VM. Capture only allowlisted desktop surfaces and a bounded report."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from time import monotonic, sleep

from PIL import Image, ImageChops, ImageStat

import ab_guest
from ab_probe import bound, ci_only, save
import layout_probe as layout
import run
from owner_probe import login
import session_guest as guest
from update_fixture import appliance, require
from workspace_probe import read, verify_oobe

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "qa"))
from entrypoints27 import APPLICATIONS

ENTRY = "/etc/xdg/autostart/ming-session-ui.desktop"
UNIT = "/etc/systemd/system/ming-session-ui.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-session-ui.service"
HASH = re.compile(r"[0-9a-f]{64}")


def pin(text):
    require(re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n?", text),
            "expected one pinned image")
    number, commit, digest, size = text.split()
    return number, commit, digest, int(size)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def keep(vm, key, image):
    require(image.size == guest.SIZE and re.fullmatch("[a-z0-9-]+", key), "unexpected screenshot")
    filename = vm.evidence / ("verified-" + key + ".png")
    # Re-encode pixel data, never ship arbitrary guest PNG chunks or file data.
    Image.frombytes("RGB", image.size, image.convert("RGB").tobytes()).save(filename)
    vm.report["frames"][key] = sha(filename.read_bytes())


def observed_layouts(vm):
    """Use the same normal login, settings button and X11 geometry as the C04 layout gate."""
    vm.layout_report = {"frames": {}}
    plans = layout.plans(vm)
    vm.reference = layout.wait(vm, "first-desktop", lambda image: layout.desktop(image, plans["split"]))
    keep(vm, "default-before", vm.reference)
    for before, after in (("split", "classic"), ("classic", "unified"), ("unified", "split")):
        save(vm, "settings-" + after)
        image = layout.settings(vm, plans, before)
        saved = layout.choose(vm, plans, image, before, after)
        keep(vm, "settings-" + after, saved)
        vm.key("alt+f4")
        frame = layout.wait(vm, after + "-desktop", lambda image: layout.desktop(image, plans[after]))
        keep(vm, "desktop-" + after, frame)
        vm.report["layouts"].append(after)
    save(vm, "installed-poweroff")
    run.normal_power(vm, "shutdown")


def oobe(g):
    verify_oobe(g)
    marker = "/home/.ming-first-run/answer"
    require(g.realpath(marker) == marker and g.is_file(marker) and g.filesize(marker) == 35,
            "missing persistent marker")
    state = g.pread(marker, 1, 0)
    require(state in (b"S", b"D"), "unfinished first run")
    return state


def prepare(vm):
    require(ci_only(), "isolated CI only")
    with appliance(vm, False) as (g, build):
        vm.oobe_state = oobe(g)
        for path in (str(guest.ROOT), ENTRY, UNIT, LINK, str(guest.OUT)):
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), "unexpected fixture")
        g.mkdir_mode(str(guest.ROOT), 0o755)
        for name in (*ab_guest.SOURCES, *guest.SOURCES):
            file = name + ".py"
            source = HERE.parent / "qa" / file if name == "entrypoints27" else HERE / file
            path = str(guest.ROOT / file)
            g.write(path, source.read_bytes())
            g.chmod(0o644, path)
        command = f'/usr/bin/python3 -IB {guest.ROOT}/session_guest.py {build["source_commit"]}'
        g.write(ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                        "Name=Installed desktop acceptance\nExec=" + command + " desktop\n").encode())
        g.write(UNIT, f"""[Unit]
Description=Fixed progress words from the disposable session
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
User=mingtester
NoNewPrivileges=yes
ExecStart={command} relay
RuntimeMaxSec=390
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s("../" + Path(UNIT).name, LINK)


def fixture(work):
    """Create a tiny read-only ISO9660 filesystem, never mount anything on the host."""
    folder = work / "fixture"
    folder.mkdir(mode=0o755)
    canvas = Image.new("RGB", (640, 480))
    for index, color in enumerate(guest.COLORS):
        x, y = (index % 2) * 320, (index // 2) * 240
        canvas.paste(color, (x, y, x+320, y+240))
    canvas.save(folder / "wall.png")
    (folder / "wall.png").chmod(0o644)
    disk = work / "wallpaper.iso"
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-R", "-V", "MINGWALL",
                    "-o", str(disk), str(folder)], check=True, timeout=20,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    require(disk.resolve(strict=True) == disk and disk.is_file() and 0 < disk.stat().st_size < 2097152,
            "invalid synthetic USB filesystem")
    return disk


def media(vm):
    return {d["inserted"]["file"]: d["inserted"]["ro"] for d in vm.call("query-block") if "inserted" in d}


def connect_usb(vm):
    bound(vm, "ab")
    require(media(vm) == {str(vm.disk): False}, "unexpected storage before hotplug")
    disk = fixture(vm.work)
    vm.report["usb_sha256"] = sha(disk.read_bytes())
    vm.call("blockdev-add", **{"node-name": "wall", "driver": "raw", "read-only": True,
              "file": {"driver": "file", "filename": str(disk), "read-only": True}})
    vm.call("device_add", driver="usb-storage", drive="wall", id="paperusb", removable=True)
    require(media(vm) == {str(vm.disk): False, str(disk): True}, "USB is not isolated and read only")
    vm.report["usb_read_only"] = True


def qmp_reason(error):
    """The monitor can echo host filenames or arbitrary text. Export only a category."""
    detail = error.args[0] if error.args else None
    if not isinstance(detail, dict):
        return "invalid-state"
    if detail.get("class") == "CommandNotFound":
        return "unsupported"
    text = str(detail.get("desc", "")).lower()
    if any(phrase in text for phrase in ("in use", "busy", "still attached")):
        return "busy"
    if any(phrase in text for phrase in ("not found", "does not exist", "cannot find", "failed to find",
                                          "could not find", "no such node")):
        return "not-found"
    return "qmp-error"


def usb_state(vm, disk, trace):
    """Check peripheral, guest-facing BlockBackend and raw host node independently."""
    trace["operation"] = "query-peripheral"
    present = any(d["name"] == "paperusb" for d in vm.call("qom-list", path="/machine/peripheral"))
    trace["peripheral"] = present
    trace["operation"] = "query-media"
    attached = media(vm)
    require(attached in ({str(vm.disk): False, str(disk): True}, {str(vm.disk): False}),
            "unexpected guest storage")
    visible = str(disk) in attached
    trace["media"] = visible
    trace["operation"] = "query-node"
    matches = [item for item in vm.call("query-named-block-nodes") if item.get("node-name") == "wall"]
    require(len(matches) <= 1 and all(node.get("drv") == "raw" and node.get("ro") is True
            and node.get("file") == str(disk) for node in matches), "unexpected host node")
    trace["node"] = bool(matches)
    return present, visible, bool(matches)


def eject_usb(vm):
    disk = vm.work / "wallpaper.iso"
    trace = vm.report["usb_cleanup"] = dict(operation="initial", attempts=0, busy=0)
    save(vm, "usb-unplug")
    require(media(vm) == {str(vm.disk): False, str(disk): True}, "wrong USB")
    require(sha(disk.read_bytes()) == vm.report["usb_sha256"], "source changed")
    require(usb_state(vm, disk, trace) == (True, True, True), "missing initial USB state")
    trace["operation"] = "device_del"
    vm.call("device_del", id="paperusb")
    # device_del is asynchronous. Loss of a QOM name alone does not prove
    # the guest backend has released its reference to the raw block node.
    deadline = monotonic() + 12
    accepted = False
    while True:
        present, visible, node = usb_state(vm, disk, trace)
        if not (present or visible or node):
            break
        require(monotonic() < deadline, "unplug stalled")
        if present or visible or accepted:
            sleep(.15)
            continue
        trace["operation"] = "blockdev-del"
        trace["attempts"] += 1
        try:
            vm.call("blockdev-del", **{"node-name": "wall"})
            accepted = True
        except RuntimeError as error:
            reason = trace["last_response"] = qmp_reason(error)
            if reason == "busy":
                trace["busy"] += 1
            elif reason == "not-found":
                # A node may disappear between enumeration and removal.
                # Do not resubmit. Require its observed absence on readback.
                accepted = True
            else:
                raise
        sleep(.15)
    trace["operation"] = "verify"
    require(media(vm) == {str(vm.disk): False} and sha(disk.read_bytes()) == vm.report["usb_sha256"],
            "source changed or not removed")
    trace["operation"] = "released"
    vm.report["usb_detached"] = True
    save(vm, "usb-detached")


def observe(vm, phase):
    cleanup_failed = False
    deadline = monotonic() + 250
    pending = b""
    with (vm.work / "ab.serial").open("rb") as serial:
        while monotonic() < deadline:
            vm.alive()
            pending += serial.read(65536)
            while b"!" in pending:
                line, pending = pending.split(b"!", 1)
                word = line.rsplit(b"MING_UI_", 1)
                if len(word) != 2:
                    continue
                value = word[1].decode("ascii", errors="ignore")
                if value == "DONE":
                    return not cleanup_failed
                if value in (guest.APPLY if phase == "apply" else guest.RESTORE):
                    save(vm, phase + "-" + value)
                    if value == "eject":
                        require("usb_cleanup" not in vm.report, "duplicate ejection request")
                        vm.report["guest_unmount_ack"] = True
                        try:
                            eject_usb(vm)
                        except RuntimeError as error:
                            # The ordinary session has already unmounted the medium.
                            # Wait for its bounded result and collect partial evidence
                            # after a clean shutdown; never advance to the restore boot.
                            vm.report["usb_cleanup"]["failure"] = qmp_reason(error)
                            save(vm, "usb-release-failed")
                            cleanup_failed = True
            pending = pending[-80:]
            sleep(.25)
    raise TimeoutError()


def validate(data, phase):
    sequence = guest.APPLY if phase == "apply" else guest.RESTORE
    require(type(data) is dict and set(data) <= {"steps", "frames", "icons", "copy", "failure", "line", "passed"}
            and type(data["passed"]) is bool and type(data["steps"]) is list
            and tuple(data["steps"]) == sequence[:len(data["steps"])]
            and type(data["frames"]) is dict and set(data["frames"]) <= set(guest.FRAMES[phase])
            and type(data["icons"]) is dict and set(data["icons"]) <= set(APPLICATIONS)
            and all(type(h) is str and HASH.fullmatch(h) for h in
                    (*data["icons"].values(), *data["frames"].values(), data.get("copy", "0"*64)))
            and data.get("failure", "other") in guest.ERRORS
            and type(data.get("line", 0)) is int and 0 <= data.get("line", 0) < 2000, "unrecognized guest evidence")
    if data["passed"]:
        require(tuple(data["steps"]) == sequence and "failure" not in data and "line" not in data
                and "copy" in data and set(data["frames"]) == set(guest.FRAMES[phase])
                and (set(data["icons"]) == set(APPLICATIONS) if phase == "apply" else not data["icons"]),
                "missing observation")
    return data


def inspect(vm, phase, diagnostics=False):
    with appliance(vm, diagnostics or phase == "restore") as (g, build):
        require(oobe(g) == vm.oobe_state, "first run changed")
        folder = guest.OUT / phase
        data = validate(json.loads(read(g, str(folder / "result.json"), 65536)), phase)
        vm.report[phase] = {key: data[key] for key in ("steps", "line", "failure", "passed") if key in data}
        save(vm, "readback-" + phase)
        for name, digest in data["frames"].items():
            raw = read(g, str(folder / (name + ".png")), 8 * 1024**2)
            require(sha(raw) == digest, "evidence changed")
            with Image.open(io.BytesIO(raw)) as original:
                require(original.size == guest.SIZE and original.format == "PNG", "invalid frame geometry")
                image = original.convert("RGB")
            if name in ("redraw", "detached", "after-reboot"):
                require(guest.synthetic(image), "wrong wallpaper pixels")
            if name == "default":
                box = (220, 150, 920, 645)
                delta = ImageChops.difference(image.crop(box), vm.reference.crop(box))
                require(max(ImageStat.Stat(delta).mean) < 3 and not guest.synthetic(image),
                        "desktop did not recover the installed wallpaper")
            keep(vm, name, image)
        for key, digest in data["icons"].items():
            path = ("512x512/apps/ming-tea.png" if key == "ming-tea" else "scalable/apps/" + key + ".svg")
            require(sha(read(g, "/usr/share/icons/hicolor/" + path, 4 * 1024**2)) == digest,
                    "active icon does not match package")
            vm.report["icons"][key] = digest
        save(vm, "checked-" + phase)
        if diagnostics:
            return
        require(data["passed"], "guest check failed")
        copy = guest.PERSONAL / (data["copy"] + ".png")
        require(sha(read(g, str(copy), 1024**2)) == data["copy"], "wrong personal copy")
        prefs = json.loads(read(g, str(guest.CONFIG), 1024**2))
        appearance = prefs["appearance"]
        require(prefs["dock"]["layout"] == "split" and prefs["care"]["enabled"] is False,
                "preferences not restored")
        if phase == "apply":
            require(appearance["wallpaper"] == str(copy) and appearance["wallpaper_fit"] == "contain"
                    and vm.report.get("usb_detached") is True, "wallpaper not saved")
            vm.report["copy_sha256"] = data["copy"]
            flag = str(guest.ROOT / "restore")
            require(not g.exists(flag) and not g.is_symlink(flag), "unexpected retry")
            g.touch(flag)
        else:
            require(data["copy"] == vm.report["copy_sha256"] and appearance["wallpaper"] == str(guest.BUILTIN)
                    and appearance["wallpaper_fit"] == "cover", "copy lost or reset not persisted")
            vm.report.update(reboot_verified=True, default_restored=True, oobe_preserved=True)


def exercise_session(vm, secret):
    bound(vm, "installed")
    save(vm, "installed")
    observed_layouts(vm)
    save(vm, "prepare")
    prepare(vm)
    for phase in ("apply", "restore"):
        save(vm, phase + "-login")
        vm.boot("ab")
        bound(vm, "ab")
        login(vm, secret)
        if phase == "apply":
            connect_usb(vm)
        else:
            require(media(vm) == {str(vm.disk): False}, "removable disk present on reboot")
        released = observe(vm, phase)
        bound(vm, "ab")
        save(vm, phase + "-power")
        run.normal_power(vm, "reboot" if released and phase == "apply" else "shutdown")
        (vm.work / "ab.serial").rename(vm.work / (phase + ".serial"))
        inspect(vm, phase, diagnostics=not released)
        if not released:
            save(vm, "usb-release-failed")
            raise RuntimeError("incomplete QMP release")
    vm.report.update(clean_shutdown=True, passed=True)
    save(vm, "finished")


def main(folder):
    require(ci_only(), "private CI only")
    run_id, commit, digest, size = pin((HERE / "session-ui-request").read_text())
    media_dir = folder / "session-media"
    require(media_dir.resolve(strict=True) == media_dir and not (media_dir / "build.json").is_symlink(),
            "untrusted media directory")
    build = json.loads((media_dir / "build.json").read_bytes())
    require((commit, digest, size, "27.0.0") == (build["source_commit"], build["iso_sha256"],
            build["iso_size"], build["version"]), "pin mismatch")
    os.environ["CANDIDATE_SHA"] = commit
    iso = run.verified_iso(media_dir)
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as temp:
        work = Path(temp)
        private = work / "private"
        private.mkdir(mode=0o700)
        shutil.copyfile(media_dir / "build.json", private / "build.json")
        vm = run.VM(work, private, "bios", 2048)
        vm.ab_check = "session-ui"
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.performance_check = None
        vm.evidence = folder / "session-results"
        vm.evidence.mkdir()
        vm.report = dict(schema=1, side="installed-session", stage="start", passed=False, network="none",
                         firmware="bios", graphics="std VGA", memory_mib=2048, kvm=True, layouts=[], icons={},
                         version="27.0.0", iso_run=run_id, source_commit=commit, iso_sha256=digest, iso_size=size,
                         build_id=build["build_id"], qa_commit=os.environ["GITHUB_SHA"],
                         qa_run=os.environ["GITHUB_RUN_ID"], frames={})
        try:
            save(vm, "install")
            run.exercise(vm, iso, 1)
            require(vm.report["passed"], "no completed check")
        except Exception as exc:
            kind = type(exc).__name__
            vm.report["failure_class"] = kind if kind in guest.ERRORS else "other"
            trace = exc.__traceback__
            while trace:
                if Path(trace.tb_frame.f_code.co_filename).name == "session_probe.py":
                    vm.report["failure_line"] = trace.tb_lineno
                trace = trace.tb_next
            if hasattr(vm, "layout_report"):
                vm.report["layout_stage"] = vm.layout_report.get("stage")
            save(vm, vm.report["stage"])
            raise
        finally:
            vm.stop()


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 2, "expected CI runner temporary directory")
        main(Path(sys.argv[1]).resolve(strict=True))
    except Exception as exc:
        print("Installed desktop check stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
