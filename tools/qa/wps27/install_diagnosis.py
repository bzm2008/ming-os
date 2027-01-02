"""Host-only diagnostics for the single pinned, networkless WPS old transaction.

Take snapshot(g) at the existing brand baseline. Never serialize the snapshot.
On the cleanly stopped guest inside appliance(vm, True), after disk_evidence
but before installation_delta's unchanged-state assertion, attach diagnose()
to the old row. No logs, environment, command lines or vendor text are output.
There is deliberately no execution, authorization, retry or repair entry point.
"""
import hashlib
import re
import stat


PACKAGE = "wps-office"
VERSION = "12.1.2.30327.AK.preread.sw"
SIZE = 574534378
DEB_SHA = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
POST_SHA = "dd6be003e90c7508caf17ac466eb60d8448cb4c261f140b88c58d206fda095ef"
POST = "/var/lib/dpkg/info/wps-office.postinst"
LOGS = {"term": "/var/log/apt/term.log", "history": "/var/log/apt/history.log",
        "dpkg": "/var/log/dpkg.log", "installer": "/var/log/ming-package-installer.log"}
MAX_LOG = 16 * 1024**2
MAX_APPEND = 1024**2
MAX_SCRIPT = 512 * 1024
TARGET = rb"wps-office(?::amd64)?"
V = re.escape(VERSION.encode("ascii"))
DATE = rb"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} "
CONFIGURE = re.compile(rb"^" + DATE + rb"configure " + TARGET + b" " + V + rb"(?: <none>)?$", re.M)
HALF = re.compile(rb"^" + DATE + rb"status half-configured " + TARGET + b" " + V + rb"$", re.M)
SETUP = re.compile(rb"^Setting up " + TARGET + rb" \(" + V + rb"\)", re.M)
# Only reviewed, literal tool paths may be queried in the guest. Never form
# paths, environment variables or commands from strings found in a script.
TOOLS = {
    "desktop-menu": "xdg-desktop-menu", "desktop-icon": "xdg-desktop-icon",
    "desktop-cache": "update-desktop-database", "desktop-file": "desktop-file-install",
    "mime-cache": "update-mime-database", "mime-handler": "xdg-mime",
    "icon-resource": "xdg-icon-resource", "icon-cache": "gtk-update-icon-cache",
    "font-cache": "fc-cache", "font-index": "mkfontdir", "font-scale": "mkfontscale",
    "account-query": "getent", "session-login": "logname", "active-user": "who",
    "user-folders": "xdg-user-dir", "desktop-settings": "gsettings",
    "session-bus": "dbus-send", "service-manager": "systemctl", "process-query": "pgrep",
    "process-list": "ps", "admin-tool": "sudo", "text-editor": "sed", "text-processor": "awk",
    "language-runtime": "perl", "system-runtime": "python3", "legacy-runtime": "python",
    "configuration-query": "gconftool-2", "xml-tool": "xmlstarlet",
    "command-search": "which", "file-kind": "file", "menu-cache": "update-menus",
    "login-identity": "whoami", "session-query": "loginctl", "user-switch": "su",
    "user-command": "runuser", "release-info": "lsb_release", "calculator": "bc",
    "x-properties": "xprop", "x-settings": "xset", "config-database": "dconf",
}
DIRECTORIES = {
    "applications": "/usr/share/applications", "desktop-menus": "/etc/xdg/menus/applications-merged",
    "local-menus": "/usr/local/etc/xdg/menus/applications-merged",
    "mime-packages": "/usr/share/mime/packages", "icons": "/usr/share/icons/hicolor",
    "vendor-tree": "/opt/kingsoft/wps-office/office6", "fonts": "/usr/share/fonts",
}
STATIC = {
    "nonzero-exit": rb"\bexit\s+[1-9]",
    "nonzero-return": rb"\breturn\s+[1-9]",
    "configure-arm": rb"\bconfigure\b",
    "abort-arm": rb"abort-(?:upgrade|remove|deconfigure)",
    "argument-check": rb"\$\{?1\b",
    "last-status": rb"\$\{?\?",
    "unknown-command": rb"unknown (?:argument|option|action)",
    "fail-fast": rb"\bset\s+(?:-[a-z]*e\b|-o\s+errexit\b)",
    "conditional": rb"\b(?:if|elif|else|case|esac|fi|then)\b|\|\||&&",
    "file-check": rb"(?:\[|test)\s+!?\s*-[defxwr]\b",
    "caller": rb"\b(?:PKEXEC_UID|SUDO_USER|SUDO_UID|USER|LOGNAME|whoami|logname|getent)\b",
    "desktop-environment": rb"\b(?:DISPLAY|XDG_CURRENT_DESKTOP|DBUS_SESSION_BUS_ADDRESS|XAUTHORITY)\b",
    "profile-reference": rb"\bHOME\b|/home/|\.config/",
    "stderr-suppressed": rb"2>\s*(?:/dev/null|&1)|&>\s*/dev/null",
    "explicit-diagnostic": rb"\b(?:echo|printf|logger)\b",
    "registration": rb"\.desktop|mime|icon|font",
    "permission": rb"\b(?:chmod|chown|sudo|pkexec)\b",
}
ERRORS = {
    "not-found": rb"command not found|: not found\b|no such file or directory",
    "cannot-execute": rb"permission denied|operation not permitted|cannot execute",
    "storage": rb"read-only file system|no space left|disk quota exceeded",
    "interpreter": rb"bad interpreter|syntax error|unexpected token|bad substitution|unexpected operator",
    "session": rb"cannot open display|no login name|failed to connect to bus|unable to autolaunch",
    "menu-directory": rb"no writable system menu directory",
    "identity": rb"invalid user|invalid group|unknown user",
    "dependency": rb"unmet dependencies|dependency problems|depends on",
    "signal": rb"killed by signal|segmentation fault|illegal instruction",
}


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _safe(g, path, cap):
    return (not g.is_symlink(path) and g.is_file(path) and g.realpath(path) == path
            and _metadata_ok(g.statns(path), cap))


