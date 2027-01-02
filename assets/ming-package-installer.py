#!/usr/bin/env python3
"""Safely inspect and install local Debian packages for Ming OS."""

import argparse
from ming_argparse import add_required_subparsers
import configparser
import contextlib
import hashlib
import importlib.util
import json
import pathlib
import re
import stat
import subprocess
import os
import shlex
import shutil
import sys
import tempfile
from datetime import datetime

def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows test host fallback
    fcntl = None


SUPPORTED_ARCHITECTURES = {"amd64", "all"}
PACKAGE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
VERSION_PATTERN = re.compile(r"^[0-9A-Za-z.+:~\-]+$")
SYSTEM_APPLICATIONS = pathlib.Path("/usr/share/applications")
OPT_APPS_ROOT = pathlib.Path("/opt/apps")
OPT_PROXY_DIR = pathlib.Path("/usr/local/share/applications")
OPT_PROXY_MANIFEST = pathlib.Path("/var/lib/ming-os/desktop-proxies/manifest-v1.json")
OPT_PROXY_GENERATION = "ming-opt-desktop-proxies-v1"
OPT_PROXY_NAME_PATTERN = re.compile(r"^ming-opt-[0-9a-f]{64}\.desktop$")
LOCAL_USER_PATTERN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def _run(command, timeout=20):
    completed = subprocess.run(
        list(command),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        check=False,
        text=True,
        env=dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive"),
        timeout=timeout,
    )
    return completed.returncode, completed.stdout, completed.stderr


