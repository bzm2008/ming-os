"""Offline host evidence for the explicitly pinned protected-removal VM only."""
import hashlib
import json
from pathlib import Path
import re
import stat

import wps_protection as guard
from wps_protection import need


UNIT_DIR = Path("/etc/systemd/system")
BOOT_MARKER = "/home/mingtester/.config/ming-os/oobe-account-done"
LOG = "/var/log/ming-store-transactions.jsonl"


def bind(request, publisher, plan, build):
    guard.request(request, publisher)
    _, _, digest, size = guard.pin()
    need(build["iso_sha256"] == digest and build["iso_size"] == size)
    candidate = dict(plan, **{guard.MODE: True})
    guard.identity(build, candidate)
    plan.update(candidate)


def report():
    return dict(wps_protected_remove=True, protected_remove_verified=False,
                deployment_cycle_verified=False, ordinary_launch_verified=False,
                application_data_semantics_verified=False, long_term_retention_verified=False,
                passed=False, release_hold=True, launch_attempted=False, launch_sandbox_failure_known=True,
                launch_failure_run=52669919853, renderer_verified=False, normal_exit_verified=False,
                reopened_after_cold_boot=False, uninstall_verified=False,
                scope="isolated WPS protected removal only; synthetic settings; launch still blocked")


def order(phase):
    need(phase in ("old", "reopen", "remove"))
    if phase == "reopen":
        return ["session", "done"]
    return ["session", "review", "authorization", "transaction", "done"]


def exists(g, path):
    return g.is_symlink(str(path)) or g.exists(str(path))


def file_identity(g, path):
    path = str(path)
    need(not g.is_symlink(path) and g.is_file(path) and g.realpath(path) == path)
    info = g.statns(path)
    need(stat.S_ISREG(info["st_mode"]) and info["st_nlink"] == 1 and 0 <= info["st_size"] < 16*1024**2)
    return (info["st_uid"], info["st_gid"], stat.S_IMODE(info["st_mode"]), g.checksum("sha256", path))


def install_fixture(g, path, body):
    # Only called from the private VM's stopped appliance. Never access
    # the host path represented by an in-guest destination.
    need(path.parent in (guard.ROOT, UNIT_DIR) and not exists(g, path)
         and g.realpath(str(path.parent)) == str(path.parent))
    g.write(str(path), body)
    g.chmod(0o644, str(path))
    need(file_identity(g, path) == (0, 0, 0o644, guard.digest(body)))


def product(g, vm):
    guard.pin()
    for key, path in guard.PRODUCT.items():
        meta = file_identity(g, path)
        source = vm.source / "assets" / (path.name if key == "helper" else path.name + ".py")
        need(meta[0:2] == (0, 0) and not meta[2] & 0o022 and meta[3] == guard.PIN[key]
             and meta[3] == guard.digest(source.read_bytes()))


def sentinel_state(g, home, create=False):
    owner = g.statns(str(home))
    need(g.realpath(str(home)) == str(home) and stat.S_ISDIR(owner["st_mode"]))
    if home == guard.ROOT_HOME:
        need(owner["st_uid"] == owner["st_gid"] == 0)
    else:
        need(home == guard.USER_HOME and 1000 <= owner["st_uid"] < 60000)
    for index, relative in enumerate(guard.SAMPLES):
        target = home / relative
        for folder in reversed(target.parents):
            if home in folder.parents and exists(g, folder):
                info = g.lstatns(str(folder))
                need(stat.S_ISDIR(info["st_mode"]) and info["st_uid"] == owner["st_uid"]
                     and not info["st_mode"] & 0o002)
        if create:
            need(not exists(g, target))
        else:
            need(file_identity(g, target) == (owner["st_uid"], owner["st_gid"], 0o600,
                                             guard.digest(guard.sample_bytes(home, index))))
    return True


