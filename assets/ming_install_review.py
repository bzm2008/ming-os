"""Shared, non-interactive checks used before and after graphical authorization.

No file path, package name, URL, executable, version or command is supplied by
the approval response. It can only confirm one locally computed transaction.
"""
import contextlib
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import stat
import sys
import time

DIGEST = re.compile(r"[a-f0-9]{64}")
NAME = re.compile(r"[a-z0-9][a-z0-9+.-]{0,179}")
VERSION = re.compile(r"[0-9][a-zA-Z0-9.+:~-]{0,239}")
MAXIMUM = 2 * 1024**3
MARGIN = 64 * 1024**2
OFFLINE_METHODS = "/usr/local/lib/ming-os/apt-file-methods"
STAGED = re.compile(r"[a-f0-9]{32}-([a-f0-9]{64})\.deb")
STAGES = ("ming-os", "store", "local-deb")
PRIVATE_STAGE = "ming-local-deb-private"
STAGE_ERROR = "安装暂存目录的所有者或权限不符合要求。请检查个人目录，未提交安装。"
APT_OPTIONS = (
    "-o", "Acquire::AllowInsecureRepositories=false",
    "-o", "Acquire::AllowDowngradeToInsecureRepositories=false",
    "-o", "Acquire::AllowWeakRepositories=false",
    "-o", "APT::Get::AllowUnauthenticated=false",
    "-o", "APT::Get::AllowDowngrades=false",
    "-o", "APT::Get::AllowChangeHeldPackages=false",
)
CHANGED = "安装包、依赖、来源或下载量已变化。请重新检查后再确认。"
OFFLINE = "需要联网下载缺少的软件包，请连接网络后重新检查。"
MISSING = "无法核实依赖和来源，本次未安装。请刷新软件源后重新检查。"


class Refused(ValueError):
    def __init__(self, message, code="dependency_failed"):
        self.code = code
        super().__init__(message)


# The installers for these desktop clients can try to close a running
# session. Never send process signals. Inspect only the executable path, not
# the command line, environment, user or contents of an open document.
INTERACTIVE_CLIENTS = {
    "bytedance-feishu-stable": ("/opt/bytedance/feishu/", "飞书"),
    "com.alibabainc.dingtalk": ("/opt/apps/com.alibabainc.dingtalk/", "钉钉"),
    "workbuddy": ("/opt/WorkBuddy/", "WorkBuddy"),
    "wps-office": ("/opt/kingsoft/", "WPS Office"),
}


def ensure_client_closed(package, proc=Path("/proc")):
    if package not in INTERACTIVE_CLIENTS:
        return
    root, display = INTERACTIVE_CLIENTS[package]
    try:
        for path in proc.iterdir():
            if not path.name.isdigit():
                continue
            try:
                program = os.readlink(path / "exe")
            except (FileNotFoundError, ProcessLookupError):
                continue  # process exited, or a kernel thread with no executable
            if program.startswith(root):
                hint = ("可在控制中心的“后台应用”中打开 WorkBuddy 菜单，选择“退出”。"
                        if package == "workbuddy" else "")
                raise Refused("请先保存工作并完全退出%s，包括后台应用，再重试。" % display + hint,
                              "application_running")
    except OSError:
        raise Refused("暂时无法检查%s是否已退出，未执行软件包操作。" % display, "package_busy") from None


