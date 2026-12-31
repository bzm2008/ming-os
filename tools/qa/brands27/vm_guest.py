"""Unprivileged, offline brand session. Never click, type into or capture a vendor window."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import domestic_guest as base
if HERE != base.ROOT:
    sys.path.insert(0, str(HERE.parent / "wps27"))
import picker
if (HERE / "ecology_tray_exit.py").is_file():
    import ecology_tray_exit as tray
else:
    tray = None

require = base.require
ENTRY_SCRIPT = base.ROOT / "vm_guest.py"
ORIGINAL_MATCH = base.matching_request
ORIGINAL_RESULT = base.result
CACHE = base.HOME / ".cache/ming-os/store/local-deb"
PRIVATE = "ming-local-deb-private"


def private_stage(normal):
    return normal.parents[2] / PRIVATE
APPROVAL = Path("/usr/local/lib/ming-os/ming_apt_plan.py")
BRANDS = {"workbuddy", "dingtalk", "wps", "feishu"}
REFUSALS = ("missing", "conflict", "dpkg_broken", "identity", "protected", "untrusted", "architecture",
            "unavailable", "timeout", "remove", "busy", "held", "upgrade", "invalid_target")


# Diagnostics for the first rejected WPS process only. These names are part
# of the host/guest allowlist; never derive keys from the observed arguments.
WPS_MARKERS = (("no_sandbox", b"--no-sandbox"),
               ("no_seccomp", b"--disable-seccomp-filter-sandbox"),
               ("no_setuid", b"--disable-setuid-sandbox"))
WPS_ROLES = {b"renderer": "renderer", b"zygote": "zygote", b"gpu-process": "gpu",
             b"utility": "utility"}
WPS_FLAGS = (tuple("wps_hit_" + kind + "_" + form for kind, _ in WPS_MARKERS
                   for form in ("argv", "flat", "substring"))
             + tuple("wps_hit_role_" + role for role in
                     ("main_candidate", "renderer", "zygote", "gpu", "utility", "other", "unknown"))
             + ("wps_hit_flat_role", "wps_hit_prior_window", "wps_hit_status_readable",
                "wps_hit_nnp", "wps_hit_incomplete"))


PROTECTED = "wps_protected_remove"
PROTECTED_FLAGS = ("wps_namespace_checked", "wps_source_checked", "wps_version_checked",
                   "wps_default_cancel", "wps_dialog_dismissed", "wps_cancel_unchanged",
                   "wps_explicit_remove", "wps_version_request", "wps_remove_ui",
                   "wps_cancel_required", "wps_check_failed")
# A terminal, matching error is different from an operation still in
# progress. Avoid timing out after the UI already reported a refusal.
REMOVE_MESSAGES = {
    "WPS 资料目录无法安全隔离": "wps-state-refused",
    "WPS 资料目录在操作期间发生变化": "wps-state-changed",
    "个人目录或进程隔离不可用": "wps-isolation",
    "无法锁定软件包数据库": "wps-busy",
    "未通过保护检查": "wps-identity",
    "卸载计划未通过单包检查": "wps-simulation",
    "WPS 卸载时遇到只读目录": "wps-readonly",
    "WPS 卸载时资源正被占用": "wps-mount-busy",
    "WPS 卸载时权限受限": "wps-denied",
    "WPS 卸载时磁盘空间不足": "wps-space",
    "WPS 卸载时缺少文件或组件": "wps-missing",
    "WPS 卸载准备脚本未完成": "wps-prerm",
    "WPS 卸载收尾脚本未完成": "wps-postrm",
    "WPS 卸载时存在依赖冲突": "wps-dependencies",
}
DEPLOY = "wps_install_remove_only"
DEPLOY_BUILD = "2700-release-3f820701a94f-20261230T033054Z"
DEPLOY_MARK = base.ROOT / "wps-deployment"
DEPLOY_FLAGS = ("deployment_only", "deployment_entry_only", "deployment_warning", "deployment_service",
                "deployment_process", "deployment_checked", "deployment_cold_state", "deployment_apt_remove",
                "deployment_installed_tab", "deployment_card", "deployment_detail", "deployment_remove_button",
                "deployment_exact_version", "deployment_version_bound", "deployment_data_preserving",
                "deployment_remove_submitted", "deployment_no_mutation")


def configure():
    # Extend only the QA fixture. No modifications to the Store, desktop or policy.
    base.PHASES = ("old", "retry", "reopen", "remove")
    base.FLAGS += picker.FLAGS + WPS_FLAGS + DEPLOY_FLAGS + PROTECTED_FLAGS
    base.ERRORS += tuple(REMOVE_MESSAGES.values())
    base.ERRORS += ("protected-removal-boundary", "wps-precheck", "wps-remove-failed")
    base.ERRORS += ("deployment-boundary", "deployment-activity", "deployment-review-timeout")
    base.COUNTS += ("wps_hit_seccomp_mode",)
    base.ERRORS += picker.ERRORS
    base.ERRORS += ("runtime-full", "preview", "auto-started", "wrapper", "active-window", "file-changed",
                    "package-state", "package-audit", "staging-residue", "wrong-stage")
    base.FLAGS += ("alias_verified", "libgcc_s1_installed", "libgcc1_provided", "pulse_tools_installed")
    base.FLAGS += tuple("preview_" + k for k in REFUSALS)
    base.FLAGS += ("ui_plan_matches", "ui_retry", "ui_reread", "ui_warning", "ui_done",
                   "ui_offline", "ui_disk_short", "ui_launcher_warning", "ui_refresh_warning",
                   "ui_changed", "ui_dependency_failure", "ui_auth_failure", "ui_review_rejected", "ui_pending",
                   "relay_active", "mount_active", "staging_clean", "cached_stage", "approval_exact", "request_digest", "uid_verified",
                   "state_matches", "auto_window", "runtime_stage_clean", "cache_stage_clean",
                   "helper_setuid_root", "helper_root_owned", "process_started_early", "preview_matches",
                   "exit_after_extended_wait", "descendant_unsafe", "removal_entry_verified",
                   "window_closed", "launcher_wrapper", "observed_runtime_error",
                   "unplanned_process", "owner_executable", "sandbox_observed")
    base.COUNTS += ("runtime_free_mib", "disk_free_mib", "helper_modes",
                    "renderer_comm", "renderer_flattened", "renderer_zygotes", "renderer_gpu", "renderer_utility",
                    "descendants_without_exe", "descendants_unreadable", "hidden_renderers", "hidden_nnp",
                    "hidden_filtered", "hidden_comm", "hidden_unknown", "auto_process_count", "remaining_at_nine",
                    "webkit_count", "webkit_filtered", "webkit_nnp", "close_remaining")
    if tray is not None:
        base.FLAGS += tray.FLAGS
        base.COUNTS += tray.COUNTS
    base.ELECTRON = {"workbuddy"}
    base.WEBKIT = BRANDS - base.ELECTRON


def approved_name(stem, legacy, approval):
    return bool(re.fullmatch("[a-f0-9]{32}", stem) if legacy else
                re.fullmatch("[a-f0-9]{64}", approval) and re.fullmatch("[a-f0-9]{32}-" + approval, stem))


def stamp(path):
    s = path.lstat()
    return (s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_uid, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def matching_request(plan, phase):
    if phase == "remove":
        matched = ORIGINAL_MATCH(plan, phase)
        if matched and plan.get(PROTECTED):
            proof()
            require(base.data.get("wps_explicit_remove") is True, "protected-removal-boundary")
            base.data["wps_version_request"] = True
        return matched
    uid = os.getuid()
    runtime = Path("/run/user") / str(uid)
    require(os.environ.get("XDG_RUNTIME_DIR") == str(runtime), "request")
    folders = [runtime / "ming-os/store/local-deb"]
    if not plan["legacy"]:
        folders.extend((CACHE, private_stage(CACHE),runtime / PRIVATE))
    paths = [item for folder in folders for item in folder.glob("*.deb")]
    if len(paths) != 1:
        return False
    path, = paths
    if not (path.resolve() == path and path.is_file() and path.stat().st_uid == uid
            and path.stat().st_nlink == 1 and path.stat().st_mode & 0o7777 == 0o600
            and path.parent.stat().st_uid == uid and not path.parent.stat().st_mode & 0o077
            and approved_name(path.stem, plan["legacy"], plan.get("approval", ""))
            and base.owned_pkexec([base.INSTALLER, "install", path])):
        return False
    location = (path, stamp(path))
    if "approved_file" not in plan:
        require(base.verify_file(path, plan["old"]) and location[1] == stamp(path), "file-changed")
        if not plan["legacy"] and plan["old"]["size"] > 96 * 1024**2:
            require(path.parent in (CACHE, private_stage(CACHE)), "wrong-stage")
        plan["approved_file"] = location
        base.data.update(request_digest=True, cached_stage=path.parent in (CACHE,private_stage(CACHE)), uid_verified=True)
    require(plan["approved_file"] == location, "file-changed")
    return True


def staging(data):
    runtime = Path(os.environ["XDG_RUNTIME_DIR"]) / "ming-os/store/local-deb"
    for key, directory in (("runtime_stage_clean", runtime), ("cache_stage_clean", CACHE)):
        data[key] = all(not os.path.lexists(d) or (d.is_dir() and d.resolve() == d
                        and d.stat().st_uid == os.getuid() and not d.stat().st_mode & 0o077
                        and not any(p.name.endswith(".deb") for p in d.iterdir()))
                        for d in (directory,private_stage(directory)))
    data["staging_clean"] = data["runtime_stage_clean"] and data["cache_stage_clean"]


def approved_catalog(plan):
    # Consult the exact installed provider. Some release builds bind a raw
    # website-only entry to a digest only after the publisher review passes.
    if plan["legacy"] or plan["app"] not in ("workbuddy", "dingtalk", "feishu"):
        return None
    core = runpy.run_path("/usr/local/lib/ming-os/ming-store-core.py")
    if not core.get("_approved_brand", lambda _: False)(plan["app"]):
        return None
    item = core["VendorOfficialProvider"]().get(plan["app"])
    require(core["matches_brand_deb"](plan["app"], item) and base.reviewed_removal_entry(item, plan)
            and not item.get("requires_remote_service_consent") and item["download_size"] == plan["old"]["size"]
            and item["desktop_sha256"] == plan["old"]["payload"]["desktop"]["sha256"], "bad-catalog")
    return item


def plan_matches(receipt, plan):
    primary = receipt["primary"]
    rows = {r["package"]: r for r in plan.get("dependencies", [])}
    return (receipt["ok"] is True and receipt["download_bytes"] == 0 and receipt["needs_network"] is False
            and primary["name"] == plan["package"] and primary["architecture"] == "amd64"
            and primary["version"] == plan["old"]["version"] and primary["sha256"] == plan["old"]["sha256"]
            and primary["archive_bytes"] == plan["old"]["size"]
            and len(receipt["dependencies"]) == len(rows)
            and {r["name"] for r in receipt["dependencies"]} == set(rows)
            and all(r["cached"] is True and all(r[k] == rows[r["name"]][k]
                    for k in ("version", "sha256", "architecture")) for r in receipt["dependencies"])
            and bool(re.fullmatch("[a-f0-9]{64}", receipt["digest"])))


def preflight_version(plan, phase, *, after_update=False):
    if after_update:
        # The separate daily upgrade lab retains *only* old.deb on read-only
        # media, but the installed binary must now match the audited successor.
        require(phase == "remove" and plan["app"] in ("marktext", "motrix")
                and plan["app"] == plan["package"] and not plan["legacy"]
                and plan["old"]["version"] != plan["new"]["version"]
                and base.reviewed_removal_entry(plan["vendor"], plan), "bad-catalog")
        return plan["new"]["version"]
    return plan["old"]["version"]


def preflight(data, plan, phase, *, after_update=False):
    check = base.check
    media = check["run"]("findmnt", "-rn", "-M", str(base.MEDIA), "-o", "FSTYPE,OPTIONS").split()
    require(len(media) == 2 and media[0] == "iso9660"
            and {"ro", "nosuid", "nodev", "noexec"} <= set(media[1].split(",")), "media")
    file = base.MEDIA / "old.deb"
    require(base.verify_file(file, plan["old"]), "media")
    data.update(media_readonly=True, offline=True, input_verified=True,
                runtime_free_mib=shutil.disk_usage(os.environ["XDG_RUNTIME_DIR"]).free // 1024**2,
                disk_free_mib=min(100000, shutil.disk_usage("/").free // 1024**2))
    pkg = plan["package"]
    version = preflight_version(plan, phase, after_update=after_update)
    expected = (dict(installed=True, architecture="amd64", version=version)
                if phase != "old" else dict(installed=False))
    require(check["package_state"](pkg) == expected and not check["run"]("dpkg", "--audit")
            and not base.owner["focused_agent"](), "not-clean")
    if plan["app"] == "feishu":
        require(not plan["legacy"] and plan.get("project_pin_checked") is True, "identity")
        data["libgcc_s1_installed"] = check["package_state"]("libgcc-s1")["installed"]
        data["pulse_tools_installed"] = check["package_state"]("pulseaudio-utils")["installed"]
        provides = check["run"]("dpkg-query", "-W", "-f=${Provides}", "libgcc-s1", allowed=(0, 1))
        data["libgcc1_provided"] = any(row.strip().split(" ")[0] == "libgcc1" for row in provides.split(","))
    data["unplanned_process"] = bool(check["vendor_processes"](plan["app"]))
    require(not data["unplanned_process"], "auto-started")
    staging(data)
    require(data["staging_clean"], "staging-residue")
    if phase == "reopen":
        data["removal_entry_verified"] = bool(approved_catalog(plan))
        return
    removing = phase == "remove"
    if removing:
        selected = [i for i in json.loads(Path(base.CATALOG).read_bytes())["applications"]
                    if i["app_id"] == plan["app"]]
        require(len(selected) == 1, "bad-catalog")
        item = approved_catalog(plan) or selected[0]
        require(base.reviewed_removal_entry(item, plan), "bad-catalog")
        data["removal_entry_verified"] = True
        plan["name"] = item["name"]
        data["catalog_hit"] = True
    rows = [] if removing else plan.get("dependencies", [])
    if rows:
        base.cache_preflight(data, rows)
    args = (["--no-auto-remove", "remove", pkg] if removing else
            ["--no-remove", "--no-install-recommends", "install", str(file)])
    sim = subprocess.run(["/usr/bin/apt-get", "-s", "--no-download", *args], timeout=30,
                         env=dict(os.environ, LC_ALL="C"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         universal_newlines=True, errors="replace")
    data["apt_actions"] = len(re.findall(r"^(?:Inst|Remv|Purg|Conf) ", sim.stdout, re.M))
    data["mentioned_libraries"] = [lib for lib in base.LIBS if lib in set(re.findall(r"[\w.+-]+", sim.stdout))]
    require(sim.returncode == 0, base.apt_error(sim.stdout))
    if rows:
        expected = {row["package"]: row["version"] for row in rows}
        expected[pkg] = version
        require(base.cache_plan(sim.stdout, expected), "apt-plan")
        data.update(apt_only_target=False, dependency_plan_exact=True)
    else:
        require(base.apt_plan(sim.stdout, pkg, version, removing), "apt-plan")
        data["apt_only_target"] = True
    if not plan["legacy"] and not removing:
        receipt = runpy.run_path(str(APPROVAL))["preview"](file, pkg, version, local=True)
        if receipt.get("code") in REFUSALS:
            data["preview_" + receipt["code"]] = True
        data["preview_matches"] = bool(receipt.get("ok")) and plan_matches(receipt, plan)
        require(data["preview_matches"], "preview")
        plan["approval"] = hashlib.sha256((receipt["digest"] + ":" + str(receipt["download_bytes"])).encode("ascii")).hexdigest()
        policy = runpy.run_path(str(APPROVAL.with_name("ming_install_review.py")))
        plan["summary"] = policy["summary"](receipt)
        plan["details"] = policy["detail_lines"](receipt)
        data["approval_exact"] = True


def secure(path, owned, package):
    return (str(path) in owned and path.resolve() == path and path.is_file()
            and path.stat().st_uid == path.stat().st_gid == 0 and not path.stat().st_mode & 0o7022
            and all(p.stat().st_uid == 0 and not p.stat().st_mode & 0o022 for p in path.parents)
            and base.single_owner(path, package))


def entry(plan, owned, data):
    package = plan["package"]
    payload = plan["old"]["payload"]
    desktop = Path("/usr/share/applications") / plan["desktop"]
    program = Path(plan["executable"])
    require(secure(desktop, owned, package) and base.payload_matches(desktop, payload["desktop"])
            and not any(os.path.lexists(root / plan["desktop"]) for root in
                        [Path("/usr/local/share/applications"), base.HOME / ".local/share/applications"]), "desktop-owner")
    require(str(program) in owned and base.single_owner(program, package)
            and program.lstat().st_uid == 0 and os.access(program, os.X_OK)
            and secure(program.resolve(), owned, package)
            and base.payload_matches(program.resolve(), payload["program"]), "binary-owner")
    if plan["app"] == "feishu":
        main = Path("/opt/bytedance/feishu/feishu")
        require(program.is_symlink() and os.readlink(program) == "/opt/bytedance/feishu/bytedance-feishu"
                and secure(main, owned, package) and base.payload_matches(main, payload["main"]), "binary-path")
        data["alias_verified"] = True
    data["launcher_wrapper"] = payload["program"]["wrapper"]
    require(not payload["program"]["unsafe"], "wrapper")
    info = base.Gio.DesktopAppInfo.new(plan["desktop"])
    require(info and info.get_filename() == str(desktop) and info.should_show()
            and not info.get_boolean("DBusActivatable") and info.get_commandline() == plan["command"]
            and info.get_executable() == str(program)
            and not base.diagnostics["unsafe_flags"](info.get_commandline().encode()), "desktop-command")
    data.update(entry_verified=True, helper_modes=sum(bool(Path(p).stat().st_mode & 0o6000)
                for p in owned if Path(p).is_file() and not Path(p).is_symlink()))
    helper = program.parent / "chrome-sandbox"
    if str(helper) in owned and helper.is_file() and helper.resolve() == helper:
        mode = helper.stat()
        data.update(helper_root_owned=mode.st_uid == mode.st_gid == 0,
                    helper_setuid_root=mode.st_uid == 0 and bool(mode.st_mode & 0o4000))
    return info


def descendant_restrictions(pids):
    # An unreadable /proc/PID/exe is a diagnostic, never proof of package
    # ownership. Do not request privileges or export command lines or PIDs.
    out = dict(descendants_without_exe=0, descendants_unreadable=0, hidden_renderers=0,
               hidden_filtered=0, hidden_nnp=0, hidden_comm=0, hidden_unknown=0, descendant_unsafe=False)
    seen = set(pids)
    pending = set(pids)
    for _ in range(6):
        children = set()
        for pid in pending:
            for path in Path(f"/proc/{pid}/task").glob("*/children"):
                try:
                    children.update(map(int, path.read_text().split()))
                except OSError:
                    continue
        pending = children - seen
        seen.update(pending)
        require(len(seen) <= 512, "process")
        if not pending:
            break
        for pid in pending:
            root = Path("/proc") / str(pid)
            try:
                status = dict(line.split(":", 1) for line in (root / "status").read_text().splitlines() if ":" in line)
                if set(status["Uid"].split()) != {str(os.getuid())} or status["State"].strip().startswith("Z"):
                    continue
                try:
                    os.readlink(root / "exe")
                    continue
                except PermissionError:
                    out["descendants_without_exe"] += 1
                args = (root / "cmdline").read_bytes()
                out["descendant_unsafe"] |= bool(base.diagnostics["unsafe_flags"](args))
                out["hidden_comm"] += int(status["Name"].strip().lower() == "crrenderermain")
                if b"--type=renderer" in re.split(rb"[\x00 \t]+", args):
                    out["hidden_renderers"] += 1
                    out["hidden_filtered"] += int(status.get("Seccomp", "").strip() == "2")
                    out["hidden_nnp"] += int(status.get("NoNewPrivs", "").strip() == "1")
                else:
                    out["hidden_unknown"] += 1
            except (OSError, UnicodeError, KeyError):
                out["descendants_unreadable"] += 1
    return out


def renderer(data, pids):
    info = base.driver["renderer_status"](pids, details=True)
    counters = info["process_diagnostics"]
    data.update(renderer_count=info["renderer_count"], filtered=counters["filtered"],
                no_new_privs=counters["no_new_privs"], renderer_unreadable=counters["unreadable"])
    data.update(renderer_comm=counters["renderer_comm"], renderer_flattened=counters["flattened"],
                renderer_zygotes=counters["zygote"], renderer_utility=counters["utility"],
                renderer_gpu=counters["gpu"])
    data.update(descendant_restrictions(pids))
    require(not data["descendant_unsafe"], "sandbox-disabled")
    web = base.status_counts(pids, "wps")  # descendant WebKitGTK helpers, even outside the vendor tree
    data.update(webkit_count=web["renderer_count"], webkit_filtered=web["filtered"], webkit_nnp=web["no_new_privs"])
    data["sandbox_observed"] = bool(info["renderer_count"] or web["renderer_count"])
    data["renderer_restricted"] = bool(data["sandbox_observed"] and not counters["disabled"]
        and not data["descendants_without_exe"] and not data["descendants_unreadable"]
        and not counters["unreadable"] and counters["renderer_comm"] <= info["renderer_count"]
        and (not info["renderer_count"] or info["renderer_restricted"])
        and (not web["renderer_count"] or web["renderer_restricted"]))


def wps_hit_arguments(raw, main_candidate):
    """Report only fixed boolean categories. Diagnostic shape never decides safety."""
    # Preserve NUL boundaries. A whitespace token inside one argument is
    # weaker evidence than an actual argv element, even in a rewritten title.
    if len(raw) > 2 * 1024**2 or raw.count(b"\0") > 16384:
        return {"wps_hit_incomplete": True, "wps_hit_role_unknown": True}
    argv = set(raw.split(b"\0"))
    tokens = set(re.findall(rb"(?:^|[\0 \t])(--[^\0 \t]+)", raw))
    out = {}
    for kind, flag in WPS_MARKERS:
        if flag in raw:
            form = "argv" if flag in argv else "flat" if flag in tokens else "substring"
            out["wps_hit_" + kind + "_" + form] = True
    roles = {token for token in tokens if token.startswith(b"--type=")}
    role = "unknown"
    if len(roles) == 1:
        token, = roles
        if token != b"--type=":
            role = WPS_ROLES.get(token[7:], "other")
        out["wps_hit_flat_role"] = token not in argv
    elif not roles and main_candidate:
        # WPS uses a wrapper. A matching owned executable basename alone
        # cannot prove that this is the application's main process.
        role = "main_candidate"
    out["wps_hit_role_" + role] = True
    return out


def wps_hit_status(path):
    # No second argv read, environment or process discovery. On exit, UID
    # mismatch or missing fields, leave the corresponding measures unknown.
    out = {"wps_hit_status_readable": False}
    try:
        with path.open("rb") as stream:
            status = stream.read(65537)
    except OSError:
        return out
    if len(status) > 65536:
        return out
    fields = {k: v.strip() for k, _, v in (line.partition(b":") for line in status.splitlines())
              if k in (b"Uid", b"State", b"Seccomp", b"NoNewPrivs")}
    if (fields.get(b"Uid", b"").split() != [str(os.getuid()).encode()] * 4
            or fields.get(b"State", b"Z").startswith((b"Z", b"X"))):
        return out
    out["wps_hit_status_readable"] = True
    if fields.get(b"Seccomp") in (b"0", b"1", b"2"):
        out["wps_hit_seccomp_mode"] = int(fields[b"Seccomp"])
    if fields.get(b"NoNewPrivs") in (b"0", b"1"):
        out["wps_hit_nnp"] = fields[b"NoNewPrivs"] == b"1"
    return out


def launch(data, plan):
    require(DEPLOY not in plan and PROTECTED not in plan, "deployment-boundary")
    app = plan["app"]
    staging(data)
    require(data["staging_clean"], "staging-residue")
    owned = set(base.check["run"]("dpkg-query", "-L", plan["package"]).splitlines())
    info = entry(plan, owned, data)
    require(not base.owner["focused_agent"]() and not base.check["vendor_processes"](app), "auto-started")
    start = time.monotonic()
    require(info.launch([], None), "process")
    stable = None
    while time.monotonic() - start < 55:
        time.sleep(.45)
        pids = base.check["vendor_processes"](app)
        data["process_count"] = max(data.get("process_count", 0), len(pids))
        require(not base.owner["focused_agent"](), "agent")
        for pid in pids:
            try:
                raw = Path(f"/proc/{pid}/cmdline").read_bytes()
            except FileNotFoundError:
                continue
            unsafe = base.diagnostics["unsafe_flags"](raw)
            if unsafe and app == "wps":
                # Do not wait for the next window or inspect another process.
                # window_ms is set only by an earlier package-owned sample.
                data["wps_hit_prior_window"] = "window_ms" in data
                try:
                    main_candidate = pids[pid] in owned and Path(pids[pid]).name == "wps"
                    data.update(wps_hit_arguments(raw, main_candidate))
                    data.update(wps_hit_status(Path(f"/proc/{pid}/status")))
                except Exception:
                    # A diagnostic error must never turn a hit into a pass.
                    data["wps_hit_incomplete"] = True
            del raw
            require(not unsafe, "sandbox-disabled")
        sample = base.driver["window"](app, owned)
        if not sample or int(sample[0]) not in pids:
            stable = None
            continue
        if stable != sample[:2]:
            stable = sample[:2]
            since = time.monotonic()
            data["window_ms"] = int((since-start)*1000)
            continue
        if time.monotonic() - since < 5:
            continue
        pid, wid, size = sample
        exe = Path(pids[int(pid)])
        require(secure(exe, owned, plan["package"]) and
                (data["launcher_wrapper"] or exe == Path(plan["executable"]).resolve()), "process")
        data.update(owner_executable=True, window_stable=True, width=size[0], height=size[1], sandbox_disabled=False)
        renderer(data, pids)
        require(base.check["run"]("xdotool", "getwindowpid", wid) == pid, "process")
        quit_check = None
        if plan.get("ecology_tray_quit") is True:
            require(tray is not None, "identity")
            try:
                quit_check = tray.Quit(base, plan, owned, int(pid), pids)
            except Exception:
                data["tray_quit_requested"] = True
                data["tray_quit_reason"] = tray.FAILURES.index("identity")
        # WM_DELETE_WINDOW only. Never click a login, agreement or confirmation.
        base.check["run"]("wmctrl", "-i", "-c", wid)
        data["exited_after_close"] = bool(base.driver["wait_for"](lambda: not base.check["vendor_processes"](app), 9))
        data["remaining_at_nine"] = len(base.check["vendor_processes"](app))
        if data["remaining_at_nine"]:
            data["exit_after_extended_wait"] = bool(base.driver["wait_for"](
                lambda: not base.check["vendor_processes"](app), 11))
        data["window_closed"] = base.driver["window"](app, owned) is None
        data["close_remaining"] = len(base.check["vendor_processes"](app))
        if quit_check is not None:
            # Keep ordinary close and renderer results unchanged. Only an
            # audited, package-owned, same-brand Quit may follow WM close.
            quit_check.run()
        base.mark("launched")
        return
    raise RuntimeError("no-window")


def visible_result(main):
    tags = base.ui["labels"](main)
    text = "\n".join(tags)
    return dict(ui_done=bool(base.ui["button"](main, "完成")),
                ui_retry=bool(base.ui["button"](main, "重试安装")),
                ui_reread=bool(base.ui["button"](main, "重新读取")),
                ui_review_rejected=bool(base.ui["button"](main, "重新检查")),
                ui_launcher_warning="没有可验证的图形启动器" in text,
                ui_pending="已写入磁盘，安装尚未完成" in text,
                ui_refresh_warning="桌面刷新失败" in text,
                ui_offline=any(v in text for v in ("需要联网下载", "依赖包下载未完成")),
                ui_disk_short="空间不足" in text or "没有足够的临时空间" in text,
                ui_changed="已变化" in text, ui_dependency_failure="无法满足软件包依赖" in text,
                ui_auth_failure="授权被取消" in text or "授权未完成" in text)


class Session(base.Session):
    def review(self, main):
        widget = super().review(main)
        if base.plan["legacy"] or base.phase == "remove":
            return widget
        result = visible_result(main)
        if result["ui_review_rejected"] or result["ui_reread"]:
            base.data.update(result)
            raise RuntimeError("preview")
        if not widget:
            return None
        labels = base.ui["labels"](main)
        require("依赖检查" in labels and base.plan["summary"] in labels, "preview")
        if base.plan["details"]:
            details = [w for w in base.ui["mapped"](main) if isinstance(w, base.Gtk.Expander)
                       and w.get_label() == "查看依赖明细" and w.is_sensitive()]
            require(len(details) == 1, "preview")
            if not details[0].get_expanded():
                details[0].set_expanded(True)
                return None
            if base.plan["details"] not in base.ui["labels"](details[0]):
                return None
        base.data["ui_plan_matches"] = True
        return widget

    def readback(self, main, age):
        # Capture the distinct checks only after the Store result, never
        # during authentication or while the installer is still mutating.
        if age >= 2.9 and not base.owner["focused_agent"]():
            if not main:
                return
            if base.phase != "remove":
                observation = visible_result(main)
                if not any(observation[k] for k in ("ui_done", "ui_reread", "ui_retry", "ui_pending")):
                    return
                base.data.update(observation)
                staging(base.data)
                base.data["audit_clean"] = not base.check["run"]("dpkg", "--audit")
                base.data["marker_retained"] = base.marker()
                if not observation["ui_done"] or "软件已安装。" not in base.ui["labels"](main):
                    base.data["ui_warning"] = observation["ui_done"]
                    raise RuntimeError("install-failed")
            elif "已卸载" not in base.ui["labels"](main) or not base.ui["button"](main, "安装"):
                return
            if not base.journal(base.plan, base.phase):
                return
            data, plan = base.data, base.plan
            data.update(store_journal=True, authenticated=True)
            staging(data)
            expected = (dict(installed=False) if base.phase == "remove" else
                        dict(installed=True, architecture="amd64", version=plan["old"]["version"]))
            data["state_matches"] = base.check["package_state"](plan["package"]) == expected
            data["audit_clean"] = not base.check["run"]("dpkg", "--audit")
            processes = base.check["vendor_processes"](plan["app"])
            data.update(process_started_early=bool(processes), auto_process_count=len(processes))
            if processes:
                owned = set(base.check["run"]("dpkg-query", "-L", plan["package"]).splitlines())
                data["auto_window"] = bool(base.driver["window"](plan["app"], owned))
            require(data["state_matches"], "package-state")
            require(data["audit_clean"], "package-audit")
            require(data["staging_clean"], "staging-residue")
            require(not processes, "auto-started")
        super().readback(main, age)

    def challenge(self, age):
        main = next((w for w in base.Gtk.Window.list_toplevels() if w.get_mapped()
                     and isinstance(w, base.Adw.ApplicationWindow)), None)
        if main and base.phase == "old" and any("运行目录空间不足" in text for text in base.ui["labels"](main)):
            require(not base.owner["focused_agent"]() and not base.check["package_state"](base.plan["package"])["installed"]
                    and not base.check["run"]("dpkg", "--audit") and base.marker(), "state")
            base.data.update(observed_runtime_error=True, audit_clean=True, marker_retained=True)
            raise RuntimeError("runtime-full")
        super().challenge(age)


def deployment_guard(plan, build, phase):
    if PROTECTED in plan:
        import wps_protection as guard
        guard.identity(json.loads(guard.trusted(Path("/etc/ming-os-build.json"))), plan)
        require(phase in ("old", "reopen", "remove") and picker.pinned(plan)
                and guard.trusted(DEPLOY_MARK, 128) == build.encode() == guard.PIN["build"].encode(),
                "protected-removal-boundary")
        return True
    enabled = plan.get(DEPLOY) is True
    require((DEPLOY not in plan or enabled) and os.path.lexists(DEPLOY_MARK) == enabled, "deployment-boundary")
    if enabled:
        meta = DEPLOY_MARK.lstat()
        require(DEPLOY_MARK.resolve() == DEPLOY_MARK and DEPLOY_MARK.is_file()
                and meta.st_uid == 0 and meta.st_nlink == 1 and meta.st_mode & 0o7777 == 0o644
                and meta.st_size == len(DEPLOY_BUILD) and DEPLOY_MARK.read_bytes() == DEPLOY_BUILD.encode()
                and build == DEPLOY_BUILD and phase in ("old", "reopen")
                and picker.pinned(plan) and plan["old"] == plan["new"], "deployment-boundary")
    return enabled


def watch_deployment(data, services=True):
    # Sample only; short-lived processes between samples remain unverified.
    # No titles, argv, environment, service names or PIDs leave the VM.
    require(set(os.listdir("/sys/class/net")) == {"lo"}, "deployment-boundary")
    for item in Path("/proc").iterdir():
        if not item.name.isdigit():
            continue
        try:
            exe = os.readlink(item / "exe")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if exe.startswith("/opt/kingsoft/wps-office/"):
            data["deployment_process"] = True
            raise RuntimeError("deployment-activity")
    if services:
        for args in ((), ("--user",)):
            units = base.check["run"]("systemctl", *args, "list-units", "--plain", "--no-legend",
                                      "--no-pager", "--type=service", "--state=active,activating,reloading")
            if any(re.search(r"wps|kingsoft", row.split()[0], re.I) for row in units.splitlines() if row.split()):
                data["deployment_service"] = True
                raise RuntimeError("deployment-activity")
        data["deployment_checked"] = True


def installed_entry_only(data, plan):
    """Replacement only for the QA post-transaction hook; no Gio launch."""
    allowed = (plan.get(DEPLOY) is True and base.phase in ("old", "reopen")
               or plan.get(PROTECTED) is True and base.phase in ("old", "reopen", "remove"))
    require(allowed and picker.pinned(plan), "deployment-boundary")
    watch_deployment(data)
    require(not base.check["vendor_processes"]("wps"), "auto-started")
    owned = set(base.check["run"]("dpkg-query", "-L", picker.PACKAGE).splitlines())
    entry(plan, owned, data)
    data["deployment_entry_only"] = True


def simulate_wps_remove():
    proc = subprocess.run(["/usr/bin/apt-get", "-s", "--no-download", "--no-auto-remove",
                           "remove", picker.PACKAGE], env=dict(os.environ, LC_ALL="C"), timeout=30,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, errors="replace")
    return (proc.returncode == 0 and base.apt_plan(proc.stdout, picker.PACKAGE, picker.VERSION, True)
            and bool(re.search(r"^Remv wps-office \[" + re.escape(picker.VERSION) + r"\](?: |$)",
                               proc.stdout, re.M)))


class DeploymentSession(Session):
    """Never open, close, automate or send input to a vendor process."""

    def review(self, main):
        require(base.phase == "old", "deployment-boundary")
        widget = super().review(main)
        if widget:
            require(any("此版 WPS 的网页子进程出现关闭沙盒的参数" in label
                        for label in base.ui["labels"](main)), "preview")
            base.data["deployment_warning"] = True
        return widget

    def cold_review(self):
        # The second boot has no authorization event. Observe the real
        # installed-card actions only, never use a CLI or fabricate a request.
        data, ui, Gtk = base.data, base.ui, base.Gtk
        require(time.monotonic() - self.start < 55, "deployment-review-timeout")
        require(not base.owner["focused_agent"](), "agent")
        windows = [w for w in Gtk.Window.list_toplevels() if w.get_mapped()
                   and w.is_active() and isinstance(w, base.Adw.ApplicationWindow)]
        if len(windows) != 1:
            return True
        main, = windows
        require(not main.get_application().get_is_remote() and
                base.check["run"]("/usr/bin/xdotool", "getactivewindow", "getwindowpid") == str(os.getpid()),
                "active-window")
        if not data.get("deployment_installed_tab"):
            rows = [w for w in ui["mapped"](main) if isinstance(w, Gtk.ListBoxRow)
                    and getattr(w, "page_name", "") == "installed" and "已安装" in ui["labels"](w)]
            if not rows:
                fold = [w for w in ui["mapped"](main) if isinstance(w, Gtk.Button)
                        and w.get_tooltip_text() == "侧栏"]
                if len(fold) == 1 and not self.search:
                    self.search = True
                    ui["activate"](fold[0])
                return True
            require(len(rows) == 1 and rows[0].is_sensitive(), "deployment-boundary")
            rows[0].get_parent().select_row(rows[0])
            data["deployment_installed_tab"] = True
            return True
        if not data.get("deployment_card"):
            if not any(isinstance(w, Gtk.Label) and w.has_css_class("store-heading")
                       and w.get_text() == "已安装" for w in ui["mapped"](main)):
                return True
            cards = [w for w in ui["mapped"](main) if isinstance(w, Gtk.Button)
                     and w.has_css_class("store-shortcut") and picker.TITLE in ui["labels"](w)]
            require(len(cards) <= 1, "deployment-boundary")
            if not cards:
                more = ui["button"](main, "显示更多")
                if more:
                    ui["activate"](more)
                    return True
                return self.finish_review()
            # Only the detail area has store-shortcut. Its sibling may launch
            # the untrusted application, so never press a generic app button.
            ui["activate"](cards[0])
            data["deployment_card"] = True
            return True
        rows = [w for w in ui["mapped"](main)
                if isinstance(w, base.Adw.ActionRow) and hasattr(w, "_detail_item")]
        if not rows:
            return True
        require(len(rows) == 1, "deployment-boundary")
        row, = rows
        item = row._detail_item
        if picker.product_row(item):
            data["deployment_detail"] = True
            state = item.get("_installed_state") or {}
            data["deployment_exact_version"] = (state.get("installed") is True and
                state.get("version") == picker.VERSION and state.get("architecture") == "amd64")
            remove = ui["button"](row, "卸载")
            data["deployment_remove_button"] = bool(remove and getattr(remove, "store_action", "") == "remove")
            if isinstance(self, ProtectedSession):
                return self.open_confirmation(main, row, remove)
            # In image 11 create_transaction uses the catalog version, not
            # _installed_state. This local artifact has no catalog version.
            data["deployment_version_bound"] = bool(item.get("version") == picker.VERSION)
        return self.finish_review()

    def finish_review(self):
        data = base.data
        watch_deployment(data)
        staging(data)
        require(data["staging_clean"] and base.marker() and not base.owner["focused_agent"]()
                and not base.check["run"]("dpkg", "--audit") and not base.check["vendor_processes"]("wps")
                and base.check["package_state"](picker.PACKAGE) ==
                dict(installed=True, version=picker.VERSION, architecture="amd64")
                and base.profile("wps") == self.initial, "deployment-boundary")
        # The reviewed postrm remove path can delete other accounts' settings.
        # This exact package must never receive a removal transaction here.
        data.update(marker_retained=True, audit_clean=True, deployment_no_mutation=True,
                    deployment_data_preserving=False, deployment_remove_submitted=False)
        base.finish("done")

    def tick(self):
        try:
            now = time.monotonic()
            due = now >= getattr(self, "next_service_check", 0)
            watch_deployment(base.data, services=due)
            if due:
                self.next_service_check = now + 1.5
            if base.phase == "reopen":
                return self.cold_review()
            require(base.phase == "old", "deployment-boundary")
            return super().tick()
        except Exception as exc:
            base.failed(exc)


def proof():
    import wps_protection as guard
    require(base.plan.get(PROTECTED) is True and base.phase in ("reopen", "remove"),
            "protected-removal-boundary")
    try:
        guard.check_proof(base.phase)
    except Exception:
        base.data["wps_check_failed"] = True
        raise RuntimeError("wps-precheck") from None
    base.data["wps_namespace_checked"] = True


def protected_preflight(data, plan, phase):
    require(phase == base.phase and phase in ("reopen", "remove")
            and plan.get(PROTECTED) is True and picker.pinned(plan), "protected-removal-boundary")
    preflight(data, plan, "reopen")
    proof()


def verified_dialog(dialog, Adw):
    text = ("版本 " + picker.VERSION + "\n\n此版本原有的卸载脚本会清理其他用户的设置。"
            "商店将隔离用户目录并检查当前版本。如无法确认保护已生效，将停止卸载。"
            "请先保存文档并完全退出 WPS。")
    return (dialog.get_heading() == "卸载WPS Office？" and dialog.get_body() == text
            and dialog.get_default_response() == dialog.get_close_response() == "cancel"
            and dialog.get_response_label("cancel") == "取消"
            and dialog.get_response_label("accept") == "检查后卸载"
            and dialog.get_response_appearance("accept") == Adw.ResponseAppearance.DESTRUCTIVE)


def removal_state():
    proof()
    watch_deployment(base.data)
    staging(base.data)
    requests = Path(os.environ["XDG_RUNTIME_DIR"]) / "ming-os/store/requests"
    require(base.marker() and base.data.get("staging_clean") and not base.owner["focused_agent"]()
            and not base.check["vendor_processes"]("wps") and not base.check["run"]("dpkg", "--audit")
            and base.check["package_state"](picker.PACKAGE) ==
            dict(installed=True, version=picker.VERSION, architecture="amd64")
            and (not os.path.lexists(requests) or requests.resolve() == requests
                 and requests.is_dir() and not any(requests.glob("*.json"))), "protected-removal-boundary")
    files = (Path("/var/lib/dpkg/status"), Path("/var/lib/apt/extended_states"),
             Path("/var/log/dpkg.log"), Path("/var/log/ming-package-installer.log"), base.JOURNAL)
    return tuple(stamp(path) if os.path.lexists(path) else None for path in files)


def removal_error(path):
    if not path.is_file():
        return None
    info = path.lstat()
    require(path.resolve() == path and info.st_uid == os.getuid() and info.st_nlink == 1
            and info.st_size < 1024 ** 2, "protected-removal-boundary")
    for line in path.read_bytes().splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # The final line may still be being written.
        if (isinstance(entry, dict) and entry.get("provider") == "vendor-official"
                and entry.get("app_id") == "wps" and entry.get("action") == "remove"
                and entry.get("ok") is False):
            message = entry.get("message")
            if isinstance(message, str):
                matches = [code for text, code in REMOVE_MESSAGES.items() if text in message]
                if len(matches) == 1:
                    return matches[0]
            return "wps-remove-failed"
    return None


def retained_detail(items, labels, actions):
    """A repeated or disabled button is still visible. Do not interpret it as absent."""
    return (len(items) == 1 and isinstance(items[0], dict) and picker.product_row(items[0])
            and (items[0].get("_installed_state") or {}).get("installed") is False
            and labels.count("已卸载") == labels.count("已保留原有目录") == 1
            and actions.count("检查软件包") == 1
            and not set(actions).intersection({"获取 WPS", "卸载", "安装", "使用本地 DEB", "重试", "重试安装"}))


class ProtectedSession(DeploymentSession):
    """Two separate cold boots. Only the final boot has an authorization event."""
    def finish_review(self):
        raise RuntimeError("protected-removal-boundary")

    def open_confirmation(self, main, row, button):
        data = base.data
        item = row._detail_item
        require(data.get("deployment_exact_version") and data.get("deployment_apt_remove")
                and data.get("deployment_remove_button") and item.get("name") == "WPS Office"
                and picker.product_row(item) and item.get("protected") is False
                and button.get_label() == "卸载" and button.get_root() is main and main.is_active(),
                "protected-removal-boundary")
        self.before = removal_state()
        data.update(wps_source_checked=True, wps_version_checked=True, catalog_hit=True,
                    removal_entry_verified=True, wps_cancel_required=base.phase == "reopen")
        self.main, self.step = main, "confirm"
        base.ui["activate"](button)
        return True

    def confirm(self):
        windows = [w for w in base.Gtk.Window.list_toplevels() if w.get_mapped() and w.is_active()]
        if not windows or windows == [self.main]:
            return
        require(len(windows) == 1, "protected-removal-boundary")
        dialog, = windows
        require(isinstance(dialog, base.Adw.MessageDialog) and dialog.get_transient_for() == self.main
                and verified_dialog(dialog, base.Adw), "protected-removal-boundary")
        base.data["wps_default_cancel"] = True
        cancel = base.phase == "reopen"
        button = base.ui["button"](dialog, "取消" if cancel else "检查后卸载")
        require(button and button.get_root() is dialog and self.before == removal_state()
                and dialog.is_active() and verified_dialog(dialog, base.Adw)
                and base.check["run"]("/usr/bin/xdotool", "getactivewindow", "getwindowpid")
                == str(os.getpid()), "protected-removal-boundary")
        self.start = time.monotonic()
        if cancel:
            self.step = "cancelled"
        else:
            require(base.phase == "remove", "protected-removal-boundary")
            self.step, self.reason = "prompt", "request"
            base.data.update(wps_explicit_remove=True, deployment_remove_submitted=True)
            base.mark("review")
        base.ui["activate"](button)

    def cancelled(self):
        if time.monotonic() - self.start < 1 or not self.main.is_active():
            return
        require(self.before == removal_state() and self.initial == base.profile("wps"), "state")
        base.data.update(wps_dialog_dismissed=True, wps_cancel_unchanged=True,
                         marker_retained=True, audit_clean=True, deployment_no_mutation=True,
                         deployment_remove_submitted=False)
        base.finish("done")

    def readback(self, main, age):
        # Only inspect installed Store controls after the authentication handoff.
        require(base.phase == "remove" and base.data.get("wps_version_request"), "request")
        if age < 2.9:
            require(base.owner["focused_agent"](), "focus-lost")
            return
        if base.owner["focused_agent"]():
            require(age < 16, "authorization-timeout")
            return
        failure = removal_error(base.JOURNAL)
        if failure:
            raise RuntimeError(failure)
        if not main or not base.journal(base.plan, "remove"):
            return
        labels = base.ui["labels"](main)
        if "已卸载" not in labels or "已保留原有目录" not in labels:
            return
        widgets = list(base.ui["mapped"](main))
        items = [w._detail_item for w in widgets if hasattr(w, "_detail_item")]
        actions = [w.get_label() for w in widgets if isinstance(w, base.Gtk.Button)]
        require(retained_detail(items, labels, actions) and base.ui["button"](main, "检查软件包"),
                "wps-remove-failed")
        staging(base.data)
        require(not base.check["package_state"](picker.PACKAGE)["installed"]
                and not base.check["run"]("dpkg", "--audit") and base.marker()
                and not os.path.lexists(Path("/usr/share/applications") / base.plan["desktop"])
                and base.data.get("staging_clean") and self.initial == base.profile("wps"),
                "wps-remove-failed")
        watch_deployment(base.data)
        base.data.update(removed=True, package_readback=True, audit_clean=True, marker_retained=True,
                         store_journal=True, authenticated=True, wps_remove_ui=True)
        base.mark("transaction")
        base.finish("done")

    def tick(self):
        try:
            watch_deployment(base.data, services=False)
            if self.step in ("prompt", "transaction"):
                require(base.phase == "remove", "protected-removal-boundary")
                return base.Session.tick(self)
            require(time.monotonic() - self.start < 55 and not base.owner["focused_agent"](),
                    "deployment-review-timeout")
            if self.step == "review":
                return self.cold_review()
            if self.step == "confirm":
                self.confirm()
            elif self.step == "cancelled":
                self.cancelled()
            else:
                raise RuntimeError("protected-removal-boundary")
            return True
        except Exception as exc:
            base.failed(exc)


def guarded(build, app):
    # The imported module must authenticate its own file. The relay separately
    # authenticates the entry script that actually appears in the sender argv.
    require(base.PROBE == base.ROOT / "domestic_guest.py" and app in BRANDS, "identity")
    for source, expected in ((Path(__file__), ENTRY_SCRIPT), (Path(base.__file__), base.PROBE)):
        require(source == source.resolve() == expected and source.is_file() and source.stat().st_uid == 0
                and not source.stat().st_mode & 0o022, "identity")
    phase, plan = base.guarded(build, app)
    deployment_guard(plan, build, phase)
    if "ecology_tray_quit" in plan:
        require(tray is not None, "identity")
        tray.scope(plan, build, phase)
    return phase, plan


def main():
    configure()
    build, app = sys.argv[1:3]
    relay = sys.argv[3:] == ["relay"]
    try:
        observed, base.plan = guarded(build, app)
    except Exception:
        if relay:
            print("MING_BRAND_BOOT:guard-rejected;", flush=True)
        raise SystemExit(1) from None
    base.phase = "old" if observed == "retry" else observed
    if relay:
        base.PROBE = ENTRY_SCRIPT
        print("MING_BRAND_BOOT:guard-verified;", flush=True)
        return base.relay(build, app)
    require(len(sys.argv) == 3 and app in BRANDS)
    base.result = lambda _: ORIGINAL_RESULT(observed)
    if observed == "retry":
        require(base.marker() and app in {"wps", "workbuddy"} and base.plan["legacy"], "state")
        base.MARKER = base.HOME / "brand-retry-document.txt"
    base.data = {}
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("Atspi", "2.0")
        from gi.repository import Gtk, Adw, Gio, GLib, Atspi
        base.Gtk, base.Adw, base.Gio, base.Atspi = Gtk, Adw, Gio, Atspi
        base.owner = runpy.run_path(str(base.ROOT / "owner_guest.py"))
        base.driver = runpy.run_path(str(base.ROOT / "fixture_user.py"))
        base.diagnostics = runpy.run_path(str(base.ROOT / "launch_diagnostics.py"))
        base.check = base.driver["CHECK"]
        for key, unit in (("relay_active", "ming-qa-domestic.service"), ("mount_active", "run-mingdom27.mount")):
            base.data[key] = base.check["run"]("systemctl", "is-active", unit, allowed=(0, 1, 3, 4)) == "active"
        base.check["OWNED_EXECUTABLE_PACKAGES"][app] = base.plan["package"]
        base.ui = runpy.run_path(str(base.ROOT / "vendor_guest.py"), init_globals={
            "Gtk": Gtk, "Atspi": Atspi, "owner": base.owner, "check": base.check})
        protected = base.plan.get(PROTECTED) is True
        deploy = protected or base.plan.get(DEPLOY) is True
        base.preflight, base.matching_request = preflight, matching_request
        if protected and observed in ("reopen", "remove"):
            # Both boots start from the same verified installed state. Neither
            # may enter the catalog-removal path for a generic network package.
            base.preflight = protected_preflight
        base.launch = installed_entry_only if deploy else launch
        if deploy:
            base.data["deployment_only"] = True
            watch_deployment(base.data)
        Atspi.init()
        time.sleep(5)
        session = (ProtectedSession() if protected and observed != "old"
                   else DeploymentSession() if deploy else Session())
        if observed == "old" and app == "wps" and not base.plan["legacy"]:
            picker.before_install(base, build)
            session.start = time.monotonic()
        if deploy and (observed == "reopen" or protected and observed == "remove"):
            installed_entry_only(base.data, base.plan)
            base.data.update(deployment_cold_state=True, deployment_apt_remove=simulate_wps_remove())
            if protected:
                require(base.data["deployment_apt_remove"], "apt-plan")
                base.data.update(apt_only_target=True, apt_actions=1)
            session.start = time.monotonic()
            GLib.timeout_add(230, session.tick)
            sys.argv = [base.STORE]
            runpy.run_path(base.STORE, run_name="__main__")
            raise RuntimeError("deployment-boundary")
        if observed == "reopen":
            launch(base.data, base.plan)
            require(base.marker() and set(os.listdir("/sys/class/net")) == {"lo"}, "state")
            base.data.update(marker_retained=True, audit_clean=not base.check["run"]("dpkg", "--audit"))
            base.finish("done")
        GLib.timeout_add(230, session.tick)
        sys.argv = ([base.STORE, "--search=" + base.plan["package"]] if observed == "remove" else
                    [base.STORE, "--local-deb", str(base.MEDIA / "old.deb")])
        runpy.run_path(base.STORE, run_name="__main__")
    except Exception as error:
        base.failed(error)


if __name__ == "__main__":
    main()
