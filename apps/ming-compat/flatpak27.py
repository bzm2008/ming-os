"""Per-user Flatpak installation and management through Debian's libflatpak.

The input file supplies an application identity, never a new repository or a
command to execute. A standalone bundle is an explicit local trust decision.
"""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import configparser
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from urllib.parse import urlsplit

from packages import Problem, check, stamp

MAX_METADATA = 64 * 1024
MAX_PERMISSION_TEXT = 8192
COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\Z")
APP_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*){2,}\Z")
COMMIT = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Review:
    name: str
    description: str
    route: str
    digest: str
    ref: str = ""
    commit: str = ""
    metadata: tuple = ()
    runtime: str = ""
    runtime_commit: str = ""
    remote: str = ""
    url: str = ""


def backend():
    if not os.getuid() or os.getuid() != os.geteuid():
        raise Problem("Flatpak 安装只能由当前普通账户使用。")
    try:
        import gi
        gi.require_version("Flatpak", "1.0")
        from gi.repository import Flatpak, Gio, GLib
    except (ImportError, ValueError) as exc:
        raise Problem("系统缺少 Flatpak 组件，请通过系统更新安装支持组件。") from exc
    return Flatpak, Gio, GLib


@contextmanager
def operation(seconds):
    """A bounded, cancellable libflatpak operation, with safe user-facing errors."""
    flatpak, gio, glib = backend()
    cancel = gio.Cancellable.new()
    timer = threading.Timer(seconds, cancel.cancel)
    timer.daemon = True
    timer.start()
    try:
        user = flatpak.Installation.new_user(cancel)
        user.set_no_interaction(True)
        yield flatpak, gio, user, cancel
    except glib.Error as exc:
        if cancel.is_cancelled():
            raise Problem("Flatpak 操作超时。请检查网络、文件及剩余空间，然后重试。") from exc
        raise Problem("Flatpak 未完成操作。请检查可信软件源、运行环境、签名及磁盘空间。") from exc
    finally:
        timer.cancel()


@contextmanager
def frozen_file(file, private_copy=False):
    """Hash the opened regular file; installations read a private verified copy."""
    file = Path(file)
    before = stamp(file.lstat())
    with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if stamp(os.fstat(stream.fileno())) != before:
            raise Problem("软件包文件已变化。")
        with tempfile.TemporaryDirectory(prefix="ming-flatpak-") if private_copy else nullcontext() as folder:
            digest = hashlib.sha256()
            if folder:
                path = Path(folder) / "application.flatpak"
                if shutil.disk_usage(folder).free < before[2]:
                    raise Problem("没有足够的空间安全复制这个 Flatpak 软件包。")
                with path.open("xb") as output:
                    os.chmod(path, 0o600)
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                        output.write(block)
            else:
                path = Path("/proc/self/fd") / str(stream.fileno())
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            if stamp(os.fstat(stream.fileno())) != before or stamp(file.lstat()) != before:
                raise Problem("软件包文件已变化。")
            stream.seek(0)
            if private_copy:
                with path.open("rb") as reviewed:
                    yield path, reviewed, digest.hexdigest()
            else:
                yield path, stream, digest.hexdigest()
                if stamp(os.fstat(stream.fileno())) != before or stamp(file.lstat()) != before:
                    raise Problem("软件包文件已变化，请重新检查。")


