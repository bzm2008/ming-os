"""Local preferences, XDG startup and explicitly requested ClamAV operations."""
from configparser import ConfigParser, Error as ConfigError
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import uuid

from storage import CareError, ISOLATED, directory, source_file, valid_path


def read_local(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
            raise CareError("文件类型或大小不支持。")
        return stream.read(65537), info


def write_local(folder, name, value, expected=None):
    temp = "." + uuid.uuid4().hex
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(value)
            if expected:
                os.fchmod(fd, stat.S_IMODE(expected.st_mode) & 0o777)
            stream.flush()
            os.fsync(fd)
        if expected:
            current = os.stat(name, dir_fd=folder, follow_symlinks=False)
            if (not os.path.samestat(current, expected) or current.st_ctime_ns != expected.st_ctime_ns
                    or current.st_uid != os.getuid() or current.st_nlink != 1):
                raise CareError("配置已变化，请刷新。")
            os.replace(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
        else:
            os.link(temp, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
        os.fsync(folder)
    finally:
        try:
            os.unlink(temp, dir_fd=folder)
        except FileNotFoundError:
            pass


def performance(home, enable=None):
    try:
        with directory(home, ".config/ming-care", create=enable is not None) as folder:
            try:
                value, previous = read_local(folder, "light")
            except FileNotFoundError:
                value, previous = b"0", None
            if value not in (b"1", b"0"):
                raise CareError("无法识别现有的轻量模式设置。")
            if enable is not None:
                write_local(folder, "light", b"1" if enable else b"0", previous)
                value, _ = read_local(folder, "light")
            return value == b"1"
    except FileNotFoundError:
        if enable is not None:
            raise
        return False


@dataclass(frozen=True)
class Startup:
    name: str
    title: str
    reason: str
    enabled: bool
    editable: bool
    contents: bytes


ADDED = b"# Ming Care: hidden at login\nHidden=true\n"
REPLACED = b"# Ming Care: previously Hidden=false\nHidden=true\n"


def parse_startup(name, contents, personal):
    parser = ConfigParser(interpolation=None, delimiters=("=",))
    parser.optionxform = str
    parser.read_string(contents.decode("utf-8"))
    entry = parser["Desktop Entry"]
    title = entry.get("Name[zh_CN]") or entry.get("Name[zh]") or entry.get("Name") or name
    enabled = not entry.getboolean("Hidden", False) and entry.getboolean("X-GNOME-Autostart-enabled", True)
    excluded = ("Ming" in entry.get("NotShowIn", "").split(";")
                or (entry.get("OnlyShowIn") and "Ming" not in entry["OnlyShowIn"].split(";")))
    managed = ADDED in contents or REPLACED in contents
    if excluded or entry.get("Type", "Application") != "Application" or not entry.get("Exec"):
        reason = "此会话不适用"
        enabled = False
    elif not personal or re.search("ming-|polkit|keyring|fcitx|screenlock|screensaver|nm-applet", name, re.I):
        reason = "系统或会话组件"
    elif not enabled and not managed:
        reason = "由应用停用"
    elif (enabled and (b"[Desktop Entry]\n" not in contents
                       or ("Hidden" in entry and b"\nHidden=false\n" not in contents))):
        reason = "特殊格式，仅查看"
    else:
        return Startup(name, title, "个人启动项", enabled, True, contents)
    return Startup(name, title, reason, enabled, False, contents)


def startups(home, system=Path("/etc/xdg/autostart"), config=".config"):
    result, skipped = {}, 0
    for base, folder, personal in [(system, "", False), (home, config + "/autostart", True)]:
        try:
            with directory(base, folder) as where:
                for name in sorted(os.listdir(where)):
                    if not valid_path(name) or not name.endswith(".desktop"):
                        continue
                    result.pop(name, None)
                    try:
                        data, info = read_local(where, name)
                        own = personal and info.st_uid == os.getuid()
                        result[name] = parse_startup(name, data, own)
                    except (OSError, CareError, KeyError, ConfigError, ValueError):
                        skipped += 1
        except FileNotFoundError:
            continue
        except OSError:
            skipped += 1
    return sorted(result.values(), key=lambda item: (not item.editable, item.title)), skipped


def toggle_startup(home, item, config=".config"):
    if not item.editable or not valid_path(item.name) or "/" in item.name or not item.name.endswith(".desktop"):
        raise CareError("此启动项只能查看。")
    with directory(home, config + "/autostart") as where:
        data, info = read_local(where, item.name)
        if info.st_uid != os.getuid() or parse_startup(item.name, data, True) != item:
            raise CareError("启动项已变化，请刷新。")
        if not item.enabled:
            new = data.replace(ADDED, b"", 1).replace(REPLACED, b"Hidden=false\n", 1)
        elif b"\nHidden=false\n" in data:
            new = data.replace(b"\nHidden=false\n", b"\n" + REPLACED, 1)
        else:
            new = data.replace(b"[Desktop Entry]\n", b"[Desktop Entry]\n" + ADDED, 1)
        if parse_startup(item.name, new, True).enabled == item.enabled:
            raise CareError("无法安全切换此启动项。")
        write_local(where, item.name, new, info)
        if read_local(where, item.name)[0] != new:
            raise CareError("更改未生效，请刷新。")


CLAM = "/usr/bin/clamscan"
UPDATE = ("/usr/bin/pkexec", "/usr/bin/freshclam", "--stdout", "--quiet")
LIMIT = 64 * 1024 * 1024


def signatures(base=Path("/var/lib/clamav")):
    """Read only ClamAV's text header. An installed engine alone has no signatures."""
    options = []
    for suffix in ("cld", "cvd"):
        try:
            with (base / ("daily." + suffix)).open("rb") as source:
                parts = source.read(512).decode("ascii", "replace").split(":")
            if parts[0] == "ClamAV-VDB":
                options.append((int(parts[2]), datetime.fromtimestamp(int(parts[7]))))
        except (OSError, ValueError, OverflowError, IndexError):
            pass
    return max(options) if options else None


def engine_version():
    try:
        result = subprocess.run([CLAM, "--version"], capture_output=True, text=True,
                                timeout=5, errors="replace", check=False)
        if result.returncode == 0:
            return result.stdout.split("/")[0].strip()[:48]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def update_signatures():
    try:
        process = subprocess.run(UPDATE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, cwd="/", check=False, timeout=600)
    except subprocess.TimeoutExpired as error:
        raise CareError("病毒库更新超时，请稍后检查库版本。") from error
    database = signatures() if process.returncode == 0 else None
    if not database:
        raise CareError("更新未完成。请检查授权、网络及其他更新任务后重试。")
    return database[0]


def scan(home, path, stop, launch=subprocess.Popen):
    """Pass a single open file on stdin. Never pass a filename as a scanner option."""
    with source_file(home, path, ISOLATED) as (_, _, stream, item):
        if not 0 < item.size <= LIMIT:
            raise CareError("请选择非空且不超过 64 MiB 的文件。")
        if stop.is_set():
            raise CareError("已取消扫描。")
        process = launch([CLAM, "--stdout", "--no-summary", "--max-filesize=64M",
                          "--max-scansize=128M", "--alert-exceeds-max=yes", "--alert-encrypted=yes", "-"],
                         stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         env={**os.environ, "LC_ALL": "C"})
        end = time.monotonic() + 240
        while True:
            try:
                output, _ = process.communicate(timeout=0.35)
                break
            except subprocess.TimeoutExpired:
                if stop.is_set() or time.monotonic() > end:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                    raise CareError("已取消扫描。" if stop.is_set() else "扫描超时，未完成检查。")
        if stop.is_set():
            raise CareError("已取消扫描。")
        with source_file(home, path, ISOLATED) as (_, _, _, current):
            if current != item:
                raise CareError("扫描期间文件已变化，请重新扫描。")
        if process.returncode == 0 and re.search(rb"^stdin: OK\s*$", output, re.M):
            return item, ""
        matched = re.search(rb"^stdin: ([^\r\n]{1,192}) FOUND\s*$", output, re.M)
        if process.returncode == 1 and matched:
            signature = matched[1].decode("utf-8", "replace")
            if signature.startswith(("Heuristics.Limits.Exceeded", "Heuristics.Encrypted")):
                raise CareError("文件已加密或超出解包限制，无法完整扫描。")
            return item, signature
        raise CareError("扫描未完成。请检查病毒库、可用内存与引擎状态。")
