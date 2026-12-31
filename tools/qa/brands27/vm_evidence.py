"""Fixed classifications only. No guest log, launcher contents or vendor source is exported."""
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tarfile


QA_HOME = Path("/home/mingtester")
LOGS = {"installer": "/var/log/ming-package-installer.log", "apt": "/var/log/apt/term.log",
        "dpkg": "/var/log/dpkg.log", "journal": "/home/mingtester/.local/state/ming-os/store/transactions.jsonl"}
STATES = ("configuration_pending", "application_running", "installed", "installed_without_launcher", "installed_with_refresh_warning", "package_busy",
          "verification_failed", "install_failed", "authorization_failed", "administrator_not_ready",
          "candidate_changed", "dependency_failed", "network_failed", "insufficient_space", "file_changed",
          "validation_failed", "permission_denied")
DPKG = ("installed", "unpacked", "half-installed", "half-configured", "triggers-pending", "triggers-awaited",
        "not-installed", "config-files")
TERMS = {
    "preinst-failed": rb"pre-installation script (?:subprocess )?returned error|preinst.*failed",
    "postinst-failed": rb"post-installation script (?:subprocess )?returned error|postinst.*failed",
    "unpack-error": rb"error processing archive|unexpected end of file|decompress.*error",
    "already-owned": rb"trying to overwrite|also in package",
    "dependency-error": rb"dependency problems|depends on|unmet dependencies",
    "permission-error": rb"permission denied|operation not permitted",
    "read-only": rb"read-only file system",
    "storage-error": rb"no space left|disk quota exceeded",
    "missing-file": rb"no such file or directory|cannot access",
    "missing-command": rb"command not found|: [^\n:]{1,80}: not found",
    "network-error": rb"could not resolve|network is unreachable|failed to fetch",
    "dpkg-lock": rb"could not get lock|unable to acquire.*lock",
    "platform-error": rb"unsupported distribution|not supported on|unsupported platform|not support.*(?:system|linux)",
    "process-error": rb"segmentation fault|illegal instruction|killed by signal|broken pipe",
    "interrupted": rb"interrupted|dpkg was interrupted",
}
STATIC = {
    "os-check": rb"os-release|lsb_release|debian_version|ubuntu|DISTRIB_ID",
    "identity-check": rb"getent|logname|whoami|SUDO_USER",
    "network-command": rb"\b(?:curl|wget|ssh|scp)\b",
    "package-command": rb"\b(?:apt|apt-get|dpkg|dpkg-query)\b",
    "permissions": rb"\b(?:setcap|chmod|chown|pkexec|sudo|polkit)\b",
    "autostart": rb"systemctl|autostart|crontab",
    "desktop-change": rb"\.desktop|update-desktop-database|update-mime-database",
    "icon-change": rb"update-icon-cache|hicolor",
    "file-copy": rb"\b(?:cp|mv|ln|install)\s",
    "user-files": rb"\$HOME|/home/|\.config/|\.local/share",
    "nonzero-exit": rb"\bexit\s+[1-9]",
}


def control_audit(path, pin):
    # Reached after the complete archive and script digests have been checked.
    if not (Path("/.dockerenv").is_file() and os.getuid() != 0 and set(os.listdir("/sys/class/net")) == {"lo"}):
        raise ValueError("offline container required")
    tar_data = subprocess.check_output(["dpkg-deb", "--ctrl-tarfile", str(path)],
                                       stderr=subprocess.DEVNULL, timeout=25)
    if len(tar_data) > 2*1024**2:
        raise ValueError("oversized control archive")
    result = {}
    with tarfile.open(fileobj=io.BytesIO(tar_data)) as archive:
        for entry in archive:
            name = PurePosixPath(entry.name).name
            if name not in pin["maintainers"]:
                continue
            body = archive.extractfile(entry).read()
            if name in result or hashlib.sha256(body).hexdigest() != pin["maintainers"][name]["sha256"]:
                raise ValueError("unrecognized maintainer script")
            result[name] = script_categories(body)
    if result.keys() != pin["maintainers"].keys():
        raise ValueError("missing maintainer script")
    return result


def script_categories(body):
    lines = [(n, line) for n, line in enumerate(body.splitlines(), 1)
             if line.strip() and not line.lstrip().startswith(b"#")]
    return {key: [n for n, line in lines if re.search(pattern, line, re.I)][:12] for key, pattern in STATIC.items()}


def checked_static(result, pin):
    if (not isinstance(result, dict) or result.keys() != pin["maintainers"].keys()
            or not all(isinstance(value, dict) and value.keys() == STATIC.keys()
                       and all(type(numbers) is list and len(numbers) <= 12
                               and all(type(n) is int and 0 < n <= 524288 for n in numbers)
                               for numbers in value.values()) for value in result.values())):
        raise ValueError("unsafe export")
    return result