def load():
    path = Path(__file__).resolve().with_name("ming_apt_plan.py")
    if path.is_symlink() or not path.is_file():
        raise Refused(MISSING)
    spec = importlib.util.spec_from_file_location("ming_apt_plan", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def approval(plan):
    fingerprint = plan["digest"]
    count = plan["download_bytes"]
    if not DIGEST.fullmatch(fingerprint) or type(count) is not int or count < 0:
        raise Refused(MISSING)
    return hashlib.sha256((fingerprint + ":" + str(count)).encode("ascii")).hexdigest()


def route_available(root=Path("/sys/class/net")):
    # Absence of a non-loopback link is definitive. A link alone is never
    # advertised as proof of Internet connectivity or repository availability.
    try:
        for device in root.iterdir():
            if device.name == "lo":
                continue
            try:
                if (device/"operstate").read_text().strip() in ("up", "unknown", "dormant"):
                    return True
            except OSError:
                continue
    except OSError:
        # A platform without sysfs is unknown. The download-only operation
        # below must still succeed before any package can change.
        return True
    return False


def check(plan, *, expected=None, online=route_available, space=shutil.disk_usage):
    if not isinstance(plan, dict) or plan.get("ok") is not True:
        message = plan.get("message") if isinstance(plan, dict) else None
        raise Refused(message if isinstance(message,str) and 0 < len(message) <= 260 else MISSING)
    if not isinstance(plan.get("dependencies"),list) or len(plan["dependencies"]) > 511:
        raise Refused(MISSING)
    if expected is not None and approval(plan) != expected:
        raise Refused(CHANGED, "candidate_changed")
    if plan["needs_network"] and not online():
        raise Refused(OFFLINE, "network_failed")
    free = min(space("/").free, space("/var").free)
    needed = MARGIN + plan["download_bytes"] + max(0, plan["installed_bytes"])
    if free < needed:
        raise Refused("系统安装空间不足：预计需要 %s（含依赖与 %s 余量），可用 %s。"
                      "请释放系统空间后重新检查。" %
                      (magnitude(needed), magnitude(MARGIN), magnitude(free)), "insufficient_space")
    return plan


def review(target, package, version, *, local, expected=None, reader=None):
    try:
        preview = reader or load().preview
        return check(preview(target, package, version, local=local), expected=expected)
    except Refused:
        raise
    except (TypeError, KeyError, OSError, ImportError, AttributeError, ValueError):
        raise Refused(MISSING) from None


def checked_after_download(first, current):
    # cached/remaining bytes can legitimately change after prefetch, the
    # package identities, hashes and previously installed versions cannot.
    if (first["digest"] != current["digest"] or current["needs_network"]
            or current["download_bytes"] != 0):
        raise Refused(CHANGED, "candidate_changed")


def secure_target(command, *, cached=False):
    """APT resolves the exact target normally, without converting auto dependencies to manual."""
    if command[0] != "apt-get" or command[-2] != "install" or "--no-remove" not in command:
        raise Refused(MISSING)
    # apt 3.0 drops local file: items with --no-download and can pass a
    # relative filename to dpkg. Permit file/copy only on the final pass,
    # never the network transports used by the authorized prefetch.
    mode = ("-o","Dir::Bin::Methods=" + OFFLINE_METHODS) if cached else ("--download-only",)
    return (command[0], *mode, *APT_OPTIONS, *command[1:])


def user_roots(uid, home):
    return (Path("/run/user") / str(uid), home / ".cache")


def stage_directories(uid, home):
    """Exact paths only. The second form avoids group-writable legacy parents."""
    return tuple(root.joinpath(*parts) for root in user_roots(uid, home)
                 for parts in (STAGES, (PRIVATE_STAGE,)))


def _folder(parent, name, uid, private):
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    except FileExistsError:
        pass
    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(child)
        if info.st_uid != uid or info.st_mode & 0o002:
            raise Refused(STAGE_ERROR, "file_changed")
        # A directory created by older releases can be 0775 when the owner
        # has a private group. Never chmod it or write through it. Use a
        # separate private path under the trusted runtime/cache root instead.
        if info.st_mode & (0o077 if private else 0o022):
            os.close(child)
            return None
        return child
    except BaseException:
        os.close(child)
        raise


def prepare_stage(base):
    """Create every store-owned component privately, regardless of session umask."""
    base = Path(base)
    if not base.is_absolute() or base.resolve() != base:
        raise Refused(STAGE_ERROR, "file_changed")
    uid = os.getuid()
    if base == Path.home() / ".cache":
        base.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with contextlib.ExitStack() as stack:
        anchor = os.open(base, flags)
        stack.callback(os.close, anchor)
        info = os.fstat(anchor)
        if info.st_uid != uid or info.st_mode & 0o022:
            raise Refused(STAGE_ERROR, "file_changed")
        parent = anchor
        for i, part in enumerate(STAGES):
            child = _folder(parent, part, uid, i == len(STAGES)-1)
            if child is None:
                child = _folder(anchor, PRIVATE_STAGE, uid, True)
                if child is None:
                    raise Refused(STAGE_ERROR, "file_changed")
                stack.callback(os.close, child)
                return base / PRIVATE_STAGE
            stack.callback(os.close, child)
            parent = child
        return base.joinpath(*STAGES)


def staged_name(token, digest):
    if not re.fullmatch("[a-f0-9]{32}",token) or not DIGEST.fullmatch(digest):
        raise Refused(CHANGED)
    return token + "-" + digest + ".deb"


def private_source(path, uid, home):
    """Pin all ancestors and refuse symlinks, hard links and cross-owner files."""
    match = STAGED.fullmatch(path.name)
    if (uid < 1000 or uid >= 60000 or not match or not path.is_absolute() or ".." in path.parts
            or path.parent not in stage_directories(uid, home)):
        raise Refused("暂存位置无效。请从商店或文件管理器重新打开安装包。", "file_changed")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open("/", flags)
    try:
        for part in path.parent.parts[1:]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
            info = os.fstat(parent)
            if info.st_uid not in (0, uid) or info.st_mode & 0o022:
                raise Refused(STAGE_ERROR, "file_changed")
        if info.st_uid != uid or info.st_mode & 0o077:
            raise Refused(STAGE_ERROR, "file_changed")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != uid
            or info.st_mode & 0o077 or not 0 < info.st_size <= MAXIMUM):
        os.close(fd)
        raise Refused(CHANGED, "file_changed")
    return fd, info, match[1]


