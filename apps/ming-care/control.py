"""Local preferences, XDG startup and explicitly requested ClamAV operations."""
from collections import Counter
from configparser import ConfigParser, Error as ConfigError
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import uuid

from storage import CareError, ISOLATED, Item, directory, snapshot, source_file, valid_path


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
SCAN_OPTIONS = ("--stdout", "--no-summary", "--max-filesize=64M", "--max-scansize=128M",
                "--alert-exceeds-max=yes", "--alert-encrypted=yes")
BATCH_SIZE = 128
MAX_FILES = 1024
MAX_BYTES = 1024 ** 3
MAX_ENTRIES = 8192
MAX_DEPTH = 16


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


def _run_engine(targets, stop, launch, stdin=subprocess.DEVNULL, descriptors=(), progress=None):
    if stop.is_set():
        raise CareError("已取消扫描。")
    args = [CLAM, *SCAN_OPTIONS]
    if descriptors:
        # Only follow our explicitly named proc handles, never a user directory.
        args.append("--follow-file-symlinks=1")
    process = launch([*args, *targets], stdin=stdin, pass_fds=descriptors,
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                     env={**os.environ, "LC_ALL": "C"})
    end = time.monotonic() + 240
    while True:
        try:
            output, _ = process.communicate(timeout=0.35)
            break
        except subprocess.TimeoutExpired as error:
            if stop.is_set() or time.monotonic() > end:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                raise CareError("已取消扫描。" if stop.is_set() else "扫描超时，未完成检查。")
            if progress and error.output:
                progress(error.output)
    if stop.is_set():
        raise CareError("已取消扫描。")
    return process.returncode, output


def _incomplete(signature):
    return signature.startswith(("Heuristics.Limits.Exceeded", "Heuristics.Encrypted"))


def scan(home, path, stop, launch=subprocess.Popen):
    """Pass a single open file on stdin. Never pass a filename as a scanner option."""
    with source_file(home, path, ISOLATED) as (_, _, stream, item):
        if not 0 < item.size <= LIMIT:
            raise CareError("请选择非空且不超过 64 MiB 的文件。")
        code, output = _run_engine(["-"], stop, launch, stdin=stream)
        with source_file(home, path, ISOLATED) as (_, _, _, current):
            if current != item:
                raise CareError("扫描期间文件已变化，请重新扫描。")
        if code == 0 and re.search(rb"^stdin: OK\s*$", output, re.M):
            return item, ""
        matched = re.search(rb"^stdin: ([^\r\n]{1,192}) FOUND\s*$", output, re.M)
        if code == 1 and matched:
            signature = matched[1].decode("utf-8", "replace")
            if _incomplete(signature):
                raise CareError("文件已加密或超出解包限制，无法完整扫描。")
            return item, signature
        raise CareError("扫描未完成。请检查病毒库、可用内存与引擎状态。")


@dataclass
class ScanReport:
    checked: int = 0
    pending: int = 0
    matches: list[tuple[Item, str]] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    limit: str = ""
    interruption: str = ""

    @property
    def summary(self):
        if self.interruption:
            state = self.interruption
        elif self.skipped or self.limit:
            state = "部分完成"
        elif self.checked:
            state = "扫描完成"
        else:
            state = "没有可扫描的文件"
        counts = f"已查 {self.checked} 个文件 · 匹配 {len(self.matches)} 个 · 跳过 {self.skipped.total()} 项"
        if self.pending:
            counts += f" · 未完成 {self.pending} 个"
        return f"{state} · {counts}"


def visible_path(path):
    return valid_path(path) and not any(part.startswith(".") for part in path.split("/"))


