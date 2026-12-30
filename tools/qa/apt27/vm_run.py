"""Private, pinned, freshly installed KVM. Never run against a host installation."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
VM = REPO / "tools/vm27"
CATALOG = HERE.parent / "catalog-installed27"
sys.path[:0] = [str(CATALOG), str(VM), str(HERE)]
import probe as catalog
import domestic_probe as domestic
import owner_probe
import run
from update_fixture import appliance
from update_gui import ocr
import vm_case as case
import vm_guest as guest
import mount_view
from vm_case import APP, VERSION, require


UNIT = "/etc/systemd/system/ming-qa-apt27.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-qa-apt27.service"
ENTRY = "/etc/xdg/autostart/ming-qa-apt27.desktop"
DMI = "type=1,manufacturer=QEMU,product=MingQAApt27,version="
DPKG = "/var/lib/dpkg/status"
LOG = "/var/log/dpkg.log"
INSTALL_LOG = "/var/log/ming-package-installer.log"
AUDIT = runpy.run_path(str(HERE.parent / 'brands27/vm_evidence.py'))
DEPS = domestic.DEPS
save = catalog.save


def verify_product(vm, g):
    hashes = domestic.host_files(vm, g)
    for name in ("ming_apt_plan.py", "ming_install_review.py"):
        target = "/usr/local/lib/ming-os/" + name
        require(g.is_file(target) and g.realpath(target) == target and g.statns(target)["st_uid"] == 0
                and not g.statns(target)["st_mode"] & 0o022
                and g.read_file(target) == (vm.source / "assets" / name).read_bytes(), "preview source changed")
        hashes[target] = g.checksum("sha256", target)
    for name in ("/etc/apt/sources.list.d/ming-debian.list", "/etc/apt/ming27/auto-main.list",
                 "/etc/apt/ming27/auto-security.list", DEPS["KEYRING"], guest.STORE, guest.INSTALLER):
        hashes[name] = g.checksum("sha256", name)
    domestic.verify_indexes(g, vm.proof)
    return hashes


def package_snapshot(g):
    return {name: g.checksum("sha256", name) if g.is_file(name) else None for name in
            (DPKG, LOG, INSTALL_LOG, "/var/lib/apt/extended_states", str(guest.JOURNAL))}


def prepare(vm):
    source = vm.cache / "verified.json"
    require(source.is_file() and source.resolve() == source and source.stat().st_size < 65536, "dependency cache")
    vm.proof = proof = json.loads(source.read_bytes())
    with appliance(vm, False) as (g, build):
        vm.mount_fixture = ((HERE / "vm-recheck").read_text().strip() == "05 synthetic owner probe on 16"
                            and build["source_commit"] == mount_view.SRC)
        vm.original = verify_product(vm, g)
        vm.report["installed_payloads"] = vm.original
        vm.snapshot = package_snapshot(g)
        vm.diagnostics_base = AUDIT["snapshot"](g)
        vm.baseline = DEPS["inventory"](g.read_file(DPKG))
        name = case.choose(vm.baseline)
        require(proof["app"] == APP and proof["requested"] == [name] and proof["iso_sha256"] == build["iso_sha256"]
                and proof["baseline_sha256"] == DEPS["fingerprint"](vm.baseline)
                and proof["package_count"] == len(vm.baseline) and case.SHA.fullmatch(proof["keyring_sha256"]),
                "dependency proof mismatch")
        DEPS["TARGETS"][APP] = (name,)
        DEPS["validate_archives"](proof["archives"], vm.baseline, APP)
        dep, = proof["archives"]
        require(dep["package"] == name and dep["architecture"] == "amd64"
                and not g.exists(DEPS["CACHE"] + "/" + dep["file"])
                and not g.exists("/usr/bin/" + name), "unexpected baseline")
        vm.plan = {"app": APP, "dep": dep, "fixtures": {}}
        vm.report.update(dependency=name, dependency_version=dep["version"], baseline_sha256=proof["baseline_sha256"])
        for target in (str(guest.ROOT), UNIT, LINK, ENTRY, case.PROGRAM, case.DESKTOP,
                       *(str(guest.result(stage)) for stage in guest.PHASES)):
            require(not g.exists(target) and not g.is_symlink(target)
                    and g.realpath(str(Path(target).parent)) == str(Path(target).parent), "existing fixture")
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755, str(guest.ROOT))
        sources = [HERE / "vm_guest.py", HERE / "vm_case.py", CATALOG / "guest.py", CATALOG / "selection.py",
                   VM / "domestic_guest.py", VM / "owner_guest.py", VM / "vendor_guest.py",
                   HERE.parent / "vendor27/check_session.py"]
        payload = {src.name: src.read_bytes() for src in sources}
        for key in case.fixtures(name):
            src = vm.cache / (key + ".deb")
            require(src.resolve() == src and src.is_file() and src.stat().st_nlink == 1
                    and 0 < src.stat().st_size < 32768, "synthetic package")
            payload[src.name] = body = src.read_bytes()
            vm.plan["fixtures"][key] = dict(size=len(body), sha256=hashlib.sha256(body).hexdigest())
        vm.report["synthetic_archives"] = vm.plan["fixtures"]
        payload["plan.json"] = json.dumps(vm.plan).encode()
        for filename, body in payload.items():
            target = str(guest.ROOT / filename)
            g.write(target, body)
            g.chmod(0o644, target)
            require(g.statns(target)["st_uid"] == 0 and g.read_file(target) == body, "fixture readback")
        command = f"/usr/bin/python3 -IB {guest.PROBE} {build['build_id']} {APP}"
        g.write(ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                        "Name=Offline preview QA\nExec=" + command + "\n").encode())
        g.write(UNIT, f"""[Unit]
