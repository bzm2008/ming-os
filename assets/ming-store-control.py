#!/usr/bin/env python3
"""Root-side Ming Store transaction executor.

The desktop sends only an action and opaque request id across Polkit.  This
helper reloads the request and catalog from fixed local locations, resolves
the APT candidate itself, performs the mutation, and verifies the result.
"""


import argparse
import calendar
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import secrets
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
from contextlib import contextmanager

try:
    import pwd
except ImportError:  # Windows source-test host; deployed runtime is Linux.
    pwd = None


REQUEST_ID = re.compile(r"[a-f0-9]{32}\Z")
ALLOWED_ACTIONS = ("install", "update", "remove", "refresh")
PROTECTED_PACKAGES = {
    "apt", "dpkg", "systemd", "policykit-1", "network-manager",
    "xfce4-session", "xfwm4", "lightdm", "linux-image-amd64",
    "grub-pc", "grub-efi-amd64", "firefox-esr", "ming-store",
    "ming-settings", "ming-toolbox", "python3", "ming-updates",
}


def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _load_core():
    candidates = (
        pathlib.Path(__file__).with_name("ming-store-core.py"),
        pathlib.Path("/usr/local/lib/ming-os/ming-store-core.py"),
    )
    for path in candidates:
        if not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location("ming_store_core_for_control", path)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    raise RuntimeError("Ming 应用商店核心组件缺失。")


def default_runner(command, timeout=300):
    completed = subprocess.run(
        list(command), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout,
        check=False, shell=False, stdin=subprocess.DEVNULL,
        env=dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive"),
    )
    return completed.returncode, completed.stdout, completed.stderr


class StoreControlError(RuntimeError):
    def __init__(self, state, message, exit_code=1):
        super().__init__(message)
        self.state = state
        self.exit_code = exit_code


