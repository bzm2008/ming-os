"""One application, one disposable Ming login per phase. No network or vendor input."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import shutil
import socket
import stat
import struct
import subprocess
import sys
import time
from xml.etree import ElementTree


ROOT = Path("/usr/local/lib/ming-qa-domestic")
PROBE = ROOT / "domestic_guest.py"
HOME = Path("/home/mingtester")
WIRE = "/run/ming-qa-domestic/events"
ENTRY = "/etc/xdg/autostart/ming-qa-domestic.desktop"
MEDIA = Path("/run/mingdom27")
STORE = "/usr/local/bin/ming-store"
INSTALLER = "/usr/local/sbin/ming-package-installer"
CONTROL = "/usr/local/sbin/ming-store-control"
CATALOG = "/usr/share/ming-os/store/catalog/vendor-official.json"
INSTALL_POLICY = Path("/usr/local/lib/ming-os/ming_install_review.py")
JOURNAL = HOME / ".local/state/ming-os/store/transactions.jsonl"
MARKER = HOME / "domestic-qa-document.txt"
CONTENT = "Ming OS 27 合成测试资料\n".encode()
PHASES = ("old", "new", "remove")
ELECTRON = {"picgo", "yank-note", "motrix", "drawio-desktop", "marktext"}
WEBKIT = {"switchhosts", "openlist-desktop"}
EVENTS = ("session", "review", "authorization", "transaction", "launched", "done")
ERRORS = ("identity", "media", "session-invalid", "not-clean", "dependency", "apt-plan", "cache", "apt-origin",
          "no-candidate", "missing-archive", "bad-archive", "apt-conflict", "apt-permission", "negative",
          "no-catalog", "bad-catalog", "review-timeout", "request", "approval-changed", "agent", "message", "user", "entry",
          "focus-lost", "authorization-timeout", "install-failed", "transaction-timeout", "readback",
          "desktop", "desktop-owner", "desktop-invisible", "desktop-command", "desktop-dbus",
          "desktop-shadow", "desktop-digest", "binary-owner", "binary-path", "binary-mode", "binary-digest",
          "process", "no-window", "renderer", "sandbox-disabled", "state", "unexpected")
ENTRY_FLAGS = ("desktop_owned", "desktop_root", "desktop_no_shadow", "desktop_regular", "desktop_digest",
               "gio_visible", "gio_created", "gio_command_exact", "gio_dbus",
               "gio_executable_exact", "gio_quoted_field_compatible", "desktop_sandbox_disabled", "binary_found", "binary_owned",
               "binary_root", "binary_safe_mode", "binary_executable", "binary_digest", "binary_path",
               "binary_is_link", "desktop_dpkg_search", "binary_dpkg_search")
FLAGS = ENTRY_FLAGS + ("cache_verified", "dependency_plan_exact", "media_readonly", "offline", "input_verified", "apt_only_target", "bad_archive_rejected",
         "previous_intact", "authenticated", "package_readback", "store_journal", "entry_verified",
         "window_stable", "renderer_restricted", "sandbox_disabled", "exited_after_close",
         "marker_retained", "profile_retained", "audit_clean", "catalog_hit", "removed",
         "exact_preview", "exact_summary", "exact_staged_request")
COUNTS = ("renderer_unreadable", "desktop_mode", "binary_mode", "cache_count", "profile_files", "width", "height", "process_count", "renderer_count", "filtered",
          "no_new_privs", "window_ms", "apt_actions")
LIBS = ("libwebkit2gtk-4.1-0", "libwebkit2gtk-4.0-37", "libgtk-3-0", "libgtk-3-0t64",
        "libayatana-appindicator3-1", "libappindicator3-1", "libnotify4", "libnss3", "libxtst6", "libxss1")


def require(ok, code="unexpected"):
    if not ok:
        raise RuntimeError(code)


def result(phase):
    return HOME / (".cache/ming-qa-domestic-" + phase + ".json")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def guarded(build, app):
    dmi = Path("/sys/class/dmi/id")
    uid = os.getuid()
    require(__debug__ and sys.flags.isolated and sys.platform == "linux" and Path(__file__).resolve() == PROBE
            and uid == os.geteuid() and 1000 <= uid < 60000 and pwd.getpwuid(uid).pw_name == "mingtester"
            and Path(pwd.getpwuid(uid).pw_dir) == HOME and not Path("/run/live").exists()
            and (dmi / "sys_vendor").read_text().strip() == "QEMU"
            and (dmi / "product_name").read_text().strip() == "MingQADomestic"
            and set(os.listdir("/sys/class/net")) == {"lo"}
            and Path("/etc/ming-ota-slot").read_text().strip() == "A", "identity")
    phase = (dmi / "product_version").read_text().strip()
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    plan = json.loads((ROOT / "plan.json").read_bytes())
    patch = (receipt["version"] == "27.0.1" and
             receipt["source_commit"] == "5669ed59e2f33d0004cc076e3dfb1892e824be9c" and
             build == "2701-release-5669ed59e2f3-20261231T110035Z")
    require(phase in PHASES and app == plan["app"] and app in ELECTRON | WEBKIT
            and receipt["profile"] == "release-candidate" and receipt["architecture"] == "amd64"
            and receipt["release_eligible"] is True and receipt["xiahai_included"] is False
            and receipt["build_id"] == build and (patch or
                receipt["version"] == "27.0.0" and re.fullmatch("[a-f0-9]{40}", receipt["source_commit"])
                and re.fullmatch("2700-release-" + receipt["source_commit"][:12] + r"-[0-9]{8}T[0-9]{6}Z", build)),
            "identity")
    if patch and app == "motrix":
        plan["exact_motrix_review"] = True
    return phase, plan


def relay(build, app):
    expected = [b"/usr/bin/python3", b"-IB", bytes(PROBE), build.encode(), app.encode(), b""]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        channel.settimeout(430)
        sender = None
        for _ in range(10):
            payload, meta, flags, _ = channel.recvmsg(48, socket.CMSG_SPACE(12))
            require(not flags and len(meta) == 1)
            level, kind, data = meta[0]
            require(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS)
            pid, uid, _gid = struct.unpack("iII", data)
            require(uid == os.getuid() and pid > 1 and sender in (None, pid)
                    and Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") == expected)
            sender = pid
            event = payload.decode("ascii")
            require(event in EVENTS + ERRORS)
            print("MING_DOMESTIC:" + event + ";", flush=True)
            if event == "done" or event in ERRORS:
                return


def mark(event):
    require(event in EVENTS + ERRORS)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(event.encode("ascii"), WIRE)


def verify_file(path, expected):
    return (path.resolve() == path and path.is_file() and path.stat().st_size == expected["size"]
            and digest(path) == expected["sha256"])


def apt_plan(output, package, version, removing):
    actions = re.findall(r"^(Inst|Remv|Purg|Conf) (\S+)", output, re.M)
    if removing:
        return actions == [("Remv", package)]
    return (actions == [("Inst", package), ("Conf", package)] and
            re.search(r"^Inst " + re.escape(package) + r"(?: \[[^\]]+\])? \(" + re.escape(version)
                      + r"(?:\s|\))", output, re.M) is not None)


def cache_plan(output, expected):
    observed = {"Inst": {}, "Conf": {}}
    for line in output.splitlines():
        if not line.startswith(("Inst ", "Conf ", "Remv ", "Purg ")):
            continue
        hit = re.match(r"^(Inst|Conf) ([a-z0-9+.-]+)(?::amd64)? \(([^ )]+)", line)
        if not hit or hit[2] in observed[hit[1]]:
            return False
        observed[hit[1]][hit[2]] = hit[3]
    return observed["Inst"] == expected == observed["Conf"]


def cache_preflight(data, rows):
    import apt
    cache = apt.Cache(memonly=True)
    data["cache_count"] = 0
    try:
        for row in rows:
            path = Path("/var/cache/apt/archives") / row["file"]
            require(verify_file(path, row) and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022, "cache")
            require(row["package"] in cache, "no-candidate")
            item = cache[row["package"]]
            candidate = item.candidate
            require(not item.is_installed and candidate is not None, "no-candidate")
            origins = [o for o in candidate.origins if o.archive != "now"]
            require(origins and all(o.trusted is True and o.origin == "Debian"
                    and o.label in ("Debian", "Debian-Security") and o.component == "main"
                    and o.codename in ("trixie", "trixie-updates", "trixie-security") for o in origins)
                    and candidate.version == row["version"] and candidate.architecture == row["architecture"]
                    and candidate.record["SHA256"] == row["sha256"] and candidate.size == row["size"], "apt-origin")
            data["cache_count"] += 1
    finally:
        cache.close()
    data["cache_verified"] = True


def apt_error(output):
    text = output.lower()
    for reason, fragments in (("no-candidate", ("no installation candidate", "not installable", "unable to locate")),
                              ("missing-archive", ("unable to fetch", "failed to fetch", "download is disabled")),
                              ("bad-archive", ("invalid archive", "unsupported file", "not a debian format")),
                              ("apt-permission", ("permission denied", "could not get lock")),
                              ("apt-conflict", ("conflicts:", "breaks:", "held broken packages")),
                              ("dependency", ("depends:", "depends on", "unmet dependencies"))):
        if any(part in text for part in fragments):
            return reason
    return "apt-plan"


def reviewed_removal_entry(item, plan):
    # The real Store catalog loader defaults a missing installation_mode to
    # catalog. All other reviewed publisher identity fields must match.
    return (item.get('app_id') == plan['app'] and item.get('package_name') == plan['package']
            and item.get('version') == plan['new']['version']
            and item.get('identity', {}).get('type') == 'sha256'
            and item['identity'].get('sha256') == plan['new']['sha256']
            and item.get('desktop_ids') == [plan['desktop']] and item.get('architectures') == ['amd64']
            and item.get('installation_mode', 'catalog') == 'catalog'
            and item.get('enabled') is True and not item.get('protected'))


def preflight(data, plan, phase):
    media = check["run"]("findmnt", "-rn", "-M", str(MEDIA), "-o", "FSTYPE,OPTIONS").split()
    require(len(media) == 2 and media[0] == "iso9660"
            and {"ro", "nosuid", "nodev", "noexec"} <= set(media[1].split(",")), "media")
    data.update(media_readonly=True, offline=True)
    require(all(verify_file(MEDIA / (s + ".deb"), plan[s]) for s in ("old", "new")), "media")
    for stage in ("old", "new"):
        payload = plan[stage]["payload"]
        require(payload["parents_safe"] is True, "media")
        for k, path in (("desktop", "/usr/share/applications/" + plan["desktop"]), ("program", plan["executable"])):
            row = payload[k]
            mode = int(row["mode"], 8)
            require(row["path"] == path and row["uid_root"] is True and row["gid_root"] is True
                    and row["regular"] is True and row["symlink"] is False and not mode & 0o7022
                    and mode & 0o004 and re.fullmatch("[0-9a-f]{64}", row["sha256"])
                    and (row["exact_entry"] is True if k == "desktop" else
                         row["amd64_elf"] is True and mode & 0o111 == 0o111), "media")
    data["input_verified"] = True
    package = plan["package"]
    prior = {"new": "old", "remove": "new"}.get(phase)
    desired = ({"installed": True, "architecture": "amd64", "version": plan[prior]["version"]}
               if prior else {"installed": False})
    require(check["package_state"](package) == desired and not check["vendor_processes"](plan["app"])
            and not owner["focused_agent"]() and not check["run"]("dpkg", "--audit"), "not-clean")
    if phase == "new":
        bad = MEDIA / "invalid.deb"
        require(bad.read_bytes() == b"not an installable archive\n", "negative")
        attempt = subprocess.run([STORE, "--inspect-deb", str(bad)], stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=20)
        state = json.loads(attempt.stdout)
        require(attempt.returncode == 1 and state["ok"] is False and state["state"] == "inspection_failed"
                and not owner["focused_agent"]() and check["package_state"](package) == desired, "negative")
        data.update(bad_archive_rejected=True, previous_intact=True)
    if phase == "remove":
        selected = [row for row in json.loads(Path(CATALOG).read_bytes())["applications"]
                    if row["app_id"] == plan["app"]]
        data["catalog_hit"] = len(selected) == 1
        require(data["catalog_hit"], "no-catalog")
        item, = selected
        require(reviewed_removal_entry(item, plan), "bad-catalog")
        plan["name"] = item["name"]
        args = ["--no-auto-remove", "remove", package]
    else:
        args = ["--no-remove", "--no-install-recommends", "install", str(MEDIA / (phase + ".deb"))]
    dependencies = plan.get("dependencies") if phase == "old" else None
    if dependencies:
        roots = {"switchhosts": {"libwebkit2gtk-4.1-0", "libayatana-appindicator3-1"}}
        require(plan["app"] in roots and roots[plan["app"]] <= {r["package"] for r in dependencies}, "cache")
        cache_preflight(data, dependencies)
    sim = subprocess.run(["/usr/bin/apt-get", "-s", "--no-download", *args], timeout=30,
                         env=dict(os.environ, LC_ALL="C"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, errors="replace")
    data["apt_actions"] = len(re.findall(r"^(?:Inst|Remv|Purg|Conf) ", sim.stdout, re.M))
    data["mentioned_libraries"] = [lib for lib in LIBS if lib in set(re.findall(r"[\w.+-]+", sim.stdout))]
    require(sim.returncode == 0, apt_error(sim.stdout))
    if dependencies:
        expected = {r["package"]: r["version"] for r in dependencies}
        expected[package] = plan["old"]["version"]
        require(cache_plan(sim.stdout, expected), "apt-plan")
        data.update(apt_only_target=False, dependency_plan_exact=True)
    else:
        require(apt_plan(sim.stdout, package, plan.get(phase, {}).get("version"), phase == "remove"), "apt-plan")
        data["apt_only_target"] = True
    if plan.get("exact_motrix_review") and phase in ("old", "new"):
        policy = runpy.run_path(str(INSTALL_POLICY))
        reader = runpy.run_path(str(INSTALL_POLICY.with_name("ming_apt_plan.py")))
        target = MEDIA / (phase + ".deb")
        receipt = reader["preview"](target,package,plan[phase]["version"],local=True)
        require(exact_review_receipt(receipt,plan,phase), "approval-changed")
        plan["review_approval"] = policy["approval"](receipt)
        plan["review_summary"] = policy["summary"](receipt)
        data["exact_preview"] = True


def exact_review_receipt(receipt, plan, phase):
    if phase not in ("old", "new") or not isinstance(receipt,dict):
        return False
    primary = receipt.get("primary")
    current = plan[phase]
    previous = plan["old"]["version"] if phase == "new" else None
    return (receipt.get("ok") is True and type(receipt.get("download_bytes")) is int
            and receipt["download_bytes"] == 0 and receipt.get("needs_network") is False
            and receipt.get("dependencies") == [] and isinstance(primary,dict)
            and re.fullmatch("[a-f0-9]{64}",str(receipt.get("digest",""))) is not None
            and tuple(primary.get(k) for k in ("name","architecture","version","sha256","archive_bytes","previous_version"))
            == (plan["package"],"amd64",current["version"],current["sha256"],current["size"],previous))


def profile(app):
    # Only generated files in the app's own profile. No paths or contents
    # leave this process. A document marker alone cannot prove profile retention.
    matched = {}
    roots = (HOME / ".config", HOME / ".local/share", HOME / ".local/state", HOME)
    for root in roots:
        if not root.is_dir() or root.resolve() != root:
            continue
        for base in root.iterdir():
            name = "drawio" if app == "drawio-desktop" else app.replace("-", "")
            if (name not in re.sub("[^a-z0-9]", "", base.name.lower())
                    or base.resolve() != base or not base.is_dir() or base.stat().st_uid != os.getuid()):
                continue
            for index, path in enumerate(base.rglob("*")):
                require(index < 5000, "state")
                if (not path.is_file() or path.resolve() != path or path.stat().st_uid != os.getuid()
                        or not 0 < path.stat().st_size <= 2 * 1024**2 or path.stat().st_nlink != 1
                        or any(t in str(path).lower() for t in ("cache", "crash", "cookie", "log", "token", "lock"))):
                    continue
                matched[path] = (path.stat().st_mode, digest(path))
                if len(matched) == 64:
                    return matched
    return matched


def marker():
    return (MARKER.is_file() and MARKER.resolve() == MARKER and MARKER.stat().st_uid == os.getuid()
            and MARKER.stat().st_mode & 0o777 == 0o600 and MARKER.stat().st_size == len(CONTENT)
            and MARKER.read_bytes() == CONTENT)


def owned_pkexec(argv):
    # Only descend from this exact Store process. Bash retains a subshell
    # around pkexec for the local package route, unlike the store route.
    parents = {os.getpid()}
    for _ in range(4):
        children = set()
        for pid in parents:
            for task in Path(f"/proc/{pid}/task").glob("*/children"):
                try:
                    children.update(map(int, task.read_text().split()))
                except OSError:
                    continue
        require(len(children) < 64, "request")
        for child in children:
            try:
                args = Path(f"/proc/{child}/cmdline").read_bytes().split(b"\0")
                if args[0] in (b"pkexec", b"/usr/bin/pkexec") and args[1:] == [os.fsencode(v) for v in argv] + [b""]:
                    return True
            except OSError:
                pass
        parents = children
    return False


def file_stamp(info):
    return (info.st_dev,info.st_ino,info.st_mode,info.st_uid,info.st_nlink,
            info.st_size,info.st_mtime_ns,info.st_ctime_ns)


def exact_staged_request(plan, phase, uid):
    policy = runpy.run_path(str(INSTALL_POLICY))
    candidates = [p for folder in policy["stage_directories"](uid, HOME) for p in folder.glob("*.deb")]
    if len(candidates) != 1:
        return False
    path, = candidates
    suffix = plan.get("review_approval","")
    if (re.fullmatch("[a-f0-9]{64}",suffix) is None
            or re.fullmatch("[a-f0-9]{32}-" + suffix,path.stem) is None
            or not owned_pkexec([INSTALLER,"install",path])):
        return False
    try:
        fd, meta, approval = policy["private_source"](path,uid,HOME)
    except (OSError,policy["Refused"]):
        return False
    with os.fdopen(fd,"rb") as stream:
        if approval != suffix or stat.S_IMODE(meta.st_mode) != 0o600 or meta.st_size != plan[phase]["size"]:
            return False
        fingerprint = (str(path),file_stamp(meta))
        keep = plan.get("approved_file")
        if keep is None:
            if hashlib.file_digest(stream,"sha256").hexdigest() != plan[phase]["sha256"]:
                return False
        elif keep != fingerprint:
            return False
        if file_stamp(os.fstat(stream.fileno())) != fingerprint[1] or file_stamp(path.lstat()) != fingerprint[1]:
            return False
    plan["approved_file"] = fingerprint
    data["exact_staged_request"] = True
    return True


def matching_request(plan, phase):
    uid = os.getuid()
    runtime = Path("/run/user") / str(uid)
    require(os.environ.get("XDG_RUNTIME_DIR") == str(runtime), "request")
    remove = phase == "remove"
    if plan.get("exact_motrix_review") and not remove:
        return exact_staged_request(plan,phase,uid)
    folder = runtime / ("ming-os/store/requests" if remove else "ming-os/store/local-deb")
    paths = list(folder.glob("*.json" if remove else "*.deb"))
    if len(paths) != 1:
        return False
    path, = paths
    if (path.resolve() != path or not path.is_file() or path.stat().st_uid != uid or path.stat().st_mode & 0o077
            or not re.fullmatch("[a-f0-9]{32}", path.stem)):
        return False
    if not remove:
        return owned_pkexec([INSTALLER, "install", path]) and verify_file(path, plan[phase])
    if not 0 < path.stat().st_size < 16384:
        return False
    obj = json.loads(path.read_bytes())
    return ((obj.get("uid"), obj.get("action"), obj.get("provider"), obj.get("app_id"), obj.get("request_id"),
             obj.get("expected_version")) == (uid, "remove", "vendor-official", plan["app"], path.stem,
                                               plan["new"]["version"]) and owned_pkexec([CONTROL, "remove", path.stem]))


def prompt_message(phase):
    if phase == "remove":
        policy = ElementTree.parse("/usr/share/polkit-1/actions/org.mingos.store.manage.policy")
        action = policy.find("./action[@id='org.mingos.store.manage']")
        require(action.findtext("annotate[@key='org.freedesktop.policykit.exec.path']") == CONTROL, "message")
        return action.findtext("message")
    # pkexec local installs use the generic translated process message. Match
    # only the exact package helper in the verified agent, never an app title.
    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if not app or app.get_process_id() != owner["focused_agent"]():
            continue
        pending = [app]
        for _ in range(90):
            if not pending:
                break
            item = pending.pop()
            if item is None or item.get_role() == Atspi.Role.PASSWORD_TEXT:
                continue
            if item.get_role() == Atspi.Role.LABEL and item.get_state_set().contains(Atspi.StateType.SHOWING):
                text = item.get_name() or ""
                if INSTALLER in text:
                    return text
            pending.extend(item.get_child_at_index(n) for n in range(min(24, item.get_child_count())))
    return None


def journal(plan, phase):
    if not JOURNAL.is_file() or JOURNAL.resolve() != JOURNAL or JOURNAL.stat().st_uid != os.getuid():
        return False
    require(JOURNAL.stat().st_size < 1024**2, "readback")
    rows = [json.loads(line) for line in JOURNAL.read_bytes().splitlines() if line]
    if phase == "remove":
        hits = [r for r in rows if r.get("provider") == "vendor-official" and r.get("app_id") == plan["app"]
                and r.get("action") == "remove"]
        return len(hits) == 1 and hits[0].get("ok") is True and hits[0].get("state") == "succeeded"
    hits = [r for r in rows if r.get("provider") == "local-deb" and r.get("app_id") == plan["package"]
            and r.get("action") == "install"]
    if any(row.get("state") != "installed" for row in hits):
        raise RuntimeError("install-failed")
    return [r.get("version") for r in hits] == [plan[s]["version"] for s in PHASES[:1 + PHASES.index(phase)]]


def status_counts(processes, app):
    """Observe actual child restrictions, never add flags or enable helpers."""
    if app in ELECTRON:
        info = driver["renderer_status"](processes, details=True)
        counts = info["process_diagnostics"]
        total = info["renderer_count"]
        return dict(renderer_count=total, filtered=counts["filtered"], renderer_unreadable=counts["unreadable"],
                    no_new_privs=counts["no_new_privs"],
                    renderer_restricted=(info["renderer_restricted"] is True and not counts["unreadable"]
                                         and not counts["disabled"] and counts["renderer_comm"] <= total
                                         and total > 0 and counts["filtered"] == total == counts["no_new_privs"]))
    require(app in WEBKIT, "renderer")
    # Tauri use system WebKitGTK helpers outside the vendor package.
    # Follow only current descendants, never attribute unrelated WebKit apps.
    parents = set(processes)
    nnp = filtered = total = 0
    seen = set()
    for _ in range(5):
        children = set()
        for pid in parents:
            for path in Path(f"/proc/{pid}/task").glob("*/children"):
                try:
                    children.update(map(int, path.read_text().split()))
                except OSError:
                    continue
        parents = children - seen
        seen |= children
        require(len(seen) <= 256, "process")
        for pid in parents:
            try:
                root = Path("/proc") / str(pid)
                status = dict(s.split(":", 1) for s in (root / "status").read_text().splitlines() if ":" in s)
                args = (root / "cmdline").read_bytes().split(b"\0")
                if (set(status.get("Uid", "").split()) == {str(os.getuid())}
                        and Path(os.fsdecode(args[0])).name == "WebKitWebProcess"):
                    total += 1
                    filtered += int(status.get("Seccomp", "").strip() == "2")
                    nnp += int(status.get("NoNewPrivs", "").strip() == "1")
            except (UnicodeError, OSError):
                continue
    return dict(renderer_count=total, filtered=filtered, no_new_privs=nnp,
                renderer_restricted=0 < total == nnp == filtered)


def single_owner(path, package):
    rows = check["run"]("dpkg-query", "-S", str(path), allowed=(0, 1)).splitlines()
    return rows in ([package + ": " + str(path)], [package + ":amd64: " + str(path)])


def payload_matches(path, original):
    return (original.get("regular") is True and original.get("path") == str(path)
            and path.is_file() and not path.is_symlink() and path.stat().st_size <= 512 * 1024**2
            and digest(path) == original.get("sha256"))


def quoted_executable_field(plan, command, field):
    # GLib 2.84.4 binary_from_exec() returns the first raw space-delimited
    # word, even for the exact official quoted executable path. Gio's actual
    # launch still interprets the full desktop Exec. This exception applies
    # solely to the reviewed Yank Note command and its known field rendering.
    # No tokens are used to execute anything here.
    expected = '/opt/Yank Note/yank-note'
    reviewed = f'"{expected}" %U'
    return (plan.get('app') == 'yank-note' and plan.get('executable') == expected
            and plan.get('command') == command == reviewed
            and field == reviewed.split(' ', 1)[0])


def entry_checks(data, app=None):
    # The exact reviewed quoted-path representation is distinct from the raw
    # executable field. All package, executable and ownership gates remain.

    require(data["desktop_owned"] and data["desktop_root"] and data["desktop_regular"]
            and data["desktop_dpkg_search"], "desktop-owner")
    require(data["desktop_no_shadow"], "desktop-shadow")
    require(data["desktop_digest"], "desktop-digest")
    require(data["binary_found"] and data["binary_path"] and not data["binary_is_link"], "binary-path")
    require(data["binary_owned"] and data["binary_root"] and data["binary_dpkg_search"], "binary-owner")
    require(data["binary_safe_mode"] and data["binary_executable"], "binary-mode")
    require(data["binary_digest"], "binary-digest")
    require(data["gio_created"] and data["gio_visible"], "desktop-invisible")
    require(not data["desktop_sandbox_disabled"], "sandbox-disabled")
    require(data["gio_command_exact"] and (data["gio_executable_exact"]
            or (app == "yank-note" and data.get("gio_quoted_field_compatible") is True)), "desktop-command")
    require(not data["gio_dbus"], "desktop-dbus")


def launcher(data, plan, owned, payload):
    desktop = Path("/usr/share/applications") / plan["desktop"]
    package = plan["package"]
    data.update(dict.fromkeys(ENTRY_FLAGS, False))
    data.update(desktop_owned=str(desktop) in owned, desktop_regular=desktop.is_file() and desktop.resolve() == desktop,
                desktop_no_shadow=not os.path.lexists(Path("/usr/local/share/applications") / plan["desktop"]),
                desktop_dpkg_search=single_owner(desktop, package))
    if data["desktop_regular"]:
        stat = desktop.stat()
        data.update(desktop_root=stat.st_uid == stat.st_gid == 0 and not stat.st_mode & 0o7022,
                    desktop_mode=stat.st_mode & 0o7777,
                    desktop_digest=payload_matches(desktop, payload.get("desktop", {})))
    # Check the reviewed binary even if GIO rejects the desktop file. Do not
    # resolve or run a command supplied by a modified desktop entry.
    # GIO interprets the exact desktop Exec (including quoted paths with
    # spaces). Never split a shell command or translate its file placeholders.
    expected = payload["program"]
    program = Path(plan["executable"]).name if plan["app"] in WEBKIT else plan["executable"]
    found = shutil.which(program)
    data["binary_found"] = bool(found)
    target = ""
    if found:
        path = Path(found)
        target = str(path.resolve())
        data.update(binary_path=target == expected.get("path"), binary_owned=target in owned,
                    binary_is_link=path.is_symlink(), binary_executable=os.access(path, os.X_OK))
        if data["binary_path"] and path.is_file():
            stat = path.stat()
            data.update(binary_root=stat.st_uid == stat.st_gid == 0, binary_mode=stat.st_mode & 0o7777,
                        binary_safe_mode=not stat.st_mode & 0o7022, binary_dpkg_search=single_owner(path, package),
                        binary_digest=payload_matches(path, expected))
    info = Gio.DesktopAppInfo.new_from_filename(str(desktop)) if data["desktop_digest"] else None
    if info:
        command = info.get_commandline() or ""
        data.update(gio_created=True, gio_visible=bool(info.should_show()), gio_dbus=bool(info.get_boolean("DBusActivatable")),
                    gio_command_exact=command == plan["command"], gio_executable_exact=info.get_executable() == program,
                    gio_quoted_field_compatible=quoted_executable_field(plan, command, info.get_executable()),
                    desktop_sandbox_disabled=diagnostics["unsafe_flags"](command.encode()))
    entry_checks(data, plan["app"])
    return info, target


def launch(data, plan, *, launch_context=None, product_launch=None):
    app, package = plan["app"], plan["package"]
    owned = set(check["run"]("dpkg-query", "-L", package).splitlines())
    info, target = launcher(data, plan, owned, plan[phase]["payload"])
    data["entry_verified"] = True
    require(not check["vendor_processes"](app) and not owner["focused_agent"](), "process")
    start = time.monotonic()
    if product_launch is not None:
        require(launch_context is None and product_launch(info, Gio, []), "process")
    elif launch_context is None:
        require(info.launch([], None), "process")
    else:
        require(info.launch([], launch_context), "process")
    stable = None
    while time.monotonic() - start < 50:
        time.sleep(.45)
        pids = check["vendor_processes"](app)
        data["process_count"] = max(data.get("process_count", 0), len(pids))
        for pid in pids:
            try:
                require(not diagnostics["unsafe_flags"](Path(f"/proc/{pid}/cmdline").read_bytes()),
                        "sandbox-disabled")
            except FileNotFoundError:
                continue
        require(not owner["focused_agent"](), "agent")
        sample = driver["window"](app, owned)
        if not sample or pids.get(int(sample[0])) != target:
            stable = None
            continue
        if stable != sample[:2]:
            stable = sample[:2]
            since = time.monotonic()
            data["window_ms"] = int((since - start) * 1000)
            continue
        if time.monotonic() - since < 4:
            continue
        pid, wid, size = sample
        data.update(window_stable=True, width=size[0], height=size[1], sandbox_disabled=False)
        data.update(status_counts(pids, app))
        if app in ELECTRON:
            require(data["renderer_restricted"], "renderer")
        require(check["run"]("xdotool", "getwindowpid", wid) == pid, "process")
        # Only WM_DELETE_WINDOW. No simulated vendor acceptance, forced exit
        # or tray interaction. Each subsequent operation uses a new boot.
        check["run"]("wmctrl", "-i", "-c", wid)
        data["exited_after_close"] = bool(driver["wait_for"](lambda: not check["vendor_processes"](app), 8))
        mark("launched")
        return
    raise RuntimeError("no-window")


def finish(code):
    require(code in ERRORS + ("done",))
    with result(phase).open("x") as handle:
        json.dump(dict(data, outcome=code), handle)
        handle.flush()
        os.fsync(handle.fileno())
    mark(code)
    time.sleep(.6)
    os._exit(0 if code == "done" else 1)


def failed(exc):
    code = str(exc) if type(exc) is RuntimeError and str(exc) in ERRORS else "unexpected"
    if code == "sandbox-disabled":
        data["sandbox_disabled"] = True
    finish(code)


class Session:
    def __init__(self):
        self.bus = owner["connect"]()
        require(owner["session"](self.bus)[1] is False and HOME == Path.home() == HOME.resolve()
                and HOME.stat().st_uid == os.getuid() and result(phase).parent.resolve() == result(phase).parent
                and not os.path.lexists(result(phase)) and not owner["focused_agent"](), "session-invalid")
        self.initial = profile(plan["app"])
        if phase == "old":
            require(not self.initial and not os.path.lexists(MARKER), "not-clean")
            with os.fdopen(os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(CONTENT)
        data["profile_files"] = len(self.initial)
        require(marker(), "state")
        mark("session")
        preflight(data, plan, phase)
        require(marker() and profile(plan["app"]) == self.initial, "state")
        self.step = "review"
        self.start = time.monotonic()
        self.reason = "review-timeout"
        self.search = False
        self.raised = 0

    def review(self, main):
        button = ui["button"]
        labels = ui["labels"](main)
        if phase != "remove":
            needed = {"安装 " + plan["package"], "版本 " + plan[phase]["version"] + "　·　本地安装包",
                      "amd64", phase + ".deb", str(MEDIA), "请确认软件来源"}
            if needed.issubset(labels):
                if plan.get("exact_motrix_review"):
                    require(plan["review_summary"] in labels and "依赖检查" in labels,"approval-changed")
                    data["exact_summary"] = True
                return button(main, "授权并安装")
            return None
        if not self.search:
            boxes = [w for w in ui["mapped"](main) if isinstance(w, Gtk.SearchEntry)]
            if len(boxes) == 1:
                boxes[0].set_text(plan["name"])
                self.search = True
            return None
        cards = [w for w in ui["mapped"](main) if isinstance(w, Gtk.Button)
                 and w.has_css_class("store-shortcut") and any(
                     title == plan["name"] or title.startswith(plan["name"] + "（") and title.endswith("）")
                     for title in ui["labels"](w))
                 and button(w.get_parent(), "打开")]
        if len(cards) == 1:
            ui["activate"](cards[0])
            return None
        text = "\n".join(labels)
        if all(s in text for s in (plan["name"], plan["package"], "厂商官方", "amd64", plan["new"]["version"])):
            return button(main, "卸载")
        return None

    def challenge(self, age):
        self.reason = "request"
        if not matching_request(plan, phase):
            return
        self.reason = "agent"
        if not owner["focused_agent"]():
            if self.raised < 3 and age > self.raised * 3 + 1:
                ui["focus_verified_agent"]()
                self.raised += 1
            return
        self.reason = "message"
        message = prompt_message(phase)
        if not message:
            return
        state = owner["inspect_prompt"](message)
        if state != "ready":
            if state == "no-entry":
                ui["entry_detail"]()
            self.reason = {"no-entry": "entry", "no-user": "user", "no-message": "message"}.get(state, "agent")
            return
        require(owner["session"](self.bus)[1] is False and not check["vendor_processes"](plan["app"])
                and matching_request(plan, phase) and owner["focused_agent"]()
                and owner["inspect_prompt"](message) == "ready", "agent")
        self.step, self.reason, self.start = "transaction", "transaction-timeout", time.monotonic()
        mark("authorization")

    def readback(self, main, age):
        # Never inspect the credential field after announcing this one input.
        if age < 2.9:
            require(owner["focused_agent"](), "focus-lost")
            return
        if owner["focused_agent"]():
            require(age < 16, "authorization-timeout")
            return
        if not journal(plan, phase):
            return
        data.update(store_journal=True, authenticated=True)
        labels = ui["labels"](main)
        desired = ({"installed": False} if phase == "remove" else
                   {"installed": True, "architecture": "amd64", "version": plan[phase]["version"]})
        if phase == "remove":
            if "已卸载" not in labels or not ui["button"](main, "安装"):
                return
            require(not (Path("/usr/share/applications") / plan["desktop"]).exists(), "readback")
            data["removed"] = True
        elif "软件已安装。" not in labels or not ui["button"](main, "完成"):
            return
        require(check["package_state"](plan["package"]) == desired and not check["run"]("dpkg", "--audit")
                and not check["vendor_processes"](plan["app"]), "readback")
        data.update(package_readback=True, audit_clean=True, marker_retained=marker())
        if phase != "old":
            data["profile_retained"] = bool(self.initial) and self.initial == profile(plan["app"])
        require(data["marker_retained"] and (not self.initial or data["profile_retained"]), "state")
        mark("transaction")
        if phase != "remove":
            launch(data, plan)
        require(marker() and set(os.listdir("/sys/class/net")) == {"lo"}, "state")
        finish("done")

    def tick(self):
        try:
            age = time.monotonic() - self.start
            require(age < (255 if self.step == "transaction" else 45), self.reason)
            main = next((w for w in Gtk.Window.list_toplevels() if w.get_mapped()
                         and isinstance(w, Adw.ApplicationWindow)), None)
            if self.step == "review":
                if main and main.is_active() and age > .8:
                    widget = self.review(main)
                    if widget:
                        require(not owner["focused_agent"]() and not check["vendor_processes"](plan["app"]), "agent")
                        self.step, self.start, self.reason = "prompt", time.monotonic(), "request"
                        mark("review")
                        ui["activate"](widget)
            elif self.step == "prompt":
                self.challenge(age)
            else:
                self.readback(main, age)
            return True
        except Exception as exc:
            failed(exc)


if __name__ == "__main__":
    build, app = sys.argv[1:3]
    phase, plan = guarded(build, app)
    if sys.argv[3:] == ["relay"]:
        relay(build, app)
        raise SystemExit(0)
    require(len(sys.argv) == 3)
    data = {}
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("Atspi", "2.0")
        from gi.repository import Gtk, Adw, Gio, GLib, Atspi
        owner = runpy.run_path(str(ROOT / "owner_guest.py"))
        driver = runpy.run_path(str(ROOT / "fixture_user.py"))
        diagnostics = runpy.run_path(str(ROOT / "launch_diagnostics.py"))
        check = driver["CHECK"]
        check["OWNED_EXECUTABLE_PACKAGES"][app] = plan["package"]
        ui = runpy.run_path(str(ROOT / "vendor_guest.py"), init_globals={
            "Gtk": Gtk, "Atspi": Atspi, "owner": owner, "check": check})
        Atspi.init()
        time.sleep(5)
        session = Session()
        GLib.timeout_add(230, session.tick)
        sys.argv = [STORE, "--search=" + plan["package"]] if phase == "remove" else [
            STORE, "--local-deb", str(MEDIA / (phase + ".deb"))]
        runpy.run_path(STORE, run_name="__main__")
    except Exception as error:
        failed(error)