Description=Disposable offline dependency QA event relay
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-apt27
RuntimeDirectoryMode=0700
ExecStart={command} relay
RuntimeMaxSec=850
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s("../" + Path(UNIT).name, LINK)
        if vm.mount_fixture:
            require(vm.report["iso_sha256"] == mount_view.IMAGE and build["build_id"] == mount_view.ID
                    and g.checksum("sha256",str(mount_view.SERVICE)) == mount_view.EXPECTED
                    and not g.exists("/opt/kingsoft") and g.realpath("/home") == "/home"
                    and not g.exists(str(mount_view.EMPTY)) and not g.is_symlink(str(mount_view.EMPTY)),
                    "wrong image for synthetic check")
            unit = "/etc/systemd/system/ming-qa-view16.service"
            link = "/etc/systemd/system/multi-user.target.wants/ming-qa-view16.service"
            for key in (unit, link, str(mount_view.DEMO), str(mount_view.FILE), str(mount_view.OUT)):
                require(not g.exists(key) and not g.is_symlink(key) and
                        g.realpath(str(Path(key).parent)) == str(Path(key).parent), "fixture exists")
            g.mkdir(str(mount_view.DEMO))
            g.chmod(0o750,str(mount_view.DEMO))
            g.write(str(mount_view.FLAG),b"inert\n")
            g.write(str(mount_view.FILE),(HERE/"mount_view.py").read_bytes())
            g.chmod(0o644,str(mount_view.FILE))
            g.write(unit, f"""[Unit]
Description=Disposable synthetic service visibility check
After=local-fs.target dbus.socket
Before=display-manager.service
ConditionVirtualization=vm
ConditionPathExists=!{mount_view.OUT}
[Service]
Type=oneshot
UMask=0077
NoNewPrivileges=yes
StandardInput=null
StandardOutput=null
StandardError=null
ExecStart=/usr/bin/python3 -IB {mount_view.FILE}
TimeoutStartSec=60
""".encode())
            g.chmod(0o644,unit)
            g.ln_s("../ming-qa-view16.service",link)


