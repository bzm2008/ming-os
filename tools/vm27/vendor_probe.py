"""Exact release/RC3 candidate, disposable disk and one approved direct DEB per CI job."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import socket
import sys
import tempfile
import time

import vendor_forward
import vendor_guest as guest
from update_fixture import appliance, identity, require
from initial_owner import bind_fixture, path_for, username


HERE = Path(__file__).resolve().parent
DIAGNOSTICS = runpy.run_path(str(HERE.parent / "qa/vendor27/launch_diagnostics.py"))
BOUNDARY = runpy.run_path(str(HERE.parent / "qa/vendor27/permission_boundary.py"),run_name="vendor_scope_host")
RESIDENCE_PATH = HERE.parent / "qa/brands27/session_probe.py"
RESIDENCE = runpy.run_path(str(RESIDENCE_PATH), run_name="vendor_residence_host")
PANEL_PATH = HERE.parent / "qa/workbuddy27/buddy_settings.py"
TRAY_PATH = RESIDENCE_PATH.with_name("tray_action.py")
TRAY = runpy.run_path(str(TRAY_PATH), run_name="vendor_tray_host")
SHELL_MODULES = ("__init__", "taskbar27", "tray27", "tray27_bus", "tray27_gtk")
PIN = HERE / "vendor-candidate"
RELEASE_PIN = HERE / "vendor-release-candidate"
RELEASE_BRANCH = "refs/heads/codex/ming-os-27-release"
RC3_BRANCH = "refs/heads/codex/ming-os-27-rc3"
OFFICE_BRANCH = "refs/heads/dot/2702-apps-office-20270101"
OFFICE_MEDIA = ("52952548523 " + guest.OFFICE_COMMIT + " "
                "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488")
DMI = "type=1,manufacturer=QEMU,product=MingQAVendor"
VERSION = "27.0.0-rc.3"
PHASE = "vendor-session"
OFFLINE = {"vendor-reopen": "reopen", "vendor-remove": "remove"}
FILES = {guest.STORE: "ming-store.py", guest.HELPER: "ming-store-control.py",
         "/usr/local/lib/ming-os/ming-store-core.py": "ming-store-core.py",
         str(guest.CATALOG): "ming-store-catalog/vendor-official.json"}


def ci_only():
    return (__debug__ and sys.platform == "linux" and os.geteuid() == 0
            and os.environ.get("CI") == os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and (os.environ.get("GITHUB_REF") in {RC3_BRANCH, RELEASE_BRANCH}
                 or (os.environ.get("GITHUB_REF") == OFFICE_BRANCH
                     and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"))
            and Path("/dev/kvm").is_char_device())


def candidate(pin, build, sha, app):
    require(re.fullmatch(r"[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}\n?", pin), "pin")
    number, commit, digest, size = pin.split()
    require(build.get("version") in guest.CANDIDATE_PROFILES, "candidate")
    version = build["version"]
    profile, tag = guest.CANDIDATE_PROFILES[version]
    office = version == guest.OFFICE_VERSION
    if office:
        require(pin.strip() == OFFICE_MEDIA and app == guest.OFFICE_APP
                and build["build_id"] == guest.OFFICE_BUILD, "office candidate")
    require(app in guest.APPS and (tag == "release" or app in {"wechat", "qq", "tencent-meeting"})
            and build["source_commit"] == sha == commit and build["iso_sha256"] == digest
            and type(build["iso_size"]) is int and build["iso_size"] == int(size)
            and build["profile"] == profile and (tag != "release" or build.get("xiahai_included") is False)
            and build["architecture"] == "amd64" and build["release_eligible"] is True
            and re.fullmatch(("2701-" if office else "2700-") + tag + "-" + commit[:12] + r"-[0-9]{8}T[0-9]{6}Z", build["build_id"]),
            "candidate")
    package, _, app_version, desktop, checksum, origins = guest.APPS[app]
    return dict(schema=1, app=app, package=package, package_version=app_version, desktop=desktop,
                package_sha256=checksum, iso_run=number, source_commit=sha, iso_sha256=digest,
                build_id=build["build_id"], version=version, iso_size=int(size), profile=profile,
                architecture="amd64", memory_mib=4096, disk_gib=48, stage="candidate", events=[],
                gui="installed GTK controls", origins=origins, egress="restricted HTTPS only during install",
                real_accounts=False, vendor_agreement_accepted=False, passed=False)


def save(vm, stage):
    vm.report["stage"] = stage
    tmp = vm.report_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(vm.report, indent=2, sort_keys=True) + "\n")
    tmp.replace(vm.report_path)
    print("Vendor session", vm.vendor_check, stage, flush=True)


def endpoints(app):
    result = {}
    for host in guest.APPS[app][-1]:
        require(host in vendor_forward.HOSTS, "origin")
        addresses = [a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)]
        require(bool(addresses), "dns")
        for value in addresses:
            vendor_forward.public_address(value)
        result[host] = addresses[0]
    return result


def network(app, addresses, permit):
    require(tuple(addresses) == guest.APPS[app][-1] and re.fullmatch(
        r"/tmp/ming27-[a-z0-9_]{8}/vendor-access", str(permit)), "wrong origins")
    script = HERE / "vendor_forward.py"
    require(re.fullmatch(r"[/A-Za-z0-9_.-]+", str(script)) and script.is_file()
            and script.resolve() == script, "relay location")
    options = ["user", "id=vendorlan", "restrict=on", "ipv6=off"]
    hosts = []
    for i, (host, address) in enumerate(addresses.items(), start=100):
        require(host in vendor_forward.HOSTS, "origin")
        address = vendor_forward.public_address(address)
        local = str(ipaddress.IPv4Address("10.0.2.0") + i)
        hosts.append(f"{local} {host}\n")
        options.append(f"guestfwd=tcp:{local}:443-cmd:/usr/bin/python3 -IB {script} {host} {address} {permit}")
    return ["-netdev", ",".join(options), "-device", "virtio-net-pci,netdev=vendorlan,id=vendorlink",
            "-smbios", DMI], "".join(hosts)


def configure(vm, iso, args):
    require(ci_only() and iso is None and vm.vendor_check in guest.APPS and not vm.flags
            and vm.phase == PHASE and vm.permit == vm.work / "vendor-access"
            and not vm.permit.exists() and args.count("-nic") == 1
            and not any(k in args for k in ("-netdev", "-net", "-cdrom")), "restricted VM only")
    identity(vm)
    i = args.index("-nic")
    require(args[i+1] == "none", "prior NIC")
    args[i:i+2] = network(vm.vendor_check, vm.addresses, vm.permit)[0]


def bound(vm, phase):
    build = identity(vm)
    offline = phase in OFFLINE
    flags = ["-smbios", DMI] if offline else []
    require(not offline or (vm.vendor_check == "workbuddy" and vm.phase == phase
            and vm.report.get("link_down") is True and not vm.permit.exists()), "offline only")
    require(ci_only() and vm.vendor_check in guest.APPS and phase in ("installed", PHASE, *OFFLINE)
            and not any(v for k, v in vars(vm).items() if k.endswith("_check") and k != "vendor_check")
            and vm.firmware == "bios" and vm.memory == 4096 and vm.size == (1280, 800)
            and vm.flags == flags and not vm.metrics and not vm.extended and not vm.observe_display
            and vm.report["build_id"] == build["build_id"] and vm.report["iso_sha256"] == build["iso_sha256"],
            "unexpected VM")
    nic = ["-nic", "none"] if phase != PHASE else network(
        vm.vendor_check, vm.addresses, vm.permit)[0]
    expected = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-m", "4096", "-smp", "4",
                "-vga", "std", "-display", "none", *nic, "-no-reboot", "-device", "qemu-xhci",
                "-device", "usb-tablet", "-qmp", f"unix:{vm.work}/qmp,server=on,wait=off", "-drive",
                f"file={vm.disk},if=virtio,format=qcow2", "-serial", f"file:{vm.work}/{phase}.serial", *flags, "-boot", "order=c"]
    record = json.loads((vm.out / f"{phase}-media.json").read_bytes())
    require(vm.proc.args == expected and record == dict(phase=phase, firmware="bios", memory_mib=4096,
            network="restricted" if phase == PHASE else "none",
            drives=[dict(name="disposable.qcow2", type="qcow2", readonly=False)])
            and json.loads((vm.out / "live-media.json").read_bytes())["network"] == "none"
            and json.loads((vm.out / "wizard.json").read_bytes())["blank_disk_only"] is True, "media")
    vm.alive()


def verify_payload(vm, g):
    for path, source in FILES.items():
        require(g.realpath(path) == path and g.is_file(path) and g.statns(path)["st_uid"] == 0
                and g.read_file(path) == (vm.source / "assets" / source).read_bytes(), "installed source changed")
    if getattr(vm, "vendor_check", None) in guest.APPS and vm.report.get("profile") == "release-candidate":
        store = g.read_file(guest.STORE)
        core = g.read_file(str(guest.CORE))
        extras = []
        if b"ming_market27.py" in store or vm.vendor_check == "workbuddy":
            extras.append("ming_market27.py")
            vm.report["expected_title"] = guest.TITLES[vm.vendor_check]
            vm.report["search_query"] = guest.QUERIES[vm.vendor_check]
        if b"ming_install_review.py" in core or vm.vendor_check == "workbuddy":
            extras += ["ming_install_review.py", "ming_apt_plan.py"]
        for name in extras:
            dest = str(guest.CORE.with_name(name))
            require(g.is_file(dest) and g.realpath(dest) == dest and g.statns(dest)["st_uid"] == 0
                    and g.read_file(dest) == (vm.source / "assets" / name).read_bytes(), "changed Store module")
    if getattr(vm, "vendor_check", None) == "workbuddy" and vm.report.get("profile") == "release-candidate":
        shell = vm.source / "desktop" / "shell"
        paths = [("/usr/bin/ming-shell", shell / "ming-shell")]
        paths.extend(("/usr/lib/ming-os/ming_shell/" + name + ".py", shell / "ming_shell" / (name + ".py"))
                     for name in SHELL_MODULES)
        for dest, source in paths:
            require(source.is_file() and not source.is_symlink() and g.is_file(dest) and g.realpath(dest) == dest
                    and g.statns(dest)["st_uid"] == 0 and not g.statns(dest)["st_mode"] & 0o022
                    and g.read_file(dest) == source.read_bytes(), "changed shell component")
        vm.report["shell_sources_bound"] = True
    if getattr(vm, "vendor_check", None) == "tencent-meeting" and vm.report.get("profile") == "release-candidate":
        for dest,source in (("/usr/local/bin/ming-permissions","ming-permissions.py"),
                ("/usr/local/lib/ming-os/ming_permissions27.py","ming_permissions27.py"),
                ("/usr/local/lib/ming-os/ming_portal27.py","ming_portal27.py")):
            require(g.is_file(dest) and dest==g.realpath(dest) and g.statns(dest)["st_uid"]==0
                    and g.read_file(dest)==(vm.source/"assets"/source).read_bytes(),"privacy code mismatch")
    require(g.is_file("/usr/bin/lxpolkit") and not g.exists("/etc/polkit-1/rules.d/47-ming-live.rules")
            and json.loads(g.read_file(str(path_for(vm, guest.HOME / ".config/ming/settings.json"))))["oobe"]["completed"] is True,
            "account or authorization policy")


def dependencies(g, item):
    # Query the immutable installed dpkg status, including t64 virtual Provides.
    available = set()
    for record in g.read_file("/var/lib/dpkg/status").decode("utf-8", "replace").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in record.splitlines()
                      if ": " in line and not line.startswith((" ", "\t")))
        if (fields.get("Status") != "install ok installed"
                or fields.get("Architecture") not in ("all", "amd64")):
            continue
        available.add(fields.get("Package"))
        available.update(name.strip().split(" ", 1)[0].split(":", 1)[0]
                         for name in fields.get("Provides", "").split(","))
    return sorted(set(item["dependencies"]) - available)


def network_summary(addresses, content):
    summary = {name: {} for name in addresses}
    for line in content[:32768].decode("ascii", "ignore").splitlines():
        name, _, code = line.partition(" ")
        if name in summary and code in vendor_forward.MEASURES:
            summary[name][code] = summary[name].get(code, 0) + 1
    return summary


def current(vm):
    phase = getattr(vm, "phase", PHASE)
    return vm.report if phase == PHASE else vm.report[OFFLINE[phase]]


def steps(vm):
    if getattr(vm, "vendor_check", None) == "workbuddy":
        return guest.COLD_STEPS[OFFLINE.get(vm.phase, "install")]
    return guest.STEPS


def observe(vm):
    stats = vm.work / "vendor-access.stats"
    vm.report["network_counts"] = network_summary(vm.addresses, stats.read_bytes() if stats.exists() else b"")
    raw = (vm.work / f"{vm.phase}.serial").read_bytes()
    tokens = re.findall(rb"MING_VENDOR_METRIC:([a-z-]{1,40});", raw)
    current(vm)["observations"] = list(dict.fromkeys(
        t.decode("ascii") for t in tokens if t.decode("ascii") in guest.OBSERVATIONS))


def result_data(vm, g):
    path = str(path_for(vm, guest.result_path(OFFLINE.get(vm.phase, "install"))))
    require(g.is_file(path) and g.realpath(path) == path and 2 < g.filesize(path) < 24576, "result")
    data = json.loads(g.read_file(path))
    if "prelogin_panel" in data:
        require(vm.vendor_check == "workbuddy" and vm.phase == "vendor-reopen"
                and vm.report.get("settings_trial") is True, "unexpected vendor panel")
        review = runpy.run_path(str(PANEL_PATH))
        current(vm)["prelogin_panel"] = review["checked"](data.pop("prelogin_panel"), TRAY)
    if vm.vendor_check == "workbuddy" and "passive_samples" in data:
        require(vm.report.get("shell_sources_bound"), "unexpected passive observation")
        current(vm)["passive_samples"] = TRAY["checked_passive"](data.pop("passive_samples"))
    if vm.vendor_check == "workbuddy" and "residence" in data:
        current(vm)["residence"] = RESIDENCE["checked"](data.pop("residence"), data["close_remaining"])
        if vm.report.get("shell_sources_bound"):
            require("tray_action" in data, "missing tray observation")
            current(vm)["tray_action"] = TRAY["checked"](
                data.pop("tray_action"), current(vm)["residence"], data["close_remaining"])
    if vm.vendor_check in DIAGNOSTICS["TARGETS"] and "launch_samples" in data:
        current(vm)["launch_samples"] = DIAGNOSTICS["verified"](data.pop("launch_samples"))
    return data


def disk_diagnostics(vm):
    # Only read the stopped disposable image. No raw log lines or request IDs.
    with appliance(vm, True) as (g, _):
        log = "/var/log/ming-store-transactions.jsonl"
        allowed = {"resolving", "downloading", "verifying", "awaiting_authorization",
                   "installing", "readback", "refreshing", "refresh_warning", "succeeded"}
        vm.report["root_install_phases"] = []
        if g.is_file(log) and g.realpath(log) == log and g.filesize(log) < 1024**2:
            for line in g.read_file(log).splitlines():
                row = json.loads(line)
                if (row.get("provider") == "vendor-official" and row.get("app_id") == vm.vendor_check
                        and row.get("action") == "install" and row.get("state") in allowed):
                    vm.report["root_install_phases"].append(row["state"])
        records = g.read_file("/var/lib/dpkg/status").split(b"\n\n")
        prefix = b"Package: " + vm.report["package"].encode() + b"\n"
        vm.report["dpkg_installed_at_stop"] = any(
            row.startswith(prefix) and b"Status: install ok installed\n" in row for row in records)
        if vm.vendor_check in DIAGNOSTICS["TARGETS"] and g.is_file(str(path_for(vm, guest.result_path(OFFLINE.get(vm.phase, "install"))))):
            result_data(vm, g)


def prepare(vm):
    with appliance(vm, False) as (g, build):
        verify_payload(vm, g)
        item, = [item for item in json.loads(g.read_file(str(guest.CATALOG)))["applications"]
                 if item["app_id"] == vm.vendor_check]
        vm.report["missing_declared_dependencies"] = dependencies(g, item)
        unit = "/etc/systemd/system/ming-qa-vendor.service"
        link = "/etc/systemd/system/multi-user.target.wants/ming-qa-vendor.service"
        for path in (unit, link, str(guest.ROOT), guest.ENTRY, str(path_for(vm, guest.RESULT))):
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), "fixture target")
        old = g.read_file("/etc/hosts")
        require(g.realpath("/etc/hosts") == "/etc/hosts" and not any(
            name.encode() in old for name in vm.addresses), "ambiguous hosts")
        _, hosts = network(vm.vendor_check, vm.addresses, vm.permit)
        g.write("/etc/hosts", old + b"\n" + hosts.encode("ascii"))
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755, str(guest.ROOT))
        if vm.vendor_check == "workbuddy":
            probe_path = str(guest.ROOT / RESIDENCE_PATH.name)
            g.write(probe_path, RESIDENCE_PATH.read_bytes())
            g.chmod(0o644, probe_path)
            if vm.report.get("shell_sources_bound"):
                target = str(guest.ROOT / TRAY_PATH.name)
                g.write(target, TRAY_PATH.read_bytes())
                g.chmod(0o644, target)
            g.write(str(guest.ROOT / "phase"), b"install")
            g.chmod(0o644, str(guest.ROOT / "phase"))
        qa = HERE.parent / "qa/vendor27"
        for source in (HERE / "vendor_guest.py", HERE / "owner_guest.py", qa / "check_session.py", qa / "fixture_user.py",
                       qa / "launch_diagnostics.py", qa / "permission_boundary.py"):
            target = str(guest.ROOT / source.name)
            g.write(target, bind_fixture(vm, source.read_bytes()))
            g.chmod(0o644, target)
        cmd = f"/usr/bin/python3 -IB {guest.PROBE} {build['build_id']} {vm.vendor_check}"
        g.write(guest.ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                              "Name=Vendor session test\nExec=" + cmd + "\n").encode())
        g.write(unit, f"""[Unit]
