"""Ming Store's optional, publisher-reviewed Flatpak channel. Personal installations only."""
import base64
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.request

import flatpak27 as fp
from packages import Problem
from publisher_catalog27 import APPLICATIONS

URL = "https://dl.flathub.org/repo/"
REMOTE = "ming-flathub"
FINGERPRINT = "6E5C05D979C76DAF93C081354184DD4D907A7CAE"
KEY_SHA256 = "8bdc20abc4e19c0796460beb5bfe0e7aa4138716999e19c6f2dbdd78cc41aeaa"
SOURCE = f"个人软件源 Flathub · {URL}\nGPG 主密钥指纹 {FINGERPRINT}"
ARCH = "x86_64"


def catalog():
    return [dict(app) for app in APPLICATIONS]


def _require(condition, message="软件源、版本、权限或已安装状态已变化，请重新检查。"):
    if not condition:
        raise Problem(message)


def _entry(app_id):
    for item in APPLICATIONS:
        if item["app_id"] == app_id:
            return item
    raise Problem("应用不在已审查的发布者清单内。")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Problem("发布者验证地址发生重定向，已停止。")


def _fetch(url, limit):
    try:
        with urllib.request.build_opener(_NoRedirect()).open(url, timeout=15) as response:
            data = response.read(limit + 1)
            _require(response.status == 200 and response.url == url and 0 < len(data) <= limit)
            return data
    except OSError as exc:
        raise Problem("无法连接 Flathub 验证发布者。请检查网络后重试。") from exc


def _official_key():
    # Never pass a downloaded repository file to Flatpak. Pin the literal endpoint
    # and complete public-key packet; ignore all other fields.
    ini = fp.parse_ini(_fetch(URL + "flathub.flatpakrepo", 16384))
    _require(ini.get("Flatpak Repo", "Url", fallback="") == URL)
    key = base64.b64decode(ini.get("Flatpak Repo", "GPGKey", fallback=""), validate=True)
    _require(hashlib.sha256(key).hexdigest() == KEY_SHA256, "Flathub 公钥发生变化，需重新审查。")
    return key


