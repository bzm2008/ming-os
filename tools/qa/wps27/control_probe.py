"""Read-only WPS control archive and integration 09 filesystem preflight.

No shell evaluation. The command AST, archive filenames, environment, literals
and original script remain in memory; only classifications leave the worker.
"""
from collections import defaultdict
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile


ISO_SIZE = 1873260544
ISO_SHA = "e9b1399f12e319a573e76816d07607e9bc9f755df5f20dee40b481cc7ff62115"
DEB_SIZE = 574534378
DEB_SHA = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
POST_SHA = "dd6be003e90c7508caf17ac466eb60d8448cb4c261f140b88c58d206fda095ef"
VERSION = "12.1.2.30327.AK.preread.sw"
PATHS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
BUILTINS = set(("""
: . [ alias bg bind break builtin caller cd command compgen complete compopt continue declare
dirs disown echo enable eval exec exit export false fc fg getopts hash help history jobs kill
let local logout mapfile popd printf pushd pwd read readarray readonly return set shift shopt
source suspend test times trap true type typeset ulimit umask unalias unset wait
""").split())
# Package hints for *missing* public commands only. For a matched executable,
# the owner must come from the ISO's installed dpkg records, including aliases.
GROUPS = {
    "base": {
        "coreutils": "arch b2sum base32 base64 basename cat chgrp chmod chown chroot cksum comm cp csplit cut date dd df dir dircolors dirname du env expand expr factor fmt fold groups head hostid id install join link ln logname ls md5sum mkdir mkfifo mktemp mv nice nl nohup nproc numfmt od paste pathchk printenv readlink realpath rm rmdir seq sha1sum sha256sum sha512sum shred shuf sleep sort split stat stdbuf stty sum sync tac tail tee timeout touch tr truncate tsort tty uname unexpand uniq unlink uptime users wc who whoami yes",
        "util-linux": "flock getopt lsblk lscpu findmnt mountpoint renice runuser setsid setpriv su whereis",
        "findutils": "find xargs", "grep": "grep egrep fgrep", "sed": "sed", "diffutils": "cmp diff",
        "procps": "free pgrep pkill ps sysctl", "psmisc": "fuser killall pstree", "file": "file",
        "debianutils": "which run-parts", "hostname": "hostname domainname", "bash": "bash", "dash": "sh dash",
        "tar": "tar", "gzip": "gzip gunzip zcat", "xz-utils": "xz", "unzip": "unzip", "zip": "zip",
        "binutils": "strings objdump readelf nm", "patch": "patch", "cpio": "cpio",
        "pcre2-utils": "pcre2grep", "gawk": "gawk", "jq": "jq",
        "bc": "bc", "mawk": "awk mawk", "xxd": "xxd", "ed": "ed",
        "uuid-runtime": "uuidgen", "gettext-base": "gettext envsubst", "bsdextrautils": "hexdump column",
    },
    "runtime": {
        "python3-minimal": "python3", "python3.13-minimal": "python3.13", "perl-base": "perl",
        "libc-bin": "getent ldd ldconfig locale iconv getconf", "openssl": "openssl", "xmlstarlet": "xmlstarlet",
        "libxml2-utils": "xmllint", "ruby": "ruby", "nodejs": "node", "php-cli": "php",
    },
    "desktop": {
        "desktop-file-utils": "desktop-file-install desktop-file-edit desktop-file-validate update-desktop-database",
        "xdg-utils": "xdg-desktop-menu xdg-desktop-icon xdg-mime xdg-icon-resource xdg-open xdg-settings xdg-email xdg-screensaver",
        "xdg-user-dirs": "xdg-user-dir xdg-user-dirs-update", "shared-mime-info": "update-mime-database",
        "cups-client": "lpstat lpoptions", "xauth": "xauth", "x11-xkb-utils": "setxkbmap",
        "gtk-update-icon-cache": "gtk-update-icon-cache gtk4-update-icon-cache",
        "libgtk-3-bin": "gtk-launch gtk-query-settings gtk-encode-symbolic-svg",
        "libgtk-4-bin": "gtk4-launch", "libgtk-3-common": "update-icon-caches",
        "libglib2.0-bin": "gsettings gio gdbus glib-compile-schemas glib-compile-resources",
        "menu": "update-menus", "dconf-cli": "dconf", "libnotify-bin": "notify-send",
        "x11-utils": "xprop xdpyinfo xwininfo xmessage", "x11-xserver-utils": "xset xrandr xrdb xhost",
        "zenity": "zenity", "kdialog": "kdialog", "xdotool": "xdotool", "wmctrl": "wmctrl",
        "dbus-bin": "dbus-send", "dbus-x11": "dbus-launch", "imagemagick": "convert identify",
    },
    "fonts": {"fontconfig": "fc-cache fc-list fc-match fc-scan", "xfonts-utils": "mkfontdir mkfontscale update-fonts-dir", "fontforge": "fontforge"},
    "system": {
        "systemd": "systemctl systemd-run loginctl hostnamectl systemd-detect-virt journalctl",
        "dpkg": "dpkg dpkg-query dpkg-deb dpkg-divert update-alternatives dpkg-trigger dpkg-maintscript-helper",
        "dpkg-dev": "dpkg-architecture", "apt": "apt apt-get apt-cache", "debconf": "debconf-communicate",
        "lsb-release": "lsb_release", "init-system-helpers": "update-rc.d invoke-rc.d service",
        "sudo": "sudo", "pkexec": "pkexec", "passwd": "usermod useradd groupadd chage",
        "adduser": "adduser addgroup", "e2fsprogs": "lsattr chattr", "attr": "setfattr getfattr",
        "acl": "setfacl getfacl", "libcap2-bin": "getcap setcap", "udev": "udevadm",
        "pciutils": "lspci", "dmidecode": "dmidecode", "lsof": "lsof", "kmod": "modprobe lsmod",
        "cron": "crontab", "apparmor": "apparmor_parser", "sysvinit-utils": "pidof",
    },
    "network": {"wget": "wget", "curl": "curl", "iproute2": "ip ss", "net-tools": "ifconfig netstat",
                "iputils-ping": "ping", "openssh-client": "ssh scp"},
    "compatibility": {None: "python python2 python2.7 gconftool gconftool-2 gnome-open kde-open kde-open5 kbuildsycoca5 update-icon-cache gtk-update-icon-cache-3.0 x-www-browser x-terminal-emulator rpm yum pacman zypper chkconfig"},
}
PUBLIC = {cmd: (group, package) for group, packages in GROUPS.items()
          for package, commands in packages.items() for cmd in commands.split()}