_STAGE_ADMIN_UID = 0
_SYSTEM_STAGE_ROOTS = (Path("/var/cache"), Path("/var/tmp"))
_STORAGE_ALLOWLIST = Path("/etc/ming-os/storage27.json")
_STORAGE_MOUNT_ROOT = Path("/mnt/ming-storage")
_STAGE_NAME = re.compile(r"ming-install27-([a-f0-9]{32})-[a-f0-9]{16}")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _boot_id():
    try:
        raw = Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip().replace("-", "")
        if re.fullmatch(r"[a-f0-9]{32}", raw):
            return raw
    except OSError:
        pass
    return "0" * 32


def _device(info):
    return "%d:%d" % (os.major(info.st_dev), os.minor(info.st_dev))


def _drive(device):
    node = (Path("/sys/dev/block") / device).resolve(strict=True)
    if any(p.startswith(("usb", "mmc", "virtual", "firewire", "thunderbolt")) for p in node.parts):
        raise ValueError("not a verified internal disk")
    drive = node.parent if (node / "partition").is_file() else node
    if ((drive / "removable").read_text().strip() != "0"
            or (drive / "ro").read_text().strip() != "0"):
        raise ValueError("not a writable fixed disk")
    return drive


def _mounts():
    rows = {}
    for line in Path("/proc/self/mountinfo").read_text(errors="surrogateescape").splitlines():
        left, sep, right = line.partition(" - ")
        fields, fs = left.split(), right.split()
        if sep and len(fields) >= 6 and fs:
            path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            rows[Path(path)] = int(fields[0]), fields[2], fields[3], fs[0], fields[5].split(",")
    return rows


def _trusted_directory(path, *, sticky=False):
    """Pin trusted root-owned ancestors, never user-chosen paths or symlinks."""
    if not path.is_absolute() or ".." in path.parts:
        raise OSError(errno.EINVAL, "invalid staging directory")
    parent = os.open("/", _DIR)
    try:
        for i, part in enumerate(path.parts[1:], 1):
            child = os.open(part, _DIR, dir_fd=parent)
            os.close(parent)
            parent = child
            info = os.fstat(parent)
            sticky_leaf = sticky and i == len(path.parts) - 1 and info.st_mode & stat.S_ISVTX
            if info.st_uid != _STAGE_ADMIN_UID or (info.st_mode & 0o022 and not sticky_leaf):
                raise OSError(errno.EPERM, "untrusted staging directory")
        return parent
    except BaseException:
        os.close(parent)
        raise