Description=Fixed event relay for the disposable vendor desktop
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User={username(vm)}
RuntimeDirectory=ming-qa-vendor
RuntimeDirectoryMode=0700
ExecStart={cmd} relay
RuntimeMaxSec=720
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (unit, guest.ENTRY):
            g.chmod(0o644, path)
        g.ln_s("../ming-qa-vendor.service", link)


def event(vm, expected):
    events = current(vm)["events"]
    require(steps(vm)[len(events)] == expected, "out of order")
    latest = time.monotonic()
    deadline = latest + (380 if expected == "installed" else 100)
    last_poll = latest
    while time.monotonic() < deadline:
        vm.alive()
        raw = (vm.work / f"{vm.phase}.serial").read_bytes()
        records = re.findall(rb"MING_VENDOR27:([a-z0-9_-]{1,40});", raw)
        index = len(events)
        if (expected == "installed" and vm.permit.exists() and
                re.search(rb"MING_VENDOR_METRIC:(?:ui-verifying|ui-installing|ui-readback|dpkg-installed|"
                          rb"cached-dependencies|network-dependencies-refused);", raw)):
            disconnect(vm)
        if index < len(records):
            observed = records[index].decode("ascii")
            if observed != expected:
                vm.report["failure"] = observed if observed in guest.ERRORS else "unrecognized"
                save(vm, "stopped-" + expected)
                raise RuntimeError("unexpected guest event")
            if expected in ("authorized", "consent"):
                require(len(records) == index+1 and time.monotonic() - last_poll < 1, "stale GUI event")
            events.append(expected)
            save(vm, "observed-" + expected)
            return
        if expected == "installed" and time.monotonic() - latest > 45:
            # Do not change the user's lock policy. No text input.
            vm.key("shift")
            latest = time.monotonic()
        last_poll = time.monotonic()
        time.sleep(.1)
    raise TimeoutError()


