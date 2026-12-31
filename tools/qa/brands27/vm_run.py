"""One pinned DEB per fresh, networkless KVM. No production endpoints or guest text export."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT / "tools/vm27")]
import domestic_probe as lab
import vm_guest
import install_diagnosis as wps_diag
import vm_evidence as evidence
import vm_scope as scope
import ecology_tray_exit as tray
import wps_cycle as cycle
from initial_owner import bind_fixture, fixture_paths
from update_fixture import appliance, require

guest = lab.guest
DPKG = "/var/lib/dpkg/status"
DEPS = lab.DEPS
RETRY_MIB = 6656
save = lab.save
ordinary_order = lab.order


def order(phase):
    if phase == "reopen":
        return ["session", "launched", "done"]
    return ordinary_order(phase)


def deployment_order(phase):
    require(phase in ("old", "reopen"), "deployment phase")
    if phase == "old":
        return ["session", "review", "authorization", "transaction", "done"]
    # The second boot is a read-only UI review, never a second challenge.
    return ["session", "done"]


def deployment_report():
    return dict(wps_install_remove_only=True, deployment_cycle_verified=False,
                deployment_preflight_verified=False, launch_attempted=False,
                launch_sandbox_failure_known=True, launch_failure_run=52669919853,
                passed=False, release_hold=True, renderer_verified=False,
                reopened_after_cold_boot=False, normal_exit_verified=False,
                uninstall_verified=False, application_data_semantics_verified=False,
                scope="offline WPS install and cold removal preflight only")


def relative_children(root, children):
    # No guest-provided path can change the fixed monitored root. Accept
    # only clean relative entries, optionally carrying a single tree slash.
    found = set()
    for item in children:
        require(isinstance(item, str), "inventory entry")
        rel = item[1:] if item.startswith("/") else item
        require(rel not in found and len(rel) < 4096 and chr(0) not in rel
                and all(p not in ("", ".", "..") for p in rel.split("/")), "inventory entry")
        found.add(rel)
        yield root + "/" + rel


def deployment_files(g):
    """Private comparison of bounded synthetic user data, not an exported inventory."""
    home = str(guest.HOME)
    existing, settings = {}, {}
    for record, paths in (
            (existing, ("Documents", "文档", ".config/ming-os/oobe-account-done", ".profile", ".bashrc")),
            (settings, (".config/Kingsoft", ".config/kingsoft", ".config/wps", ".local/share/Kingsoft",
                        ".local/share/kingsoft", ".local/share/wps", ".kingsoft", ".wps"))):
        for name in paths:
            root = home + "/" + name
            if not g.exists(root) and not g.is_symlink(root):
                continue
            require(not g.is_symlink(root), "monitored root alias")
            require(g.realpath(root) == root, "monitored root path")
            entries = [root]
            if g.is_dir(root):
                entries.extend(relative_children(root, g.find(root)))
            require(len(record) + len(entries) <= 500, "fixture bound")
            for path in entries:
                info = g.lstatns(path)
                identity = tuple(info[k] for k in ("st_uid", "st_gid", "st_mode"))
                if g.is_symlink(path):
                    record[path] = identity + (g.readlink(path),)
                elif g.is_dir(path):
                    record[path] = identity
                else:
                    require(g.is_file(path), "monitored file type")
                    require(g.realpath(path) == path, "monitored file path")
                    require(0 <= info["st_size"] <= 8 * 1024**2, "monitored file size")
                    record[path] = identity + (g.checksum("sha256", path),)
    require(home + "/.config/ming-os/oobe-account-done" in existing, "missing provisioned user")
    return existing, settings


def deployment_readback(vm, g, phase, row):
    data = row["guest"]
    now = sensitive_inventory(g)
    row["sensitive_changes"] = {k: now[k] != v for k, v in vm.before_sensitive.items()}
    try:
        originals, configs = deployment_files(g)
    except (RuntimeError, ValueError, OSError, TypeError) as error:
        reasons = ("monitored root alias", "monitored root path", "fixture bound", "inventory entry",
                   "monitored file type", "monitored file path", "monitored file size", "missing provisioned user")
        row["inventory_refusal"] = str(error) if str(error) in reasons else "readback unavailable"
        save(vm, phase + "-inventory-refused")
        raise
    row["preexisting_user_files_retained"] = all(originals.get(k) == v for k, v in vm.original_user.items())
    row["configuration_sample_present"] = any(stat.S_ISREG(v[2]) for v in vm.original_config.values())
    row["configuration_inventory_unchanged"] = vm.original_config == configs
    row["observed_vendor_activity"] = any(data.get(k) for k in (
        "deployment_process", "deployment_service", "unplanned_process", "process_started_early"))
    row["reviewed_removal_scripts_intact"] = True
    for kind in ("prerm", "postrm"):
        path = "/var/lib/dpkg/info/wps-office." + kind
        if not (g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == 0
                and not g.statns(path)["st_mode"] & 0o7022 and g.filesize(path) < 512*1024
                and g.checksum("sha256", path) == scope.PINS["wps"]["maintainers"][kind]["sha256"]):
            row["reviewed_removal_scripts_intact"] = False
    # Compare files created by the vendor during installation separately
    # from the original user's state. Neither is a launch-created profile.
    if phase == "old":
        vm.install_config = configs
        vm.install_snapshot = changes(g)
    else:
        row["installation_files_unchanged"] = changes(g) == vm.install_snapshot
        row["install_created_configuration_retained"] = vm.install_config == configs
        row["configuration_sample_present"] = any(stat.S_ISREG(v[2]) for v in vm.install_config.values())
    save(vm, phase + "-deployment-readback")
    require(row["preexisting_user_files_retained"] and not row["observed_vendor_activity"]
            and not any(row["sensitive_changes"].values()), "deployment side effects")
    if phase == "old":
        require(all(configs.get(k) == v for k, v in vm.original_config.items()), "user settings changed")
    else:
        require(row["installation_files_unchanged"] and row["install_created_configuration_retained"]
                and not row.get("submitted"), "cold inspection changed state")


def deployment_result(report):
    old, cold = report["old"], report["reopen"]
    data = cold["guest"]
    require(old.get("install_verified") and report["installation_verified"]
            and data.get("deployment_cold_state") and data.get("deployment_installed_tab")
            and data.get("deployment_no_mutation") and data.get("deployment_remove_submitted") is False
            and data.get("deployment_data_preserving") is False and not cold.get("submitted")
            and not report.get("passed"), "incomplete deployment review")
    reasons = ["pinned-postrm-cross-account-cleanup"]
    if not data.get("deployment_card"):
        reasons.append("installed-card-not-found")
    elif not data.get("deployment_detail"):
        reasons.append("installed-provider-unverified")
    elif not data.get("deployment_remove_button"):
        reasons.append("remove-button-unavailable")
    if not data.get("deployment_exact_version"):
        reasons.append("installed-version-not-shown")
    if not data.get("deployment_version_bound"):
        reasons.append("unbound-catalog-version")
    if not data.get("deployment_apt_remove"):
        reasons.append("remove-plan-not-exclusive")
    verified = all(data.get(k) is True for k in ("deployment_apt_remove", "deployment_card",
                                                  "deployment_detail", "deployment_remove_button",
                                                  "deployment_exact_version"))
    report.update(deployment_preflight_completed=True, deployment_preflight_verified=verified,
                  cold_installation_verified=True,
                  remove=dict(verified=False, submitted=False, reasons=reasons))


def available_mib():
    available = int(re.search(r"^MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M)[1]) // 1024
    limit = Path("/sys/fs/cgroup/memory.max")
    if limit.is_file() and limit.read_text().strip() != "max":
        current = int(limit.with_name("memory.current").read_text())
        available = min(available, (int(limit.read_text()) - current) // 1024**2)
    return max(0, available)


def can_retry(plan, row):
    data = row.get("guest", {})
    return (plan["legacy"] and plan["app"] in ("wps", "workbuddy") and row["memory_mib"] == 4096
            and row.get("events") == ["session", "review"] and not row.get("submitted")
            and row.get("failure") == data.get("outcome") == "runtime-full" and data.get("observed_runtime_error")
            and data.get("runtime_free_mib", 100000) * 1024**2 < plan["old"]["size"] + 8 * 1024**2
            and data.get("audit_clean") and data.get("marker_retained") and row.get("expected_installed_set")
            and row.get("unchanged_package_files") and row.get("policy_unchanged")
            and row.get("installed_on_disk") is False)


def window_evidence(data):
    return (data.get("outcome") == "done" and all(data.get(k) is True for k in (
        "offline", "media_readonly", "input_verified", "marker_retained", "audit_clean", "owner_executable",
        "staging_clean", "entry_verified", "window_stable")) and data.get("sandbox_disabled") is False
        and data.get("unplanned_process") is False and 180 <= data.get("width", 0) <= 4096
        and 100 <= data.get("height", 0) <= 4096 and data.get("process_count", 0) > 0)


def renderer_evidence(data):
    return (data.get("sandbox_observed") is True and data.get("renderer_restricted") is True
            and data.get("descendants_without_exe") == data.get("descendants_unreadable") == 0
            and data.get("descendant_unsafe") is False
            and data.get("renderer_unreadable") == 0 and data.get("renderer_count") == data.get("filtered")
            == data.get("no_new_privs") and data.get("webkit_count") == data.get("webkit_filtered")
            == data.get("webkit_nnp") and data.get("renderer_count", 0) + data.get("webkit_count", 0) > 0)


def changes(g):
    return {path: g.checksum("sha256", path) if g.is_file(path) else None for path in
            (DPKG, "/var/log/dpkg.log", "/var/lib/apt/extended_states",
             "/var/log/ming-package-installer.log", str(guest.JOURNAL))}


def sensitive_inventory(g):
    # Never export account records, file names or hashes. These comparisons
    # apply only to the one freshly installed synthetic guest.
    groups = {
        "accounts": ("/etc/passwd", "/etc/group", "/etc/shadow", "/etc/gshadow"),
        "sources": ("/etc/apt/sources.list", "/etc/apt/sources.list.d", "/etc/apt/apt.conf.d",
                    "/etc/apt/preferences.d", "/etc/apt/apt.conf"),
        "keyrings": ("/usr/share/keyrings", "/etc/apt/keyrings", "/etc/apt/trusted.gpg.d", "/etc/apt/trusted.gpg"),
        "policy": ("/etc/sudoers", "/etc/sudoers.d", "/etc/polkit-1", "/usr/share/polkit-1", "/etc/pam.d"),
        "startup": ("/etc/xdg/autostart", "/etc/cron.d", "/usr/lib/systemd/system", "/usr/lib/systemd/user",
                    "/etc/systemd/system", "/etc/systemd/user", str(guest.HOME / ".config/autostart"),
                    str(guest.HOME / ".config/systemd/user"))}
    result = {}
    for label, roots in groups.items():
        snapshot = {}
        for root in roots:
            paths = [root]
            if g.is_dir(root) and not g.is_symlink(root) and g.realpath(root) == root:
                paths.extend(root + "/" + subpath for subpath in g.find(root))
            require(len(paths) < 6000, "inventory limit")
            for path in paths:
                if not g.exists(path) and not g.is_symlink(path):
                    continue
                info = g.lstatns(path)
                state = [info[k] for k in ("st_uid","st_gid","st_mode")]
                if g.is_symlink(path):
                    state.append(g.readlink(path))
                elif g.is_file(path):
                    require(0 <= info["st_size"] <= 32*1024**2, "inventory size")
                    state.append(g.checksum("sha256", path))
                snapshot[path] = state
        result[label] = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).digest()
    return result


def protected(vm, g):
    files = lab.host_files(vm, g)
    for item in ("/etc/apt/sources.list.d/ming-debian.list", "/etc/apt/ming27/auto-main.list",
                 "/etc/apt/ming27/auto-security.list", DEPS["KEYRING"]):
        files[item] = g.checksum("sha256", item)
    for directory in ("/etc/apt/sources.list.d", "/etc/apt/trusted.gpg.d", "/etc/sudoers.d", "/etc/polkit-1/rules.d"):
        if g.is_dir(directory):
            for name in g.ls(directory):
                path = directory + "/" + name
                if g.is_file(path):
                    files[path] = g.checksum("sha256", path)
    if not vm.plan["legacy"]:
        offline = "/usr/local/lib/ming-os/apt-file-methods"
        require(g.realpath(offline) == offline and set(g.ls(offline)) == {"file", "copy"}
                and g.statns(offline)["st_uid"] == 0 and not g.statns(offline)["st_mode"] & 0o022,
                "unexpected transport")
        for name in ("file", "copy"):
            method = "/usr/lib/apt/methods/" + name
            link = offline + "/" + name
            require(g.is_symlink(link) and g.readlink(link) == method and g.is_file(method)
                    and g.statns(method)["st_uid"] == 0 and g.statns(method)["st_mode"] & 0o111,
                    "invalid offline method")
            files[method] = g.checksum("sha256", method)
        for name in ("ming_apt_plan.py", "ming_install_review.py", "ming_market27.py", "ming_wps_handoff.py"):
            path = "/usr/local/lib/ming-os/" + name
            require(g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == 0
                    and g.read_file(path) == (vm.source / "assets" / name).read_bytes(), "preview identity")
    if vm.plan.get(tray.FIELD) is True:
        for path, origin in tray.SHELL.items():
            source = vm.source / origin
            require(source.is_file() and not source.is_symlink() and g.is_file(path) and g.realpath(path) == path
                    and g.statns(path)["st_uid"] == 0 and not g.statns(path)["st_mode"] & 0o022
                    and g.read_file(path) == source.read_bytes(), "exact release shell sources")
            files[path] = g.checksum("sha256", path)
    return files


def prepare(vm):
    vm_guest.configure()
    DEPS["TARGETS"].update(scope.TARGETS)
    with patch.object(guest, "PROBE", vm_guest.ENTRY_SCRIPT):
        lab.prepare(vm)
    with appliance(vm, False) as (g, _):
        path = str(vm_guest.ENTRY_SCRIPT)
        require(not g.exists(path) and not g.is_symlink(path) and g.realpath(str(guest.ROOT)) == str(guest.ROOT), "fixture")
        body = bind_fixture(vm, (HERE / "vm_guest.py").read_bytes())
        g.write(path, body)
        g.chmod(0o644, path)
        require(g.read_file(path) == body and g.statns(path)["st_uid"] == 0, "fixture readback")
        picker = str(guest.ROOT / "picker.py")
        require(not g.exists(picker) and not g.is_symlink(picker), "picker target")
        source = bind_fixture(vm, (HERE.parent / "wps27/picker.py").read_bytes())
        g.write(picker, source)
        g.chmod(0o644, picker)
        require(g.read_file(picker) == source and g.statns(picker)["st_uid"] == 0, "picker readback")
        if vm.plan.get(tray.FIELD) is True:
            for name in tray.TOOLS:
                target = str(guest.ROOT / name)
                require(not g.exists(target) and not g.is_symlink(target), "tray proof fixture already present")
                payload = (HERE / name).read_bytes()
                g.write(target, payload)
                g.chmod(0o644, target)
                require(g.read_file(target) == payload and g.statns(target)["st_uid"] == 0, "tray proof fixture")
        if vm.plan.get(cycle.guard.MODE):
            require(json.loads(g.read_file(str(guest.ROOT / "plan.json"))) == vm.plan, "protected plan")
            cycle.prepare(g, vm, json.loads((vm.out / "build.json").read_bytes()))
            vm.before_sensitive = sensitive_inventory(g)
        if vm.plan.get(scope.WPS_MODE):
            require(json.loads(g.read_file(str(guest.ROOT / "plan.json"))) == vm.plan, "deployment plan")
            marker = str(vm_guest.DEPLOY_MARK)
            require(not g.exists(marker) and not g.is_symlink(marker), "deployment marker")
            g.write(marker, scope.WPS_BUILD.encode())
            g.chmod(0o644, marker)
            require(g.read_file(marker) == scope.WPS_BUILD.encode()
                    and g.statns(marker)["st_uid"] == 0, "deployment marker")
            vm.before_sensitive = sensitive_inventory(g)
            vm.original_user, vm.original_config = deployment_files(g)
        if vm.plan["app"] == "feishu":
            vm.before_sensitive = sensitive_inventory(g)
            for path in (vm.plan["executable"], "/etc/alternatives/bytedance-feishu-stable",
                         "/opt/bytedance/feishu", "/var/log/bytedance-feishu-installer"):
                require(not g.exists(path) and not g.is_symlink(path), "existing alias")
        vm.protected = protected(vm, g)
        vm.snapshot = changes(g)
        vm.logs = evidence.snapshot(g)
        if vm.plan["app"] == "wps" and not vm.plan["legacy"]:
            vm.wps_before = wps_diag.snapshot(g)
        vm.baseline = DEPS["inventory"](g.read_file(DPKG))
        apps = json.loads(g.read_file(guest.CATALOG))["applications"]
        vm.report["store_removal_supported"] = sum(guest.reviewed_removal_entry(app, vm.plan) for app in apps) == 1
        vm.report["baseline_sha256"] = DEPS["fingerprint"](vm.baseline)


def installed_sets(baseline, plan):
    dependencies = dict(baseline)
    dependencies.update({r["package"]: [r["version"], r["architecture"]] for r in plan.get("dependencies", [])})
    return dependencies, {**dependencies, plan["package"]: [plan["old"]["version"], "amd64"]}


def installation_delta(row, baseline, plan, phase, current):
    # A successful Store journal may be followed by a failed desktop readback.
    # Compare both states. A matching set never substitutes for a transaction.
    dependencies, target = installed_sets(baseline, plan)
    authorized = row.get("submitted") is True and "authorization" in row["events"]
    result = row["guest"]
    marked = "transaction" in row["events"]
    journal = authorized and result.get("store_journal") is True and result.get("authenticated") is True
    committed = marked or journal
    expected = (dependencies if committed else target) if phase == "remove" else (
        target if committed or phase == "reopen" else baseline)
    row.update(authorization_seen=authorized, transaction_marked=marked, success_journal=journal,
               planned_install_set_exact=current == target, unchanged_installed_set=current == baseline,
               expected_installed_set=current == expected, unexpected_packages=len(current.keys()-target.keys()),
               missing_planned_packages=len(target.keys()-current.keys()),
               changed_versions=sum(current[k] != target[k] for k in current.keys() & target.keys()))
    return current == expected and (not marked or authorized)


def inspect(vm, phase, complete):
    row, plan = vm.report[phase], vm.plan
    with appliance(vm, True) as (g, _):
        path = str(guest.result(phase))
        require(g.is_file(path) and g.realpath(path) == path and 2 < g.filesize(path) < 8192
                and g.statns(path)["st_uid"] == g.statns(str(guest.HOME))["st_uid"], "guest evidence")
        row["guest"] = data = lab.checked(json.loads(g.read_file(path)))
        protected_remove = plan.get(cycle.guard.MODE) is True
        if protected_remove:
            try:
                cycle.readback(vm, g, phase, row, sensitive_inventory(g), changes(g))
            finally:
                save(vm, phase + "-protection-evidence")
        if plan.get(scope.WPS_MODE):
            deployment_readback(vm, g, phase, row)
        if plan["app"] == "feishu":
            now = sensitive_inventory(g)
            row["sensitive_changes"] = {k: now[k] != v for k,v in vm.before_sensitive.items()}
            row["deployment"] = evidence.deployment(g, plan["old"]["payload"]["deployment_plugin"])
            if any(row["sensitive_changes"].values()) or row["deployment"]["release_hold"]:
                vm.report["release_hold"] = True
            save(vm, phase + "-deployment-observed")
        row["policy_unchanged"] = protected(vm, g) == vm.protected
        row["unchanged_package_files"] = changes(g) == vm.snapshot
        raw = g.read_file(DPKG)
        row["disk_evidence"] = evidence.diagnose(g, vm.logs, plan, raw)
        if phase == "old" and plan["app"] == "wps" and not plan["legacy"]:
            row["wps_diagnosis"] = wps_diag.diagnose(g, vm.wps_before, plan, row, raw)
        current = DEPS["inventory"](raw)
        row["installed_on_disk"] = current.get(plan["package"]) == [plan["old"]["version"], "amd64"]
        row["installed_set_sha256"] = DEPS["fingerprint"](current)
        row["uu_setuid_helper"] = bool(g.is_file("/opt/uuyc/libexec/fusermount3")
                                      and g.statns("/opt/uuyc/libexec/fusermount3")["st_mode"] & 0o4000)
        row["added_packages"] = len(set(current) - set(vm.baseline))
        row["modified_packages"] = sum(v != current.get(k) for k, v in vm.baseline.items())
        if vm.cache:
            lab.verify_indexes(g, vm.report["dependency_cache"])
        verified = installation_delta(row, vm.baseline, plan, phase, current)
        save(vm, phase + "-disk-evidence")
        require(row["policy_unchanged"] and verified and not any(row.get("sensitive_changes", {}).values()), "system changed")
        if plan["app"] == "feishu" and phase != "remove" and row["installed_on_disk"]:
            deployment = row["deployment"]
            require(deployment["shipped"] == deployment["present"]
                    and (not deployment["present"] or deployment["file_verified"]), "unexpected deployment plugin")
        if protected_remove and complete:
            require(row["events"] == cycle.order(phase) and data.get("deployment_checked")
                    and data.get("deployment_entry_only") and data.get("deployment_only")
                    and not data.get("window_stable"), "protected scope")
            if phase != "old":
                require(all(data.get(k) is True for k in (
                    "wps_default_cancel", "wps_source_checked", "wps_version_checked",
                    "deployment_card", "deployment_detail", "deployment_installed_tab",
                    "deployment_exact_version", "deployment_remove_button", "deployment_apt_remove")),
                    "missing user review")
            if phase == "remove":
                cycle.removed(g, row, evidence.appended(g, vm.logs, "dpkg"))
        if (plan.get(scope.WPS_MODE) or protected_remove and phase != "remove") and complete:
            disk = row["disk_evidence"]
            require(row["events"] == deployment_order(phase) and row["installed_on_disk"]
                    and row["reviewed_removal_scripts_intact"] and data.get("deployment_checked")
                    and data.get("deployment_entry_only") and data.get("deployment_only")
                    and data.get("entry_verified") and data.get("staging_clean")
                    and not data.get("window_stable") and (phase != "old" or data.get("deployment_warning"))
                    and disk["dpkg_target"] == dict(state="installed", healthy=True, version_matches=True, amd64=True)
                    and all(disk[key][flag] for key in ("program", "desktop") for flag in
                            ("present", "canonical", "owned_by_root", "mode_safe", "digest_matches")),
                    "deployment package readback")
        if not plan["legacy"] and complete:
            require(row["disk_evidence"]["root_staging_left"] == 0, "root staging residue")
            if plan["app"] == "wps" and phase == "old":
                require(all(data.get("picker_" + step) is True for step in vm_guest.picker.STEPS)
                        and data.get("picker_package_unchanged") is True
                        and (data.get("picker_private_copy"),data.get("picker_media_direct"))
                        in ((True,False),(False,True)), "WPS selection and cancellation")
        if row["success_journal"] and not row["transaction_marked"]:
            row["readback_incomplete"] = True
        require(data["outcome"] == ("done" if complete else row.get("failure")), "mismatched outcome")
        if not complete and "transaction" not in row["events"]:
            return
        require(row["qmp_readonly"] and data["input_verified"] and data["offline"]
                and data["media_readonly"] and data["audit_clean"] and data["marker_retained"], "offline fixture")
        if phase != "reopen":
            require(row["submitted"] and data["authenticated"] and data["store_journal"]
                    and data["package_readback"] and "transaction" in row["events"], "transaction")
        if phase == "remove":
            if protected_remove:
                require(complete and data.get("wps_remove_ui") and data.get("wps_version_request"),
                        "protected UI readback")
                row["protected_readback"] = True
            return
        desktop = "/usr/share/applications/" + plan["desktop"]
        require(g.is_file(desktop) and g.realpath(desktop) == desktop and g.statns(desktop)["st_uid"] == 0
                and g.checksum("sha256", desktop) == scope.PINS[plan["app"]]["desktop_sha256"], "launcher changed")
        marker = str(guest.MARKER)
        require(g.is_file(marker) and g.realpath(marker) == marker and g.filesize(marker) == len(guest.CONTENT)
                and g.read_file(marker) == guest.CONTENT and g.statns(marker)["st_mode"] & 0o777 == 0o600
                and g.statns(marker)["st_uid"] == g.statns(str(guest.HOME))["st_uid"], "user file changed")
        if phase != "reopen":
            log = "/var/log/dpkg.log"
            require(g.is_file(log) and g.realpath(log) == log and g.statns(log)["st_uid"] == 0
                    and g.filesize(log) < 16*1024**2, "dpkg log")
            suffix = (" install " + plan["package"] + ":amd64 <none> " + plan["old"]["version"]).encode()
            require(sum(line.endswith(suffix) for line in g.read_file(log).splitlines()) == 1, "install action")
            count = len(plan.get("dependencies", []))
            require(data["request_digest"] and data["uid_verified"] and data["state_matches"]
                    and not data["process_started_early"] and data["staging_clean"]
                    and (plan["legacy"] or data["approval_exact"] and data["preview_matches"] and data["ui_plan_matches"]
                         and (plan["old"]["size"] <= 96 * 1024**2 or data["cached_stage"]))
                    and data["apt_actions"] == 2 * (1 + count) and data["apt_only_target"] is (not count)
                    and (not count or data["cache_verified"] and data["dependency_plan_exact"]
                         and data["cache_count"] == count), "authorized package set")
            row["install_verified"] = True
            vm.report.update(installation_verified=True, installed_at_mib=vm.memory)
        if plan["app"] == "feishu" and complete:
            require(data["alias_verified"], "publisher alias mismatch")
        if protected_remove and complete:
            row["protected_readback"] = True
        row["window_verified"] = bool(complete and window_evidence(data))
        row["renderer_verified"] = renderer_evidence(data)
        row["normal_exit_verified"] = (row["window_verified"] and data.get("window_closed") is True
                                       and data.get("exited_after_close") is True and data.get("close_remaining") == 0)
        if plan.get(tray.FIELD) is True:
            code = data.get("tray_quit_reason")
            if type(code) is int and 0 <= code < len(tray.FAILURES):
                row["tray_exit_observation"] = tray.FAILURES[code]
            row["tray_exit_verified"] = bool(row["window_verified"] and row["policy_unchanged"]
                                             and tray.verified(data))


def boot_status(path):
    if path.is_file() and not path.is_symlink() and path.stat().st_size < 2*1024**2:
        raw = path.read_bytes()
        for key in ("guard-rejected", "guard-verified"):
            if b"MING_BRAND_BOOT:" + key.encode() + b";" in raw:
                return key
    return "not-observed"


def no_session(vm, phase):
    # Read only fixed paths on a cleanly stopped, private VM. Never export
    # console text, journal contents, command lines, input or screen frames.
    row = vm.report[phase]
    with appliance(vm, True) as (g, _):
        row["startup"] = evidence = {
            "relay_enabled": g.is_symlink("/etc/systemd/system/multi-user.target.wants/" + lab.RELAY),
            "mount_present": g.is_file("/etc/systemd/system/" + lab.MOUNT),
            "autostart_present": g.is_file(guest.ENTRY),
            "document_present": g.is_file(str(guest.MARKER)),
            "package_files_unchanged": changes(g) == vm.snapshot,
        }
        for name, source in (("entry", HERE / "vm_guest.py"), ("helper", lab.HERE / "domestic_guest.py")):
            target = str(guest.ROOT / source.name)
            evidence[name + "_verified"] = (g.is_file(target) and g.realpath(target) == target
                and g.statns(target)["st_uid"] == 0 and g.checksum("sha256", target) == scope.digest(source))
        path = str(guest.result(phase))
        if (g.is_file(path) and g.realpath(path) == path and 2 < g.filesize(path) < 8192
                and g.statns(path)["st_uid"] == g.statns(str(guest.HOME))["st_uid"]):
            result = lab.checked(json.loads(g.read_file(path)))
            evidence.update({key: result[key] for key in ("outcome", "mount_active", "relay_active") if key in result})


def exercise(vm, secret):
    require(bool(vm.fresh_owner) == (vm.report["version"] == "27.0.1"), "installed account profile")
    with fixture_paths(vm, (guest, ("HOME", "MARKER", "JOURNAL")),
                        (vm_guest, ("CACHE",)), (cycle.guard, ("USER_HOME",)),
                        (cycle, ("BOOT_MARKER",)), (evidence, ("QA_HOME",))):
        with patch.dict(evidence.LOGS, journal=str(guest.JOURNAL)):
            exercise_bound(vm, secret)


def exercise_bound(vm, secret):
    import run
    import owner_probe
    owner_probe.bound(vm, "installed")
    save(vm, "clean-shutdown")
    run.normal_power(vm, "shutdown")
    save(vm, "prepare")
    prepare(vm)
    install = "old"
    deploy = vm.plan.get(scope.WPS_MODE) is True
    protected_remove = vm.plan.get(cycle.guard.MODE) is True
    phases = ("old", "reopen", "remove") if protected_remove else ("old", "reopen") if deploy else guest.PHASES
    for phase in phases:
        if phase == "retry":
            if not can_retry(vm.plan, vm.report["old"]):
                continue
            install = phase
            vm.memory = RETRY_MIB
        if (phase == "remove" and not protected_remove and not vm.report["store_removal_supported"]
                and not vm.report["reopen"].get("guest", {}).get("removal_entry_verified")):
            vm.report["remove"] = {"verified": False, "reason": "no-reviewed-catalog-action"}
            break
        vm.report[phase] = row = dict(events=[], memory_mib=vm.memory, available_mib=available_mib())
        if row["available_mib"] < vm.memory + 768:
            row["failure"] = "host-memory-reserve"
            save(vm, phase + "-skipped")
            return
        save(vm, phase + "-boot")
        lab.boot_offline(vm, phase)
        save(vm, phase + "-login")
        owner_probe.login(vm, secret)
        row["empty_greeter_verified"] = True
        row["relay_guard"] = boot_status(vm.work / (phase + ".serial"))
        save(vm, phase + "-awaiting-session")
        try:
            expected = cycle.order if protected_remove else deployment_order if deploy else order
            with patch.object(lab, "order", expected):
                complete = lab.observe(vm, phase, secret)
        except RuntimeError as exc:
            if row["events"] or row.get("submitted") or str(exc) != "timeout":
                raise
            row["relay_guard"] = boot_status(vm.work / (phase + ".serial"))
            row["failure"] = "session-timeout"
            save(vm, phase + "-session-timeout")
            complete = False
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145) == 0, "poweroff")
        vm.stream.close()
        vm.sock.close()
        if row.get("failure") == "session-timeout":
            no_session(vm, phase)
            save(vm, phase + "-session-timeout")
            return
        save(vm, phase + "-readback")
        inspect(vm, phase, complete)
        if protected_remove and complete and phase in ("old", "reopen"):
            if phase == "reopen":
                vm.report["cancel_disk_verified"] = row["cancel_disk_unchanged"]
            # The regular helper asserts clean shutdown, one standalone
            # disposable disk, no backing file and read-only /home.
            with appliance(vm, False) as (g, build):
                cycle.offline_arm(g, vm, phase, build)
        if phase == "remove" and complete:
            require(row["guest"]["removal_entry_verified"], "unverified removal")
            lab.inspect(vm, phase, complete)
            row["verified"] = bool(row["disk_readback"] and row["root_journal_confirmed"])
        save(vm, phase + "-checked")
        if not complete and not (phase == "old" and can_retry(vm.plan, row)):
            save(vm, phase + "-failed")
            return
    if protected_remove:
        cycle.finish(vm.report)
        save(vm, "protected-removal-verified")
        return
    if deploy:
        deployment_result(vm.report)
        save(vm, "deployment-removal-held" if vm.report["deployment_preflight_verified"]
             else "deployment-preflight-incomplete")
        return
    phases = (vm.report[install], vm.report["reopen"])
    vm.report.update(reopened_after_cold_boot=all(p["window_verified"] for p in phases),
                     normal_exit_verified=all(p["normal_exit_verified"] for p in phases),
                     renderer_verified=all(p["renderer_verified"] for p in phases),
                     uninstall_verified=vm.report["remove"]["verified"])
    if vm.plan.get(tray.FIELD) is True:
        vm.report["tray_exit_verified"] = all(p.get("tray_exit_verified") is True for p in phases)
    vm.report["passed"] = install == "old" and not vm.report.get("release_hold") and all(vm.report[k] for k in (
        "installation_verified", "reopened_after_cold_boot", "normal_exit_verified", "renderer_verified", "uninstall_verified"))
    save(vm, "verified" if vm.report["passed"] else "partial")


def reviewed_failure(error):
    # Only locations in our own, committed host harness. Never export a
    # filename, traceback string, guest-provided value or exception message.
    locations = {str(HERE / name): role for name, role in (
        ("vm_run.py", "host"), ("wps_cycle.py", "disk"), ("wps_protection.py", "guard"))}
    locations.update({str(ROOT / "tools/vm27" / name): role for name, role in (
        ("domestic_probe.py", "fixture"), ("update_fixture.py", "appliance"), ("vendor_probe.py", "product"))})
    result = []
    frame = error.__traceback__
    while frame is not None:
        role = locations.get(frame.tb_frame.f_code.co_filename)
        if role and type(frame.tb_lineno) is int and 0 < frame.tb_lineno <= 4096:
            result.append([role, frame.tb_lineno])
        frame = frame.tb_next
    return result[-6:]


def main(folder, app):
    import run
    import owner_probe
    from update_gui import ocr

    require(owner_probe.ci_only() and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted", "CI only")
    request = scope.request(scope.request_path())
    require(app in request["brands"], "brand selection")
    number, sha, iso_hash, length = request["image"].split()
    media = folder / "media"
    iso = run.verified_iso(media)
    build = json.loads((media / "build.json").read_bytes())
    report = owner_probe.candidate(" ".join((number, sha, iso_hash)), build, os.environ["CANDIDATE_SHA"])
    require(build["iso_size"] == int(length), "image size")
    plan = scope.plan(app, folder / "packet", sha)
    # Never reuse the historical ordinary WPS launcher with this ISO.
    if build["version"] == "27.0.1":
        require(not plan["legacy"] and (app != "wps" or request.get(cycle.guard.MODE) is True),
                "protected WPS required")
    scope.bind_deployment(request, build, plan)
    if tray.FIELD in request:
        require(request[tray.FIELD] is True and vm_guest.BRANDS >= set(tray.PIN)
                and os.environ.get("GITHUB_REF") == scope.ACCEPT_REF and request["image"] == tray.IMAGE
                and build["build_id"] == tray.BUILD and build["source_commit"] == tray.COMMIT, "tray acceptance scope")
        plan[tray.FIELD] = True
        tray.scope(plan, build["build_id"], "old")
        report.update(release_hold=True, tray_exit_verified=False, tray_acceptance_only=True, release_approved=False)
    if cycle.guard.MODE in request:
        cycle.bind(request, scope.PINS["wps"], plan, build)
    medium = folder / "brand.iso"
    require(medium.resolve() == medium and medium.is_file() and medium.stat().st_nlink == 1, "input medium")
    report["maintainer_signal_lines"] = evidence.checked_static(plan["old"]["payload"]["control_signals"], scope.PINS[app])
    if app == "feishu":
        report.update(beta=True, project_pin_checked=True, publisher_sha256=None,
                      publisher_digest_checked=False, download_host=plan["origin_host"],
                      control_payload_review=scope.FEISHU_REVIEW, release_hold=True, static_review_run=52551471994,
                      review_scope="isolated side-effect observation only",
                      deployment_plugin=plan["old"]["payload"]["deployment_plugin"])
    report["wps_web_transfer_tested"] = False
    report.update(app=app, publisher_object=scope.PINS[app], original_audit=52549340116 if app == "feishu" else scope.AUDIT, attempt=request["attempt"],
                  qa_source=os.environ["GITHUB_SHA"], media_sha256=scope.digest(medium),
                  install_entry="ming-store --local-deb", updates_verified=False, installation_verified=False,
                  uninstall_verified=False, reopened_after_cold_boot=False, real_accounts=False, agreement_accepted=False,
                  online_store_verified=False, vendor_functionality_verified=False, publisher_signature_verified=False,
                  scope=("offline local DEB; separate cold boots and same-brand desktop Quit only"
                         if plan.get(tray.FIELD) else "offline local DEB only; distinct cold boots, no vendor interaction"))

    if plan.get(cycle.guard.MODE):
        report.update(cycle.report())
    if plan.get(scope.WPS_MODE):
        report.update(deployment_report())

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

    report["initial_available_mib"] = available_mib()
    if report["initial_available_mib"] < 4096 + 768:
        report["stage"] = "skipped-host-memory-reserve"
        (folder / "brand-report.json").write_text(json.dumps(report, indent=2))
        raise RuntimeError("memory reserve")
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as temporary:
        work = Path(temporary)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PrivateVM(work, out, "bios", 4096)
        vm.owner_check = True
        vm.interaction_check = vm.metrics = vm.extended = vm.observe_display = False
        vm.plan, vm.report, vm.medium = plan, report, medium
        vm.source = ROOT / "pinned-brand-source"
        vm.cache = folder / "deps" if app in scope.TARGETS else None
        vm.report_path = folder / "brand-report.json"
        try:
            save(vm, "clean-install")
            with patch.object(owner_probe, "exercise_owner", exercise):
                run.exercise(vm, iso, 1)
            if plan.get(cycle.guard.MODE):
                require(vm.report["protected_remove_verified"] and not vm.report["passed"]
                        and not vm.report["deployment_cycle_verified"] and vm.report["release_hold"],
                        "protected removal incomplete")
            elif plan.get(scope.WPS_MODE):
                require(vm.report["deployment_preflight_verified"] and not vm.report["passed"]
                        and not vm.report["deployment_cycle_verified"] and vm.report["release_hold"],
                        "incomplete deployment")
            elif plan.get(tray.FIELD):
                require(vm.report["release_hold"] and not vm.report["passed"]
                        and vm.report["tray_exit_verified"] and vm.report["installation_verified"]
                        and vm.report["reopened_after_cold_boot"] and vm.report["uninstall_verified"],
                        "active tray exit acceptance incomplete")
            else:
                require(vm.report["passed"], "incomplete")
        except Exception as exc:
            if plan.get(cycle.guard.MODE):
                vm.report["protected_failure_locations"] = reviewed_failure(exc)
            elif report["version"] == "27.0.1":
                vm.report["offline_fixture_failure_locations"] = reviewed_failure(exc)
            raise
        finally:
            vm.stop()
            save(vm, vm.report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve(), sys.argv[2])
    except Exception as exc:
        print("Brand VM stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