def _metadata_ok(info, cap):
    return (info["st_nlink"] == 1 and info["st_uid"] == 0
            and stat.S_ISREG(info["st_mode"]) and not info["st_mode"] & 0o7022
            and 0 <= info["st_size"] <= cap)


def _log(g, path):
    try:
        if g.is_symlink(path):
            return None
        if not g.exists(path):
            return b""
        if not _safe(g, path, MAX_LOG):
            return None
        value = g.read_file(path)
        if len(value) == g.statns(path)["st_size"] <= MAX_LOG:
            return value
    except (OSError, RuntimeError, KeyError):
        pass
    return None


def snapshot(g):
    # Only immutable, canonical root-owned log prefixes from the fresh fixture.
    result = {}
    for key, path in LOGS.items():
        data = _log(g, path)
        if data is not None:
            result[key] = (len(data), _digest(data))
    return result


def _suffix(g, baseline, key):
    before = baseline.get(key)
    if before is None:
        return None
    data = _log(g, LOGS[key])
    n, expected = before
    if (data is None or not 0 <= len(data) - n <= MAX_APPEND
            or _digest(data[:n]) != expected or (n and not data[:n].endswith(b"\n"))):
        return None
    return data[n:].replace(b"\r", b"")


def _postinst(g):
    paths = [p for p in (POST, POST.replace(".postinst", ":amd64.postinst"))
             if g.exists(p) or g.is_symlink(p)]
    if not paths:
        return "absent", None
    if len(paths) != 1 or not _safe(g, paths[0], MAX_SCRIPT):
        return "unsafe", None
    path = paths[0]
    if g.statns(path)["st_gid"] != 0:
        return "unsafe", None
    # Check inside the appliance before reading any script bytes into Python.
    if g.checksum("sha256", path) != POST_SHA:
        return "digest-mismatch", None
    body = g.read_file(path)
    if not 0 < len(body) <= MAX_SCRIPT or _digest(body) != POST_SHA:
        return "changed", None
    return "verified", body


