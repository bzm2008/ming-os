"""Opt-in AppImage payloads on private, executable internal filesystems.

The home record is the transaction pointer. Never follow a path taken from
metadata, never create a directory to resolve an installed executable, never
execute a pathname that was checked and then reopened. The mount number and
disk sequence are short-lived review identifiers and are not persisted.
"""
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import ming_storage_routes as routes

STORE = ".ming-appimages"
FIELDS = ("sha256", "size", "architecture", "inode")
HEX = re.compile("[a-f0-9]{64}")


def valid_version(value):
    return (isinstance(value, dict) and set(value) == set(FIELDS)
            and isinstance(value["sha256"], str) and HEX.fullmatch(value["sha256"])
            and type(value["inode"]) is int and value["inode"] > 0
            and type(value["size"]) is int and 0 < value["size"] <= 8 * 1024**3
            and value["architecture"] in ("amd64", "arm64", "loong64"))


def version(record):
    return {k: record[k] for k in FIELDS}


def validate(record):
    # No path, arbitrary file name, binary flag, or launch arguments in the
    # storage descriptor. An older slot will reject this new record schema.
    if set(record) != {"schema", "name", "app_id", "volume", "previous", "retired",
                       "removing", *FIELDS} or not HEX.fullmatch(record["app_id"]):
        return False
    volume = record["volume"]
    if (not isinstance(volume, dict) or set(volume) != {"uuid", "root", "binding", "folder"}
            or not routes.storage.UUID.fullmatch(volume["uuid"])
            or not HEX.fullmatch(volume["binding"])
            or any(type(volume[k]) is not int or volume[k] <= 0 for k in ("root", "folder"))
            or type(record["removing"]) is not bool):
        return False
    entries = [entry for entry in (version(record), record["previous"], record["retired"])
               if entry is not None]
    return (all(valid_version(v) for v in entries)
            and len({v["sha256"] for v in entries}) == len(entries))


def path_for(target, app_id):
    return target.root.path / STORE / app_id


def identity(target, state):
    return dict(uuid=target.uuid, root=target.root.inode, binding=state["bindings"][target.uuid])


def same_volume(target, state, record):
    return routes.authorized(state, target) and all(
        record["volume"][k] == v for k, v in identity(target, state).items())


def executable(fd):
    return routes.allows_programs(fd)


