"""Bound, offline installed-image desktop checks with an official Debian APT bundle."""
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
import time

from PIL import Image

HERE = Path(__file__).resolve().parent
VM = HERE.parents[1] / "vm27"
sys.path.insert(0, str(VM))
import run
import workspace_probe as workspace
from owner_probe import ci_only, login
from update_fixture import appliance, require
from importlib.util import spec_from_file_location, module_from_spec

spec = spec_from_file_location("catalog_install", HERE / "install.py")
installer = module_from_spec(spec)
spec.loader.exec_module(installer)
ROOT = "/usr/local/lib/ming-qa-catalog-vm"
CACHE = "/home/mingtester/.cache/ming-qa-catalog-vm"
APPS = installer.APPS
UNIT = "/etc/systemd/system/"
WANTS = UNIT + "multi-user.target.wants/"


def save(vm, stage):
    vm.report["stage"] = stage
    temporary = vm.report_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(vm.report, indent=2) + "\n")
    temporary.replace(vm.report_path)
    print("Catalog installed VM:", stage, flush=True)


def bundle(vm):
    with appliance(vm, True) as (g, _):
        status = g.read_file("/var/lib/dpkg/status")
    baseline = installer.inventory(status)
    require(not any(key[0] in APPS for key in baseline), "apps already present")
    source = vm.work / "package-status"
    source.write_bytes(status)
    output = vm.work / "bundle"
    output.mkdir(mode=0o755)
    subprocess.run(["docker", "run", "--rm", "--platform=linux/amd64", "--memory=2g",
                    "--cpus=2", "--security-opt=no-new-privileges",
                    "--mount", f"type=bind,source={source},target=/input/status,readonly",
                    "--mount", f"type=bind,source={HERE / 'fetch.sh'},target=/fetch.sh,readonly",
                    "--mount", f"type=bind,source={output},target=/out",
                    "debian:13", "bash", "/fetch.sh"],
                   timeout=360, check=True, stdout=subprocess.DEVNULL)
    plan = (output / "plan").read_text()
    planned = {ln.split()[1].split(":")[0] for ln in plan.splitlines() if ln.startswith("Inst ")}
    existing = sorted(planned.intersection(key[0] for key in baseline))
    vm.report["dependency_plan_preserves_existing"] = not existing and not any(
        ln.startswith("Remv ") for ln in plan.splitlines())
    vm.report["existing_package_changes_requested"] = len(existing)
    save(vm, "dependency_plan")
    require(vm.report["dependency_plan_preserves_existing"], "APT plans replacement or removal")
    files = sorted(output.glob("*.deb"))
    require(4 <= len(files) <= 160 and sum(f.stat().st_size for f in files) <= 512*1024**2,
            "package bounds")
    manifest = []
    for file in files:
        require(file.is_file() and not file.is_symlink()
                and re.fullmatch(r"[A-Za-z0-9_.%+~:-]+\.deb", file.name), "unexpected package path")
        raw = subprocess.check_output(["dpkg-deb", "--showformat=${Package}\t${Architecture}\t${Version}",
                                      "--show", str(file)], universal_newlines=True, timeout=10)
        name, arch, version = raw.split("\t")
        require(re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", name) and arch in ("amd64", "all")
                and re.fullmatch(r"[A-Za-z0-9.+:~_-]+", version)
                and not any(key[0] == name for key in baseline), "already installed or invalid package")
        manifest.append(dict(name=name, architecture=arch, version=version,
                             filename=file.name, sha256=hashlib.sha256(file.read_bytes()).hexdigest()))
    require(len({row["name"] for row in manifest}) == len(manifest)
            and {row["name"] for row in manifest} == planned and set(APPS) <= planned, "bundle differs from plan")
    vm.report["signed_debian_bundle"] = True
    vm.report["bundle_packages"] = len(manifest)
    return status, baseline, output, manifest