def inventory(g):
    # Never export the names, digests, contents or identifiers of settings.
    states = {BOOT_MARKER: file_identity(g, BOOT_MARKER)}
    for home in (guard.USER_HOME, guard.ROOT_HOME):
        for name in ("Documents", "文档", ".profile", ".bashrc", ".config/Kingsoft",
                     ".config/kingsoft", ".local/share/Kingsoft", ".kingsoft"):
            root = home / name
            if not exists(g, root):
                continue
            paths = [root]
            if not g.is_symlink(str(root)) and g.is_dir(str(root)):
                need(g.realpath(str(root)) == str(root))
                for rel in g.find(str(root)):
                    need(isinstance(rel, str) and len(rel) < 4096 and chr(0) not in rel)
                    part = rel[1:] if rel.startswith("/") else rel
                    need(all(bit not in ("", ".", "..") for bit in part.split("/"))
                         and root / part not in paths)
                    paths.append(root / part)
            need(len(paths) + len(states) <= 512)
            for path in paths:
                name = str(path)
                info = g.lstatns(name)
                meta = tuple(info[k] for k in ("st_uid", "st_gid", "st_mode"))
                if stat.S_ISLNK(info["st_mode"]):
                    states[name] = meta + (g.readlink(name),)
                elif stat.S_ISDIR(info["st_mode"]):
                    states[name] = meta
                else:
                    states[name] = file_identity(g, name)
    return states


def scripts(g):
    for name, expected in guard.SCRIPTS.items():
        path = "/var/lib/dpkg/info/wps-office." + name
        need(file_identity(g, path) == (0, 0, 0o755, expected))
    need(not exists(g, "/opt/kingsoft/.auth"))
    return True


def unchanged(previous, current):
    return all(current.get(k) == v for k, v in previous.items())


def root_journal(g):
    return file_identity(g, LOG) if exists(g, LOG) else None


def prepare(g, vm, build):
    guard.identity(build, vm.plan)
    product(g, vm)
    need(not g.get_network() and vm.proc.poll() == 0
         and json.loads(g.read_file(str(guard.ROOT / "plan.json"))) == vm.plan)
    script = Path(__file__).with_name("wps_protection.py").read_bytes()
    install_fixture(g, guard.SCRIPT, script)
    install_fixture(g, guard.ROOT / "wps-deployment", guard.PIN["build"].encode())
    for name in (guard.SEED, guard.SERVICE):
        path = UNIT_DIR / name
        install_fixture(g, path, guard.unit(name == guard.SEED))
        link = UNIT_DIR / "multi-user.target.wants" / name
        need(not exists(g, link) and g.realpath(str(link.parent)) == str(link.parent))
        g.ln_s("../" + name, str(link))
        need(g.is_symlink(str(link)) and g.readlink(str(link)) == "../" + name)
    need(not any(exists(g, p) for p in (guard.ARM, guard.CANCEL, guard.proof_path("reopen"),
                                       guard.proof_path("remove"))))
    vm.preexisting = inventory(g)
    vm.wps_root_journal = root_journal(g)


def offline_arm(g, vm, phase, build):
    # No /home remount. Only the original user's unprivileged boot unit may
    # create their samples, after a clean shutdown and successful disk readback.
    guard.identity(build, vm.plan)
    product(g, vm)
    row = vm.report[phase]
    need(vm.proc.poll() == 0 and not g.get_network() and row["events"] == order(phase)
         and row["protected_readback"] and not exists(g, guard.proof_path("remove")))
    if phase == "old":
        need(row.get("install_verified") and row.get("submitted") and not exists(g, guard.CANCEL))
        for home in (guard.USER_HOME, guard.ROOT_HOME):
            sentinel_state(g, home, create=True)
        devices = g.list_devices()
        home_id = json.loads(g.read_file("/etc/ming-update/slots.json"))["home"]["uuid"]
        need(len(devices) == 1 and guard.UUID.fullmatch(home_id))
        found = [dev for dev in g.list_partitions()
                 if g.vfs_type(dev) == "ext4" and g.vfs_uuid(dev) == home_id]
        mounts = dict(g.mountpoints())
        need(len(found) == 1 and mounts.get(found[0]) == "/home"
             and list(mounts.values()).count("/home") == 1)
        install_fixture(g, guard.ARM, home_id.encode())
    else:
        need(phase == "reopen" and vm.report["cancel_disk_verified"] and not row.get("submitted")
             and row["guest"]["wps_cancel_unchanged"])
        install_fixture(g, guard.CANCEL, vm.cancel_proof)


