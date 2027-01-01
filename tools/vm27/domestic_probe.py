"""Release-only, offline local-DEB lifecycle. Never a Store network acceptance."""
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

import domestic_guest as guest
from initial_owner import bind_fixture, fixture_paths, username
from update_fixture import appliance, identity, require


HERE = Path(__file__).resolve().parent
MEDIA = runpy.run_path(str(HERE.parent / "qa/domestic27/media.py"))
DEPS = runpy.run_path(str(HERE.parent / "qa/domestic27/dependencies.py"))
DMI = "type=1,manufacturer=QEMU,product=MingQADomestic,version="
MOUNT = "run-mingdom27.mount"
RELAY = "ming-qa-domestic.service"


def save(vm, stage):
    vm.report["stage"] = stage
    temp = vm.report_path.with_suffix(".tmp")
    with temp.open("x") as stream:
        json.dump(vm.report, stream, indent=2, sort_keys=True, allow_nan=False)
    temp.replace(vm.report_path)
    print("Domestic lifecycle", vm.plan["app"], stage, flush=True)


def host_files(vm, g):
    import vendor_probe
    vendor_probe.verify_payload(vm, g)
    if vm.report["version"] == "27.0.1" and vm.plan["app"] == "motrix":
        for name in ("ming_install_review.py","ming_apt_plan.py"):
            path="/usr/local/lib/ming-os/"+name
            require(g.realpath(path)==path and g.is_file(path) and g.statns(path)["st_uid"]==0
                    and not g.statns(path)["st_mode"] & 0o022
                    and g.read_file(path)==(vm.source/"assets"/name).read_bytes(),"approval fixture changed")
    require(g.realpath(guest.INSTALLER) == guest.INSTALLER and g.statns(guest.INSTALLER)["st_uid"] == 0
            and g.read_file(guest.INSTALLER) == (vm.source / "assets/ming-package-installer.py").read_bytes()
            and b"Exec=ming-store --local-deb %f\n" in g.read_file("/usr/share/applications/ming-local-deb.desktop"),
            "modified package entry")
    return {p: g.checksum("sha256", p) for p in ("/etc/hosts", "/usr/local/bin/ming-authorized-action",
            "/usr/share/polkit-1/actions/org.mingos.store.manage.policy")}


def verify_indexes(g, proof):
    require(set(proof["indexes"]) == set(DEPS["SUITES"]), "index set")
    for suite, index in proof["indexes"].items():
        prefix = DEPS["prefix"](suite)
        require(index["filename"] in [prefix + DEPS["SUFFIX"] + s for s in ("", ".lz4", ".gz", ".xz", ".zst")]
                and DEPS["SHA"].fullmatch(index["packages_sha256"])
                and ((suite == "trixie" and index["valid_until"] is None) or index["valid_until"] > time.time()),
                "index identity")
        for filename, expected in ((prefix + "_InRelease", index["inrelease"]),
                                   (index["filename"], index["packed_sha256"])):
            path = DEPS["LISTS"] + filename
            require(g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == 0
                    and g.checksum("sha256", path) == expected, "candidate signed index mismatch")