def _approved_stage_mounts():
    """Return only administrator-approved fixed data filesystems, not personal paths."""
    if sys.platform != "linux":
        return {}
    try:
        where = _trusted_directory(_STORAGE_ALLOWLIST.parent)
        try:
            config = os.open(_STORAGE_ALLOWLIST.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=where)
        finally:
            os.close(where)
        with os.fdopen(config, "rb") as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != _STAGE_ADMIN_UID
                    or meta.st_mode & 0o022 or meta.st_size > 8192):
                return {}
            value = json.loads(stream.read(8193))
        joined = value["joined"]
        if (not isinstance(joined, list) or len(joined) > 32 or
                any(not isinstance(u, str) or not _UUID.fullmatch(u) for u in joined)):
            return {}
        rows = _mounts()
        # An unrecognized system disk cannot validate alternatives safely.
        protected = {_drive(_device(Path(p).stat())) for p in ("/", "/var", "/usr", "/home", "/boot")}
    except (OSError, KeyError, ValueError, TypeError, RuntimeError):
        return {}
    approved = {}
    for uuid in dict.fromkeys(joined):
        where = _STORAGE_MOUNT_ROOT / uuid
        try:
            mount, device, source, fs, options = rows[where]
            metadata = (Path("/dev/disk/by-uuid") / uuid).stat()
            if (source != "/" or fs not in ("ext4", "xfs") or "rw" not in options
                    or not stat.S_ISBLK(metadata.st_mode) or _drive(device) in protected
                    or device != "%d:%d" % (os.major(metadata.st_rdev), os.minor(metadata.st_rdev))
                    or sum(row[1] == device for row in rows.values()) != 1
                    or any(os.path.lexists(where / name)
                           for name in ("etc/os-release", "Windows", "EFI", "boot", "Recovery"))):
                continue
            approved[where] = (mount, device)
        except (KeyError, OSError, ValueError, RuntimeError):
            continue
    return approved


def _system_stage_roots():
    return (*_SYSTEM_STAGE_ROOTS, *_approved_stage_mounts())


def _mount_id(fd):
    if sys.platform != "linux":
        return None
    for row in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        if row.startswith("mnt_id:"):
            return int(row.split()[1])
    raise OSError(errno.EIO, "staging mount identity unavailable")


def _same_mount(left, right):
    return (os.fstat(left).st_dev == os.fstat(right).st_dev and _mount_id(left) == _mount_id(right))


def _open_stage_anchor(path):
    baseline = _approved_stage_mounts().get(path) if path not in _SYSTEM_STAGE_ROOTS else None
    if path not in _SYSTEM_STAGE_ROOTS and baseline is None:
        raise OSError(errno.EPERM, "not an approved staging disk")
    fd = _trusted_directory(path, sticky=(path == Path("/var/tmp")))
    try:
        if (baseline is not None and baseline != (_mount_id(fd), _device(os.fstat(fd)))
                or os.fstatvfs(fd).f_flag & os.ST_RDONLY):
            raise OSError(errno.EPERM, "staging mount changed or not writable")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _free_bytes(fd):
    statvfs = os.fstatvfs(fd)
    return max(0, statvfs.f_bavail) * (statvfs.f_frsize or statvfs.f_bsize)


def _trusted_stage_free(path):
    fd = _open_stage_anchor(path)
    try:
        _reap_system_stage(fd)
        return _free_bytes(fd)
    finally:
        os.close(fd)


def _space_refusal(size, free):
    return Refused("安装暂存空间不足：需要 %s（含 %s 余量），可用 %s。"
                   "请清理系统盘，或由管理员配置受信任的数据盘。" %
                   (magnitude(size + MARGIN), magnitude(MARGIN), magnitude(free)), "insufficient_space")


def _choose_system_stage(size):
    largest = 0
    for root in _system_stage_roots():
        try:
            free = _trusted_stage_free(root)
        except (OSError, ValueError):
            continue
        largest = max(largest, free)
        if free >= size + MARGIN:
            return root
    raise _space_refusal(size, largest)


