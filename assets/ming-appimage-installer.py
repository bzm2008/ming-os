#!/usr/bin/python3 -I
"""Inspect and manage type-2 AppImages without executing their runtime on install."""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import pathlib
import platform
import re
import stat
import struct
import sys
import tempfile


MAX_APPIMAGE_BYTES = 8 * 1024 * 1024 * 1024
APPIMAGE_HEADER_SIZE = 64
APPIMAGE_MAGIC_OFFSET = 8
APPIMAGE_MAGIC = b"AI\x02"
ELF_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
PROGRAM_HEADER = struct.Struct("<IIQQQQQQ")
SECTION_HEADER = struct.Struct("<IIQQQQIIQQ")
SQUASHFS_HEADER = struct.Struct("<5I6H8Q")
ARCHITECTURE = {62: "amd64", 183: "arm64", 258: "loong64"}
HOST_ARCHITECTURE = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "loongarch64": "loong64"}
DIGEST_RE = re.compile(r"[a-f0-9]{64}\Z")
ID_RE = re.compile(r"(?:[a-f0-9]{12}|[a-f0-9]{64})\Z")


class AppImageError(Exception):
    def __init__(self, message, state="validation_failed", **details):
        super().__init__(message)
        self.state = state
        self.details = details


# Exact official builds with a verified runtime mismatch. Do not block by
# filename, ID prefix, or a guessed minimum derived from a package version.
# Both bundled libglib/liblcms2 require GLIBC_2.43 (CI 52577879397).
SABER_RUNTIME = {
    "37f60e219e6d2218743f173fd264892dd830a9eebee8541b56320f93cae6ae13": "1.37.2",
    "e5a0848b34050984c7403326e96483e3bfe8024e2d39bb1bc4fce8fcfe09a08d": "1.38.0",
}


def check_runtime(digest):
    version = SABER_RUNTIME.get(digest) if isinstance(digest, str) else None
    if not version:
        return
    try:
        match = re.fullmatch(r"glibc ([0-9]{1,3})\.([0-9]{1,3})(?:\.[0-9]+)?",
                             os.confstr("CS_GNU_LIBC_VERSION") or "")
    except (AttributeError, OSError, ValueError):
        match = None
    if match and tuple(map(int, match.groups())) >= (2, 43):
        return
    current = ("本机为 GLIBC %s.%s" % match.groups()) if match else "无法确认本机运行库版本"
    raise AppImageError("Saber %s 需要 GLIBC 2.43，%s。请使用与当前系统兼容的发行包。" %
                        (version, current), "runtime_incompatible")


