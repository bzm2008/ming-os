"""Disposable KVM trial. Never launches the DEBs on the host. Only the pinned static pair is admitted for this trial."""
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
sys.path[:0] = [str(HERE), str(QA / "lark27")]
import meeting_scope as case
import lark_host as shared
import meeting_guest as guest
from lark_host import desk, lab, common, base, evidence, appliance, DEPS, save, require

relay = runpy.run_path(str(HERE / "https_relay.py"), run_name="meeting_relay")
# Use the existing restricted, read-only systemd witness unit in the private guest.
UNIT_BYTES = shared.UNIT_BYTES.replace(b"/receipt.py", b"/meeting_receipt.py")
FLAGS = desk.require_flags


def profile(g, vm):
    # Compare only bounded non-secret configuration samples. No names, file
    # contents or hashes from HOME go into the report.
    out = {}
    for suffix in ("/.config", "/.local/share", "/.local/state", ""):
        root = lab.UID_HOME + suffix
        if not g.is_dir(root):
            continue
        require(g.realpath(root) == root, "profile root")
        for name in sorted(g.ls(root)):
            key = re.sub("[^a-z0-9]", "", name.casefold())
            if key not in ("wemeet", "wemeetapp", "tencentmeeting", "tencent", "tencentwemeet"):
                continue
            folder = root + "/" + name
            if not g.is_dir(folder):
                continue
            require(g.realpath(folder) == folder and g.statns(folder)["st_uid"] == vm.user_id, "profile")
            paths = g.find(folder)
            require(len(paths) < 10000, "large profile")
            for sub in sorted(paths):
                lower = sub.casefold()
                if key == "tencent" and not any(k in lower for k in ("wemeet", "meeting")):
                    continue
                if any(k in lower for k in ("cookie", "token", "secret", "account", "vault", "session", "log",
                         "keyring", "password", "credential", "auth", "cache", "crash", "history", "lock")):
                    continue
                if not lower.endswith((".conf", ".ini", ".json", ".xml", ".cfg", ".toml", ".yaml", ".yml")):
                    continue
                path = folder + "/" + sub.lstrip("/")
                if not g.is_file(path) or g.realpath(path) != path:
                    continue
                st = g.statns(path)
                if not 0 < st["st_size"] <= 2 * 1024**2:
                    continue
                require(st["st_uid"] == vm.user_id and st["st_nlink"] == 1, "profile owner")
                out[path] = (st["st_uid"], st["st_gid"], st["st_mode"], st["st_size"], g.checksum("sha256", path))
                if len(out) == 64:
                    return out
    return out


def absent(g, path):
    return not g.is_symlink(path) and not g.exists(path)


def trusted(g, path, meta):
    if not g.is_file(path) or g.realpath(path) != path:
        return False
    for folder in Path(path).parents:
        info = g.lstatns(str(folder))
        if not (stat.S_ISDIR(info["st_mode"]) and info["st_uid"] == info["st_gid"] == 0
                and not info["st_mode"] & 0o7022):
            return False
    st = g.lstatns(path)
    return (stat.S_ISREG(st["st_mode"]) and st["st_uid"] == st["st_gid"] == 0 and st["st_nlink"] == 1
            and stat.S_IMODE(st["st_mode"]) == meta["mode"] and st["st_size"] == meta["size"]
            and g.checksum("sha256", path) == meta["sha256"])


def files(g, plan, phase):
    label = case.installed(phase)
    pin = plan["pair"][label or "new"]
    out = {k: trusted(g, p, pin[k]) if label else absent(g, p) for k, p in case.PATHS.items()}
    for k in case.SCRIPTS:
        path = case.script_path(k)
        # dpkg remove may retain the reviewed postrm until purge. Never purge.
        if not label and k == "postrm" and not absent(g, path):
            out[k] = trusted(g, path, pin["scripts"][k])
        elif not label or k not in pin["scripts"]:
            out[k] = absent(g, path)
        else:
            out[k] = trusted(g, path, pin["scripts"][k])
    out["clean_cache"] = shared.clean_cache(g)
    return out


