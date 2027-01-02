"""Reboot an exact fresh installed Ming guest between Store delivery and offline operation."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import socket
import sys
import tempfile
import time
from unittest.mock import patch

import publisher_forward as relay
import publisher_guest as guest
from update_fixture import appliance, identity, require


HERE = Path(__file__).resolve().parent
PIN = HERE / "publisher-candidate"
UNIT = "/etc/systemd/system/ming-publisher-qa.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-publisher-qa.service"
PHASES = {"install": "vendor-session", "offline": "publisher-offline"}
DMI = {"install": "MingPublisherInstall", "offline": "MingPublisherOffline"}


def save(vm, step):
    vm.report["stage"] = step
    tmp = vm.report_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(vm.report, indent=2, sort_keys=True) + "\n")
    tmp.replace(vm.report_path)
    print("Installed Store acceptance", step, flush=True)


def endpoints():
    result = {}
    for host in relay.HOSTS:
        addresses = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
        require(bool(addresses), "no address")
        result[host] = [relay.public_address(record[4][0]) for record in addresses][0]
    return result


def transport(addresses, permit):
    require(tuple(addresses) == relay.HOSTS and re.fullmatch(
        r"/tmp/ming27-[a-z0-9_]{8}/publisher-access", str(permit)), "private approval")
    script = HERE / "publisher_forward.py"
    require(script.resolve() == script and script.is_file() and re.fullmatch(r"[/A-Za-z0-9_.-]+", str(script)), "relay")
    rules = ["user", "id=publisherlan", "restrict=on", "ipv6=off"]
    hosts = []
    for i, host in enumerate(relay.HOSTS, start=100):
        address = relay.public_address(addresses[host])
        hosts.append(f"10.0.2.{i} {host}\n")
        rules.append(f"guestfwd=tcp:10.0.2.{i}:443-cmd:/usr/bin/python3 -IB {script} {host} {address} {permit}")
    return ["-netdev", ",".join(rules), "-device", "virtio-net-pci,netdev=publisherlan,id=publisherlink"], "".join(hosts)


def configure(vm, iso, args):
    identity(vm)
    require(iso is None and not vm.permit.exists() and args.count("-nic") == 1 and "-netdev" not in args
            and "-net" not in args and "-cdrom" not in args and vm.phase == "install", "restricted session")
    index = args.index("-nic")
    require(args[index+1] == "none", "prior network")
    args[index:index+2] = transport(vm.addresses, vm.permit)[0]


def verify_install(vm, g):
    files = {guest.STORE: "assets/ming-store.py", "/usr/local/lib/ming-os/ming-store-core.py": "assets/ming-store-core.py"}
    files["/usr/local/lib/ming-os/ming_market27.py"] = "assets/ming_market27.py"
    for name in ("packages", "flatpak27", "publisher27", "publisher_ui27", "publisher_catalog27"):
        files["/usr/local/lib/ming-os/ming-compat/" + name + ".py"] = "apps/ming-compat/" + name + ".py"
    for dest, src in files.items():
        require(g.realpath(dest) == dest and g.is_file(dest) and g.statns(dest)["st_uid"] == 0
                and g.read_file(dest) == (vm.source / src).read_bytes(), "pinned product identity " + src)
    settings = json.loads(g.read_file(str(guest.HOME / ".config/ming/settings.json")))
    require(settings["oobe"]["completed"] is True and not g.exists("/etc/polkit-1/rules.d/47-ming-live.rules"),
            "invalid installed state")
    # Only verify unrelated local choices. No user config is exported.
    choices = {k: settings.get(k) for k in ("oobe", "appearance", "desktop", "dock", "wallpaper")}
    stamp = hashlib.sha256(json.dumps(choices, sort_keys=True).encode()).digest()
    if hasattr(vm, "preferences"):
        require(stamp == vm.preferences, "user choices changed")
    vm.preferences = stamp


def prepare(vm):
    with appliance(vm, False) as (g, build):
        verify_install(vm, g)
        for target in (guest.PROBE, guest.ENTRY, LINK, UNIT):
            require(not g.exists(target) and not g.is_symlink(target)
                    and g.realpath(str(Path(target).parent)) == str(Path(target).parent), "unsafe target")
        for path in (*guest.REPORTS.values(), guest.DESKTOP, guest.MARKER):
            require(not g.exists(str(path)) and not g.is_symlink(str(path)), "not a fresh guest")
        require(g.realpath("/etc/hosts") == "/etc/hosts", "hosts")
        vm.hosts = g.read_file("/etc/hosts")
        require(all(k.encode() not in vm.hosts for k in relay.HOSTS), "ambiguous source")
        vm.test_hosts = vm.hosts + b"\n" + transport(vm.addresses, vm.permit)[1].encode()
        g.write("/etc/hosts", vm.test_hosts)
        cmd = f"/usr/bin/python3 -IB {guest.PROBE} {build['build_id']}"
        g.write(guest.PROBE, (HERE / "publisher_guest.py").read_bytes())
        g.write(guest.ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                              "Name=Personal Store acceptance\nExec=" + cmd + "\n").encode())
        g.write(UNIT, f"""[Unit]
