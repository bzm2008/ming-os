"""Offline host evidence for the explicitly pinned protected-removal VM only."""
import hashlib
import json
from pathlib import Path
import re
import stat

import wps_protection as guard
from wps_protection import need
from initial_owner import bind_fixture


UNIT_DIR = Path("/etc/systemd/system")
BOOT_MARKER = "/home/mingtester/.config/ming-os/oobe-account-done"
LOG = "/var/log/ming-store-transactions.jsonl"
INSTALL_LOG = "/var/log/ming-package-installer.log"
STAMP = rb"^(?:\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] )?wps guarded install "
VERIFY_LINE = re.compile(STAMP + rb"verified$", re.M)
STOP_PHASES = ("namespace", "input", "prior-state", "install", "directory", "audit", "unknown")
STOP_LINE = re.compile(STAMP + rb"stopped phase=(" + "|".join(STOP_PHASES).encode() + rb")$", re.M)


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
    # Check each component without following a parent alias before touching
    # a deeper path. Never walk a tree returned by the guest.
    for relative in guard.SAMPLES:
        for parent in reversed((home / relative).parents):
            if home in parent.parents:
                folder = str(parent)
                need(not g.is_symlink(folder))
                if g.exists(folder):
                    info = g.lstatns(folder)
                    need(stat.S_ISDIR(info["st_mode"]) and info["st_uid"] == owner["st_uid"]
                         and not info["st_mode"] & 0o002)
                else:
                    need(create)
                    break
    nodes = []
    for other in (".config/kingsoft", ".local/share/kingsoft"):
        need(not exists(g, home / other))
    if create:
        need(all(not exists(g, home / name) for name in guard.SAMPLE_ROOTS))
    else:
        for relative, expected in sorted(guard.expected_children().items()):
            folder = home / relative
            info = g.lstatns(str(folder))
            need(stat.S_ISDIR(info["st_mode"]) and info["st_uid"] == owner["st_uid"]
                 and info["st_gid"] == owner["st_gid"] and stat.S_IMODE(info["st_mode"]) == 0o700
                 and g.realpath(str(folder)) == str(folder) and set(g.ls(str(folder))) == expected)
            nodes.append(info["st_ino"])
    for index, relative in enumerate(guard.SAMPLES):
        target = home / relative
        if create:
            need(not exists(g, target))
        else:
            need(file_identity(g, target) == (owner["st_uid"], owner["st_gid"], 0o600,
                                             guard.digest(guard.sample_bytes(home, index))))
            nodes.append(g.lstatns(str(target))["st_ino"])
    return nodes


def inventory(g):
    # No recursive discovery: only known ordinary files in a clean guest.
    # Unexpected data is grounds to stop, never input for a new read.
    state = {BOOT_MARKER: file_identity(g, BOOT_MARKER)}
    for home in (guard.USER_HOME, guard.ROOT_HOME):
        for item in (".profile", ".bashrc"):
            path = home / item
            if exists(g, path):
                state[str(path)] = file_identity(g, path)
        for item in ("Documents", "文档"):
            folder = home / item
            if exists(g, folder):
                info = g.lstatns(str(folder))
                need(stat.S_ISDIR(info["st_mode"]) and g.realpath(str(folder)) == str(folder))
                need(set(g.ls(str(folder))) <= ({"MingQA"} if item == "Documents" else set()))
                state[str(folder)] = tuple(info[k] for k in ("st_uid", "st_gid", "st_mode", "st_ino"))
    return state


def private_directory(g):
    # No lookup, checksum, symlink resolution or enumeration inside this tree.
    def fields(path):
        info = g.lstatns(str(path))
        return tuple(info[k] for k in ("st_uid", "st_gid", "st_mode", "st_ino"))
    return guard.private_directory(fields)


def installer_prefix(g):
    if not exists(g, INSTALL_LOG):
        return 0, guard.digest(b"")
    metadata = file_identity(g, INSTALL_LOG)
    need(metadata[0] == 0 and not metadata[2] & 0o022)
    return g.filesize(INSTALL_LOG), metadata[3]


def install_append(g, prefix):
    size, expected = prefix
    length, actual = installer_prefix(g)
    need(0 < length - size <= 1024*1024)
    raw = g.read_file(INSTALL_LOG)
    need(len(raw) == length and guard.digest(raw) == actual and guard.digest(raw[:size]) == expected
         and (not size or raw[:size].endswith(b"\n")) and raw.endswith(b"\n"))
    return raw[size:]