def prepare(vm):
    guest.configure()
    lab.lab.prepare(vm)
    with appliance(vm, False) as (g, _):
        require(vm.report["catalog_present"] and shared.clean_cache(g), "initial catalog")
        for path in (shared.UNIT, shared.LINK, shared.JOURNAL, str(base.MARKER), "/opt/wemeet",
                     "/etc/apt/sources.list.d/ming-qa-update.list", *case.PATHS.values(),
                     *(case.script_path(s) for s in case.SCRIPTS)):
            require(absent(g, path), "prior file")
        item, = [v for v in json.loads(g.read_file(base.CATALOG))["applications"]
                 if base.reviewed_removal_entry(v, vm.plan)]
        require(item["download_url"] == case.URL and item["download_size"] == vm.plan["new"]["size"]
                and item["dependencies"] == case.DEPENDS and not lab.vendor.dependencies(g, item), "dependencies")
        for source in (HERE / "meeting_guest.py", HERE / "meeting_scope.py", HERE / "meeting_receipt.py",
                       shared.DESK / "guest_tx.py", shared.DESK / "tx.py", shared.DESK / "pins.json",
                       desk.DAILY / "daily_guest.py", desk.BRANDS / "vm_guest.py", QA / "wps27/picker.py"):
            target = str(base.ROOT / source.name)
            require(absent(g, target) and source.resolve() == source, "QA collision")
            g.write(target, source.read_bytes())
            g.chmod(0o644, target)
            require(g.read_file(target) == source.read_bytes(), "QA readback")
        g.write(shared.UNIT, UNIT_BYTES)
        g.chmod(0o644, shared.UNIT)
        g.ln_s("../" + Path(shared.UNIT).name, shared.LINK)
        prior = g.read_file("/etc/hosts")
        require(g.realpath("/etc/hosts") == "/etc/hosts" and case.HOSTS[0].encode() not in prior, "hosts")
        g.write("/etc/hosts", prior + ("\n" + lab.nic(vm.addresses, vm.permit)[1]).encode())
        vm.initial = DEPS["inventory"](g.read_file(common.DPKG))
        vm.user_id = g.statns(lab.UID_HOME)["st_uid"]
        require(1000 <= vm.user_id < 60000 and case.PKG not in vm.initial and not profile(g, vm), "preinstalled")
        vm.before = {}
        vm.fixture = shared.fixture(g)
        vm.logs = evidence.snapshot(g)
        vm.protected = shared.product_identity(vm, g)
        vm.sensitive = common.sensitive_inventory(g)
        vm.snapshot = common.changes(g)
        vm.report["baseline_sha256"] = DEPS["fingerprint"](vm.initial)


def guarded_records(vm, name):
    events = shared.records(vm, name)
    if name == "vendor-session":
        raw = (vm.work / (name + ".serial")).read_bytes()
        observed = re.findall(rb"MING_MEETING:([a-z-]{1,32});", raw)
        row = vm.report["new"]
        if observed and not row.get("link_down"):
            lab.disconnect(vm)
        require(observed == [k.encode() for k in case.RECEIPT[:len(observed)]]
                and (not observed or row.get("enabled_after_claim")), "unexpected receipt")
        row["receipt"] = list(case.RECEIPT[:len(observed)])
    return events


