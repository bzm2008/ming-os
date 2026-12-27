"""Offline KVM candidate only. Export a single restricted report, never guest files or frames."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

import coco_guest as guest
from update_fixture import appliance, identity, require

HERE = Path(__file__).resolve().parent
SMBIOS = "type=1,manufacturer=QEMU,product=MingQACoCo"
ENTRY = "/etc/xdg/autostart/ming-qa-coco.desktop"
PIN = HERE / "coco-candidate"
INSTALLER = "/usr/local/sbin/ming-package-installer"
SOURCE = HERE.parents[1] / "assets/ming-package-installer.py"
PATCH_COMMIT = "463752a821d1da0fb3dd45fe7c024cdfd398045e"
OLD_DIGEST = "4fa103376204ba609c54676e639d007a229b556fa6bec33bd7089112b781d4a5"
NEW_DIGEST = "b271d64b44c7c5e2c3e41c4b1746f68e13a986c9ad3ca99382b7b3362058f464"
BASE = ("52089195496", "986965b22738498f8c5b7f82781796ea990840be",
        "283bbfb1f314f405cc94dc038ebec25e3191d61cecde095e1ad1806a2368b03e", "1677297664")


def ci_only():
    return (os.environ.get("GITHUB_ACTIONS") == os.environ.get("CI") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-dev"
            and Path("/dev/kvm").is_char_device())


def candidate(media, memory, mode):
    pin, *extra = PIN.read_text().splitlines()
    run_id, sha, digest, size, default = pin.split()
    options = [line for line in extra if line and not line.startswith("#")]
    require(not options or options == ["component_overlay=ming-package-installer@" + PATCH_COMMIT],
            "unknown test component")
    build = json.loads((media / "build.json").read_bytes())
    require(memory in (2048, 4096) and default in guest.MODES and mode in guest.MODES
            and run_id.isdecimal() and re.fullmatch("[a-f0-9]{64}", digest)
            and re.fullmatch("[a-f0-9]{40}", sha) and sha == os.environ["CANDIDATE_SHA"]
            and build["source_commit"] == sha and build["iso_sha256"] == digest
            and build["iso_size"] == int(size) and build["architecture"] == "amd64"
            and build["version"] in ("27.0.0-beta.2", "27.0.0-beta.3", "27.0.0-rc.1")
            and build["release_eligible"] is False and build["profile"] == "vm-test",
            "candidate identity mismatch")
    report = dict(schema=4, run_id=run_id, source_commit=sha, iso_sha256=digest, iso_size=int(size),
                  memory_mib=memory, mode=mode, network="none", version=build["version"],
                  package="cocomusic", upstream="0.1.8", deb_size=guest.SIZE, deb_sha256=guest.DIGEST,
                  close_behavior="quit", test_seconds=guest.MODES[mode][1], component_overlay=bool(options),
                  component_test_passed=False, passed=False)
    if options:
        require((run_id, sha, digest, size) == BASE and build["version"] == "27.0.0-beta.3"
                and re.fullmatch("[a-f0-9]{40}", os.environ.get("GITHUB_SHA", "")),
                "component test is only allowed on the pinned Beta 3")
        report.update(component_source_commit=PATCH_COMMIT, tool_commit=os.environ["GITHUB_SHA"],
                      component_target=INSTALLER, component_prior_sha256=OLD_DIGEST,
                      component_sha256=NEW_DIGEST, component_applied=False)
    return report


def component(g, report):
    """Only called on the powered-off disposable slot A in prepare(). No change to media."""
    if not report["component_overlay"]:
        return
    require(SOURCE.is_file() and not SOURCE.is_symlink(), "expected local reviewed source")
    data = SOURCE.read_bytes()
    require(hashlib.sha256(data).hexdigest() == NEW_DIGEST, "unexpected component source")

    def verify(digest):
        require(g.realpath(INSTALLER) == INSTALLER and g.is_file(INSTALLER)
                and g.checksum("sha256", INSTALLER) == digest, "unexpected guest installer")
        info = g.statns(INSTALLER)
        require(info["st_uid"] == info["st_gid"] == 0 and info["st_nlink"] == 1
                and info["st_mode"] & 0o7777 == 0o755, "unexpected installer permissions")

    verify(OLD_DIGEST)
    g.write(INSTALLER, data)
    verify(NEW_DIGEST)
    report["component_applied"] = True


def stage(vm, name):
    vm.report["stage"] = name
    write_report(vm.report_path, vm.report)
    print("CoCo offline:", name, flush=True)


def write_report(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def check_guest(data):
    require(type(data) is dict and data.get("status") in guest.STATUS, "invalid phase")
    for key, value in data.items():
        if key in guest.CHOICES:
            require(type(value) is str and value in guest.CHOICES[key], "unexpected category")
            continue
        if key in ("apt_plan_libraries", "minimal_plan_libraries"):
            require(type(value) is list and len(value) <= len(guest.LIBRARIES)
                    and all(v in guest.LIBRARIES for v in value), "unexpected library")
            continue
        require((key in guest.FLAGS and type(value) is bool)
                or (key in guest.NUMBERS and type(value) in (int, float)
                    and math.isfinite(value) and -256 <= value < 10**9), "unexpected guest output")
    return data


def normal_cycles_passed(data, mode):
    count = guest.MODES[mode][0]
    return (data.get("store_state") == "installed"
            and data.get("store_installed") is True and data.get("store_named_coco") is True
            and all(data.get(key) is True for key in
            ("offline", "user", "package_verified", "store_started", "installed", "desktop",
             "renderer_restricted", "window_viewable", "wm_delete_supported", "binary_verified",
             "desktop_arguments_valid"))
            and data.get("opens") == data.get("exits") == count
            and data.get("observations", 0) >= count and data.get("first_window_ms", 0) > 0
            and data.get("first_pss_kib", 0) > 0 and data.get("cpu_peak_pct", -1) >= 0
            and "x11_diagnostic_window" not in data)


def passed(data, mode):
    duration = guest.MODES[mode][1]
    return (data.get("status") == "passed" and normal_cycles_passed(data, mode)
            and (not duration or (audio_session_passed(data)
                 and data.get("elapsed_s", 0) >= duration
                 and data.get("signal_hits", 0) >= (300 if duration == 3600 else 3)
                 and data.get("signal_samples") == data["signal_hits"]
                 and min(data.get("left_peak", 0), data.get("right_peak", 0)) > 30)))


def audio_session_passed(data):
    return (all(data.get(key) is True for key in (
                "audio_main_opened", "audio_delete_supported", "audio_forwarded", "audio_window_viewable",
                "audio_main_pid_unchanged", "audio_renderer_restricted", "audio_hda", "audio_closed",
                "tone_verified"))
            and data.get("audio_forward_rc") == 0 and data.get("audio_initial_width", 0) >= 500
            and data.get("audio_initial_height", 0) >= 320 and data.get("audio_renderer_count", 0) > 0
            and data.get("audio_role") in ("main", "mini", "docked")
            and data["audio_role"] == guest.window_role(data.get("audio_width", 0), data.get("audio_height", 0)))


def package_records(g):
    return [entry.splitlines() for entry in g.read_file("/var/lib/dpkg/status").split(b"\n\n")
            if entry.startswith(b"Package: cocomusic\n")]


def prepare(vm):
    # Offline upload to slot A after a real clean installation. Never execute package code here.
    with appliance(vm, False) as (g, build):
        for path in (str(guest.ROOT), str(guest.RESULT), ENTRY):
            require(not g.exists(path) and not g.is_symlink(path), "unexpected disposable fixture")
        require(not package_records(g) and not g.exists(str(guest.BINARY)), "CoCo already present")
        component(g, vm.report)
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755, str(guest.ROOT))
        g.upload(str(vm.deb), str(guest.DEB))
        g.chmod(0o644, str(guest.DEB))
        require(g.filesize(str(guest.DEB)) == guest.SIZE
                and g.checksum("sha256", str(guest.DEB)) == guest.DIGEST, "guest DEB mismatch")
        script = str(guest.ROOT / "coco_guest.py")
        g.write(script, (HERE / "coco_guest.py").read_bytes())
        g.write(ENTRY, f"""[Desktop Entry]