def authorize(vm, secret):
    phase = getattr(vm, "phase", PHASE)
    removing = phase == "vendor-remove"
    prefix = guest.COLD_STEPS["remove"][:4] if removing else guest.STEPS[:6]
    require(phase == PHASE or (removing and vm.vendor_check == "workbuddy"
            and vm.report["submitted"] and vm.report["link_down"] and not vm.permit.exists()
            and vm.report["offline_boots"] == ["reopen", "remove"]), "invalid challenge")
    key_name = "remove_submitted" if removing else "submitted"
    require(current(vm)["events"] == list(prefix) and not vm.report.get(key_name)
            and re.fullmatch("[abcdefghjkmnpqrstuvwx23456789]{20}", secret), "unauthorized input")
    bound(vm, phase)
    # Pace one submission exactly like the verified desktop login. A single
    # 42-event input batch can overrun the virtual keyboard's input queue.
    vm.report[key_name] = True
    serial = vm.work / f"{phase}.serial"
    for key in [*secret, "ret"]:
        records = re.findall(rb"MING_VENDOR27:([a-z0-9_-]{1,40});", serial.read_bytes())
        require(records == [s.encode() for s in prefix], "challenge no longer valid")
        vm.key(key)


def verified_result(data, app):
    require(app in guest.APPS and app != "workbuddy", "cold boot evidence required")
    require(type(data) is dict and set(data) == {"result", "stage", "windows"}
            and data["result"] == "done" and data["stage"] == "removed"
            and type(data["windows"]) is list and len(data["windows"]) == 2, "incomplete cycle")
    for window in data["windows"]:
        keys = {"size", "stable_seconds"} | ({"renderer_restricted", "renderer_count"} if app in guest.RENDERER_CHECKS else set())
        require(type(window) is dict and set(window) == keys and type(window["stable_seconds"]) is int
                and window["stable_seconds"] == 4 and type(window["size"]) is list and len(window["size"]) == 2
                and all(type(n) is int and 100 <= n <= 4096 for n in window["size"]), "window metrics")
        if app in guest.RENDERER_CHECKS:
            require(window["renderer_restricted"] is True and type(window["renderer_count"]) is int
                    and 0 < window["renderer_count"] < 256, "missing renderer restrictions")
    return data["windows"]