Description=Disposable publisher test event relay
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-publisher
RuntimeDirectoryMode=0700
ExecStart={cmd} relay
RuntimeMaxSec=1250
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (UNIT, guest.ENTRY, guest.PROBE):
            g.chmod(0o644, path)
        g.ln_s("../ming-publisher-qa.service", LINK)
        vm.report["pinned_installed_store"] = True


def verify_launcher(g):
    # Flatpak 1.16.6's export is a symlink through current/active. libguestfs
    # is_file() defaults to not following symlinks. Do not follow arbitrary
    # entries: resolve first and require the exact approved app deployment.
    desktop = str(guest.DESKTOP)
    expected = (guest.HOME / ".local/share/flatpak" / guest.APP_REF / guest.APP_COMMIT /
                "export/share/applications" / (guest.APP + ".desktop"))
    resolved = g.realpath(desktop)
    require(g.is_symlink(desktop) and resolved == str(expected) and g.is_file(resolved)
            and g.statns(resolved)["st_uid"] == g.statns(str(guest.HOME))["st_uid"]
            and 0 < g.filesize(resolved) <= 1024**2, "untrusted launcher target")
    section = g.read_file(resolved).decode().split("[Desktop Entry]", 1)
    require(len(section) == 2, "missing desktop entry")
    fields = section[1].split("\n[", 1)[0].splitlines()
    execs = [row[5:] for row in fields if row.startswith("Exec=")]
    require([row for row in fields if row.startswith("X-Flatpak=")] == ["X-Flatpak=" + guest.APP]
            and len(execs) == 1, "launcher identity")
    args = shlex.split(execs[0])
    require(len(args) >= 3 and args[0] in ("flatpak", "/usr/bin/flatpak") and args[1] == "run"
            and guest.APP in args[2:] and "--branch=stable" in args and "--arch=x86_64" in args,
            "launcher command")


def disk_readback(vm):
    offline = vm.phase == "offline"
    with appliance(vm, offline) as (g, build):
        verify_install(vm, g)
        require(g.read_file("/etc/hosts") == (vm.hosts if offline else vm.test_hosts), "host map changed")
        if not offline:
            g.write("/etc/hosts", vm.hosts)
        path = str(guest.REPORTS[vm.phase])
        require(g.realpath(path) == path and 2 < g.filesize(path) < 4096, "missing result")
        data = json.loads(g.read_file(path))
        require(data.get("result") == "done", "incomplete guest")
        marker = str(guest.MARKER)
        require(g.realpath(marker) == marker and g.read_file(marker) == guest.DOCUMENT
                and g.statns(marker)["st_mode"] & 0o777 == 0o600
                and g.statns(marker)["st_uid"] == g.statns(str(guest.HOME))["st_uid"], "retention")
        base = str(guest.HOME / ".local/share/flatpak")
        app = base + "/" + guest.APP_REF
        rt = base + "/" + guest.RUNTIME_REF
        desktop = str(guest.DESKTOP)
        require(g.is_file(base + "/repo/" + guest.ORIGIN + ".trustedkeys.gpg"), "missing remote keyring")
        if not offline:
            for name, root in (("app", app), ("runtime", rt)):
                item = data[name]
                require(set(item) == {"commit", "size", "download"} and guest.DIGEST.fullmatch(item["commit"])
                        and all(type(item[k]) is int and 0 < item[k] < 2**34 for k in ("size", "download"))
                        and g.is_symlink(root + "/active")
                        and g.realpath(root + "/active") == root + "/" + item["commit"], "commit readback")
                require(item["commit"] == (guest.APP_COMMIT if name == "app" else guest.RUNTIME_COMMIT),
                        "unreviewed build")
                vm.report[name] = item
            save(vm, "install-verifying-launcher")
            verify_launcher(g)
            vm.report["launcher_on_disk"] = True
        else:
            require(not g.exists(desktop) and not g.is_symlink(desktop) and not g.exists(app + "/active")
                    and not g.is_symlink(app + "/active")
                    and g.realpath(rt + "/active") == rt + "/" + vm.report["runtime"]["commit"], "removal")
            require(data["preserved"] == hashlib.sha256(guest.DOCUMENT).hexdigest()
                    and len(data["size"]) == 2 and all(type(v) is int and 180 < v <= 4096 for v in data["size"]),
                    "invalid final observations")
            require(len(data["second_size"]) == 2 and all(type(v) is int and 180 < v <= 4096
                                                       for v in data["second_size"]), "second window")
            vm.report.update(offline_window=data["size"], reopened_window=data["second_size"],
                             removed=True, application_data_preserved=True,
                             marker_sha256=data["preserved"], runtime_preserved=True, oobe_preserved=True,
                             preferences_preserved=True, hosts_restored=True)