def _tool(g, name):
    for folder in ("/usr/bin/", "/usr/sbin/"):
        path = folder + name
        if g.is_file(path):
            target = g.realpath(path)
            info = g.statns(target)
            if (target.startswith(("/usr/bin/", "/usr/sbin/")) and info["st_uid"] == 0
                    and info["st_mode"] & 0o111 and not info["st_mode"] & 0o022):
                return True
    return False


def _script(g, body):
    lines = body.splitlines()
    live = [(n, text) for n, text in enumerate(lines, 1)
            if text.strip() and not text.lstrip().startswith(b"#")]
    flags = {k: [i for i, text in live if re.search(pattern, text, re.I)]
             for k, pattern in STATIC.items()}
    tools = {}
    tool_lines = {}
    for label, tool in TOOLS.items():
        expr = re.compile(rb"(?<![a-zA-Z0-9_.-])" + re.escape(tool.encode()) + rb"(?![a-zA-Z0-9_.-])")
        usage = [i for i, text in live if expr.search(text)]
        if usage:
            tool_lines[label] = usage
            tools[label] = {"lines": usage[:12], "system_executable": _tool(g, tool)}
    # Describe the local control flow around explicit exits without exporting
    # strings. These hints do not imply that this branch actually ran.
    proximity = []
    for line in flags["nonzero-exit"][:6]:
        proximity.append({"line": line, "nearby": {
            k: [i for i in hits if line - 12 <= i < line] for k, hits in flags.items()
            if any(line - 12 <= i < line for i in hits)},
            "tools": [k for k, hits in tool_lines.items() if any(line - 12 <= i < line for i in hits)]})
    first = lines[0] if lines else b""
    return {"interpreter": "bash" if first.startswith((b"#!/bin/bash", b"#!/usr/bin/bash"))
            else "sh" if first.startswith((b"#!/bin/sh", b"#!/usr/bin/sh")) else "other",
            "shebang_fail_fast": bool(re.search(rb"\s-[a-z]*e\b", first)),
            "references": {k: v[:12] for k, v in flags.items() if v},
            "exit_context": proximity, "tools": tools,
            "directories_present": {k: bool(g.is_dir(p)) for k, p in DIRECTORIES.items()}}


def _target_term(term):
    # Ordinary APT output may mention several packages in the same transaction.
    # Ignore all lines before this setup and stop at the next package/trigger.
    hits = list(SETUP.finditer(term))
    if len(hits) != 1:
        return b""
    text = term[hits[0].end():]
    stop = re.search(rb"^(?:Setting up |Processing triggers for |Unpacking |Errors were encountered|Log ended:)", text, re.M)
    return text[:stop.start()] if stop else text


