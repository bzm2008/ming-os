#!/usr/bin/env python3
"""Per-user Wine application installer with isolated prefixes and JSON output."""

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import tempfile
import time

def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass


MAX_WINDOWS_PACKAGE_BYTES = 8 * 1024 * 1024 * 1024
MAX_COMMAND_OUTPUT = 64 * 1024
APP_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _run(command, timeout=60, env=None):
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        completed = subprocess.run(
            list(command), stdout=stdout, stderr=stderr, text=False, timeout=timeout,
            env=env, check=False, shell=False,
        )
        def tail(handle):
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - MAX_COMMAND_OUTPUT))
            return handle.read().decode("utf-8", errors="replace")
        return completed.returncode, tail(stdout), tail(stderr)


def _atomic_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".%s." % path.name, suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def _desktop_escape(value):
    return str(value).replace("\\", "\\\\").replace("\n", " ").replace("\r", " ")


def _file_stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _review_token(path, info, digest):
    # Bind the explicit review to the file object, content and installation path.
    data = json.dumps([str(path), _file_stamp(info), digest], separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _pe_info(stream, size):
    """Bounded static checks for desktop PE executables. Never load the file."""
    def read(offset, count):
        if offset < 0 or count < 0 or offset + count > size:
            raise ValueError("Windows 程序文件不完整。")
        stream.seek(offset)
        data = stream.read(count)
        if len(data) != count:
            raise ValueError("读取 Windows 程序时文件发生变化。")
        return data

    def number(data, offset, count=4):
        return int.from_bytes(data[offset:offset + count], "little")

    header = read(0, 64)
    offset = number(header, 60)
    if header[:2] != b"MZ" or not 64 <= offset <= 1024 * 1024:
        raise ValueError("未找到受支持的 Windows PE 文件头。")
    coff = read(offset, 24)
    machine, sections = number(coff, 4, 2), number(coff, 6, 2)
    options, flags = number(coff, 20, 2), number(coff, 22, 2)
    if coff[:4] != b"PE\0\0" or not 0 < sections <= 96 or not 96 <= options <= 4096:
        raise ValueError("Windows 程序结构无效或已损坏。")
    if flags & 0x3000 or not flags & 2:
        raise ValueError("DLL、驱动和系统组件不能作为桌面程序安装。")
    optional = read(offset + 24, options)
    if machine == 0x8664 and number(optional, 0, 2) == 0x20B:
        arch, directory = "win64", 112
    elif machine == 0x14C and number(optional, 0, 2) == 0x10B:
        arch, directory = "win32", 96
    else:
        raise ValueError("不支持此 Windows 处理器架构或 PE 格式。")
    if number(optional, 68, 2) not in (2, 3):
        raise ValueError("仅支持普通 Windows 图形或控制台应用，不能运行内核驱动。")
    count = number(optional, directory - 4)
    table_end = offset + 24 + options + sections * 40
    headers_size = number(optional, 60)
    if directory + count * 8 > options or not table_end <= headers_size <= size:
        raise ValueError("PE 目录或节表不完整。")
    ranges = []
    for i in range(sections):
        section = read(offset + 24 + options + i * 40, 40)
        rva, length, position = (number(section, j) for j in (12, 16, 20))
        if length and (position < headers_size or position + length > size):
            raise ValueError("PE 文件节超出实际文件范围。")
        ranges.append((rva, length, position, number(section, 36)))

    def locate(rva, amount, executable=False):
        for addr, length, position, section_flags in ranges:
            if (addr <= rva and rva + amount <= addr + length
                    and (not executable or section_flags & 0x20000000)):
                return position + rva - addr, addr + length - rva
        raise ValueError("PE 入口或依赖目录指向无效位置。")

    entry = number(optional, 16)
    if not entry:
        raise ValueError("该 PE 文件没有程序入口。")
    locate(entry, 1, True)
    imports = set()
    if count >= 2:
        start, length = number(optional, directory + 8), number(optional, directory + 12)
        if start or length:
            if not start or length < 20:
                raise ValueError("PE 导入表不完整。")
            for i in range(min(512, length // 20)):
                descriptor = read(locate(start + i * 20, 20)[0], 20)
                if descriptor == bytes(20):
                    break
                pos, available = locate(number(descriptor, 12), 1)
                name, end, _ = read(pos, min(available, 256)).partition(b"\0")
                if not end or not re.fullmatch(rb"[a-zA-Z0-9._+-]{1,255}", name):
                    raise ValueError("PE 依赖项名称无法确认。")
                imports.add(name.decode("ascii").lower())
            else:
                raise ValueError("PE 导入表无法完整核对。")
    requirements = ["wine64" if arch == "win64" else "wine32"]
    if (count >= 15 and number(optional, directory + 112)) or "mscoree.dll" in imports:
        requirements.append(".NET")
    if any(dll.startswith(("vcruntime", "msvcp", "mfc")) for dll in imports):
        requirements.append("Visual C++")
    return arch, requirements, sorted(imports)


def _msi_info(fd):
    """Use libmsi on the open object, without unpacking or invoking Windows code."""
    def query(action):
        with tempfile.TemporaryFile() as out:
            result = subprocess.run(
                ("/usr/bin/msiinfo", action, "/proc/self/fd/%d" % fd), pass_fds=(fd,),
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                timeout=12, check=False, shell=False, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            if result.returncode or out.tell() > 128 * 1024:
                raise ValueError("无法验证 MSI 数据库。")
            out.seek(0)
            return out.read().decode("utf-8", "replace")

    if not os.access("/usr/bin/msiinfo", os.X_OK):
        raise ValueError("缺少 MSI 只读检查工具 msitools，无法确认该文件。")
    tables = set(query("tables").splitlines())
    if not {"Property", "Directory", "Component", "InstallExecuteSequence"} <= tables:
        raise ValueError("该文件不是受支持的 MSI 安装数据库。")
    templates = re.findall(r"(?mi)^Template:\s*([^;\r\n]*);[0-9, ]*\r?$", query("suminfo"))
    if len(templates) != 1 or templates[0].strip().lower() not in ("intel", "x64"):
        raise ValueError("无法确认 MSI 目标平台，或该平台不受支持。")
    arch = "win64" if templates[0].strip().lower() == "x64" else "win32"
    # MSI can contain custom actions. A successful parse does not imply trust.
    return arch, ["wine64" if arch == "win64" else "wine32", "msiexec"], []


def _inspect_windows_file(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_WINDOWS_PACKAGE_BYTES:
            raise ValueError("安装文件不是受支持的普通文件。")
        kind = path.suffix.lower().lstrip(".")
        if kind == "exe":
            arch, requirements, imports = _pe_info(stream, info.st_size)
        elif kind == "msi" and stream.read(8) == bytes.fromhex("d0cf11e0a1b11ae1"):
            arch, requirements, imports = _msi_info(stream.fileno())
        else:
            raise ValueError("文件内容与安装包类型不符。")
        stream.seek(0)
        sha = hashlib.sha256()
        remaining = info.st_size
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError("安装文件不完整。")
            remaining -= len(chunk)
            sha.update(chunk)
        if _file_stamp(os.fstat(stream.fileno())) != _file_stamp(info) or _file_stamp(path.lstat()) != _file_stamp(info):
            raise ValueError("安装文件在检查期间发生变化，请重新选择。")
    digest = sha.hexdigest()
    return {"ok": True, "state": "inspected", "kind": kind, "architecture": arch,
            "size": info.st_size, "sha256": digest, "identity": _review_token(path, info, digest),
            "requirements": requirements, "imports": imports, "publisher_verified": False}


class WineInstaller:
    def __init__(self, home=None, runner=None, log_path=None, uid_getter=None,
                 spawner=None, sleeper=None, executable=None, execer=None):
        self.home = pathlib.Path(home or pathlib.Path.home())
        self.runner = runner or _run
        self.root = self.home / ".local" / "share" / "ming-wine" / "apps"
        self.desktop_dir = self.home / ".local" / "share" / "applications"
        self.target_desktop_dir = self.home / ".local" / "share" / "ming-wine" / "targets"
        self.log_path = pathlib.Path(
            log_path or self.home / ".local" / "state" / "ming-os" / "wine" / "install.jsonl"
        )
        self.uid_getter = uid_getter or getattr(os, "geteuid", lambda: 1)
        self.spawner = spawner or subprocess.Popen
        self.sleeper = sleeper or time.sleep
        self.executable = executable or (
            shutil.which if runner is None else lambda name: name
        )
        self.execer = execer or os.execvpe

    @staticmethod
    def app_id(application):
        raw_text = str(application)
        if (
            APP_ID_PATTERN.fullmatch(raw_text)
            and "/" not in raw_text and "\\" not in raw_text
            and pathlib.Path(raw_text).suffix.lower() not in {".exe", ".msi"}
        ):
            return raw_text
        raw_path = pathlib.Path(raw_text)
        raw = raw_path.stem
        value = UNSAFE_NAME.sub("-", raw).strip("._-")[:64] or "application"
        if not APP_ID_PATTERN.fullmatch(value):
            raise ValueError("应用名称无法生成安全的应用 ID。")
        identity = str(raw_path.resolve()) if raw_path.is_absolute() else str(raw_path)
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        return "%s-%s" % (value[:47], digest)

    def _ensure_private_directory(self, path, create=True):
        """Create/check a user-owned private path without following links."""
        path = pathlib.Path(path)
        try:
            relative = path.relative_to(self.home)
        except ValueError as exc:
            raise OSError("Wine 应用目录必须位于当前用户目录内。") from exc
        try:
            base_info = self.home.lstat()
        except FileNotFoundError:
            if not create:
                raise OSError("当前用户目录不存在。")
            self.home.mkdir(parents=True, exist_ok=True)
            base_info = self.home.lstat()
        if stat.S_ISLNK(base_info.st_mode) or not stat.S_ISDIR(base_info.st_mode):
            raise OSError("当前用户目录不是安全目录。")
        current_uid = None
        if hasattr(os, "geteuid"):
            try:
                current_uid = int(self.uid_getter())
            except (TypeError, ValueError, OSError):
                current_uid = None
        current = self.home
        for component in relative.parts:
            current = current / component
            try:
                info = current.lstat()
            except FileNotFoundError:
                if not create:
                    raise OSError("Wine 应用目录不存在。")
                current.mkdir(mode=0o700)
                info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise OSError("Wine 应用目录不能是符号链接或普通文件。")
            if current_uid is not None and int(getattr(info, "st_uid", current_uid)) != current_uid:
                raise OSError("Wine 应用目录不属于当前用户。")
            if "ming-wine" in current.relative_to(self.home).parts:
                current.chmod(0o700)
        return path

    def app_dir_for(self, application):
        return self.root / self.app_id(application)

    def prefix_for(self, application):
        return self.app_dir_for(application) / "prefix"

    def metadata_for(self, application):
        return self.app_dir_for(application) / "metadata.json"

    def desktop_for(self, application):
        return self.desktop_dir / ("ming-wine-%s.desktop" % self.app_id(application))

    def _redact(self, value):
        text = str(value or "")[:1024]
        text = text.replace(str(self.home), "$HOME")
        text = re.sub(r"(?i)(password|passwd|token|secret|api[_-]?key)=\S+", r"\1=[REDACTED]", text)
        text = re.sub(r"https?://\S+", "[REDACTED_URL]", text)
        return text

    def _log(self, action, state, application="", detail=""):
        event = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "action": str(action),
            "state": str(state),
            "app_id": self.app_id(application) if application else "",
            "detail": self._redact(detail),
        }
        try:
            self._ensure_private_directory(self.log_path.parent)
            self._ensure_private_file(self.log_path)
            self.log_path.parent.chmod(0o700)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            self.log_path.chmod(0o600)
            if application:
                channel = "launch" if action == "launch" else "install"
                channel_path = self._channel_log_path(application, channel)
                self._ensure_private_directory(channel_path.parent)
                self._ensure_private_file(channel_path)
                channel_path.parent.chmod(0o700)
                with channel_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                channel_path.chmod(0o600)
        except OSError:
            pass

    def _channel_log_path(self, application, channel):
        return (
            self.home / ".local" / "state" / "ming-os" / "wine"
            / self.app_id(application) / ("%s.jsonl" % channel)
        )

    @staticmethod
    def _sha256_file(path):
        digest = hashlib.sha256()
        with pathlib.Path(path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _stage_source(self, source, review, managed_id=None):
        """Publish only an exact, stable copy after rechecking the reviewed object."""
        app_dir = self.root / (managed_id or self.app_id(source))
        source_dir = self._ensure_private_directory(app_dir / "source", create=True)
        staged = source_dir / ("installer." + review["kind"])
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(source, flags), "rb") as handle:
            before = os.fstat(handle.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_size != review["size"]
                    or _review_token(source, before, review["sha256"]) != review["identity"]):
                raise ValueError("安装文件已变动，请重新检查。")
            if shutil.disk_usage(source_dir).free < before.st_size + 16 * 1024**2:
                raise OSError("暂存安装文件的可用空间不足。")
            temp_fd, temp_name = tempfile.mkstemp(prefix=".installer-", dir=str(source_dir))
            try:
                digest = hashlib.sha256()
                total = 0
                with os.fdopen(temp_fd, "wb") as target:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        total += len(chunk)
                        if total > review["size"]:
                            raise ValueError("安装文件大小已变化。")
                        digest.update(chunk)
                        target.write(chunk)
                    target.flush()
                    os.fsync(target.fileno())
                if (total != review["size"] or digest.hexdigest() != review["sha256"]
                        or _file_stamp(os.fstat(handle.fileno())) != _file_stamp(before)
                        or _file_stamp(source.lstat()) != _file_stamp(before)):
                    raise ValueError("复制期间安装文件已变化，请重新检查。")
                self._ensure_private_file(staged)
                os.replace(temp_name, staged)
                return staged, digest.hexdigest()
            finally:
                _unlink_if_exists(pathlib.Path(temp_name))

    def _has_wine32(self):
        # Debian's wine32:i386 installs a loader rather than a wine32 command.
        return bool(self.executable("wine32") or (self.runner is _run and os.access("/usr/lib/wine/wine", os.X_OK)))

    def detect_runtime(self):
        version = ""
        if not self.executable("wineboot"):
            return {"ok": False, "state": "runtime_unavailable", "error": "缺少 wineboot，请先安装 Wine 运行环境。"}
        # Calling wineboot for a probe can create or modify the default prefix.
        for command in (("wine", "--version"),):
            try:
                rc, output, error = self.runner(command, timeout=10)
            except (OSError, subprocess.SubprocessError) as exc:
                return {"ok": False, "state": "runtime_unavailable", "version": version, "error": self._redact(exc)}
            if rc != 0:
                return {
                    "ok": False, "state": "runtime_unavailable", "version": version,
                    "error": self._redact(error or "%s 不可用。" % command[0]),
                }
            if command[0] == "wine":
                version = (output or "").strip().splitlines()[0] if (output or "").strip() else ""
        return {"ok": True, "state": "runtime_ready", "version": version, "error": ""}

    @staticmethod
    def _validate_source(source):
        if not isinstance(source, (str, os.PathLike)) or "\x00" in os.fspath(source):
            return None, "安装文件路径无效。"
        path = pathlib.Path(source).expanduser()
        if path.is_symlink():
            return None, "不允许通过符号链接安装 Windows 应用。"
        try:
            resolved = path.resolve(strict=True)
            info = resolved.stat()
        except (OSError, RuntimeError):
            return None, "找不到 Windows 安装文件。"
        if not stat.S_ISREG(info.st_mode):
            return None, "只能安装普通本地文件。"
        if resolved.suffix.lower() not in {".exe", ".msi"}:
            return None, "只支持 .exe 或 .msi 文件。"
        if not 0 < info.st_size <= MAX_WINDOWS_PACKAGE_BYTES:
            return None, "安装文件大小无效。"
        return resolved, ""

    def inspect(self, source):
        path, error = self._validate_source(source)
        if error:
            return {"ok": False, "state": "validation_failed", "error": error}
        try:
            return _inspect_windows_file(path)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "文件检查未完成，请核对读取权限和 MSI 工具。"
            return {"ok": False, "state": "validation_failed", "error": message}

    @staticmethod
    def detect_architecture(path):
        return _inspect_windows_file(pathlib.Path(path))["architecture"]

    def _write_metadata(self, application, payload):
        _atomic_json(self.metadata_for(application), payload)

    def _write_desktop(self, application, name):
        return self._write_desktop_by_id(self.app_id(application), name)

    def _ensure_private_file(self, path):
        """Reject link/device replacement for a user-owned generated file."""
        path = pathlib.Path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return path
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Wine 生成文件不能是链接或特殊文件。")
        current_uid = None
        if hasattr(os, "geteuid"):
            try:
                current_uid = int(self.uid_getter())
            except (TypeError, ValueError, OSError):
                current_uid = None
        if current_uid is not None and int(getattr(info, "st_uid", current_uid)) != current_uid:
            raise OSError("Wine 生成文件不属于当前用户。")
        return path

    @staticmethod
    def _snapshot_executables(prefix):
        drive_c = pathlib.Path(prefix) / "drive_c"
        if not drive_c.is_dir():
            return set()
        return {
            str(path.resolve())
            for path in drive_c.rglob("*")
            if path.is_file() and path.suffix.lower() == ".exe"
        }

    @staticmethod
    def _discover_launch_target(prefix, before=None):
        before = set(before or ())
        drive_c = pathlib.Path(prefix) / "drive_c"
        if not drive_c.is_dir():
            return None
        rejected = ("unins", "uninstall", "setup", "installer", "update", "crash", "helper")
        candidates = []
        for path in drive_c.rglob("*"):
            if not path.is_file() or path.suffix.lower() != ".exe":
                continue
            resolved = str(path.resolve())
            if resolved in before:
                continue
            parts = [part.casefold() for part in path.relative_to(drive_c).parts]
            if (parts[0] == "windows" or path.is_symlink()
                    or (len(parts) > 1 and parts[1] in {"internet explorer", "windows nt", "windows media player", "common files"})):
                continue
            lower_name = path.name.casefold()
            if any(marker in lower_name for marker in rejected):
                continue
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            candidates.append((-size, len(path.parts), lower_name, path))
        # Never guess a launcher by EXE size when several programs appeared.
        return candidates[0][-1] if len(candidates) == 1 else None

    def _refresh_desktop(self):
        try:
            command = (("/usr/local/bin/ming-refresh-desktop-state",)
                       if os.access("/usr/local/bin/ming-refresh-desktop-state", os.X_OK)
                       else ("update-desktop-database", str(self.desktop_dir)))
            rc, _output, _error = self.runner(command, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return False
        return rc == 0

    def install(self, source, reviewed=None, portable=False):
        if self.uid_getter() == 0:
            return {"ok": False, "state": "permission_denied", "error": "Wine 应用必须由当前登录用户安装。"}
        path, error = self._validate_source(source)
        if error:
            return {"ok": False, "state": "validation_failed", "error": error}
        review = self.inspect(path)
        if not review["ok"]:
            return review
        if portable and (not reviewed or review["kind"] != "exe"):
            return {"ok": False, "state": "review_required", "error": "请先核对单文件 EXE 后再添加便携应用。"}
        if reviewed is not None and reviewed != review["identity"]:
            return {"ok": False, "state": "source_changed", "error": "安装文件已变动，请重新确认。"}
        architecture = review["architecture"]
        kind = review["kind"]
        if architecture == "win32" and not self._has_wine32():
            return {"ok": False, "state": "runtime_32_unavailable", "architecture": architecture,
                    "error": "需要 32 位 Wine 运行环境，本机未提供。请优先选择 x64 安装包或 Linux 版本。"}
        runtime = self.detect_runtime()
        if not runtime["ok"]:
            return runtime
        app_id = self.app_id(path)
        existing = self._load_metadata(path)
        if existing and existing.get("source_sha256") != review["sha256"]:
            return {"ok": False, "state": "source_conflict",
                    "error": "同名安装包的内容已变化，原有应用已保留。请另选文件名或使用厂商升级入口。"}
        if existing and existing.get("state") in ("installed", "installed_with_refresh_warning"):
            return {"ok": False, "state": "already_installed", "error": "该程序已安装，请从应用列表打开。"}
        try:
            staged_path, source_sha256 = self._stage_source(path, review)
        except ValueError as exc:
            return {"ok": False, "state": "source_changed", "error": str(exc)}
        except OSError as exc:
            state = "path_security_failed" if "Wine 应用目录" in str(exc) else "staging_failed"
            return {"ok": False, "state": state, "error": "无法安全暂存安装文件：" + self._redact(exc)}
        prefix = self.prefix_for(path)
        try:
            self._ensure_private_directory(prefix, create=True)
        except OSError as exc:
            error = "Wine 应用目录不安全，已停止安装：%s" % self._redact(exc)
            self._log("install", "path_security_failed", path, error)
            return {"ok": False, "state": "path_security_failed", "kind": kind,
                    "error": error}
        drive = prefix / "drive_c"
        if drive.is_symlink() or (drive.exists() and not drive.is_dir()):
            return {"ok": False, "state": "path_security_failed", "error": "Wine 应用目录无法安全使用。"}
        command = ("wine", "msiexec", "/i", str(staged_path)) if kind == "msi" else ("wine", str(staged_path))
        env = dict(os.environ, WINEPREFIX=str(prefix), WINEARCH=architecture)
        before = self._snapshot_executables(prefix)
        metadata = {
            "schema": "ming.wine.app.v1", "app_id": app_id, "name": path.stem,
            "state": "installing", "kind": kind, "source": str(path),
            "staged_source": str(staged_path), "source_sha256": source_sha256,
            "prefix": str(prefix), "launch_target": "", "architecture": architecture,
            "lab": {"dxvk": False, "proton": False, "game_mode": False},
        }
        metadata["portable"] = portable
        self._write_metadata(path, metadata)
        try:
            self._ensure_private_file(staged_path)
            if self._sha256_file(staged_path) != source_sha256:
                raise OSError("暂存安装包已变化，请重新检查。")
            if portable:
                location = self._ensure_private_directory(drive / "MingPortable")
                launch_target = location / "MingPortable.exe"
                if launch_target.is_symlink() or launch_target.exists():
                    raise OSError("已有便携应用文件，已保留原有数据。")
                os.rename(staged_path, launch_target)
                metadata["staged_source"] = str(launch_target)
            else:
                rc, _output, stderr = self.runner(command, timeout=900, env=env)
                if rc:
                    raise OSError(stderr or "Wine 安装失败。")
                launch_target = self._discover_launch_target(prefix, before)
        except (OSError, subprocess.SubprocessError) as exc:
            metadata.update(state="install_failed", error=self._redact(exc))
            self._write_metadata(path, metadata)
            self._log("install", "install_failed", path, exc)
            return {"ok": False, "state": "install_failed", "kind": kind, "prefix": str(prefix), "error": self._redact(exc)}

        if launch_target is not None:
            launch_target = self._validated_launch_target(path, {"launch_target": str(launch_target)})
        if launch_target is None:
            metadata.update(
                state="installed_needs_launcher",
                error="安装程序已退出，但未能确认唯一的主程序。已保留独立环境，未创建启动入口。",
            )
            self._write_metadata(path, metadata)
            self._log("install", "installed_needs_launcher", path, metadata["error"])
            return {
                "ok": False, "state": "installed_needs_launcher", "kind": kind,
                "app_id": app_id, "prefix": str(prefix), "file": str(path),
                "architecture": architecture, "metadata": metadata,
                "error": metadata["error"],
            }

        desktop = self._write_desktop(path, path.stem)
        metadata["launch_target"] = str(launch_target)
        metadata.update(state="installed", desktop_file=str(desktop))
        metadata.pop("error", None)
        self._write_metadata(path, metadata)
        refreshed = self._refresh_desktop()
        state = "installed" if refreshed else "installed_with_refresh_warning"
        if not refreshed:
            metadata.update(state=state, refresh_warning=True)
            self._write_metadata(path, metadata)
        self._log("install", state, path)
        return {
            "ok": True, "state": state, "kind": kind, "app_id": app_id,
            "architecture": architecture, "metadata": metadata,
            "prefix": str(prefix), "file": str(path), "desktop_file": str(desktop),
            "refresh_ok": refreshed,
        }

    def install_managed(self, source, managed_id, launch_target, display_name=None,
                        version=None, artifact_sha256=None):
        """Install a catalog-owned artifact under its stable application ID.

        The catalog supplies a relative executable path; unlike local imports,
        the installer must never guess a launch target from whatever executable
        happens to be largest in the prefix.
        """
        if self.uid_getter() == 0:
            return {"ok": False, "state": "permission_denied", "error": "Wine 应用必须由当前登录用户安装。"}
        if not APP_ID_PATTERN.fullmatch(str(managed_id)):
            return {"ok": False, "state": "validation_failed", "error": "应用 ID 无效。"}
        target_value = str(launch_target or "")
        target_path = pathlib.PurePosixPath(target_value)
        if (not target_value or target_path.is_absolute() or target_path.parts[:1] != ("drive_c",)
                or any(part in ("", ".", "..") for part in target_path.parts)
                or target_path.suffix.lower() != ".exe"):
            return {"ok": False, "state": "validation_failed", "error": "Wine 启动文件路径无效。"}
        path, error = self._validate_source(source)
        if error:
            self._log("install", "validation_failed", detail=error)
            return {"ok": False, "state": "validation_failed", "error": error}
        runtime = self.detect_runtime()
        if not runtime["ok"]:
            return runtime
        review = self.inspect(path)
        if not review["ok"]:
            return review
        if artifact_sha256 and str(artifact_sha256).lower() != review["sha256"]:
            return {"ok": False, "state": "integrity_failed", "error": "Wine 安装包 SHA256 校验失败。"}
        architecture = review["architecture"]
        kind = review["kind"]
        if architecture == "win32" and not self._has_wine32():
            error = "该安装包需要 32 位 Wine 组件，请选择 x64 安装包或原生版本。"
            self._log("install", "runtime_32_unavailable", path, error)
            return {
                "ok": False, "state": "runtime_32_unavailable",
                "architecture": architecture, "error": error,
            }
        try:
            app_dir = self._ensure_private_directory(
                self.root / str(managed_id), create=True)
        except OSError as exc:
            error = "Wine 应用目录不安全，已停止安装：%s" % self._redact(exc)
            self._log("install", "path_security_failed", str(managed_id), error)
            return {"ok": False, "state": "path_security_failed", "error": error}
        try:
            staged_path, source_sha256 = self._stage_source(path, review, str(managed_id))
        except ValueError as exc:
            return {"ok": False, "state": "source_changed", "error": str(exc)}
        except OSError as exc:
            state = "path_security_failed" if "Wine 应用目录" in str(exc) else "staging_failed"
            error = (
                "Wine 应用目录不安全，已停止安装：%s" % self._redact(exc)
                if state == "path_security_failed"
                else "无法把安装文件复制到受保护的临时目录：%s" % self._redact(exc)
            )
            self._log("install", state, path, error)
            return {"ok": False, "state": state, "error": error}
        if artifact_sha256 and str(artifact_sha256).lower() != source_sha256:
            error = "Wine 安装包 SHA256 校验失败。"
            self._log("install", "integrity_failed", path, error)
            return {"ok": False, "state": "integrity_failed", "error": error}
        try:
            prefix = self._ensure_private_directory(app_dir / "prefix", create=True)
        except OSError as exc:
            error = "Wine 应用目录不安全，已停止安装：%s" % self._redact(exc)
            self._log("install", "path_security_failed", str(managed_id), error)
            return {"ok": False, "state": "path_security_failed", "error": error}
        command = ("wine", "msiexec", "/i", str(staged_path)) if kind == "msi" else ("wine", str(staged_path))
        env = dict(os.environ, WINEPREFIX=str(prefix), WINEARCH=architecture)
        metadata = {
            "schema": "ming.wine.app.v1", "app_id": str(managed_id),
            "name": str(display_name or path.stem), "version": version,
            "state": "installing", "kind": kind, "source": str(path),
            "staged_source": str(staged_path), "source_sha256": source_sha256,
            "prefix": str(prefix), "launch_target": "", "architecture": architecture,
            "catalog_app_id": str(managed_id),
            "lab": {"dxvk": False, "proton": False, "game_mode": False},
        }
        self._write_metadata_by_id(str(managed_id), metadata)
        try:
            self._ensure_private_file(staged_path)
            if self._sha256_file(staged_path) != source_sha256:
                raise OSError("暂存安装包已变化，请重新检查。")
            rc, output, stderr = self.runner(command, timeout=900, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            metadata.update(state="install_failed", error=self._redact(exc))
            self._write_metadata_by_id(str(managed_id), metadata)
            return {"ok": False, "state": "install_failed", "app_id": str(managed_id), "error": self._redact(exc)}
        if rc != 0:
            metadata.update(state="install_failed", error=self._redact(stderr or "Wine 安装失败。"))
            self._write_metadata_by_id(str(managed_id), metadata)
            return {"ok": False, "state": "install_failed", "app_id": str(managed_id), "error": metadata["error"]}
        candidate = prefix / pathlib.Path(*target_path.parts)
        resolved_target = self._validated_launch_target(str(managed_id), {"launch_target": str(candidate)})
        if resolved_target is None:
            error = "安装已完成，但目录中没有清单指定的可启动程序。"
            metadata.update(state="installed_needs_launcher", error=error)
            self._write_metadata_by_id(str(managed_id), metadata)
            return {"ok": False, "state": "installed_needs_launcher", "app_id": str(managed_id), "metadata": metadata, "error": error}
        desktop = self._write_desktop_by_id(str(managed_id), str(display_name or path.stem))
        metadata.update(state="installed", launch_target=str(resolved_target), desktop_file=str(desktop))
        metadata.pop("error", None)
        self._write_metadata_by_id(str(managed_id), metadata)
        refreshed = self._refresh_desktop()
        state = "installed" if refreshed else "installed_with_refresh_warning"
        if not refreshed:
            # Preserve the warning across restarts so the store and Toolbox do
            # not silently turn a verified install into a false clean state.
            metadata["state"] = state
            metadata["refresh_warning"] = True
            self._write_metadata_by_id(str(managed_id), metadata)
        self._log("install", state, str(managed_id))
        return {"ok": True, "state": state, "app_id": str(managed_id), "metadata": metadata,
                "prefix": str(prefix), "desktop_file": str(desktop), "refresh_ok": refreshed,
                "publisher_verified": False}

    def _write_metadata_by_id(self, managed_id, payload):
        app_dir = self._ensure_private_directory(self.root / managed_id, create=False)
        _atomic_json(app_dir / "metadata.json", payload)

    def _write_desktop_by_id(self, managed_id, name):
        desktop = self.desktop_dir / ("ming-wine-%s.desktop" % managed_id)
        target_desktop = self.target_desktop_dir / ("ming-wine-target-%s.desktop" % managed_id)
        self._ensure_private_directory(desktop.parent, create=True)
        self._ensure_private_directory(target_desktop.parent, create=True)
        self._ensure_private_file(desktop)
        self._ensure_private_file(target_desktop)
        target_desktop.write_text(
            "[Desktop Entry]\nType=Application\nName=%s\nExec=/usr/local/bin/ming-wine-installer run %s\nIcon=application-x-ms-dos-executable\nTerminal=false\nStartupWMClass=%s\nX-Ming-Managed=true\n"
            % (_desktop_escape(name), managed_id, _desktop_escape(name)), encoding="utf-8")
        target_desktop.chmod(0o644)
        if (os.access("/usr/local/bin/ming-launch", os.X_OK)
                and re.fullmatch(r"[/A-Za-z0-9_.-]+", str(target_desktop))):
            launch = "/usr/local/bin/ming-launch --desktop-file %s --source desktop" % target_desktop
        else:
            # Ming 27 ships the Wine manager without the legacy launch broker.
            # Only the validated ID crosses the desktop Exec boundary.
            launch = "/usr/local/bin/ming-wine-installer run " + managed_id
        desktop.write_text(
            "[Desktop Entry]\nType=Application\nName=%s\nComment=通过 Ming Wine 兼容层启动\nExec=%s\n"
            "Icon=application-x-ms-dos-executable\nTerminal=false\nCategories=Utility;\nStartupNotify=true\n"
            "X-Ming-Wine-App=%s\nX-Ming-Managed=true\n"
            % (_desktop_escape(name), launch, managed_id), encoding="utf-8")
        desktop.chmod(0o644)
        return desktop

    def _load_metadata(self, application):
        app_dir = self.app_dir_for(application)
        try:
            self._ensure_private_directory(app_dir, create=False)
            metadata_path = app_dir / "metadata.json"
            info = metadata_path.lstat()
            if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                    or info.st_size > 256 * 1024):
                return None
        except (OSError, ValueError):
            return None
        try:
            data = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("app_id") == self.app_id(application) else None

    def _validated_launch_target(self, application, metadata):
        prefix = self.prefix_for(application)
        try:
            self._ensure_private_directory(prefix, create=False)
            prefix_absolute = prefix.absolute()
            target = pathlib.Path(str(metadata.get("launch_target") or ""))
            if not target.is_absolute():
                return None
            target_absolute = target.absolute()
            relative = target_absolute.relative_to(prefix_absolute)
        except (OSError, RuntimeError, ValueError):
            return None
        if (not relative.parts or any(part in ("", ".", "..") for part in relative.parts)
                or relative.suffix.lower() != ".exe" or relative.parts[0] != "drive_c"):
            return None
        current = prefix_absolute
        uid = None
        if hasattr(os, "geteuid"):
            try:
                uid = int(self.uid_getter())
            except (TypeError, ValueError, OSError):
                uid = None
        for index, component in enumerate(relative.parts):
            current = current / component
            try:
                info = current.lstat()
            except OSError:
                return None
            is_last = index == len(relative.parts) - 1
            if stat.S_ISLNK(info.st_mode):
                return None
            if is_last:
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return None
            elif not stat.S_ISDIR(info.st_mode):
                return None
            if uid is not None and int(getattr(info, "st_uid", uid)) != uid:
                return None
        try:
            if metadata.get("portable") and self._sha256_file(current) != metadata.get("source_sha256"):
                return None
            with current.open("rb") as stream:
                _pe_info(stream, os.fstat(stream.fileno()).st_size)
        except (OSError, ValueError):
            return None
        return current

    def _lab_state(self, application):
        path = (
            self.home / ".local" / "share" / "ming-wine" / "lab"
            / ("%s.json" % self.app_id(application))
        )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {
            key: bool(data.get(key, False))
            for key in ("dxvk", "proton", "game_mode", "verbose_logs")
        }

    def launch(self, application):
        if self.uid_getter() == 0:
            return {"ok": False, "state": "permission_denied", "error": "请以普通用户运行 Wine。"}
        metadata = self._load_metadata(application)
        if not metadata or metadata.get("state") not in {"installed", "installed_with_refresh_warning"}:
            return {"ok": False, "state": "not_installed", "error": "找不到可启动的 Wine 应用。"}
        target = self._validated_launch_target(application, metadata)
        prefix = self.prefix_for(application)
        if target is None or not target.is_file() or not prefix.is_dir():
            self._log("launch", "launch_target_invalid", application, "target outside prefix or missing")
            return {"ok": False, "state": "launch_target_invalid", "error": "应用启动目标不在受信任的 Wine 前缀内。"}
        env = dict(os.environ, WINEPREFIX=str(prefix), WINEARCH=str(metadata.get("architecture") or "win64"))
        try:
            process = self.spawner(
                ("wine", str(target)), env=env, shell=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self._log("launch", "launch_failed", application, exc)
            return {"ok": False, "state": "launch_failed", "error": self._redact(exc)}
        for _attempt in range(8):
            return_code = process.poll()
            if return_code is not None:
                error = "Wine 应用启动后立即退出（状态码 %s）。" % return_code
                self._log("launch", "launch_failed", application, error)
                return {"ok": False, "state": "launch_failed", "error": error}
            self.sleeper(0.15)
        if process.poll() is not None:
            error = "Wine 应用未能稳定运行。"
            self._log("launch", "launch_failed", application, error)
            return {"ok": False, "state": "launch_failed", "error": error}
        self._log("launch", "started", application)
        return {"ok": True, "state": "started", "pid": getattr(process, "pid", 0)}

    def run_foreground(self, application):
        if self.uid_getter() == 0:
            return {"ok": False, "state": "permission_denied", "error": "请以普通用户运行 Wine。"}
        metadata = self._load_metadata(application)
        if not metadata or metadata.get("state") not in {"installed", "installed_with_refresh_warning"}:
            return {"ok": False, "state": "not_installed", "error": "找不到可启动的 Wine 应用。"}
        target = self._validated_launch_target(application, metadata)
        if target is None:
            return {"ok": False, "state": "launch_target_invalid", "error": "应用启动目标不在受信任的 Wine 前缀内。"}
        prefix = self.prefix_for(application)
        env = dict(
            os.environ,
            WINEPREFIX=str(prefix),
            WINEARCH=str(metadata.get("architecture") or "win64"),
        )
        lab = self._lab_state(application)
        command = ["wine", str(target)]
        if lab["dxvk"]:
            env["WINEDLLOVERRIDES"] = "dxgi,d3d11=n,b"
        if lab["proton"]:
            proton = self.executable("proton")
            if not proton:
                return {"ok": False, "state": "lab_dependency_missing", "error": "已为此应用启用 Proton，但 Proton 尚未安装。"}
            env["STEAM_COMPAT_DATA_PATH"] = str(prefix)
            command = [proton, "run", str(target)]
        if lab["game_mode"]:
            gamemode = self.executable("gamemoderun")
            if not gamemode:
                return {"ok": False, "state": "lab_dependency_missing", "error": "已为此应用启用游戏模式，但 GameMode 尚未安装。"}
            command.insert(0, gamemode)
        if lab["verbose_logs"]:
            env["WINEDEBUG"] = "+timestamp,+seh,+module"
        self._log("launch", "exec", application)
        try:
            self.execer(command[0], tuple(command), env)
        except OSError as exc:
            self._log("launch", "launch_failed", application, exc)
            return {"ok": False, "state": "launch_failed", "error": self._redact(exc)}
        return {"ok": True, "state": "exec_requested", "argv": command}

    def uninstall(self, application):
        if self.uid_getter() == 0:
            return {"ok": False, "state": "permission_denied", "error": "请以普通用户运行 Wine。"}
        app_dir = self.app_dir_for(application)
        prefix = self.prefix_for(application)
        metadata = self._load_metadata(application) or {}
        launch_target = self._validated_launch_target(application, metadata)
        if not launch_target or metadata.get("state") not in ("installed", "installed_with_refresh_warning"):
            return {"ok": False, "state": "uninstall_unverified",
                    "error": "无法确认已安装的程序。为保护数据，保留了原有兼容环境。"}
        try:
            self._ensure_private_directory(app_dir, create=False)
            self._ensure_private_directory(prefix, create=False)
        except OSError as exc:
            self._log("uninstall", "path_security_failed", application, exc)
            return {"ok": False, "state": "path_security_failed",
                    "error": "Wine 应用目录不安全，已停止卸载。"}
        if not app_dir.is_dir() or not prefix.is_dir():
            return {"ok": False, "state": "not_installed", "prefix": str(prefix), "error": "找不到该应用的 Wine 前缀。"}
        try:
            command = ("wine", "uninstaller")
            if metadata.get("kind") == "msi":
                staged = self._ensure_private_directory(app_dir / "source", create=False) / "installer.msi"
                self._ensure_private_file(staged)
                if self._sha256_file(staged) != metadata.get("source_sha256"):
                    raise OSError("已保存的 MSI 文件已变化，请重新检查。")
                command = ("wine", "msiexec", "/x", str(staged))
            if metadata.get("portable"):
                rc, stderr = 0, ""
            else:
                rc, _, stderr = self.runner(command, timeout=300, env=dict(os.environ, WINEPREFIX=str(prefix)))
        except (OSError, subprocess.SubprocessError) as exc:
            self._log("uninstall", "uninstall_failed", application, exc)
            return {"ok": False, "state": "uninstall_failed", "error": self._redact(exc)}
        if rc != 0:
            error = self._redact(stderr or "Wine 卸载失败。")
            self._log("uninstall", "uninstall_failed", application, error)
            return {"ok": False, "state": "uninstall_failed", "error": error}
        if not metadata.get("portable") and launch_target.is_file():
            error = "卸载程序已关闭，但应用文件仍存在；为避免误删数据，Ming 工具箱没有清理该兼容环境。"
            self._log("uninstall", "uninstall_cancelled_or_incomplete", application, error)
            return {"ok": False, "state": "uninstall_cancelled_or_incomplete", "error": error}
        return self._retire(application, "uninstalled")

    def _managed_target(self, app_id, metadata):
        if (not metadata or metadata.get("schema") != "ming.wine.app.v1"
                or metadata.get("state") not in ("installed", "installed_with_refresh_warning")
                or metadata.get("architecture") not in ("win32", "win64")
                or metadata.get("prefix") != str(self.prefix_for(app_id))):
            return None
        return self._validated_launch_target(app_id, metadata)

    def archive(self, app_id):
        """Remove a managed entry while retaining the whole Wine environment."""
        if self.uid_getter() == 0:
            return {"ok": False, "state": "permission_denied", "error": "请以普通用户管理 Windows 应用。"}
        if (not isinstance(app_id, str) or not APP_ID_PATTERN.fullmatch(app_id)
                or self.app_id(app_id) != app_id or not self._managed_target(app_id, self._load_metadata(app_id))):
            return {"ok": False, "state": "archive_unverified",
                    "error": "无法确认这个已安装的 Windows 应用，未移动应用或个人数据。"}
        return self._retire(app_id, "archived")

    def _retire(self, application, state):
        app_id = self.app_id(application)
        prefix = self.prefix_for(application)
        saved = None
        moved = False
        entries = (self.desktop_for(application), self.target_desktop_dir / ("ming-wine-target-%s.desktop" % app_id))
        try:
            resolved_root = self._ensure_private_directory(self.root, create=False)
            resolved_app = self._ensure_private_directory(self.app_dir_for(application), create=False)
            if resolved_app.parent != resolved_root:
                raise OSError("拒绝清理 Wine 应用目录以外的路径。")
            for entry in entries:
                if os.path.lexists(entry):
                    self._ensure_private_directory(entry.parent, create=False)
            recovery = self._ensure_private_directory(self.root.parent / "recovery", create=True)
            saved = pathlib.Path(tempfile.mkdtemp(prefix=app_id + "-", dir=str(recovery)))
            os.rename(resolved_app, saved / "app")
            moved = True
            for entry in entries:
                try:
                    entry.unlink()
                except FileNotFoundError:
                    pass
        except OSError as exc:
            self._log("uninstall", "cleanup_failed", application, exc)
            if moved:
                return {"ok": True, "state": state, "prefix": str(prefix), "recovery": str(saved / "app"),
                        "cleanup_warning": "已保留数据，部分桌面入口未能移除，刷新后检查。"}
            if saved:
                try:
                    saved.rmdir()
                except OSError:
                    pass
            return {"ok": False, "state": "cleanup_failed", "error": self._redact(exc)}
        self._refresh_desktop()
        self._log("uninstall", state, application)
        return {"ok": True, "state": state, "prefix": str(prefix), "recovery": str(saved / "app")}

    def list_apps(self, *, verified=False):
        items = []
        try:
            self._ensure_private_directory(self.root, create=False)
            candidates = sorted(self.root.iterdir(), key=lambda path: path.name)
        except OSError:
            return items
        for app_dir in candidates:
            try:
                info = app_dir.lstat()
                if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
                        or not APP_ID_PATTERN.fullmatch(app_dir.name)):
                    continue
                self._ensure_private_directory(app_dir, create=False)
                metadata_path = app_dir / "metadata.json"
                metadata_info = metadata_path.lstat()
                if (stat.S_ISLNK(metadata_info.st_mode)
                        or not stat.S_ISREG(metadata_info.st_mode)
                        or metadata_info.st_size > 256 * 1024):
                    continue
            except OSError:
                continue
            try:
                data = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (isinstance(data, dict) and data.get("app_id") == app_dir.name
                    and (not verified or (self.app_id(app_dir.name) == app_dir.name
                                          and self._managed_target(app_dir.name, data)))):
                items.append(data)
        return items


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ming-wine-installer")
    parser.add_argument("action", choices=("runtime", "inspect", "install", "portable", "launch", "run", "uninstall", "archive", "list"))
    parser.add_argument("value", nargs="?")
    parser.add_argument("--reviewed", help="identity returned by inspect")
    parser.add_argument("--verified", action="store_true", help="verify managed application records for list")
    args = parser.parse_args(argv)
    if args.verified and args.action != "list":
        parser.error("--verified only applies to list")
    installer = WineInstaller()
    if installer.uid_getter() == 0:
        result = {"ok": False, "state": "permission_denied", "error": "请以普通用户运行 Windows 兼容助手。"}
    elif args.action == "runtime":
        result = installer.detect_runtime()
    elif args.action == "list":
        result = {"ok": True, "state": "listed", "apps": installer.list_apps(verified=args.verified)}
    elif not args.value:
        result = {"ok": False, "state": "invalid_request", "error": "缺少应用或安装文件。"}
    elif args.action == "inspect":
        result = installer.inspect(args.value)
    elif args.action in ("install", "portable"):
        if not re.fullmatch(r"[0-9a-f]{64}", args.reviewed or ""):
            result = {"ok": False, "state": "review_required", "error": "请先检查文件并确认安装。"}
        else:
            result = installer.install(args.value, reviewed=args.reviewed, portable=args.action == "portable")
    elif args.action == "launch":
        result = installer.launch(args.value)
    elif args.action == "run":
        result = installer.run_foreground(args.value)
    elif args.action == "archive":
        result = installer.archive(args.value)
    else:
        result = installer.uninstall(args.value)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