def event(vm, index, expected):
    limit = {"runtime-ready": 520, "installed": 405, "removed": 165}.get(expected, 120)
    start = last = time.monotonic()
    path = vm.work / (PHASES[vm.phase] + ".serial")
    while time.monotonic() - start < limit:
        vm.alive()
        require(path.stat().st_size < 2**21, "serial bound")
        seen = re.findall(rb"MING_PUBLISHER:([a-z-]{1,48});", path.read_bytes())
        if len(seen) > index:
            actual = seen[index].decode()
            if actual != expected:
                vm.report["error"] = actual if actual in guest.ERRORS else "invalid-event"
                save(vm, vm.phase + "-waiting-" + expected)
                raise RuntimeError("guest assertion")
            vm.report["events"].append(vm.phase + "-" + actual)
            save(vm, vm.phase + "-" + expected)
            return
        if time.monotonic() - last > 45:
            vm.key("shift")
            last = time.monotonic()
        time.sleep(.15)
    raise TimeoutError(expected)


def observations(vm, step):
    import owner_probe
    from update_gui import ocr
    image = owner_probe.frame(vm)
    require(image.size == (1280, 800), "unexpected display")
    words = ocr(image, (0, 0, 1280, 720), "eng", 11, 2).lower()
    # Synthetic desktop only. Do not retain unclassified frames.
    recognized = ("quickpdfjoin" in words or "flathub" in words)
    if step in ("window", "reopened"):
        recognized = ("addpdffiles" in words and any(
            k in words for k in ("quickpdfjoin", "joinpdffiles", "clearpdffiles", "removeselectedpdf")))
    if recognized:
        image.crop((0, 0, 1280, 720)).save(vm.report_path.parent / (step + ".png"))
        vm.report.setdefault("screens", []).append(step)


def counters(vm):
    names = {host: {} for host in relay.HOSTS}
    if vm.stats.exists():
        for line in vm.stats.read_bytes()[:65536].decode("ascii", "ignore").splitlines():
            host, _, label = line.partition(" ")
            if host in names and label in relay.MEASURES:
                names[host][label] = names[host].get(label, 0) + 1
    vm.report["relay_observations"] = names
    return names