def _logs(logs, body):
    out = {"available": {k: value is not None for k, value in logs.items()}}
    dpkg, history, term, installer = (logs[key] or b"" for key in ("dpkg", "history", "term", "installer"))
    matches = list(CONFIGURE.finditer(dpkg))
    out["configure_once"] = len(matches) == 1
    out["half_after_configure"] = len(matches) == 1 and bool(HALF.search(dpkg, matches[0].end()))
    out["dependency_ready_first"] = len(matches) == 1 and bool(re.search(
        rb"^" + DATE + rb"status installed libglu1-mesa:amd64 [^\s]+$", dpkg[:matches[0].start()], re.M))
    status = re.findall(rb"^\[[^\r\n\]]{1,32}\] APT install failed for wps-office \(status (-?[0-9]{1,3})\)$",
                        installer, re.M)
    out["apt_result"] = ("unavailable" if not status else "ambiguous" if len(status) > 1 else
                         {b"100": "apt-error", b"124": "timeout", b"127": "unavailable-command"}.get(
                             status[0], "signal" if status[0].startswith(b"-") else "other"))
    sections = [part for part in re.split(rb"^Start-Date:", history, flags=re.M)[1:]
                if re.search(rb"^Install:[^\n]*\bwps-office:amd64 \(" + V + rb"(?:,|\))", part, re.M)]
    out["history_bound"] = len(sections) == 1
    history_errors = b"\n".join(line for line in sections[0].splitlines() if line.startswith(b"Error:")) \
        if len(sections) == 1 else b""
    out["history_dpkg_error"] = bool(re.search(rb"dpkg.*(?:error code|failed)", history_errors, re.I))
    region = _target_term(term)
    out["term_target_setup"] = bool(region)
    out["term_header_only"] = bool(term.strip()) and all(not line.strip() or line.startswith(
        (b"Log started:", b"Log ended:")) for line in term.splitlines())
    # APT can retain an explicitly named error without the normal setup
    # transcript. Accept that line only when dpkg saw exactly one configure.
    scoped = b"\n".join((term, history_errors)) if len(matches) == 1 else b""
    failures = re.findall(rb"^(?:Error:)?[ \t]{0,16}installed " + TARGET +
                          rb" package post-installation script (?:subprocess )?"
                          rb"returned error exit status ([0-9]{1,3})\b", scoped, re.M)
    out["postinst_exit"] = ("unobserved" if not failures else "ambiguous" if len(failures) != 1 else {
        b"1": "generic", b"2": "usage-or-syntax", b"126": "cannot-execute",
        b"127": "not-found"}.get(failures[0], "other"))
    out["target_context_signals"] = [k for k, pat in ERRORS.items() if re.search(pat, region, re.I)]
    out["reported_lines"] = []
    if body:
        count = len(body.splitlines())
        for match in re.finditer(rb"^(?:/var/lib/dpkg/info/)?" + TARGET +
                                 rb"\.postinst: (?:line )?([0-9]{1,5}):", region, re.M):
            n = int(match[1])
            if 1 <= n <= count and n not in out["reported_lines"]:
                out["reported_lines"].append(n)
            if len(out["reported_lines"]) >= 6:
                break
    return out


def _state(raw):
    blocks = [part.splitlines() for part in raw.split(b"\n\n") if part.startswith(b"Package: wps-office\n")]
    if not blocks:
        return "absent"
    if len(blocks) != 1:
        return "ambiguous"
    block = blocks[0]
    for key, value in ((b"Version: ", VERSION.encode()), (b"Architecture: ", b"amd64")):
        if [line for line in block if line.startswith(key)] != [key + value]:
            return "wrong-identity"
    values = [line for line in block if line.startswith(b"Status: ")]
    if len(values) != 1:
        return "ambiguous"
    return next((key for key in ("half-installed", "unpacked", "half-configured", "triggers-awaited",
                                  "triggers-pending", "installed")
                 if values[0] == b"Status: install ok " + key.encode()), "other")


def _eligible(plan, row):
    old = plan.get("old", {})
    guest = row.get("guest", {})
    return (plan.get("app") == "wps" and plan.get("legacy") is False and plan.get("package") == PACKAGE
            and (old.get("size"), old.get("sha256"), old.get("version")) == (SIZE, DEB_SHA, VERSION)
            and row.get("qmp_readonly") is True and row.get("submitted") is True
            and row.get("events", [])[:3] == ["session", "review", "authorization"]
            and all(guest.get(k) is True for k in ("offline", "media_readonly", "input_verified",
                    "approval_exact", "request_digest", "uid_verified", "picker_package_unchanged")))


def diagnose(g, baseline, plan, row, raw_status):
    """Call only inside vm_run.inspect's old-stage read-only appliance.

    In particular a rejected transaction never opens a maintainer file.
    No positive diagnosis here can satisfy the host installation gate.
    """
    result = {"scope": "not-eligible"}
    try:
        if not _eligible(plan, row) or g.get_network():
            return result
        result.update(scope="authorized-old", target_state=_state(raw_status))
        logs = {k: _suffix(g, baseline, k) for k in LOGS}
        result["transaction"] = _logs(logs, None)
        if (result["target_state"] != "half-configured" or
                not result["transaction"]["half_after_configure"]):
            return result
        result["scope"] = "half-configured"
        status, body = _postinst(g)
        result["postinst_identity"] = status
        if body:
            result["transaction"] = _logs(logs, body)
            result["static_hints_only"] = _script(g, body)
        return result
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError):
        # Preserve the original failure and never include exception messages.
        result["read_incomplete"] = True
        return result