class AppImageInstaller:
    def __init__(self, home=None, uid_getter=None, architecture=None):
        self.home = pathlib.Path(home or pathlib.Path.home()).expanduser().resolve()
        self.uid_getter = uid_getter or os.geteuid
        self.architecture = architecture or HOST_ARCHITECTURE.get(platform.machine().lower(), "unknown")
        self.target_dir = self.home / ".local" / "opt" / "appimages"
        self.managed_dir = self.target_dir / "managed"
        self.desktop_dir = self.home / ".local" / "share" / "applications"

    @staticmethod
    def _result(ok, **values):
        result = {
            "ok": bool(ok), "action": "inspect", "kind": "appimage", "state": "", "error": "",
            "source": "", "identity": "", "sha256": "", "size": 0, "architecture": "",
            "app_id": "", "installed_file": "", "desktop_file": "", "name": "",
            "fuse_ready": False, "run_mode": "", "publisher_verified": False,
            "requirements": ["Linux", "native-architecture", "type-2 AppImage runtime", "FUSE or extract-and-run"],
        }
        result.update(values)
        return result

    def _require_user(self):
        if self.uid_getter() == 0:
            raise AppImageError("AppImage 只能由当前普通用户管理或运行。", "permission_denied")

    @staticmethod
    def _digest(handle, destination=None):
        checksum = hashlib.sha256()
        remaining = os.fstat(handle.fileno()).st_size
        if not 0 < remaining <= MAX_APPIMAGE_BYTES:
            raise AppImageError("AppImage 文件大小无效。")
        handle.seek(0)
        while remaining:
            chunk = handle.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise AppImageError("AppImage 在读取过程中发生变化。", "source_changed")
            checksum.update(chunk)
            remaining -= len(chunk)
            if destination is not None:
                destination.write(chunk)
        if handle.read(1):
            raise AppImageError("AppImage 在读取过程中发生变化。", "source_changed")
        return checksum.hexdigest()

    def _format(self, handle, size):
        header = handle.read(APPIMAGE_HEADER_SIZE)
        if (len(header) != APPIMAGE_HEADER_SIZE or header[:4] != b"\x7fELF"
                or header[4:7] != b"\x02\x01\x01"
                or header[APPIMAGE_MAGIC_OFFSET:APPIMAGE_MAGIC_OFFSET + len(APPIMAGE_MAGIC)] != APPIMAGE_MAGIC):
            raise AppImageError("该文件不是受支持的 64 位 Type-2 AppImage。")
        _, elf_type, machine, version, entry, phoff, shoff, _, ehsize, phentsize, phnum, shentsize, shnum, _ = ELF_HEADER.unpack(header)
        architecture = ARCHITECTURE.get(machine, "unknown")
        if architecture == "unknown" or architecture != self.architecture:
            raise AppImageError(f"AppImage 架构不匹配（文件：{architecture}，系统：{self.architecture}）。", "wrong_architecture",
                                architecture=architecture, size=size)
        section_table_end = shoff + shentsize * shnum
        if (elf_type not in (2, 3) or version != 1 or ehsize != ELF_HEADER.size
                or phentsize != PROGRAM_HEADER.size or not 0 < phnum < 1024
                or phoff < ehsize or phoff + phentsize * phnum > section_table_end
                or shentsize != SECTION_HEADER.size or not shnum or shoff < phoff + phentsize * phnum
                or section_table_end + SQUASHFS_HEADER.size > size):
            raise AppImageError("AppImage 的 ELF 运行时结构不完整。")
        # Type-2 runtimes locate the appended filesystem after the ELF section
        # table or the final section data, whichever ends later.
        handle.seek(section_table_end - shentsize)
        final_section = SECTION_HEADER.unpack(handle.read(shentsize))
        offset = max(section_table_end, final_section[4] + final_section[5])
        if offset + SQUASHFS_HEADER.size > size:
            raise AppImageError("AppImage 的 ELF 节范围无效。")
        has_entry = False
        handle.seek(phoff)
        for _ in range(phnum):
            kind, flags, file_offset, virt, _, file_size, mem_size, _ = PROGRAM_HEADER.unpack(handle.read(phentsize))
            if kind != 1:  # PT_LOAD
                continue
            if file_offset + file_size > offset or file_size > mem_size:
                raise AppImageError("AppImage 的 ELF 加载段超出运行时范围。")
            has_entry |= bool(flags & 1 and virt <= entry < virt + file_size)
        if not has_entry:
            raise AppImageError("AppImage 没有有效的可执行 ELF 入口。")
        handle.seek(offset)
        values = SQUASHFS_HEADER.unpack(handle.read(SQUASHFS_HEADER.size))
        magic, inodes, _, block_size, _, compression, block_log, _, ids, major, minor = values[:11]
        _, used, id_table, _, inode_table, directory_table, _, _ = values[11:]
        if (magic != 0x73717368 or major != 4 or minor != 0 or not inodes or not ids
                or compression not in range(1, 7) or not 12 <= block_log <= 20
                or block_size != 1 << block_log or not SQUASHFS_HEADER.size <= used <= size - offset
                or any(not SQUASHFS_HEADER.size <= table < used for table in (id_table, inode_table, directory_table))):
            raise AppImageError("没有完整的 Type-2 AppImage SquashFS 文件系统。")
        return architecture

    @contextlib.contextmanager
    def _source(self, path):
        path = pathlib.Path(path).expanduser().absolute()
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as exception:
            raise AppImageError("无法读取普通 AppImage 文件。") from exception
        try:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_APPIMAGE_BYTES:
                raise AppImageError("AppImage 文件类型或大小无效。")
        except (AppImageError, OSError):
            os.close(fd)
            raise
        with os.fdopen(fd, "rb") as handle:
            try:
                architecture = self._format(handle, before.st_size)
            except struct.error as exception:
                raise AppImageError("AppImage 结构不完整，或在读取过程中发生变化。") from exception
            yield path, handle, before.st_size, architecture
            after = os.fstat(handle.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise AppImageError("AppImage 在读取过程中发生变化，请重新预览。", "source_changed")

    @staticmethod
    def _name(path):
        return " ".join("".join(char for char in path.stem if char.isprintable()).split())[:100] or "AppImage"

    @staticmethod
    def fuse_ready():
        fuse = pathlib.Path("/dev/fuse")
        return fuse.exists() and os.access(fuse, os.R_OK | os.W_OK)

    @classmethod
    def run_mode(cls):
        return "direct" if cls.fuse_ready() else "extract-and-run"

    def _storage(self):
        base = pathlib.Path("/usr/local/lib/ming-os")
        # Old standalone tools have no placement backend. A partial installation
        # on a system with an active policy must never silently write new bytes
        # onto the system disk.
        if not (base / "ming_appimage_storage.py").is_file():
            if (self.home / ".config/ming-os/storage-policy-v1.json").exists():
                raise AppImageError("缺少应用存储组件，请修复后再试。", "storage_unavailable")
            return None
        if str(base) not in sys.path:
            sys.path.insert(0, str(base))
        from ming_appimage_storage import Managed
        return Managed(self, AppImageError)

    def _record_if_present(self, app_id):
        try:
            return self._read_metadata(app_id)
        except FileNotFoundError:
            return None

    def inspect(self, source, replace=None):
        try:
            self._require_user()
            with self._source(source) as (path, handle, size, architecture):
                digest = self._digest(handle)
            check_runtime(digest)
            backend = self._storage()
            placement = backend.preview(digest, size, replace) if backend else {}
            return self._result(True, state="inspected", source=str(path), name=self._name(path),
                                identity=digest, sha256=digest, size=size, architecture=architecture,
                                fuse_ready=self.fuse_ready(), run_mode=self.run_mode(), **placement)
        except (AppImageError, OSError, ValueError) as exception:
            return self._failure("inspect", exception, source=str(source))

    @staticmethod
    def _check_path(path, directory=False):
        details = path.lstat()
        wanted_type = stat.S_ISDIR if directory else stat.S_ISREG
        if (not wanted_type(details.st_mode) or details.st_uid != os.geteuid()
                or details.st_mode & 0o022 or (not directory and details.st_nlink != 1)):
            raise AppImageError(f"不安全的用户应用路径：{path.name}", "unsafe_path")
        return details

    def _directory(self, path, create=False):
        if create:
            self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._check_path(self.home, directory=True)
        current = self.home
        for part in path.relative_to(self.home).parts:
            current = current / part
            if create:
                current.mkdir(mode=0o700, exist_ok=True)
            self._check_path(current, directory=True)
        return path

    @contextlib.contextmanager
    def _lock(self):
        self._directory(self.managed_dir, create=True)
        lock = self.managed_dir / ".lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            self._check_path(lock)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _app_id(app_id):
        if not isinstance(app_id, str) or not ID_RE.fullmatch(app_id):
            raise AppImageError("无效的应用标识。")
        return app_id

    def _desktop(self, app_id):
        return self.desktop_dir / f"ming-appimage-{self._app_id(app_id)}.desktop"

    def _app_dir(self, app_id, create=False):
        return self._directory(self.managed_dir / self._app_id(app_id), create=create)

    @staticmethod
    def _atomic_write(path, data, mode):
        fd, name = tempfile.mkstemp(prefix=".ming-appimage-", dir=path.parent)
        temporary = pathlib.Path(name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fchmod(handle.fileno(), mode)
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _read_metadata(self, app_id):
        app_dir = self._app_dir(app_id)
        path = app_dir / "metadata.json"
        details = self._check_path(path)
        if details.st_size > 16384:
            raise AppImageError("应用记录太大。", "invalid_record")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                if not os.path.samestat(details, os.fstat(fd)):
                    raise AppImageError("应用记录已变化。", "invalid_record")
                metadata = json.loads(stream.read(16385))
            if (metadata["schema"] not in (1, 2) or metadata["app_id"] != app_id
                    or not DIGEST_RE.fullmatch(metadata["sha256"])
                    or not isinstance(metadata["size"], int) or not 0 < metadata["size"] <= MAX_APPIMAGE_BYTES
                    or metadata["architecture"] not in ARCHITECTURE.values()
                    or not isinstance(metadata["name"], str) or not 0 < len(metadata["name"]) <= 100
                    or not all(char.isprintable() for char in metadata["name"])):
                raise ValueError("invalid metadata")
            if metadata["schema"] == 2:
                if self._storage() is None:
                    raise AppImageError("需要新版系统读取副盘应用记录。", "storage_unavailable")
                from ming_appimage_storage import validate
                if not validate(metadata):
                    raise ValueError("invalid storage descriptor")
            elif "volume" in metadata:
                raise ValueError("invalid legacy record")
        except (KeyError, TypeError, ValueError) as exception:
            raise AppImageError("应用安装记录无效。", "invalid_record") from exception
        return metadata

    def _payload(self, metadata, verify=True):
        if metadata["schema"] == 2:
            return self._storage().location(metadata, verify)
        target = self._app_dir(metadata["app_id"]) / (metadata["sha256"] + ".AppImage")
        try:
            details = self._check_path(target)
        except FileNotFoundError as exception:
            raise AppImageError("已安装 AppImage 文件缺失，请移除后重新安装。", "integrity_failed") from exception
        if details.st_size != metadata["size"] or not details.st_mode & stat.S_IXUSR:
            raise AppImageError("已安装 AppImage 损坏或不可执行，请移除后重新安装。", "integrity_failed")
        if verify:
            with self._source(target) as (_, handle, _, _):
                if self._digest(handle) != metadata["sha256"]:
                    raise AppImageError("已安装 AppImage 的 SHA256 不一致，请重新安装。", "integrity_failed")
        return target

    @staticmethod
    def _desktop_contents(metadata):
        name = metadata["name"].replace("\\", "\\\\")
        return ("[Desktop Entry]\nType=Application\nName=" + name + "\n"
                "Comment=User-installed AppImage\n"
                "Exec=/usr/local/bin/ming-appimage-installer run " + metadata["app_id"] + "\n"
                "Icon=application-x-executable\nTerminal=false\nCategories=Utility;\n"
                "StartupNotify=true\nX-Ming-Managed=true\n").encode("utf-8")

    def _ensure_desktop(self, metadata, previous=None):
        self._directory(self.desktop_dir, create=True)
        desktop = self._desktop(metadata["app_id"])
        desired = self._desktop_contents(metadata)
        try:
            details = self._check_path(desktop)
        except FileNotFoundError:
            self._atomic_write(desktop, desired, 0o644)
            return desktop
        if details.st_size > 16384:
            raise AppImageError("桌面入口太大，未覆盖。", "unsafe_path")
        existing = desktop.read_bytes()
        if existing == desired:
            return desktop
        if previous is None or existing != previous:
            raise AppImageError("桌面入口已被修改，未覆盖。", "unsafe_path")
        self._atomic_write(desktop, desired, 0o644)
        return desktop

    def _copy_payload(self, handle, expected, metadata):
        app_dir = self._app_dir(metadata["app_id"], create=True)
        target = app_dir / (expected + ".AppImage")
        if target.exists() or target.is_symlink():
            self._payload(metadata)
            if self._digest(handle) != expected:
                raise AppImageError("文件已变化，请重新预览确认。", "source_changed")
            return target, False
        fd, name = tempfile.mkstemp(prefix=".ming-appimage-", dir=app_dir)
        temporary = pathlib.Path(name)
        try:
            with os.fdopen(fd, "w+b") as destination:
                copied = self._digest(handle, destination)
                destination.flush()
                if copied != expected or destination.tell() != metadata["size"] or self._digest(destination) != expected:
                    raise AppImageError("文件复制校验失败，请重新预览。", "integrity_failed")
                os.fchmod(destination.fileno(), 0o700)
                os.fsync(destination.fileno())
            os.replace(temporary, target)
            return target, True
        finally:
            temporary.unlink(missing_ok=True)

    def _failure(self, action, exception, **values):
        values.update(getattr(exception, "details", {}))
        return self._result(False, action=action, state=getattr(exception, "state", action + "_failed"),
                            error=str(exception), **values)

    def _success(self, action, state, metadata, target, **extra):
        if metadata["schema"] == 2:
            extra.update(storage_kind="internal", previous_sha256=(metadata["previous"] or {}).get("sha256", ""))
        return self._result(True, action=action, state=state, identity=metadata["sha256"],
                            sha256=metadata["sha256"], size=metadata["size"], architecture=metadata["architecture"],
                            app_id=metadata["app_id"], name=metadata["name"], installed_file=str(target),
                            desktop_file=str(self._desktop(metadata["app_id"])), fuse_ready=self.fuse_ready(),
                            run_mode=self.run_mode(), **extra)

    def _legacy(self, app_id):
        """Recognize the exact launcher/filename convention from the old installer."""
        if len(app_id) != 12:
            raise FileNotFoundError(app_id)
        self._directory(self.target_dir)
        self._directory(self.desktop_dir)
        desktop = self._desktop(app_id)
        if self._check_path(desktop).st_size > 16384:
            raise AppImageError("旧桌面入口无效。", "invalid_record")
        candidates = list(self.target_dir.glob(f"*-{app_id}.AppImage"))
        if len(candidates) != 1:
            raise AppImageError("找不到可确认的旧 AppImage 安装。", "invalid_record")
        target = candidates[0]
        self._check_path(target)
        name = target.name[:-(len(app_id) + len("-.AppImage"))]
        old_path = str(target).replace("\\", "\\\\").replace(" ", "\\ ")
        expected = ("[Desktop Entry]\nType=Application\nName=%s\n"
                    "Comment=User-installed AppImage\nExec=/usr/local/bin/ming-appimage-run %s\n"
                    "Icon=application-x-executable\nTerminal=false\nCategories=Utility;\nStartupNotify=true\n"
                    % (name, old_path)).encode("utf-8")
        if desktop.read_bytes() != expected:
            raise AppImageError("旧桌面入口已被修改，未覆盖。", "unsafe_path")
        with self._source(target) as (_, handle, size, architecture):
            digest = self._digest(handle)
        if not digest.startswith(app_id):
            raise AppImageError("旧 AppImage 校验失败。", "integrity_failed")
        metadata = {"schema": 1, "app_id": app_id, "sha256": digest, "size": size,
                    "architecture": architecture, "name": self._name(pathlib.Path(name + ".AppImage"))}
        return metadata, target, expected

    def _existing(self, app_id, verify=True):
        try:
            metadata = self._read_metadata(app_id)
        except FileNotFoundError:
            return self._legacy(app_id)
        return metadata, self._payload(metadata, verify=verify), None

    def install(self, source, expected_sha256=None, app_id=None, placement=None):
        """Commit only bytes whose digest the caller explicitly approved."""
        action = "upgrade" if app_id is not None else "install"
        created = False
        new_target = None
        app_dir = None
        committed = False
        legacy_launcher = None
        new_record = False
        record_written = False
        previous_record = None
        try:
            self._require_user()
            if not isinstance(expected_sha256, str) or not DIGEST_RE.fullmatch(expected_sha256):
                raise AppImageError("请先预览 AppImage 并确认 SHA256。", "confirmation_required")
            check_runtime(expected_sha256)
            with self._lock():
                backend = self._storage()
                if backend:
                    result = backend.install(source, expected_sha256, app_id, placement)
                    if result is not None:
                        return result
                elif placement:
                    raise AppImageError("安装盘已变化，请重新选择。", "storage_unavailable")
                if app_id is not None:
                    self._app_id(app_id)
                    old, old_target, legacy_launcher = self._existing(app_id)
                    if legacy_launcher is None and len(app_id) == 12:
                        # Resume a legacy upgrade interrupted after writing its new
                        # record but before replacing its old desktop entry.
                        try:
                            _, legacy_target, legacy_launcher = self._legacy(app_id)
                        except (AppImageError, OSError):
                            pass
                        else:
                            old_target = legacy_target
                else:
                    app_id = expected_sha256
                    try:
                        old, old_target, _ = self._existing(app_id)
                    except FileNotFoundError:
                        old, old_target = None, None
                        try:
                            legacy, legacy_target, legacy_entry = self._legacy(expected_sha256[:12])
                        except FileNotFoundError:
                            pass
                        else:
                            if legacy["sha256"] == expected_sha256:
                                app_id = legacy["app_id"]
                                old, old_target, legacy_launcher = legacy, legacy_target, legacy_entry
                    if old is not None and old["sha256"] != expected_sha256:
                        raise AppImageError("应用已升级，旧文件不能直接覆盖当前版本。", "conflict")
                try:
                    with self._source(source) as (path, handle, size, architecture):
                        metadata = {"schema": 1, "app_id": app_id, "sha256": expected_sha256, "size": size,
                                    "architecture": architecture, "name": old["name"] if old else self._name(path)}
                        app_dir = self._app_dir(app_id, create=True)
                        new_target, created = self._copy_payload(handle, expected_sha256, metadata)
                    # Verify installed bytes and metadata before exposing any launcher.
                    self._payload(metadata)
                    record = app_dir / "metadata.json"
                    if record.exists() or record.is_symlink():
                        self._check_path(record)
                        if legacy_launcher is not None:
                            previous_record = record.read_bytes()
                    else:
                        new_record = True
                    if old is None or legacy_launcher is not None:
                        # On a new app the launcher is written last. For a legacy app
                        # its old launcher continues to work until the new record exists.
                        self._atomic_write(record, json.dumps(metadata, ensure_ascii=False).encode("utf-8"), 0o600)
                        record_written = True
                        self._ensure_desktop(metadata, previous=legacy_launcher)
                    else:
                        self._ensure_desktop(metadata)
                        self._atomic_write(record, json.dumps(metadata, ensure_ascii=False).encode("utf-8"), 0o600)
                    committed = True
                finally:
                    if not committed and app_dir is not None:
                        if new_record:
                            (app_dir / "metadata.json").unlink(missing_ok=True)
                        elif record_written and previous_record is not None:
                            self._atomic_write(app_dir / "metadata.json", previous_record, 0o600)
                        if created and new_target is not None:
                            new_target.unlink(missing_ok=True)
                        try:
                            app_dir.rmdir()
                        except OSError:
                            pass
                warnings = []
                if old_target is not None and old_target != new_target:
                    try:
                        self._check_path(old_target)
                        old_target.unlink()
                    except (AppImageError, OSError):
                        warnings.append("旧 AppImage 副本未移除，可稍后检查。")
                state = "upgraded" if action == "upgrade" else "already_installed" if old else "installed"
                return self._success(action, state, metadata, new_target, source=str(path), warnings=warnings)
        except (AppImageError, OSError, ValueError) as exception:
            return self._failure(action, exception, source=str(source), app_id=app_id or "")

    def list_installed(self):
        try:
            self._require_user()
            if not self.target_dir.exists():
                return self._result(True, action="list", state="listed", apps=[])
            with self._lock():
                ids = {path.name for path in self.managed_dir.iterdir() if ID_RE.fullmatch(path.name)}
                if self.desktop_dir.exists():
                    self._directory(self.desktop_dir)
                    for desktop in self.desktop_dir.glob("ming-appimage-*.desktop"):
                        app_id = desktop.stem[len("ming-appimage-"):]
                        if ID_RE.fullmatch(app_id) and len(app_id) == 12:
                            ids.add(app_id)
                apps = []
                for app_id in sorted(ids):
                    try:
                        metadata, target, legacy = self._existing(app_id, verify=False)
                        desktop = self._desktop(app_id)
                        if not desktop.exists():
                            raise AppImageError("应用入口缺失，请重新安装以修复。", "launcher_missing")
                        desired = legacy or self._desktop_contents(metadata)
                        if self._check_path(desktop).st_size > 16384 or desktop.read_bytes() != desired:
                            raise AppImageError("应用入口已被修改。", "unsafe_path")
                        apps.append(self._success("list", "installed", metadata, target, legacy=legacy is not None,
                                                  integrity_checked=legacy is not None))
                    except (AppImageError, OSError, ValueError) as exception:
                        apps.append(self._failure("list", exception, app_id=app_id))
                return self._result(True, action="list", state="listed", apps=apps)
        except (AppImageError, OSError, ValueError) as exception:
            return self._failure("list", exception, apps=[])

    def remove(self, app_id):
        try:
            self._require_user()
            self._app_id(app_id)
            with self._lock():
                try:
                    metadata = self._read_metadata(app_id)
                except FileNotFoundError:
                    metadata, target, launcher = self._legacy(app_id)
                    candidates, record, app_dir = [target], None, None
                else:
                    if metadata["schema"] == 2:
                        return self._storage().remove(metadata)
                    app_dir = self._app_dir(app_id)
                    target = app_dir / (metadata["sha256"] + ".AppImage")
                    launcher = self._desktop_contents(metadata)
                    record = app_dir / "metadata.json"
                    candidates = [path for path in app_dir.iterdir() if DIGEST_RE.fullmatch(path.stem) and path.suffix == ".AppImage"]
                desktop = self._desktop(app_id)
                if self.desktop_dir.exists() or self.desktop_dir.is_symlink():
                    self._directory(self.desktop_dir)
                if desktop.exists() or desktop.is_symlink():
                    if self._check_path(desktop).st_size > 16384 or desktop.read_bytes() != launcher:
                        raise AppImageError("桌面入口已被修改，未移除。", "unsafe_path")
                for candidate in candidates:
                    self._check_path(candidate)
                desktop.unlink(missing_ok=True)
                for candidate in candidates:
                    candidate.unlink()
                if record is not None:
                    record.unlink()
                    # Preserve unrelated files, including user data, even in this directory.
                    try:
                        app_dir.rmdir()
                    except OSError:
                        pass
                return self._success("remove", "removed", metadata, target)
        except (AppImageError, OSError, ValueError) as exception:
            return self._failure("remove", exception, app_id=str(app_id))

    def rollback(self, app_id, expected):
        try:
            self._require_user()
            check_runtime(expected)
            with self._lock():
                record = self._read_metadata(self._app_id(app_id))
                if record["schema"] != 2:
                    raise AppImageError("此应用没有可回退的副盘版本。", "unsupported")
                return self._storage().rollback(record, expected)
        except (AppImageError, OSError, ValueError) as exception:
            return self._failure("rollback", exception, app_id=app_id)

    def _exec_image(self, executable, path, arguments):
        # The legacy runtime derives a repeatable extraction name under
        # TMPDIR and may call mkdir(..., 0755). Keep that name out of the
        # public temp tree and restrict the mode *before* any files appear.
        # Never relaunch an executable just because its first run failed.
        env = dict(os.environ)
        for key in ("TARGET_APPIMAGE", "APPIMAGE_EXTRACT_AND_RUN", "NO_CLEANUP",
                    "APPIMAGE", "APPDIR", "APPIMAGE_MOUNT_DIR"):
            env.pop(key, None)
        extract = not self.fuse_ready()
        argv = [str(path)]
        if extract:
            private = self._directory(self.target_dir / ".runtime", create=True)
            if stat.S_IMODE(private.lstat().st_mode) != 0o700 or len(os.fsencode(private)) > 2048:
                raise AppImageError("应用临时目录不是安全的个人目录，已停止启动。", "unsafe_path")
            env["TMPDIR"] = str(private)
            argv.append("--appimage-extract-and-run")
        argv.extend(arguments)
        # Single-process CLI. Successful exec replaces this process.
        previous = os.umask(0o077) if extract else None
        try:
            os.execve(executable, argv, env)
        finally:
            if previous is not None:
                os.umask(previous)

    def run(self, app_id, arguments=()):
        try:
            self._require_user()
            if platform.system() != "Linux":
                raise AppImageError("AppImage 仅能在 Linux 中运行。", "unsupported_platform")
            self._app_id(app_id)
            with self._lock():
                record = self._record_if_present(app_id)
                if record and record["schema"] == 2:
                    check_runtime(record["sha256"])
                    return self._storage().run(record, arguments)
                active, target, _ = self._existing(app_id)
                check_runtime(active["sha256"])
                self._exec_image(target, target, arguments)
        except (AppImageError, OSError, ValueError) as exception:
            return self._failure("run", exception, app_id=str(app_id))


def main(argv=None, installer=None, stdout=None):
    parser = argparse.ArgumentParser(prog="ming-appimage-installer")
    commands = parser.add_subparsers(dest="action", required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--for-app")
    inspect.add_argument("file")
    install = commands.add_parser("install")
    install.add_argument("--sha256", required=True)
    install.add_argument("--placement")
    install.add_argument("file")
    upgrade = commands.add_parser("upgrade")
    upgrade.add_argument("--sha256", required=True)
    upgrade.add_argument("--placement")
    upgrade.add_argument("app_id")
    upgrade.add_argument("file")
    rollback = commands.add_parser("rollback")
    rollback.add_argument("--sha256", required=True)
    rollback.add_argument("app_id")
    commands.add_parser("list")
    remove = commands.add_parser("remove")
    remove.add_argument("app_id")
    run = commands.add_parser("run")
    run.add_argument("app_id")
    run.add_argument("arguments", nargs=argparse.REMAINDER)
    values = sys.argv[1:] if argv is None else list(argv)
    # Old single-file invocations now inspect. The UI must present a preview and
    # call the explicit install action after the user has approved these bytes.
    if len(values) == 1 and not values[0].startswith("-") and values[0] not in {"inspect", "install", "upgrade", "rollback", "list", "remove", "run"}:
        values = ["inspect", "--", values[0]]
    args = parser.parse_args(values)
    installer = installer or AppImageInstaller()
    if args.action == "inspect":
        result = installer.inspect(args.file, args.for_app)
    elif args.action in ("install", "upgrade"):
        result = installer.install(args.file, args.sha256, getattr(args, "app_id", None), args.placement)
    elif args.action == "rollback":
        result = installer.rollback(args.app_id, args.sha256)
    elif args.action == "list":
        result = installer.list_installed()
    elif args.action == "remove":
        result = installer.remove(args.app_id)
    else:
        command_args = args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments
        result = installer.run(args.app_id, command_args)
        if not result["ok"] and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            import subprocess
            try:
                subprocess.Popen(["/usr/bin/notify-send", "应用未启动",
                                  "请检查安装盘连接、应用文件与执行权限。可在软件安装中查看详情。"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=stdout or sys.stdout)
    return 0 if result["ok"] else 3 if result["state"] == "permission_denied" else 2


if __name__ == "__main__":
    raise SystemExit(main())
