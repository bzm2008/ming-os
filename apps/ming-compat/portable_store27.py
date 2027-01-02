"""Reviewed GitHub AppImages for the personal store. No execution or elevation.

Call review(app_id) in a worker. Present the returned description, then pass
the unchanged plan to apply(..., confirmed=True, cancel=event, progress=fn).
An "unavailable" result is status-only and never authorizes installation.
For separate destructive confirmations use review(app_id, "remove"/"rollback").
Only download is cancellable. Commit uses the compatibility centre's lock,
storage policy, installer and desktop files. Refresh after any error.
"""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import http.client
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import sys
import time

from packages import APPIMAGE, MAX_SIZE, Problem


@dataclass(frozen=True)
class Release:
    version: str  # Numeric, in increasing order. Tag is the exact upstream tag.
    tag: str
    release_id: int
    asset_id: int
    filename: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Product:
    app_id: str
    name: str
    repo: str  # owner/repository
    previous: Release
    current: Release
    # The installer keeps the first digest as launcher ID through all updates.
    # Older IDs are for lineage only, never eligible as installed or target versions.
    origins: tuple = ()


# 52577879397: both exact AppImages bundle libglib and liblcms2 requiring
# GLIBC_2.43. Keep their identities for local management only. A higher libc
# version by itself does not qualify these releases for installation.
_HELD_SABER = Product(
    "saber", "Saber", "saber-notes/saber",
    Release("1.37.2", "v1.37.2", 444111356, 743288432, "Saber-1.37.2-x86_64.AppImage", 97352184,
            "37f60e219e6d2218743f173fd264892dd830a9eebee8541b56320f93cae6ae13"),
    Release("1.38.0", "v1.38.0", 453960996, 776787005, "Saber-1.38.0-x86_64.AppImage", 34413048,
            "e5a0848b34050984c7403326e96483e3bfe8024e2d39bb1bc4fce8fcfe09a08d"))
# First-party GitHub release assets only, no mirrors or publisher account.
# Static pair 52659584760 and ELF inventory 52660096191. Neither asserts
# launch or transfer success. Each download and installed payload is re-read.
_LOCALSEND = Product(
    "localsend", "LocalSend", "localsend/localsend",
    Release("1.19.0", "v1.19.0", 455784052, 783957278, "LocalSend-1.19.0-linux-x86-64.AppImage", 61752512,
            "e72ce88383a32beec9701583c22e298037f7683f9590cea7b3a281f58c2ec2b3"),
    Release("1.19.1", "v1.19.1", 478374958, 866013371, "LocalSend-1.19.1-linux-x86-64.AppImage", 61809856,
            "4759ffbe0e6bfe126ff27025b151a803333ed05afe97a9407b5457812a6800ff"))