PROVIDERS = {pkg for _, pkg in PUBLIC.values() if pkg} | {
    "libgtk-3-0t64", "libgtk-4-1", "gtk-update-icon-cache", "libglib2.0-0t64",
    "libgtk2.0-bin", "libgtk-3-0", "firefox-esr", "xfce4-terminal", "dbus", "systemd-sysv",
    "libgtk-4-common", "libgtk-3-bin", "hicolor-icon-theme", "xfonts-utils", "perl", "python3",
}


def check(ok):
    if not ok:
        raise ValueError("control probe refused")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def trusted(path, size, digest):
    meta = path.lstat()
    check(stat.S_ISREG(meta.st_mode) and meta.st_size == size and path.resolve() == path)
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            h.update(block)
    check(h.hexdigest() == digest)


def run(args, stdin=b"", limit=32*1024**2, seconds=60):
    result = subprocess.run(args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            check=True, timeout=seconds, cwd="/tmp", env={"PATH": "/usr/bin:/bin",
                                                                      "LC_ALL": "C", "HOME": "/tmp"})
    check(len(result.stdout) <= limit)
    return result.stdout


def control(data):
    check(len(data) <= 8*1024**2)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        hits = [m for m in archive if m.name in ("postinst", "./postinst")]
        check(len(hits) == 1)
        entry = hits[0]
        check(entry.isfile() and entry.uid == entry.gid == 0 and not entry.mode & 0o6022
              and 0 < entry.size < 512*1024)
        raw = archive.extractfile(entry).read()
        check(len(raw) == entry.size and sha(raw) == POST_SHA)
        return raw


def listing(raw):
    nodes = {}
    for line in raw.decode("utf8", "replace").splitlines():
        # Numeric ownership; accept only known SquashFS row layouts.
        m = re.fullmatch(r"([-ld][rwxSsTt-]{9})\s+(\d+)/\s*(\d+)\s+\d+\s+"
                         r"\d{4}-\d\d-\d\d\s+\d\d:\d\d(?::\d\d)?\s+squashfs-root(/.*)", line)
        if not m:
            continue
        mode, uid, gid, value = m.groups()
        target = ""
        if mode[0] == "l":
            value, sep, target = value.partition(" -> ")
            check(sep and target)
        check(value not in nodes)
        nodes[value] = (mode, uid == gid == "0", target)
    check(all(path in nodes for path in ("/usr/bin", "/usr/sbin", "/bin", "/etc/alternatives")))
    return nodes