def prepare(vm, status, directory, manifest):
    with appliance(vm, False) as (g, build):
        workspace.verify_oobe(g)
        paths = (ROOT, "/etc/xdg/autostart/ming-qa-catalog-vm.desktop",
                 UNIT+"ming-qa-catalog-install.service", WANTS+"ming-qa-catalog-install.service",
                 UNIT+"ming-qa-catalog-done.path", UNIT+"ming-qa-catalog-done.service",
                 WANTS+"ming-qa-catalog-done.path", CACHE)
        for path in paths:
            require(not g.exists(path) and not g.is_symlink(path), "existing QA fixture")
        g.mkdir(ROOT)
        g.chmod(0o755, ROOT)
        g.mkdir(ROOT+"/packages")
        for filename in ("install.py", "guest.py"):
            g.write(ROOT+"/"+filename, (HERE/filename).read_bytes())
            g.chmod(0o644, ROOT+"/"+filename)
        g.write(ROOT+"/manifest.json", json.dumps(manifest).encode())
        g.write(ROOT+"/status", status)
        g.chmod(0o600, ROOT+"/status")
        for row in manifest:
            target = ROOT+"/packages/"+row["filename"]
            g.upload(str(directory/row["filename"]), target)
            g.chmod(0o644, target)
            require(g.checksum("sha256", target) == row["sha256"], "bundle readback")
        sha = build["source_commit"]
        service = f"""[Unit]
Description=Disposable catalog QA package setup
ConditionVirtualization=vm
ConditionPathExists=!{ROOT}/install-result.json
After=local-fs.target
Before=display-manager.service
[Service]
Type=oneshot
PrivateNetwork=yes
ExecStart=/usr/bin/python3 -IB {ROOT}/install.py {sha}
TimeoutStartSec=300
StandardOutput=null
StandardError=null
"""
        g.write(paths[2], service.encode())
        g.chmod(0o644, paths[2])
        g.ln_s("../ming-qa-catalog-install.service", paths[3])
        g.write(paths[1], f"""[Desktop Entry]
Type=Application
OnlyShowIn=Ming;
Name=Disposable catalog check
Exec=/usr/bin/python3 -IB {ROOT}/guest.py {sha}
""".encode())
        g.chmod(0o644, paths[1])
        g.write(paths[4], f"""[Unit]
Description=Observe disposable catalog result
ConditionVirtualization=vm
[Path]
PathExists={CACHE}/report.json
""".encode())
        g.write(paths[5], b"""[Unit]
Description=Relay only fixed catalog completion
ConditionVirtualization=vm
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -ec 'test "$(cat /sys/class/dmi/id/product_name)" = MingQAWorkspace && echo MING_QA_CATALOG_DONE >/dev/ttyS0'
""")
        g.chmod(0o644, paths[4])
        g.chmod(0o644, paths[5])
        g.ln_s("../ming-qa-catalog-done.path", paths[6])


def read(g, path, limit=16384):
    return workspace.read(g, path, limit)