APPLICATIONS = (_HELD_SABER, _LOCALSEND)
HEX = re.compile(r"[0-9a-f]{64}")
API = "api.github.com"
CDN = "release-assets.githubusercontent.com"
CDN_PATH = re.compile(r"/github-production-release-asset/[1-9][0-9]*/"
                      r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\?[A-Za-z0-9._~%+&=,;:/@!$'()*-]+")
CHANGED = "应用身份、版本、文件或存储位置已变化，请重新检查。"
ACTIONS = {"install": "安装", "update": "更新", "current": "已安装", "remove": "卸载", "rollback": "回退"}


def _require(ok, message=CHANGED):
    if not ok:
        raise Problem(message)


def _ids(item):
    return (item.previous.sha256, item.current.sha256, *item.origins)


def _entry(app_id):
    seen = set()
    found = None
    for item in APPLICATIONS:
        _require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,79}", item.app_id)
                 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", item.repo)
                 and 0 < len(item.name) <= 90 and len(item.name.encode()) <= 245 and item.name.isprintable()
                 and " ".join(item.name.split()) == item.name and not set("/\\").intersection(item.name)
                 and not item.name.startswith(("-", ".")))
        versions = []
        for pin in (item.previous, item.current):
            _require(re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,4}", pin.version)
                     and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}", pin.tag)
                     and re.fullmatch(r"[\w][\w.()+ -]{0,200}\.AppImage", pin.filename, re.I)
                     and all(type(i) is int and 0 < i < 2**63 for i in (pin.release_id, pin.asset_id, pin.size))
                     and pin.size <= MAX_SIZE)
            versions.append(tuple(map(int, pin.version.split("."))) + (0,) * (4 - pin.version.count(".")))
        _require(versions[0] < versions[1] and item.previous.tag != item.current.tag
                 and all(HEX.fullmatch(d) for d in _ids(item)))
        if (item.app_id == _HELD_SABER.app_id or item.repo.casefold() == _HELD_SABER.repo
                or item.name.casefold() == "saber" or set(_ids(item)).intersection(_ids(_HELD_SABER))):
            _require(item == _HELD_SABER, "Saber 发行包身份不在本次审核范围内。")
        if (item.app_id == _LOCALSEND.app_id or item.repo.casefold() == _LOCALSEND.repo
                or item.name.casefold() == "localsend" or set(_ids(item)).intersection(_ids(_LOCALSEND))):
            _require(item == _LOCALSEND, "LocalSend 发行包身份不在本次审核范围内。")
        for group, values in (("id", (item.app_id,)), ("name", (item.name.casefold(),)),
                              ("digest", _ids(item)), ("asset", (item.previous.asset_id, item.current.asset_id)),
                              ("release", (item.previous.release_id, item.current.release_id))):
            for value in values:
                _require((group, value) not in seen, "商店中的版本或应用标识冲突。")
                seen.add((group, value))
        if item.app_id == app_id:
            found = item
    _require(found, "该应用没有已审核的 AppImage 渠道。")
    return found


def compatibility_notice(item):
    """Explain the hold offline. The running libc version is display-only."""
    if item != _HELD_SABER:
        return ""
    try:
        version = re.fullmatch(r"glibc ([0-9]{1,3})[.]([0-9]{1,3})", os.confstr("CS_GNU_LIBC_VERSION") or "")
    except (AttributeError, OSError, ValueError):
        version = None
    reason = f"Saber {item.previous.version} 和 {item.current.version} 需要 GLIBC 2.43。"
    if not version:
        return reason + "未能确认本机 GLIBC 版本，暂不提供安装/更新。"
    reason += f"本机为 GLIBC {version[1]}.{version[2]}。"
    if tuple(map(int, version.groups())) < (2, 43):
        return reason + "此版本所需的系统运行库版本更高，暂不提供安装/更新。"
    return reason + "这两版在当前环境中尚未通过运行验证，暂不提供安装/更新。"


def _cancelled(cancel):
    _require(cancel is None or not cancel.is_set(), "已取消，未提交安装。")


@contextmanager
def _get(host, path, accept):
    # Direct HTTPS connections have no proxy, cookies, netrc, auth or redirect
    # handler. Do not log the short-lived CDN query, even on network errors.
    conn = http.client.HTTPSConnection(host, timeout=15)
    try:
        conn.request("GET", path, headers={"User-Agent": "Ming-Store/27", "Accept": accept})
        with conn.getresponse() as response:
            yield response
    finally:
        conn.close()


def _verify_release(pin, base):
    with _get(API, base + str(pin.release_id), "application/vnd.github+json") as response:
        _require(response.status == 200, "无法核对官方发布记录，请稍后重试。")
        data = response.read(2**20 + 1)
        _require(len(data) <= 2**20)
    try:
        release = json.loads(data)
        asset, = [a for a in release["assets"] if a["id"] == pin.asset_id]
        valid = (all(type(v) is int for v in (release["id"], asset["id"], asset["size"]))
                 and release["id"] == pin.release_id and release["tag_name"] == pin.tag
                 and release["draft"] is False and release["prerelease"] is False
                 and asset["url"] == f"https://{API}{base}assets/{pin.asset_id}"
                 and asset["state"] == "uploaded" and asset["name"] == pin.filename
                 and asset["size"] == pin.size and asset.get("digest") in (None, "sha256:" + pin.sha256))
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
        valid = False
    _require(valid, "官方发布版本或资产已变更，请等待重新核验。")