class StoreControl:
    def __init__(
            self, environ=None, runner=None, catalog_root=None,
            request_base=pathlib.Path("/run/user"),
            claim_base=pathlib.Path("/run/ming-store-control"),
            journal_path=pathlib.Path("/var/log/ming-store-transactions.jsonl"),
            live_paths=None, cmdline_path=pathlib.Path("/proc/cmdline"),
            euid_getter=None, account_lookup=None, downloader=None,
            artifact_root=pathlib.Path("/var/cache/ming-os/store")):
        self.environ = dict(os.environ if environ is None else environ)
        self.runner = runner or default_runner
        self.catalog_root = pathlib.Path(
            catalog_root or "/usr/share/ming-os/store/catalog")
        self.request_base = pathlib.Path(request_base)
        self.claim_base = pathlib.Path(claim_base)
        self.journal_path = pathlib.Path(journal_path)
        self.live_paths = tuple(live_paths or ("/run/live", "/lib/live/mount"))
        self.cmdline_path = pathlib.Path(cmdline_path)
        self.euid_getter = euid_getter or getattr(os, "geteuid", lambda: -1)
        self.account_lookup = account_lookup or (
            pwd.getpwuid if pwd is not None else None)
        self.core = _load_core()
        self.downloader = downloader or self.core.SecureDownloader(
            max_bytes=8 * 1024 * 1024 * 1024,
            allowed_hosts=getattr(self.core, "SPARK_ALLOWED_HOSTS", ()),
        )
        self.official_downloader = self.core.SecureDownloader(
            max_bytes=8 * 1024 * 1024 * 1024, allowed_hosts={"github.com"},
            redirect_hosts={"release-assets.githubusercontent.com"})
        self.artifact_root = pathlib.Path(artifact_root)
        self.streaming = False
        self.supports_review = False
        self.last_report = 0.0

    def _emit(self, phase, **values):
        if self.streaming:
            try:
                print(json.dumps(dict(event="progress", state=phase, **values)), flush=True)
            except BrokenPipeError:
                self.streaming = False

    def _download_status(self, received=None, total=None, host=None, percent=None):
        # Only the read-only download phase accepts a pause. Never forward the
        # input stream to APT, dpkg or package scripts.
        if not self.streaming:
            return
        if select.select([0], [], [], 0)[0]:
            if os.read(0, 1) in (b"p", b""):
                raise StoreControlError("paused", "下载已暂停。继续时将重新验证来源。")
        now = time.monotonic()
        if now - self.last_report >= .4 or received == 0:
            self.last_report = now
            self._emit("downloading", received=received, total=total, host=host, percent=percent)

    def _artifact(self, request, downloader, url, destination, digest):
        # A new request always gets a new private directory. Only a partial
        # keyed by the same user, provider and authenticated SHA can resume.
        key = "%s/%s/%s" % (request.uid, request.provider, digest)
        resume = self.artifact_root / (hashlib.sha256(key.encode()).hexdigest() + ".part")
        partial = destination.with_suffix(".deb.part")
        try:
            os.replace(resume, partial)
        except FileNotFoundError:
            pass
        try:
            if isinstance(downloader, self.core.SecureDownloader):
                downloader.progress = self._download_status
                downloader.reserve_bytes = 64 * 1024**2
                mirrors = self.core.spark_artifact_urls(url)[1:] if request.provider == "spark-public" else ()
                return downloader.download(url, destination, digest, mirrors=mirrors)
            return downloader.download(url, destination, digest)
        except self.core.InsufficientSpace as exc:
            raise StoreControlError("insufficient_space", str(exc)) from exc
        except (self.core.DownloadRejected, self.core.IntegrityError) as exc:
            if request.provider == "vendor-official":
                raise StoreControlError(
                    "integrity_failed", "厂商来源或安装包与目录不符，已停止安装。请检查商店更新，等待新版通过校验。"
                ) from exc
            raise StoreControlError("integrity_failed", "软件包来源或 SHA256 校验失败，已停止安装。") from exc
        except (self.core.DownloadFailed, OSError) as exc:
            if request.provider == "vendor-official":
                raise StoreControlError(
                    "network_failed", "未能从厂商下载，请检查网络或稍后重试。商店不会切换到第三方来源。"
                ) from exc
            raise StoreControlError("network_failed", "下载中断，重试时将尝试续传。") from exc
        finally:
            if partial.is_file() and not partial.is_symlink():
                os.replace(partial, resume)
                try:
                    destination.parent.rmdir()
                except OSError:
                    pass

    def _apt_download(self, command):
        # Keep the archive lock only while actually downloading. APT manages
        # partial archives and re-verifies hashes on the next authorized run.
        argv = ["apt-get", "--download-only", "-o", "APT::Status-Fd=1", *command[1:]]
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, start_new_session=True,
                              env=dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive")) as proc:
            tail = b""
            try:
                deadline = time.monotonic() + 900
                percent = 0
                while True:
                    if time.monotonic() > deadline:
                        raise StoreControlError("timeout", "下载超时，重试时将尝试续传。")
                    self._download_status(percent=percent)
                    if not select.select([proc.stdout], [], [], .25)[0]:
                        continue
                    block = os.read(proc.stdout.fileno(), 8192)
                    if not block:
                        break
                    tail = (tail + block)[-16384:]
                    status = re.findall(rb"dlstatus:[^:\n]*:(\d+)(?:\.\d+)?:", tail)
                    if status:
                        percent = min(100, int(status[-1][:3]))
                if proc.wait(timeout=15):
                    raise StoreControlError(*self._apt_error(tail.decode(errors="replace")))
                self._download_status(percent=100)
            finally:
                if proc.poll() is None:
                    # This process only fetches archives. Never signal the
                    # separate installing process, even on a GUI disconnect.
                    try:
                        os.killpg(proc.pid, signal.SIGINT)
                        proc.wait(timeout=5)
                    except ProcessLookupError:
                        pass
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)

    def _confirm_dependencies(self, policy, plan):
        if not plan["dependencies"] and not (self.supports_review and
                                               plan["primary"]["source"].startswith("Debian")):
            return
        if not self.supports_review:
            if self.environ.get("PKEXEC_UID"):
                raise StoreControlError("dependency_failed", "本次安装需要检查额外依赖。请在新版商店中重新确认。")
            return
        # A signed repository or approved vendor authorizes the artifact
        # identity. Only the desktop user can accept the resulting cost.
        if not self.streaming:
            raise StoreControlError("authorization_cancelled", "商店连接已结束，尚未安装。")
        packet = policy.confirm_packet(plan)
        try:
            print(json.dumps(dict(event="dependency-review", plan=packet), ensure_ascii=True), flush=True)
            approved = policy.confirmed(0, packet["approval"])
        except (OSError, ValueError):
            approved = False
        if not approved:
            raise StoreControlError("authorization_cancelled", "已取消依赖安装或确认已超时。未更改已安装软件。")

    def _apt_install(self, request, target, *, package=None, version=None):
        command = ("apt-get", "-y", "-o", "Dpkg::Use-Pty=0", "-o", "Acquire::Retries=3",
                   "-o", "Acquire::AllowInsecureRepositories=false",
                   "-o", "Acquire::AllowDowngradeToInsecureRepositories=false",
                   "-o", "APT::Get::AllowUnauthenticated=false",
                   "-o", "APT::Get::AllowDowngrades=false",
                   "-o", "APT::Get::AllowChangeHeldPackages=false",
                   "--no-remove", "--no-install-recommends", "install", target)
        if self.runner is default_runner:
            policy = self.core.install_review()
            local = target.startswith("/")
            if not local:
                package, separator, version = target.partition("=")
                if not separator:
                    raise StoreControlError("candidate_changed", "软件包版本尚未确定，请刷新软件源。")
            def resolve():
                return policy.review(target, package, version, local=local)
            try:
                plan = resolve()
                self._confirm_dependencies(policy, plan)
                # A user can leave the dialog open while APT metadata or
                # package state changes. Never download or apply a new plan.
                if self.supports_review and (plan["dependencies"] or plan["primary"]["source"].startswith("Debian")):
                    if policy.approval(plan) != policy.approval(resolve()):
                        raise policy.Refused(policy.CHANGED, "candidate_changed")
                if plan["needs_network"]:
                    self._apt_download(command)
                policy.checked_after_download(plan, resolve())
                policy.ensure_client_closed(package)
                command = policy.secure_target(command, cached=True)
            except policy.Refused as error:
                raise StoreControlError(error.code, str(error)) from error
        elif self.streaming:
            self._apt_download(command)
        self._journal(request, "installing")
        rc, _output, error = self._call(command, timeout=None)
        if rc:
            # Match only the chosen object. A failing maintainer script may
            # already have left files on disk. Never offer another blind try.
            if package and version:
                current = self._installed(package)
                if current.get("pending") and current.get("version") == version:
                    raise StoreControlError("configuration_pending",
                        "%s 已写入磁盘，安装尚未完成。请先在铭卫中检查软件包，不要重复安装。" % package)
            raise StoreControlError(*self._apt_error(error))

    def _call(self, command, timeout=300):
        try:
            return self.runner(tuple(command), timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise StoreControlError("timeout", "软件操作超时，请检查网络后重试。") from exc
        except OSError as exc:
            raise StoreControlError("runtime_missing", "系统软件管理组件不可用。") from exc

    def _caller(self):
        raw_uid = str(self.environ.get("PKEXEC_UID") or "")
        if not raw_uid.isdigit() or not 1000 <= int(raw_uid) < 60000:
            raise StoreControlError(
                "administrator_not_ready",
                "无法确认桌面管理员身份，请完成账户设置后重试。", 4,
            )
        uid = int(raw_uid)
        if self.account_lookup is None:
            raise StoreControlError("runtime_missing", "系统账户组件不可用。", 4)
        try:
            record = self.account_lookup(uid)
        except KeyError as exc:
            raise StoreControlError("administrator_not_ready", "找不到授权用户。", 4) from exc
        rc, output, _error = self._call(("passwd", "-S", record.pw_name), timeout=5)
        password_ready = rc == 0 and len(output.split()) >= 2 and output.split()[1] == "P"
        rc, output, _error = self._call(("id", "-nG", record.pw_name), timeout=5)
        administrator = rc == 0 and "sudo" in set(output.split())
        marker = pathlib.Path(record.pw_dir) / ".config/ming-os/oobe-account-done"
        try:
            oobe_ready = marker.read_text(encoding="utf-8").strip() == "configured"
        except OSError:
            oobe_ready = False
        if not (password_ready and administrator and oobe_ready):
            raise StoreControlError(
                "administrator_not_ready",
                "请先完成首次账户设置，并确认当前用户拥有管理员密码。", 4,
            )
        return uid, record

    def _live_mode(self):
        if any(pathlib.Path(path).exists() for path in self.live_paths):
            return True
        try:
            return "boot=live" in self.cmdline_path.read_text(
                encoding="utf-8", errors="replace").split()
        except OSError:
            return False

    def _request_path(self, uid, request_id):
        return (
            self.request_base / str(uid) / "ming-os/store/requests"
            / (request_id + ".json")
        )

    @contextmanager
    def _request_directory(self, uid):
        """Pin the caller's runtime directory and each user-owned component."""
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        directory = os.open(self.request_base, flags)
        try:
            for part in (str(uid), "ming-os", "store", "requests"):
                child = os.open(part, flags, dir_fd=directory)
                os.close(directory)
                directory = child
                if os.fstat(directory).st_uid != uid:
                    raise StoreControlError("invalid_request", "商店请求目录不可信。", 2)
            yield directory
        finally:
            os.close(directory)

    def _load_request(self, uid, action, request_id):
        if action not in ALLOWED_ACTIONS or not REQUEST_ID.fullmatch(request_id):
            raise StoreControlError("invalid_request", "商店请求格式无效。", 2)
        path = self._request_path(uid, request_id)
        # /run/user/<uid> is a separate tmpfs under systemd. Keep the exclusive
        # lock in /run, but consume the request on its own filesystem. Never
        # unlink the original name after claiming it: it may have been reused.
        claimed = "." + secrets.token_hex(16) + ".request"
        try:
            with self._request_directory(uid) as directory:
                os.replace(path.name, claimed, src_dir_fd=directory, dst_dir_fd=directory)
                try:
                    descriptor = os.open(
                        claimed, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    with os.fdopen(descriptor, "rb") as stream:
                        info = os.fstat(stream.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_uid != uid:
                            raise StoreControlError("invalid_request", "商店请求文件不可信。", 2)
                        if stat.S_IMODE(info.st_mode) & 0o077:
                            raise StoreControlError("invalid_request", "商店请求权限过宽。", 2)
                        raw = stream.read(16 * 1024 + 1)
                        if len(raw) > 16 * 1024:
                            raise StoreControlError("invalid_request", "商店请求过大。", 2)
                finally:
                    os.unlink(claimed, dir_fd=directory)
            request = self.core.StoreTransactionRequest.from_dict(json.loads(raw.decode("utf-8")))
        except (OSError, ValueError, self.core.InvalidTransaction) as exc:
            raise StoreControlError("invalid_request", "无法读取商店请求，请重新操作。", 2) from exc
        if request.uid != uid or request.action != action or request.request_id != request_id:
            raise StoreControlError("invalid_request", "商店请求身份不一致。", 2)
        try:
            created = calendar.timegm(time.strptime(
                request.created_at, "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError as exc:
            raise StoreControlError("invalid_request", "商店请求时间无效。", 2) from exc
        if abs(time.time() - created) > 20 * 60:
            raise StoreControlError("expired_request", "商店请求已过期，请重新操作。", 2)
        return path.parent / claimed, request

    def _journal(self, request, state, detail=""):
        if state in {"resolving", "verifying", "installing", "readback", "refreshing"}:
            self._emit(state)
        event = {
            "schema": "ming.store.transaction.event.v1",
            "request_id": request.request_id,
            "uid": request.uid,
            "action": request.action,
            "provider": request.provider,
            "app_id": request.app_id,
            "state": state,
            "detail": detail,
        }
        try:
            self.core.TransactionJournal(self.journal_path).write(event)
        except OSError:
            pass

    def _provider(self, request):
        registry = self.core.ProviderRegistry({
            "ming-official": self.core.MingOfficialProvider(self.catalog_root),
            "debian-apt": self.core.DebianAptProvider(
                self.catalog_root, runner=self.runner),
            "vendor-official": self.core.VendorOfficialProvider(self.catalog_root),
            "wine-official": self.core.WineOfficialProvider(self.catalog_root),
            "spark-public": self.core.SparkPublicProvider(
                cache_root=self.artifact_root / "catalog",
                keyring_path="/etc/ming-os/store/spark-archive-keyring.gpg",
                config_path=self.catalog_root / "spark-public.json",
            ),
        })
        return registry.get(request.provider)

    def _spark_policy(self):
        path = self.catalog_root / "spark-public.json"
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {
                "schema": "ming.store.spark-public.v1",
                "provider": "spark-public",
                "installation_enabled": False,
                "installation_disabled_reason": "星火公开目录当前仅供浏览，不能安装。",
            }
        if not isinstance(document, dict):
            return {"installation_enabled": False}
        fingerprint = str(document.get("key_fingerprint") or "").strip().upper()
        valid = (
            document.get("schema") == "ming.store.spark-public.v1"
            and document.get("provider") == "spark-public"
            and fingerprint == getattr(self.core, "SPARK_KEY_FINGERPRINT", "")
            and bool(re.fullmatch(r"[0-9A-F]{40}", fingerprint))
        )
        return dict(document,
                    key_fingerprint=fingerprint,
                    installation_enabled=bool(document.get("installation_enabled")) and valid)

    def _legacy_package_name(self, package):
        return self.core.legacy_runtime_package(package)

    def _has_legacy_spark_dependency(self, dependency_text):
        lines = str(dependency_text or "").splitlines()
        has_dependency_label = any(
            re.match(r"^\s*(?:Pre-)?Depends:\s*", line, re.IGNORECASE)
            for line in lines
        )
        dependency_continuation = False
        for line in lines:
            match = re.match(r"^\s*(?:Pre-)?Depends:\s*(.*)$", line, re.IGNORECASE)
            if match:
                values = match.group(1)
                dependency_continuation = True
            else:
                if has_dependency_label:
                    if not (line[:1].isspace() and dependency_continuation):
                        dependency_continuation = False
                        continue
                    values = line
                else:
                    dependency_continuation = False
                    prefix = line.strip().split(":", 1)[0].casefold()
                    if (":" in line and prefix in {
                            "package", "version", "architecture", "description",
                            "maintainer", "section", "priority", "source", "size",
                            "sha256", "filename", "installed-size", "homepage",
                    }):
                        continue
                    values = line
            for group in values.split(","):
                for alternative in group.split("|"):
                    atom = alternative.strip()
                    atom = re.sub(r"\s*\([^)]*\)", "", atom).strip()
                    atom = atom.split(":", 1)[0].strip().casefold()
                    if self._legacy_package_name(atom):
                        return True
        return False

    @staticmethod
    def _deb_metadata(output):
        lines = [line.rstrip() for line in str(output or "").splitlines()]
        labelled = {}
        current_key = None
        for line in lines:
            if ":" in line:
                key, value = line.split(":", 1)
                if key.strip() in {"Package", "Version", "Architecture", "Depends", "Pre-Depends"}:
                    current_key = key.strip()
                    labelled.setdefault(current_key, []).append(value.strip())
                    continue
            if line[:1].isspace() and current_key in {"Depends", "Pre-Depends"}:
                labelled[current_key][-1] = "%s %s" % (
                    labelled[current_key][-1], line.strip())
            else:
                current_key = None
        if labelled.get("Package") and labelled.get("Version") and labelled.get("Architecture"):
            return {
                "package": labelled["Package"][0],
                "version": labelled["Version"][0],
                "architecture": labelled["Architecture"][0],
                "dependencies": [
                    "%s: %s" % (key, value)
                    for key in ("Depends", "Pre-Depends")
                    for value in labelled.get(key, [])
                ],
            }
        return {
            "package": lines[0].strip() if len(lines) > 0 else "",
            "version": lines[1].strip() if len(lines) > 1 else "",
            "architecture": lines[2].strip() if len(lines) > 2 else "",
            "dependencies": lines[3:],
        }

    def _secure_artifact_dir(self, request_id):
        if not REQUEST_ID.fullmatch(str(request_id)):
            raise StoreControlError("invalid_request", "商店请求格式无效。", 2)
        try:
            self.artifact_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            raise StoreControlError(
                "runtime_missing", "软件包缓存目录不可用，请重新安装系统组件。", 2
            ) from exc
        for directory in (self.artifact_root,):
            try:
                info = directory.lstat()
            except OSError as exc:
                raise StoreControlError(
                    "runtime_missing", "软件包缓存目录不可用，请重新安装系统组件。", 2
                ) from exc
            if (stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode)
                    or (os.name != "nt" and (
                        info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077))):
                raise StoreControlError("runtime_untrusted", "软件包缓存目录不可信。", 2)
        target = self.artifact_root / str(request_id)
        if target.exists() and target.is_symlink():
            raise StoreControlError("runtime_untrusted", "软件包事务目录不得是符号链接。", 2)
        try:
            target.mkdir(mode=0o700, exist_ok=True)
            info = target.lstat()
        except OSError as exc:
            raise StoreControlError(
                "runtime_missing", "软件包事务目录不可用，请重试。", 2
            ) from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise StoreControlError("runtime_untrusted", "软件包事务目录不可信。", 2)
        if os.name != "nt" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077):
            raise StoreControlError("runtime_untrusted", "软件包事务目录所有者或权限无效。", 2)
        return target

    @staticmethod
    def _spark_filename(resolved):
        filename = str(resolved.get("artifact_filename") or "")
        if not filename:
            filename = pathlib.PurePosixPath(
                urllib.parse.urlsplit(str(resolved.get("download_url") or "")).path
            ).name
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+~ -]{0,127}\.deb", filename)
                or pathlib.PurePath(filename).name != filename):
            raise StoreControlError("provider_unavailable", "星火软件包文件名不安全。", 9)
        return filename

    def _spark_install(self, request, item, resolved, action):
        if str(item.get("install_method") or "") == "spark-wine-deb":
            raise StoreControlError(
                "toolbox_required",
                "该星火 Wine 软件需要兼容声明/工具箱，不能通过普通 APT 安装。", 9)
        url = str(resolved.get("download_url") or "")
        parsed = urllib.parse.urlsplit(url)
        if (not hasattr(self.core, "SparkPublicProvider")
                or not self.core.SparkPublicProvider._safe_host(url)):
            raise StoreControlError("provider_unavailable", "星火下载地址未通过来源白名单校验。", 9)
        digest = str((resolved.get("identity") or {}).get("sha256") or "").lower()
        if not self.core.SHA256.fullmatch(digest):
            raise StoreControlError("provider_unavailable", "星火软件包缺少签名索引 SHA256。", 9)
        package_name = str(item.get("package_name") or "").strip().lower()
        if self._legacy_package_name(package_name):
            raise StoreControlError(
                "legacy_dependency",
                "该软件包属于已退役的 Spark/APM/ACE 运行时，已拒绝安装。", 9)
        resolved_package = str(resolved.get("package_name") or "").strip().lower()
        if not package_name or resolved_package != package_name:
            raise StoreControlError("identity_mismatch", "软件包身份与签名索引不一致。", 9)
        item_digest = str((item.get("identity") or {}).get("sha256") or "").lower()
        if item_digest and item_digest != digest:
            raise StoreControlError("identity_mismatch", "软件包身份与签名索引不一致。", 9)
        filename = self._spark_filename(resolved)
        if pathlib.PurePosixPath(parsed.path).name != filename:
            raise StoreControlError("provider_unavailable", "星火下载路径与索引文件名不一致。", 9)
        artifact_dir = self._secure_artifact_dir(request.request_id)
        destination = artifact_dir / filename
        self._journal(request, "downloading")
        downloaded = self._artifact(request, self.downloader, url, destination, digest)
        try:
            info = destination.lstat()
        except OSError as exc:
            raise StoreControlError("integrity_failed", "星火软件包下载结果不可用。", 9) from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
            raise StoreControlError("integrity_failed", "星火软件包下载结果不是普通文件。", 9)
        returned_digest = str(downloaded.get("sha256") or "").lower() if isinstance(downloaded, dict) else ""
        if not isinstance(downloaded, dict) or not downloaded.get("ok") or returned_digest != digest:
            _unlink_if_exists(destination)
            raise StoreControlError("integrity_failed", "星火软件包 SHA256 校验失败。", 9)
        actual_digest = hashlib.sha256()
        try:
            with destination.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    actual_digest.update(chunk)
        except OSError as exc:
            _unlink_if_exists(destination)
            raise StoreControlError("integrity_failed", "星火软件包无法读取以完成校验。", 9) from exc
        if actual_digest.hexdigest() != digest:
            _unlink_if_exists(destination)
            raise StoreControlError("integrity_failed", "星火软件包 SHA256 校验失败。", 9)
        self._journal(request, "verifying")
        rc, output, error = self._call((
            "dpkg-deb", "--field", str(destination),
            "Package", "Version", "Architecture", "Depends", "Pre-Depends",
        ), timeout=30)
        if rc != 0:
            raise StoreControlError("invalid_package", "下载的软件包无法读取元数据。", 9)
        metadata = self._deb_metadata(output)
        expected_version = str(resolved.get("resolved_version") or resolved.get("version") or "")
        signed_architecture = str(
            resolved.get("resolved_architecture")
            or (resolved.get("identity") or {}).get("architecture")
            or ""
        ).strip().casefold()
        actual_package = str(metadata.get("package") or "").strip().casefold()
        actual_version = str(metadata.get("version") or "").strip()
        actual_architecture = str(metadata.get("architecture") or "").strip().casefold()
        if (actual_package != package_name or actual_version != expected_version
                or not signed_architecture or actual_architecture != signed_architecture):
            raise StoreControlError("identity_mismatch", "软件包身份与签名索引不一致。", 9)
        item_architecture = str(
            (item.get("identity") or {}).get("architecture")
            or (item.get("architectures") or [""])[0]
        ).strip().casefold()
        if item_architecture and item_architecture != signed_architecture:
            raise StoreControlError("identity_mismatch", "软件包架构与签名索引不一致。", 9)
        if actual_architecture not in {"amd64", "all"}:
            raise StoreControlError("unsupported_architecture", "软件包架构不受支持。", 9)
        dependencies = "\n".join(metadata.get("dependencies") or [])
        if self._has_legacy_spark_dependency(dependencies):
            raise StoreControlError(
                "legacy_dependency", "该星火软件包依赖已退役的 Spark/APM/ACE 运行时，已拒绝安装。", 9)
        self._journal(request, "awaiting_authorization")
        self._apt_install(request, str(destination), package=package_name, version=expected_version)
        self._journal(request, "readback")
        state = self._installed(package_name)
        if (not state["installed"] or state["version"] != expected_version
                or str(state.get("architecture") or "").strip().casefold() != signed_architecture):
            raise StoreControlError("readback_failed", "软件操作结束，但版本读回不一致。")
        try:
            _unlink_if_exists(destination)
            artifact_dir.rmdir()
        except OSError:
            pass
        return state

    def _official_install(self, request, item, resolved, action):
        package_name = str(item.get("package_name") or "").strip().lower()
        version = str(resolved.get("resolved_version") or resolved.get("version") or "")
        architecture = str(resolved.get("resolved_architecture") or "").strip().casefold()
        url = str(resolved.get("download_url") or "")
        digest = str(resolved.get("sha256") or "").strip().lower()
        filename = str(resolved.get("artifact_filename") or "")
        if not package_name or not version or architecture != "amd64":
            raise StoreControlError("provider_unavailable", "目录软件解析结果不完整。", 9)
        if pathlib.PurePosixPath(filename).name != filename or not filename.endswith(".deb"):
            raise StoreControlError("provider_unavailable", "目录软件包文件名不安全。", 9)
        if not self.core.SHA256.fullmatch(digest):
            raise StoreControlError("provider_unavailable", "目录软件包缺少 SHA256。", 9)
        downloader = self.official_downloader
        if request.provider == "vendor-official":
            rc, native, _ = self._call(("dpkg", "--print-architecture"), timeout=10)
            if rc or native.strip() != architecture:
                raise StoreControlError("unsupported_architecture", "此厂商安装包仅适用于 amd64 系统。", 9)
            if request.app_id in self.core.PUBLISHER_DEB_PINS:
                pin = self.core.PUBLISHER_DEB_PINS[request.app_id]
                if (not self.core.matches_publisher_deb(request.app_id, item)
                        or not self.core.matches_publisher_deb(request.app_id, resolved)
                        or (package_name, version, digest, url) != (pin[0], pin[1], pin[4], pin[5])
                        or filename != url.rsplit("/",1)[-1]):
                    raise StoreControlError("identity_mismatch", "官方发行包与核验记录不一致。", 9)
                # Limit this download to the one reviewed artifact, not any
                # other project in the same hosting service.
                downloader = self.core.SecureDownloader(
                    max_bytes=pin[3], allowed_hosts={"github.com"},
                    redirect_hosts={"release-assets.githubusercontent.com"})
            elif request.app_id in self.core.VENDOR_AMD64_DEBS:
                release = self.core.VENDOR_AMD64_DEBS[request.app_id]
                if request.app_id in self.core.BRAND_DEB_PINS:
                    if (not self.core.matches_brand_deb(request.app_id, item)
                            or not self.core.matches_brand_deb(request.app_id, resolved)):
                        raise StoreControlError("identity_mismatch", "厂商文件、版本或发行路径已改变。", 9)
                    if request.app_id == "uuyc":
                        raise StoreControlError("provider_unavailable", "远控后台服务和卸载数据保护尚未完成核验。", 9)
                if (package_name, version, url) != release:
                    raise StoreControlError("identity_mismatch", "厂商发布地址与软件不匹配。", 9)
                # Do not extend the GitHub or Spark downloader's redirect allowlist.
                redirect = self.core.VENDOR_EXACT_REDIRECTS.get(request.app_id)
                downloader = self.core.SecureDownloader(
                    opener=self.core.vendor_opener(request.app_id), max_bytes=resolved["download_size"],
                    allowed_hosts={urllib.parse.urlsplit(url).hostname},
                    redirect_hosts=(self.core.FEISHU_HOSTS if request.app_id == "feishu" else
                                    {urllib.parse.urlsplit(redirect).hostname} if redirect else ()))
        artifact_dir = self._secure_artifact_dir(request.request_id)
        destination = artifact_dir / filename
        try:
            self._journal(request, "downloading")
            self._artifact(request, downloader, url, destination, digest)
            return self._install_checked_deb(request, destination, digest, package_name, version, architecture)
        finally:
            # A failed dependency check or version readback must not strand
            # hundreds of MiB. _artifact already handles resumable partials.
            try:
                _unlink_if_exists(destination)
                artifact_dir.rmdir()
            except OSError:
                pass

    def _install_checked_deb(self, request, destination, digest, package_name, version, architecture):
        self._journal(request, "verifying")
        with destination.open("rb") as artifact:
            actual = hashlib.sha256()
            for chunk in iter(lambda: artifact.read(1024 * 1024), b""):
                actual.update(chunk)
        if actual.hexdigest() != digest:
            raise StoreControlError("integrity_failed", "目录软件包 SHA256 校验失败。", 9)
        rc, metadata_output, _error = self._call((
            "dpkg-deb", "--field", str(destination), "Package", "Version", "Architecture",
            "Depends", "Pre-Depends",
        ), timeout=30)
        if rc != 0:
            raise StoreControlError("invalid_package", "目录软件包元数据无法读取。", 9)
        metadata = self._deb_metadata(metadata_output)
        if (metadata.get("package") != package_name or metadata.get("version") != version
                or metadata.get("architecture") != architecture):
            raise StoreControlError("identity_mismatch", "目录软件包身份与受信目录不一致。", 9)
        if self._has_legacy_spark_dependency("\n".join(metadata.get("dependencies") or [])):
            raise StoreControlError("legacy_dependency", "软件包依赖已退役运行时，已拒绝安装。", 9)
        self._journal(request, "awaiting_authorization")
        self._apt_install(request, str(destination), package=package_name, version=version)
        self._journal(request, "readback")
        state = self._installed(package_name)
        if (not state["installed"] or state["version"] != version
                or str(state.get("architecture") or "").strip().casefold() != architecture):
            raise StoreControlError("readback_failed", "软件操作结束，但版本或架构读回不一致。")
        return state

    def _is_protected(self, package):
        if package in PROTECTED_PACKAGES or package.startswith(("linux-image-", "grub-")):
            return True
        rc, output, _error = self._call(("apt-cache", "show", package), timeout=15)
        return rc == 0 and bool(re.search(
            r"^(?:Essential:\s*yes|Priority:\s*required)\s*$", output,
            re.IGNORECASE | re.MULTILINE,
        ))

    def _installed(self, package):
        rc, output, _error = self._call((
            "dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}",
            package,
        ), timeout=15)
        fields = (output or "").strip().split("\t")
        status = fields[0].strip() if rc == 0 and len(fields) == 3 else ""
        result = {
            "installed": status in ("ii", "hi"),
            "version": fields[1].strip() if len(fields) == 3 else None,
            "architecture": fields[2].strip() if len(fields) == 3 else None,
        }
        # Existing success and absence receipts have exactly three fields.
        if re.fullmatch(r"[uihrp]([HUFtW]|[ncHUFtWi]R)", status):
            result["pending"] = True
        return result

    def _removal_target(self, request, item):
        package = item["package_name"]
        local = item.get("installation_mode") == "user-provided" and request.provider == "vendor-official"
        if package == "wps-office" and (request.app_id != "wps" or not local):
            raise StoreControlError("protected_package", "请从“已安装”的 WPS 条目检查卸载。")
        if not local:
            return
        version = request.expected_version
        current = self._installed(package)
        if (not isinstance(version, str) or not version or not current["installed"]
                or current["version"] != version or current["architecture"] not in ("amd64", "all")
                or (package == "wps-office" and
                    (version != "12.1.2.30327.AK.preread.sw" or current["architecture"] != "amd64"))):
            raise StoreControlError("candidate_changed", "应用版本已变化或未完成卸载检查。请刷新“已安装”后重试。")

    @staticmethod
    def _office_helper():
        base = pathlib.Path(__file__).resolve().parent
        path = (base if base.name == "assets" else pathlib.Path("/usr/local/lib/ming-os")) / "ming_wps_maintenance.py"
        if not path.is_file() or path.resolve() != path:
            raise StoreControlError("runtime_missing", "缺少 WPS 卸载保护组件，未提交卸载。")
        spec = importlib.util.spec_from_file_location("ming_wps_maintenance", path)
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        return helper

    def _remove_with_home_protection(self):
        helper = self._office_helper()
        try:
            boundary = helper.host_boundary()
        except (OSError, ValueError, helper.Refused):
            raise StoreControlError("protected_package", "WPS 资料目录无法安全隔离，未提交卸载。") from None
        rc, output, _ = self._call(helper.service_command(check_only=False), timeout=None)
        try:
            unchanged = helper.host_boundary() == boundary
        except (OSError, ValueError, helper.Refused):
            unchanged = False
        if not unchanged:
            raise StoreControlError("readback_failed", "WPS 资料目录在操作期间发生变化。请先检查应用和软件包状态。")
        if rc or output.strip() != "wps-removal-verified":
            reason = {
                "wps-removal-unverified-namespace": "个人目录或进程隔离不可用，未卸载 WPS。",
                "wps-removal-unverified-database": "无法锁定软件包数据库，请等待其他安装完成。",
                "wps-removal-unverified-identity": "版本、卸载脚本或本机授权资料未通过保护检查，未卸载 WPS。",
                "wps-removal-unverified-simulation": "卸载计划未通过单包检查，请先在铭卫中检查软件包。",
                "wps-removal-unverified-removal-readonly": "WPS 卸载时遇到只读目录。请先用铭卫检查软件包，不要重复卸载。",
                "wps-removal-unverified-removal-busy": "WPS 卸载时资源正被占用。请先用铭卫检查软件包。",
                "wps-removal-unverified-removal-denied": "WPS 卸载时权限受限。请先用铭卫检查软件包。",
                "wps-removal-unverified-removal-space": "WPS 卸载时磁盘空间不足。请先用铭卫检查软件包。",
                "wps-removal-unverified-removal-missing": "WPS 卸载时缺少文件或组件。请先用铭卫检查软件包。",
                "wps-removal-unverified-removal-prerm": "WPS 卸载准备脚本未完成。请先用铭卫检查软件包。",
                "wps-removal-unverified-removal-postrm": "WPS 卸载收尾脚本未完成。请先用铭卫检查软件包。",
                "wps-removal-unverified-removal-dependencies": "WPS 卸载时存在依赖冲突。请先用铭卫检查软件包。",
            }.get(output.strip(), "无法确认 WPS 的保护性卸载结果。请先用铭卫检查软件包。")
            raise StoreControlError("readback_failed", reason)

    def _verify_removed(self, package):
        # A failed query for a single name cannot distinguish absence from a
        # database error. Require a complete readback. Keep residual configs.
        rc, raw, _ = self._call(("dpkg-query", "-W", "-f=${Package}\t${db:Status-Abbrev}\n"), timeout=20)
        rows = [line.split("\t") for line in (raw or "").splitlines()]
        if (rc or not rows or any(len(row) != 2 for row in rows)
                or not any(name == "dpkg" and state.strip() in ("ii", "hi") for name, state in rows)):
            raise StoreControlError("readback_failed", "无法读回软件包清单，请检查软件包状态。")
        for name, status in rows:
            if name == package and status.strip() not in ("rc", "pc", "un", "pn", "rn"):
                raise StoreControlError("readback_failed", "卸载尚未完成，请在铭卫中检查软件包状态。")
        return {"installed": False, "version": None, "architecture": None}

    def _refresh_desktop(self, uid, user_name):
        checks = {}
        for name, command in (
            ("desktop_database", ("update-desktop-database", "/usr/share/applications")),
            ("icon_cache", ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor")),
        ):
            try:
                rc, _output, _error = self._call(command, timeout=60)
                checks[name] = rc == 0
            except StoreControlError:
                checks[name] = False
        # Ming Shell rescans .desktop entries each time the launcher opens.
        if pathlib.Path("/usr/bin/ming-shell").is_file():
            return checks
        runtime = pathlib.Path("/run/user") / str(uid)
        checks["desktop_shell"] = False
        if runtime.is_dir():
            rc, _output, _error = self._call((
                "runuser", "-u", user_name, "--", "env",
                "XDG_RUNTIME_DIR=" + str(runtime),
                "/usr/local/bin/ming-phone-desktop", "--sync",
            ), timeout=45)
            checks["desktop_shell"] = rc == 0
            rc, _output, _error = self._call((
                "runuser", "-u", user_name, "--", "env",
                "XDG_RUNTIME_DIR=" + str(runtime),
                "/usr/local/sbin/ming-refresh-dock-launchers", user_name,
            ), timeout=45)
            checks["dock_launchers"] = rc == 0
        else:
            checks["dock_launchers"] = False
        return checks

    @staticmethod
    def _apt_error(stderr):
        detail = (stderr or "").casefold()
        if any(part in detail for part in ("no space left", "not enough free space", "insufficient space")):
            return "insufficient_space", "磁盘空间不足，请清理空间后重试。"
        if "packages need to be removed" in detail or "removals" in detail:
            return "dependency_failed", "安装会移除其他软件，已停止。请检查软件源和依赖。"
        if "could not get lock" in detail or "unable to acquire" in detail:
            return "dpkg_lock", "软件管理器正忙，请稍后重试。"
        if "temporary failure resolving" in detail or "failed to fetch" in detail:
            return "network_failed", "下载失败，请检查网络或稍后重试。"
        if "unmet dependencies" in detail or "dependency problems" in detail:
            return "dependency_failed", "软件依赖无法满足。"
        return "install_failed", "软件操作失败，请查看商店日志。"

    @contextmanager
    def _claim_request(self, uid, request_id):
        try:
            self.claim_base.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = self.claim_base.stat()
            if (not stat.S_ISDIR(info.st_mode) or (
                    os.name != "nt" and (
                        info.st_uid != 0 or stat.S_IMODE(info.st_mode) & 0o077
                    ))):
                raise StoreControlError(
                    "runtime_untrusted", "商店请求锁目录不可信。", 2)
            nofollow = os.O_NOFOLLOW if hasattr(os, "O_NOFOLLOW") else 0
            claim = self.claim_base / (str(uid) + "-" + request_id + ".lock")
            descriptor = os.open(
                claim,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
                0o600,
            )
            os.close(descriptor)
        except FileExistsError as exc:
            raise StoreControlError(
                "request_in_progress", "该软件操作正在处理中，请勿重复提交。", 2
            ) from exc
        except StoreControlError:
            raise
        except OSError as exc:
            raise StoreControlError(
                "runtime_missing", "无法建立安全的软件操作锁。", 2
            ) from exc
        try:
            yield
        finally:
            _unlink_if_exists(claim)

    def _execute_request(self, uid, account, action, request_id):
        _claimed_path, request = self._load_request(uid, action, request_id)
        self._journal(request, "resolving")
        if request.provider == "spark-public" and action in ("install", "update"):
            policy = self._spark_policy()
            if not policy.get("installation_enabled"):
                raise StoreControlError(
                    "installation_disabled",
                    str(policy.get("installation_disabled_reason")
                        or "星火公开目录当前仅供浏览，不能安装。"), 9)
        provider = self._provider(request)
        if (request.provider == "spark-public"
                and action in ("install", "update")
                and hasattr(provider, "refresh_catalog")):
            try:
                provider.refresh_catalog()
            except Exception as exc:
                raise StoreControlError(
                    "network_failed", "星火目录无法刷新并验证签名，请检查网络后重试。", 9
                ) from exc
            if (getattr(provider, "catalog_state", "unavailable") != "ready"
                    or getattr(provider, "cache_trusted", False) is not True):
                raise StoreControlError(
                    "provider_unavailable",
                    "星火安装必须在本轮联网刷新并完成签名校验后进行。", 9)
        item = provider.get(request.app_id)
        if item.get("installation_mode")=="website":
            raise StoreControlError("provider_unavailable", "官方网页不支持软件包操作。", 9)
        if request.provider == "wine-official":
            raise StoreControlError(
                "toolbox_required",
                "Wine 应用必须由 Ming 工具箱下载、校验和安装，商店不会直接执行 Windows 安装文件。",
                9,
            )
        package = item["package_name"]
        if not self.core.SAFE_PACKAGE.fullmatch(str(package)):
            raise StoreControlError("provider_unavailable", "软件包名称无效。", 9)
        if action == "remove" and (
                bool(item.get("protected")) or self._is_protected(package)):
            raise StoreControlError("protected_package", "该软件是系统核心组件，不能卸载。", 8)

        if action in ("install", "update"):
            if package == "wps-office":
                raise StoreControlError("maintenance_hold", "请从 WPS 官方条目核对文件并确认本地安装。", 9)
            if min(shutil.disk_usage("/").free, shutil.disk_usage("/var").free) < 64 * 1024**2:
                raise StoreControlError("insufficient_space", "可用空间不足 64 MiB，请清理后重试。")
            if self._legacy_package_name(package):
                raise StoreControlError(
                    "legacy_dependency",
                    "该软件包属于已退役的 Spark/APM/ACE 运行时，已拒绝安装。", 9)
            if str(item.get("install_method") or "") == "spark-wine-deb":
                raise StoreControlError(
                    "toolbox_required",
                    "该星火 Wine 软件需要兼容声明/工具箱，不能通过普通 APT 安装。", 9)
            resolved = provider.resolve(request.app_id)
            version = resolved.get("resolved_version") or resolved.get("version")
            if request.expected_version and request.expected_version != version:
                raise StoreControlError("candidate_changed", "软件版本已变化，请刷新页面后重试。", 9)
            if (request.provider == "vendor-official" and
                    request.app_id in set(self.core.PUBLISHER_DEB_PINS) | set(self.core.BRAND_DEB_PINS)):
                installed = self._installed(package)
                if installed.get("installed"):
                    if (installed.get("architecture") != "amd64" or action != "update"
                            or self._call(("dpkg", "--compare-versions", str(version), "gt",
                                           str(installed["version"])), timeout=10)[0]):
                        raise StoreControlError("candidate_not_newer", "未找到可安全升级的同架构发行包。请刷新软件状态。", 9)
                elif action == "update":
                    raise StoreControlError("candidate_changed", "应用已卸载，请刷新软件状态。", 9)
            if action == "update" and request.provider == "debian-apt" and item.get("origin") == "debian-main":
                previous = self._installed(package)
                newer = previous["installed"] and self._call((
                    "dpkg", "--compare-versions", str(version), "gt", str(previous["version"]),
                ), timeout=10)[0] == 0
                if not newer:
                    raise StoreControlError("candidate_not_newer", "当前已没有更高版本，请刷新软件状态。", 9)
            archive_size = resolved.get("download_size")
            installed_size = resolved.get("installed_size")
            needed = sum(size for size in (archive_size, installed_size)
                         if type(size) is int and size > 0)
            if needed and min(shutil.disk_usage("/").free, shutil.disk_usage("/var").free) < needed + 64 * 1024**2:
                raise StoreControlError("insufficient_space", "安装所需空间不足，请释放磁盘空间后重试。")
            if request.provider == "spark-public":
                state = self._spark_install(request, item, resolved, action)
            elif request.provider in ("ming-official", "vendor-official") and not resolved.get("requires_user_artifact"):
                state = self._official_install(request, item, resolved, action)
            else:
                target = resolved.get("apt_target")
                if not target:
                    raise StoreControlError("provider_unavailable", "该来源尚未开放安装。", 9)
                rc, package_metadata, _metadata_error = self._call(
                    ("apt-cache", "show", package), timeout=15)
                if rc == 0 and self._has_legacy_spark_dependency(package_metadata):
                    raise StoreControlError(
                        "legacy_dependency",
                        "该软件包依赖已退役的 Spark/APM/ACE 运行时，已拒绝安装。", 9)
                self._journal(request, "awaiting_authorization")
                self._apt_install(request, target)
                self._journal(request, "readback")
                state = self._installed(package)
                expected_architecture = str(
                    resolved.get("resolved_architecture")
                    or (resolved.get("identity") or {}).get("architecture")
                    or ""
                ).strip().casefold()
                actual_architecture = str(state.get("architecture") or "").strip().casefold()
                if (not state["installed"] or state["version"] != version
                        or (expected_architecture and actual_architecture != expected_architecture
                            and actual_architecture != "all")):
                    raise StoreControlError("readback_failed", "软件操作结束，但版本读回不一致。")
        elif action == "remove":
            self._removal_target(request, item)
            self._journal(request, "awaiting_authorization")
            rc, plan, error = self._call((
                "apt-get", "-s", "--no-auto-remove", "remove", package), timeout=45)
            if rc:
                raise StoreControlError(*self._apt_error(error))
            removals = {entry.split(":")[0] for entry in re.findall(r"^Remv\s+(\S+)", plan, re.M)}
            if (removals != {package} or len(re.findall(r"^Remv\s", plan, re.M)) != 1
                    or re.search(r"^(?:Inst|Conf|Purg)\s", plan, re.M)):
                raise StoreControlError("protected_package", "卸载会影响其他软件或目标已改变，已停止。")
            if self.runner is default_runner:
                policy = self.core.install_review()
                try:
                    policy.ensure_client_closed(package)
                except policy.Refused as error:
                    raise StoreControlError(error.code, str(error)) from error
            self._removal_target(request, item)
            self._journal(request, "installing")
            if package == "wps-office":
                self._remove_with_home_protection()
            else:
                rc, _output, error = self._call((
                    "apt-get", "-y", "-o", "Dpkg::Use-Pty=0",
                    "remove", "--no-auto-remove", package,
                ), timeout=None)
                if rc != 0:
                    state, message = self._apt_error(error)
                    raise StoreControlError(state, message)
            self._journal(request, "readback")
            state = self._verify_removed(package)
        else:
            self._journal(request, "awaiting_authorization")
            self._journal(request, "installing")
            rc, _output, error = self._call((
                "apt-get", "update", "--error-on=any", "-o", "Acquire::Retries=3",
                "-o", "Acquire::AllowInsecureRepositories=false",
                "-o", "Acquire::AllowDowngradeToInsecureRepositories=false",
            ), timeout=300)
            if rc != 0:
                state, message = self._apt_error(error)
                raise StoreControlError(state, message)
            self._journal(request, "readback")
            state = self._installed(package)

        self._journal(request, "refreshing")
        refresh = self._refresh_desktop(uid, account.pw_name)
        failed = sorted(name for name, ready in refresh.items() if not ready)
        if failed:
            self._journal(request, "refresh_warning", ",".join(failed))
            return {
                "ok": True, "state": "refresh_warning", "installed_state": state,
                "provider": request.provider, "app_id": request.app_id,
                "message": "软件操作已完成，但桌面入口刷新失败。可在商店中安全重试刷新。",
                "refresh_failed": failed,
            }
        self._journal(request, "succeeded")
        return {
            "ok": True, "state": "succeeded", "installed_state": state,
            "provider": request.provider, "app_id": request.app_id,
            "message": "软件操作已完成。", "refresh_failed": [],
        }

    def execute(self, action, request_id):
        if self.euid_getter() != 0:
            raise StoreControlError("permission_denied", "此操作需要管理员授权。", 3)
        if self._live_mode():
            raise StoreControlError(
                "live_blocked",
                "Live 模式只能浏览。请先安装系统并完成账户设置。", 7,
            )
        uid, account = self._caller()
        with self._claim_request(uid, request_id):
            return self._execute_request(uid, account, action, request_id)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ming-store-control")
    parser.add_argument("action", choices=ALLOWED_ACTIONS)
    parser.add_argument("request_id")
    args = parser.parse_args(argv)
    control = StoreControl()
    if stat.S_ISFIFO(os.fstat(0).st_mode) and select.select([0], [], [], 0)[0]:
        mode = os.read(0, 1)
        control.supports_review = mode == b"2"
        control.streaming = mode in (b"1", b"2")
    try:
        result = control.execute(args.action, args.request_id)
    except StoreControlError as exc:
        result = {"ok": False, "state": exc.state, "message": str(exc)}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return exc.exit_code
    except Exception as exc:
        result = {"ok": False, "state": "failed", "message": "商店操作失败：%s" % exc}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