def parse_ini(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not data or len(data) > MAX_METADATA:
        raise Problem("Flatpak 元数据为空或超出大小限制。")
    parser = configparser.ConfigParser(interpolation=None, delimiters=("=",), strict=True)
    parser.optionxform = str
    try:
        parser.read_string(data.decode("utf-8"))
    except (ValueError, UnicodeError, configparser.Error) as exc:
        raise Problem("Flatpak 元数据格式无效。") from exc
    if parser.defaults():
        raise Problem("Flatpak 元数据包含不支持的默认字段。")
    return parser


def validated_ref(ref, kind="app"):
    parts = ref.split("/")
    if (len(parts) != 4 or parts[0] != kind or len(parts[1]) > 255 or not APP_ID.fullmatch(parts[1])
            or not all(COMPONENT.fullmatch(value) for value in parts[2:])):
        raise Problem("Flatpak 应用 ID、架构或分支无效。")
    return parts[1:]


def read_ref_file(data, default_arch):
    ini = parse_ini(data)
    if ini.sections() != ["Flatpak Ref"]:
        raise Problem("这不是标准 Flatpak 应用引用文件。")
    group = ini["Flatpak Ref"]
    if group.get("Version", "1") != "1" or group.get("IsRuntime", "false").lower() != "false":
        raise Problem("当前只支持 Flatpak 应用引用版本 1。")
    arch = group.get("Arch", default_arch)
    ref = "app/{}/{}/{}".format(group.get("Name", ""), arch, group.get("Branch", "master"))
    validated_ref(ref)
    url = group.get("Url", "")
    if not source_url(url):
        raise Problem("Flatpak 软件源地址无效或不受支持。")
    # GPGKey, RuntimeRepo and SuggestRemoteName are deliberately never imported or fetched.
    return ref, url


def source_url(url):
    if not url or any(not c.isprintable() or c.isspace() for c in url):
        return False
    try:
        parsed = urlsplit(url)
        if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment:
            return False
        if parsed.scheme == "https" and parsed.hostname:
            return True
        return parsed.scheme == "file" and not parsed.netloc and parsed.path.startswith("/")
    except ValueError:
        return False


def metadata_tuple(data, ref):
    """Validate and canonicalize the complete reviewed metadata, including permissions."""
    ini = parse_ini(data)
    app_id, arch, _branch = validated_ref(ref)
    if not ini.has_section("Application") or ini["Application"].get("name") != app_id:
        raise Problem("Flatpak 应用身份与软件包不一致。")
    app = ini["Application"]
    runtime = "runtime/" + app.get("runtime", "")
    _, runtime_arch, _ = validated_ref(runtime, "runtime")
    if runtime_arch != arch or not app.get("command"):
        raise Problem("Flatpak 运行时架构或程序入口无效。")
    fields = tuple(sorted((section, key, value) for section in ini.sections()
                          for key, value in ini[section].items()))
    # Control and formatting characters must not conceal the actual grants in the GUI.
    if any(not all(c.isprintable() for c in part) for entry in fields for part in entry):
        raise Problem("Flatpak 元数据存在不可安全显示的字符。")
    return fields, runtime


def permissions(metadata):
    lines = ["{} / {} = {}".format(*entry) for entry in metadata]
    summary = "\n".join(lines) or "应用元数据未声明额外权限。"
    if len(summary) > MAX_PERMISSION_TEXT:
        raise Problem("Flatpak 权限清单过长，无法在此次安装中完整显示。")
    return ("应用声明的沙盒权限（Context 的 shared/network 可联网，filesystems 可访问文件，"
            "sockets/devices 及总线策略可接触桌面或设备）：\n" + summary +
            "\n系统或用户已有的 Flatpak 权限覆盖和桌面门户授权也可能影响实际访问范围。")


def remote_allowed(remote):
    return (not remote.get_disabled() and remote.get_gpg_verify()
            and source_url(remote.get_url()))


def find_remote(user, cancel, url=None, name=None):
    matches = [remote for remote in user.list_remotes(cancel) if remote_allowed(remote)
               and (name is None or remote.get_name() == name)
               and (url is None or remote.get_url() == url)]
    return matches[0] if len(matches) == 1 else None


def lookup(user, flatpak, cancel, ref):
    kind = flatpak.RefKind.APP if ref.startswith("app/") else flatpak.RefKind.RUNTIME
    return next((item for item in user.list_installed_refs_by_kind(kind, cancel)
                 if item.format_ref() == ref), None)


def installed_runtime(flatpak, user, cancel, runtime):
    item = lookup(user, flatpak, cancel, runtime)
    if item is not None:
        return item
    for system in flatpak.get_system_installations(cancel):
        item = lookup(system, flatpak, cancel, runtime)
        if item is not None:
            return item
    return None


def already_installed(flatpak, user, cancel, ref):
    app_id, _, _ = validated_ref(ref)
    return any(item.get_name() == app_id for item in user.list_installed_refs_by_kind(flatpak.RefKind.APP, cancel))


def fetch_remote(flatpak, user, cancel, ref, remote):
    app_id, arch, branch = validated_ref(ref)
    result = user.fetch_remote_ref_sync(remote.get_name(), flatpak.RefKind.APP, app_id, arch, branch, cancel)
    if result is None or result.format_ref() != ref:
        raise Problem("可信软件源没有找到此应用的指定分支。")
    return result


def application_review(flatpak, user, cancel, ref, commit, metadata, digest, remote=None):
    app_id, arch, branch = validated_ref(ref)
    if not COMMIT.fullmatch(commit or ""):
        raise Problem("Flatpak 软件包缺少有效的版本提交标识。")
    fields, runtime = metadata_tuple(metadata, ref)
    name = app_id + " · " + branch
    if arch != flatpak.get_default_arch():
        return Review(name, "架构 " + arch + " 与本机原生架构不匹配。", "store", digest)
    dep = installed_runtime(flatpak, user, cancel, runtime)
    if dep is None:
        return Review(name, "需要预先安装运行时 " + runtime + "。当前无法确认依赖；请检查可信软件源。", "store", digest)
    if not COMMIT.fullmatch(dep.get_commit() or ""):
        raise Problem("无法核实已经安装的 Flatpak 运行时版本。")
    trust = ("已配置并启用 GPG 验证的用户软件源 " + remote.get_name() + "（" + remote.get_url() + "）。"
             "安装时由 Flatpak 检查签名；本文件中的密钥和 RuntimeRepo 不会导入。" if remote else
             "独立本地包。未通过独立可信发布者密钥验证；文件 SHA256 只能核对内容，"
             "请确认下载来源。Flatpak 内嵌密钥即使存在也不构成独立发布者认证。")
    description = ("应用分支（发布版本可能未提供） " + branch + " · " + arch + "\n提交 " + commit +
                   "\n已安装运行时 " + runtime + "\n运行时提交 " + dep.get_commit() + "\n" + trust +
                   "\n" + permissions(fields))
    return Review(name, description, "flatpak", digest, ref, commit, fields, runtime, dep.get_commit(),
                  remote.get_name() if remote else "", remote.get_url() if remote else "")


def read_review(flatpak, gio, user, cancel, path, stream, digest, kind):
    if kind == "flatpakref":
        ref, url = read_ref_file(stream.read(MAX_METADATA + 1), flatpak.get_default_arch())
        app_id, arch, branch = validated_ref(ref)
        if arch != flatpak.get_default_arch():
            return Review(app_id, "本文件指定的架构与本机不匹配。", "store", digest)
        remote = find_remote(user, cancel, url=url)
        if remote is None:
            return Review(app_id, "没有唯一匹配且已启用 GPG 验证的用户软件源。不会从引用文件自动信任新源。", "store", digest)
        remote_ref = fetch_remote(flatpak, user, cancel, ref, remote)
        metadata = remote_ref.get_metadata()
        result = application_review(flatpak, user, cancel, ref, remote_ref.get_commit(),
                                    metadata.get_data() if metadata else b"", digest, remote)
    elif kind == "flatpak":
        bundle = flatpak.BundleRef.new(gio.File.new_for_path(str(path)))
        ref = bundle.format_ref()
        app_id, _, branch = validated_ref(ref)
        if bundle.get_origin() or bundle.get_runtime_repo_url() or bundle.get_collection_id():
            return Review(app_id, "本地包含有自动配置软件源的信息。请使用已经信任的软件源提供的应用引用。", "store", digest)
        metadata = bundle.get_metadata()
        result = application_review(flatpak, user, cancel, ref, bundle.get_commit(),
                                    metadata.get_data() if metadata else b"", digest)
    else:
        raise Problem("无法识别 Flatpak 文件种类。")
    if already_installed(flatpak, user, cancel, ref):
        return Review(result.name, "此应用 ID 已存在。请在已安装应用列表中管理版本。", "store", digest)
    return result


def inspect_ref(file, kind):
    with operation(35) as (flatpak, gio, user, cancel), frozen_file(file) as (path, stream, digest):
        result = read_review(flatpak, gio, user, cancel, path, stream, digest, kind)
        return result.name, result.description, result.route, result.digest


def transaction(flatpak, user, cancel, offline=False):
    tx = flatpak.Transaction.new_for_installation(user, cancel)
    tx.set_no_interaction(True)
    tx.set_disable_dependencies(True)
    tx.set_disable_related(True)
    tx.set_no_pull(offline)
    tx.connect("add-new-remote", lambda *_: False)
    tx.connect("end-of-lifed-with-rebase", lambda *_: False)
    tx.connect("install-authenticator", lambda *_: None)
    return tx


def checked_transaction(flatpak, user, cancel, tx, result, operation_type, expected_old=None):
    approved = False

    def ready(current):
        nonlocal approved
        try:
            ops = current.get_operations()
            if len(ops) != 1:
                return False
            op = ops[0]
            if op.get_ref() != result.ref or op.get_commit() != result.commit or op.get_operation_type() != operation_type:
                return False
            if user.drop_caches(cancel) is False:
                return False
            if expected_old is None:
                if already_installed(flatpak, user, cancel, result.ref):
                    return False
            else:
                old = lookup(user, flatpak, cancel, result.ref)
                if old is None or old.get_commit() != expected_old:
                    return False
            if operation_type == flatpak.TransactionOperationType.INSTALL_BUNDLE:
                # libflatpak records a local bundle as an origin with an empty URL.
                # Never let a standalone bundle install against a configured source.
                if op.get_bundle_path() is None or user.get_remote_by_name(op.get_remote(), cancel).get_url():
                    return False
            elif operation_type != flatpak.TransactionOperationType.UNINSTALL:
                remote = find_remote(user, cancel, url=result.url, name=result.remote)
                if op.get_bundle_path() is not None or remote is None or op.get_remote() != result.remote:
                    return False
            if operation_type != flatpak.TransactionOperationType.UNINSTALL:
                runtime = installed_runtime(flatpak, user, cancel, result.runtime)
                if runtime is None or runtime.get_commit() != result.runtime_commit:
                    return False
                metadata = op.get_metadata()
                if metadata is None or metadata_tuple(metadata.to_data()[0], result.ref)[0] != result.metadata:
                    return False
            approved = True
            return True
        except Exception:
            # GI signal exceptions are otherwise logged and ignored by the bindings.
            return False

    tx.connect("ready", ready)
    if not tx.run(cancel) or not approved:
        raise Problem("Flatpak 计划发生变化，操作已停止。请重新检查后确认。")


def install_ref(plan):
    check(plan)
    if plan.route != "flatpak" or plan.kind not in ("flatpak", "flatpakref"):
        raise Problem("此软件包没有可以确认的 Flatpak 安装计划。")
    with operation(720) as (flatpak, gio, user, cancel), frozen_file(plan.file, private_copy=True) as (path, stream, digest):
        result = read_review(flatpak, gio, user, cancel, path, stream, digest, plan.kind)
        if (result.name, result.description, result.route, result.digest) != (plan.name, plan.description, plan.route, plan.digest):
            raise Problem("Flatpak 文件、软件源版本或权限已变化，请重新查看。")
        check(plan)
        bundle = plan.kind == "flatpak"
        tx = transaction(flatpak, user, cancel, offline=bundle)
        if bundle:
            tx.add_install_bundle(gio.File.new_for_path(str(path)), None)
            kind = flatpak.TransactionOperationType.INSTALL_BUNDLE
        else:
            tx.add_install(result.remote, result.ref, None)
            kind = flatpak.TransactionOperationType.INSTALL
        checked_transaction(flatpak, user, cancel, tx, result, kind)
        user.drop_caches(cancel)
        return confirmed_record(flatpak, user, cancel, result.ref, result.commit)


def app_record(item, user, cancel):
    ref = item.format_ref()
    app_id, arch, branch = validated_ref(ref)
    origin = item.get_origin() or ""
    remote = find_remote(user, cancel, name=origin) if origin else None
    return {"ok": True, "name": item.get_appdata_name() or app_id, "app_id": app_id,
            "ref": ref, "arch": arch, "branch": branch, "commit": item.get_commit(),
            "version": item.get_appdata_version() or branch, "origin": origin,
            "can_update": remote is not None, "type": "flatpak"}


def confirmed_record(flatpak, user, cancel, ref, commit):
    validated_ref(ref)
    item = lookup(user, flatpak, cancel, ref)
    if item is None or item.get_commit() != commit:
        raise Problem("Flatpak 安装状态与确认的版本不一致，请重新查看已安装应用。")
    return app_record(item, user, cancel)


def list_apps():
    """Return only applications installed for this account, with stable ref/commit."""
    with operation(20) as (flatpak, _gio, user, cancel):
        return [app_record(item, user, cancel) for item in user.list_installed_refs_by_kind(flatpak.RefKind.APP, cancel)]


def managed_inventory():
    """Read all installation scopes locally without loading any remote catalog."""
    _backend_flatpak, _gio, glib = backend()
    rows, unavailable = [], []
    with operation(4) as (flatpak, _gio, user, cancel):
        installations = [(user, "user")]
        try:
            installations.extend((system, "system") for system in flatpak.get_system_installations(cancel))
        except glib.Error:
            unavailable.append("系统 Flatpak")
        for installation, scope in installations:
            try:
                label = "系统 Flatpak" if scope == "system" else "个人 Flatpak"
                refs = installation.list_installed_refs_by_kind(flatpak.RefKind.APP, cancel)
                try:
                    remotes = [remote.get_name() for remote in installation.list_remotes(cancel)
                               if remote_allowed(remote)]
                    allowed = {name for name in remotes if remotes.count(name) == 1}
                except glib.Error:
                    allowed = set()
                    unavailable.append(label + " 来源")
                identifier = (installation.get_id() or "default") if scope == "system" else ""
                for item in refs:
                    ref = item.format_ref()
                    try:
                        validated_ref(ref)
                    except Problem:
                        unavailable.append(label)
                        continue
                    origin = item.get_origin() or ""
                    rows.append(dict(ref=ref, name=item.get_appdata_name(), origin=origin,
                                     can_update=origin in allowed, version=item.get_appdata_version() or "",
                                     installed_size=item.get_installed_size(), scope=scope,
                                     installation=identifier))
            except glib.Error:
                unavailable.append(label)
    return rows, sorted(set(unavailable))


def check_record(flatpak, user, cancel, item):
    ref = item["ref"]
    commit = item["commit"]
    current = confirmed_record(flatpak, user, cancel, ref, commit)
    if current["origin"] != item["origin"]:
        raise Problem("应用的软件源已变化，请重新打开应用管理。")
    return current


def launch_app(item):
    """Call only after the user explicitly chooses Open."""
    with operation(20) as (flatpak, _gio, user, cancel):
        current = check_record(flatpak, user, cancel, item)
        if not user.launch(current["app_id"], current["arch"], current["branch"], current["commit"], cancel):
            raise Problem("无法启动此 Flatpak 应用，请检查运行时环境。")
        return current


def remove_app(item):
    """Call only after removal confirmation; underlying app data is retained."""
    with operation(120) as (flatpak, _gio, user, cancel):
        current = check_record(flatpak, user, cancel, item)
        tx = transaction(flatpak, user, cancel, offline=True)
        tx.add_uninstall(current["ref"])
        reviewed = Review(current["name"], "", "flatpak", "", current["ref"], current["commit"])
        checked_transaction(flatpak, user, cancel, tx, reviewed, flatpak.TransactionOperationType.UNINSTALL,
                            expected_old=current["commit"])
        user.drop_caches(cancel)
        if lookup(user, flatpak, cancel, current["ref"]) is not None:
            raise Problem("应用尚未从当前账户移除。")
        return {"ok": True, "ref": current["ref"]}


def update_review(flatpak, user, cancel, item):
    current = check_record(flatpak, user, cancel, item)
    remote = find_remote(user, cancel, name=current["origin"])
    if remote is None:
        raise Problem("此应用没有可用的已信任签名更新源。")
    source = fetch_remote(flatpak, user, cancel, current["ref"], remote)
    metadata = source.get_metadata()
    review = application_review(flatpak, user, cancel, current["ref"], source.get_commit(),
                                metadata.get_data() if metadata else b"", "", remote)
    if review.route != "flatpak":
        raise Problem(review.description)
    return {"item": current, "name": review.name, "description": review.description,
            "commit": review.commit, "available": current["commit"] != review.commit}, review


def inspect_update(item):
    """Read-only review. The GUI must present description before offering update."""
    with operation(35) as (flatpak, _gio, user, cancel):
        return update_review(flatpak, user, cancel, item)[0]


def update_app(plan):
    """Apply an explicitly confirmed signed update to exactly the reviewed commit."""
    if not plan.get("available"):
        raise Problem("没有需要安装的 Flatpak 更新。")
    with operation(720) as (flatpak, _gio, user, cancel):
        actual, review = update_review(flatpak, user, cancel, plan["item"])
        if actual != plan:
            raise Problem("更新版本或权限已变化，请重新查看。")
        tx = transaction(flatpak, user, cancel)
        tx.add_update(review.ref, None, review.commit)
        checked_transaction(flatpak, user, cancel, tx, review, flatpak.TransactionOperationType.UPDATE,
                            expected_old=actual["item"]["commit"])
        user.drop_caches(cancel)
        return confirmed_record(flatpak, user, cancel, review.ref, review.commit)