def _download(item, out, cancel, progress, space):
    pin = item.current
    base = f"/repos/{item.repo}/releases/"
    _cancelled(cancel)
    _verify_release(pin, base)
    _cancelled(cancel)
    with ExitStack() as stack:
        binary = "application/octet-stream"
        response = stack.enter_context(_get(API, base + "assets/" + str(pin.asset_id), binary))
        if response.status == 302:
            values = response.headers.get_all("Location", [])
            prefix = "https://" + CDN
            _require(len(values) == 1 and len(values[0]) <= 8192 and values[0].startswith(prefix)
                     and CDN_PATH.fullmatch(values[0][len(prefix):]), "下载重定向不符合官方发行路径。")
            _cancelled(cancel)
            response = stack.enter_context(_get(CDN, values[0][len(prefix):], binary))
        _require(response.status == 200 and response.headers.get_all("Content-Length") == [str(pin.size)]
                 and not any(k in response.headers for k in ("Content-Encoding", "Transfer-Encoding", "Content-Range")),
                 "官方安装包不可用或大小不符。")
        digest = hashlib.sha256()
        received = 0
        next_report = 0
        deadline = time.monotonic() + 900
        while received < pin.size:
            _cancelled(cancel)
            _require(time.monotonic() < deadline, "下载超时。")
            block = response.read1(min(256 * 1024, pin.size - received))
            _require(block, "下载中断，安装包不完整。")
            space(pin.size - received)
            out.write(block)
            digest.update(block)
            received += len(block)
            if progress and received < pin.size and time.monotonic() >= next_report:
                progress(received, pin.size)
                next_report = time.monotonic() + 0.2
        _require(received == pin.size and digest.hexdigest() == pin.sha256, "安装包 SHA256 核验失败。")
        out.flush()
        os.fsync(out.fileno())
        if progress:
            progress(received, pin.size)


def _runtime():
    """Load the same root-installed Python entry point as packages.APPIMAGE."""
    base = Path("/usr/local/lib/ming-os")
    _require(APPIMAGE == "/usr/local/bin/ming-appimage-installer")
    for name in ("ming_appimage_storage", "ming_storage_routes"):
        _require(name not in sys.modules or getattr(sys.modules[name], "__file__", "") == str(base / (name + ".py")))
    for path in (Path(APPIMAGE), base / "ming_appimage_storage.py", base / "ming_storage_routes.py",
                 base / "ming-storage27.py"):
        _require(path.resolve(strict=True) == path and path.is_file()
                 and all(p.stat().st_uid == 0 and not p.stat().st_mode & 0o022 for p in (path, *path.parents)),
                 "个人应用管理组件来源不安全。")
    loader = importlib.machinery.SourceFileLoader("ming_portable_installer", APPIMAGE)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    # The installed helper puts the common library on sys.path in _storage().
    _require(module.AppImageInstaller()._storage() is not None)
    import ming_appimage_storage as storage
    _require(all(Path(m.__file__) == base / name for m, name in (
        (storage, "ming_appimage_storage.py"), (storage.routes, "ming_storage_routes.py"),
        (storage.routes.storage, "ming-storage27.py"))))
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    _require(sys.platform == "linux" and os.getuid() == os.geteuid() != 0
             and home == Path.home() == home.resolve(strict=True), "请在本机普通账户中使用。")
    return module, storage, home


class _Guard:
    """No second lock. Compare and read back INSIDE the installer's own lock."""
    @contextmanager
    def _lock(self):
        with super()._lock():
            self.before()
            yield
            self.receipt = self.after()