def private_read(g, key):
    path = LOGS[key]
    if not g.is_file(path):
        return b""
    owner = g.statns(str(QA_HOME))["st_uid"] if key == "journal" else 0
    info = g.statns(path)
    if (g.realpath(path) != path or info["st_uid"] != owner or info["st_nlink"] != 1
            or not stat.S_ISREG(info["st_mode"]) or not 0 <= info["st_size"] < 16*1024**2):
        return None
    return g.read_file(path)


def snapshot(g):
    out = {}
    for key in LOGS:
        data = private_read(g, key)
        if data is not None:
            out[key] = (len(data), hashlib.sha256(data).digest())
    return out


def appended(g, baseline, key):
    # Ignore unrelated installation history and refuse truncation/rotation.
    data = private_read(g, key)
    if data is None or key not in baseline:
        return None
    size, digest = baseline[key]
    if len(data) < size or hashlib.sha256(data[:size]).digest() != digest or len(data)-size > 2*1024**2:
        return None
    return data[size:]


def package_status(raw, pkg, version):
    entries = [part.splitlines() for part in raw.split(b"\n\n") if part.startswith(b"Package: "+pkg.encode()+b"\n")]
    if not entries:
        return {"state":"absent"}
    states = [line.split() for block in entries for line in block if line.startswith(b"Status: ")]
    if len(entries) != 1 or len(states) != 1 or len(states[0]) != 4:
        return {"state":"ambiguous"}
    _, _, error, actual = states[0]
    return dict(state=next((s for s in DPKG if s.encode() == actual), "other"),
                healthy=error == b"ok" and actual in (b"installed", b"config-files", b"not-installed"),
                version_matches=b"Version: "+version.encode() in entries[0], amd64=b"Architecture: amd64" in entries[0])


def summarize(logs, plan):
    pkg = plan["package"]
    name = re.escape(pkg.encode())
    target = name + rb"(?::amd64)? " + re.escape(plan["old"]["version"].encode()) + rb"$"
    out = {"readable":{k:v is not None for k,v in logs.items()}}
    dpkg = logs["dpkg"] or b""
    out["dpkg_states"] = [state for state in DPKG if re.search(rb" status "+state.encode()+b" "+target, dpkg, re.M)]
    out["dpkg_configure"] = bool(re.search(rb" configure "+name+rb"(?::amd64)? ", dpkg))
    text = logs["apt"] or b""
    out["apt_term_changed"] = bool(text)
    out["apt_target_mentioned"] = pkg.encode() in text
    out["apt_signals"] = [key for key, pattern in TERMS.items() if re.search(pattern, text, re.I)]
    raw = logs["installer"] or b""
    out["configuration_signals"] = []
    for line in raw.splitlines():
        if not re.search(rb"dpkg pending " + name + rb" [a-z-]+ signals=", line):
            continue
        picked = line.split(b"signals=")[-1].split(b",")
        out["configuration_signals"] = [word for word in ("postinst", "preinst", "permission", "disk",
                   "missing-tool", "linker", "dependency", "helper-file", "helper-hexdump", "helper-readelf",
                   "helper-python2", "helper-xdg", "desktop", "signal", "unknown")
                   if word.encode() in picked]
    lines = re.findall(rb"dpkg postinst " + name + rb" lines=([1-9][0-9]{0,5}(?:,[1-9][0-9]{0,5}){0,7})$", raw, re.M)
    out["postinst_lines"] = list(map(int,lines[0].split(b","))) if len(lines)==1 else []
    out["installer_signals"] = [key for key, prefix in {
        "apt-failed":b"APT install failed for ", "verification":b"package verification failed for ",
        "launcher":b"launcher verification failed for ", "refresh":b"desktop refresh failed for ",
        "installed":b"installed "}.items() if re.search(prefix+name+rb"(?=[: \r\n]|$)", raw)]
    out["refresh_failures"] = [s for s in ("desktop_database","icon_cache","desktop_state")
                               if any(b"desktop refresh failed for "+pkg.encode()+b":" in line
                                      and s.encode() in line for line in raw.splitlines())]
    records = []
    for line in (logs["journal"] or b"").splitlines():
        try:
            item = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            continue
        if (type(item) is dict and item.get("provider") == "local-deb" and item.get("action") == "install"
                and item.get("app_id") in (pkg, "本地 DEB")):
            state = item.get("state")
            records.append({"state":state if state in STATES else "unclassified",
                            "pkg_match":item.get("app_id") == pkg, "version_match":item.get("version") == plan["old"]["version"]})
    out["store_results"] = records[:3]
    return out