def is_system_stage(path):
    """Check the exact root-owned service staging location before WPS uses it."""
    path = Path(path)
    if path.name != "reviewed.deb" or not _STAGE_NAME.fullmatch(path.parent.name):
        return False
    try:
        anchor = _open_stage_anchor(path.parent.parent)
        try:
            folder = os.open(path.parent.name, _DIR, dir_fd=anchor)
            try:
                meta = os.fstat(folder)
                return (_same_mount(anchor, folder) and meta.st_uid == _STAGE_ADMIN_UID
                        and stat.S_IMODE(meta.st_mode) == 0o700)
            finally:
                os.close(folder)
        finally:
            os.close(anchor)
    except (OSError, ValueError):
        return False


def _reap_system_stage(anchor):
    """Opportunistically recover the root-only artifact from interrupted boots."""
    boot = _boot_id()
    if boot == "0" * 32:
        return
    for name in os.listdir(anchor):
        previous = _STAGE_NAME.fullmatch(name)
        if not previous or previous[1] in (boot, "0" * 32):
            continue
        try:
            fd = os.open(name, _DIR, dir_fd=anchor)
            try:
                info = os.fstat(fd)
                if (info.st_uid != _STAGE_ADMIN_UID or stat.S_IMODE(info.st_mode) != 0o700
                        or not _same_mount(anchor, fd)):
                    continue
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                children = os.listdir(fd)
                if children == ["reviewed.deb"]:
                    data = os.stat("reviewed.deb", dir_fd=fd, follow_symlinks=False)
                    if (not stat.S_ISREG(data.st_mode) or data.st_uid != _STAGE_ADMIN_UID
                            or data.st_nlink != 1 or stat.S_IMODE(data.st_mode) != 0o600):
                        continue
                    os.unlink("reviewed.deb", dir_fd=fd)
                elif children:
                    continue
                if os.path.samestat(info, os.stat(name, dir_fd=anchor, follow_symlinks=False)):
                    os.rmdir(name, dir_fd=anchor)
            finally:
                os.close(fd)
        except OSError:
            continue


def _copy_reviewed_data(source, result, size):
    remaining = size
    while remaining:
        chunk = source.read(min(1024**2, remaining))
        if not chunk:
            raise Refused(CHANGED, "file_changed")
        result.write(chunk)
        remaining -= len(chunk)
    if source.read(1):
        raise Refused(CHANGED, "file_changed")
    result.flush()
    os.fsync(result.fileno())


@contextlib.contextmanager
def authorized_copy(path, caller):
    """Pin an independently measured, root-only copy throughout APT."""
    if not caller:
        # Offline already-privileged verification keeps its existing path.
        yield path, None
        return
    import pwd
    if not re.fullmatch("[1-9][0-9]{3,4}", caller):
        raise Refused(CHANGED, "file_changed")
    user = pwd.getpwuid(int(caller))
    fd, info, expected = private_source(Path(path), user.pw_uid, Path(user.pw_dir))
    with os.fdopen(fd, "rb") as stream:
        root = _choose_system_stage(info.st_size)
        anchor = _open_stage_anchor(root)
        name = f"ming-install27-{_boot_id()}-{secrets.token_hex(8)}"
        directory = artifact = None
        created = False
        try:
            try:
                free = _free_bytes(anchor)
                if free < info.st_size + MARGIN:
                    raise _space_refusal(info.st_size, free)
                os.mkdir(name, 0o700, dir_fd=anchor)
                created = True
                directory = os.open(name, _DIR, dir_fd=anchor)
                fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
                descriptor = os.open("reviewed.deb", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                     0o600, dir_fd=directory)
                with os.fdopen(descriptor, "wb") as result:
                    artifact = os.fstat(result.fileno())
                    os.fchmod(result.fileno(), 0o600)
                    _copy_reviewed_data(stream, result, info.st_size)
                if info.st_ctime_ns != os.fstat(fd).st_ctime_ns:
                    raise Refused(CHANGED, "file_changed")
                # Check the path APT will reopen still identifies the pinned
                # private directory. Only root can change the mounted disk.
                checked = _open_stage_anchor(root)
                try:
                    if (not os.path.samestat(os.fstat(anchor), os.fstat(checked))
                            or not _same_mount(anchor, checked) or not _same_mount(anchor, directory)
                            or not os.path.samestat(os.fstat(directory),
                                                    os.stat(name, dir_fd=checked, follow_symlinks=False))):
                        raise Refused(STAGE_ERROR, "file_changed")
                finally:
                    os.close(checked)
            except OSError as exc:
                if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                    raise _space_refusal(info.st_size, _free_bytes(anchor)) from None
                raise
            yield str(root / name / "reviewed.deb"), expected
        finally:
            if directory is None:
                try:
                    if created:
                        os.rmdir(name, dir_fd=anchor)
                finally:
                    os.close(anchor)
            else:
                _finish_system_stage(anchor, directory, name, artifact)