def guarded_install(g, prefix):
    tail = install_append(g, prefix)
    return len(VERIFY_LINE.findall(tail)) == 1 and b"wps guarded install stopped" not in tail


def stopped(g, prefix):
    try:
        tail = install_append(g, prefix)
        phases = STOP_LINE.findall(tail)
        if len(phases) == 1 and not VERIFY_LINE.search(tail):
            return next(key for key in STOP_PHASES if key.encode() == phases[0])
    except (OSError, RuntimeError, KeyError, ValueError):
        pass
    return None


def verify_samples(g):
    baseline = guard.sample_identity(sentinel_state(g, guard.USER_HOME),
                                     sentinel_state(g, guard.ROOT_HOME))
    need(file_identity(g, guard.SAMPLE_BASELINE) == (0, 0, 0o644, guard.digest(baseline)))
    return baseline


def check_installed_marker(g, identity):
    # Only a fixed, privately generated QA marker, never anything from the
    # vendor directory. It contains two numbers, no vendor data or hash.
    path = str(guard.INSTALLED)
    st = g.lstatns(path)
    expected = json.dumps(identity).encode()
    need(stat.S_ISREG(st["st_mode"]) and st["st_uid"] == st["st_gid"] == 0
         and stat.S_IMODE(st["st_mode"]) == 0o644 and st["st_nlink"] == 1
         and st["st_size"] == len(expected) and g.realpath(path) == path and g.read_file(path) == expected)


def boundary(vm, g, phase, row):
    need(phase in ("old", "reopen", "remove"))
    row["preinstall_samples_verified"] = False
    samples = verify_samples(g)
    row.update(preinstall_samples_verified=True, user_samples_retained=True, root_samples_retained=True)
    # verify_samples above has already read and matched each file to these
    # generated bytes. Do not make a second read of the user's fixture tree.
    docx_index = guard.SAMPLES.index(guard.DOCX_SAMPLE)
    row["synthetic_docx_sha256"] = {label: guard.digest(guard.sample_bytes(home, docx_index))
                                    for label, home in (("user", guard.USER_HOME), ("root", guard.ROOT_HOME))}
    row["private_directory_safe"] = False
    identity = private_directory(g)
    row["private_directory_safe"] = True
    need(file_identity(g, guard.DEPLOY) == (0, 0, 0o644, guard.digest(guard.PIN["build"].encode())))
    if phase == "old":
        # Describe only the ownership class and mode. Never send names, IDs,
        # content or a hash of guest logs to the CI artifact, even on failure.
        uid, gid, mode, _ = file_identity(g, INSTALL_LOG)
        row["install_journal_permissions"] = dict(root_owner=uid == 0, root_group=gid == 0,
                                                   mode=oct(mode), new=vm.installer_prefix[0] == 0)
        need(uid == 0 and mode == 0o600 and guarded_install(g, vm.installer_prefix))
        vm.private_meta = identity
        vm.samples_before = samples
        # Cancellation is compared to the completed installation, not the
        # original uninstalled guest. No log content is put into the report.
        vm.wps_root_journal = root_journal(g)
        vm.installer_log = file_identity(g, INSTALL_LOG)
    else:
        need(identity == vm.private_meta and samples == vm.samples_before
             and file_identity(g, INSTALL_LOG) == vm.installer_log)
        check_installed_marker(g, identity)
        row["private_directory_preserved"] = True
        row["guarded_install_log_preserved"] = True
    row.update(guarded_install_verified=True, second_ordinary_user_tested=False)


def scripts(g):
    for name, expected in guard.SCRIPTS.items():
        path = "/var/lib/dpkg/info/wps-office." + name
        need(file_identity(g, path) == (0, 0, 0o755, expected))
    return True


def unchanged(previous, current):
    return all(current.get(k) == v for k, v in previous.items())


def root_journal(g):
    return file_identity(g, LOG) if exists(g, LOG) else None


def protection_script(vm):
    return bind_fixture(vm, Path(__file__).with_name("wps_protection.py").read_bytes())