def read_evidence(vm, g, phase):
    path = str(guest.result(phase))
    require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) < 8192
            and g.statns(path)["st_uid"] == g.statns(str(guest.HOME))["st_uid"], "guest report")
    data = json.loads(g.read_file(path))
    record = vm.report[phase]
    for key in ("authenticated", "user_journal", "audit_clean", "no_write", "normal_exit", "retried"):
        if key in data:
            require(type(data[key]) is bool, "non-boolean evidence")
            record[key] = data[key]
    if phase == "install" and "path_audit" in data:
        record["path_audit"]=case.path_evidence(data["path_audit"])
        print("Install path audit",json.dumps(record["path_audit"],sort_keys=True),flush=True)
    record.update(screenshots={}, plans={})
    for label, digest in data["screenshots"].items():
        require(label in case.SHOTS[phase] and case.SHA.fullmatch(digest), "screenshot")
        catalog.read_screenshot(vm, g, label, digest)
        record["screenshots"][label] = digest
    for label, plan in data["plans"].items():
        require(label in case.SHOTS[phase] and label in ("offline", "review", "cancel")
                and set(plan) == {"digest", "needs_network", "download_bytes", "installed_bytes"}
                and case.SHA.fullmatch(plan["digest"]) and type(plan["needs_network"]) is bool
                and all(type(plan[k]) is int and 0 <= plan[k] <= 1024**3 for k in ("download_bytes", "installed_bytes")),
                "preview evidence")
        record["plans"][label] = plan
    require(data["outcome"] in case.ERRORS + ("done",), "outcome")
    record["outcome"] = data["outcome"]


def readback(vm, phase, completed):
    record = vm.report[phase]
    with appliance(vm, True) as (g, _):
        require(verify_product(vm, g) == vm.original, "source, policy or mirrors changed")
        if vm.mount_fixture and phase=="reject":
            proof=str(mount_view.OUT)
            require(g.is_file(proof) and g.realpath(proof)==proof and 0<g.filesize(proof)<=3072
                    and g.statns(proof)["st_uid"]==0 and g.statns(proof)["st_nlink"]==1
                    and not g.exists(str(mount_view.EMPTY)) and not g.is_symlink(str(mount_view.EMPTY))
                    and g.read_file(str(mount_view.FLAG))==b"inert\n", "no mount control")
            vm.report["synthetic_mounts"]=mount_view.schema(json.loads(g.read_file(proof)))
            save(vm,"mount-control")
        inventory = DEPS["inventory"](g.read_file(DPKG))
        record["installed_set"] = DEPS["fingerprint"](inventory)
        record["baseline_preserved"] = inventory == vm.baseline
        if phase == "install":
            plan = {"package": APP, "old":{"version":VERSION}}
            logs = {key: AUDIT["appended"](g, vm.diagnostics_base, key) for key in AUDIT["LOGS"]}
            diag = AUDIT["summarize"](logs, plan)
            diag["target"] = AUDIT["package_status"](g.read_file(DPKG), APP, VERSION)
            diag["dependency"] = AUDIT["package_status"](g.read_file(DPKG), vm.plan["dep"]["package"], vm.plan["dep"]["version"])
            diag["refusal"] = case.journal_reason(logs.get("journal"))
            record["diagnostics"] = diag
            print("Install observation", json.dumps(diag, sort_keys=True), flush=True)
        expected = dict(vm.baseline)
        dep = vm.plan["dep"]
        if phase != "reject":
            expected.update({APP: [VERSION, "amd64"], dep["package"]: [dep["version"], dep["architecture"]]})
        record["exact_installed_set"] = inventory == expected
        read_evidence(vm, g, phase)
        if not completed:
            return
        require(record["outcome"] == "done" and record["exact_installed_set"], "guest acceptance")
        if phase == "install":
            require(record.get("path_audit",{}).get("reason") == "accepted", "unverified private directory")
        if phase == "reject":
            require(package_snapshot(g) == vm.snapshot and not g.exists(case.DESKTOP)
                    and not g.exists(case.PROGRAM), "unapproved change")
        else:
            for filename, content in case.payload(dep["package"]).items():
                require(g.is_file(filename) and g.realpath(filename) == filename
                        and g.statns(filename)["st_uid"] == 0 and g.read_file(filename) == content, "installed payload")
            for log in (LOG, INSTALL_LOG):
                require(g.is_file(log) and g.realpath(log) == log and g.statns(log)["st_uid"] == 0
                        and 0 < g.filesize(log) < 16 * 1024**2, "log")
            record["private_installer_journal"] = case.private_installer_journal(g.statns(INSTALL_LOG))
            require(record["private_installer_journal"], "installer log permissions")
            lines = g.read_file(LOG).splitlines()
            for package in (APP, dep["package"]):
                version, arch = expected[package]
                suffix = f" install {package}:{arch} <none> {version}".encode()
                require(sum(line.endswith(suffix) for line in lines) == 1, "missing or duplicate install")
            require(case.installed_marker(g.read_file(INSTALL_LOG),
                        (vm.source / "assets/ming-package-installer.py").read_bytes()), "helper log")
            record["root_journal"] = True
            if phase == "install":
                vm.installed = package_snapshot(g)
            else:
                require(package_snapshot(g) == vm.installed, "relogin modified packages")
        record["disk_verified"] = True


