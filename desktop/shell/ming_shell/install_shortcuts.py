"""User-only, data-only application shortcut events for the native desktop grid.

No root helper writes a home directory, and an event never supplies an
Exec line, a launcher path, a shell command or a desktop file to copy.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
import uuid

DESKTOP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,239}\.desktop\Z")
IDENTITY = re.compile(r"deb:[a-z0-9][a-z0-9+.-]{0,127}\Z")
PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,127}\Z")
EVENT = re.compile(r"event-[0-9]{20}-[a-f0-9]{32}\.json\Z")
SYSTEM_DIRS = (Path("/usr/share/applications"), Path("/usr/local/share/applications"))
MAX_EVENTS = 256
MAX_FILE = 128 * 1024
# The first four are the existing home icons; the rest are explicitly branded
# user-facing independent functions. Uninstalled/hidden aliases are omitted.
DEFAULT_GROUPS = (
    ("ming-files",), ("ming-browser", "firefox-esr", "firefox", "chromium"),
    ("ming-store",), ("ming-assistant", "ming-tea", "ming-agent-chat"),
    ("papyrus-workbench",), ("ming-care",), ("ming-music",),
    ("ming-photos",), ("ming-video",), ("ming-recorder",), ("ming-calculator",),
    ("ming-calendar",), ("ming-reader",), ("ming-notes",), ("ming-archive",),
    ("ming-backup",), ("ming-migrate",), ("ming-monitor",), ("ming-checksum",),
    ("ming-search",), ("ming-share",), ("ming-print",), ("ming-media-assist",),
    ("ming-updates",), ("ming-compat",), ("ming-terminal",),
    ("ming-settings", "ming-control-center"),
)

def app_id(desktop_id):
    stem = desktop_id[:-8]
    return "os.ming.app." + stem[5:] if stem.startswith("ming-") else stem


def default_ids(catalog):
    result = []
    for group in DEFAULT_GROUPS:
        for stem in group:
            key = app_id(stem + ".desktop")
            if key in catalog:
                result.append(key)
                break
    return tuple(dict.fromkeys(result))


# Default grouping only. The installed launcher registry and the existing
# auto-install ownership sidecar remain independent of these categories.
DEFAULT_FOLDERS = (
    ("文件与设备", ("ming-archive", "ming-backup", "ming-migrate", "ming-share", "ming-print")),
    ("系统工具", ("ming-monitor", "ming-checksum", "ming-updates", "ming-compat", "ming-terminal")),
)


def default_tiles(selected):
    """Use the existing v1 native folder format; keep all visible IDs exactly once."""
    # The store also loads this file standalone for writing shortcut events.
    from .desktop_grid import Tile
    selected = tuple(dict.fromkeys(selected))
    visible = set(selected)
    groups = []
    grouped = set()
    for name, stems in DEFAULT_FOLDERS:
        keys = (app_id(stem + ".desktop") for stem in stems)
        members = tuple(key for key in keys if key in visible)
        # A folder with one app collapses to a normal icon by the native contract.
        if len(members) > 1:
            groups.append((name, members))
            grouped.update(members)
    singles = [Tile(i, (key,)) for i, key in enumerate(
        key for key in selected if key not in grouped)]
    return tuple(singles + [Tile(len(singles) + i, members, name)
                            for i, (name, members) in enumerate(groups)])


def _owned_file(path, uid, maximum=MAX_FILE):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        facts = os.fstat(source.fileno())
        if (not stat.S_ISREG(facts.st_mode) or facts.st_uid != uid
                or facts.st_mode & 0o022 or facts.st_nlink != 1
                or not 0 < facts.st_size <= maximum):
            raise ValueError("unsafe shortcut record")
        data = source.read(maximum+1)
    if len(data) > maximum:
        raise ValueError("oversized shortcut record")
    return data


def _valid_event(action, identity, desktop_id):
    if not (action in ("install", "update", "remove")
            and isinstance(identity, str) and IDENTITY.fullmatch(identity)
            and isinstance(desktop_id, str)):
        return False
    if action == "remove":
        return desktop_id == ""
    return bool(DESKTOP_ID.fullmatch(desktop_id))


def _safe_launcher(app, event):
    """Match the currently visible, installed registry entry without activation."""
    path = Path(app.desktop_file)
    if path.name != event["desktop_id"] or app.app_id != app_id(path.name):
        return False
    try:
        if path.parent not in SYSTEM_DIRS:
            return False  # never pin an overriding user-owned launcher
        for parent in (path.parent, *path.parent.parents):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                return False
        _owned_file(path, 0, 256*1024)
        return True
    except (OSError, ValueError, RuntimeError):
        return False


class Inbox:
    """Per-user owned opt-out/intent/ownership sidecar, separate from v1 layout."""
    def __init__(self, *, home=None, config=None):
        self.home = Path(home or Path.home()).absolute()
        self.config = Path(config or os.environ.get("XDG_CONFIG_HOME") or self.home/".config")
        if not self.config.is_absolute():
            self.config = self.home/".config"
        self.directory = self.config/"ming"/"desktop-install-shortcuts"
        self.uid = os.getuid()
        self.home_override = home is not None

    def ensure(self):
        if self.uid == 0 or os.geteuid() != self.uid:
            raise PermissionError("shortcut state belongs to the ordinary session user")
        if not self.home_override:
            import pwd
            if self.home != Path(pwd.getpwuid(self.uid).pw_dir):
                raise PermissionError("shortcut home does not match session account")
        # No symlink/foreign-owned directory or path outside that user's home.
        relative = self.directory.relative_to(self.home)
        if ".." in relative.parts:
            raise ValueError("unsafe shortcut state directory")
        current = self.home
        facts = current.lstat()
        if not stat.S_ISDIR(facts.st_mode) or facts.st_uid != self.uid or facts.st_mode & 0o022:
            raise PermissionError("unsafe shortcut home")
        for name in relative.parts:
            current /= name
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                pass
            facts = current.lstat()
            if not stat.S_ISDIR(facts.st_mode) or facts.st_uid != self.uid or facts.st_mode & 0o022:
                raise PermissionError("unsafe shortcut directory")
        return self.directory

    def _read(self, path):
        return json.loads(_owned_file(path, self.uid))

    def _write(self, path, value):
        self.ensure()
        try:
            _owned_file(path, self.uid)
        except FileNotFoundError:
            pass
        raw = json.dumps(value, ensure_ascii=True, sort_keys=True).encode()
        if len(raw) > MAX_FILE:
            raise ValueError("shortcut state too large")
        fd, name = tempfile.mkstemp(dir=self.directory, prefix=".write-")
        try:
            with os.fdopen(fd, "wb") as target:
                target.write(raw); target.flush(); os.fsync(target.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)

    @property
    def preference(self):
        return self.directory/"preference.json"

    def enabled(self):
        try:
            self.ensure()
            record = self._read(self.preference)
            return record == {"enabled": True}
        except FileNotFoundError:
            return True
        except (OSError, ValueError, TypeError):
            return False  # corrupt/unsafe preference is not permission

    def set_enabled(self, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("invalid shortcut preference")
        self._write(self.preference, {"enabled": enabled})

    def enqueue(self, action, identity, desktop_id=""):
        if not _valid_event(action, identity, desktop_id):
            raise ValueError("invalid shortcut event")
        if action == "install" and not self.enabled():
            return False
        self.ensure()
        if sum(1 for p in self.directory.iterdir() if EVENT.fullmatch(p.name)) >= MAX_EVENTS:
            return False
        path = self.directory/("event-%020d-%s.json" % (time.time_ns(),uuid.uuid4().hex))
        self._write(path, {"action":action,"identity":identity,"desktop_id":desktop_id})
        return True

    @property
    def ownership(self):
        return self.directory/"ownership.json"

    def _owners(self):
        self.ensure()
        try:
            value = self._read(self.ownership)
        except FileNotFoundError:
            return {}
        if (not isinstance(value, dict) or len(value)>4096
                or any(not isinstance(k,str) or not IDENTITY.fullmatch(k)
                       or not isinstance(v,dict) or set(v)!={"app","slot"}
                       or not isinstance(v["app"],str) or not v["app"] or "/" in v["app"] or len(v["app"])>255
                       or type(v["slot"]) is not int or not 0<=v["slot"]<4096
                       for k,v in value.items()) or len({v["app"] for v in value.values()})!=len(value)):
            raise ValueError("invalid shortcut ownership")
        return value

    def invalidate_manual(self, old, new):
        """Clear auto ownership of any tile a user moved, grouped or removed."""
        try:
            owners = self._owners()
        except (OSError, ValueError, TypeError):
            return  # corrupt/unsafe records will also prevent automatic edits
        def tiles(entries):
            return {key: tile for tile in entries for key in tile.apps}
        before, after = tiles(old), tiles(new)
        remaining={k:v for k,v in owners.items() if before.get(v["app"])==after.get(v["app"])}
        if remaining != owners:
            self._write(self.ownership,remaining)  # before touching the user's layout

    def consume(self, layout, catalog, *, validate=_safe_launcher):
        if layout.read_only:
            return False
        try:
            owners=self._owners()
            paths=sorted(p for p in self.directory.iterdir() if EVENT.fullmatch(p.name))[:MAX_EVENTS]
        except (OSError, ValueError, TypeError):
            return False
        changed=False
        for path in paths:
            try:
                record=self._read(path)
                if not isinstance(record,dict) or set(record)!= {"action","identity","desktop_id"}:
                    continue
                action,identity,desktop_id=(record[k] for k in ("action","identity","desktop_id"))
                if not _valid_event(action,identity,desktop_id):
                    continue
                # Consume first: a crash cannot replay an installation after
                # the user has deliberately removed its shortcut.
                path.unlink()
                owned=owners.get(identity)
                old=owned["app"] if owned else None
                previous=layout.containing(old) if old else None
                if owned and (not previous or previous.folder or previous.slot!=owned["slot"]):
                    # A changed/restored/externally edited layout is no longer
                    # evidence of untouched auto ownership.
                    owners.pop(identity,None);self._write(self.ownership,owners)
                    old,previous=None,None
                if action=="remove":
                    if previous and not previous.folder:
                        owners.pop(identity,None);self._write(self.ownership,owners)
                        changed=layout.auto_remove(old) or changed
                    elif old:
                        owners.pop(identity,None);self._write(self.ownership,owners)
                    continue
                if not self.enabled() or (action=="update" and not previous):
                    continue
                key=app_id(desktop_id)
                app=catalog.get(key)
                if not app or not validate(app,record):
                    continue
                if layout.containing(key):
                    # Pre-existing manual or default entry is never claimed.
                    if action=="update" and previous and not previous.folder and old!=key:
                        owners.pop(identity,None);self._write(self.ownership,owners)
                        changed=layout.auto_remove(old) or changed
                    continue
                if action=="update" and previous and not previous.folder:
                    owners.pop(identity,None);self._write(self.ownership,owners)
                    changed=layout.auto_replace(old,key) or changed
                elif action=="install" and not previous:
                    changed=layout.auto_place(key) or changed
                else:
                    continue
                if layout.containing(key):
                    owners[identity]={"app":key,"slot":layout.containing(key).slot}
                    self._write(self.ownership,owners)
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return changed

def _dpkg(args):
    return subprocess.run(("/usr/bin/dpkg-query", "--admindir=/var/lib/dpkg", *args),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
        env={"PATH":"/usr/bin:/bin","LC_ALL":"C"}, timeout=12, check=False)


def deb_state(package, query=_dpkg):
    """Read only the installed package database, not the vendor or dependency list."""
    if not isinstance(package,str) or not PACKAGE.fullmatch(package):
        return None
    try:
        result=query(("-W","-f=${db:Status-Abbrev}\\t${Version}\\t${Architecture}",package))
        if result.returncode==0:
            parts=result.stdout.strip().split("\t")
            if len(parts)==3 and parts[0].strip() in ("ii","hi"):
                return True,parts[1],parts[2]
            if len(parts)==3 and parts[0].strip() in ("rc","pc","un","pn","rn"):
                return False,None,None
        if result.returncode==1 and not result.stdout.strip():
            # An absent package is not equivalent to a broken dpkg DB.
            health=query(("-W","-f=${db:Status-Abbrev}","dpkg"))
            if health.returncode==0 and health.stdout.strip() in ("ii","hi"):
                return False,None,None
    except (OSError,ValueError,subprocess.SubprocessError):
        pass
    return None


def deb_desktop(package, preferred=(), query=_dpkg):
    """Choose one visible primary, uniquely package-owned system desktop ID."""
    import configparser
    if not isinstance(package,str) or not PACKAGE.fullmatch(package):
        return ""
    try:
        result=query(("-L",package))
        if result.returncode or len(result.stdout)>2*1024*1024:
            return ""
        choices=set()
        for line in result.stdout.splitlines():
            path=Path(line)
            if path.parent not in SYSTEM_DIRS or not DESKTOP_ID.fullmatch(path.name):
                continue
            try:
                data=_owned_file(path,0,256*1024).decode("utf-8")
                parser=configparser.ConfigParser(interpolation=None,strict=True)
                parser.read_string(data)
                entry=parser["Desktop Entry"]
                if (entry.get("Type")!="Application" or not entry.get("Name")
                        or not entry.get("Exec") or any(entry.get(k,"").lower()=="true"
                            for k in ("Hidden","NoDisplay","Terminal"))):
                    continue
                owners=query(("-S",str(path)))
                lines=owners.stdout.strip().splitlines()
                if owners.returncode or len(lines)!=1:
                    continue
                owner,sep,reported=lines[0].partition(": ")
                if not sep or reported!=str(path) or owner.split(":")[0]!=package or ", " in owner:
                    continue
                choices.add(path.name)
            except (OSError,ValueError,UnicodeError,KeyError,configparser.Error):
                continue
        primary = {"wps-office": ("wps-office-wps.desktop",), "libreoffice": ("libreoffice-startcenter.desktop",)}
        for desktop in [*preferred,package+".desktop",*primary.get(package,())]:
            if isinstance(desktop,str) and desktop in choices:
                return desktop
        # A multi-launcher package without a declared primary is ambiguous.
        return next(iter(choices)) if len(choices)==1 else ""
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        return ""


def complete_deb(package, action, before, result, preferred=(), *, local=False,
                 state=deb_state, desktop=deb_desktop, inbox=None):
    """After the existing authorized install/removal readback, never before."""
    if not isinstance(result,dict) or not isinstance(package,str) or not PACKAGE.fullmatch(package):
        return False
    if local:
        if (result.get("action")!="install" or result.get("package")!=package
                or result.get("state") not in ("installed","installed_with_refresh_warning")
                or result.get("installed") is not True or result.get("launch_ready") is not True
                or (result.get("state")=="installed" and result.get("ok") is not True)):
            return False
        expected=(True,result.get("version"),result.get("architecture"))
        action="install" if before and before[0] is False else "update"
    else:
        if (result.get("ok") is not True or result.get("state") not in ("succeeded","refresh_warning")
                or result.get("action")!=action or action not in ("install","update","remove")):
            return False
        installed=result.get("installed_state")
        if not isinstance(installed,dict) or installed.get("installed") is not (action!="remove"):
            return False
        expected=(installed["installed"],installed.get("version"),installed.get("architecture"))
    if action=="install" and (before is None or before[0] is not False):
        return False
    if action=="update" and (before is None or before[0] is not True):
        return False
    if state(package)!=expected:
        return False
    identity="deb:"+package
    inbox=inbox or Inbox()
    if action=="remove":
        return inbox.enqueue(action,identity)
    selected=desktop(package,preferred)
    return bool(selected and inbox.enqueue(action,identity,selected))