def prepare(g, vm, build):
    guard.identity(build, vm.plan)
    product(g, vm)
    need(not g.get_network() and vm.proc.poll() == 0
         and json.loads(g.read_file(str(guard.ROOT / "plan.json"))) == vm.plan)
    script = protection_script(vm)
    install_fixture(g, guard.SCRIPT, script)
    need(not any(exists(g, p) for p in (guard.DEPLOY, guard.SAMPLE_BASELINE, guard.INSTALLED,
                                       guard.ARM, guard.CANCEL, guard.proof_path("reopen"),
                                       guard.proof_path("remove"))))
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
    vm.preexisting = inventory(g)
    vm.installer_prefix = installer_prefix(g)
    install_fixture(g, guard.ARM, home_id.encode())
    for name in (guard.SEED, guard.SERVICE):
        path = UNIT_DIR / name
        install_fixture(g, path, bind_fixture(vm, guard.unit(name == guard.SEED)))
        link = UNIT_DIR / "multi-user.target.wants" / name
        need(not exists(g, link) and g.realpath(str(link.parent)) == str(link.parent))
        g.ln_s("../" + name, str(link))
        need(g.is_symlink(str(link)) and g.readlink(str(link)) == "../" + name)


def offline_arm(g, vm, phase, build):
    # Never remount /home or create new samples after installation.
    guard.identity(build, vm.plan)
    product(g, vm)
    row = vm.report[phase]
    need(vm.proc.poll() == 0 and not g.get_network() and row["events"] == order(phase)
         and row["protected_readback"] and not exists(g, guard.proof_path("remove")))
    need(verify_samples(g) == vm.samples_before and private_directory(g) == vm.private_meta
         and file_identity(g, INSTALL_LOG) == vm.installer_log and root_journal(g) == vm.wps_root_journal
         and row["guarded_install_verified"] and row["preinstall_samples_verified"])
    if phase == "old":
        need(row.get("install_verified") and row.get("submitted") and not exists(g, guard.CANCEL))
        install_fixture(g, guard.INSTALLED, json.dumps(vm.private_meta).encode())
    else:
        check_installed_marker(g, vm.private_meta)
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
    need(file_identity(g, guard.SCRIPT)[3] == guard.digest(protection_script(vm)))
    row["sensitive_changes"] = {k: value != vm.before_sensitive[k] for k, value in sensitive.items()}
    row["vendor_activity_observed"] = any(data.get(k) for k in
        ("deployment_service", "deployment_process", "unplanned_process", "process_started_early"))
    if phase == "old" and (row.get("submitted") is not True or data.get("authenticated") is not True
                            or data.get("package_readback") is not True or "transaction" not in row["events"]):
        # A cancelled, unverified or failed install has no trusted post-install
        # state. Do not even query the private directory in that case.
        row["guarded_install_verified"] = False
        if row.get("submitted") is True and row.get("events", [])[:3] == ["session", "review", "authorization"]:
            reason = stopped(g, vm.installer_prefix)
            if reason:
                row["guarded_install_stop_phase"] = reason
        try:
            verify_samples(g)
            row["preinstall_samples_verified"] = True
        except (RuntimeError, OSError, ValueError, KeyError):
            row["preinstall_samples_verified"] = False
        return
    need(not exists(g, guard.EMPTY_HOME))
    row["no_home_created"] = True
    boundary(vm, g, phase, row)
    current = inventory(g)
    row["preexisting_user_files_retained"] = unchanged(vm.preexisting, current)
    if phase == "old":
        vm.installed_state = current
        vm.install_snapshot = package_files
        row["reviewed_removal_scripts_intact"] = scripts(g)
    else:
        state, receipt = read_proof(g, phase)
        row["protected_check"] = state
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
    permissions = report["old"].get("install_journal_permissions", {})
    need(permissions.get("root_owner") is True and permissions.get("mode") == "0o600")
    for phase in ("old", "reopen", "remove"):
        row = report[phase]
        need(row["protected_readback"] and row.get("no_home_created") is True and row["events"] == order(phase)
             and all(row.get(key) is True for key in ("preinstall_samples_verified", "private_directory_safe",
                     "user_samples_retained", "root_samples_retained", "guarded_install_verified"))
             and (phase == "old" or row.get("private_directory_preserved") is True
                  and row.get("guarded_install_log_preserved") is True)
             and row["guest"]["outcome"] == "done" and not row.get("window_verified"))
    final = report["remove"]
    need(final["verified"] and final["root_journal_confirmed"] and final["remove_not_purge"]
         and final["guest"]["wps_version_request"] and final["guest"]["wps_explicit_remove"]
         and final["guest"]["wps_remove_ui"] and final["cold_files_unchanged"])
    report.update(protected_remove_verified=True, protected_remove_preflight_verified=True)
