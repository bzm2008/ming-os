"""One visible WPS website session. Never installs packages or grants consent.

Call download() or verify_local() on a worker. Keep the returned object alive
through dependency review and installation, then call cleanup(). The installer
must independently verify the digest of its protected copy before using it.
"""

import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit


# Official button sample, CI 52536611558. Project pin, not a vendor signature.
SITE = "https://linux.wps.cn/"
PACKAGE = "wps-office"
VERSION = "12.1.2.30327.AK.preread.sw"
ARCH = "amd64"
SIZE = 574534378
SHA256 = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
_CDN = "wps-linux-personal.wpscdn.cn"
_PATH = "/wps/download/ep/Linux2023/30327/wps-office_12.1.2.30327.AK.preread.sw.Personal_873350_amd64.deb"
_BROWSER = "/usr/bin/firefox-esr"
_CHUNK = 1024 * 1024
_MARGIN = 128 * _CHUNK


class HandoffError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _changed():
    return HandoffError("file_changed", "WPS 安装包或暂存目录已变化，请重新从官网下载。")


def _check_time(cancel, deadline):
    if cancel is not None and cancel.is_set():
        raise HandoffError("cancelled", "已取消 WPS 下载与核验。")
    if time.monotonic() >= deadline:
        raise HandoffError("timeout", "等待 WPS 官网下载或核验超时，请重试。")


def _space(path, amount):
    if shutil.disk_usage(path).free < amount + _MARGIN:
        raise HandoffError("insufficient_space", "磁盘可用空间不足，请释放空间后重试。")


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _inspect(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.getuid() or path.resolve(strict=True) != path):
        raise _changed()
    return _stamp(info)


class VerifiedDeb:
    """Private, disposable copy. A stamp detects changes, not authenticity."""

    def __init__(self, folder, stamp):
        self._folder = folder
        self.path = Path(folder.name) / "wps-office.deb"
        self._stamp = stamp

    def check(self):
        try:
            if self._folder is not None and _inspect(self.path) == self._stamp:
                return True
        except (OSError, RuntimeError):
            pass
        raise _changed()

    def cleanup(self):
        if self._folder is not None:
            self._folder.cleanup()
            self._folder = None


def _origin(fd):
    # Private Firefox may omit origin metadata. It is never a trust anchor.
    # Retain neither the original attributes nor any expiring query strings.
    if not hasattr(os, "getxattr"):
        return
    for key in ("user.xdg.origin.url", "user.xdg.referrer.url"):
        try:
            raw = os.getxattr(fd, key)
        except OSError as exc:
            if exc.errno in (errno.ENODATA, errno.ENOTSUP):
                continue
            raise
        try:
            if raw.isascii() and all(32 < c < 127 for c in raw):
                url = urlsplit(raw.decode("ascii"))
                if url.scheme == "https":
                    if key == "user.xdg.origin.url":
                        if url.netloc == _CDN and url.path == _PATH and not url.fragment:
                            continue
                    elif url.netloc in ("linux.wps.cn", "www.wps.cn"):
                        continue
        except ValueError:
            pass
        raise HandoffError("origin_mismatch", "安装包来源与 WPS 官网记录不一致，请从官网下载。")