def stage_cache(vm, g):
    save(vm, "dependency-baseline")
    location = vm.cache / "verified.json"
    require(vm.plan["app"] in DEPS["TARGETS"] and location.is_file() and location.resolve() == location
            and location.stat().st_size < 65536, "dependency input")
    proof = json.loads(location.read_bytes())
    vm.baseline = DEPS["inventory"](g.read_file("/var/lib/dpkg/status"))
    require(proof["app"] == vm.plan["app"] and proof["requested"] == list(DEPS["TARGETS"][vm.plan["app"]])
            and proof["iso_sha256"] == vm.report["iso_sha256"] and DEPS["SHA"].fullmatch(proof["keyring_sha256"])
            and proof["baseline_sha256"] == DEPS["fingerprint"](vm.baseline)
            and proof["package_count"] == len(vm.baseline), "installed baseline")
    save(vm, "dependency-index-check")
    verify_indexes(g, proof)
    DEPS["validate_archives"](proof["archives"], vm.baseline, vm.plan["app"])
    save(vm, "dependency-cache")
    cache = DEPS["CACHE"]
    for directory in ("/var/cache/apt", cache):
        if not g.exists(directory):
            require(not g.is_symlink(directory) and g.realpath(str(Path(directory).parent)) == str(Path(directory).parent),
                    "cache parent")
            g.mkdir(directory)
            g.chmod(0o755, directory)
        info = g.statns(directory)
        require(g.is_dir(directory) and g.realpath(directory) == directory and info["st_uid"] == 0
                and not info["st_mode"] & 0o022, "cache directory")
    require(not any(item.endswith(".deb") for item in g.ls(cache)), "non-empty cache")
    for row in proof["archives"]:
        path = vm.cache / row["file"]
        target = cache + "/" + row["file"]
        require(path.is_file() and path.resolve() == path and path.stat().st_nlink == 1
                and path.stat().st_size == row["size"] and guest.digest(path) == row["sha256"]
                and not g.exists(target) and not g.is_symlink(target), "dependency asset")
        g.upload(str(path), target)
        g.chmod(0o644, target)
        require(g.statns(target)["st_uid"] == 0 and g.checksum("sha256", target) == row["sha256"],
                "cache changed")
    vm.plan["dependencies"] = proof["archives"]
    vm.report["dependency_cache"] = dict(proof, mode="prefetched-only", installed_before_authorization=False,
                                         signed_indexes_match=True, baseline_exact=True)
    save(vm, "dependency-cache-verified")


def cache_readback(vm, g, phase, completed):
    proof = vm.report["dependency_cache"]
    verify_indexes(g, proof)
    current = DEPS["inventory"](g.read_file("/var/lib/dpkg/status"))
    expected = dict(vm.baseline)
    if phase != "old" or completed:
        expected.update({r["package"]: [r["version"], r["architecture"]] for r in proof["archives"]})
    if completed and phase != "remove":
        expected[vm.plan["package"]] = [vm.plan[phase]["version"], "amd64"]
    elif not completed and phase != "old":
        previous = "old" if phase == "new" else "new"
        expected[vm.plan["package"]] = [vm.plan[previous]["version"], "amd64"]
    vm.report[phase]["expected_installed_set"] = current == expected
    vm.report[phase]["installed_set_sha256"] = DEPS["fingerprint"](current)
    require(current == expected, "unexpected package changes")