def journal(g, vm, phase):
    path = shared.JOURNAL
    if phase in ("old", "cancel"):
        raw = evidence.private_read(g, "journal")
        if not raw:
            return False
        users = [json.loads(line, object_pairs_hook=case.unique) for line in raw.splitlines() if line]
        local = [r for r in users if r.get("provider") == "local-deb" and r.get("app_id") == case.PKG]
        return (absent(g, path) and case.journal_record(local, "old")
                and not any(r.get("app_id") == case.APP for r in users))
    if not (g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == 0
            and g.statns(path)["st_nlink"] == 1 and not g.statns(path)["st_mode"] & 0o022
            and 0 < g.filesize(path) < 1024**2):
        return False
    rows = [json.loads(line, object_pairs_hook=case.unique) for line in g.read_file(path).splitlines()]
    if not lab.journal(rows, case.APP, vm.user_id, phase == "remove"):
        return False
    user = evidence.private_read(g, "journal")
    if not user:
        return False
    records = [json.loads(line, object_pairs_hook=case.unique) for line in user.splitlines()]
    update = [v for v in records if v.get("app_id") == case.APP and v.get("action") == "update"]
    if not case.journal_record(update, "new"):
        return False
    for r in (item for item in rows if item["state"] == "succeeded"):
        matched = [v for v in records if all(v.get(k) == r[k] for k in ("provider", "app_id", "action", "request_id"))]
        if len(matched) != 1 or matched[0].get("state") != "succeeded" or matched[0].get("ok") is not True:
            return False
    return True