def inspect(vm, baseline, manifest):
    with appliance(vm, True) as (g, build):
        workspace.verify_oobe(g)
        after = installer.inventory(g.read_file("/var/lib/dpkg/status"))
        vm.report["existing_package_versions_retained"] = all(after.get(k) == v for k, v in baseline.items())
        setup = json.loads(read(g, ROOT+"/install-result.json"))
        stage = setup.get("stage")
        vm.report["setup"] = checked = {
            "passed": setup.get("passed") is True and stage == "installed",
            "stage": stage if stage in ("identity", "bundle", "simulate", "install", "installed") else "unknown",
            "plan_exact": setup.get("plan_exact") is True,
        }
        error = setup.get("error_type")
        if error is not None:
            checked["error_type"] = error if error in ("OSError", "ValueError", "KeyError", "RuntimeError",
                "CalledProcessError", "TimeoutExpired", "FileNotFoundError", "PermissionError") else "other"
        for key in ("expected_new_packages", "planned_new_packages", "planned_missing_packages",
                    "planned_unexpected_packages", "planned_existing_packages", "planned_wrong_versions",
                    "planned_removals", "planned_malformed_installs", "actual_existing_changed",
                    "actual_new_packages", "actual_expected_missing", "retained_count", "added_count"):
            value = setup.get(key)
            if type(value) is int and 0 <= value <= 10000:
                checked[key] = value
        for verb in ("simulate", "install"):
            code = setup.get(verb+"_exit_code")
            if type(code) is int and -128 <= code <= 255:
                checked[verb+"_exit_code"] = code
            categories = setup.get(verb+"_error_categories")
            if type(categories) is list:
                allowed = set(installer.APT_ERRORS) | {"other_apt_error"}
                checked[verb+"_error_categories"] = [name for name in categories if name in allowed]
        installed = all(after.get((row["name"], row["architecture"])) == row["version"] for row in manifest)
        vm.report["new_packages_installed"] = installed
        data = json.loads(read(g, CACHE+"/report.json"))
        require(data.get("source_commit") == build["source_commit"]
                and data.get("offline") is True and data.get("ordinary_user") is True, "guest identity")
        for name in APPS:
            record = data["apps"].get(name, {})
            version = next(row["version"] for row in manifest if row["name"] == name)
            desktop = "/usr/share/applications/"+name+".desktop"
            state = {"version": version, "desktop_present": g.is_file(desktop), "passed": False,
                     "visible": record.get("visible") is True, "normal_exit": record.get("normal_exit") is True,
                     "stage": record.get("stage") if record.get("stage") in ("launch", "sample", "close", "checked") else "missing"}
            code = record.get("exit_code")
            state["exit_code"] = code if type(code) is int and -128 <= code <= 255 else None
            if state["visible"] and record.get("review") is True:
                raw = read(g, CACHE+"/"+name+".png", 8*1024**2)
                with Image.open(io.BytesIO(raw)) as image:
                    require(image.format == "PNG" and image.size == (1280, 800), "frame")
                    image.load()
                    target = vm.report_path.parent/(name+".png")
                    image.convert("RGB").save(target, format="PNG")
                state["synthetic_screenshot_sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
            sample = record.get("sample")
            state["sample"] = sample if sample in ("fixture-colours-visible", "fixture-unconfirmed",
                    "calculator-keys-sent", "recorder-tool-only") else "not-tested"
            state["passed"] = (record.get("passed") is True and state["visible"] and state["normal_exit"]
                               and state["desktop_present"] and "synthetic_screenshot_sha256" in state)
            vm.report["results"][name] = state
        vm.report["passed"] = (vm.report["existing_package_versions_retained"] and installed
                               and vm.report["setup"]["passed"]
                               and all(vm.report["results"][name]["passed"] for name in APPS))


def exercise(vm, secret):
    workspace.bound(vm, "installed")
    vm.report["scope"] = "actual D04 installed Ming session with offline signed Debian APT fixture"
    vm.report["store_gui_authorization_tested"] = False
    vm.report["package_uninstall_tested"] = False
    run.normal_power(vm, "shutdown")
    save(vm, "offline_installed")
    status, baseline, directory, manifest = bundle(vm)
    save(vm, "signed_new_packages")
    prepare(vm, status, directory, manifest)
    vm.boot("workspace")
    workspace.bound(vm, "workspace")
    login(vm, secret)
    save(vm, "ordinary_session")
    try:
        deadline = time.monotonic()+330
        serial = vm.work/"workspace.serial"
        while time.monotonic() < deadline:
            vm.alive()
            if b"MING_QA_CATALOG_DONE" in serial.read_bytes():
                vm.report["guest_done"] = True
                break
            time.sleep(.7)
    finally:
        run.normal_power(vm, "shutdown")
        vm.report["guest_shutdown"] = True
        save(vm, "disk_readback")
        inspect(vm, baseline, manifest)
        save(vm, "verified" if vm.report["passed"] else "guest_failed")
    require(vm.report["passed"] and vm.report.get("guest_done"), "catalog acceptance incomplete")


def main():
    require(ci_only(), "hosted RC2 KVM only")
    # Reuse the protected clean-install callback without modifying the existing test.
    workspace.exercise_workspace = exercise
    workspace.main(Path(sys.argv[1]).resolve(), 4096)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("Catalog probe stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
