"""Fixed, synthetic package and evidence contracts for the private KVM exercise."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


APP = "ming-qa-apt27"
VERSION = "1.0"
ABSENT = "ming-qa-apt27-no-such-dependency"
DEPS = ("hello", "tree", "ed")
PROGRAM = "/usr/bin/" + APP
DESKTOP = "/usr/share/applications/" + APP + ".desktop"
ORDERS = {
    "reject": ("session", "architecture", "missing", "conflict", "offline", "done"),
    "install": ("session", "cancel", "review", "authorization", "transaction", "launched", "done"),
    "relogin": ("session", "reopened", "done"),
}
SHOTS = {"reject": (*ORDERS["reject"][1:-1], "offline-summary"),
         "install": ("cancel", "review-summary", "review", "installed", "launched"),
         "relogin": ("reopened",)}
ERRORS = ("identity", "session-invalid", "request", "agent", "message", "user", "entry", "focus-lost",
          "authorization-timeout", "transaction-timeout", "install-failed", "readback", "capture", "journal",
          "preview", "cache", "no-candidate", "apt-origin", "retry", "cancel-failed", "mutation",
          "wrong-plan", "bad-archive", "window", "normal-exit", "unexpected", "button-missing",
          "disabled", "wrong-error", "summary", "detail", "inconsistent", "driver")
SHA = re.compile("[a-f0-9]{64}")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def pin(path):
    require(path.is_file() and path.resolve() == path and path.stat().st_size < 160, "request")
    row = path.read_bytes().decode("ascii")
    require(re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n?", row), "request")
    return row.rstrip("\n")


def choose(baseline):
    require(not {APP, ABSENT}.intersection(baseline), "fixture collision")
    dep = next((name for name in DEPS if name not in baseline), None)
    require(dep, "all test dependencies are installed")
    return dep


def fixtures(dep):
    require(dep in DEPS, "dependency")
    return {"architecture": ("arm64", "Depends: " + dep),
            "missing": ("amd64", "Depends: " + ABSENT),
            "conflict": ("amd64", "Conflicts: dpkg"),
            "valid": ("amd64", "Depends: " + dep)}


def payload(dep):
    """Only an ordinary desktop entry and a window that requires the real binary."""
    require(dep in DEPS, "dependency")
    return {DESKTOP: f"""[Desktop Entry]
Type=Application
Name=Ming QA dependency
Name[zh_CN]=依赖验证
Exec={PROGRAM}
Icon=utilities-terminal
Terminal=false
Categories=Utility;
""".encode(), PROGRAM: f"""#!/usr/bin/python3 -I
import os
import subprocess
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk
if os.geteuid() == 0:
    raise SystemExit(2)
version = subprocess.check_output(["/usr/bin/{dep}", "--version"], env={{"LC_ALL": "C"}},
                                  timeout=4, text=True).splitlines()[0]
if "{dep}" not in version.lower():
    raise SystemExit(3)
app = Gtk.Application(application_id="org.mingos.qa.AptPreview")
def show(app):
    window = Gtk.ApplicationWindow(application=app, title="Ming QA {dep} OK")
    window.set_default_size(460, 220)
    window.set_child(Gtk.Label(label="已成功调用依赖程序\\n" + version))
    window.present()