def prepare(vm):
    with appliance(vm, False) as (g, build):
        vm.original = host_files(vm, g)
        apps = json.loads(g.read_file(guest.CATALOG))["applications"]
        vm.report["catalog_present"] = any(item["app_id"] == vm.plan["app"] for item in apps)
        prefix = b"Package: " + vm.plan["package"].encode() + b"\n"
        require(not any(p.startswith(prefix) for p in g.read_file("/var/lib/dpkg/status").split(b"\n\n")),
                "package not absent")
        if vm.cache:
            stage_cache(vm, g)
        systems = "/etc/systemd/system/"
        link = systems + "multi-user.target.wants/" + RELAY
        for path in (guest.ENTRY, str(guest.ROOT), link, systems + MOUNT, systems + RELAY,
                     *[str(guest.result(stage)) for stage in guest.PHASES]):
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent)) == str(Path(path).parent), "unexpected fixture")
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755, str(guest.ROOT))
        qa = HERE.parent / "qa/vendor27"
        payload = {src.name: src.read_bytes() for src in (
            HERE / "domestic_guest.py", HERE / "owner_guest.py", HERE / "vendor_guest.py",
            qa / "fixture_user.py", qa / "check_session.py", qa / "launch_diagnostics.py")}
        payload["plan.json"] = json.dumps(vm.plan).encode()
        for name, value in payload.items():
            target = str(guest.ROOT / name)
            g.write(target, bind_fixture(vm, value) if name.endswith(".py") else value)
            g.chmod(0o644, target)
        command = f'/usr/bin/python3 -IB {guest.PROBE} {build["build_id"]} {vm.plan["app"]}'
        g.write(guest.ENTRY, ("[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n"
                              "Name=Offline application QA\nExec=" + command + "\n").encode())
        g.write(systems + MOUNT, b"""[Unit]
Description=Read-only disposable QA input
ConditionVirtualization=vm
[Mount]
What=/dev/disk/by-label/MINGDOM27
Where=/run/mingdom27
Type=iso9660
Options=ro,nosuid,nodev,noexec
TimeoutSec=25
""")
        g.write(systems + RELAY, f"""[Unit]
Description=Fixed offline QA events
ConditionVirtualization=vm
Requires={MOUNT}
After=local-fs.target {MOUNT}
Before=display-manager.service
[Service]
Type=simple
User={username(vm)}
RuntimeDirectory=ming-qa-domestic
RuntimeDirectoryMode=0700
ExecStart={command} relay
RuntimeMaxSec=540
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (guest.ENTRY, systems + MOUNT, systems + RELAY):
            g.chmod(0o644, path)
        g.ln_s("../" + RELAY, link)


def boot_offline(vm, phase):
    import owner_probe
    require(owner_probe.ci_only() and phase in guest.PHASES, "private CI only")
    identity(vm)
    # Attach an extra, explicitly read-only USB mass-storage device by QMP
    # while the machine is stopped. No external media during installation.
    vm.flags = ["-S", "-smbios", DMI + phase]
    vm.boot(phase)
    args = vm.proc.args
    require(vm.call("query-kvm")["enabled"] is True and not vm.call("query-status")["running"]
            and args[args.index("-nic")+1] == "none" and args.count("-drive") == 1
            and args[-5:] == vm.flags + ["-boot", "order=c"]
            and not any(k in args for k in ("-cdrom", "-netdev", "-virtfs", "-fsdev")), "machine")
    vm.call("blockdev-add", **{"node-name": "qaobjects", "driver": "raw", "read-only": True,
                              "file": {"driver": "file", "filename": str(vm.medium), "read-only": True}})
    vm.call("device_add", driver="usb-storage", drive="qaobjects", id="domesticmedia", serial="MingDomestic27")
    blocks = [b["inserted"] for b in vm.call("query-block") if "inserted" in b]
    require(len(blocks) == 2 and len([b for b in blocks if b["file"] == str(vm.disk)
            and b["drv"] == "qcow2" and b["ro"] is False]) == 1
            and len([b for b in blocks if b.get("node-name") == "qaobjects" and b["ro"] is True
                     and b["drv"] == "raw" and b["image"]["virtual-size"] == vm.medium.stat().st_size]) == 1,
            "wrong media")
    vm.report[phase]["qmp_readonly"] = True
    vm.call("cont")


def records(vm, phase):
    path = vm.work / (phase + ".serial")
    require(path.stat().st_size < 2 * 1024**2, "unexpected serial length")
    return [v.decode("ascii") for v in re.findall(rb"MING_DOMESTIC:([a-z-]{1,40});", path.read_bytes())]


def order(phase):
    require(phase in guest.PHASES, "phase")
    return [s for s in guest.EVENTS if phase != "remove" or s != "launched"]


def authorize(vm, phase, secret):
    import owner_probe
    row = vm.report[phase]
    expected = order(phase)[:3]
    require(owner_probe.ci_only() and row["events"] == expected and not row.get("submitted")
            and row["qmp_readonly"] and vm.flags == ["-S", "-smbios", DMI + phase]
            and re.fullmatch("[abcdefghjkmnpqrstuvwx23456789]{20}", secret), "challenge")
    row["submitted"] = True
    for key in [*secret, "ret"]:
        require(records(vm, phase) == expected, "challenge changed")
        vm.key(key)


def observe(vm, phase, secret):
    row = vm.report[phase]
    for event in order(phase):
        picker = (event == "review" and phase == "old" and getattr(vm, "plan", {}).get("app") == "wps"
                  and vm.plan.get("legacy") is False)
        deadline = time.monotonic() + (285 if event == "transaction" else 175 if picker else 100)
        previous = time.monotonic()
        while True:
            vm.alive()
            require(time.monotonic() < deadline, "timeout")
            values = records(vm, phase)
            count = len(row["events"])
            require(values[:count] == row["events"], "event prefix")
            if len(values) > count:
                current = values[count]
                if current != event:
                    row["failure"] = current if current in guest.ERRORS else "unrecognized"
                    save(vm, phase + "-stopped-" + event)
                    return False
                if event == "authorization":
                    require(len(values) == count + 1 and time.monotonic() - previous < 1, "stale authorization")
                row["events"].append(current)
                if event == "authorization":
                    authorize(vm, phase, secret)
                    del secret
                save(vm, phase + "-" + event)
                break
            previous = time.monotonic()
            time.sleep(.09)
    return True


def checked(data):
    require(type(data) is dict and data.get("outcome") in guest.ERRORS + ("done",), "result")
    for key, value in data.items():
        if key == "outcome":
            continue
        if key == "mentioned_libraries":
            require(type(value) is list and len(value) <= len(guest.LIBS)
                    and all(v in guest.LIBS for v in value), "unknown library")
        elif key in guest.FLAGS:
            require(type(value) is bool, "flag")
        else:
            require(key in guest.COUNTS and type(value) is int and 0 <= value <= 100000, "unexpected field")
    return data


def accepted(data, phase, dependencies=0, app=None):
    common = ("media_readonly", "offline", "input_verified", "authenticated",
              "package_readback", "store_journal", "marker_retained", "audit_clean")
    if data.get("outcome") != "done" or not all(data.get(k) is True for k in common):
        return False
    if phase == "old" and dependencies:
        if (data.get("apt_only_target") is not False or data.get("cache_count") != dependencies
                or not data.get("cache_verified") or not data.get("dependency_plan_exact")):
            return False
    elif data.get("apt_only_target") is not True:
        return False
    if phase == "remove":
        return data.get("removed") is True and data.get("catalog_hit") is True and data.get("apt_actions") == 1
    try:
        guest.entry_checks(data, app)
    except (KeyError, RuntimeError):
        return False
    return (phase in ("old", "new") and data.get("entry_verified") is True and data.get("window_stable") is True
            and data.get("apt_actions") == 2 * (1 + (dependencies if phase == "old" else 0))
            and 180 <= data.get("width", 0) <= 4096
            and 100 <= data.get("height", 0) <= 4096 and data.get("process_count", 0) > 0
            and data.get("sandbox_disabled") is False
            and (phase == "old" or data.get("bad_archive_rejected") and data.get("previous_intact")))


def inspect(vm, phase, completed):
    row, plan = vm.report[phase], vm.plan
    with appliance(vm, True) as (g, _):
        require(host_files(vm, g) == vm.original, "changed hosts or authorization path")
        row["hosts_and_policy_unchanged"] = True
        path = str(guest.result(phase))
        require(g.is_file(path) and g.realpath(path) == path and 2 < g.filesize(path) < 8192, "result")
        row["guest"] = data = checked(json.loads(g.read_file(path)))
        package = plan["package"].encode()
        entries = [r.splitlines() for r in g.read_file("/var/lib/dpkg/status").split(b"\n\n")
                   if r.startswith(b"Package: " + package + b"\n")]
        installed = [r for r in entries if b"Status: install ok installed" in r]
        row["installed_on_disk"] = len(installed) == 1
        if vm.cache:
            cache_readback(vm, g, phase, "transaction" in row["events"])
        # Successful installation is independently audited even if the
        # launcher's ownership or execution check stops a later stage.
        if "transaction" not in row["events"]:
            require(not completed, "missing transaction")
            return
        require(row["submitted"] and data.get("store_journal") and data.get("package_readback")
                and data.get("authenticated") and data.get("audit_clean"), "transaction")
        if completed:
            require(row["events"] == order(phase)
                    and accepted(data, phase, len(plan.get("dependencies", [])), plan["app"]), "cycle")
        desktop = "/usr/share/applications/" + plan["desktop"]
        if phase == "remove":
            require(not installed and not g.exists(desktop), "not removed")
            log = "/var/log/ming-store-transactions.jsonl"
            require(g.is_file(log) and g.realpath(log) == log and g.statns(log)["st_uid"] == 0
                    and g.filesize(log) < 1024**2, "journal")
            events = [json.loads(line) for line in g.read_file(log).splitlines() if line]
            rows = [r for r in events if r.get("provider") == "vendor-official" and r.get("app_id") == plan["app"]
                    and r.get("action") == "remove"]
            require([r.get("state") for r in rows] == ["resolving", "awaiting_authorization", "installing",
                    "readback", "refreshing", "succeeded"] and len({r.get("request_id") for r in rows}) == 1,
                    "removal audit")
            row["root_journal_confirmed"] = True
        else:
            version = plan[phase]["version"].encode()
            require(len(installed) == 1 and b"Version: " + version in installed[0]
                    and b"Architecture: amd64" in installed[0] and g.is_file(desktop)
                    and g.realpath(desktop) == desktop and g.statns(desktop)["st_uid"] == 0, "dpkg")
            logfile = "/var/log/dpkg.log"
            require(g.realpath(logfile) == logfile and g.is_file(logfile) and g.filesize(logfile) < 16 * 1024**2,
                    "dpkg log")
            action = b" install " if phase == "old" else b" upgrade "
            old = b"<none>" if phase == "old" else plan["old"]["version"].encode()
            require(any(line.endswith(action + package + b":amd64 " + old + b" " + version)
                        for line in g.read_file(logfile).splitlines()), "dpkg action")
            row["dpkg_action"] = "install" if phase == "old" else "upgrade"
            row["version"] = plan[phase]["version"]
            if vm.cache and phase == "old":
                vm.report["dependency_cache"]["installed_by_store_transaction"] = True
        mark = str(guest.MARKER)
        require(g.is_file(mark) and g.realpath(mark) == mark and g.filesize(mark) == len(guest.CONTENT)
                and g.read_file(mark) == guest.CONTENT and g.statns(mark)["st_mode"] & 0o777 == 0o600
                and g.statns(mark)["st_uid"] == g.statns(str(guest.HOME))["st_uid"], "document")
        row["transaction_disk_readback"] = True
        row["disk_readback"] = completed


def complete(report):
    cache = report.get("dependency_cache", {})
    if cache and not cache.get("installed_by_store_transaction"):
        return False
    for phase in guest.PHASES:
        row = report.get(phase, {})
        data = row.get("guest", {})
        if (not row.get("disk_readback") or row.get("events") != order(phase) or not row.get("qmp_readonly")
                or (cache and not row.get("expected_installed_set"))
                or not accepted(data, phase, len(cache.get("archives", [])), report.get("app")) or not row.get("hosts_and_policy_unchanged")):
            return False
        if report.get("version") == "27.0.1" and report.get("app") == "motrix" and phase != "remove" and not all(
                data.get(k) is True for k in ("exact_preview","exact_summary","exact_staged_request")):
            return False
        if phase != "old" and (not data.get("profile_retained") or not 0 < data.get("profile_files", 0) <= 64):
            return False
        if phase != "remove" and (not data.get("renderer_restricted") or not data.get("renderer_count", 0)
                or not data.get("renderer_count") == data.get("filtered") == data.get("no_new_privs")):
            return False
    return report["remove"].get("root_journal_confirmed") is True


def exercise_domestic(vm, secret):
    require(bool(vm.fresh_owner)==(vm.report["version"]=="27.0.1"),"installed account identity")
    with fixture_paths(vm,(guest,("HOME","MARKER","JOURNAL"))):
        exercise_bound(vm,secret)


def exercise_bound(vm, secret):
    import owner_probe
    import run
    owner_probe.bound(vm, "installed")
    save(vm, "clean-shutdown")
    run.normal_power(vm, "shutdown")
    save(vm, "prepare")
    prepare(vm)
    for phase in guest.PHASES:
        if phase == "remove" and not vm.report["catalog_present"]:
            vm.report["remove"] = dict(failure="no-catalog", events=[])
            save(vm, "store-removal-unavailable")
            return
        vm.report[phase] = {"events": []}
        save(vm, phase + "-boot")
        boot_offline(vm, phase)
        save(vm, phase + "-login")
        owner_probe.login(vm, secret)
        completed = observe(vm, phase, secret)
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145) == 0, "shutdown")
        vm.stream.close()
        vm.sock.close()
        inspect(vm, phase, completed)
        if not completed:
            save(vm, phase + "-failed")
            return
        if phase == "new":
            vm.report["normal_exit_verified"] = all(
                vm.report[k]["guest"].get("exited_after_close") is True for k in ("old", "new"))
        save(vm, phase + "-readback")
    vm.report["passed"] = complete(vm.report)
    save(vm, "verified" if vm.report["passed"] else "incomplete-evidence")


def main(folder, app):
    import owner_probe
    import run
    from update_gui import ocr

    require(owner_probe.ci_only() and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted", "CI only")
    selected = MEDIA["request"](HERE / "domestic-request")
    if os.environ.get("GITHUB_REF") == MEDIA["EXACT_BRANCH"]:
        require(app=="motrix" and selected.get("image")==MEDIA["EXACT_ISO"]
                and selected.get("static_run")==52522352495,"exact release scope")
    require(selected.get("mode") != "static" and app in selected["apps"], "selection")
    _, _, plan = MEDIA["plan"](app)
    media = folder / "media"
    build = json.loads((media / "build.json").read_bytes())
    number, commit, digest, size = selected["image"].split()
    require(type(build["iso_size"]) is int and int(size) == build["iso_size"], "image length")
    report = owner_probe.candidate(" ".join((number, commit, digest)), build, os.environ["CANDIDATE_SHA"])
    iso = run.verified_iso(media)
    medium = folder / "objects/domestic.iso"
    audit = json.loads((folder / "objects/audit.json").read_bytes())
    MEDIA["verify_report"](audit, app, False)
    if app in MEDIA["REVIEW"]:
        prior = folder / "prior/audit.json"
        original = MEDIA["prior_proof"](prior, app)
        require(audit["static_run"] == selected["static_run"] and audit["static_sha256"] == guest.digest(prior)
                and all(original[stage]["payload"] == audit[stage]["payload"] for stage in ("old", "new")),
                "changed preflight")
    require(medium.resolve() == medium and medium.is_file() and audit["plan"] == plan
            and audit["metadata_verified"] is True and audit["source_license_hashes_verified"] is True
            and guest.digest(medium) == audit["media_sha256"], "media")
    for phase in ("old", "new"):
        plan[phase]["payload"] = audit[phase]["payload"]
    report.update(app=app, package=plan["package"], desktop=plan["desktop"], source_audit=audit,
                  profile=build["profile"], attempt=selected["attempt"], install_entry="ming-store --local-deb",
                  normal_exit_verified=False, online_store_tested=False, vendor_functionality_tested=False, agreement_accepted=False,
                  account_login_tested=False, real_accounts=False, publisher_signature_verified=False,
                  negative_scope="invalid archive inspection before retry; no interrupted dpkg mutation",
                  fixture="one fresh installed disk per application, reboot between phases")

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

    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as temporary:
        work = Path(temporary)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PrivateVM(work, out, "bios", 4096)
        vm.owner_check = True
        vm.interaction_check = vm.metrics = vm.extended = vm.observe_display = False
        vm.plan, vm.report, vm.medium = plan, report, medium
        vm.cache = folder / "deps" if selected.get("dependencies") == "webkit41" else None
        vm.source = HERE.parents[1] / "pinned-domestic-source"
        vm.report_path = folder / "domestic-report.json"
        try:
            save(vm, "clean-install")
            # Only the private host test dispatch is selected here. The common
            # installer and login run unchanged. No product path is patched.
            with patch.object(owner_probe, "exercise_owner", exercise_domestic):
                run.exercise(vm, iso, 1)
            require(vm.report["passed"], "incomplete lifecycle")
        finally:
            vm.stop()
            save(vm, vm.report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve(), sys.argv[2])
    except Exception as exc:
        print("Offline lifecycle stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