def resolve(nodes, path):
    # Never use the host realpath for a target in the guest. Resolve every
    # component, including /bin -> usr/bin and /etc/alternatives chains.
    remaining = path.split("/")
    stack, links, unsafe = [], 0, False
    while remaining:
        piece = remaining.pop(0)
        if piece in ("", "."):
            continue
        if piece == "..":
            if not stack:
                return "unresolved", None, links
            stack.pop()
            continue
        key = "/" + "/".join(stack + [piece])
        if key not in nodes:
            return "absent", None, links
        mode, owned, link = nodes[key]
        if not owned or (not link and (mode[5] == "w" or mode[8] == "w")):
            unsafe = True
        if link:
            links += 1
            if links > 40:
                return "unresolved", None, links
            remaining = link.split("/") + remaining
            if link.startswith("/"):
                stack.clear()
        else:
            if remaining and mode[0] != "d":
                return "unresolved", None, links
            stack.append(piece)
    key = "/" + "/".join(stack)
    mode = nodes.get(key, ("",))[0]
    if unsafe:
        return "unsafe", key, links
    return ("present" if mode.startswith("-") and any(c in "xst" for c in mode[3::3])
            else "non-executable"), key, links


def dpkg_owners(root):
    db = root / "var/lib/dpkg"
    status = db / "status"
    check(status.resolve() == status and status.is_file() and status.stat().st_size < 16*1024**2)
    installed = set()
    for section in status.read_bytes().split(b"\n\n"):
        if b"Status: install ok installed" not in section.splitlines():
            continue
        hit = re.search(rb"^Package: ([a-z0-9.+-]+)$", section, re.M)
        if hit:
            installed.add(hit[1].decode())
    check({"coreutils", "dpkg", "bash", "file", "mawk", "python3-minimal"} <= installed)
    owners = defaultdict(set)
    for path in (db / "info").glob("*.list"):
        check(path.is_file() and path.resolve() == path and path.stat().st_size <= 8*1024**2)
        pkg = path.stem.split(":")[0]
        if pkg not in installed:
            continue
        for value in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if value.startswith(("/bin/", "/sbin/", "/lib/")):
                value = "/usr" + value
            if value.startswith(("/usr/", "/etc/alternatives/")):
                owners[value].add(pkg)
    check(len(owners) > 100)
    return owners


def lookup(nodes, owners, head):
    name = head.split("/")[-1]
    group, hint = PUBLIC.get(name, ("unknown", None))
    if name not in PUBLIC:
        group = "case-variant" if name.lower() in PUBLIC else "unlisted"
    absolute = head.startswith("/")
    if "/" in head and (not absolute or head.rsplit("/", 1)[0] not in PATHS):
        return {"area": group, "state": "outside-standard-path"}
    paths = (head,) if absolute else tuple(folder + "/" + head for folder in PATHS)
    record = {"area": group, "state": "missing"}
    for path in paths:
        state, actual, links = resolve(nodes, path)
        if state == "absent":
            continue
        record["symlink"] = bool(links)
        record["state"] = state
        if state != "present":
            break
        direct = owners.get(path, set())
        final = owners.get(actual, set())
        record["owner"] = sorted({p if p in PROVIDERS else "other-installed-package"
                                  for p in (final or direct)})
        if direct and direct != final:
            record["alias_owner"] = sorted({p if p in PROVIDERS else "other-installed-package"
                                             for p in direct})
        break
    if record["state"] == "missing" and name in PUBLIC:
        record["missing_tool"] = name
        if hint:
            record["apt_hint"] = hint
    return record


def parse(raw):
    # shfmt is a parser. No shell, -c, source, expansion or executable bit.
    check(len(raw) <= 512*1024)
    tree = json.loads(run(["/usr/bin/shfmt", "-ln", "bash", "--to-json"], raw, seconds=15))
    check(tree.get("Type") == "File")
    return tree


def literal(word, constants=None):
    parts = word.get("Parts", [])
    if not parts:
        return None
    result = []
    for part in parts:
        kind = part.get("Type")
        if kind in ("Lit", "SglQuoted"):
            if part.get("Dollar"):
                return None
            result.append(part.get("Value", ""))
        elif kind == "DblQuoted":
            inner = literal(part, constants)
            if inner is None:
                return None
            result.append(inner)
        elif kind == "ParamExp" and constants and not any(
                k in part for k in ("Exp", "Slice", "Repl", "Length", "Index", "Excl")):
            value = constants.get(part.get("Param", {}).get("Value"))
            if value is None:
                return None
            result.append(value)
        else:
            return None
    return "".join(result)