def _inventory(home, folder, stop, report, progress):
    """Bound even a tree consisting entirely of directories or skipped items."""
    if not visible_path(folder):
        raise CareError("请选择个人目录内的非隐藏子文件夹。")
    with directory(home, "") as root:
        device = os.fstat(root).st_dev
    files = []
    seen = total = 0

    def walk(path, depth, expected=None):
        nonlocal seen, total
        with directory(home, path) as parent, os.scandir(parent) as entries:
            current = os.fstat(parent)
            if (current.st_uid != os.getuid() or current.st_dev != device
                    or (expected is not None and not os.path.samestat(current, expected))):
                raise CareError("请选择本机个人目录中自己拥有的文件夹。")
            for entry in entries:
                if stop.is_set() or report.limit:
                    return
                if seen >= MAX_ENTRIES:
                    report.limit = f"已达到 {MAX_ENTRIES} 个目录项的上限。"
                    return
                seen += 1
                if seen % 128 == 0:
                    progress(f"正在统计 · 已查看 {seen} 项 · 待查 {len(files)} 个文件")
                if not visible_path(entry.name):
                    report.skipped["隐藏项或特殊名称"] += 1
                    continue
                relative = path + "/" + entry.name
                try:
                    info = entry.stat(follow_symlinks=False)
                    if info.st_dev != device or info.st_uid != os.getuid():
                        report.skipped["其他磁盘或用户"] += 1
                    elif stat.S_ISDIR(info.st_mode):
                        if depth >= MAX_DEPTH:
                            report.skipped["目录层级过深"] += 1
                        else:
                            walk(relative, depth + 1, info)
                    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        report.skipped["链接或特殊文件"] += 1
                    elif not 0 < info.st_size <= LIMIT:
                        report.skipped["空文件或超过 64 MiB"] += 1
                    elif len(files) >= MAX_FILES or total + info.st_size > MAX_BYTES:
                        report.limit = f"本次最多检查 {MAX_FILES} 个文件、共 1 GiB。"
                        return
                    else:
                        files.append(snapshot(relative, ISOLATED, info))
                        total += info.st_size
                except (CareError, OSError):
                    report.skipped["无法读取或已变化"] += 1

    walk(folder, 0)
    return files


def _batch_results(output, targets):
    """Only accept unambiguous reports for the exact descriptors handed to ClamAV."""
    results = {}
    for line in output.splitlines():
        name, _, status = line.partition(b": ")
        target = name.decode("ascii", "replace")
        if target not in targets:
            continue
        match = re.fullmatch(rb"([^\r\n]{1,192}) FOUND", status)
        if target in results:
            results[target] = None
        elif status == b"OK":
            results[target] = ""
        elif match:
            results[target] = match[1].decode("utf-8", "replace")
        else:
            results[target] = None
    return results


def _scan_batch(home, batch, stop, launch, progress, report):
    targets = {}
    with ExitStack() as handles:
        for item in batch:
            if stop.is_set():
                return
            try:
                with source_file(home, item.path, ISOLATED) as (_, _, stream, current):
                    if current != item:
                        raise CareError("文件已变化。")
                    fd = os.dup(stream.fileno())
                    handles.callback(os.close, fd)
                    targets[f"/proc/self/fd/{fd}"] = (fd, item)
            except (CareError, OSError):
                report.skipped["无法读取或已变化"] += 1
        if not targets:
            return

        reported = 0
        def partial(output):
            nonlocal reported
            count = len(_batch_results(output, targets))
            if count > reported:
                reported = count
                progress(count)

        code, output = _run_engine(targets, stop, launch,
                                   descriptors=tuple(fd for fd, _ in targets.values()), progress=partial)
        results = _batch_results(output, targets)
        if code not in (0, 1) or not results or bool(code) != any(results.values()):
            raise CareError("引擎未完成检查，请核对病毒库和可用内存。")
        for target, (_, item) in targets.items():
            if stop.is_set():
                return
            signature = results.get(target)
            if signature is None:
                report.skipped["引擎未返回明确结果"] += 1
                continue
            if _incomplete(signature):
                report.skipped["已加密或超过解包限制"] += 1
                continue
            try:
                with source_file(home, item.path, ISOLATED) as (_, _, _, current):
                    if current != item:
                        raise CareError("文件已变化。")
            except (CareError, OSError):
                report.skipped["无法读取或已变化"] += 1
                continue
            report.checked += 1
            if signature:
                report.matches.append((item, signature))


def scan_folder(home, path, stop, progress=lambda text: None, launch=subprocess.Popen):
    """Enumerate only the selected subtree. No writes, no daemon, one engine per batch."""
    report = ScanReport()
    files = _inventory(home, path, stop, report, progress)
    skipped_before_scan = report.skipped.total()
    for start in range(0, len(files), BATCH_SIZE):
        if stop.is_set():
            break
        batch = files[start:start+BATCH_SIZE]

        def update(count):
            progress(f"正在扫描 · {start+count} / {len(files)} · 跳过 {report.skipped.total()} 项")

        update(0)
        try:
            _scan_batch(home, batch, stop, launch, update, report)
        except CareError as error:
            report.interruption = str(error)
            break
        except OSError:
            report.interruption = "引擎无法启动，扫描未完成。"
            break
    if stop.is_set():
        report.interruption = "已取消扫描"
    report.pending = len(files) - report.checked - (report.skipped.total() - skipped_before_scan)
    return report
