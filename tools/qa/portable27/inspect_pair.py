"""Read-only AppImage metadata probe. No mounting, execution or extraction to disk."""
import configparser
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shlex
import stat
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
import collect
sys.path.pop(0)
from packages import bounded

SIGNALS = {
    "privilege": rb"\b(?:sudo|pkexec|gksu|su -c|setuid|setcap|sudoers)\b",
    "sandbox-disable": rb"--(?:no-sandbox|disable-(?:setuid|gpu)-sandbox)|qtwebengine_disable_sandbox",
    "service": rb"\b(?:systemctl|service |crontab|launchctl|seaf-daemon|seaf-daemon-cli)\b",
    "autostart": rb"(?:\.config/autostart|xdg/autostart|autostart|enableautostart)",
    "network-tool": rb"\b(?:curl|wget|aria2c|xdg-open)\b",
    "dynamic-command": rb"(?:\beval |\b(?:sh|bash) -c |\bexecvp\b|\bpopen\b)",
    "credentials": rb"(?:keyring|libsecret|oauth|keychain)",
    "self-update": rb"(?:auto[_-]?updat|appimageupdate|zsync)",
    "web-engine": rb"(?:qtwebengine|chrome-sandbox|electron|chromium)",
    "integration": rb"(?:update-desktop-database|appimaged|xdg-desktop-menu|\.local/share/applications)",
}
SERVICE_PATH = re.compile(r"(?:^|/)(?:autostart|systemd|init\.d|polkit-1|sudoers\.d|cron\.d|dbus-1/services)/"
                          r"|\.(?:service|timer|socket|policy)$|(?:^|/)(?:chrome-sandbox|seaf-daemon)$", re.I)


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def guard():
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    collect.require(sys.flags.isolated and sys.dont_write_bytecode and os.getuid() == os.geteuid() != 0
                    and set(os.listdir("/sys/class/net")) == {"lo"}
                    and int(status["NoNewPrivs"]) == 1 and int(status["CapEff"], 16) == 0
                    and all(os.statvfs(p).f_flag & os.ST_RDONLY for p in ("/", "/packets", HERE)),
                    "wrong-isolation")


def image_offset(installer, path):
    app = installer.AppImageInstaller(architecture="amd64")
    with app._source(path) as (_, stream, size, arch):
        stream.seek(0)
        header = installer.ELF_HEADER.unpack(stream.read(installer.ELF_HEADER.size))
        end = header[6] + header[11] * header[12]
        stream.seek(end - header[11])
        section = installer.SECTION_HEADER.unpack(stream.read(header[11]))
        offset = max(end, section[4] + section[5])
        collect.require(arch == "amd64" and offset < size, "unsupported-runtime")
        stream.seek(0)
        runtime = stream.read(min(offset, 4 * 1024**2))
        return offset, runtime


def resolve(entries, path):
    seen = []
    for _ in range(16):
        collect.require(path in entries and path not in seen and not path.startswith(("/", "-", "../")),
                        "invalid-link")
        seen.append(path)
        entry = entries[path]
        if entry.mode.startswith("-"):
            return path, entry
        collect.require(entry.mode.startswith("l") and not entry.link.startswith("/"), "external-link")
        path = posixpath.normpath(posixpath.join(posixpath.dirname(path), entry.link))
    raise collect.Refused("link-depth")


def signals(raw):
    raw = raw.lower()
    return sorted(k for k, pattern in SIGNALS.items() if re.search(pattern, raw))


def executable(path, entry, read):
    collect.require("x" in entry.mode and entry.size <= 128 * 1024**2, "entry-mode-or-size")
    data = read(path, entry)
    if data.startswith(b"#!"):
        kind = "script"
    elif data.startswith(b"\x7fELF\x02\x01\x01") and data[18:20] == b"\x3e\x00":
        kind = "amd64-elf"
    else:
        kind = "other"
    return dict(path=path, kind=kind, sha256=hashlib.sha256(data).hexdigest(), signals=signals(data))


def desktop(path, entry, read, brand):
    collect.require(entry.size <= 65536, "desktop-size")
    raw = read(path, entry)
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read_string(raw.decode("utf-8-sig"))
    row = parser["Desktop Entry"]
    if row.get("Type") != "Application" or row.getboolean("NoDisplay", False) or row.getboolean("Hidden", False):
        return None
    argv = shlex.split(row.get("Exec", ""))
    collect.require(argv and len(argv[0]) <= 200 and argv[0].isprintable(), "desktop-command")
    identity = " ".join((path, argv[0], row.get("Name", ""), row.get("Name[zh_CN]", ""))).casefold()
    command = argv[0] if re.fullmatch(r"[A-Za-z0-9_+. /-]+", argv[0]) else "<redacted>"
    return dict(path=path, command=command, brand_hint=brand in identity, argument_count=len(argv) - 1,
                terminal=row.getboolean("Terminal", False), dbus=row.getboolean("DBusActivatable", False),
                exec_sha256=hashlib.sha256(row["Exec"].encode()).hexdigest(), signals=signals(raw))