def acceptable(phase, row):
    data = row.get("guest", {})
    if not (row["events"] == list(case.STEPS[phase]) and data.get("outcome") == "done"
            and FLAGS(row, "readonly_input", "marker", "exact_packages", "dpkg_verified", "policy_unchanged",
                      "files_verified", "root_journal", "fixture_unchanged", "profile_consistent", "empty_greeter_verified")
            and FLAGS(data, "input_verified", "media_readonly", "exact_provider", "audit_clean", "marker_retained",
                      "staging_clean", "no_capture_device", "ancestors_verified", "launch_chain", "scripts_verified")
            and data.get("offline") is (phase != "new") and not data.get("unplanned_process", True)
            and row["network"] == ("restricted" if phase == "new" else "none")):
        return False
    if phase in ("cancel", "reopen"):
        if row.get("submitted") or data.get("authenticated") or data.get("request_bound"):
            return False
    elif not (row.get("submitted") is True and FLAGS(data, "authenticated", "package_readback", "store_journal")):
        return False
    if phase in ("new", "cancel") and not (
            FLAGS(data, "updates_page", "desk_row_selected", "localized_card", "update_clicked", "vendor_notice")
            and data.get("install_clicked") is False):
        return False
    if phase == "cancel":
        return row["no_write"] is True and FLAGS(data, "cancelled", "declined_no_write")
    if phase in case.OPEN:
        if not (common.window_evidence(data) and FLAGS(data, "single_visible_entry", "window_title_exact", "window_elf",
                 "ordinary_owner", "stable_exit", "exited_after_close", "window_closed") and data.get("close_remaining") == 0
                 and 0 <= data.get("title_id", -1) < len(guest.TITLES)
                 and data.get("cold_reopen") is (phase == "reopen") and data.get("descendant_unsafe") is False
                 and all(data.get(k) == 0 for k in ("descendants_without_exe", "descendants_unreadable", "renderer_unreadable"))):
            return False
        if data.get("no_renderer_observed") is True:
            if (data.get("sandbox_observed") is not False or data.get("renderer_restricted") is not False
                    or any(data.get(k, -1) != 0 for k in ("renderer_comm", "renderer_count", "webkit_count"))):
                return False
        elif not common.renderer_evidence(data):
            return False
        if phase == "reopen":
            return FLAGS(data, "open_clicked", "desk_title_seen", "desk_result_seen")
        return (data.get("apt_actions") == 2 and FLAGS(data, "desktop_activated", "apt_only_target", "preview_matches",
                "approval_exact", "ui_plan_matches", "request_digest", "uid_verified", "state_matches", "cached_stage")
                and row["disk"]["store_results"] == [dict(state="installed", pkg_match=True, version_match=False)]
                and row.get("installed") == [case.ARCHIVES["old"][0], "amd64"]
                and row["disk"].get("dpkg_target") == dict(amd64=True, healthy=True, version_matches=True, state="installed")
                and row.get("version_masked_in_store") is True)
    if not data.get("request_bound"):
        return False
    if phase == "remove":
        return data.get("apt_actions") == 1 and FLAGS(data, "removed", "catalog_hit", "apt_only_target")
    return (phase == "new" and FLAGS(row, "enabled_after_claim", "link_down", "version_masked_in_store")
            and row.get("installed") == [case.ARCHIVES["new"][0], "amd64"]
            and row["disk"].get("dpkg_target") == dict(amd64=True, healthy=True, version_matches=True, state="installed")
            and row.get("receipt") == list(case.RECEIPT) and case.transfers(row.get("transfers"))
            and FLAGS(data, "disconnected", "version_changed", "no_app_while_downloading", "rx_covers_object")
            and data.get("guest_rx_mib", -1) >= case.ARCHIVES["new"][1] // 1024**2)


def inspect(vm, phase, done):
    row, plan = vm.report[phase], vm.plan
    label = case.installed(phase)
    with appliance(vm, True) as (g, _):
        path = str(base.result(phase))
        if (g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == vm.user_id
                and g.statns(path)["st_nlink"] == 1 and 2 < g.filesize(path) < 8192):
            row["guest"] = lab.lab.checked(json.loads(g.read_file(path), object_pairs_hook=case.unique))
        raw = g.read_file(common.DPKG)
        actual = DEPS["inventory"](raw)
        expected, actions = desk.expectations(vm.initial, plan, phase)
        row.update(exact_packages=actual == expected, installed_set_sha256=DEPS["fingerprint"](actual),
                   dpkg_verified=desk.actions_exact(evidence.appended(g, vm.logs, "dpkg"), actions))
        if row["dpkg_verified"]:
            row["dpkg_actions"] = actions
        if row["exact_packages"]:
            row["installed"] = expected.get(case.PKG)
        row["disk"] = evidence.diagnose(g, vm.logs, dict(plan, old=plan[label or "new"]), raw)
        vm.logs = evidence.snapshot(g)
        row["checks"] = files(g, plan, phase)
        row["files_verified"] = all(row["checks"].values()) and not row["disk"]["root_staging_left"]
        shared.policies(g, vm, row)
        row["root_journal"] = journal(g, vm, phase)
        if phase in ("old", "new"):
            row["version_masked_in_store"] = row["root_journal"]
        current = profile(g, vm)
        row["profile_files"] = len(current)
        row["profile_consistent"] = current == vm.before
        if phase in case.OPEN:
            row["profile_consistent"] = not vm.before or bool(current.keys() & vm.before.keys())
            vm.before = current
            data = row.get("guest", {})
            if data.get("window_title_exact") and 0 <= data.get("title_id", -1) < len(guest.TITLES):
                row["observed_title"] = guest.TITLES[data["title_id"]]
            row["normal_exit"] = FLAGS(data, "stable_exit", "window_closed", "exited_after_close")
        else:
            row["profile_preserved"] = bool(current) and current == vm.before
        row["operation_verified"] = bool(done and acceptable(phase, row))
        if phase == "new" and row["operation_verified"]:
            row["verified_download_sha256"] = plan["new"]["sha256"]
        save(vm, phase + "-readback")
        require(row["operation_verified"], "incomplete evidence")


def conclude(report):
    report["profile_preserved"] = all(report[p].get("profile_preserved") is True for p in ("cancel", "new", "remove"))
    report["store_transaction_verified"] = report["new"]["operation_verified"]
    report["normal_exit"] = all(report[p]["normal_exit"] for p in case.OPEN)
    report["passed"] = report["update_verified"] = bool(
        report["profile_preserved"] and report["normal_exit"]
        and all(report[p]["operation_verified"] for p in case.STEPS))
    return "verified" if report["passed"] else "partial"


def main(folder):
    case.gate()
    require(lab.ci() and re.fullmatch("[a-f0-9]{40}", os.environ["GITHUB_SHA"]) and folder.is_dir()
            and folder.resolve() == folder and not os.path.lexists(folder / "meeting-report.json"), "CI only")
    plan = case.plan(case.read(folder / "pair.json"))
    import run
    import owner_probe
    from update_gui import ocr
    media = folder / "media"
    iso = run.verified_iso(media)
    build = desk.tx.read(media / "build.json")
    report = lab.vendor.candidate(case.IMAGE, build, os.environ["CANDIDATE_SHA"], case.APP)
    require(build["build_id"] == case.BUILD and tuple(report["origins"]) == case.HOSTS
            and report["package_sha256"] == plan["new"]["sha256"], "candidate")
    medium = folder / "source.iso"
    stamp = folder / "media.sha256"
    require(medium.resolve() == medium and medium.is_file() and medium.stat().st_nlink == 1
            and plan["old"]["size"] < medium.stat().st_size < plan["old"]["size"] + 2*1024**2
            and stamp.resolve() == stamp and stamp.is_file() and stamp.stat().st_size <= 65
            and desk.tx.digest(medium) == stamp.read_text().strip(), "medium")
    report.update(mode="upgrade", qa_source=os.environ["GITHUB_SHA"], qa_run=os.environ["GITHUB_RUN_ID"],
                  release_hold=True, release_approved=False, update_verified=False, new_application_count=0,
                  publisher_signature_verified=False, business_features_tested=False, capture_device_attached=False,
                  agreement_accepted=False, old_static_run=52717609201, prior_new_install_run=52712638119,
                  pair_sha256=case.REVIEWED_PAIR_SHA256, manifest=plan["pair"], paths=case.PATHS,
                  store_action="update", egress="single Tencent CDN TLS stream after claim; all other boots no NIC",
                  old_entry="Ming Store local DEB then GIO desktop", new_entry="Ming Store update, cold Store open")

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

    require(common.available_mib() >= 4864, "memory")
    scope = SimpleNamespace(HOSTS=case.HOSTS, MEDIA=lab.scope.MEDIA, REVIEWS={case.APP: case.REVIEWED_PAIR_SHA256})
    transport = SimpleNamespace(**{k: relay[k] for k in ("HOSTS", "public_address", "address", "LABELS")})
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as tmp:
        work = Path(tmp)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", out / "build.json")
        vm = PrivateVM(work, out, "bios", 4096)
        vm.vendor_check = case.APP
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report, vm.plan, vm.medium, vm.cache = report, plan, medium, None
        vm.source = shared.ROOT / "pinned-store-source"
        vm.report_path = folder / "meeting-report.json"
        vm.permit, vm.pending, vm.stats = [work / ("vendor-access" + v) for v in ("", ".pending", ".stats")]
        try:
            save(vm, "clean-install")
            # Replace only test harness dispatch in this Python process. No
            # replacement catalog, updater, package manager or authorization code.
            with patch.multiple(lab, HERE=HERE, guest=guest, PHASES=tuple(case.STEPS), scope=scope, https_relay=transport,
                                DMI="type=1,manufacturer=QEMU,product=" + case.PRODUCT + ",version="), \
                    patch.multiple(shared, cases=case, prepare=prepare, inspect=inspect, conclude=conclude), \
                    patch.object(lab.lab, "records", guarded_records), patch.object(lab.vendor, "exercise_vendor", shared.exercise):
                run.exercise(vm, iso, 1)
            require(report["passed"], "incomplete")
        finally:
            vm.permit.unlink(missing_ok=True)
            vm.pending.unlink(missing_ok=True)
            vm.stop()
            save(vm, report["stage"])


if __name__ == "__main__":
    try:
        case.require(len(sys.argv) == 2)
        main(Path(sys.argv[1]))
    except Exception as exc:
        # Only test file locations for this run. Never print exceptions,
        # subprocess arguments, account input, HOME contents or remote URLs.
        frames = []
        item = exc.__traceback__
        while item is not None:
            path = Path(item.tb_frame.f_code.co_filename)
            if path.parent in (HERE, QA / "lark27", QA / "daily-upgrade27", QA / "desktop-store27",
                               QA.parent / "vm27") and re.fullmatch("[a-z0-9_]+[.]py", path.name):
                frames.append(path.name + "-" + str(item.tb_lineno))
            item = item.tb_next
        print("Meeting trial held:", type(exc).__name__, *frames, flush=True)
        raise SystemExit(1) from None