@contextmanager
def _manager():
    try:
        module, storage, home = _runtime()
    except (ImportError, OSError, AttributeError) as exc:
        raise Problem("缺少可验证的个人应用管理组件。") from exc

    class Manager(_Guard, module.AppImageInstaller):
        pass

    app = Manager(home=home)
    _require(app.architecture == "amd64", "当前仅审核了 amd64 发行包。")
    try:
        app._require_user()
        yield app, storage
    except module.AppImageError as exc:
        raise Problem(str(exc)) from exc
    except Problem:
        raise
    except (OSError, http.client.HTTPException, ValueError):
        raise Problem("操作未完成，请检查网络、安装盘和兼容中心的实际安装状态。") from None


def _home_key(app, routes):
    app._check_path(app.home, directory=True)
    with routes._directory(app.home) as fd:
        info = os.fstat(fd)
        key = (info.st_dev, info.st_ino, routes._mount_id(fd))
    for directory in (app.managed_dir, app.desktop_dir):
        while directory != app.home and not os.path.lexists(directory):
            directory = directory.parent
        app._directory(directory)
        with routes._directory(directory) as fd:
            _require(os.fstat(fd).st_dev == info.st_dev and routes._mount_id(fd) == key[2])
    return key


def _mount(disk):
    return tuple(str(v) if isinstance(v, Path) else v for v in disk.key)


def _installed(app, item, *, verify=True):
    """Never infer identity from a name. Reject duplicates, aliases and unmanaged upgrades."""
    ids = _ids(item)
    for digest in ids:
        _require(not os.path.lexists(app._desktop(digest[:12])), "请先在兼容中心核对旧版 AppImage。")
    matches = []
    if os.path.lexists(app.managed_dir):
        for path in app.managed_dir.iterdir():
            if not HEX.fullmatch(path.name):
                continue
            record = app._record_if_present(path.name)
            if path.name in ids:
                if record:
                    matches.append(record)
                else:
                    _require(not os.path.lexists(app._desktop(path.name))
                             and not any(path.glob("*.AppImage")))
            elif record:
                _require(record["name"].casefold() != item.name.casefold() and record["sha256"] not in ids,
                         "已安装其他来源或不在当前版本链内的应用，请先在兼容中心核对。")
    if not matches:
        _require(not any(os.path.lexists(app._desktop(i)) for i in ids))
        return None
    _require(len(matches) == 1, "出现多份受管安装，请先在兼容中心核对。")
    record, = matches
    managed_id = record["app_id"]
    pin = next((p for p in (item.current, item.previous) if p.sha256 == record["sha256"]), None)
    previous = record.get("previous")
    home_fields = {"schema", "name", "app_id", "sha256", "size", "architecture"}
    # A prior local import may retain the exact publisher filename.
    # Match only the original, digest-bound version of this same product.
    permitted_names = {item.name}
    for edition in (item.previous,item.current):
        if edition.sha256 == managed_id:
            permitted_names.add(Path(edition.filename).stem)
    _require(pin and record["architecture"] == "amd64" and record["size"] == pin.size
             and record["name"] in permitted_names and not record.get("retired")
             and (record["schema"] == 2 or set(record) == home_fields)
             and (previous is None or previous["sha256"] in ids),
             "已安装版本或来源不在当前版本链内，请先在兼容中心核对。")
    desktop = app._desktop(managed_id)
    _require(app._check_path(desktop).st_size <= 16384 and desktop.read_bytes() == app._desktop_contents(record),
             "桌面入口已变化，未进行替换。")
    target = app._payload(record, verify=verify)
    info = app._check_path(target)
    mount = None
    if record["schema"] == 2:
        backend = app._storage()
        disk = backend._existing(record)
        mount = _mount(disk)
        if previous:
            # A stale pointer alone is not sufficient evidence of a rollback copy.
            with backend._folder(disk, managed_id, record) as (directory, _):
                with backend._file(directory, previous, digest=verify):
                    pass
    else:
        # The original home installer removes all digest-named payloads in
        # its own directory. Never authorize that if there is another file.
        _require(all(p == target or not HEX.fullmatch(p.stem) for p in target.parent.glob("*.AppImage")),
                 "安装目录内还有其他程序，请先在兼容中心核对。")
    return dict(managed_id=managed_id, version=pin.version, sha256=pin.sha256, size=pin.size,
                installed_file=str(target), desktop_file=str(desktop), mount=mount, volume=record.get("volume"),
                previous=record.get("previous"), stamp=(info.st_dev, info.st_ino, info.st_ctime_ns))


