"""Only run on a fresh release-candidate KVM. Export restricted, typed evidence."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "daily-upgrade27"))
import runner as daily
import vendor_probe as vendor
import owner_probe
import run
from update_fixture import appliance, require
from update_gui import ocr

sys.path.insert(0, str(HERE))
import portable_guest as guest
import portable_scope as scope

base = daily.base
save = vendor.save
GUEST = "/usr/local/lib/ming-os/"
RESTRICT = "/etc/udev/rules.d/99-ming-qa-portable.rules"
RULE = b'KERNEL=="fuse", TAG-="uaccess", MODE:="0000"\n'
PRODUCT = {
    "/usr/local/bin/ming-appimage-installer": "assets/ming-appimage-installer.py",
    **{GUEST + name: "assets/" + name for name in (
        "ming_appimage_storage.py", "ming_storage_routes.py", "ming-storage27.py", "ming_market27.py")},
    **{GUEST + "ming-compat/" + name: "apps/ming-compat/" + name for name in (
        "packages.py", "center.py", "portable_store27.py", "portable_ui27.py")},
}


def protections(vm, g):
    protected = daily.branded.protected(vm, g)
    for file, source in PRODUCT.items():
        expected = vm.source / source
        require(expected.is_file() and expected.resolve() == expected and g.is_file(file)
                and g.realpath(file) == file and g.statns(file)["st_uid"] == 0
                and not g.statns(file)["st_mode"] & 0o022 and expected.read_bytes() == g.read_file(file),
                "product-source")
        protected[file] = g.checksum("sha256", file)
    if vm.plan["mode"] == "extract":
        require(g.read_file(RESTRICT) == RULE and g.realpath(RESTRICT) == RESTRICT, "simulation")
    else:
        require(not g.exists(RESTRICT), "natural FUSE")
    protected["dpkg"] = g.checksum("sha256", "/var/lib/dpkg/status")
    return protected, daily.branded.sensitive_inventory(g)


def profile(g, uid):
    # Compare generated non-secret preference files only in host memory.
    files = {}
    for parent in (".config", ".local/share"):
        folder = str(guest.HOME / parent)
        require(g.is_dir(folder) and g.realpath(folder) == folder, "config-parent")
        for name in g.ls(folder):
            if not re.fullmatch(r"(?:com[.]adilhanney[.])?saber", name, re.I):
                continue
            root = folder + "/" + name
            require(g.is_dir(root) and g.realpath(root) == root, "config-root")
            members = g.find(root)
            require(len(members) < 5000, "config-limit")
            for entry in members:
                entry = entry.lstrip("/")
                if not re.fullmatch(r"(?:.*/)?(?:shared_preferences|preferences|settings|config)[.]json",entry,re.I):
                    continue
                path = root + "/" + entry
                require(g.realpath(path) == path and g.is_file(path) and 0 < g.filesize(path) <= 2**21, "config")
                info = g.statns(path)
                require(info["st_uid"] == uid and info["st_nlink"] == 1, "config-owner")
                files[path] = (info["st_uid"], info["st_gid"], info["st_mode"], g.checksum("sha256", path))
    return files


def prepare(vm):
    base.PROBE = guest.ENTRY
    base.PHASES = tuple(guest.PHASES)
    vm.cache = None
    daily.lab.prepare(vm)
    vm.report.pop("catalog_present", None)  # The personal channel is not the DEB catalog.
    with appliance(vm, False) as (g, _):
        for path in (HERE / "portable_guest.py", ROOT / "tools/vm27/publisher_guest.py"):
            dest = str(base.ROOT / path.name)
            require(not g.exists(dest) and not g.is_symlink(dest), "fixture")
            g.write(dest, path.read_bytes())
            g.chmod(0o644, dest)
            require(g.read_file(dest) == path.read_bytes() and g.statns(dest)["st_uid"] == 0, "fixture-owner")
        require(not g.exists(RESTRICT) and not g.is_symlink(RESTRICT)
                and g.realpath(str(Path(RESTRICT).parent)) == str(Path(RESTRICT).parent), "udev")
        if vm.plan["mode"] == "extract":
            g.write(RESTRICT, RULE)
            g.chmod(0o644, RESTRICT)
        hosts = g.read_file("/etc/hosts")
        require(g.realpath("/etc/hosts") == "/etc/hosts" and not any(h.encode() in hosts for h in scope.HOSTS), "hosts")
        g.write("/etc/hosts", hosts + ("\n" + daily.nic(vm.addresses, vm.permit)[1]).encode())
        vm.uid = g.statns(str(guest.HOME))["st_uid"]
        require(1000 <= vm.uid < 60000 and not profile(g, vm.uid), "fresh-profile")
        vm.protected = protections(vm, g)


def observe(vm, phase):
    row = vm.report[phase]
    for expected in guest.PHASES[phase]:
        end = time.monotonic() + (355 if expected == "updated" else 115)
        while True:
            vm.alive()
            require(time.monotonic() < end, "timeout")
            events = daily.lab.records(vm, daily.phase_name(phase))
            n = len(row["events"])
            require(events[:n] == row["events"], "eventorder")
            if len(events) > n:
                actual = events[n]
                if actual != expected:
                    row["failure"] = actual if actual in guest.ERRORS else "unknown"
                    return False
                row["events"].append(expected)
                if phase == "new" and expected in ("review", "approved"):
                    daily.bound(vm, phase)
                    require(len(events) == n+1 and not vm.permit.exists(), "grant-order")
                    if expected == "review":
                        vm.pending.touch(mode=0o600, exist_ok=False)
                        vm.call("set_link", name="dailylink", up=True)
                    else:
                        require(vm.pending.exists(), "grant")
                        vm.stats.touch(mode=0o600, exist_ok=False)
                        temp = vm.permit.with_suffix(".ready")
                        with temp.open("x") as out:
                            os.fchmod(out.fileno(), 0o600)
                            out.write("".join(f"{h} {vm.addresses[h]}\n" for h in scope.HOSTS))
                        temp.rename(vm.permit)
                        vm.pending.unlink()
                        row["enabled_after_confirmation"] = True
                if expected == "updated":
                    daily.disconnect(vm)
                save(vm, phase + "-" + expected)
                break
            time.sleep(.1)
    return True


def diagnostics(vm, phase):
    # Failure receipts are untrusted. Publish only bounded diagnostics, never
    # error text, guest paths, command lines, screenshots or account records.
    with appliance(vm, True) as (g, _):
        path = str(base.result(phase))
        if (not g.is_file(path) or g.realpath(path) != path or g.statns(path)["st_uid"] != vm.uid
                or not 0 < g.filesize(path) <= 2048):
            return
        fields = json.loads(g.read_file(path))
        evidence = vm.report[phase]
        if phase in ("old", "reopen") and "launch" in fields:
            evidence["launch"] = guest.report_fields(fields["launch"])
            if fields.get("control"):
                evidence["failure_only_desktop_control"] = guest.control_fields(fields["control"])
        for flag in ("fuse_accessible", "observed_fuse", "observed_readonly"):
            if type(fields.get(flag)) is bool:
                evidence[flag] = fields[flag]
        mode = fields.get("observed_root_mode")
        if type(mode) is int and 0 <= mode <= 0o7777:
            evidence["observed_root_mode"] = oct(mode)


def receipt(g, vm, phase):
    path = str(base.result(phase))
    require(g.realpath(path) == path and g.is_file(path) and g.statns(path)["st_uid"] == vm.uid
            and g.filesize(path) < 2048, "receipt")
    fields = json.loads(g.read_file(path))
    require(fields.pop("outcome") == "done" and fields.pop("fuse_accessible") is (vm.plan["mode"] == "fuse"),
            "incomplete")
    if phase in ("old", "reopen"):
        wants_fuse = vm.plan["mode"] == "fuse"
        launch = fields.pop("launch")
        require(guest.verified_launch(launch, fields["pid"]), "launch-identity")
        require(fields.pop("observed_fuse") is fields.pop("observed_readonly") is wants_fuse
                and fields.pop("observed_root_mode") == fields["root_mode"]
                and fields.pop("runtime_verified") is fields.pop("offline") is fields.pop("executable_verified") is True
                and set(fields) == {"pid", "root_mode", "width", "height", "sampled_seconds", "writable_copyright_count"}
                and 0 <= fields["writable_copyright_count"] <= 2000
                and all(type(value) is int for value in fields.values())
                and 1 < fields["pid"] < 2**24 and 320 <= fields["width"] <= 4096
                and 200 <= fields["height"] <= 4096 and fields["sampled_seconds"] >= 5
                and 0 <= fields["root_mode"] <= 0o7777 and (vm.plan["mode"] != "extract"
                or not fields["root_mode"] & 0o077), "launch-evidence")
        stage = "old" if phase == "old" else "new"
        return dict(**fields, launch=launch, offline=True, executable_sha256=vm.plan[stage]["executable_sha256"],
                    verified_runtime=vm.plan["mode"], exited=True)
    require(not fields, "unknown-field")
    return {}


def inspect(vm, phase):
    row = vm.report[phase]
    with appliance(vm, True) as (g, _):
        row["guest"] = receipt(g, vm, phase)
        require(protections(vm, g) == vm.protected, "system-integrity")
        marker = str(guest.MARKER)
        require(g.realpath(marker) == marker and g.is_file(marker) and g.filesize(marker) == len(guest.CONTENT)
                and g.read_file(marker) == guest.CONTENT and g.statns(marker)["st_uid"] == vm.uid
                and g.statns(marker)["st_mode"] & 0o7777 == 0o600, "synthetic-document")
        stage = "old" if phase == "old" else "new"
        for key, file in guest.paths(vm.plan).items():
            path = str(file)
            if phase == "remove" or key not in ("meta", "desktop", stage):
                require(not g.exists(path) and not g.is_symlink(path), "leftover")
                continue
            info = g.statns(path)
            require(g.realpath(path) == path and g.is_file(path) and info["st_uid"] == vm.uid
                    and info["st_nlink"] == 1 and not info["st_mode"] & 0o022, "ownership")
            if key == "desktop":
                data = g.read_file(path).decode()
                require(("Exec=/usr/local/bin/ming-appimage-installer run " + vm.plan["old"]["sha256"])
                        in data.splitlines(), "launcher")
                if phase == "old":
                    vm.desktop = data
                require(data == vm.desktop, "launcher-changed")
            elif key == "meta":
                data = json.loads(g.read_file(path))
                require(data == dict(name="Saber", schema=1, architecture="amd64", app_id=vm.plan["old"]["sha256"],
                                     sha256=vm.plan[stage]["sha256"], size=vm.plan[stage]["size"]), "manager")
            else:
                require(g.checksum("sha256", path) == vm.plan[stage]["sha256"]
                        and info["st_size"] == vm.plan[stage]["size"] and info["st_mode"] & 0o100, "payload")
        current = profile(g, vm.uid)
        row.update(profile_count=len(current), synthetic_document_preserved=True, system_unchanged=True,
                   payload_sha256=None if phase == "remove" else vm.plan[stage]["sha256"])
        save(vm, phase + "-readback")
        if phase in ("new", "remove"):
            require(vm.before == current, "profile-changed")
        elif phase == "reopen" and vm.before:
            require(any(vm.before[k][:3] == current[k][:3] for k in vm.before.keys() & current.keys()), "lost-profile")
        vm.before = current
        row["profile_verified"] = bool(current)
        if phase == "new":
            transfers = row["transfers"]
            require(row["enabled_after_confirmation"] and row["link_down"]
                    and all(transfers[host] == dict(hello=count, connected=count, received=count)
                            for host, count in zip(scope.HOSTS, (2, 1))), "official-transfers")
        require(row["events"] == list(guest.PHASES[phase]) and row["readonly_input"], "incomplete-phase")
        row["lifecycle_verified"] = True
        row["passed"] = row["profile_verified"]
        save(vm, phase + ("-verified" if row["passed"] else "-profile-unobserved"))


def exercise(vm, secret):
    daily.bound(vm, "installed")
    save(vm, "first-shutdown")
    run.normal_power(vm, "shutdown")
    vm.addresses = daily.endpoints()
    save(vm, "prepare")
    prepare(vm)
    for phase in guest.PHASES:
        row = vm.report[phase] = dict(events=[], passed=False)
        save(vm, phase + "-boot")
        daily.boot(vm, phase)
        try:
            owner_probe.login(vm, secret)
            save(vm, phase + "-login")
            done = observe(vm, phase)
        finally:
            daily.disconnect(vm)
            if phase == "new":
                row["transfers"] = daily.metrics(vm)
            save(vm, phase + "-powerdown")
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145) == 0, "shutdown")
        vm.stream.close()
        vm.sock.close()
        if not done:
            diagnostics(vm, phase)
            save(vm, phase + "-guest-failed")
        require(done, "incomplete-guest-evidence")
        inspect(vm, phase)
    save(vm, "profile-and-source-check")
    require(all(vm.report[p]["passed"] and vm.report[p]["profile_verified"] for p in guest.PHASES)
            and base.digest(vm.medium) == vm.report["media_sha256"],
            "input-changed")
    vm.report.update(passed=True, store_update_verified=True, offline_reopen_verified=True,
                     uninstall_verified=True, original_preserved=True)
    save(vm, "verified")


class PrivateVM(run.VM):
    def wait(self, name, pattern, timeout=100, interval=3):
        if name not in ("greeter", "welcome"):
            return super().wait(name, pattern, timeout, interval)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            time.sleep(.9)
            image = owner_probe.frame(self)
            if name == "greeter":
                if owner_probe.empty_login(image):
                    return "mingtester"
            elif re.search(pattern, ocr(image, (0, 0, *image.size), mode=11, scale=1)):
                return "欢迎使用MingOS"
        raise TimeoutError()


def main(folder, mode):
    require(daily.ci() and folder.is_dir() and folder.resolve() == folder, "ci-only")
    selection = scope.selection()
    require(mode in selection["modes"], "unselected")
    number, sha, digest, length = selection["image"].split()
    media = folder / "media"
    iso = run.verified_iso(media)
    build = json.loads((media / "build.json").read_bytes())
    require(build["iso_size"] == int(length) and build["xiahai_included"] is False, "length")
    report = owner_probe.candidate(" ".join((number, sha, digest)), build, os.environ["CANDIDATE_SHA"])
    plan = dict(scope.plan(mode, sha), legacy=False)
    proof = json.loads((folder / "objects/prior.json").read_bytes())
    medium = folder / "objects/prior.iso"
    require(medium.is_file() and medium.resolve() == medium and medium.stat().st_nlink == 1
            and base.digest(medium) == proof["media_sha256"] and proof["new_prefetched"] is False
            and proof["predecessor"] == plan["old"]["sha256"], "input")
    report.update(mode=mode, simulated_fuse_unavailable=mode == "extract", app="saber", profile=build["profile"],
                  qa_commit=os.environ["GITHUB_SHA"], attempt=selection["attempt"], static_proofs=scope.PROOFS,
                  media_sha256=proof["media_sha256"], versions=[plan[k]["tag"] for k in ("old", "new")],
                  network="only restricted update boot; TLS to api.github.com and release-assets.githubusercontent.com",
                  predecessor_source=proof["source"], current_prefetched=False, real_accounts=False,
                  vendor_agreement_accepted=False, publisher_signature_verified=False, pen_or_sync_tested=False)
    require(daily.branded.available_mib() >= 4864, "runner-memory")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as tmp, ExitStack() as stack:
        work = Path(tmp)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PrivateVM(work, out, "bios", 4096)
        vm.vendor_check = "saber"
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report, vm.plan, vm.medium = report, plan, medium
        vm.source = ROOT / "pinned-portable-source"
        vm.report_path = folder / "portable-report.json"
        vm.permit = work / "vendor-access"
        vm.pending = work / "vendor-access.pending"
        vm.stats = work / "vendor-access.stats"
        # Adapt the existing bounded daily VM harness only. No changes to
        # installed entry points, desktop files, authentication or HTTPS.
        spec = SimpleNamespace(HOSTS=scope.HOSTS, MEDIA={"BRANCH": scope.BRANCH}, REVIEWS={"saber": scope.PROOFS})
        stack.enter_context(patch.multiple(daily, HERE=HERE, scope=spec, PHASES=tuple(guest.PHASES),
                                           DMI="type=1,manufacturer=QEMU,product=MingQAPortable,version="))
        stack.enter_context(patch.object(daily.https_relay, "HOSTS", scope.HOSTS))
        stack.enter_context(patch.object(vendor, "exercise_vendor", exercise))
        try:
            save(vm, "clean-install")
            run.exercise(vm, iso, 1)
            require(report["passed"], "unverified-cycle")
        finally:
            vm.permit.unlink(missing_ok=True)
            vm.pending.unlink(missing_ok=True)
            vm.stop()
            save(vm, report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), sys.argv[2])
    except Exception as exc:
        print("Portable acceptance stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