def _metadata(fd, deadline):
    # Read only the already hashed inode. dpkg-deb --field runs no scripts.
    try:
        result = subprocess.run(
            ["/usr/bin/dpkg-deb", "--field", "/proc/self/fd/%d" % fd,
             "Package", "Version", "Architecture"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            pass_fds=(fd,), timeout=min(15, max(0.01, deadline - time.monotonic())),
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"}, check=True)
    except (subprocess.SubprocessError, OSError):
        raise HandoffError("invalid_package", "无法读取 WPS 安装包信息，请重新核验。") from None
    expected = ["Package: " + PACKAGE, "Version: " + VERSION, "Architecture: " + ARCH]
    if sorted(result.stdout.splitlines()) != sorted(line.encode() for line in expected):
        raise HandoffError("identity_mismatch", "WPS 包名、版本或处理器架构不符，请检查 64 位 DEB。")


def _copy(source, folder, cancel, progress, deadline, expected=None):
    if source.suffix.lower() != ".deb" or not source.is_absolute():
        raise HandoffError("invalid_package", "请选择已从 WPS 官网下载的 64 位 DEB 文件。")
    stamp = _inspect(source)
    if expected is not None and stamp != expected:
        raise _changed()
    if stamp[2] != SIZE:
        raise HandoffError("size_mismatch", "安装包大小不符，请确认已完整下载商店核验的 WPS 版本。")
    _space(folder.name, SIZE)
    target = Path(folder.name) / "wps-office.deb"
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src, target.open("xb") as out:
        if _stamp(os.fstat(fd)) != stamp:
            raise _changed()
        _origin(fd)
        while out.tell() < SIZE:
            _check_time(cancel, deadline)
            block = src.read(min(_CHUNK, SIZE - out.tell()))
            if not block:
                raise _changed()
            out.write(block)
            if progress and out.tell() < SIZE:
                progress(out.tell(), SIZE)
        out.flush()
        os.fsync(out.fileno())
        if (_stamp(os.fstat(fd)) != stamp or _inspect(source) != stamp or src.read(1)):
            raise _changed()
        os.fchmod(out.fileno(), 0o400)
        saved = _stamp(os.fstat(out.fileno()))
    # Hash the staged bytes, not merely the incoming stream. Pass a read-only
    # descriptor to dpkg-deb and reject changes before, during or after review.
    with os.fdopen(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as checked:
        fd = checked.fileno()
        if saved[2] != SIZE or saved != _stamp(os.fstat(fd)):
            raise _changed()
        digest = hashlib.sha256()
        while checked.tell() < SIZE:
            _check_time(cancel, deadline)
            block = checked.read(min(_CHUNK, SIZE - checked.tell()))
            if not block:
                raise _changed()
            digest.update(block)
        if digest.hexdigest() != SHA256:
            raise HandoffError("integrity_failed", "文件与商店核验的 WPS 版本不一致，未进入安装。")
        if saved != _stamp(os.fstat(fd)) or _inspect(target) != saved:
            raise _changed()
        _check_time(cancel, deadline)
        _metadata(fd, deadline)
        if saved != _stamp(os.fstat(fd)) or _inspect(target) != saved:
            raise _changed()
    return VerifiedDeb(folder, saved)


def _start(root, downloads):
    profile = root / "profile"
    profile.mkdir(mode=0o700)
    prefs = {
        "browser.privatebrowsing.autostart": True,
        "browser.shell.checkDefaultBrowser": False,
        "browser.startup.homepage_override.mstone": "ignore",
        "browser.aboutwelcome.enabled": False,
        "browser.download.folderList": 2,
        "browser.download.dir": str(downloads),
        "browser.download.useDownloadDir": True,
        "browser.download.start_downloads_in_tmp_dir": False,
        "browser.cache.disk.enable": False,
        "browser.sessionstore.resume_from_crash": False,
        "places.history.enabled": False,
        "browser.formfill.enable": False,
        "signon.rememberSignons": False,
    }
    (profile / "user.js").write_text("".join(
        "user_pref(%s, %s);\n" % (json.dumps(k), json.dumps(v)) for k, v in prefs.items()
    ), encoding="utf-8")
    env = os.environ.copy()
    for key in ("MING_ESR_DOWNLOAD_PORTAL", "MOZ_LOG", "MOZ_LOG_FILE", "SSLKEYLOGFILE",
                "MOZ_ENABLE_WAYLAND_REMOTE", "MOZ_REMOTE_SETTINGS_DEVTOOLS"):
        env.pop(key, None)
    env.setdefault("XAUTHORITY", str(Path.home() / ".Xauthority"))
    env.update(HOME=str(root), XDG_CONFIG_HOME=str(root / "config"),
               XDG_CACHE_HOME=str(root / "cache"), XDG_DATA_HOME=str(root / "data"),
               XDG_STATE_HOME=str(root / "state"), TMPDIR=str(root), MOZ_CRASHREPORTER_DISABLE="1")
    try:
        return subprocess.Popen(
            [_BROWSER, "--no-remote", "--new-instance", "--profile", str(profile),
             "--private-window", SITE], env=env, cwd=root, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        raise HandoffError("browser_unavailable", "无法打开临时 Firefox 窗口，请手动选择官网 DEB。") from None


def _close(browser):
    # Only the session we started. Never touch other Firefox processes.
    if browser.poll() is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(browser.pid, sig)
        except ProcessLookupError:
            pass
        try:
            browser.wait(timeout=4)
            return
        except subprocess.TimeoutExpired:
            continue
    raise HandoffError("browser_busy", "临时浏览器未能退出，请关闭该下载窗口后重试。")


def _receive(browser, downloads, folder_fd, cancel, progress, deadline):
    previous = None
    last = -1
    while True:
        _check_time(cancel, deadline)
        finished = browser.poll() is not None
        try:
            files = []
            partial = False
            received = 0
            # Enumerate only the original directory, even if the browser's
            # visible download path was replaced or redirected.
            if not os.path.samestat(downloads.lstat(), os.fstat(folder_fd)):
                raise _changed()
            for name in os.listdir(folder_fd):
                entry = downloads / name
                current = _inspect(entry)
                received += current[2]
                if entry.suffix.lower() == ".deb":
                    files.append((entry, current))
                elif entry.suffix.lower() in (".part", ".tmp"):
                    partial = True
                else:
                    raise HandoffError("invalid_package", "请选择 WPS 官网的 64 位 DEB 格式。")
            if len(files) > 1 or received > SIZE:
                raise HandoffError("size_mismatch", "下载内容与商店记录不符，请只下载一次 64 位 DEB。")
            if files and not partial and (finished or files[0] == previous):
                if received == SIZE:
                    return files[0]
                if received or finished:
                    raise HandoffError("size_mismatch", "下载不完整或版本已更改，请核对官网版本。")
            previous = files[0] if files and not partial else None
            _space(downloads, 2 * SIZE - received)
            if progress and received != last and received < SIZE:
                progress(received, SIZE)
                last = received
        except FileNotFoundError:
            # Firefox can rename a .part while the directory is being read.
            previous = None
        if finished:
            raise HandoffError("cancelled", "下载窗口已关闭，未取得完整的 WPS 安装包。")
        time.sleep(0.4)


def _require_user():
    if os.getuid() == 0 or os.geteuid() != os.getuid():
        raise HandoffError("wrong_user", "请使用普通桌面账户下载 WPS。")


def _run(source, cancel, progress, timeout):
    if not 0 < timeout <= 1800:
        raise HandoffError("timeout", "请在半小时内完成 WPS 下载与核验。")
    deadline = time.monotonic() + timeout
    _check_time(cancel, deadline)
    _require_user()
    cache = Path.home() / ".cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    info = cache.lstat()
    if (not stat.S_ISDIR(info.st_mode) or cache.resolve(strict=True) != cache
            or info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise HandoffError("unsafe_cache", "无法安全创建私有暂存目录，请检查账户缓存目录。")
    _space(cache, SIZE * (2 if source is None else 1))
    stage = tempfile.TemporaryDirectory(prefix="ming-wps-check-", dir=cache)
    try:
        if source is None:
            with tempfile.TemporaryDirectory(prefix="ming-wps-web-", dir=cache) as private:
                root = Path(private)
                downloads = root / "Downloads"
                downloads.mkdir(mode=0o700)
                folder_fd = os.open(downloads, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    browser = _start(root, downloads)
                    try:
                        path, stamp = _receive(browser, downloads, folder_fd, cancel, progress, deadline)
                    finally:
                        _close(browser)
                finally:
                    os.close(folder_fd)
                verified = _copy(path, stage, cancel, None, deadline, stamp)
        else:
            verified = _copy(Path(source), stage, cancel, progress, deadline)
        if progress:
            progress(SIZE, SIZE)
        _check_time(cancel, deadline)
        verified.check()
        return verified
    except BaseException:
        stage.cleanup()
        raise


def _handoff(source, cancel, progress, timeout):
    try:
        return _run(source, cancel, progress, timeout)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise HandoffError("insufficient_space", "磁盘空间或配额不足，请清理后重试。") from None
        raise HandoffError("io_error", "无法安全读写 WPS 安装包，请检查文件和磁盘权限。") from None


def download(cancel=None, progress=None, timeout=900):
    """Open the fixed site for a human click. progress(received, total) runs here."""
    return _handoff(None, cancel, progress, timeout)


def verify_local(path, cancel=None, progress=None, timeout=900):
    """Check an explicitly selected file without browsing the user's downloads."""
    return _handoff(Path(path), cancel, progress, timeout)