def validated_window(data, samples):
    require(type(data) is dict and set(data) == {"result", "stage", "windows", "window_closed",
            "remaining_at_nine", "close_remaining"} and data["result"] == "done"
            and data["stage"] == "window-closed" and data["window_closed"] is True
            and all(type(data[k]) is int and 0 <= data[k] < 512 for k in ("remaining_at_nine", "close_remaining"))
            and type(data["windows"]) is list and len(data["windows"]) == 1, "missing closure")
    window = data["windows"][0]
    require(type(window) is dict and set(window) == {"size", "stable_seconds", "renderer_count", "renderer_restricted"}
            and type(window["stable_seconds"]) is int and window["stable_seconds"] == 4
            and type(window["size"]) is list and len(window["size"]) == 2
            and all(type(n) is int and 100 <= n <= 4096 for n in window["size"])
            and window["size"][0] >= 180 and type(window["renderer_count"]) is int
            and 0 <= window["renderer_count"] < 256 and type(window["renderer_restricted"]) is bool
            and (window["renderer_count"] > 0 or not window["renderer_restricted"]), "invalid window")
    checked = DIAGNOSTICS["verified"](samples)
    require(not any(r["entry_disables_sandbox"] or r["process_sandbox_off"] for r in checked)
            and all(r["entry_owned"] and r["entry_visible"] and r["exec_owned"] for r in checked),
            "unsafe launcher")
    last = checked[-1]
    require(last["owned_processes"] > 0 and last["mapped"] > last["undersized"], "missing visible process")
    # A main window, a zygote, and unreadable descendants do not identify a secured renderer.
    confirmed = (window["renderer_restricted"] and window["renderer_count"] > 0
                 and window["renderer_count"] == last["renderer_count"] == last["no_new_privs"] == last["filtered"]
                 and last["renderer_comm"] <= last["renderer_count"] and not last["descendants_without_exe"]
                 and not last["disabled"] and not last["unreadable"])
    return dict(window, renderer_restricted=confirmed, remaining_at_nine=data["remaining_at_nine"],
                close_remaining=data["close_remaining"], window_closed=True, normal_exit=data["close_remaining"] == 0)