def _finish_system_stage(anchor, directory, name, artifact):
    if directory is None:
        return
    try:
        if artifact is not None:
            try:
                entry = os.stat("reviewed.deb", dir_fd=directory, follow_symlinks=False)
                if os.path.samestat(entry, artifact):
                    os.unlink("reviewed.deb", dir_fd=directory)
            except FileNotFoundError:
                pass  # WPS can already have moved this exact file.
        if os.path.samestat(os.fstat(directory), os.stat(name, dir_fd=anchor, follow_symlinks=False)):
            os.rmdir(name, dir_fd=anchor)
    except OSError:
        # A failed cleanup (e.g. a detached data disk) must not relabel
        # a completed package transaction as failed or trigger reinstallation.
        pass
    finally:
        os.close(directory)
        os.close(anchor)


def confirm_packet(plan):
    # Helpers must never send a path, URL, raw package metadata or a script.
    def version(row):
        if not NAME.fullmatch(row["name"]) or not VERSION.fullmatch(row["version"]):
            raise Refused(MISSING)
        return {k:row[k] for k in ("name","version","source","download_bytes","installed_bytes","previous_version","size_known")}
    data = dict(primary=version(plan["primary"]),
                dependencies=[version(row) for row in plan["dependencies"]],
                size_known=plan["size_known"], download_bytes=plan["download_bytes"],
                installed_bytes=plan["installed_bytes"],needs_network=plan["needs_network"],
                approval=approval(plan))
    if len(json.dumps(data).encode()) > 512*1024:
        raise Refused("安装计划过大，请缩小范围后重试。")
    return data


def confirmed(fd, token, timeout=180):
    if not DIGEST.fullmatch(token):
        return False
    data = bytearray()
    end=time.monotonic()+timeout
    while len(data)<65:
        left=end-time.monotonic()
        if left <= 0 or not select.select([fd],[],[],left)[0]:
            return False
        chunk = os.read(fd,65-len(data))
        if not chunk or not data and chunk[:1]!=b"y":
            return False
        data.extend(chunk)
    return data==b"y"+token.encode("ascii")


def magnitude(size):
    if size==0:
        return "0 B"
    value=abs(size)
    for unit,base in (("GiB",1024**3),("MiB",1024**2),("KiB",1024)):
        if value>=base:
            return ("%.1f " % (value/base))+unit
    return str(value)+" B"


def summary(plan):
    total=len(plan["dependencies"])
    count="需补齐 %d 个依赖包" % total if total else "依赖已满足"
    disk=plan["installed_bytes"]
    volume=("预计新增占用 " if disk>=0 else "预计释放 ")+magnitude(disk)
    if not plan["size_known"]:
        volume="安装占用待确认"
    return count + "  ·  " + ("需要联网" if plan["needs_network"] else "无需联网") + "\n下载 " + magnitude(plan["download_bytes"]) + "  ·  " + volume


def detail_lines(plan):
    lines=[]
    for item in plan["dependencies"]:
        previous=item.get("previous_version")
        version=(previous + " → " if previous else "") + item["version"]
        download=item["download_bytes"]
        lines.append(item["name"] + "  " + version + "\n" + item["source"] + "  ·  " +
                     ("下载 " + magnitude(download) if download else "本地已校验") +
                     ("  ·  占用待确认" if not item.get("size_known", True) else
                      ("  ·  释放 " if item["installed_bytes"]<0 else "  ·  新增 ") + magnitude(item["installed_bytes"])))
    return "\n\n".join(lines)