def analyze(entries, read, brand):
    hazards, hints, desktops, programs = set(), [], [], {}
    for path, entry in entries.items():
        collect.require(len(path) <= 512 and path.isprintable(), "unsafe-name")
        if entry.mode[0] not in "-ld":
            hazards.add("special-file")
        if entry.mode[0] != "l" and any(c in entry.mode for c in "sS"):
            hazards.add("set-id")
        if entry.mode[0] != "l" and entry.mode[8] == "w":
            hazards.add("world-writable")
        if entry.mode[0] == "l":
            dest = posixpath.normpath(posixpath.join(posixpath.dirname(path), entry.link))
            if dest == ".." or dest.startswith(("../", "/")) or not entry.link.isprintable():
                hazards.add("external-link")
        if SERVICE_PATH.search(path):
            hints.append(path)
    for path in sorted(entries):
        if path.endswith(".desktop") and ("/" not in path or path.startswith("usr/share/applications/")):
            real, entry = resolve(entries, path)
            if any(d["path"] == real for d in desktops):
                continue
            collect.require(len(desktops) < 10, "desktop-count")
            row = desktop(real, entry, read, brand)
            if row:
                desktops.append(row)
    collect.require(desktops, "no-desktop")
    if not any(row["brand_hint"] for row in desktops):
        hazards.add("unrecognized-desktop-brand")
    real, entry = resolve(entries, "AppRun")
    programs[real] = executable(real, entry, read)
    for row in desktops:
        name = PurePosixPath(row["command"]).name
        if not re.fullmatch(r"[A-Za-z0-9_+.][-A-Za-z0-9_.+]{0,159}", name):
            hazards.add("unresolved-exec")
            continue
        if name in ("sh", "bash", "env", "pkexec", "sudo", "python3") or row["command"].startswith("/"):
            hazards.add("indirect-or-absolute-exec")
        candidates = [k for k in entries if PurePosixPath(k).name == name and entries[k].mode[0] in "-l"]
        if not candidates:
            hazards.add("unresolved-exec")
        for path in candidates:
            real, entry = resolve(entries, path)
            if real not in programs:
                collect.require(len(programs) < 12, "program-count")
                programs[real] = executable(real, entry, read)
    # Include launcher hooks even when a compiled AppRun obscures the next hop.
    hooks = [p for p, e in entries.items() if e.mode.startswith("-") and
             (p.startswith(("apprun-hooks/", "AppRun.")) or p.startswith("usr/bin/") and p.endswith(".sh"))]
    if len(hooks) > 16:
        hazards.add("partial-hook-review")
    for hook in sorted(hooks)[:16]:
        entry = entries[hook]
        if hook in programs:
            continue
        if entry.size > 1024**2:
            hazards.add("oversized-hook")
            continue
        data = read(hook, entry)
        programs[hook] = dict(path=hook, kind="hook", sha256=hashlib.sha256(data).hexdigest(),
                              signals=signals(data))
    for row in [*desktops, *programs.values()]:
        hazards.update(set(row["signals"]) & {"privilege", "sandbox-disable"})
        if row.get("kind") == "other":
            hazards.add("unknown-entry-format")
    return dict(entries=len(entries), app_run=resolve(entries, "AppRun")[0], desktop=desktops,
                programs=list(programs.values()), service_or_sandbox_paths=sorted(hints)[:40],
                service_or_sandbox_count=len(hints), review_flags=sorted(hazards),
                sandbox="not-enforced-by-appimage-manager", runtime_sandbox_verified=False,
                service_activity_verified=False, startup_chain_verified=False)


def inspect(brand, pin, file, audit, installer):
    info = file.lstat()
    collect.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == pin["size"]
                    and stat.S_IMODE(info.st_mode) == 0o400 and info.st_uid == os.getuid(), "wrong-file")
    with file.open("rb") as stream:
        digest = installer.AppImageInstaller._digest(stream)
    collect.require(digest == pin["sha256"], "wrong-hash")
    offset, runtime = image_offset(installer, file)
    command = ["/usr/bin/unsquashfs", "-offset", str(offset), "-processors", "1", "-no-progress", "-no-wildcards"]
    raw = bounded(command + ["-lln", str(file)], limit=8 * 1024**2, seconds=75)
    collect.require(all(audit.LISTING.fullmatch(line) for line in raw.decode().splitlines() if line),
                    "unexpected-listing")
    entries = audit.parse_listing(raw)

    def read(path, entry):
        data = bounded(command + ["-cat", str(file), path], limit=entry.size, seconds=60)
        collect.require(len(data) == entry.size, "truncated-entry")
        return data

    return dict(brand=brand, sha256=digest, type="AppImage-2", architecture="amd64", offset=offset,
                runtime_signals=signals(runtime), inspected=True, **analyze(entries, read, brand))


def main(brand):
    guard()
    audit = module("portable_squash", ROOT / "tools/qa/beta-audit27/audit.py")
    installer = module("portable_appimage", ROOT / "assets/ming-appimage-installer.py")
    result = {}
    for label in collect.LABELS:
        pin = collect.catalog()[brand][label]
        try:
            result[label] = inspect(brand, pin, Path("/packets") / (label + ".AppImage"), audit, installer)
        except Exception as exc:
            code = str(exc) if isinstance(exc, collect.Refused) else type(exc).__name__
            if isinstance(exc, installer.AppImageError):
                code = "installer-" + exc.state.replace("_", "-")
            result[label] = dict(brand=brand, sha256=pin["sha256"], inspected=False, reason=code)
    print(json.dumps(result))


if __name__ == "__main__":
    main(sys.argv[1])