def opt_desktop(g, plan):
    # DingTalk ships two copies of its visible launcher. Match the exact
    # canonical proxy source independently of any unrelated desktop file.
    folder = "/opt/apps/com.alibabainc.dingtalk/entries/applications"
    source = folder + "/" + plan["desktop"]
    proxy = "/usr/local/share/applications/ming-opt-" + hashlib.sha256(source.encode()).hexdigest() + ".desktop"
    expected = plan["old"]["payload"]["desktop"]["sha256"]
    result = {}
    for key, path in (("opt", source), ("proxy", proxy)):
        result[key + "_exists"] = bool(g.is_file(path))
        result[key + "_link"] = bool(g.is_symlink(path))
        if result[key + "_exists"] and g.realpath(path) == path:
            chain = [path] + [str(p) for p in PurePosixPath(path).parents]
            result[key + "_safe_chain"] = all(g.statns(p)["st_uid"] == 0 and not g.statns(p)["st_mode"] & 0o022
                                             for p in chain)
            result[key + "_matches"] = g.filesize(path) < 256*1024 and g.checksum("sha256", path) == expected
    listed = "/var/lib/dpkg/info/com.alibabainc.dingtalk.list"
    if g.is_file(listed) and g.realpath(listed) == listed and g.filesize(listed) < 4*1024**2:
        paths = [p for p in g.read_file(listed).splitlines() if p.endswith(b".desktop")]
        result["desktop_count"] = len(paths)
        result["opt_unexpected_layout"] = sum(p.startswith(b"/opt/apps/") and not re.fullmatch(
            rb"/opt/apps/[^/]+/entries/applications/[^/]+[.]desktop", p) for p in paths)
    return result


def diagnose(g, baseline, plan, raw_status):
    out = summarize({key:appended(g, baseline, key) for key in LOGS}, plan)
    out["dpkg_target"] = package_status(raw_status, plan["package"], plan["old"]["version"])
    expected = plan["old"]["payload"]
    for key in ("desktop", "program"):
        entry = expected[key]
        path = entry["path"]
        if not g.is_file(path):
            out[key] = {"present":False}
            continue
        info = g.statns(path)
        out[key] = dict(present=True, canonical=g.realpath(path) == path,
                        owned_by_root=info["st_uid"] == info["st_gid"] == 0,
                        mode_safe=not bool(info["st_mode"] & 0o7022), executable=bool(info["st_mode"] & 0o111),
                        digest_matches=(g.realpath(path) == path and 0 < info["st_size"] <= 512*1024**2
                                        and g.checksum("sha256", path) == entry["sha256"]))
    if plan["app"] == "dingtalk":
        out["desktop_layout"] = opt_desktop(g, plan)
    out["root_staging_left"] = sum(n.startswith("ming-install-") for n in g.ls("/var/tmp"))
    return out


def deploy_signals(raw):
    # Only the installer's fixed step vocabulary. Never read deploy.log.
    return {key: token in raw for key, token in {
        "attempted": b"command_start step=alchemy_plugin_deploy command=alchemy_deploy",
        "completed": b"command_end step=alchemy_plugin_deploy command=alchemy_deploy status=0",
        "skipped_missing": b"reason=alchemy_plugin_missing",
        "timed_out": b"reason=deploy_timed_out", "failed": b"reason=deploy_failed",
        "desktop_copy": b"command=copy_desktop_entry", "client_termination": b"command=kill_running_client",
        "install_error": b"event=install_end result=failure"}.items()}


def deployment(g, plugin):
    path = "/opt/bytedance/feishu/libdeploy_alchemy_plugin.so"
    checked = False
    if g.is_file(path):
        meta = g.statns(path)
        checked = bool(plugin and g.realpath(path) == path and meta["st_uid"] == meta["st_gid"] == 0
                       and meta["st_size"] == plugin["bytes"] and not meta["st_mode"] & 0o7022
                       and oct(meta["st_mode"] & 0o7777) == plugin["mode"]
                       and g.checksum("sha256", path) == plugin["sha256"])
    log = "/var/log/bytedance-feishu-installer/install.log"
    data = dict(shipped=plugin is not None, present=bool(g.is_file(path)), file_verified=checked,
                audit_available=False, release_hold=True)
    if g.is_file(log) and g.realpath(log) == log:
        info = g.statns(log)
        if info["st_uid"] == 0 and info["st_nlink"] == 1 and 0 < info["st_size"] <= 256*1024:
            data.update(deploy_signals(g.read_file(log)))
            data["audit_available"] = True
    return data