def _plan(app, storage, item, action, *, verify=True):
    routes = storage.routes
    home = _home_key(app, routes)
    old = _installed(app, item, verify=verify)
    normal = "install" if not old else "current" if old["sha256"] == item.current.sha256 else "update"
    if action == "auto":
        action = normal
    rollback = bool(item != _HELD_SABER and normal == "current" and old["previous"]
                    and old["previous"]["sha256"] == item.previous.sha256
                    and old["previous"]["size"] == item.previous.size
                    and old["previous"]["architecture"] == "amd64")
    _require(action == normal or (action == "remove" and old) or (action == "rollback" and rollback),
             "当前状态不支持这项操作。仅授权副盘保留的已审核上一版可以回退。")
    target = item.previous if action == "rollback" or (action == "remove" and normal == "update") else item.current
    managed_id = old["managed_id"] if old else target.sha256
    directory = Path(old["installed_file"]).parent if old else app.managed_dir / managed_id
    ticket = ""
    cache = None
    mount = old and old["mount"]
    download = action in ("install", "update")
    if download:
        plan = app._storage()._plan(target.sha256, target.size, managed_id if old else None)
        if plan:
            disk, _, ticket = plan
            directory = storage.path_for(disk, managed_id)
            mount = _mount(disk)
        if routes.policy(app.home)["enabled"]:
            disk = routes.route(app.home, "cache", target.size)
            _require(disk, routes.UNAVAILABLE)
            cache = _mount(disk)
    _require(str(directory).isprintable())
    description = (f"{ACTIONS[action]} {item.name} · amd64 · 个人 AppImage\n"
                   f"https://github.com/{item.repo}/releases/tag/{target.tag}\n"
                   + (f"当前 {old['version']} → " if old and action in ("update", "rollback") else "")
                   + f"{target.version} · {target.size:,} 字节\nSHA256 {target.sha256}\n位置 {directory}\n")
    if action == "remove":
        description += "移除该应用的程序文件、托管回退副本和入口，保留个人资料。"
    if action == "rollback":
        description += "仅切换程序版本，不还原个人资料。旧版可能无法读取新版保存的数据。"
    if download:
        description += ("下载暂存于授权副盘。" if cache else "下载暂存于个人主目录。")
        description += ("仅从官方发布下载并核对系统内置摘要，未验证厂商签名。不会自动运行。"
                        "启动后可访问本账户的文件和网络，不受额外沙盒隔离。")
        if not mount:
            description += " 个人主目录的安装不保留可回退副本。"
    return dict(app_id=item.app_id, action=action, description=description, installed=old, can_rollback=rollback,
                product=item, managed_id=managed_id, target=target, home=home, placement=ticket,
                install_directory=str(directory), mount=mount, cache=cache)