app.connect("activate", show)
raise SystemExit(app.run([]))
""".encode()}


def build_inputs():
    """Non-root CI container only. No scripts, no installation, no generic package input."""
    require(sys.platform == "linux" and os.geteuid() != 0 and Path("/.dockerenv").exists(), "container")
    spec = importlib.util.spec_from_file_location("verified_dependencies", "/dependencies.py")
    cache = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cache)
    dep = choose(cache.inventory(Path("/input/status").read_bytes()))
    cache.TARGETS = {APP: (dep,)}
    cache.fetch(APP)
    output = Path("/output")
    proof = json.loads((output / "verified.json").read_bytes())
    require([item["package"] for item in proof["archives"]] == [dep], "not a single dependency")
    os.umask(0o022)
    with tempfile.TemporaryDirectory() as folder:
        src = Path(folder) / "package"
        (src / "DEBIAN").mkdir(parents=True)
        for path, data in payload(dep).items():
            target = src / path[1:]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o755 if path == PROGRAM else 0o644)
        for key, (arch, relation) in fixtures(dep).items():
            (src / "DEBIAN/control").write_text(
                f"Package: {APP}\nVersion: {VERSION}\nArchitecture: {arch}\nInstalled-Size: 8\n"
                f"Maintainer: Ming QA <qa@example.invalid>\nDescription: Disposable KVM only\n{relation}\n")
            subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(src), str(output / (key + ".deb"))],
                           check=True, timeout=15, env={"PATH": "/usr/bin:/bin", "SOURCE_DATE_EPOCH": "1754697600"})


def plan_check(result, local, row, cached):
    require(result.get("ok") is True and SHA.fullmatch(result["digest"])
            and result["needs_network"] is (not cached) and len(result["dependencies"]) == 1, "wrong-plan")
    target = result["primary"]
    item, = result["dependencies"]
    require(target["name"] == APP and target["version"] == VERSION and target["architecture"] == "amd64"
            and target["sha256"] == local["sha256"] and target["archive_bytes"] == local["size"]
            and target["installed_bytes"] == 8192 and target["download_bytes"] == 0
            and item["name"] == row["package"] in DEPS and item["cached"] is cached
            and item["source"] == "Debian trixie main" and item["archive_bytes"] == row["size"]
            and all(item[k] == row[k] for k in ("version", "architecture", "sha256"))
            and item["download_bytes"] == result["download_bytes"] == (0 if cached else row["size"])
            and item["installed_bytes"] > 0 and result["installed_bytes"] == 8192 + item["installed_bytes"],
            "wrong-plan")
    return {key: result[key] for key in ("digest", "download_bytes", "installed_bytes", "needs_network")}


def matches_stage(path, uid, preview, archive):
    # Approval binds both identity and remaining download cost. The latter
    # changes across the two boots, while the identity digest must not.
    digest, amount = preview["digest"], preview["download_bytes"]
    if not SHA.fullmatch(digest) or type(amount) is not int or amount != 0:
        return False
    token = hashlib.sha256(f"{digest}:{amount}".encode("ascii")).hexdigest()
    if not (re.fullmatch("[a-f0-9]{32}-" + token + r"\.deb", path.name)
            and path.is_file() and path.resolve() == path):
        return False
    info = path.stat()
    return (info.st_uid == uid and info.st_nlink == 1 and info.st_mode & 0o777 == 0o600
            and info.st_size == archive["size"] and hashlib.sha256(path.read_bytes()).hexdigest() == archive["sha256"])


def magnitude(size):
    for scale, suffix in ((1024**2, "MiB"), (1024, "KiB")):
        if size >= scale:
            return f"{size / scale:.1f} {suffix}"
    return f"{size} B"


def summary_matches(text, plan):
    return all(word in text for word in ("依赖检查", "需补齐 1 个依赖包",
               "需要联网" if plan["needs_network"] else "无需联网",
               "下载 " + magnitude(plan["download_bytes"]), "预计新增占用 " + magnitude(plan["installed_bytes"])))


def detail_matches(text, dep, remaining, installed):
    return all(word in text for word in (dep["package"], dep["version"], "Debian trixie main",
               "下载 " + magnitude(remaining) if remaining else "本地已校验", "新增 " + magnitude(installed)))


def unchanged(old, new):
    require(old == new, "mutation")


def path_evidence(item):
    fixed = ("run", "run_users", "run_account", "run_ming", "run_store", "run_deb", "staged",
             "home", "cache", "cache_ming", "cache_store")
    require(type(item) is dict and set(item) <= set(fixed+("reason","legacy_fallback"))
            and type(item.get("legacy_fallback",False)) is bool
            and item.get("reason") in ("accepted","refused","digest","other","unreadable")
            and all(k in item for k in (fixed[:3]+fixed[5:8] if item.get("legacy_fallback") else fixed[:8])),
            "path evidence")
    require(all(type(v) is list and len(v)==2 and type(v[0]) is int and 0 <= v[0] <= 511
                and type(v[1]) is bool for k,v in item.items() if k in fixed), "invalid permission")
    return {k: [oct(v[0]),v[1]] if k in fixed else v for k,v in item.items()}


def private_installer_journal(info):
    return (stat.S_ISREG(info["st_mode"]) and stat.S_IMODE(info["st_mode"]) == 0o600
            and info["st_nlink"] == 1 and info["st_uid"] == 0)


def installed_marker(log, helper):
    # Use the actual pinned source format. A local filename is no longer
    # emitted in the new helper and must not be required or reintroduced.
    modern = b'self._log("installed %s" % inspected["package"])' in helper
    legacy = b'self._log("installed %s from %s" % (inspected["package"], inspected["file"]))' in helper
    if modern == legacy or not isinstance(log, bytes) or len(log) >= 16 * 1024**2:
        return False
    stamp = rb"\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] "
    suffix = rb" from /[^\r\n]+" if legacy else b""
    name = b"installed " + APP.encode("ascii")
    entries = [line for line in log.splitlines() if name in line]
    return len(entries) == 1 and re.fullmatch(stamp + re.escape(name) + suffix, entries[0]) is not None


def journal_reason(log):
    """Return one fixed family for the matching synthetic transaction, never the log."""
    if not log or len(log)>2*1024**2:
        return "unavailable"
    messages = (
        ("授权被取消", "authorization"),
        ("暂存文件或依赖信息不可用", "staging-io"),
        ("暂存位置无效", "staging-path"),
        ("请先完成首次开机", "administrator"),
        ("依赖、来源或下载量已变化", "changed"),
        ("系统软件包索引", "index"),
        ("磁盘可用空间", "capacity"),
        ("需要联网", "offline"),
        ("无法满足软件包依赖", "apt"),
        ("文件在", "changed-file"),
        ("文件已", "changed-file"),
        ("文件或目录", "path"),
        ("软件已安装", "complete"),
    )
    try:
        rows = [json.loads(line) for line in log.splitlines() if line]
    except (ValueError, UnicodeError, RecursionError):
        return "malformed"
    rows = [r for r in rows if type(r) is dict and r.get("provider")=="local-deb"
            and r.get("action")=="install" and r.get("app_id") in (APP, "本地 DEB")]
    if len(rows)!=1 or type(rows[0].get("message")) is not str:
        return "other"
    return next((label for text,label in messages if text in rows[0]["message"]),"other")


def completed(report):
    for phase, order in ORDERS.items():
        record = report[phase]
        require(record["events"] == list(order) and record.get("submitted", False) is (phase == "install")
                and record["disk_verified"] is True and record["audit_clean"] is True
                and record["outcome"] == "done" and record["exact_installed_set"] is True
                and set(record["screenshots"]) == set(SHOTS[phase])
                and all(SHA.fullmatch(h) for h in record["screenshots"].values()), "incomplete")
    rejected, installed, again = (report[key] for key in ORDERS)
    offline, cached = rejected["plans"]["offline"], installed["plans"]["review"]
    row, = report["dependency_cache"]["archives"]
    require(rejected["no_write"] is True and installed["no_write"] is True and rejected["retried"] is True
            and installed["authenticated"] is True and installed["root_journal"] is True
            and installed.get("private_installer_journal") is True
            and again.get("private_installer_journal") is True and again.get("root_journal") is True
            and installed["user_journal"] is True and again["user_journal"] is True
            and installed["normal_exit"] is True and again["normal_exit"] is True
            and installed["installed_set"] == again["installed_set"] and SHA.fullmatch(again["installed_set"])
            and cached == installed["plans"]["cancel"]
            and cached["digest"] == offline["digest"] and SHA.fullmatch(cached["digest"])
            and cached["download_bytes"] == 0 and offline["download_bytes"] == row["size"] > 0
            and cached["needs_network"] is False and offline["needs_network"] is True
            and cached["installed_bytes"] == offline["installed_bytes"] > 8192, "incomplete")
    return True


if __name__ == "__main__":
    if sys.argv[1:] == ["pin"]:
        print(pin(Path(__file__).resolve().with_name("vm-request")))
    elif sys.argv[1:] == ["fetch"]:
        build_inputs()
    else:
        raise SystemExit(2)