Type=Application
OnlyShowIn=Ming;
Name=Ming offline music player test
Exec=/usr/bin/python3 -IB {script} {vm.coco_check} {build['source_commit']}
""".encode())
        for path in (script, ENTRY):
            g.chmod(0o644, path)
        # Fixed lifecycle events only. Never forward guest text or commands to the runner.
        name = "ming-coco-done"
        unit = "/etc/systemd/system/" + name
        link = "/etc/systemd/system/multi-user.target.wants/" + name + ".path"
        for path in (unit + ".path", unit + ".service", link):
            require(not g.exists(path) and not g.is_symlink(path), "unexpected observer")
        g.write(unit + ".path", f"""[Unit]
Description=Observe offline CoCo test
ConditionVirtualization=vm
[Path]
PathExists={guest.RESULT}
""".encode())
        g.write(unit + ".service", b"""[Unit]
Description=Report end of offline CoCo test
ConditionVirtualization=vm
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQACoCo && echo MING_COCO_DONE >/dev/ttyS0'
""")
        for path in (unit + ".path", unit + ".service"):
            g.chmod(0o644, path)
        g.ln_s("../" + name + ".path", link)


def authorize(vm, secret):
    from performance_beta2 import frame
    from download_gui import matches
    from update_gui import auth_bar, center, color, ocr

    stage(vm, "store_review")
    vm.wait("review", "授权并安装|本地安装包|请确认软件来源", 65, 1)
    time.sleep(.8)
    im = frame(vm)
    title = ocr(im, (460, 170, 908, 287), "eng", 11, 4).lower()
    if "cocomusic" not in title or "0.1.8" not in title:
        title += ocr(im, (375, 162, 915, 421), "chi_sim+eng", 11, 3).lower()
    vm.report.update(package_label="cocomusic" in title, version_label="0.1.8" in title)
    require("cocomusic" in title and "0.1.8" in title, "unexpected software")
    bounds, n = color(im, (735, 500, 914, 656), (8, 116, 91), 2)
    require(n > 1800 and 90 < bounds[2] - bounds[0] < 175 and 28 < bounds[3] - bounds[1] < 65,
            "no installation confirmation")
    vm.report["review_geometry"] = True
    known = any(matches(im, (760, 548+dy, 872, 586+dy),
                        "17ff347deee4521988307aeade5f116d49a9f6eba0808722d4264eb18f41a324")
                for dy in (0, 38))
    require(known or "授权并安装" in ocr(im, bounds, "chi_sim", 7, 4), "unverified install button")
    vm.report["store_review"] = True
    vm.click(*center(bounds))
    stage(vm, "polkit")
    vm.wait("auth", "需要授权|超级用户|身份[：:]|密码[：:]|Authentication|Password", 40, 1)
    time.sleep(.8)
    im = frame(vm)
    bar = auth_bar(im)
    require(bar and 695 < bar[2] - bar[0] < 860, "unexpected authentication dialog")
    left, _, right, _ = bar
    # Verified empty lxpolkit field and the package helper + disposable user crops
    # from the existing download_gui.authorize test. No password frames are exported.
    helper = matches(im, (left+308, 288, left+465, 310),
                     "bc899cbc986639e16b994240f81abf64c601cb79d63ee605ec28cbe1c328f79c")
    user = matches(im, (left+69, 318, left+147, 345),
                   "3c0e5eb7995add2c3ea864ea1d5675e5cde1a4b45b6cbe0be970a2a5c0c4c80b")
    if not helper or not user:
        context = ocr(im, (left+4, 274, right-4, 345), "eng", 11, 4).lower()
        helper = "ming-package-installer" in context
        user = "mingtester" in context
    vm.report.update(helper_label=helper, user_label=user)
    require(helper and user and color(im, (left+80, 357, right-31, 386), (255, 255, 255))[1]
            >= (right-left-111)*29-50, "unverified local authorization")
    vm.click(644, 365)
    time.sleep(.5)
    active=frame(vm)
    require(auth_bar(active,focused=True)==bar and
            matches(active, (left+308, 288, left+465, 310),
                    'bc899cbc986639e16b994240f81abf64c601cb79d63ee605ec28cbe1c328f79c')
            and matches(active,(left+69,318,left+147,345),
                        '3c0e5eb7995add2c3ea864ea1d5675e5cde1a4b45b6cbe0be970a2a5c0c4c80b')
            and color(active,(left+80,357,right-31,386),(255,255,255))[1]
            >= (right-left-111)*29-50,'authorization window lost focus or input was not empty')
    for char in secret:
        vm.key(char)
    vm.click(right-51, 441)
    vm.report["submitted_once"] = True


def feedback(text):
    for state, words in (
            ("installed", ("软件已安装",)),
            ("admin", ("首次开机", "管理员权限")),
            ("authorization", ("授权被取消", "授权未完成", "安装器没有返回")),
            ("busy", ("其他任务", "正在被")),
            ("dependency_or_install", ("软件包依赖", "软件包和网络", "无法满足")),
            ("validation", ("安装包已变化", "软件包元数据", "重新读取")),
            ("space", ("空间不足", "无法暂存")),
            ("verification", ("安装后未能", "安装状态")),
            ("retry", ("重试安装",)), ("processing", ("正在处理", "正在请求"))):
        if any(word in text for word in words):
            return state
    return "unrecognized"


def observe_feedback(vm):
    from performance_beta2 import frame
    from update_gui import auth_bar, ocr

    vm.report["store_ui"] = "prompt_still_open"
    for delay in (1, 2, 4, 5, 8):
        time.sleep(delay)
        im = frame(vm)
        if auth_bar(im):
            continue
        vm.report["store_dialog_dismissed"] = True
        # Read only the lower feedback region, never any credentials or full-screen text.
        tone = feedback(ocr(im, (350, 476, 930, 654), "chi_sim", 11, 3))
        vm.report["store_ui"] = tone
        if tone not in ("unrecognized", "processing"):
            break


def wait_done(vm):
    deadline = time.monotonic() + guest.MODES[vm.coco_check][1] + 1750
    last = time.monotonic()
    while time.monotonic() < deadline:
        vm.alive()
        events = (vm.work / "coco.serial").read_bytes()
        if b"MING_COCO_DONE" in events:
            return
        if time.monotonic() - last > 42:
            vm.key("shift")  # Keep the virtual seat active without changing its lock policy.
            last = time.monotonic()
            print("Observing offline player", flush=True)
        time.sleep(2)
    raise RuntimeError("guest test timeout")


def inspect(vm):
    path = str(guest.RESULT)
    with appliance(vm, True) as (g, _):
        if vm.report["component_overlay"]:
            require(g.realpath(INSTALLER) == INSTALLER and g.checksum("sha256", INSTALLER) == NEW_DIGEST,
                    "component changed during measurement")
        records = package_records(g)
        vm.report["installed_on_disk"] = len(records) == 1 and {
            b"Architecture: amd64", b"Status: install ok installed", b"Version: 0.1.8"
        } <= set(records[0]) and bool(g.is_file(str(guest.BINARY)))
        vm.report["dpkg_record"] = bool(records)
        vm.report["dpkg_incomplete"] = any(
            line.startswith(b"Status:") and any(word in line for word in
                (b"unpacked", b"half-configured", b"half-installed", b"reinstreq", b"triggers-pending"))
            for record in records for line in record)
        logfile = "/var/log/ming-package-installer.log"
        if g.is_file(logfile) and g.realpath(logfile) == logfile:
            tail = g.pread(logfile, 65536, max(0, g.filesize(logfile) - 65536)).decode(errors="replace")
            # Classify the most recent Store-local staged DEB only. No log text leaves the probe.
            matches = list(re.finditer(r"install failed for /run/user/[0-9]+/ming-os/store/local-deb/"
                                       r"[0-9a-f]{32}\.deb:", tail))
            if matches:
                error = tail[matches[-1].end():].split("\n[", 1)[0]
                # APT can warn about access by its _apt download user even when
                # the failing step is later in dpkg. Never label that warning as the cause.
                vm.report["apt_staging_warning"] = "unsandboxed as root" in error.lower()
                failure = "\n".join(line for line in error.splitlines()
                                    if "unsandboxed as root" not in line.lower())
                vm.report["installer_log"] = guest.apt_reason(failure)
            elif "cocomusic" in tail:
                vm.report["installer_log"] = "package_recorded"
            else:
                vm.report["installer_log"] = "no_matching_failure"
        else:
            vm.report["installer_log"] = "missing"
        require(g.is_file(path) and g.realpath(path) == path and 2 < g.filesize(path) < 8192,
                "missing offline measurements")
        vm.report["guest"] = check_guest(json.loads(g.read_file(path)))


def install_and_measure(vm, secret):
    import run
    from performance_beta2 import login

    identity(vm)
    require(ci_only() and vm.memory in (2048, 4096) and vm.coco_check in guest.MODES
            and vm.firmware == "bios" and vm.size == (1280, 800) and not vm.flags
            and not any(v for k, v in vars(vm).items() if k.endswith("_check") and k != "coco_check")
            and re.fullmatch("[abcdefghjkmnpqrstuvwx23456789]{20}", secret), "wrong test environment")
    for name in ("live", "installed"):
        require(json.loads((vm.out / f"{name}-media.json").read_bytes())["network"] == "none",
                "expected offline installation")
    stage(vm, "fresh_shutdown")
    run.normal_power(vm, "shutdown")
    stage(vm, "local_package_staging")
    prepare(vm)
    vm.flags = ["-smbios", SMBIOS, "-audiodev", "none,id=silent",
                "-device", "intel-hda", "-device", "hda-output,audiodev=silent"]
    stage(vm, "offline_login")
    vm.boot("coco")
    args = vm.proc.args
    require(args[args.index("-nic")+1] == "none" and SMBIOS in args
            and "hda-output,audiodev=silent" in args and "none,id=silent" in args,
            "unexpected virtual hardware")
    login(vm, secret)
    authorize(vm, secret)
    del secret
    stage(vm, "store_feedback")
    observe_feedback(vm)
    stage(vm, "offline_observation")
    wait_done(vm)
    stage(vm, "guest_shutdown")
    vm.call("system_powerdown")
    require(vm.proc.wait(timeout=145) == 0, "guest shutdown failed")
    vm.stream.close()
    vm.sock.close()
    stage(vm, "disk_readback")
    inspect(vm)
    vm.report["store_passed"] = (vm.report["installed_on_disk"]
                                 and vm.report["guest"].get("store_state") == "installed"
                                 and vm.report["guest"].get("store_installed") is True
                                 and vm.report.get("submitted_once") is True)
    data = vm.report["guest"]
    vm.report["normal_cycles_passed"] = normal_cycles_passed(data, vm.coco_check)
    vm.report["audio_session_passed"] = audio_session_passed(data) if vm.report["test_seconds"] else None
    ok = vm.report["store_passed"] and passed(data, vm.coco_check)
    record_outcome(vm.report, ok)
    stage(vm, "component_verified" if vm.report["component_test_passed"] else
          "verified" if vm.report["passed"] else "guest_failed")
    require(ok, "incomplete offline candidate")


def record_outcome(report, ok):
    if report["component_overlay"]:
        require(report.get("component_applied") is True, "unverified component")
        report["component_test_passed"] = ok
    else:
        report["passed"] = ok


def main(root, memory, mode):
    import run

    require(ci_only(), "GitHub KVM only")
    media = root / "media"
    report_path = root / "report/report.json"
    report = candidate(media, memory, mode)
    report["stage"] = "local_verification"
    write_report(report_path, report)
    deb = root / "coco.deb"
    guest.verify_deb(deb)
    iso = run.verified_iso(media)
    require(iso.name == f"ming-os-{report['version']}-amd64.iso", "wrong filename")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as temp:
        work = Path(temp)
        out = work / "private"
        out.mkdir()
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = run.VM(work, out, "bios", memory)
        vm.coco_check = mode
        vm.deb, vm.report, vm.report_path = deb, report, report_path
        vm.interaction_check = vm.metrics = vm.extended = vm.observe_display = False
        try:
            stage(vm, "clean_install")
            run.exercise(vm, iso, 1)
            require(report["passed"] or report["component_test_passed"], "missing test result")
        finally:
            vm.stop()
            write_report(report_path, report)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
    except Exception as exc:
        print("CoCo offline probe stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
