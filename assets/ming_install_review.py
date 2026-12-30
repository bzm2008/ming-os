"""Shared, non-interactive checks used before and after graphical authorization.

No file path, package name, URL, executable, version or command is supplied by
the approval response. It can only confirm one locally computed transaction.
"""
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import select
import shutil
import stat
import tempfile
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
    if min(space("/").free,space("/var").free) < MARGIN + plan["download_bytes"] + max(0,plan["installed_bytes"]):
        raise Refused("磁盘可用空间不足，清理空间后请重新检查。", "insufficient_space")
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


@contextlib.contextmanager
def authorized_copy(path, caller):
    """Use a root-owned immutable-to-the-caller copy for the full APT transaction."""
    if not caller:
        # An already privileged administrator script (including offline
        # package checks) still goes through the same APT trust checks.
        yield path, None
        return
    import pwd
    if not re.fullmatch("[1-9][0-9]{3,4}",caller):
        raise Refused(CHANGED, "file_changed")
    user = pwd.getpwuid(int(caller))
    fd, info, expected = private_source(Path(path),user.pw_uid,Path(user.pw_dir))
    with os.fdopen(fd,"rb") as stream:
        if shutil.disk_usage("/var/tmp").free < info.st_size + MARGIN:
            raise Refused("系统盘没有足够的临时空间。请清理后重试。","insufficient_space")
        with tempfile.TemporaryDirectory(prefix="ming-install-",dir="/var/tmp") as folder:
            target = Path(folder)/"reviewed.deb"
            with target.open("xb") as result:
                os.fchmod(result.fileno(),0o600)
                remaining = info.st_size
                while remaining:
                    chunk = stream.read(min(1024**2,remaining))
                    if not chunk:
                        raise Refused(CHANGED, "file_changed")
                    result.write(chunk)
                    remaining -= len(chunk)
                if stream.read(1) or info.st_ctime_ns != os.fstat(fd).st_ctime_ns:
                    raise Refused(CHANGED, "file_changed")
            yield str(target), expected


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