def next_boot(vm, next_phase):
    require(vm.vendor_check == "workbuddy" and vm.report["link_down"] and not vm.permit.exists()
            and (vm.phase, next_phase) in ((PHASE, "vendor-reopen"), ("vendor-reopen", "vendor-remove")),
            "wrong offline boot")
    with appliance(vm, False) as (g, _):
        verify_payload(vm, g)
        phase = str(guest.ROOT / "phase")
        require(g.realpath(phase) == phase and g.is_file(phase) and g.statns(phase)["st_uid"] == 0
                and g.statns(phase)["st_nlink"] == 1 and g.read_file(phase) == OFFLINE.get(vm.phase, "install").encode(),
                "changed fixture phase")
        data = result_data(vm, g)
        report = current(vm)
        require(report["events"] == list(steps(vm)) and "localized-title" in report["observations"]
                and "approved-provider" in report["observations"] and all(
                    s["phase"] == ("offline" if vm.phase == PHASE else "closed") for s in report["launch_samples"]),
                "missing branded window evidence")
        window = validated_window(data, report["launch_samples"])
        report["close_observation"] = RESIDENCE["classify"](report["residence"], window["close_remaining"])
        if report["close_observation"] in ("owner-fault-signal", "abnormal-exit-observed"):
            window["normal_exit"] = False
        vm.report.setdefault("windows", []).append(window)
        new_result = str(path_for(vm, guest.result_path(OFFLINE[next_phase])))
        require(not g.exists(new_result) and not g.is_symlink(new_result), "prior result")
        if next_phase == "vendor-reopen" and vm.report.get("settings_trial"):
            target = str(guest.ROOT / PANEL_PATH.name)
            require(vm.vendor_check == "workbuddy" and vm.report.get("shell_sources_bound")
                    and not g.exists(target) and not g.is_symlink(target) and PANEL_PATH.is_file()
                    and PANEL_PATH.resolve() == PANEL_PATH, "panel scope")
            g.write(target, PANEL_PATH.read_bytes())
            g.chmod(0o644, target)
            require(g.read_file(target) == PANEL_PATH.read_bytes(), "panel identity")
        g.write(phase, OFFLINE[next_phase].encode())
    vm.phase = next_phase
    vm.report[OFFLINE[next_phase]] = {"events": []}
    vm.flags = ["-smbios", DMI]
    save(vm, "boot-" + next_phase)
    vm.boot(next_phase)
    bound(vm, next_phase)
    vm.report.setdefault("offline_boots", []).append(OFFLINE[next_phase])