class Managed:
    def __init__(self, installer, error):
        self.app = installer
        self.home = installer.home
        self.error = error

    def _unsafe(self):
        raise self.error("授权盘、目录或文件身份已变化。请重新连接原盘并核对授权。", "storage_changed")

    def _existing(self, record, *, remove=False):
        state = routes.policy(self.home)
        if record["removing"] and not remove:
            raise self.error("上次卸载中断，请再次确认移除以继续。", "removal_pending")
        for target in routes.targets(self.home):
            if same_volume(target, state, record):
                return target
        self._unsafe()

    def _select(self, state, size):
        target = routes.choose(state, routes.targets(self.home), "applications", size)
        if target is None:
            raise self.error("授权盘离线、禁止执行或空间不足。请检查首选盘或关闭自动保存后重新预览。",
                             "storage_unavailable")
        return target

    def _plan(self, digest, size, replace):
        app_id = self.app._app_id(replace or digest)
        record = self.app._record_if_present(app_id)
        state = routes.policy(self.home)
        if record and record["schema"] == 2:
            target = self._existing(record)
            if not replace and record["sha256"] != digest:
                raise self.error("已安装较新版本，请在管理页确认替换。", "conflict")
            if not state["enabled"] and record["sha256"] != digest:
                raise self.error("此应用位于授权盘，请开启自动保存后更新。", "storage_unavailable")
            with routes._directory(target.root.path) as fd:
                if not executable(fd) or (target.budget < size and record["sha256"] != digest):
                    raise self.error("原安装盘禁止执行或空间不足。", "storage_unavailable")
        elif record or replace or not state["enabled"]:
            return None
        else:
            # Keep the existing in-place legacy repair and upgrade semantics.
            if os.path.lexists(self.app._desktop(digest[:12])):
                legacy, _, _ = self.app._legacy(digest[:12])
                if legacy["sha256"] != digest:
                    raise self.error("旧应用摘要存在冲突，请先核对。", "conflict")
                return None
            target = self._select(state, size)
        # No secret. Bind the reviewed operation to one particular mounting
        # and to the version the user is replacing.
        fields = [app_id, digest, size, target.key, identity(target, state),
                  record["sha256"] if record else "", bool(replace)]
        ticket = hashlib.sha256(json.dumps(fields, default=str).encode()).hexdigest()
        return target, record, ticket

    def preview(self, digest, size, replace):
        plan = self._plan(digest, size, replace)
        if not plan:
            return {}
        target, _, ticket = plan
        return {"placement": ticket, "install_directory": str(path_for(target, replace or digest)),
                "storage_kind": "internal", "available_budget": target.budget}

    def _check_mount(self, target, directory, record, *, remove=False):
        fresh = self._existing(record, remove=remove)
        if fresh.key != target.key:
            self._unsafe()
        with routes._directory(path_for(target, record["app_id"])) as fd:
            now = os.fstat(fd)
            if (not os.path.samestat(now, os.fstat(directory)) or now.st_mode & 0o077
                    or now.st_uid != os.getuid() or now.st_ino != record["volume"]["folder"]
                    or routes._mount_id(fd) != routes._mount_id(directory)):
                self._unsafe()
        if not remove and not executable(directory):
            raise self.error("安装盘不可执行，请核对挂载权限。", "storage_unavailable")

    @contextmanager
    def _folder(self, target, app_id, record=None, *, remove=False):
        with ExitStack() as stack:
            state = routes.policy(self.home)
            root = stack.enter_context(routes._directory(target.root.path))
            if (not routes._root_ok(target, root) or not routes.authorized(state, target)
                    or routes._identity(root) != state["bindings"].get(target.uuid)):
                self._unsafe()
            if not remove and not executable(root):
                raise self.error("安装盘不允许执行。", "storage_unavailable")
            parent = root
            for name in (STORE, app_id):
                parent = routes._child(parent, name, create=record is None, private=True)
                stack.callback(os.close, parent)
            if record:
                self._check_mount(target, parent, record, remove=remove)
            yield parent, dict(identity(target, state), folder=os.fstat(parent).st_ino)

    @contextmanager
    def _file(self, directory, entry, *, digest=True):
        name = entry["sha256"] + ".AppImage"
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=directory)
        with os.fdopen(fd, "rb") as reader:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o500 or info.st_size != entry["size"]
                    or info.st_ino != entry["inode"] or info.st_dev != os.fstat(directory).st_dev
                    or routes._mount_id(fd) != routes._mount_id(directory)):
                self._unsafe()
            if digest and (self.app._format(reader, info.st_size) != entry["architecture"]
                           or self.app._digest(reader) != entry["sha256"]):
                raise self.error("副盘应用校验失败，已拒绝使用。", "integrity_failed")
            self._unchanged(directory, entry, info)
            yield fd, info

    def _unchanged(self, directory, entry, info):
        current = os.stat(entry["sha256"] + ".AppImage", dir_fd=directory, follow_symlinks=False)
        if routes.storage._signature(info) != routes.storage._signature(current):
            self._unsafe()

    @staticmethod
    def _path(target, record):
        return path_for(target, record["app_id"]) / (record["sha256"] + ".AppImage")

    def location(self, record, verify):
        target = self._existing(record)
        with self._folder(target, record["app_id"], record) as (directory, _):
            with self._file(directory, record, digest=verify):
                return self._path(target, record)

    def run(self, record, arguments):
        target = self._existing(record)
        with self._folder(target, record["app_id"], record) as (directory, _):
            path = self._path(target, record)
            argv = [str(path)] + ([] if self.app.fuse_ready() else ["--appimage-extract-and-run"])
            with self._file(directory, record) as (fd, info):
                self._check_mount(target, directory, record)
                self._unchanged(directory, record, info)
                if os.execve not in os.supports_fd or not executable(fd):
                    raise self.error("当前系统无法通过已验证的文件描述符启动。", "unsupported_platform")
                os.execve(fd, argv + list(arguments), dict(os.environ))

    def _write(self, record):
        directory = self.app._app_dir(record["app_id"], create=True)
        with routes._directory(directory) as fd, routes._directory(self.home) as home:
            if routes._mount_id(fd) != routes._mount_id(home):
                self._unsafe()
            # Keep the pointer write rooted at this already verified directory.
            anchor = Path("/proc/self/fd") / str(fd) if os.path.isdir("/proc/self/fd") else directory
            self.app._atomic_write(anchor / "metadata.json",
                                   json.dumps(record, ensure_ascii=False).encode(), 0o600)
            os.fsync(fd)

    def _save_payload(self, target, directory, entry, handle):
        name = entry["sha256"] + ".AppImage"
        try:
            # A previous power loss may have published the file before
            # switching the pointer. Reuse only after checking both copies.
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            entry["inode"] = info.st_ino
            with self._file(directory, entry):
                if self.app._digest(handle) != entry["sha256"]:
                    raise self.error("原文件已变化。", "source_changed")
            return
        lease = routes.Lease(directory, path_for(target, entry["app_id"]), target, "applications")
        with routes.storage._temporary_copy(directory) as (out, temporary):
            handle.seek(0)
            remaining = entry["size"]
            while remaining:
                lease.space(remaining)
                block = handle.read(min(routes.MIB, remaining))
                if not block:
                    raise self.error("原文件已变化。", "source_changed")
                out.write(block)
                remaining -= len(block)
            out.flush()
            if handle.read(1) or self.app._digest(out) != entry["sha256"]:
                raise self.error("应用复制校验失败。", "integrity_failed")
            os.fchmod(out.fileno(), 0o500)
            os.fsync(out.fileno())
            entry["inode"] = os.fstat(out.fileno()).st_ino
            self._check_mount(target, directory, entry)
            lease.space()
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                    follow_symlinks=temporary.startswith("/"))
        os.fsync(directory)

    def _clean(self, directory, item):
        try:
            os.stat(item["sha256"] + ".AppImage", dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return
        with self._file(directory, item) as (_, info):
            self._unchanged(directory, item, info)
            os.unlink(item["sha256"] + ".AppImage", dir_fd=directory)
            os.fsync(directory)

    def install(self, source, digest, replace, ticket):
        with ExitStack() as source_files:
            path, reader, size, arch = source_files.enter_context(self.app._source(source))
            plan = self._plan(digest, size, replace)
            if not plan:
                if ticket:
                    self._unsafe()
                return None
            target, old, current = plan
            if not ticket or ticket != current:
                raise self.error("请重新核对程序摘要和安装盘。", "confirmation_required")
            app_id = replace or digest
            with routes._directory(path.parent) as source_parent:
                if not os.path.samestat(os.fstat(reader.fileno()), os.stat(
                        path.name, dir_fd=source_parent, follow_symlinks=False)):
                    self._unsafe()
            if target.root.path / STORE in path.parents:
                raise self.error("请选择下载的原件，不要从托管目录直接安装。", "unsafe_path")
            with self._folder(target, app_id, old) as (directory, volume):
                if old:
                    with self._file(directory, old):
                        pass
                    if old["retired"]:
                        self._clean(directory, old["retired"])
                entry = dict(schema=2, name=old["name"] if old else self.app._name(path),
                             app_id=app_id, sha256=digest, size=size, architecture=arch,
                             volume=volume, previous=None, retired=None, removing=False)
                if old:
                    if old["sha256"] == digest:
                        entry["previous"] = old["previous"]
                    else:
                        entry["previous"] = version(old)
                        if old["previous"] and old["previous"]["sha256"] != digest:
                            entry["retired"] = old["previous"]
                self._save_payload(target, directory, entry, reader)
                source_files.close()
                with self._file(directory, entry):
                    self._check_mount(target, directory, entry)
                # Keep the same launcher across updates. Never publish a new
                # pointer if another application owns its desktop filename.
                desktop = self.app._desktop(app_id)
                created = not os.path.lexists(desktop)
                self.app._ensure_desktop(entry)
                try:
                    with routes._directory(desktop.parent) as launchers:
                        os.fsync(launchers)
                    self._check_mount(target, directory, entry)
                    if not routes.policy(self.home)["enabled"] and (not old or old["sha256"] != digest):
                        self._unsafe()
                    self._write(entry)
                except Exception:
                    # Leave verified unreferenced bytes reusable on retry. A
                    # failed fsync after rename must never delete a live copy.
                    if (created and not old and self.app._record_if_present(app_id) is None
                            and self.app._check_path(desktop).st_size <= 16384
                            and desktop.read_bytes() == self.app._desktop_contents(entry)):
                        desktop.unlink()
                    raise
                warnings = []
                if entry["retired"]:
                    try:
                        self._clean(directory, entry["retired"])
                        entry["retired"] = None
                        self._write(entry)
                    except (OSError, self.error):
                        warnings.append("旧版本待清理，再次更新或卸载时将重试。")
                return self.app._success("upgrade" if replace else "install",
                    "upgraded" if replace else "already_installed" if old else "installed",
                    entry, self._path(target, entry), source=str(path), warnings=warnings)

    def rollback(self, record, digest):
        previous = record["previous"]
        if not previous or digest != previous["sha256"]:
            raise self.error("请确认上一版本及其摘要。", "confirmation_required")
        target = self._existing(record)
        with self._folder(target, record["app_id"], record) as (directory, _):
            with self._file(directory, previous):
                self._check_mount(target, directory, record)
                entry = dict(record, **previous, previous=version(record))
                self._write(entry)
            return self.app._success("rollback", "rolled_back", entry, self._path(target, entry))

    def remove(self, record):
        app_id = record["app_id"]
        target = self._existing(record, remove=True)
        desktop = self.app._desktop(app_id)
        if os.path.lexists(desktop):
            self.app._directory(desktop.parent)
            if self.app._check_path(desktop).st_size > 16384 or desktop.read_bytes() != self.app._desktop_contents(record):
                self._unsafe()
        with self._folder(target, app_id, record, remove=True) as (directory, _):
            entries = [v for v in (record["retired"], record["previous"], version(record)) if v]
            if not record["removing"]:
                for entry in entries:
                    if entry == record["retired"] and not os.path.lexists(
                            path_for(target, app_id) / (entry["sha256"] + ".AppImage")):
                        continue
                    with self._file(directory, entry):
                        pass
                self._write(dict(record, removing=True))
            for entry in entries:
                self._clean(directory, entry)
            if os.path.lexists(desktop):
                with routes._directory(desktop.parent) as launchers:
                    fd = os.open(desktop.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=launchers)
                    with os.fdopen(fd, "rb") as stream:
                        info = os.fstat(fd)
                        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                                or info.st_nlink != 1 or info.st_mode & 0o022
                                or stream.read(16385) != self.app._desktop_contents(record)
                                or not os.path.samestat(info, os.stat(
                                    desktop.name, dir_fd=launchers, follow_symlinks=False))):
                            self._unsafe()
                        os.unlink(desktop.name, dir_fd=launchers)
                        os.fsync(launchers)
            local = self.app._app_dir(app_id)
            with routes._directory(local) as app_fd:
                if self.app._read_metadata(app_id) != dict(record, removing=True):
                    self._unsafe()
                os.unlink("metadata.json", dir_fd=app_fd)
                os.fsync(app_fd)
            try:
                local.rmdir()
            except OSError:
                pass
        return self.app._success("remove", "removed", record, self._path(target, record))