def _verify_publisher(item):
    app_id = item["app_id"]
    body = _fetch("https://flathub.org/api/v2/appstream/" + app_id, 2**20)
    try:
        data = json.loads(body)
        meta = data["metadata"]
        prefix = "flathub::verification::"
        if meta[prefix + "method"] == "website":
            identity = meta[prefix + "website"]
        else:
            _require(meta[prefix + "method"] == "login_provider")
            identity = meta[prefix + "login_provider"] + "/" + meta[prefix + "login_name"]
        _require(data["type"] == "desktop-application" and data["id"] == app_id
                 and data["is_eol"] is False and meta[prefix + "verified"] is True
                 and identity == item["verified_by"] and data["developer_name"] == item["publisher"]
                 and data["is_free_license"] is True and data["project_license"] == item["license"]
                 and data["urls"]["homepage"] == item["homepage"]
                 and data["launchable"] == {"type": "desktop-id", "value": app_id + ".desktop"}
                 and data["bundle"]["value"] == f"app/{app_id}/{ARCH}/stable"
                 and data["bundle"]["runtime"] == item["runtime"] and data["bundle"]["type"] == "flatpak",
                 "发布者验证、许可或运行时与已审查记录不一致，已停止。")
    except (KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise Problem("无法核实 Flathub 发布者。") from exc


def _local_file(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022)
        data = stream.read(256 * 1024 + 1)
        _require(0 < len(data) <= 256 * 1024)
        return data


def _check_keyring(keyring):
    # OSTree imports OpenPGP packets, so the on-disk keyring need not have the
    # original export's byte layout. Inspect a copy with no personal GnuPG state.
    with tempfile.TemporaryDirectory(prefix="ming-source-") as tmp:
        path = Path(tmp) / "remote.gpg"
        path.write_bytes(keyring)
        proc = subprocess.run(["/usr/bin/gpg", "--no-options", "--homedir", tmp, "--no-autostart",
                               "--no-auto-check-trustdb", "--batch", "--no-default-keyring",
                               "--keyring", str(path), "--with-colons", "--fingerprint", "--list-keys"],
                              env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=8, check=True)
        records = [row.split(":") for row in proc.stdout.decode("utf-8", "replace").splitlines()]
        keys = [i for i, row in enumerate(records) if row[0] in ("pub", "sec")]
        _require(len(keys) == 1 and records[keys[0]][0] == "pub" and records[keys[0]][1] not in ("r", "e", "d", "i")
                 and records[keys[0] + 1][0] == "fpr" and records[keys[0] + 1][9] == FINGERPRINT,
                 "用户软件源没有唯一匹配的 Flathub 签名密钥。")


def _source(user, cancel):
    _require(user.get_is_user())
    remotes = user.list_remotes(cancel)
    matches = [r for r in remotes if r.get_url() == URL or r.get_name() == REMOTE]
    if not matches:
        return None
    _require(len(matches) == 1, "存在多个同地址或同名软件源，请先在个人软件源中检查。")
    remote = matches[0]
    name = remote.get_name()
    _require(remote.get_url() == URL and fp.COMPONENT.fullmatch(name) and fp.remote_allowed(remote),
             "现有软件源同名、停用或未启用签名检查，不会自动替换。")
    repo = Path(user.get_path().get_path()) / "repo"
    ini = configparser.ConfigParser(interpolation=None, strict=True, delimiters=("=",))
    ini.read_string(_local_file(repo / "config").decode("utf-8"))
    section = ini[f'remote "{name}"']
    _require(not ini.defaults() and section.get("url") == URL
             and all(section.get(k) == "true" for k in ("gpg-verify", "gpg-verify-summary"))
             and not any(k in section for k in ("gpgkeypath", "metalink", "mirrorlist", "contenturl",
                                                "tls-permissive", "proxy", "xa.authenticator-name")),
             "软件源必须启用索引和软件包双重签名检查，且不能覆盖验证或下载地址。")
    _check_keyring(_local_file(repo / (name + ".trustedkeys.gpg")))
    return remote


def _describe(ref):
    _require(ref.get_eol() is None and ref.get_eol_rebase() is None
             and fp.COMMIT.fullmatch(ref.get_commit() or ""), "缺少有效提交，或此版本已经停止维护。")
    download, size = ref.get_download_size(), ref.get_installed_size()
    _require(0 < download <= 2**33 and 0 < size <= 2**34, "缺少可确认的下载或安装大小。")
    return {"ref": ref.format_ref(), "commit": ref.get_commit(), "download": download, "size": size}


def _runtime_fields(data, ref):
    ini = fp.parse_ini(data)
    name, _, _ = fp.validated_ref(ref, "runtime")
    _require(ini.get("Runtime", "name", fallback="") == name and not ini.has_section("Application"))
    fields = tuple(sorted((s, k, v) for s in ini.sections() for k, v in ini[s].items()))
    _require(all(part.isprintable() for field in fields for part in field))
    return fields


def _summary(data):
    return (f'{data["ref"]}\n提交 {data["commit"]}\n'
            f'下载上限 {data["download"]:,} 字节 · 安装约 {data["size"]:,} 字节')


def _access_notice(fields):
    """Summarize the current transaction only. Always show full metadata below it."""
    context = {k: set(v.split(";")) for section, k, v in fields if section == "Context"}
    files = context.get("filesystems", set())
    sockets = context.get("sockets", set())
    paths = {entry.split(":")[0] for entry in files if entry and not entry.startswith("!")}
    notices = []
    if "all" in context.get("devices", set()):
        notices.append("允许直接访问设备。仅拒绝摄像头门户请求无法阻止全部直接访问。")
    if "host" in paths:
        notices.append("可访问较大范围的主机文件，包括个人目录。")
    elif "home" in paths:
        notices.append("可访问个人目录中的多类资料。")
    if {"/media", "/mnt", "/run/media"} & paths:
        notices.append("可访问挂载目录中的文件，可能涉及外接盘。")
    if paths and any(p and p.split(":")[0] in paths and not p.endswith(":ro") for p in files):
        notices.append("部分目录允许直接写入，无需逐个选择文件。")
    if "network" in context.get("shared", set()):
        notices.append("允许联网。")
    if "pulseaudio" in sockets:
        notices.append("可连接声音服务，可能涉及录音。")
    if {"x11", "fallback-x11"} & sockets:
        notices.append("在 X11 会话中，窗口与输入不能完全隔离。")
    return ("\n权限提醒\n" + "\n".join(notices) + "\n") if notices else ""


def _review(item, flatpak, user, cancel):
    _require(flatpak.get_default_arch() == ARCH, "目前仅审查了 x86_64 版本。")
    remote = _source(user, cancel)
    app_id = item["app_id"]
    base = {"app_id": app_id, "source": URL, "fingerprint": FINGERPRINT}
    if remote is None:
        return dict(base, action="source", remote=REMOTE, description=(
            f"{SOURCE}\n\n当前账户没有这个软件源。添加后将以 {REMOTE} 名称保存在个人 Flatpak 配置中，"
            "其他 Flatpak 工具也可使用该源。仅从上述地址取得固定公钥，不更改系统软件源。"
            "本次只添加源，不安装应用或运行时。后续仍需分别确认。"))
    _verify_publisher(item)
    name = remote.get_name()
    app_ref = f"app/{app_id}/{ARCH}/stable"
    current = fp.lookup(user, flatpak, cancel, app_ref)
    _require(not fp.already_installed(flatpak, user, cancel, app_ref) or
             (current and current.get_origin() == name), "已安装其他渠道或分支的同名应用，请在兼容中心管理。")
    source = fp.fetch_remote(flatpak, user, cancel, app_ref, remote)
    app = _describe(source)
    fields, runtime = fp.metadata_tuple(source.get_metadata().get_data(), app_ref)
    _require(runtime == "runtime/" + item["runtime"] and source.get_remote_name() == name)
    app["metadata"] = fields
    app["old"] = current.get_commit() if current else None
    base.update(remote=name, app=app, runtime=runtime)
    heading = (f'{SOURCE} · {name}\n{item["publisher"]} · {item["verified_by"]} · {item["license"]}\n'
               "Flathub 验证发布身份。索引由仓库签名，安装时由 Flatpak 验证提交签名。\n")
    heading += _access_notice(fields)
    dep = fp.installed_runtime(flatpak, user, cancel, runtime)
    if dep is None:
        dep_id, arch, branch = fp.validated_ref(runtime, "runtime")
        dep_ref = user.fetch_remote_ref_sync(name, flatpak.RefKind.RUNTIME, dep_id, arch, branch, cancel)
        _require(dep_ref.format_ref() == runtime and dep_ref.get_remote_name() == name)
        data = _describe(dep_ref)
        data["metadata"] = _runtime_fields(dep_ref.get_metadata().get_data(), runtime)
        return dict(base, action="runtime", target=data, description=(
            heading + "\n需要单独安装此共享运行时。它会保留供其他应用使用，不会自动安装其他依赖或启动应用。\n"
            + _summary(data) + "\n运行时元数据及权限\n" + fp.permissions(data["metadata"])
            + "\n\n之后需另行确认的应用\n" + _summary(app) + "\n" + fp.permissions(fields)))
    local_dep = fp.lookup(user, flatpak, cancel, runtime)
    _require(local_dep and dep.get_origin() == name and fp.COMMIT.fullmatch(dep.get_commit() or ""),
             "已有运行时来自其他位置，不能确认其签名来源。不会覆盖，请使用兼容中心管理。")
    action = "install" if not current else ("current" if app["old"] == app["commit"] else "update")
    return dict(base, action=action, target=app, runtime_commit=dep.get_commit(), description=(
        heading + "\n" + _summary(app) + "\n现有运行时 " + runtime + "\n运行时提交 " + dep.get_commit()
        + ("\n当前应用提交 " + app["old"] if current else "") + "\n" + fp.permissions(fields)))


def review(app_id):
    item = _entry(app_id)
    with fp.operation(60) as (flatpak, _, user, cancel):
        return _review(item, flatpak, user, cancel)


def _apply_transaction(plan, flatpak, user, cancel):
    target = plan["target"]
    runtime = plan["action"] == "runtime"
    old = target.get("old")
    action = flatpak.TransactionOperationType.UPDATE if old else flatpak.TransactionOperationType.INSTALL
    _require(shutil.disk_usage(user.get_path().get_path()).free > target["size"] + target["download"] + 256 * 1024**2,
             "个人存储空间不足，请先清理空间。")
    tx = fp.transaction(flatpak, user, cancel)
    if old:
        tx.add_update(target["ref"], None, target["commit"])
    else:
        tx.add_install(plan["remote"], target["ref"], None)
    checked = False

    def guard(transaction):
        nonlocal checked
        try:
            op, = transaction.get_operations()
            _require(user.drop_caches(cancel) is not False and _source(user, cancel).get_name() == plan["remote"])
            _require(op.get_remote() == plan["remote"] and op.get_bundle_path() is None
                     and op.get_operation_type() == action and op.get_ref() == target["ref"]
                     and op.get_commit() == target["commit"] and not op.get_requires_authentication()
                     and op.get_download_size() <= target["download"] and op.get_installed_size() <= target["size"])
            if runtime:
                _require(fp.installed_runtime(flatpak, user, cancel, target["ref"]) is None
                         and _runtime_fields(op.get_metadata().to_data()[0], target["ref"]) == target["metadata"])
            else:
                installed = fp.lookup(user, flatpak, cancel, target["ref"])
                dep = fp.lookup(user, flatpak, cancel, plan["runtime"])
                _require(dep and dep.get_origin() == plan["remote"] and dep.get_commit() == plan["runtime_commit"])
                _require((not old and installed is None) or (old and installed and installed.get_origin() == plan["remote"]
                                                            and installed.get_commit() == old))
            checked = True
            return True
        except Exception:
            return False

    tx.connect("ready-pre-auth", guard)
    tx.connect("ready", guard)
    if runtime:
        _require(tx.run(cancel) and checked)
    else:
        approved = fp.Review(plan["app_id"], plan["description"], "flatpak", "", target["ref"], target["commit"],
                             target["metadata"], plan["runtime"], plan["runtime_commit"], plan["remote"], URL)
        fp.checked_transaction(flatpak, user, cancel, tx, approved, action, expected_old=old)
        _require(checked)
    user.drop_caches(cancel)
    installed = fp.lookup(user, flatpak, cancel, target["ref"])
    _require(installed and installed.get_origin() == plan["remote"] and installed.get_commit() == target["commit"])
    if runtime:
        return {"ok": True, "type": "runtime", "ref": target["ref"], "commit": target["commit"]}
    return fp.app_record(installed, user, cancel)


def apply(plan, *, confirmed=False):
    """One confirmed stage only. Never chain a source or runtime into an app install."""
    _require(confirmed is True and isinstance(plan, dict), "需要明确确认本次操作。")
    item = _entry(plan.get("app_id"))
    with fp.operation(900) as (flatpak, _, user, cancel):
        actual = _review(item, flatpak, user, cancel)
        _require(plan == actual)
        if actual["action"] == "source":
            from gi.repository import GLib
            key = _official_key()
            _require(user.drop_caches(cancel) is not False and _source(user, cancel) is None)
            source = flatpak.Remote.new(REMOTE)
            source.set_url(URL)
            source.set_gpg_verify(True)
            source.set_gpg_key(GLib.Bytes.new(key))
            source.set_nodeps(True)
            _require(user.add_remote(source, False, cancel))
            _require(_source(user, cancel).get_name() == REMOTE)
            return {"ok": True, "type": "source", "remote": REMOTE}
        _require(actual["action"] in ("runtime", "install", "update"), "没有需要安装的更新。")
        return _apply_transaction(actual, flatpak, user, cancel)