def visit(obj, scope=0, substitution=False, offset=0):
    if isinstance(obj, list):
        for child in obj:
            yield from visit(child, scope, substitution, offset)
    elif isinstance(obj, dict):
        kind = obj.get("Type")
        if kind in ("CmdSubst", "ProcSubst"):
            substitution = True
        if kind in ("FuncDecl", "CallExpr", "DeclClause"):
            line = obj["Pos"]["Line"] + offset
            yield obj, line, scope, substitution
            if kind == "FuncDecl":
                scope = line
        for key, child in obj.items():
            if key not in ("Pos", "End", "Comments"):
                yield from visit(child, scope, substitution, offset)


def heads(args):
    """Yield command positions, never ordinary arguments or output strings."""
    start = 0
    while start < len(args):
        head = args[start]
        yield head, start
        if not head:
            return
        name = head.split("/")[-1]
        if name == "find":
            for n in range(start + 1, len(args) - 1):
                if args[n] in ("-exec", "-execdir", "-ok", "-okdir"):
                    yield args[n+1], n+1
            return
        if name not in ("command", "exec", "sudo", "env", "nice", "timeout", "nohup", "xargs", "runuser"):
            return
        start += 1
        while start < len(args):
            arg = args[start]
            if not arg:
                break
            if name == "command" and arg in ("-v", "-V"):
                return
            if arg == "--":
                start += 1
                break
            if arg in ("-u", "-g", "-n", "-s", "-k", "-I", "-P", "-L", "--user", "--group"):
                start += 2
            elif arg.startswith("-") or (name == "env" and "=" in arg):
                start += 1
            else:
                break
        if name == "timeout":
            start += 1


def region(line):
    if line < 230:
        return "initialization"
    if line < 550:
        return "integration"
    if line < 1000:
        return "session"
    if line < 1430:
        return "resources"
    if line <= 1525:
        return "configuration-tail"
    return "other"


def inventory(tree, nodes, owners):
    expressions = list(visit(tree))
    declarations = defaultdict(set)
    bindings = defaultdict(set)
    for obj, line, _, _ in expressions:
        if obj["Type"] == "FuncDecl":
            declarations[obj["Name"]["Value"]].add(line)
        assignments = obj.get("Args", []) if obj["Type"] == "DeclClause" else obj.get("Assigns", [])
        for assignment in assignments:
            key = assignment.get("Name", {}).get("Value")
            if key:
                bindings[key].add(None if assignment.get("Append") else literal(assignment.get("Value", {})))
    constants = {key: next(iter(items)) for key, items in bindings.items() if len(items) == 1 and None not in items}
    invoked, external, unknown, nested = [], [], [], []
    for obj, line, scope, sub in expressions:
        if obj["Type"] != "CallExpr" or not obj.get("Args"):
            continue
        args = [literal(arg) for arg in obj["Args"]]
        for name, pos in heads(args):
            line = obj["Args"][pos].get("Pos", {}).get("Line", line)
            derived = False
            if name is None:
                name = literal(obj["Args"][pos], constants)
                derived = True
            if not name:
                unknown.append((line, scope, sub, "dynamic"))
                continue
            base = name.split("/")[-1]
            if name in declarations and not pos:
                for definition in declarations[name]:
                    invoked.append((line, scope, definition, sub))
                continue
            if name not in BUILTINS or (pos and args[0] not in ("exec", "command")):
                external.append((line, scope, sub, name, derived, bool(pos)))
            if base in ("source", ".", "eval"):
                unknown.append((line, scope, sub, "indirect"))
            if base in ("bash", "sh", "dash", "su", "runuser"):
                for n in range(pos+1, len(args)-1):
                    if args[n] not in ("-c", "--command", "-lc", "-ec"):
                        continue
                    snippet = args[n+1]
                    if snippet and len(snippet) <= 8192 and len(nested) < 24:
                        nested.append((snippet, obj["Args"][n+1]["Pos"]["Line"], scope))
                    else:
                        unknown.append((line, scope, sub, "shell-string"))
                    break
    # A quoted constant passed to a shell may itself contain commands. Parse
    # it separately with the same inert parser, retaining the enclosing line.
    for snippet, start, scope in nested:
        try:
            parts = list(visit(parse(snippet.encode()), scope=scope, offset=start-1))
        except (ValueError, subprocess.SubprocessError, KeyError):
            unknown.append((start, scope, False, "shell-string"))
            continue
        for obj, line, _, sub in parts:
            if obj["Type"] == "CallExpr":
                for name, pos in heads([literal(arg) for arg in obj.get("Args", [])]):
                    if not name or name in (".", "source", "eval", "bash", "su", "sh"):
                        unknown.append((start, scope, sub, "shell-string"))
                    elif name not in BUILTINS:
                        external.append((line, scope, sub, name, False, True))

    # Keep the case-sensitive call graph internal. Refer to vendor functions
    # by declaration and call line only. No symbols, values or paths escape.
    def callers(scope):
        pending = {scope} if scope else set()
        seen, lines = set(), set()
        while pending:
            item = pending.pop()
            if item in seen:
                continue
            seen.add(item)
            for at, parent, target, _ in invoked:
                if target == item:
                    lines.add(at)
                    if parent:
                        pending.add(parent)
        return sorted(lines)

    def location(line, scope, sub):
        row = dict(line=line, region=region(line), substitution=sub)
        if scope:
            row.update(function_line=scope, called_at=callers(scope))
        return row

    check(0 < len(external) <= 4096 and len(invoked) + len(unknown) <= 4096)
    records = []
    for line, scope, sub, name, derived, wrapped in external:
        row = location(line, scope, sub)
        row.update(lookup(nodes, owners, name), assignment_hint=derived, wrapped=wrapped)
        records.append(row)
    return {
        "external": sorted(records, key=lambda row: row["line"]),
        "function_calls": [dict(location(line, scope, sub), definition_line=definition)
                           for line, scope, definition, sub in invoked],
        "unresolved": [dict(location(line, scope, sub), reason=reason) for line, scope, sub, reason in unknown],
        "static_only": True, "execution_confirmed": False, "root_cause_confirmed": False,
    }