class PackageInstaller:
    def __init__(self, runner=None, log_path=None, uid_getter=None, logger=None,
                 opt_apps_root=OPT_APPS_ROOT, proxy_dir=OPT_PROXY_DIR,
                 proxy_manifest=OPT_PROXY_MANIFEST, environ=None):
        self.runner = runner or _run
        self.log_path = pathlib.Path(log_path or "/var/log/ming-package-installer.log")
        self.uid_getter = uid_getter or getattr(os, "geteuid", lambda: 1)
        self.logger = logger
        self.opt_apps_root = pathlib.Path(opt_apps_root)
        self.proxy_dir = pathlib.Path(proxy_dir)
        self.proxy_manifest = pathlib.Path(proxy_manifest)
        self.environ = os.environ if environ is None else environ

    def _result(self, ok, **values):
        result = {
            "ok": bool(ok),
            "action": "inspect",
            "file": "",
            "package": "",
            "version": "",
            "architecture": "",
            "error": "",
            "state": "",
            "error_code": "",
            "installed": False,
            "launch_ready": False,
            "log_path": str(self.log_path),
            "launchers": [],
            "launcher_warnings": [],
        }
        result.update(values)
        return result

    def _log(self, message):
        line = "[%s] %s" % (datetime.now().strftime("%F %T"), message)
        try:
            if self.logger is not None:
                self.logger(line)
            else:
                self._append_private_log(line)
        except OSError:
            # Logging must not turn a completed package transaction into a
            # second install. An unverifiable journal never authorizes work.
            pass

    def _append_private_log(self, line):
        """Append one diagnostic without inheriting a caller's permissive umask."""
        path = self.log_path.absolute()
        if os.name != "posix":
            # Non-Linux test host only. The privileged service is Linux-only.
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
            return
        uid = os.geteuid()
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        parent = os.open(path.anchor, directory_flags)
        try:
            for name in path.parent.parts[1:]:
                if name in ("", ".", ".."):
                    return
                try:
                    child = os.open(name, directory_flags, dir_fd=parent)
                except FileNotFoundError:
                    # /var/log normally exists. Only create private subfolders
                    # under an existing directory of our own.
                    base = os.fstat(parent)
                    if base.st_uid != uid or base.st_mode & 0o022:
                        return
                    os.mkdir(name, 0o700, dir_fd=parent)
                    child = os.open(name, directory_flags, dir_fd=parent)
                os.close(parent)
                parent = child
            info = os.fstat(parent)
            if info.st_uid != uid or info.st_mode & 0o022:
                return
            try:
                previous = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                previous = None

            def regular(st):
                return (stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_nlink == 1
                        and not st.st_mode & 0o7111)

            if previous is not None and (not regular(previous) or previous.st_mode & 0o600 != 0o600):
                return
            flags = os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            if previous is None:
                flags |= os.O_CREAT | os.O_EXCL
            fd = os.open(path.name, flags, 0o600, dir_fd=parent)
            try:
                opened = os.fstat(fd)
                if not regular(opened):
                    return
                if previous is not None and (not os.path.samestat(previous, opened)
                                             or opened.st_mode & 0o600 != 0o600):
                    return
                if stat.S_IMODE(opened.st_mode) != 0o600:
                    # Preserve existing bytes. Tighten only our own, single-link file.
                    os.fchmod(fd, 0o600)
                current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                if (not os.path.samestat(current, opened) or not regular(current)
                        or stat.S_IMODE(current.st_mode) != 0o600):
                    return
                with os.fdopen(fd, "a", encoding="utf-8", closefd=False) as handle:
                    handle.write(line + "\n")
                    handle.flush()
                    os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.close(parent)

    def _call(self, command, timeout):
        try:
            returncode, output, error = self.runner(command, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 124, "", "命令执行超时。"
        except (OSError, UnicodeError) as exception:
            return 127, "", str(exception)
        return int(returncode), output or "", error or ""

    def _pkexec_caller_administrator_ready(self):
        """Verify the desktop caller when this helper crossed Polkit.

        Direct root calls are retained for the image build and recovery tools.
        A Polkit call always carries PKEXEC_UID and must map to one password-
        backed local administrator before any package mutation starts.
        """
        caller_uid = str(self.environ.get("PKEXEC_UID") or "").strip()
        if not caller_uid:
            return True
        if not caller_uid.isdigit() or not 1000 <= int(caller_uid) < 60000:
            return False
        rc, record, _error = self._call(("getent", "passwd", caller_uid), timeout=5)
        fields = record.strip().split(":")
        if (rc != 0 or len(fields) < 7 or not LOCAL_USER_PATTERN.fullmatch(fields[0])
                or fields[0] in {"root", "nobody"} or fields[2] != caller_uid):
            return False
        user_name = fields[0]
        status_rc, status, _error = self._call(("passwd", "-S", user_name), timeout=5)
        groups_rc, groups, _error = self._call(("id", "-nG", user_name), timeout=5)
        status_fields = status.split()
        password_ready = status_rc == 0 and len(status_fields) >= 2 and status_fields[1] == "P"
        administrator = groups_rc == 0 and "sudo" in set(groups.split())
        return password_ready and administrator

    def _package_file(self, package_file):
        path = pathlib.Path(package_file).expanduser()
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None, "找不到本地 DEB 软件包。"
        try:
            mode = resolved.stat().st_mode
        except OSError:
            return None, "无法读取本地 DEB 软件包。"
        if path.is_symlink() or not stat.S_ISREG(mode):
            return None, "只能安装普通本地 DEB 文件。"
        if resolved.suffix.lower() != ".deb":
            return None, "只能安装 .deb 软件包。"
        return resolved, ""

    @staticmethod
    def _metadata_fields(output):
        expected = ("package", "version", "architecture")
        lines = [line for line in output.split("\n") if line.strip()]
        labeled = {}
        for line in lines:
            name, separator, value = line.partition(":")
            name = name.lower()
            if separator and name in expected:
                if name in labeled:
                    return ()
                labeled[name] = value.strip()
        if len(lines) != len(expected):
            return ()
        if labeled:
            return tuple(labeled.get(name, "") for name in expected)
        # Preserve the existing plain-value format for alternate runners.
        return tuple(line.strip() for line in lines)

    def inspect(self, package_file):
        path, error = self._package_file(package_file)
        if error:
            return self._result(False, state="validation_failed", error=error)
        command = ("dpkg-deb", "--field", str(path), "Package", "Version", "Architecture")
        returncode, output, command_error = self._call(command, timeout=20)
        if returncode != 0:
            return self._result(
                False,
                file=str(path),
                state="validation_failed",
                error="无法读取 DEB 软件包元数据：%s" % (command_error.strip() or "dpkg-deb 失败"),
            )
        fields = self._metadata_fields(output)
        if len(fields) != 3 or not all(fields):
            return self._result(
                False, file=str(path), state="validation_failed",
                error="DEB 软件包元数据不完整。")
        name, version, architecture = fields
        if not PACKAGE_PATTERN.fullmatch(name) or not VERSION_PATTERN.fullmatch(version):
            return self._result(
                False, file=str(path), state="validation_failed",
                error="DEB 软件包元数据格式无效。")
        if architecture not in SUPPORTED_ARCHITECTURES:
            return self._result(
                False,
                file=str(path),
                package=name,
                version=version,
                architecture=architecture,
                state="validation_failed",
                error="该 DEB 软件包不是 amd64 或 all 架构。",
            )
        return self._result(
            True,
            file=str(path),
            package=name,
            version=version,
            architecture=architecture,
            state="inspected",
        )

    @staticmethod
    def _apt_install_command(package_file):
        # Match the Store policy. A local DEB must not require network access
        # just to fetch Recommends. APT still resolves Depends and Pre-Depends.
        return (
            "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
            "-o", "Dpkg::Lock::Timeout=30", "install", str(package_file),
        )

    @staticmethod
    def _apt_fix_command(*, local_deb=False):
        options = ("--no-install-recommends",) if local_deb else ()
        return (
            "apt-get", "-y", "--no-remove", *options, "-o", "Dpkg::Use-Pty=0",
            "-o", "Dpkg::Lock::Timeout=30", "-f", "install",
        )

    @staticmethod
    def _apt_reinstall_command(package):
        return (
            "apt-get", "-y", "--no-remove", "-o", "Dpkg::Use-Pty=0", "--reinstall",
            "-o", "Dpkg::Lock::Timeout=30", "install", package,
        )

    @staticmethod
    def _install_failure(error):
        """Classify apt failures without exposing repository URLs or raw output."""
        text = (error or "").lower()
        if re.search(r"\b(?:could not (?:get|open)|unable to (?:acquire|lock)|failed to (?:acquire|lock))"
                     r"[^\n]{0,80}\block\b|\block[- ](?:frontend|held|file)\b", text):
            return "package_busy", "E_PACKAGE_BUSY", "软件安装器正在被其他任务使用，请稍后重试。"
        return "install_failed", "E_RESOLVER_FAILED", "无法满足软件包依赖或完成安装，请检查软件包和网络后重试。"

    def _pending_configuration(self, inspected, output, error):
        """Only report a matching dpkg record, never copy tool output to logs."""
        name = inspected["package"]
        rc, raw, _ = self._call(("dpkg-query", "-W",
            "-f=${db:Status-Status}\t${Version}\t${Architecture}", name), timeout=15)
        parts = raw.rstrip("\n").split("\t")
        pending = ("half-configured", "half-installed", "unpacked", "triggers-awaited", "triggers-pending")
        if (rc or len(parts) != 3 or parts[0] not in pending
                or parts[1:] != [inspected["version"], inspected["architecture"]]):
            return None
        diagnostic = ((output or "")[-65536:] + "\n" + (error or "")[-65536:]).lower()
        tags = {"postinst": r"post-installation script|postinst:",
                "preinst": r"pre-installation script|preinst:",
                "permission": r"permission denied|operation not permitted",
                "disk": r"no space left on device|disk quota exceeded|read-only file system",
                "missing-tool": r"command not found|: not found(?:\s|$)",
                "linker": r"cannot open shared object file|error while loading shared libraries",
                "dependency": r"unmet dependencies|dependency problems",
                "helper-file": r"(?:^|[: /])file: (?:command )?not found",
                "helper-readelf": r"(?:^|[: /])readelf: (?:command )?not found",
                "helper-hexdump": r"(?:^|[: /])hexdump: (?:command )?not found",
                "helper-python2": r"(?:^|[: /])python2: (?:command )?not found",
                "helper-xdg": r"(?:^|[: /])xdg-(?:desktop-(?:icon|menu)|mime|icon-resource): (?:command )?not found",
                "desktop": r"xdg-desktop-menu:|xdg-mime:|desktop-file-install:",
                "signal": r"killed by signal|segmentation fault|illegal instruction"}
        facts = [k for k,pattern in tags.items() if re.search(pattern, diagnostic)]
        self._log("dpkg pending %s %s signals=%s" % (name, parts[0], ",".join(facts) or "unknown"))
        # A line number in the package manager's own script can be useful
        # for offline review. No paths, commands or untrusted text are saved.
        reference = r"(?:^|\n)/var/lib/dpkg/info/" + re.escape(name) + r"(?::amd64)?[.]postinst: (?:line )?([1-9][0-9]{0,5}):"
        locations = sorted({int(v) for v in re.findall(reference, diagnostic)})[:8]
        if locations:
            self._log("dpkg postinst %s lines=%s" % (name, ",".join(map(str,locations))))
        return parts[0]

    def _installed(self, package, expected=None):
        query = "-f=${db:Status-Abbrev}"
        if expected is not None:
            query += "\t${Version}\t${Architecture}"
        returncode, output, _error = self._call(("dpkg-query", "-W", query, package), timeout=20)
        fields = output.strip().split("\t")
        if returncode != 0 or fields[0].strip() != "ii":
            return False
        return expected is None or fields[1:] == [expected["version"], expected["architecture"]]

    def _refresh_caches(self):
        refresh = {}
        desktop_results = []
        for directory in (self.proxy_dir, pathlib.Path("/usr/share/applications")):
            if directory == self.proxy_dir and not directory.exists():
                continue
            command = ("update-desktop-database", directory.as_posix())
            returncode, _output, _error = self._call(command, timeout=30)
            desktop_results.append(returncode == 0)
        refresh["desktop_database"] = all(desktop_results)
        returncode, _output, _error = self._call(
            ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor"), timeout=30)
        refresh["icon_cache"] = returncode == 0
        refresh["desktop_state"] = self._refresh_desktop_state()
        return refresh

    def _refresh_desktop_state(self):
        # Ming Shell reads the desktop entries on each launcher open.
        if pathlib.Path("/usr/bin/ming-shell").is_file():
            return True
        helper = shutil.which("ming-refresh-desktop-state")
        if not helper:
            return False
        returncode, _output, _error = self._call((helper,), timeout=20)
        return returncode == 0

    @staticmethod
    def _desktop_program(argv):
        """Resolve the executable position without interpreting shell syntax."""
        values = list(argv or ())
        if not values:
            return "", "启动器没有有效的启动命令。"
        command = pathlib.PurePath(values[0]).name
        if command in {"sh", "bash", "dash", "zsh", "fish"} and "-c" in values[1:]:
            return "", "为保护系统安全，不支持通过 shell -c 启动的软件入口。"
        if command == "env":
            offset = 1
            while offset < len(values) and (
                    values[offset].startswith("-") or "=" in values[offset]):
                offset += 1
            values = values[offset:]
        if not values:
            return "", "启动器没有有效的启动程序。"
        return values[0], ""

    def _launcher_record(self, path):
        path = pathlib.Path(path)
        record = {"path": str(path), "name": path.stem, "ok": False, "error": ""}
        try:
            if not path.is_file() or path.stat().st_size == 0:
                raise OSError("启动器文件不存在或为空")
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            parser.optionxform = str
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                parser.read_file(handle)
            if not parser.has_section("Desktop Entry"):
                record["error"] = "启动器缺少 Desktop Entry 配置。"
                return record
            entry = parser["Desktop Entry"]
            record["name"] = entry.get("Name[zh_CN]") or entry.get("Name") or path.stem
            entry_type = entry.get("Type", "Application").strip()
            hidden = entry.get("Hidden", "").strip().lower() == "true"
            no_display = entry.get("NoDisplay", "").strip().lower() == "true"
            if entry_type != "Application" or hidden or no_display:
                record.update(ok=True, ignored=True, launchable=False)
                return record
            exec_line = entry.get("Exec", "").strip()
            if not exec_line:
                record["error"] = "启动器没有 Exec 启动命令。"
                return record
            try:
                argv = [item for item in shlex.split(exec_line) if not item.startswith("%")]
            except ValueError:
                record["error"] = "启动器的 Exec 格式无法解析。"
                return record
            program, error = self._desktop_program(argv)
            if error:
                record["error"] = error
                return record
            candidate = pathlib.Path(program)
            if program.startswith("/") or candidate.is_absolute():
                executable = candidate
            elif "/" in program or "\\" in program:
                record["error"] = "启动程序路径无效：%s" % program
                return record
            else:
                found = shutil.which(program)
                executable = pathlib.Path(found) if found else None
            if not executable or not executable.is_file():
                record["error"] = "找不到启动程序：%s" % program
                return record
            if not os.access(str(executable), os.X_OK):
                record["error"] = "启动程序没有执行权限：%s" % executable
                return record
            try:
                with executable.open("rb") as handle:
                    is_elf = handle.read(4) == b"\x7fELF"
            except OSError:
                is_elf = False
            if is_elf:
                _rc, output, _error = self._call(("ldd", str(executable)), timeout=20)
                missing = [line.strip() for line in output.splitlines() if "not found" in line]
                if missing:
                    record["error"] = "缺少运行库：%s" % "; ".join(missing[:3])
                    return record
            record.update(ok=True, launchable=True)
            return record
        except (OSError, configparser.Error) as exc:
            record["error"] = "无法读取启动器：%s" % exc
            return record

    def _package_launchers(self, package):
        """Validate package-owned visible desktop launchers after installation."""
        returncode, output, _error = self._call(("dpkg-query", "-L", package), timeout=20)
        if returncode != 0:
            return []
        records, opt_sources, native = [], [], {}
        for value in output.splitlines():
            path = pathlib.Path(value.strip())
            if path.suffix != ".desktop":
                continue
            try:
                parts = path.relative_to(self.opt_apps_root).parts
            except ValueError:
                record = self._launcher_record(path)
                if not record.get("ignored"):
                    records.append(record)
                    if (path.parent == SYSTEM_APPLICATIONS and record.get("ok")
                            and record.get("launchable")):
                        native[path.name] = path
                continue
            # The UOS layout also contains entries/autostart/*.desktop.
            # Those settings must never be parsed, copied into the app menu,
            # executed, enabled or otherwise changed during launcher discovery.
            if (len(parts) == 4 and parts[1:3] == ("entries", "autostart")
                    and all(part not in {"", ".", ".."} for part in parts)):
                continue
            if not self._safe_opt_apps_source(path):
                records.append({"path": str(path), "name": path.stem, "ok": False,
                                "error": "/opt/apps 启动入口路径或权限不安全。"})
            else:
                opt_sources.append(path)
        # Some vendors install the exact same visible launcher in both trees.
        # Only suppress a proxy when the current dpkg file list, native
        # discovery and byte-for-byte check all agree, in either listing order.
        opt_sources = [source for source in opt_sources
                       if not self._same_native_entry(source, native.get(source.name))]
        if opt_sources or self.proxy_manifest.exists():
            proxy_records, proxy_error = self.sync_opt_app_proxies(package, opt_sources)
            records.extend(proxy_records)
            if proxy_error and not proxy_records:
                target = opt_sources[0] if opt_sources else self.proxy_manifest
                records.append({"path": str(target), "name": target.stem,
                                "ok": False, "error": proxy_error})
        return records

    @staticmethod
    def _same_native_entry(source, native):
        if native is None or native.name != source.name or native.parent != SYSTEM_APPLICATIONS:
            return False
        try:
            if native.resolve(strict=True) != native:
                return False
            for path in (native, native.parent, native.parent.parent, native.parent.parent.parent):
                info = path.lstat()
                if ((path == native and not stat.S_ISREG(info.st_mode))
                        or (path != native and not stat.S_ISDIR(info.st_mode))
                        or (os.name != "nt" and (info.st_uid != 0 or info.st_mode & 0o022))):
                    return False
            size = native.stat().st_size
            return (0 < size <= 256 * 1024 and size == source.stat().st_size
                    and native.read_bytes() == source.read_bytes())
        except (OSError, RuntimeError, ValueError):
            return False

    def _safe_opt_apps_source(self, path):
        try:
            source = pathlib.Path(path)
            relative = source.relative_to(self.opt_apps_root)
        except (OSError, TypeError, ValueError):
            return False
        parts = relative.parts
        if (len(parts) != 4 or parts[1:3] != ("entries", "applications")
                or source.suffix != ".desktop" or any(part in {"", ".", ".."} for part in parts)):
            return False
        try:
            metadata = source.lstat()
            chain = [source.parent]
            while chain[-1] != self.opt_apps_root.parent:
                parent = chain[-1].parent
                if parent == chain[-1]:
                    return False
                chain.append(parent)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                return False
            if os.name != "nt" and (metadata.st_uid != 0 or metadata.st_mode & 0o022):
                return False
            return all(
                stat.S_ISDIR(item.lstat().st_mode)
                and (os.name == "nt" or (item.lstat().st_uid == 0 and not item.lstat().st_mode & 0o022))
                for item in chain
            )
        except OSError:
            return False

    @staticmethod
    def _sha256_bytes(value):
        return hashlib.sha256(value).hexdigest()

    def proxy_receipt_path(self):
        return self.proxy_manifest.with_name(self.proxy_manifest.name + ".receipt.json")

    def proxy_lock_path(self):
        return self.proxy_manifest.with_name(self.proxy_manifest.name + ".lock")

    @contextlib.contextmanager
    def _proxy_manifest_lock(self):
        """Serialize manifest read-modify-write transactions across installers."""
        lock_path = self.proxy_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as stream:
            if fcntl is not None:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                return

            import msvcrt  # pylint: disable=import-outside-toplevel
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
                os.fsync(stream.fileno())
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)

    def _managed_proxy_path(self, value):
        """Return a stale proxy path only when it is owned by our proxy namespace."""
        try:
            candidate = pathlib.Path(value)
            if not candidate.is_absolute() or not OPT_PROXY_NAME_PATTERN.fullmatch(candidate.name):
                return None
            proxy_root = self.proxy_dir.resolve(strict=False)
            if candidate.parent.resolve(strict=False) != proxy_root:
                return None
            if candidate.is_symlink():
                return None
            return candidate
        except (OSError, RuntimeError, TypeError, ValueError):
            return None

    def _atomic_bytes(self, path, content, mode=0o644):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".%s." % path.name, dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temporary, mode)
            os.replace(temporary, path)
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass

    def sync_opt_app_proxies(self, package, source_paths):
        """Publish /opt/apps desktop proxies and their verified completion receipt."""
        package = package.strip() if isinstance(package, str) else ""
        if not PACKAGE_PATTERN.fullmatch(package):
            return [], "软件包名称格式无效。"
        sources = sorted({pathlib.Path(path) for path in source_paths}, key=str)
        if any(not self._safe_opt_apps_source(path) for path in sources):
            return [], "/opt/apps 启动入口路径或权限不安全。"
        prepared = []
        for source in sources:
            record = self._launcher_record(source)
            if record.get("ignored"):
                continue
            if not record.get("ok"):
                return [record], record.get("error") or "启动入口校验失败。"
            content = source.read_bytes()
            proxy_name = "ming-opt-%s.desktop" % self._sha256_bytes(str(source).encode("utf-8"))
            proxy = self.proxy_dir / proxy_name
            prepared.append((source, proxy, content, record))
        try:
            with self._proxy_manifest_lock():
                self.proxy_dir.mkdir(parents=True, exist_ok=True)
                existing_entries = []
                stale_entries = []
                if self.proxy_manifest.exists():
                    try:
                        existing = json.loads(self.proxy_manifest.read_text(encoding="utf-8"))
                        if (existing.get("schema_version") != 1
                                or existing.get("generation") != OPT_PROXY_GENERATION
                                or not isinstance(existing.get("entries"), list)):
                            raise ValueError("existing proxy manifest schema is invalid")
                        for entry in existing["entries"]:
                            if not isinstance(entry, dict) or not all(
                                    isinstance(entry.get(key), str) for key in (
                                        "proxy_path", "source_path", "package",
                                        "source_sha256", "proxy_sha256")):
                                raise ValueError("existing proxy manifest entry is invalid")
                            if entry["package"] == package:
                                stale_entries.append(entry)
                            else:
                                existing_entries.append(entry)
                    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
                        return [], "无法读取已有启动入口代理清单：%s" % exc
                entries = list(existing_entries)
                for source, proxy, content, _record in prepared:
                    entries.append({
                        "proxy_path": str(proxy), "source_path": str(source), "package": package,
                        "source_sha256": self._sha256_bytes(content),
                        "proxy_sha256": self._sha256_bytes(content),
                    })
                manifest_core = {"schema_version": 1, "generation": OPT_PROXY_GENERATION,
                                 "entries": entries}
                manifest_core_bytes = (json.dumps(
                    manifest_core, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":")) + "\n").encode("utf-8")
                manifest = dict(manifest_core, sha256=self._sha256_bytes(manifest_core_bytes))
                manifest_bytes = (json.dumps(
                    manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
                receipt = {"schema_version": 1, "generation": OPT_PROXY_GENERATION,
                           "manifest_sha256": self._sha256_bytes(manifest_bytes)}
                receipt_bytes = (json.dumps(
                    receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")

                retained_proxy_paths = {entry["proxy_path"] for entry in entries}
                stale_paths = []
                for entry in stale_entries:
                    if entry["proxy_path"] in retained_proxy_paths:
                        continue
                    stale = self._managed_proxy_path(entry["proxy_path"])
                    if stale is not None:
                        stale_paths.append(stale)
                targets = [proxy for _source, proxy, _content, _record in prepared]
                targets.extend(stale_paths)
                targets.extend([self.proxy_manifest, self.proxy_receipt_path()])
                snapshot = {}
                try:
                    for target in targets:
                        snapshot[target] = target.read_bytes() if target.exists() else None
                    for _source, proxy, content, _record in prepared:
                        self._atomic_bytes(proxy, content)
                    for stale in stale_paths:
                        _unlink_if_exists(stale)
                    self._atomic_bytes(self.proxy_manifest, manifest_bytes)
                    self._atomic_bytes(self.proxy_receipt_path(), receipt_bytes)
                except (OSError, ValueError) as exc:
                    for target, content in snapshot.items():
                        try:
                            if content is None:
                                _unlink_if_exists(target)
                            else:
                                self._atomic_bytes(target, content)
                        except OSError:
                            pass
                    return [], "启动入口代理发布失败：%s" % exc
        except OSError as exc:
            return [], "启动入口代理锁定失败：%s" % exc
        records = []
        for source, proxy, _content, record in prepared:
            updated = dict(record, path=str(proxy), proxy_path=str(proxy), source_path=str(source),
                           activation="desktop_proxy", ok=True)
            records.append(updated)
        return records, ""

    @staticmethod
    def _review_module():
        base = pathlib.Path(__file__).resolve().parent
        if base.name != "assets":
            base = pathlib.Path("/usr/local/lib/ming-os")
        path = base / "ming_install_review.py"
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("缺少依赖检查组件。")
        spec = importlib.util.spec_from_file_location("ming_local_install_review", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _guarded_office_install(self, inspected, policy, plan):
        # Only the authorized, root-owned copy can be mounted read-only in
        # the isolated worker. No fallback to an unsupervised APT process.
        root = pathlib.Path(__file__).resolve().parent
        path = (root if root.name == "assets" else pathlib.Path("/usr/local/lib/ming-os")) / "ming_wps_maintenance.py"
        if not path.is_file() or path.resolve() != path:
            raise policy.Refused("缺少安装保护组件，已停止安装 WPS。", "runtime_missing")
        spec = importlib.util.spec_from_file_location("ming_wps_maintenance", path)
        office = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(office)
        try:
            with office.staged_install(inspected["file"], self.environ.get("PKEXEC_UID"), plan,
                                       validate_stage=policy.is_system_stage) as command:
                code, output, _ = self._call(command, timeout=None)
        except office.SpaceRefused as exc:
            raise policy.Refused(str(exc), "insufficient_space") from None
        except (OSError, ValueError, office.Refused):
            raise policy.Refused("仅能通过商店确认已核对的官方 WPS 安装包。请检查文件与暂存空间。",
                                 "integrity_failed") from None
        if not code and output.strip() == "wps-install-verified":
            self._log("wps guarded install verified")
            return 0, "", ""
        phase = output.strip()
        known = {"wps-install-unverified-"+stage:stage for stage in
                 ("namespace", "input", "prior-state", "install", "directory", "audit")}
        self._log("wps guarded install stopped phase=" + known.get(phase, "unknown"))
        if phase == "wps-install-unverified-prior-state":
            raise policy.Refused("发现已有 WPS 目录或旧版配置，为保护资料已停止安装。", "maintenance_hold")
        if phase in ("wps-install-unverified-input", "wps-install-unverified-namespace"):
            raise policy.Refused("安装包或个人目录的保护检查未通过，未安装 WPS。", "maintenance_hold")
        if phase in ("wps-install-unverified-directory", "wps-install-unverified-audit"):
            raise policy.Refused("WPS 已写入磁盘，但尚未确认目录保护与最终状态。请在铭卫检查，暂勿重复安装。",
                                 "configuration_pending")
        return 1, "", "protected WPS operation incomplete"

    def install(self, package_file):
        # Production always enters here through the real command runner. A
        # supplied executor implements the lower-level package test interface.
        if self.runner is not _run or self.uid_getter() != 0:
            return self._install_file(package_file)
        try:
            policy = self._review_module()
        except (OSError, ImportError, RuntimeError):
            return self._result(False, action="install", state="dependency_failed",
                                error="依赖检查组件不可用，请检查系统更新。")
        caller = self.environ.get("PKEXEC_UID")
        try:
            with policy.authorized_copy(package_file, caller) as (safe, consent):
                result = self._install_file(safe, policy, consent)
                result["file"] = str(package_file)
                return result
        except policy.Refused as exc:
            return self._result(False, action="install", state=exc.code, error=str(exc))
        except (OSError, ValueError, KeyError, RuntimeError):
            return self._result(False, action="install", state="file_changed",
                                error="暂存文件或依赖信息不可用，请重新检查。")

    def _install_file(self, package_file, policy=None, consent=None):
        inspected = self.inspect(package_file)
        if not inspected["ok"]:
            inspected.update(action="install", state="validation_failed")
            return inspected
        if self.uid_getter() != 0:
            return self._result(
                False,
                action="install",
                state="permission_denied",
                file=inspected["file"],
                package=inspected["package"],
                version=inspected["version"],
                architecture=inspected["architecture"],
                error="安装 DEB 软件包需要管理员权限。",
            )
        if not self._pkexec_caller_administrator_ready():
            return self._result(
                False,
                action="install",
                state="administrator_not_ready",
                error_code="E_ADMINISTRATOR_NOT_READY",
                file=inspected["file"],
                package=inspected["package"],
                version=inspected["version"],
                architecture=inspected["architecture"],
                error="请先完成首次开机账户设置，再安装需要管理员权限的软件。",
            )

        command = self._apt_install_command(inspected["file"])
        dependency_repair_attempted = False
        if policy is not None:
            def resolve(expected=None):
                return policy.review(inspected["file"], inspected["package"], inspected["version"],
                                     local=True, expected=expected)

            # Resolve again on the administrator-owned copy, then prefetch
            # non-local dependencies. No system-wide repair or implicit retry.
            approved = resolve(consent)
            if approved["needs_network"]:
                code, _, error = self._call(policy.secure_target(command), timeout=780)
                if code:
                    raise policy.Refused("依赖包下载未完成，尚未开始安装。请检查网络及软件源后重试。",
                                         "network_failed")
            current = resolve()
            policy.checked_after_download(approved, current)
            policy.ensure_client_closed(inspected["package"])
            command = policy.secure_target(command, cached=True)
        # Like Store, never kill dpkg on a GUI or authorization timeout.
        if policy is not None and inspected["package"] == "wps-office":
            returncode, _output, error = self._guarded_office_install(inspected, policy, current)
        else:
            returncode, _output, error = self._call(command, timeout=None if policy else 180)
        if returncode != 0:
            self._log("APT install failed for %s (status %s)" % (inspected["package"], returncode))
            state, error_code, message = self._install_failure(error)
            if policy is not None:
                pending = self._pending_configuration(inspected, _output, error)
                if pending:
                    state, error_code = "configuration_pending", "E_PACKAGE_PENDING"
                    message = ("%s 已写入磁盘，安装尚未完成。请打开“铭卫 · 电脑管家”查看软件包检查结果，"
                               "暂时不要重复安装。" % inspected["package"])
            return self._result(
                False,
                action="install",
                state=state,
                error_code=error_code,
                dependency_repair_attempted=dependency_repair_attempted,
                **{key: inspected[key] for key in ("file", "package", "version", "architecture")},
                error=message,
            )
        if not self._installed(inspected["package"], inspected):
            self._log("package verification failed for %s" % inspected["package"])
            return self._result(
                False,
                action="install",
                state="verification_failed",
                error_code="E_INSTALL_NOT_VERIFIED",
                dependency_repair_attempted=dependency_repair_attempted,
                **{key: inspected[key] for key in ("file", "package", "version", "architecture")},
                error="安装后未能确认软件包的安装状态、版本和架构，请检查后重试。",
            )
        launchers = self._package_launchers(inspected["package"])
        refresh = self._refresh_caches()
        launcher_warnings = [record for record in launchers if not record.get("ok")]
        launch_ready = not launcher_warnings
        if not launch_ready:
            self._log("launcher verification failed for %s" % inspected["package"])
            return self._result(
                False,
                action="install",
                state="installed_without_launcher",
                error_code="E_LAUNCH_NOT_READY",
                installed=True,
                launch_ready=False,
                dependency_repair_attempted=dependency_repair_attempted,
                refresh=refresh,
                launchers=launchers,
                launcher_warnings=launcher_warnings,
                error="软件包已安装，但没有可验证的图形启动器。",
                **{key: inspected[key] for key in ("file", "package", "version", "architecture")},
            )
        refresh_failures = [name for name, ready in refresh.items() if not ready]
        if refresh_failures:
            self._log("desktop refresh failed for %s: %s" % (
                inspected["package"], ", ".join(refresh_failures)))
            return self._result(
                False,
                action="install",
                state="installed_with_refresh_warning",
                error_code="E_DESKTOP_REFRESH_FAILED",
                installed=True,
                launch_ready=True,
                dependency_repair_attempted=dependency_repair_attempted,
                refresh=refresh,
                launchers=launchers,
                launcher_warnings=[],
                error="软件包已安装，但桌面刷新失败（%s）。请在应用库点击刷新/重试。" %
                      ", ".join(refresh_failures),
                **{key: inspected[key] for key in ("file", "package", "version", "architecture")},
            )
        self._log("installed %s" % inspected["package"])
        return self._result(
            True,
            action="install",
            state="installed",
            installed=True,
            launch_ready=True,
            dependency_repair_attempted=dependency_repair_attempted,
            refresh=refresh,
            launchers=launchers,
            launcher_warnings=launcher_warnings,
            **{key: inspected[key] for key in ("file", "package", "version", "architecture")},
        )

    def repair(self, package):
        package = package.strip() if isinstance(package, str) else ""
        if not PACKAGE_PATTERN.fullmatch(package):
            return self._result(
                False,
                action="repair",
                state="validation_failed",
                error="软件包名称格式无效。",
            )
        if self.uid_getter() != 0:
            return self._result(
                False,
                action="repair",
                state="permission_denied",
                package=package,
                error="修复软件包需要管理员权限。",
            )
        if not self._pkexec_caller_administrator_ready():
            return self._result(
                False,
                action="repair",
                state="administrator_not_ready",
                error_code="E_ADMINISTRATOR_NOT_READY",
                package=package,
                error="请先完成首次开机账户设置，再修复需要管理员权限的软件。",
            )
        if package == "wps-office":
            return self._result(False, action="repair", state="maintenance_hold", package=package,
                                error="此版本的维护脚本涉及个人资料，暂不支持直接重装。")
        if self.runner is _run:
            audit, rows, _ = self._call(("dpkg", "--audit"), timeout=15)
            if audit or rows.strip():
                return self._result(False, action="repair", state="configuration_pending", package=package,
                                    error="存在未处理的软件包，请先在铭卫中检查。")
        command = self._apt_reinstall_command(package)
        returncode, _output, error = self._call(command, timeout=None)
        dependency_repair_attempted = False
        if returncode != 0:
            self._log("repair failed for %s (status %s)" % (package, returncode))
            return self._result(
                False,
                action="repair",
                state="repair_failed",
                package=package,
                dependency_repair_attempted=dependency_repair_attempted,
                error="修复未完成，请检查软件包状态和软件源。",
            )
        if not self._installed(package):
            self._log("repair verification failed for %s" % package)
            return self._result(
                False,
                action="repair",
                state="verification_failed",
                package=package,
                dependency_repair_attempted=dependency_repair_attempted,
                error="软件包修复后未处于已安装状态。",
            )
        launchers = self._package_launchers(package)
        refresh = self._refresh_caches()
        launcher_warnings = [record for record in launchers if not record.get("ok")]
        self._log("repaired %s" % package)
        return self._result(
            True,
            action="repair",
            state="repaired_with_launch_warning" if launcher_warnings else "repaired",
            package=package,
            dependency_repair_attempted=dependency_repair_attempted,
            refresh=refresh,
            launchers=launchers,
            launcher_warnings=launcher_warnings,
        )


def build_parser():
    parser = argparse.ArgumentParser(prog="ming-package-installer")
    actions = add_required_subparsers(parser, "action")
    inspect = actions.add_parser("inspect")
    inspect.add_argument("file")
    inspect.add_argument("--json", action="store_true")
    install = actions.add_parser("install")
    install.add_argument("file")
    repair = actions.add_parser("repair")
    repair.add_argument("package")
    return parser


def result_exit_code(result):
    if result.get("ok"):
        return 0
    if result.get("state") == "permission_denied":
        return 3
    if result.get("state") == "validation_failed":
        return 2
    return 4


def main(argv=None, installer=None, stdout=None):
    args = build_parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    installer = installer or PackageInstaller()
    stdout = stdout or sys.stdout
    if args.action == "inspect":
        result = installer.inspect(args.file)
    elif args.action == "install":
        result = installer.install(args.file)
    else:
        result = installer.repair(args.package)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=stdout)
    return result_exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