def session(vm, secret, phase):
    import owner_probe
    import vendor_probe

    vm.phase = phase
    online = phase == "install"
    vm.flags = ["-S", "-smbios", "type=1,manufacturer=QEMU,product=" + DMI[phase]]
    with patch.object(vendor_probe, "configure", configure):
        vm.boot(PHASES[phase])
    expected = transport(vm.addresses, vm.permit)[0] if online else ["-nic", "none"]
    args = vm.proc.args
    require(not vm.permit.exists() and args.count("-drive") == 1 and not vm.call("query-status")["running"]
            and vm.call("query-kvm")["enabled"] and args[args.index("-display")+2:args.index("-no-reboot")] == expected
            and not any(v in args for v in ("-net", "-cdrom", "-fsdev", "-virtfs"))
            and args.count("-netdev") == int(online) and args.count("-nic") == int(not online),
            "unexpected machine")
    if online:
        vm.call("set_link", name="publisherlink", up=False)
    vm.call("cont")
    save(vm, phase + "-fresh-login")
    owner_probe.login(vm, secret)
    for index, step in enumerate(guest.STEPS[phase]):
        event(vm, index, step)
        if step == "approve-source":
            require(online and not vm.stats.exists() and not vm.permit.exists(), "prior network")
            vm.stats.touch(mode=0o600, exist_ok=False)
            with os.fdopen(os.open(vm.permit, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
                fh.write("".join(f"{k} {v}\n" for k, v in vm.addresses.items()))
            vm.call("set_link", name="publisherlink", up=True)
            vm.report["network_approved"] = True
        elif step == "installed":
            vm.permit.unlink()
            vm.call("set_link", name="publisherlink", up=False)
            vm.report["link_down"] = True
        elif step in ("source-plan", "runtime-plan", "app-plan", "window", "reopened"):
            time.sleep(.35)
            observations(vm, step)
    vm.call("system_powerdown")
    require(vm.proc.wait(timeout=145) == 0, "guest shutdown")
    vm.stream.close()
    vm.sock.close()
    if online:
        data = counters(vm)
        require(all(data[k].get("received", 0) for k in relay.HOSTS)
                and data["dl.flathub.org"].get("mib", 0) > 0, "no genuine delivery")
    save(vm, phase + "-verifying-disk")
    disk_readback(vm)


def exercise(vm, secret):
    import run
    require(identity(vm)["source_commit"] == vm.report["source_commit"] and vm.memory == 4096
            and vm.firmware == "bios" and not vm.flags and vm.size == (1280, 800)
            and json.loads((vm.out / "wizard.json").read_bytes())["blank_disk_only"] is True
            and all(json.loads((vm.out / (phase + "-media.json")).read_bytes())["network"] == "none"
                    for phase in ("live", "installed")), "initial machine")
    save(vm, "clean-shutdown")
    run.normal_power(vm, "shutdown")
    vm.addresses = endpoints()
    save(vm, "verify-payload")
    prepare(vm)
    for phase in ("install", "offline"):
        session(vm, secret, phase)
    require({"window", "reopened"}.issubset(vm.report.get("screens", [])), "unverified visible content")
    vm.report["passed"] = True
    save(vm, "verified")


def main(folder):
    import owner_probe
    import run
    import vendor_probe
    from update_gui import ocr
    require(vendor_probe.ci_only() and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ["GITHUB_REF"] == vendor_probe.RELEASE_BRANCH and PIN.is_file() and not PIN.is_symlink(),
            "release CI only")
    number, sha, digest, size = PIN.read_text().split()
    media = folder / "media"
    receipt = json.loads((media / "build.json").read_bytes())
    report = owner_probe.candidate(" ".join((number, sha, digest)), receipt, os.environ["CANDIDATE_SHA"])
    require(report["iso_size"] == int(size) and receipt["xiahai_included"] is False, "image gate")
    iso = run.verified_iso(media)
    report.update(network="offline setup / approved two-origin TLS / offline boot with no NIC",
                  origins=relay.HOSTS, target=guest.APP, runtime_ref=guest.RUNTIME_REF,
                  profile=receipt["profile"], real_accounts=False, full_application_functionality=False,
                  authenticated_repository_signing_key=guest.FINGERPRINT)

    class PersonalVM(run.VM):
        def wait(self, name, pattern, timeout=100, interval=3):
            if name not in ("greeter", "welcome"):
                return super().wait(name, pattern, timeout, interval)
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                time.sleep(.9)
                frame = owner_probe.frame(self)
                if name == "greeter" and owner_probe.empty_login(frame):
                    return "mingtester"
                if name == "welcome" and re.search(pattern, ocr(frame, (0, 0, *frame.size), mode=11, scale=1)):
                    return "欢迎使用MingOS"
            raise TimeoutError()

    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as tmp:
        work = Path(tmp)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PersonalVM(work, out, "bios", 4096)
        vm.owner_check = True
        vm.interaction_check = vm.metrics = vm.extended = vm.observe_display = False
        vm.source = HERE.parents[1] / "pinned-publisher-source"
        vm.report, vm.report_path = report, folder / "publisher-installed/report.json"
        vm.permit, vm.stats = work / "publisher-access", work / "publisher-access.stats"
        try:
            save(vm, "fresh-install")
            # Only redirect the private acceptance harness's dispatch, as in
            # domestic_probe. The ISO, product modules and run.py are unchanged.
            with patch.object(owner_probe, "exercise_owner", exercise):
                run.exercise(vm, iso, 1)
            require(vm.report["passed"], "missing result")
        except Exception as exc:
            vm.report["failure_type"] = type(exc).__name__
            raise
        finally:
            vm.permit.unlink(missing_ok=True)
            vm.stop()
            counters(vm)
            save(vm, vm.report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print("Publisher acceptance stopped:", type(exc).__name__)
        raise SystemExit(1) from None