def read_proof(g, phase):
    path = guard.proof_path(phase)
    if not exists(g, path):
        return "missing", None
    need(file_identity(g, path)[:3] == (0, 0, 0o644) and g.filesize(str(path)) <= 128)
    record = g.read_file(str(path))
    if re.fullmatch(b"verified [0-9a-f]{64}", record):
        return "verified", record
    for key in ("namespace", "database", "identity", "simulation", "rejected"):
        if record.startswith(key.encode() + b" "):
            return key, None
    return "invalid", None


def readback(vm, g, phase, row, sensitive, package_files):
    data = row["guest"]
    product(g, vm)
    need(file_identity(g, guard.SCRIPT)[3] == guard.digest(Path(__file__).with_name("wps_protection.py").read_bytes()))
    row["sensitive_changes"] = {k: value != vm.before_sensitive[k] for k, value in sensitive.items()}
    row["vendor_activity_observed"] = any(data.get(k) for k in
        ("deployment_service", "deployment_process", "unplanned_process", "process_started_early"))
    current = inventory(g)
    row["preexisting_user_files_retained"] = unchanged(vm.preexisting, current)
    if phase == "old":
        vm.installed_state = current
        vm.install_snapshot = package_files
        row["reviewed_removal_scripts_intact"] = scripts(g)
    else:
        state, receipt = read_proof(g, phase)
        row["protected_check"] = state
        row["user_samples_retained"] = sentinel_state(g, guard.USER_HOME)
        row["root_samples_retained"] = sentinel_state(g, guard.ROOT_HOME)
        row["installed_settings_retained"] = unchanged(vm.installed_state, current)
        need(receipt and data.get("wps_namespace_checked") and row["installed_settings_retained"])
        if phase == "reopen":
            vm.cancel_proof = receipt
            vm.cold_state = current
            row["reviewed_removal_scripts_intact"] = scripts(g)
            row["cancel_disk_unchanged"] = (not row.get("submitted") and package_files == vm.install_snapshot
                                             and root_journal(g) == vm.wps_root_journal)
            need(row["cancel_disk_unchanged"] and data.get("wps_cancel_unchanged")
                 and data.get("wps_dialog_dismissed") and not data.get("wps_explicit_remove"))
        else:
            need(receipt != vm.cancel_proof and read_proof(g, "reopen")[1] == vm.cancel_proof
                 and file_identity(g, guard.CANCEL) == (0, 0, 0o644, guard.digest(vm.cancel_proof)))
            row["cold_files_unchanged"] = current == vm.cold_state
            need(row["cold_files_unchanged"])
    need(row["preexisting_user_files_retained"] and not row["vendor_activity_observed"]
         and not any(row["sensitive_changes"].values()))


def removed(g, row, log):
    target = row["disk_evidence"]["dpkg_target"]
    need(target["state"] == "absent" or target == dict(state="config-files", healthy=True,
                                                       version_matches=True, amd64=True))
    need(not row["installed_on_disk"] and not row["disk_evidence"]["desktop"]["present"]
         and not row["disk_evidence"]["program"]["present"])
    need(all(not exists(g, p) for p in ("/usr/bin/wps", "/usr/bin/et", "/usr/bin/wpp", "/usr/bin/wpspdf",
                                       "/usr/share/applications/wps-office-prometheus.desktop")))
    need(log is not None and len(re.findall(rb" remove wps-office:amd64 " + re.escape(guard.VERSION.encode())
                                             + rb" <none>$", log, re.M)) == 1
         and not re.search(rb" purge wps-office(?::amd64)? ", log))
    row["remove_not_purge"] = True


def finish(report):
    need(not report["passed"] and report["release_hold"] and not report["launch_attempted"]
         and report["installation_verified"] and report["cancel_disk_verified"])
    for phase in ("old", "reopen", "remove"):
        row = report[phase]
        need(row["protected_readback"] and row["events"] == order(phase)
             and row["guest"]["outcome"] == "done" and not row.get("window_verified"))
    final = report["remove"]
    need(final["verified"] and final["root_journal_confirmed"] and final["remove_not_purge"]
         and final["guest"]["wps_version_request"] and final["guest"]["wps_explicit_remove"]
         and final["guest"]["wps_remove_ui"] and final["cold_files_unchanged"])
    report.update(protected_remove_verified=True, protected_remove_preflight_verified=True)