def inspect(vm):
    with appliance(vm, True) as (g, build):
        verify_payload(vm, g)
        data = result_data(vm,g)
        if vm.vendor_check == "tencent-meeting" and build.get("profile")=="release-candidate":
            from PIL import Image
            import io
            detail = BOUNDARY["checked"](data.pop("permission_scope"))
            path = str(path_for(vm, BOUNDARY["SCREEN"]))
            require(g.is_file(path) and not g.is_symlink(path) and path==g.realpath(path)
                    and 0 < g.filesize(path) < 3*1024**2 and g.statns(path)["st_nlink"]==1,
                    "missing application permission pane")
            frame = g.read_file(path)
            require(hashlib.sha256(frame).hexdigest()==detail["window_sha256"],"changed permission frame")
            with Image.open(io.BytesIO(frame)) as image:
                require(image.format=="PNG" and 400<=image.width<=1280 and 320<=image.height<=800,
                        "unexpected pane size")
                image.verify()
            with (vm.report_path.parent/"permissions.png").open("xb") as fp:
                fp.write(frame)
            vm.report["permission_scope"] = detail
        if vm.vendor_check == "workbuddy":
            require(vm.phase == "vendor-remove" and vm.report.get("remove_submitted") is True
                    and vm.report["offline_boots"] == ["reopen", "remove"] and len(vm.report["windows"]) == 2
                    and data == {"result": "done", "stage": "removed", "windows": []}
                    and all("no-prior-process" in vm.report[k]["observations"] for k in ("reopen", "remove")),
                    "missing cold removal")
            counts = vm.report["network_counts"]
            vm.report["metadata_and_deb_received"] = (counts["www.workbuddy.cn"].get("received", 0) > 0
                and counts["download.codebuddy.cn"].get("bulk", 0) > 0)
            require(vm.report["metadata_and_deb_received"], "missing publisher downloads")
        else:
            vm.report["windows"] = verified_result(data, vm.vendor_check)
        if "expected_title" in vm.report:
            phases = [vm.report]
            if vm.vendor_check == "workbuddy":
                phases.extend((vm.report["reopen"], vm.report["remove"]))
            require(all({"search-confirmed", "localized-title"} <= set(row["observations"]) for row in phases),
                    "unconfirmed localized search or detail")
        log = "/var/log/ming-store-transactions.jsonl"
        require(g.realpath(log) == log and g.statns(log)["st_uid"] == 0 and g.filesize(log) < 1024**2, "system journal")
        rows = [json.loads(line) for line in g.read_file(log).splitlines() if line]
        for action in ("install", "remove"):
            selected = [r for r in rows if r.get("app_id") == vm.vendor_check
                        and r.get("provider") == "vendor-official" and r.get("action") == action]
            required = ["resolving"] + (["downloading", "verifying"] if action == "install" else []) + [
                "awaiting_authorization", "installing", "readback", "refreshing", "succeeded"]
            require([r.get("state") for r in selected] == required
                    and len({r.get("request_id") for r in selected}) == 1, "phase mismatch")
        record = b"Package: " + vm.report["package"].encode() + b"\n"
        entries = [p for p in g.read_file("/var/lib/dpkg/status").split(b"\n\n") if p.startswith(record)]
        require(not any(b" installed\n" in row for row in entries)
                and not g.exists("/usr/share/applications/" + vm.report["desktop"]), "still installed")
        vm.report["root_journal_confirmed"] = True


