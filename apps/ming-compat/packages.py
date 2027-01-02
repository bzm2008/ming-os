"""Read-only package triage. Detection never launches an installer or trusts a suffix."""
import contextlib
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import selectors
import stat
import subprocess
import tempfile
import time

APPIMAGE = "/usr/local/bin/ming-appimage-installer"
DEB = "/usr/local/sbin/ming-package-installer"
WINDOWS = "/usr/local/bin/ming-wine-installer"
CENTER = "/usr/local/bin/ming-open-package"
NAMES = {"deb":"Debian 软件包", "rpm":"RPM 软件包", "appimage":"AppImage 应用",
         "exe":"Windows 程序", "msi":"Windows 安装包", "archive":"压缩文件",
         "flatpak":"Flatpak 软件包", "flatpakref":"Flatpak 应用引用", "snap":"Snap 软件包"}
EXTS = {".deb":"deb", ".rpm":"rpm", ".appimage":"appimage", ".exe":"exe", ".msi":"msi",
        ".flatpak":"flatpak", ".flatpakref":"flatpakref", ".snap":"snap"}
ARCH = {"x86_64":"amd64", "aarch64":"arm64", "loongarch64":"loong64"}.get(platform.machine())
MAX_SIZE = 8*1024**3
MAX_INNER = 1024**3


class Problem(ValueError):
    pass


@dataclass(frozen=True)
class Preview:
    file: Path
    kind: str
    stamp: tuple
    name: str
    description: str
    route: str
    digest: str = ""
    member: str = ""
    placement: str = ""
    install_directory: str = ""


def stamp(st):
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > MAX_SIZE:
        raise Problem("请选择不超过 8 GiB 的非空本地文件。")
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def check(plan):
    if stamp(plan.file.lstat()) != plan.stamp:
        raise Problem("文件已更改，请重新打开并核对。")


def content(file):
    """Open a regular file without following links, FIFOs or devices."""
    initial = stamp(file.lstat())
    with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if stamp(os.fstat(stream.fileno())) != initial:
            raise Problem("文件发生了变化。")
        head = stream.read(65536)
    return initial, head


def identify(file, head):
    claimed = EXTS.get(file.suffix.lower())
    kind = None
    if head.startswith(b"!<arch>\n") and head[8:24].rstrip(b"/ ") == b"debian-binary":
        kind = "deb"
    elif head[:4] == b"\xed\xab\xee\xdb":
        kind = "rpm"
    elif head.startswith(b"\x7fELF") and head[8:11] == b"AI\x02":
        kind = "appimage"
    elif head.startswith(b"MZ"):
        kind = "exe"
    elif head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        kind = "msi"
    elif head.startswith(b"hsqs"):
        kind = "snap"
    elif head.lstrip().startswith(b"[Flatpak Ref]"):
        kind = "flatpakref"
    elif head.startswith((b"PK\003\004", b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00", b"7z\xbc\xaf\x27\x1c",
                          b"\x28\xb5\x2f\xfd", b"Rar!\x1a\x07")) or head[257:262]==b"ustar":
        kind = "archive"
    elif claimed == "flatpak":
        # No fixed prefix. Only libflatpak can promote this to a valid bundle.
        kind = "flatpak"
    if claimed and kind != claimed:
        raise Problem("文件内容与扩展名不符，请从开发者官网重新下载完整的软件包。")
    if not kind or (not claimed and kind not in ("archive","appimage")):
        raise Problem("没有识别出支持的安装包。请查看开发者说明，或在商店中查找原生版本。")
    return kind


def bounded(argv, limit=131072, seconds=15, sink=None):
    """Bound time and bytes even when a decoder receives malformed metadata."""
    deadline = time.monotonic()+seconds
    result = bytearray()
    with subprocess.Popen(argv, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True,
                          env={"PATH":"/usr/bin:/bin", "HOME":str(Path.home()), "LC_ALL":"C.UTF-8"}) as proc:
        try:
            with selectors.DefaultSelector() as events:
                events.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    if time.monotonic() >= deadline or not events.select(max(0, deadline-time.monotonic())):
                        raise Problem("读取软件包超时，请检查文件是否完整。")
                    block = os.read(proc.stdout.fileno(), min(65536,limit+1))
                    if not block:
                        break
                    limit -= len(block)
                    if limit < 0:
                        raise Problem("软件包内容过大，已停止解析。")
                    if sink is None:
                        result.extend(block)
                    else:
                        sink.write(block)
            if proc.wait(timeout=max(.1,deadline-time.monotonic())):
                raise Problem("无法验证软件包结构。请检查系统组件和下载文件。")
            return bytes(result)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def read_object(argv, *, timeout=120):
    # Each installed helper independently verifies its own format. Never infer
    # a launch command, executable or package identity from presentation text.
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=timeout)
    if len(result.stdout)>2**20:
        raise Problem("软件包信息过长。")
    obj = json.loads(result.stdout)
    if not isinstance(obj,dict):
        raise Problem("无法核实软件包。")
    if result.returncode or obj.get("ok") is not True:
        raise Problem(str(obj.get("error") or "无法完成此软件包操作。")[:260])
    return obj


def safe_member(name):
    path = PurePosixPath(name)
    if (not name or name.startswith(("/", "-")) or ".." in path.parts or len(name)>512
            or not name.isprintable() or any(c in name for c in "\\*?[]")):
        raise Problem("压缩文件中有不安全的路径，已停止处理。")
    return path


def members(file, rpm=False):
    lines = bounded(["/usr/bin/bsdtar","-tf",str(file)], limit=512*1024, seconds=30).decode().splitlines()
    if not lines or len(lines)>5000:
        raise Problem("压缩文件为空或文件数量过多。")
    accepted = (".appimage",) if rpm else (".appimage",".msi",".exe",".deb",".flatpak")
    choices = [line for line in lines if safe_member(line).suffix.lower() in accepted and not line.endswith("/")]
    if len(choices)!=1:
        return ""
    return choices[0]