def exercise(vm, secret):
    owner_probe.bound(vm, "installed")
    run.normal_power(vm, "shutdown")
    save(vm, "prepare")
    prepare(vm)
    for phase in guest.PHASES:
        if phase == "install":
            with appliance(vm, False) as (g, _):
                require(verify_product(vm, g) == vm.original and package_snapshot(g) == vm.snapshot
                        and json.loads((vm.cache / "verified.json").read_bytes()) == vm.proof, "baseline drift")
                domestic.stage_cache(vm, g)
                require(package_snapshot(g) == vm.snapshot, "prefetch changed package state")
        record = vm.report[phase] = {"events": []}
        save(vm, phase + "-boot")
        catalog.boot(vm, phase)
        owner_probe.login(vm, secret)
        try:
            completed = catalog.observe(vm, phase, secret)
        except (RuntimeError, TimeoutError) as exc:
            record["observation_failure"] = type(exc).__name__
            completed = False
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145) == 0, "shutdown")
        vm.stream.close()
        vm.sock.close()
        readback(vm, phase, completed)
        save(vm, phase + "-readback")
        require(completed, "incomplete observation")
    vm.report["passed"] = case.completed(vm.report)
    save(vm, "verified")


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


def main(folder):
    require(owner_probe.ci_only() and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted", "hosted CI only")
    number, commit, digest, length = case.pin(HERE / "vm-request").split()
    media = folder / "media"
    build = json.loads((media / "build.json").read_bytes())
    report = owner_probe.candidate(" ".join((number, commit, digest)), build, os.environ["CANDIDATE_SHA"])
    require(build["iso_size"] == int(length) and build["xiahai_included"] is False, "candidate")
    iso = run.verified_iso(media)
    report.update(app=APP, profile=build["profile"], entry="ming-store --local-deb",
                  real_accounts=False, online_install_tested=False, publisher_signature_verified=False,
                  fixture="synthetic DEB plus one signed-index Debian archive; fresh BIOS KVM, no NIC")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as directory:
        work = Path(directory)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PrivateVM(work, out, "bios", 4096)
        vm.owner_check = True
        vm.interaction_check = vm.metrics = vm.extended = vm.observe_display = False
        vm.cache, vm.package, vm.report = folder / "deps", APP, report
        vm.source = REPO / "pinned-apt-source"
        vm.report_path = folder / "apt-vm/report.json"
        try:
            save(vm, "clean-install")
            # Select only the QA dispatch, dedicated guest identity and event order.
            # The real KVM boot checks, authorization entry and installed code are unchanged.
            with patch.object(owner_probe, "exercise_owner", exercise), patch.object(catalog, "guest", guest), \
                    patch.object(catalog, "DMI", DMI):
                run.exercise(vm, iso, 1)
            require(vm.report["passed"], "incomplete acceptance")
        finally:
            vm.stop()
            save(vm, vm.report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve())
    except Exception as exc:
        print("Offline dependency VM stopped:", type(exc).__name__,
              str(exc) if type(exc) is RuntimeError else "unverified", flush=True)
        raise SystemExit(1) from None