def disconnect(vm):
    require(vm.phase == PHASE, "unexpected network")
    vm.permit.unlink(missing_ok=True)
    vm.call("set_link", name="vendorlink", up=False)
    vm.report["link_down"] = True


def exercise_vendor(vm, secret):
    import owner_probe
    import run

    bound(vm, "installed")
    if vm.report.get("version") == guest.OFFICE_VERSION:
        require(vm.fresh_owner is True and username(vm) == "ming", "office owner fixture")
        vm.report["owner_flow"] = "first-local-owner"
    save(vm, "offline-shutdown")
    run.normal_power(vm, "shutdown")
    vm.phase = PHASE
    save(vm, "verify-installed-components")
    vm.addresses = endpoints(vm.vendor_check)
    prepare(vm)
    vm.boot(PHASE)
    bound(vm, PHASE)
    disconnect(vm)
    for phase in ([PHASE, *OFFLINE] if vm.vendor_check == "workbuddy" else [PHASE]):
        if phase != PHASE:
            next_boot(vm, phase)
        save(vm, "test-login-" + phase)
        owner_probe.login(vm, secret)
        session(vm, secret)
    inspect(vm)
    if vm.vendor_check == "workbuddy":
        vm.report.update(window_lifecycle_passed=True,
                         normal_exit=all(w["normal_exit"] for w in vm.report["windows"]),
                         renderer_restricted=all(w["renderer_restricted"] for w in vm.report["windows"]))
        if vm.report.get("shell_sources_bound"):
            vm.report["tray_quit_observed_twice"] = all(
                row["tray_action"]["result"] == TRAY["SUCCESS"] for row in (vm.report, vm.report["reopen"]))
        if not vm.report["normal_exit"] or not vm.report["renderer_restricted"]:
            save(vm, "window-cycle-only")
            raise RuntimeError("incomplete exit or renderer evidence")
    vm.report["passed"] = True
    save(vm, "verified")