def rpm_info(file):
    # Query only. Never run RPM scriptlets or convert a foreign package to root DEB.
    fields = bounded(["/usr/bin/rpm","-qp","--qf","%{NAME}\n%{VERSION}-%{RELEASE}\n%{ARCH}\n",str(file)]).decode().splitlines()
    if len(fields)!=3 or any(not re.fullmatch(r"[a-zA-Z0-9.+_~^%-]{1,128}",value) for value in fields):
        raise Problem("RPM 的名称、版本或架构无效。")
    name, version, cpu = fields
    if cpu not in (platform.machine(),"noarch"):
        raise Problem("此 RPM 面向 "+cpu+"，与这台电脑不匹配。")
    needs = bounded(["/usr/bin/rpm","-qp","--requires",str(file)]).decode().splitlines()
    needs = [line for line in needs if line and not line.startswith("rpmlib(")]
    return name+" "+version, cpu+" · "+str(len(needs))+" 项 RPM 依赖"


def snap_info(file):
    info = bounded(["/usr/bin/unsquashfs","-cat",str(file),"meta/snap.yaml"]).decode()
    import yaml
    data = yaml.safe_load(info)
    if (not isinstance(data,dict) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}",str(data.get("name","")))
            or not isinstance(data.get("version"),(str,int,float))):
        raise Problem("无法读取 Snap 的应用信息。")
    arches = data.get("architectures")
    if arches is not None and (not isinstance(arches,list) or not ({"all",ARCH}.intersection(arches))):
        raise Problem("这个 Snap 的架构不适用于本机。")
    base = str(data.get("base") or "core")
    return data["name"], "需要 snapd 和 "+base[:64]+" 运行环境。当前系统不支持安装独立 Snap，建议查找原生版。"


def inspect(path, *, replacing=None):
    file = Path(os.path.abspath(path))
    before, header = content(file)
    kind = identify(file, header)
    name, description, route = file.name, "", kind
    digest = member = placement = install_directory = ""
    if kind == "deb":
        obj = read_object([DEB, "inspect", str(file), "--json"])
        name = obj["package"]+" "+obj["version"]
        description = obj["architecture"]+" · 由应用商店检查依赖并请求安装授权。"
    elif kind in ("exe","msi"):
        obj = read_object([WINDOWS,"inspect",str(file)])
        if obj.get("kind") != kind:
            raise Problem("无法验证 Windows 安装文件。")
        description = obj["architecture"]+" · 由兼容助手检查 Wine 环境。"
        route = "windows"
    elif kind == "appimage":
        target = ["--for-app", replacing] if replacing else []
        obj = read_object([APPIMAGE,"inspect",*target,"--",str(file)])
        placement = obj.get("placement", "")
        install_directory = obj.get("install_directory", "")
        if (placement or install_directory) and not (re.fullmatch("[a-f0-9]{64}", placement)
                and Path(install_directory).is_absolute() and install_directory.isprintable()):
            raise Problem("无法核实副盘安装位置。")
        digest = obj["sha256"]
        if not re.fullmatch("[0-9a-f]{64}",digest) or obj.get("size") != before[2]:
            raise Problem("文件校验失败。")
        description = obj["architecture"]+" · "+("FUSE 挂载" if obj["fuse_ready"] else "需要文件自身支持解压运行")
    elif kind in ("archive","rpm"):
        if kind == "rpm":
            name, description = rpm_info(file)
        member = members(file, kind == "rpm")
        if member:
            route = "unpack"
            description += " 发现独立安装文件 "+member+"。将另存到本机供你检查。"
        elif kind == "archive":
            route = "archive"
            description = "未找到唯一的安装文件。你可以打开压缩包，按开发者说明选择所需文件。"
        else:
            route = "store"
            description += "。此软件需要 RPM 系统环境，不能直接装入 Ming OS。请查找原生版。"
    elif kind == "snap":
        name, description = snap_info(file)
        route = "store"
    else:
        from flatpak27 import inspect_ref
        name, description, route, digest = inspect_ref(file,kind)
    plan = Preview(file,kind,before,name,description,route,digest,member,placement,install_directory)
    check(plan)
    return plan


def install_appimage(plan, replacing=None):
    check(plan)
    if plan.route != "appimage":
        raise Problem("请先预览要安装的 AppImage。")
    command = [APPIMAGE, "upgrade" if replacing else "install", "--sha256", plan.digest]
    if plan.placement:
        command.extend(["--placement", plan.placement])
    command.append("--")
    if replacing:
        command.append(replacing)
    return read_object(command + [str(plan.file)])


def unpack(plan, destination):
    """Copy one selected entry to a new private directory, never extract a tree."""
    check(plan)
    if plan.route!="unpack" or members(plan.file,plan.kind=="rpm")!=plan.member:
        raise Problem("包内文件已更改。")
    name = safe_member(plan.member).name
    folder = Path(tempfile.mkdtemp(dir=str(destination), prefix="Ming-"))
    target = folder/name
    try:
        fd = os.open(target, os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as out:
            bounded(["/usr/bin/bsdtar","-xOf",str(plan.file),"--",plan.member],
                    limit=MAX_INNER,seconds=80,sink=out)
        check(plan)
        # Require the inner parser to approve the actual bytes as well.
        nested = inspect(target)
        if nested.kind != EXTS.get(target.suffix.lower()):
            raise Problem("包内文件无法识别。")
        return nested
    except Exception:
        with contextlib.suppress(OSError):
            target.unlink()
        with contextlib.suppress(OSError):
            folder.rmdir()
        raise