def source_for_install(receipt):
    """Resolve one installed image locally; a name or URL is never a binding.

    Run off the GTK thread. Only an exact managed identity and fully re-read
    payload may lead to a review. No source means manual file selection.
    """
    if (type(receipt) is not dict or receipt.get("ok") is not True
            or receipt.get("architecture") != "amd64" or receipt.get("legacy")
            or not isinstance(receipt.get("app_id"), str)
            or not isinstance(receipt.get("sha256"), str)):
        return None
    matches = [app for app in APPLICATIONS
               if receipt["app_id"] in _ids(app)
               and receipt["sha256"] in (app.previous.sha256, app.current.sha256)]
    if len(matches) != 1:
        return None
    item = _entry(matches[0].app_id)
    with _manager() as (app, storage):
        old = _installed(app, item)
    if not old or any(old[k] != receipt.get(field) for k,field in (
            ("managed_id", "app_id"), ("sha256", "sha256"), ("size","size"),
            ("installed_file","installed_file"), ("desktop_file","desktop_file"))):
        return None
    notice = compatibility_notice(item)
    return dict(app_id=item.app_id, repo=item.repo, current=old["version"], latest=item.current.version,
                update=not notice and old["sha256"] != item.current.sha256, hold=notice)


def installed_status(app_id, *, with_identity=False):
    """Read-only hint for management pages. Revalidate the payload on every action."""
    item = _entry(app_id)
    with _manager() as (app, storage):
        old = _installed(app, item, verify=False)
        if not old:
            return None
        status = dict(installed=True, version=old["version"],
                      update=item != _HELD_SABER and old["sha256"] != item.current.sha256)
        if with_identity:
            status.update(managed_id=old["managed_id"], sha256=old["sha256"])
        return status


def review(app_id, action="auto"):
    """Read-only, offline preview. No app execution, network or lock-file creation."""
    item = _entry(app_id)
    notice = compatibility_notice(item)
    if notice and action not in ("auto", "remove"):
        raise Problem(notice)
    with _manager() as (app, storage):
        if notice and action == "auto":
            _home_key(app, storage.routes)
            return dict(app_id=app_id, action="unavailable", description=notice,
                        installed=_installed(app, item), target=item.current, can_rollback=False)
        return _plan(app, storage, item, action)


def _space(fd, size):
    fs = os.fstatvfs(fd)
    _require(not fs.f_flag & os.ST_RDONLY and fs.f_bavail * (fs.f_frsize or fs.f_bsize) >= size + 256 * 1024**2,
             "个人目录剩余空间不足或不可写。")