def session(vm, secret):
    import owner_probe

    try:
        for name in steps(vm):
            event(vm, name)
            if name == "consent":
                # Capture only the store review, before the first authorization.
                # Never capture a store, login or vendor screen after the click.
                time.sleep(.35)
                frame = owner_probe.frame(vm)
                require(frame.size == (1280, 800), "unexpected display")
                from update_gui import ocr
                # Ming WM may place this transient at the upper left. The
                # previous center crop cut off the origin and cancel button.
                rect = (0, 0, 1280, 693)
                visible = ocr(frame, rect, "eng", 11, 2).lower()
                # Never persist an unclassified frame.
                if ("amd64" in visible or vm.report["package_version"] in visible) and (
                        "sha256" in visible or "https" in visible or vm.report["origins"][0] in visible):
                    frame.crop(rect).save(vm.report_path.parent / "review.png")
                    vm.report["review_screenshot"] = True
                else:
                    vm.report["review_screenshot"] = False
            if name == "authorized" and vm.phase == "vendor-remove":
                authorize(vm, secret)
            elif name == "authorized":
                require(vm.phase == PHASE and vm.report["link_down"] and not vm.report.get("submitted")
                        and vm.report["events"] == list(guest.STEPS[:6]), "unexpected network")
                (vm.work / "vendor-access.stats").touch(mode=0o600, exist_ok=False)
                with vm.permit.open("x") as out:
                    out.write("".join(f"{k} {v}\n" for k, v in vm.addresses.items()))
                vm.permit.chmod(0o600)
                vm.call("set_link", name="vendorlink", up=True)
                vm.report["link_down"] = False
                authorize(vm, secret)
            if name == "installed":
                disconnect(vm)
    except Exception:
        vm.permit.unlink(missing_ok=True)
        if vm.phase == PHASE and not vm.report.get("link_down"):
            disconnect(vm)
        observe(vm)
        save(vm, vm.report["stage"])
        try:
            vm.call("system_powerdown")
            if vm.proc.wait(timeout=95) == 0:
                vm.stream.close()
                vm.sock.close()
                disk_diagnostics(vm)
        except Exception:
            vm.report["disk_diagnostics_unavailable"] = True
        save(vm, vm.report["stage"])
        raise
    finally:
        vm.permit.unlink(missing_ok=True)
    observe(vm)
    save(vm, "shutdown")
    time.sleep(1)
    vm.call("system_powerdown")
    require(vm.proc.wait(timeout=145) == 0, "guest shutdown")
    vm.stream.close()
    vm.sock.close()


def main(folder, app):
    import owner_probe
    import run
    from update_gui import ocr

    class PrivateVM(run.VM):
        def wait(self, name, pattern, timeout=100, interval=3):
            if name not in ("greeter", "welcome"):
                return super().wait(name, pattern, timeout, interval)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                time.sleep(.9)
                image = owner_probe.frame(self)
                if name == "greeter":
                    if owner_probe.empty_login(image):
                        return "mingtester"
                elif re.search(pattern, ocr(image, (0, 0, *image.size), mode=11, scale=1)):
                    return "欢迎使用MingOS"
            raise TimeoutError()

    ref = os.environ.get("GITHUB_REF")
    release, office = ref == RELEASE_BRANCH, ref == OFFICE_BRANCH
    pin = RELEASE_PIN if release else PIN
    require(ci_only() and (office or (pin.is_file() and not pin.is_symlink())) and folder.is_dir(),
            "GitHub KVM only")
    media = folder / "media"
    report = candidate(OFFICE_MEDIA if office else pin.read_text(), json.loads((media / "build.json").read_bytes()),
                       os.environ["CANDIDATE_SHA"], app)
    expected_version = guest.OFFICE_VERSION if office else ("27.0.0" if release else VERSION)
    require(report["version"] == expected_version, "branch candidate identity")
    if "MING_BUDDY_PANEL" in os.environ:
        panel = runpy.run_path(str(PANEL_PATH))
        require(release and app == "workbuddy" and os.environ["MING_BUDDY_PANEL"] == panel["COMMIT"]
                and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
                and report["build_id"] == panel["BUILD"] and report["source_commit"] == panel["COMMIT"]
                and report["iso_run"] == "52710716424" and report["package_sha256"] == panel["DIGEST"],
                "unexpected settings trial")
        report.update(settings_trial=True, release_hold=True, release_approved=False, new_application_count=0,
                      business_features_tested=False)
    iso = run.verified_iso(media)
    require(iso.name == f"ming-os-{report['version']}-amd64.iso", "filename")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as temp:
        work = Path(temp)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PrivateVM(work, out, "bios", 4096)
        vm.vendor_check, vm.report, vm.report_path = app, report, folder / "vendor-report/report.json"
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.source = HERE.parents[1] / "pinned-vendor-source"
        vm.permit = work / "vendor-access"
        try:
            save(vm, "clean-install")
            run.exercise(vm, iso, 1)
            require(vm.report["passed"], "missing result")
        finally:
            vm.stop()
            save(vm, vm.report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve(), sys.argv[2])
    except Exception as exc:
        print("Vendor test stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