def main():
    result = {"complete": False, "stage": "isolation"}
    try:
        check(sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() != 0
              and Path("/.dockerenv").exists() and set(os.listdir("/sys/class/net")) == {"lo"})
        iso = Path("/media/ming-os-27.0.0-amd64.iso")
        deb = Path("/packet/official.deb")
        result["stage"] = "iso"
        trusted(iso, ISO_SIZE, ISO_SHA)
        result["stage"] = "deb"
        trusted(deb, DEB_SIZE, DEB_SHA)
        fields = run(["/usr/bin/dpkg-deb", "--showformat=${Package}\t${Version}\t${Architecture}",
                      "--show", str(deb)], limit=1024).decode()
        check(fields == "wps-office\t" + VERSION + "\tamd64")
        result["stage"] = "control"
        raw = control(run(["/usr/bin/dpkg-deb", "--ctrl-tarfile", str(deb)], limit=8*1024**2))
        result["stage"] = "syntax"
        tree = parse(raw)
        check(any(node["Type"] == "FuncDecl" for node, _, _, _ in visit(tree)))
        result["stage"] = "squashfs"
        with tempfile.TemporaryDirectory(dir="/scratch") as temp:
            squash = Path(temp) / "fs"
            run(["/usr/bin/xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                 "/live/filesystem.squashfs", str(squash)], seconds=125)
            result["stage"] = "listing"
            nodes = listing(run(["/usr/bin/unsquashfs", "-processors", "2", "-lln", str(squash)],
                                limit=64*1024**2, seconds=90))
            result["stage"] = "packages"
            root = Path(temp) / "metadata"
            run(["/usr/bin/unsquashfs", "-processors", "2", "-no-progress", "-no-xattrs",
                 "-d", str(root), str(squash), "var/lib/dpkg/status", "var/lib/dpkg/info/*.list"],
                seconds=90)
            owners = dpkg_owners(root)
            result["stage"] = "alias-check"
            result["controls"] = {
                label: lookup(nodes, owners, name) for label, name in (
                    ("file-kind", "file"), ("text-processor", "awk"), ("system-runtime", "python3"),
                    ("icon-cache", "gtk-update-icon-cache"))}
            result["stage"] = "analysis"
            report = inventory(tree, nodes, owners)
            check(any(1430 <= n["line"] <= 1525 for n in report["external"] + report["function_calls"]))
            result.update(report, complete=True, stage="review-required")
            if not all(row["state"] == "present" for row in result["controls"].values()):
                result.update(complete=False, stage="alias-review")
    except Exception:
        pass
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