@contextmanager
def _cache(app, routes, plan):
    """Private one-file cache. Hold the real directory through download, commit and cleanup."""
    size = plan["target"].size
    with ExitStack() as stack:
        home = stack.enter_context(routes._directory(app.home))
        local_bytes = 0 if plan["mount"] else size
        _space(home, local_bytes + (0 if plan["cache"] else size))
        if plan["cache"]:
            lease = stack.enter_context(routes.lease(app.home, "cache", size))
            _require(lease and _mount(lease.target) == plan["cache"])
            directory, parent = lease.path, lease.directory
            reserve = size if plan["cache"] == plan["mount"] else 0
            lease.verify(app.home, size + reserve)

            def space(remaining):
                lease.space(remaining + reserve)
        else:
            directory = app._directory(app.home / ".cache", create=True)
            parent = stack.enter_context(routes._directory(directory))
            _require(routes._mount_id(home) == routes._mount_id(parent)
                     and os.fstat(home).st_dev == os.fstat(parent).st_dev)

            def space(remaining):
                _space(parent, remaining + local_bytes)

        folder = "ming-portable-" + secrets.token_hex(16)
        os.mkdir(folder, 0o700, dir_fd=parent)
        fd = routes._child(parent, folder, private=True)
        stack.callback(os.close, fd)
        name = plan["product"].name + ".AppImage"
        file = directory / folder / name
        try:
            out = os.open(name, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(out, "wb") as stream:
                info = os.fstat(out)

                def check():
                    if plan["cache"]:
                        lease.verify(app.home, reserve)
                    _space(home, local_bytes)
                    with routes._directory(file.parent) as now:
                        current = os.stat(name, dir_fd=now, follow_symlinks=False)
                        _require(os.path.samestat(os.fstat(fd), os.fstat(now))
                                 and routes._mount_id(fd) == routes._mount_id(now)
                                 and os.path.samestat(info, current) and current.st_nlink == 1
                                 and stat.S_IMODE(current.st_mode) == 0o600 and current.st_size == size)
                try:
                    yield file, stream, space, check
                finally:
                    if os.path.samestat(info, os.stat(name, dir_fd=fd, follow_symlinks=False)):
                        os.unlink(name, dir_fd=fd)
        finally:
            if os.path.samestat(os.fstat(fd), os.stat(folder, dir_fd=parent, follow_symlinks=False)):
                os.rmdir(folder, dir_fd=parent)


def _commit(app, storage, plan, cancel, source=None, check=None):
    action, item, pin = plan["action"], plan["product"], plan["target"]
    managed_id = plan["managed_id"]
    old = plan["installed"]
    target = Path(plan["install_directory"]) / (pin.sha256 + ".AppImage")

    def before():
        _require(_entry(item.app_id) == item and _plan(app, storage, item, action) == plan)
        if check:
            check()
        _cancelled(cancel)

    def after():
        routes = storage.routes
        _require(_home_key(app, routes) == plan["home"])
        record = _installed(app, item)
        if action == "remove":
            if old["mount"]:
                state = routes.policy(app.home)
                _require(any(_mount(disk) == old["mount"] and storage.same_volume(disk, state, old)
                             for disk in routes.targets(app.home)), "卸载后无法核实原安装盘，请重新连接并核对。")
            previous = old["previous"]
            _require(record is None and not os.path.lexists(target)
                     and (not previous or not os.path.lexists(target.with_name(previous["sha256"] + ".AppImage")))
                     and not os.path.lexists(app._desktop(managed_id)), "卸载读回未通过，请检查兼容中心。")
        else:
            _require(record and record["managed_id"] == managed_id and record["sha256"] == pin.sha256
                     and Path(record["installed_file"]) == target and record["mount"] == plan["mount"],
                     "安装操作已提交，但读回未通过，请检查兼容中心。")
        return record

    app.before, app.after = before, after
    if action == "remove":
        result = app.remove(managed_id)
    elif action == "rollback":
        result = app.rollback(managed_id, pin.sha256)
    else:
        replace = managed_id if old else None
        checked = app.inspect(source, replace)
        _require(checked["ok"], checked["error"])
        _require(checked["sha256"] == pin.sha256 and checked["size"] == pin.size
                 and checked["architecture"] == "amd64" and checked.get("placement", "") == plan["placement"]
                 and (not plan["placement"] or checked["install_directory"] == plan["install_directory"]))
        result = app.install(source, pin.sha256, replace, plan["placement"])
    _require(result["ok"], result["error"])
    _require(result["app_id"] == managed_id and result["sha256"] == pin.sha256
             and Path(result["installed_file"]) == target)
    return dict(ok=True, action=action, app_id=item.app_id, installed=app.receipt, warnings=result.get("warnings", []))


def apply(plan, *, confirmed=False, cancel=None, progress=None):
    """Apply one explicit choice. Never use plan values as URLs, file paths or installer arguments."""
    _require(confirmed is True and type(plan) is dict, "请先核对并确认本次操作。")
    item = _entry(plan.get("app_id"))
    action = plan.get("action")
    if item == _HELD_SABER and action != "remove":
        raise Problem(compatibility_notice(item))
    _require(action in ("install", "update", "rollback", "remove"), "没有可提交的操作。")
    _cancelled(cancel)
    with _manager() as (app, storage):
        actual = _plan(app, storage, item, action, verify=False)
        _require(actual == plan)
        if action in ("rollback", "remove"):
            return _commit(app, storage, actual, cancel)
        with _cache(app, storage.routes, actual) as (file, stream, space, check):
            _download(item, stream, cancel, progress, space)
            _cancelled(cancel)
            check()
            return _commit(app, storage, actual, cancel, file, check)
