"""Fresh Store trials only, one app and one discarded BIOS/KVM disk per hosted worker."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
QA = HERE.parent
DESK = QA / "desktop-store27"
ROOT = QA.parents[1]
sys.path[:0] = [str(DESK), str(HERE)]
import host_tx as desk
import ding_inventory as ding
import ding_observe as observer
import feishu_tray
import feishu_exit
import lark_scope as cases
import lark_guest as guest
import receipt
import vm_scope
import sources
from host_tx import lab, common, base, evidence, appliance, DEPS, save, require

# The shared harness and this case have different relay scripts with the
# same basename. Bind this one's functions explicitly, including under -I.
relay = runpy.run_path(str(HERE / "https_relay.py"), run_name="lark_relay")
records = lab.lab.records
UNIT = "/etc/systemd/system/ming-lark-receipt.service"
LINK = "/etc/systemd/system/multi-user.target.wants/ming-lark-receipt.service"
UNIT_BYTES = b"""[Unit]
Description=Read-only observation of the one disposable Store download
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
ExecStart=/usr/bin/python3 -IB /usr/local/lib/ming-qa-domestic/receipt.py
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
RestrictAddressFamilies=AF_UNIX
CapabilityBoundingSet=
RuntimeMaxSec=530
StandardOutput=file:/dev/ttyS0
StandardError=null
"""
JOURNAL = "/var/log/ming-store-transactions.jsonl"
CACHE = "/var/cache/ming-os/store"
FEISHU_PLUGIN = "/opt/bytedance/feishu/libdeploy_alchemy_plugin.so"


def static_plan(app, folder, sha):
    require(app in cases.TITLES, "brand")
    plan = vm_scope.plan(app, folder, sha)
    pin = vm_scope.PINS[app]
    payload = plan["new"]["payload"]
    selector, url, size, _ = sources.STATIC[app]
    require(size == pin["bytes"] and pin["sha256"] == plan["new"]["sha256"]
            and selector.startswith("https://" + cases.HOSTS[app][0] + "/")
            and url.startswith("https://" + cases.HOSTS[app][1] + "/")
            and not payload["program"]["unsafe"] and not plan["legacy"], "publisher")
    signals = evidence.checked_static(payload["control_signals"], pin)
    require(not any(v[k] for v in signals.values()
                    for k in ("network-command", "package-command", "autostart")), "changed scripts")
    if app == "feishu":
        require(payload["deployment_plugin"] is None and payload["program"]["wrapper"]
                and payload["main"]["path"] == "/opt/bytedance/feishu/feishu"
                and set(cases.HOSTS[app][1:]) == sources.FEISHU_HOSTS, "unreviewed deployment")
    elif app == "dingtalk":
        require(payload["program"]["wrapper"] and payload["program"]["path"] == pin["command"].split()[0],
                "unexpected launcher")
        plan["inventory"] = ding.validate(desk.tx.read(folder / "ding.json"), pin)
    plan.update(commit=sha, mode="fresh", selector=selector, url=url)
    return plan


def fixture(g):
    paths = [str(base.ROOT / name) for name in g.ls(str(base.ROOT))]
    paths += [base.ENTRY, UNIT, "/etc/systemd/system/" + lab.lab.RELAY,
              "/etc/systemd/system/" + lab.lab.MOUNT]
    require(len(paths) < 32 and g.is_symlink(LINK) and g.readlink(LINK) == "../ming-lark-receipt.service",
            "fixture identity")
    results = {}
    for p in paths:
        meta = g.lstatns(p)
        require(stat.S_ISREG(meta["st_mode"]) and not meta["st_mode"] & 0o022 and meta["st_uid"] == 0
                and meta["st_nlink"] == 1 and g.realpath(p) == p and 0 < meta["st_size"] < 1024**2, "fixture file")
        results[p] = g.checksum("sha256", p)
    return results


def clean_cache(g):
    if g.is_symlink(CACHE):
        return False
    if not g.exists(CACHE):
        return True
    return (g.realpath(CACHE) == CACHE and g.is_dir(CACHE)
            and not any(re.fullmatch("[a-f0-9]{32}", n) or n.endswith((".part", ".deb")) for n in g.ls(CACHE)))


def profile(g, vm):
    # Match actual application settings, not arbitrary HOME files. No values,
    # paths or hashes from this synthetic account appear in the report.
    files = {}
    names = {"dingtalk": ("dingtalk", "dingding"), "feishu": ("feishu", "larkshell", "bytedance", "lark")}
    for suffix in ("/.config", "/.local/share", "/.local/state", ""):
        root = lab.UID_HOME + suffix
        if not g.is_dir(root):
            continue
        require(g.realpath(root) == root, "profile ancestor")
        for entry in sorted(g.ls(root)):
            name = re.sub("[^a-z0-9]", "", entry.casefold())
            if not any(alias in name for alias in names[vm.plan["app"]]):
                continue
            directory = root + "/" + entry
            if not g.is_dir(directory):
                continue
            require(g.realpath(directory) == directory and g.statns(directory)["st_uid"] == vm.user_id, "profile owner")
            paths = sorted(g.find(directory))
            require(len(paths) < 10000, "profile size")
            for sub in paths:
                lower = sub.casefold()
                if any(t in lower for t in ("cache", "log", "crash", "history", "cookie", "session",
                                            "lock", "credential", "secret", "token", "password", "vault", "keyring")):
                    continue
                if not (lower.endswith((".ini", ".json", ".conf", ".yaml", ".yml", ".cfg", ".xml", ".toml"))
                        or Path(sub).name in ("Preferences", "Local State")):
                    continue
                path = directory + "/" + sub.lstrip("/")
                if not g.is_file(path) or g.realpath(path) != path:
                    continue
                info = g.statns(path)
                if not 0 < info["st_size"] <= 2 * 1024**2:
                    continue
                require(info["st_uid"] == vm.user_id and info["st_nlink"] == 1, "profile metadata")
                files[path] = (info["st_uid"], info["st_gid"], info["st_mode"], g.checksum("sha256", path))
                if len(files) == 64:
                    return files
    return files


def product_identity(vm, g):
    checked = common.protected(vm, g)
    # The new Store delegates desktop activation to the installed shell.
    # Bind this policy before any launch and again after every transaction.
    paths = [("/usr/lib/ming-os/ming_shell/" + name, vm.source / "desktop/shell/ming_shell" / name)
             for name in ("catalog27.py", "web_launch27.py")]
    if getattr(vm, "vendor_check", None) == "feishu":
        paths.append(("/usr/bin/ming-shell", vm.source / "desktop/shell/ming-shell"))
        paths.extend(("/usr/lib/ming-os/ming_shell/" + name, vm.source / "desktop/shell/ming_shell" / name)
                     for name in ("__init__.py", "tray27.py", "tray27_bus.py", "tray27_gtk.py"))
    for path, source in paths:
        require(source.is_file() and source.resolve() == source and g.is_file(path)
                and g.realpath(path) == path and g.statns(path)["st_uid"] == 0
                and not g.statns(path)["st_mode"] & 0o022 and g.read_file(path) == source.read_bytes(),
                "changed launch helper")
        checked[path] = g.checksum("sha256", path)
    return checked


def prepare(vm):
    guest.configure()
    lab.lab.prepare(vm)
    with appliance(vm, False) as (g, _):
        require(vm.report["catalog_present"] and clean_cache(g)
                and not g.exists("/etc/apt/sources.list.d/ming-qa-update.list"), "clean image")
        for p in (UNIT, LINK, JOURNAL, vm.plan["executable"], FEISHU_PLUGIN, str(base.MARKER),
                  "/etc/alternatives/bytedance-feishu-stable", "/opt/bytedance/feishu",
                  "/var/log/bytedance-feishu-installer"):
            require(not g.exists(p) and not g.is_symlink(p), "prior file")
        tray = (desk.BRANDS / "tray_action.py", desk.BRANDS / "session_probe.py") if vm.vendor_check == "feishu" else ()
        for source in (*tray, HERE / "feishu_tray.py", HERE / "feishu_exit.py", HERE / "lark_guest.py", HERE / "lark_scope.py", HERE / "receipt.py", HERE / "ding_observe.py",
                       DESK / "guest_tx.py", DESK / "tx.py", DESK / "pins.json",
                       desk.DAILY / "daily_guest.py", desk.BRANDS / "vm_guest.py", QA / "wps27/picker.py"):
            dest = str(base.ROOT / source.name)
            require(not g.exists(dest) and not g.is_symlink(dest), "QA collision")
            g.write(dest, source.read_bytes())
            g.chmod(0o644, dest)
            require(g.read_file(dest) == source.read_bytes(), "QA readback")
        # The system observer is passive and its guest entry guard rejects
        # every other boot. It never approves or delays the installation.
        g.write(UNIT, UNIT_BYTES)
        g.chmod(0o644, UNIT)
        g.ln_s("../ming-lark-receipt.service", LINK)
        hosts = g.read_file("/etc/hosts")
        require(g.realpath("/etc/hosts") == "/etc/hosts" and not any(
            name.encode() in hosts for name in vm.addresses), "guest hosts")
        g.write("/etc/hosts", hosts + ("\n" + lab.nic(vm.addresses, vm.permit)[1]).encode())
        vm.initial = DEPS["inventory"](g.read_file(common.DPKG))
        vm.user_id = g.statns(lab.UID_HOME)["st_uid"]
        require(1000 <= vm.user_id < 60000 and vm.plan["package"] not in vm.initial and not profile(g, vm),
                "preexisting state")
        vm.before = {}
        vm.fixture = fixture(g)
        vm.logs = evidence.snapshot(g)
        vm.protected = product_identity(vm, g)
        vm.report["installed_launch_policy"] = True
        vm.sensitive = common.sensitive_inventory(g)
        vm.snapshot = common.changes(g)
        vm.report["baseline_sha256"] = DEPS["fingerprint"](vm.initial)
    if cases.OBSERVE in vm.plan:
        with appliance(vm, True) as (g, _):
            vm.privileged = observer.snapshot(g, vm.work)
            require(observer.helper(vm.plan) not in vm.privileged, "prior privileged file")
            vm.report["privilege_baseline"] = True


def guarded_records(vm, name):
    events = records(vm, name)
    if name != "vendor-session":
        return events
    raw = (vm.work / (name + ".serial")).read_bytes()
    observed = re.findall(rb"MING_LARK:([a-z-]{1,32});", raw)
    row = vm.report["new"]
    if observed and not row.get("link_down"):
        lab.disconnect(vm)
    require(observed == [k.encode() for k in receipt.ORDER[:len(observed)]]
            and (not observed or row.get("enabled_after_claim")), "independent download receipt")
    row["receipt"] = list(receipt.ORDER[:len(observed)])
    return events


def policies(g, vm, row):
    now = common.sensitive_inventory(g)
    row["changed"] = {k: now[k] != v for k, v in vm.sensitive.items()}
    row["policy_unchanged"] = not any(row["changed"].values()) and product_identity(vm, g) == vm.protected
    row["fixture_unchanged"] = vm.fixture == fixture(g)
    marker = str(base.MARKER)
    row["marker"] = (g.is_file(marker) and g.realpath(marker) == marker and g.statns(marker)["st_uid"] == vm.user_id
                     and g.statns(marker)["st_mode"] & 0o7777 == 0o600 and g.statns(marker)["st_nlink"] == 1
                     and g.filesize(marker) == len(base.CONTENT) and g.read_file(marker) == base.CONTENT)
    snapshot = common.changes(g)
    row["no_write"] = snapshot == vm.snapshot
    vm.snapshot = snapshot


DING_ROLES = {
    ding.NATIVE: "native",
    ding.APP + ding.ID: "opt_menu",
    ding.HIDDEN: "internal",
    ding.AUTOSTART: "autostart",
}


def ding_entry(g, inventory, path, present):
    # Bounded to the four reviewed desktop records. Never read a substitute
    # through an alias or return a filename, target, user ID or file body.
    link = bool(g.is_symlink(path))
    exists = link or bool(g.exists(path))
    row = dict(exists=exists, symlink=link)
    if path != ding.NATIVE:
        proxy = "/usr/local/share/applications/ming-opt-" + hashlib.sha256(path.encode()).hexdigest() + ".desktop"
        row["proxy_exists"] = bool(g.is_symlink(proxy) or g.exists(proxy))
    ok = exists == present and not link and not row.get("proxy_exists")
    if present and exists and not link:
        row["regular"] = bool(g.is_file(path))
        row["canonical"] = g.realpath(path) == path
        if not row["regular"] or not row["canonical"]:
            return row, False
        meta = g.statns(path)
        row.update(root_owner=meta["st_uid"] == meta["st_gid"] == 0,
                   mode=meta["st_mode"] & 0o7777, single_link=meta["st_nlink"] == 1,
                   size_matches=g.filesize(path) == ding.ENTRIES[path])
        row["digest_matches"] = row["size_matches"] and g.checksum("sha256", path) == inventory["entries"][path]
        ok = (ok and row["root_owner"] and not row["mode"] & 0o7022
              and row["single_link"] and row["digest_matches"])
    return row, ok


def ding_elf_issue(g, path, digest, present):
    # Return at most the first conflicting sealed ELF. Its sole exported
    # digest belongs to the reviewed archive, never an untrusted replacement.
    if g.is_symlink(path):
        return {"symlink": True}
    if g.exists(path) != present:
        return {"missing" if present else "residual": True}
    if not present:
        return None
    if not g.is_file(path) or g.realpath(path) != path:
        return {"regular_or_canonical_failed": True}
    meta = g.statns(path)
    mode = meta["st_mode"]
    size_ok = 0 < g.filesize(path) <= 512 * 1024**2
    flags = dict(owner_changed=meta["st_uid"] != 0, setuid=bool(mode & 0o4000), setgid=bool(mode & 0o2000),
                 sticky=bool(mode & 0o1000), writable_by_others=bool(mode & 0o022), size_outside_bounds=not size_ok,
                 digest_changed=size_ok and g.checksum("sha256", path) != digest)
    return flags if any(flags.values()) else None


def ding_paths(g, inventory, present, diagnostic=None):
    require(DING_ROLES.keys() == ding.ENTRIES.keys() == inventory["entries"].keys()
            and 0 < len(inventory["elf"]) <= 128, "unreviewed inventory")
    details = {}
    ok = True
    for path, role in DING_ROLES.items():
        record, verified = ding_entry(g, inventory, path, present)
        details[role] = record
        ok = ok and verified
    details["entry_count"] = sum(row["exists"] for row in details.values())
    for path, digest in inventory["elf"].items():
        issue = ding_elf_issue(g, path, digest, present)
        if issue:
            require(re.fullmatch("[0-9a-f]{64}", digest), "ELF identity")
            kind = "chromium_sandbox" if Path(path).name.casefold() in ("chrome-sandbox", "chrome_sandbox") else "package_elf"
            details["first_elf_conflict"] = dict(issue, category=kind, archive_sha256=digest)
            ok = False
            break
    if not ok and diagnostic is not None:
        diagnostic["ding_conflict"] = details
    return ok


def files(g, plan, row, present, *, observation=False):
    if observation:
        require(present and observer.helper(plan), "observation only")
    result = row["disk"]
    for key in ("desktop", "program"):
        item = result[key]
        path = plan["new"]["payload"][key]["path"]
        if present:
            if not (all(item.get(k) is True for k in ("present", "canonical", "owned_by_root",
                                                     "mode_safe", "digest_matches"))
                    and (key == "desktop" or item.get("executable") is True)):
                return False
        elif item["present"] or g.is_symlink(path):
            return False
    if plan["app"] == "feishu":
        status = row["deployment"] = evidence.deployment(g, None)
        exe = plan["executable"]
        main = plan["new"]["payload"]["main"]
        if (status["present"] or status["shipped"] or g.is_symlink(FEISHU_PLUGIN)
                or any(status.get(k) for k in ("attempted", "completed", "timed_out", "failed", "install_error",
                                               "client_termination"))):
            return False
        if present:
            if (not status.get("skipped_missing") or not status["audit_available"]
                    or not g.is_symlink(exe) or g.readlink(exe) != plan["new"]["payload"]["program"]["path"]
                    or not g.is_file(main["path"]) or g.realpath(main["path"]) != main["path"]
                    or g.checksum("sha256", main["path"]) != main["sha256"]):
                return False
        elif any(g.exists(p) or g.is_symlink(p) for p in (exe, main["path"])):
            return False
    elif plan["app"] == "dingtalk":
        row["ding_inventory_verified"] = ding_paths(g, plan["inventory"], present, row)
        if observation:
            # Retain the ordinary failure verbatim. The second check treats
            # only one exact helper as an expected observation. It walks the
            # entire inventory, including every ELF after the first conflict.
            if row["ding_inventory_verified"] or not all(
                    ding_entry(g, plan["inventory"], path, True)[1] for path in DING_ROLES):
                return False
            issue = row["ding_conflict"].get("first_elf_conflict", {})
            if issue.get("archive_sha256") != cases.HELPER or not issue.get("setuid"):
                return False
            observer.host_identity(g, plan)
        elif not row["ding_inventory_verified"]:
            return False
        if present and (result["desktop_layout"].get("desktop_count") != 4
                        or not result["desktop_layout"].get("opt_safe_chain")):
            return False
    for script, meta in vm_scope.PINS[plan["app"]]["maintainers"].items():
        path = "/var/lib/dpkg/info/" + plan["package"] + "." + script
        if not present and not g.exists(path) and not g.is_symlink(path):
            continue
        if not (g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == 0
                and g.filesize(path) <= 524288 and g.checksum("sha256", path) == meta["sha256"]):
            return False
    return result["root_staging_left"] == 0 and clean_cache(g)


def acceptable(phase, row, plan):
    return not (cases.OBSERVE in plan) and row.get("files_verified") is True and common_checks(phase, row, plan)


def common_checks(phase, row, plan):
    data = row.get("guest", {})
    if not (row["events"] == list(cases.STEPS[phase]) and data.get("outcome") == "done"
            and desk.require_flags(row, "marker", "exact_packages", "dpkg_verified", "policy_unchanged",
                                   "fixture_unchanged", "readonly_input", "profile_consistent",
                                   "root_journal", "empty_greeter_verified")
            and desk.require_flags(data, "input_verified", "media_readonly", "offline" if phase != "new" else "app_absent",
                                   "exact_provider", "marker_retained", "audit_clean", "staging_clean",
                                   "no_capture_device", "fresh_without_deb")
            and row.get("network") == ("restricted" if phase == "new" else "none")):
        return False
    if phase == "cancel":
        return (not row.get("submitted") and row["no_write"] and desk.require_flags(
            data, "localized_card", "vendor_notice", "cancelled", "declined_no_write", "app_absent"))
    if phase in cases.OPEN:
        return (not row.get("submitted") and common.window_evidence(data) and data.get("window_closed") is True
                and data.get("cold_reopen") is (phase == "reopen") and desk.require_flags(
                    data, "single_visible_entry", "open_clicked", "window_elf", "launch_without_agent"))
    if not (row.get("submitted") and desk.require_flags(data, "authenticated", "request_bound", "package_readback",
                                                       "store_journal")):
        return False
    if phase == "remove":
        return data.get("apt_actions") == 1 and desk.require_flags(data, "apt_only_target", "catalog_hit", "removed")
    return bool(phase == "new" and row.get("receipt") == list(receipt.ORDER)
                and row.get("enabled_after_claim") and row.get("link_down")
                and cases.transfers(plan["app"], row["transfers"])
                and data.get("guest_rx_mib", -1) >= plan["new"]["size"] // 1024**2
                and desk.require_flags(data, "rx_covers_object", "install_clicked", "vendor_notice", "localized_card",
                                       "disconnected", "no_app_while_downloading")
                and data.get("update_clicked") is False and data.get("version_changed") is False)


def observation_checks(phase, row, plan):
    observer.helper(plan)
    if not (common_checks(phase, row, plan)
            and desk.require_flags(row, "privilege_delta_exact", "observation_files_verified")):
        return False
    data = row["guest"]
    if phase in cases.OPEN:
        return (row.get("files_verified") is False and row.get("ding_inventory_verified") is False
                and data.get("helper_modes") == 1 and data.get("renderer_count", 0) > 0
                and desk.require_flags(data, "ordinary_window_owner", "observation_identity", "owner_clean_exit")
                and desk.require_flags(row, "renderer_verified", "normal_exit"))
    if phase == "new":
        return row.get("files_verified") is False and row.get("ding_inventory_verified") is False
    if phase == "remove":
        return (row.get("profile_verified") is True and data.get("helper_modes") == 1
                and data.get("observation_identity") is True and row.get("files_verified") is True)
    return phase == "cancel" and row.get("files_verified") is True


def inspect(vm, phase, done):
    row, plan = vm.report[phase], vm.plan
    with appliance(vm, True) as (g, _):
        path = str(base.result(phase))
        if (g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == vm.user_id
                and g.statns(path)["st_nlink"] == 1 and 2 < g.filesize(path) < 8192):
            row["guest"] = lab.lab.checked(json.loads(g.read_file(path)))
        raw = g.read_file(common.DPKG)
        installed = DEPS["inventory"](raw)
        expected, actions = desk.expectations(vm.initial, plan, phase)
        row.update(exact_packages=installed == expected, installed_set_sha256=DEPS["fingerprint"](installed),
                   added=len(installed.keys() - vm.initial.keys()), removed=len(vm.initial.keys() - installed.keys()),
                   modified=sum(installed.get(k) != value for k, value in vm.initial.items()))
        row["disk"] = evidence.diagnose(g, vm.logs, plan, raw)
        row["dpkg_verified"] = desk.actions_exact(evidence.appended(g, vm.logs, "dpkg"), actions)
        vm.logs = evidence.snapshot(g)
        row["files_verified"] = files(g, plan, row, plan["package"] in expected)
        if cases.OBSERVE in plan:
            present = plan["package"] in expected
            save(vm, phase + "-privilege-comparison")
            row["privilege_delta_exact"] = observer.exact_delta(
                vm.privileged, observer.snapshot(g, vm.work), plan, present)
            save(vm, phase + "-observation-identity")
            row["observation_files_verified"] = (files(g, plan, row, True, observation=True)
                                                  if present else row["files_verified"])
        policies(g, vm, row)
        current = profile(g, vm)
        row["profile_files"] = len(current)
        row["profile_consistent"] = current == vm.before
        if phase in cases.OPEN:
            row["profile_consistent"] = not vm.before or bool(current.keys() & vm.before.keys())
            vm.before = current
            data = row.get("guest", {})
            row["renderer_verified"] = common.renderer_evidence(data)
            if plan["app"] == "feishu":
                row["readonly_quit_item_confirmed"] = bool(row["renderer_verified"] and feishu_tray.confirmed(data))
                row["tray_action_taken"] = data.get("tray_gui_quit") is True
                if cases.GUI_EXIT in plan:
                    row["tray_exit_verified"] = bool(row["readonly_quit_item_confirmed"]
                                                     and row["tray_action_taken"] and feishu_exit.evidence(data))
                else:
                    require(not any(k in data for k in feishu_exit.FLAGS + feishu_exit.COUNTS), "unrequested action")
            row["normal_exit"] = bool(data.get("exited_after_close") and data.get("window_closed")
                                      and data.get("close_remaining") == 0)
        elif phase == "remove":
            row["profile_verified"] = bool(current) and current == vm.before
        row["root_journal"] = phase == "cancel" and not g.exists(JOURNAL) and not g.is_symlink(JOURNAL)
        if (phase != "cancel" and g.is_file(JOURNAL) and g.realpath(JOURNAL) == JOURNAL
                and g.statns(JOURNAL)["st_uid"] == 0 and g.filesize(JOURNAL) < 1024**2):
            entries = [json.loads(line) for line in g.read_file(JOURNAL).splitlines() if line]
            row["root_journal"] = desk.provider_log(entries, plan, vm.user_id, phase == "remove")
        if phase == "new" and row.get("receipt") == list(receipt.ORDER):
            row["verified_archive_sha256"] = plan["new"]["sha256"]
        row["operation_verified"] = bool(done and acceptable(phase, row, plan))
        if cases.GUI_EXIT in plan and phase in cases.OPEN:
            save(vm, phase + "-gui-exit-readback")
            require(row["operation_verified"] and row["tray_exit_verified"] and not row["normal_exit"],
                    "incomplete GUI exit")
        elif cases.OBSERVE in plan:
            row["observation_verified"] = bool(done and observation_checks(phase, row, plan))
            save(vm, phase + "-observation-readback")
            require(row["observation_verified"], "observation incomplete")
        else:
            save(vm, phase + "-readback")
            require(row["operation_verified"], "operation incomplete")


def conclude(report):
    if cases.OBSERVE in report:
        require(report[cases.OBSERVE] is True and report["app"] == "dingtalk"
                and report["archive_sha256"] == cases.DING_DEB and report["build_id"] == observer.BUILD
                and report["passed"] is False and report["release_hold"] is True
                and report["release_approved"] is False and report["new_application_count"] == 0
                and report["security_approved"] is False and report["update_verified"] is False,
                "observation scope")
        report["experiment_passed"] = bool(report.get("privilege_baseline") and
            all(report[p].get("observation_verified") is True and report[p].get("operation_verified") is False
                and report[p].get("privilege_delta_exact") is True for p in cases.STEPS)
            and all(desk.require_flags(report[p], "renderer_verified", "normal_exit") for p in cases.OPEN)
            and report["remove"].get("profile_verified") is True)
        return "observation-complete" if report["experiment_passed"] else "observation-incomplete"
    report.update(store_transaction_verified=report["new"]["operation_verified"],
                  cancellation_verified=report["cancel"]["operation_verified"],
                  cold_reopen_verified=report["reopen"]["operation_verified"],
                  uninstall_verified=report["remove"]["operation_verified"],
                  normal_exit=all(report[p]["normal_exit"] for p in cases.OPEN),
                  renderer_verified=all(report[p]["renderer_verified"] for p in cases.OPEN),
                  profile_preserved=report["remove"]["profile_verified"])
    if cases.GUI_EXIT in report:
        require(report[cases.GUI_EXIT] is True and report["app"] == "feishu"
                and report["archive_sha256"] == feishu_tray.ARCHIVE and report["build_id"] == feishu_exit.BUILD
                and report["passed"] is False and report["release_hold"] is True
                and report["release_approved"] is False and report["new_application_count"] == 0
                and report["update_verified"] is False and report["gui_prior"] == feishu_exit.PRIOR,
                "GUI exit scope")
        report["tray_exit_passed"] = bool(report["renderer_verified"] and report["profile_preserved"]
            and all(report[p]["operation_verified"] is True for p in cases.STEPS)
            and all(report[p]["normal_exit"] is False and report[p].get("tray_exit_verified") is True
                    and report[p].get("tray_action_taken") is True
                    and feishu_exit.evidence(report[p]["guest"]) for p in cases.OPEN))
        return "gui-exit-complete" if report["tray_exit_passed"] else "gui-exit-incomplete"
    report["passed"] = bool(report["normal_exit"] and report["renderer_verified"] and report["profile_preserved"]
                            and all(report[p]["operation_verified"] for p in cases.STEPS))
    return "verified" if report["passed"] else "partial"


def exercise(vm, secret):
    import run
    import owner_probe
    lab.bound(vm, "installed")
    save(vm, "first-shutdown")
    run.normal_power(vm, "shutdown")
    vm.addresses = lab.endpoints()
    save(vm, "prepare")
    prepare(vm)
    for phase in cases.STEPS:
        row = vm.report[phase] = {"events": []}
        require(common.available_mib() >= 4864, "host memory reserve")
        save(vm, phase + "-boot")
        lab.boot(vm, phase)
        done = False
        try:
            save(vm, phase + "-login")
            owner_probe.login(vm, secret)
            row["empty_greeter_verified"] = True
            done = lab.observe(vm, phase, secret)
        except (TimeoutError, RuntimeError):
            row["failure"] = "timeout-or-identity"
        finally:
            lab.disconnect(vm)
            if phase == "new":
                row["transfers"] = lab.metrics(vm)
            save(vm, phase + "-shutdown")
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145) == 0, "poweroff")
        vm.stream.close()
        vm.sock.close()
        inspect(vm, phase, done)
    save(vm, conclude(vm.report))


def main(folder, app):
    import run
    import owner_probe
    from update_gui import ocr
    require(lab.ci() and re.fullmatch("[0-9a-f]{40}", os.environ["GITHUB_SHA"]) and folder.is_dir(), "CI only")
    selected = cases.request()
    require(app in selected["apps"], "unrequested case")
    run_id, commit, digest, size = selected["image"].split()
    media = folder / "media"
    iso = run.verified_iso(media)
    build = json.loads((media / "build.json").read_bytes())
    require(build["iso_size"] == int(size) and build["xiahai_included"] is False, "candidate")
    report = owner_probe.candidate(" ".join((run_id, commit, digest)), build, os.environ["CANDIDATE_SHA"])
    plan = static_plan(app, folder / "packet", commit)
    medium = folder / "source.iso"
    require(medium.resolve() == medium and medium.is_file() and medium.stat().st_nlink == 1
            and medium.stat().st_size < 1024**2 and desk.tx.digest(medium) == (folder / "medium.sha256").read_text().strip(),
            "unexpected medium")
    report.update(app=app, title=cases.TITLES[app], package=plan["package"], package_version=plan["new"]["version"],
                  archive_sha256=plan["new"]["sha256"], archive_bytes=plan["new"]["size"], profile=build["profile"],
                  desktop_sha256=plan["new"]["payload"]["desktop"]["sha256"], attempt=selected["attempt"],
                  qa_source=os.environ["GITHUB_SHA"], qa_run=os.environ["GITHUB_RUN_ID"], release_hold=True,
                  beta=app == "feishu", release_approved=False, update_verified=False, new_application_count=0,
                  real_accounts=False, agreement_accepted=False, business_features_tested=False,
                  publisher_signature_verified=False, publisher_digest_verified=False, static_rechecked=True,
                  network="one selector and CDN after Store request claim, no NIC on all other boots",
                  install_entry="Ming Store GTK", prior_local_run=52576181257 if app == "feishu" else 52571898714)
    if app == "feishu":
        report.update(control_payload_review=vm_scope.FEISHU_REVIEW, static_review_run=52551471994,
                      deployment_plugin_shipped=False)

    product = cases.PRODUCT
    if cases.GUI_EXIT in selected:
        require(selected[cases.GUI_EXIT] is True and selected["image"] == cases.GUI_IMAGE, "GUI request")
        plan.update(feishu_gtk_quit=True, gui_image=cases.GUI_IMAGE, gui_prior=feishu_exit.PRIOR)
        feishu_exit.scope(plan, build["build_id"])
        for name, checksum in feishu_exit.TOOLS.items():
            source = desk.BRANDS / name
            require(source.resolve() == source and desk.tx.digest(source) == checksum, "changed tray observer")
        report.update(feishu_gtk_quit=True, tray_exit_passed=False, gui_prior=feishu_exit.PRIOR)
    if cases.OBSERVE in selected:
        require(build["build_id"] == observer.BUILD and selected[cases.OBSERVE] is True
                and selected["image"] == cases.IMAGE09 and app == "dingtalk", "observation image")
        plan[cases.OBSERVE] = True
        plan.update(observation_image=cases.IMAGE09, archive_modes=desk.tx.read(folder / "packet/ding-modes.json"))
        observer.helper(plan)
        report[cases.OBSERVE] = True
        report.update(experiment_passed=False, security_approved=False, observed_helper_sha256=cases.HELPER,
                      strict_prior_run=52663144716, store_transaction_verified=False)
        product = cases.OBSERVATION_DMI

    class PrivateVM(run.VM):
        def wait(self, name, pattern, timeout=100, interval=3):
            if name not in ("greeter", "welcome"):
                return super().wait(name, pattern, timeout, interval)
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                time.sleep(.9)
                frame = owner_probe.frame(self)
                if name == "greeter":
                    if owner_probe.empty_login(frame):
                        return "mingtester"
                elif re.search(pattern, ocr(frame, (0, 0, *frame.size), mode=11, scale=1)):
                    return "欢迎使用MingOS"
            raise TimeoutError()

    require(common.available_mib() >= 4864, "reserve")
    hosts = cases.HOSTS[app]
    scope = SimpleNamespace(HOSTS=hosts, MEDIA=lab.scope.MEDIA, REVIEWS={app: plan["new"]["sha256"]})
    transport = SimpleNamespace(HOSTS=hosts, **{k: relay[k] for k in ("public_address", "address", "LABELS")})
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as tmp:
        work = Path(tmp)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PrivateVM(work, out, "bios", 4096)
        vm.vendor_check = app
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report, vm.plan, vm.medium, vm.cache = report, plan, medium, None
        vm.source = ROOT / "pinned-store-source"
        vm.report_path = folder / "store-report.json"
        vm.permit = work / "vendor-access"
        vm.pending = work / "vendor-access.pending"
        vm.stats = work / "vendor-access.stats"
        try:
            save(vm, "clean-install")
            # Adapt only the shared QA harness, never code running as the product.
            with patch.multiple(lab, HERE=HERE, guest=guest, PHASES=tuple(cases.STEPS),
                                DMI="type=1,manufacturer=QEMU,product=" + product + ",version=",
                                scope=scope, https_relay=transport), patch.object(lab.lab, "records", guarded_records), \
                    patch.object(lab.vendor, "exercise_vendor", exercise):
                run.exercise(vm, iso, 1)
            key = "experiment_passed" if cases.OBSERVE in selected else "tray_exit_passed" if cases.GUI_EXIT in selected else "passed"
            require(report[key], "incomplete")
        finally:
            vm.permit.unlink(missing_ok=True)
            vm.pending.unlink(missing_ok=True)
            vm.stop()
            save(vm, report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve(), sys.argv[2])
    except Exception as exc:
        positions=[]
        frame=exc.__traceback__
        while frame:
            source=Path(frame.tb_frame.f_code.co_filename)
            if source.parent == HERE and source.stem in ("ding_observe","lark_host","lark_scope","receipt"):
                positions.append((source.stem,frame.tb_lineno))
            frame=frame.tb_next
        print("Store observation stopped:", type(exc).__name__, positions[-5:], flush=True)
        raise SystemExit(1) from None
