#!/usr/bin/env python3
"""Ming Store UI shell and dependency-free presentation controller."""


import argparse
import importlib
import importlib.util
import json
import os
import pathlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.parse

def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def load_ui_tokens():
    """Load shared Ming Mint colors for the store's presentation layer."""
    candidates = (
        pathlib.Path(__file__).with_name("ming-ui-tokens.py"),
        pathlib.Path("/usr/local/lib/ming-os/ming-ui-tokens.py"),
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("ming_ui_tokens", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if isinstance(module.TOKENS, dict):
                return module.TOKENS
        except (AttributeError, OSError, TypeError):
            continue
    return {
        "canvas": "#F4F7F3", "surface": "#FFFFFF", "surface_subtle": "#EEF5F1",
        "text": "#1B2320", "muted": "#5B6B64", "accent": "#2F8A7D",
        "accent_strong": "#1F7668", "success": "#2E8B68", "warning": "#B7791F",
        "danger": "#C24B4B", "focus": "#3AAE99", "border": "#D7E4DE",
    }


TOKENS = load_ui_tokens()


APP_NAME = "Ming 应用商店"
APP_ID = "cn.sca.ming.Store"
NAVIGATION = ("home", "featured", "categories", "installed", "updates", "failures", "sources")
NAVIGATION_LABELS = {
    "home": "首页",
    "featured": "常用应用",
    "categories": "分类",
    "installed": "已安装",
    "updates": "可用更新",
    "failures": "失败记录",
    "sources": "更多来源",
}
SOURCES = {
    "all": "全部来源",
    "ming-official": "Ming 官方",
    "spark-public": "星火软件源",
    "debian-apt": "Debian / Ming 仓库（备用）",
    "vendor-official": "厂商官方",
    "wine-official": "Ming Wine 兼容目录",
}
STORE_SECTIONS = ("official",)
STORE_SECTION_LABELS = {"official": "官方软件与下载"}
SECTION_PROVIDERS = {
    "official": ("ming-official", "spark-public", "debian-apt", "vendor-official"),
}
OFFICIAL_LINK_HOSTS = {
    "github.com", "linux.weixin.qq.com", "linux.wps.cn", "im.qq.com", "www.dingtalk.com",
    "www.google.com", "www.microsoft.com", "code.visualstudio.com", "dbeaver.io", "obsidian.md", "zoom.us",
}
# Keep remote catalog data from selecting arbitrary or missing icon names.  The
# aliases below are names shipped by the standard Debian icon themes; unknown
# entries intentionally use the generic executable icon.
APP_ICON_ALIASES = {
    "vlc": "vlc",
    "libreoffice": "libreoffice-startcenter",
    "gimp": "gimp",
    "inkscape": "inkscape",
    "audacity": "audacity",
    "thunderbird": "thunderbird",
    "filezilla": "filezilla",
    "remmina": "remmina",
    "obs-studio": "obs",
    "qbittorrent": "qbittorrent",
    "keepassxc": "keepassxc",
    "flameshot": "flameshot",
    "simple-scan": "org.gnome.SimpleScan",
}
SAFE_ICON_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def search_discovery(groups, query):
    terms = str(query).strip().casefold().split()
    if not terms:
        return []
    matches = {}
    for group in groups:
        for entry in group["items"]:
            text = " ".join((entry["name"], *entry["aliases"])).casefold()
            if all(term in text for term in terms):
                matches.setdefault(entry["name"], entry)
    return list(matches.values())


def app_icon_name(item):
    """Resolve a catalog item to a stable icon-theme name.

    Catalogs may use either ``app_id`` or ``package_name`` and may provide an
    optional icon hint.  Known aliases win; an otherwise well-formed hint is
    accepted for vendor/Wine entries, while malformed or missing hints fall
    back to the theme's generic executable icon.
    """
    item = item or {}
    candidates = (
        str(item.get("app_id") or "").strip().lower(),
        str(item.get("package_name") or "").strip().lower(),
    )
    for candidate in candidates:
        if candidate in APP_ICON_ALIASES:
            return APP_ICON_ALIASES[candidate]
    hint = str(item.get("icon_name") or item.get("icon") or "").strip()
    if hint and SAFE_ICON_NAME.fullmatch(hint):
        return hint
    return "application-x-executable"
# A page must never leave the user with an indeterminate spinner.  The worker
# may continue in the background after this deadline, but its late result is
# discarded by the generation guard below.
STORE_PAGE_TIMEOUT_SECONDS = 20
STORE_HOME_TIMEOUT_SECONDS = 30
FLATHUB_HELPER = "/usr/local/bin/ming-store-flathub"
WINE_HANDOFF_COMMAND = ("/usr/local/bin/ming-toolbox", "--install-wine")
MING_MINT_CSS = """
@define-color canvas #f4f8f6;
@define-color sidebar #e6f1ec;
@define-color surface #ffffff;
@define-color surface_soft #edf5f1;
@define-color text #17332c;
@define-color muted #5e756d;
@define-color accent #18785f;
@define-color accent_soft #d9eee5;
@define-color success #247a4a;
@define-color warning #99651b;
@define-color danger #a33e3e;
/* background: #ffffff is the opaque app-card surface before token expansion. */
/* #1f8a70 remains the historical Ming accent reference for compatibility. */

window.ming-store { background: @canvas; color: @text; }
.ming-low-resource, .ming-reduced-motion { box-shadow: none; }
.ming-reduced-motion * { transition-duration: 0ms; animation-duration: 0ms; }
window.ming-store headerbar { background: @surface; border-bottom: 1px solid alpha(@text, .10); }
.ming-store-sidebar { background: @sidebar; padding: 10px 8px; border-right: 1px solid alpha(@text, .08); }
.ming-store-sidebar row { min-height: 38px; margin: 2px 0; padding: 0 10px; border-radius: 7px; color: @muted; }
.ming-store-sidebar row:hover { background: alpha(@surface, .60); color: @text; }
.ming-store-sidebar row:selected { background: @accent_soft; color: @accent; font-weight: 700; }
.ming-store-sidebar row:focus-visible { outline: 2px solid alpha(@accent, .55); outline-offset: -2px; }
.ming-store-accent { background: @accent; color: white; border-radius: 7px; }
.ming-store-controls { background: @surface; border-bottom: 1px solid alpha(@text, .08); }
.ming-store-controls entry, .ming-store-controls dropdown { min-height: 34px; }
.ming-store-controls entry:focus, .ming-store-controls dropdown:focus { outline: 2px solid alpha(@accent, .45); outline-offset: 1px; }
.ming-store-section-toggle { background: @surface_soft; border-radius: 7px; padding: 2px; }
.ming-store-section-toggle togglebutton { min-height: 30px; padding: 0 10px; border-radius: 5px; }
.ming-store-section-toggle togglebutton:checked { background: @accent_soft; color: @accent; font-weight: 700; }
.ming-store-results { padding: 16px; }
.ming-store-card { background: @surface; border: 1px solid alpha(@text, .08); border-radius: 8px; padding: 12px; }
.ming-store-app-card { min-width: 216px; min-height: 184px; }
.ming-store-discovery { margin: 16px 16px 0; padding: 22px; background: @accent_soft; border: 1px solid alpha(@accent, .24); border-radius: 12px; }
.ming-store-headline { font-size: 23px; font-weight: 700; color: @text; }
.ming-store-discovery button { margin-top: 4px; }
.ming-store-discovery button.suggested-action { background: @accent; color: white; }
.ming-store-feature-heading { margin: 18px 18px 0; font-size: 16px; font-weight: 700; color: @text; }
button.ming-store-feature { padding: 11px 12px; background: @surface; color: @text; border: 1px solid alpha(@text, .10); border-radius: 10px; }
button.ming-store-feature:hover { background: @surface_soft; border-color: alpha(@accent, .42); }
button.ming-store-feature:focus-visible { outline: 2px solid @accent; outline-offset: -2px; }
.ming-store-feature-badge { min-width: 42px; min-height: 42px; border-radius: 9px; background: @accent_soft; color: @accent; font-weight: 700; }
.ming-store-feature-badge.work { background: #e8edf8; color: #395780; }
.ming-store-feature-badge.tools { background: #f4eee2; color: #765827; }
.ming-store-feature-subtitle { color: @muted; font-size: 11px; }

.ming-store-card { transition: border-color 160ms ease-in-out; }
.ming-store-card:hover { border-color: alpha(@accent, .45); box-shadow: 0 2px 8px alpha(@text, .08); }
.ming-store-card:focus-within { border-color: alpha(@accent, .65); outline: 2px solid alpha(@accent, .22); outline-offset: 1px; }
.ming-store-card-icon { min-width: 64px; min-height: 64px; margin-bottom: 2px; }
.ming-store-card-title { font-size: 15px; font-weight: 700; }
.ming-store-card-summary { color: @muted; min-height: 42px; }
.ming-store-card-meta { color: @muted; font-size: 11px; }
.ming-store-card-actions { margin-top: 8px; }
.ming-store-card button { min-height: 30px; border-radius: 6px; }
.ming-store-card button.suggested-action { background: @accent; color: white; }
.ming-store-message { min-height: 62px; border-left: 3px solid alpha(@accent, .65); padding: 12px 14px; }
.ming-store-message-loading { border-left-color: @accent; background: alpha(@accent_soft, .48); }
.ming-store-message-empty { border-left-color: alpha(@muted, .55); background: alpha(@surface_soft, .70); }
.ming-store-message-error { border-left-color: @danger; background: alpha(#f6dddd, .70); }
.ming-store-message-warning { border-left-color: @warning; background: alpha(#f7ecd5, .75); }
.ming-store-message-success { border-left-color: @success; background: alpha(#dff2e5, .75); }
.ming-store-status { font-size: 11px; }
.ming-store-status-success { color: @success; }
.ming-store-status-warning { color: @warning; }
.ming-store-status-error { color: @danger; }
.ming-store-status-pending { color: @accent; }
"""
for _marker, _token_name in (
    ("#f4f8f6", "canvas"), ("#e6f1ec", "surface_subtle"),
    ("#ffffff", "surface"), ("#17332c", "text"), ("#5e756d", "muted"),
    ("#18785f", "accent"), ("#247a4a", "success"), ("#99651b", "warning"),
    ("#a33e3e", "danger"),
):
    MING_MINT_CSS = MING_MINT_CSS.replace(_marker, TOKENS[_token_name].lower())
SAFE_REQUEST_ID = re.compile(r"[a-f0-9]{32}\Z")
TRANSACTION_PHASE_LABELS = {
    "resolving": "正在解析可信软件来源",
    "downloading": "正在下载软件包",
    "verifying": "正在校验软件身份与完整性",
    "awaiting_authorization": "等待管理员授权",
    "installing": "正在执行软件操作",
    "readback": "正在读回安装状态",
    "refreshing": "正在刷新桌面入口",
    "succeeded": "操作已完成",
    "refresh_warning": "软件操作完成，但桌面入口刷新失败",
    "failed": "操作未完成",
    "toolbox_handoff_pending": "已请求工具箱处理，等待安装结果确认",
    "toolbox_handoff_timeout": "工具箱未在限定时间内返回安装结果",
    "toolbox_result_invalid": "工具箱返回的安装结果无效",
}

WINE_HANDOFF_SCHEMA = "ming.store.wine-handoff.v1"
WINE_HANDOFF_RESULT_SCHEMA = "ming.store.wine-handoff-result.v1"
WINE_HANDOFF_TERMINAL_STATES = frozenset({
    "installed", "installed_with_refresh_warning", "installed_needs_launcher",
    "download_failed", "install_failed", "runtime_unavailable",
    "runtime_32_unavailable", "validation_failed", "staging_failed",
    "source_conflict", "provider_unavailable", "failed", "unavailable",
})


def layout_mode(width):
    return "compact" if int(width) < 700 else "wide"


def source_options_for_section(section):
    """Return provider IDs exposed by the unified store, in priority order."""
    try:
        providers = SECTION_PROVIDERS[str(section)]
    except KeyError as exc:
        raise ValueError("商店栏目无效。") from exc
    return ("all",) + tuple(providers)


def official_link(item):
    """Return a catalog-approved HTTPS website, never an arbitrary URL."""
    value = str((item or {}).get("vendor_homepage") or "").strip()
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        return ""
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    return value if parsed.hostname in OFFICIAL_LINK_HOSTS else ""


def source_labels_for_section(section):
    return tuple(SOURCES[source_id] for source_id in source_options_for_section(section))


def source_id_for_selection(section, selected):
    options = source_options_for_section(section)
    try:
        index = int(selected)
    except (TypeError, ValueError):
        index = 0
    if index < 0 or index >= len(options):
        return "all"
    return options[index]


def page_load_presentation(error=None, timed_out=False):
    if timed_out:
        return "页面加载超时", "软件来源响应时间过长，请检查网络后重试。"
    if error:
        return "页面暂不可用", str(error)
    return "正在读取", "正在查询软件目录和系统安装状态…"


def home_empty_presentation(items, statuses, refreshing=False):
    """Return a truthful empty-state title/subtitle for the store home page."""
    if items:
        return None
    if refreshing:
        return (
            "正在读取软件目录",
            "正在使用已有缓存或等待来源刷新结果。",
        )
    for status in statuses or ():
        if not status.get("ok"):
            message = str(status.get("message") or "网络不可用，且没有可用的目录缓存。")
            return "来源暂不可用", message
    return "没有找到软件", "请更换关键词或来源。"


def operation_presentation(result):
    state = str(result.get("state") or "failed")
    if state in ("toolbox_handoff", "toolbox_handoff_pending"):
        return {
            "tone": "pending", "retry_label": "重新打开工具箱",
            "retry_action": str(result.get("action") or "install"),
            "message": str(result.get("message") or
                           "已请求 Ming 工具箱处理，安装结果尚未确认。"),
        }
    if state == "refresh_warning" or "refresh_warning" in state:
        return {
            "tone": "warning", "retry_label": "重试刷新",
            "retry_action": "refresh",
            "message": str(result.get("message") or TRANSACTION_PHASE_LABELS["refresh_warning"]),
        }
    if state in ("succeeded", "installed", "removed", "updated"):
        return {
            "tone": "success", "retry_label": "已完成", "retry_action": None,
            "message": str(result.get("message") or TRANSACTION_PHASE_LABELS["succeeded"]),
        }
    return {
        "tone": "error", "retry_label": "重试",
        "retry_action": str(result.get("action") or "install"),
        "message": str(result.get("message") or result.get("error") or "操作未完成，请查看日志。"),
    }


def packagekit_capability(which=None, exists=None):
    """Report optional read-only PackageKit discovery support.

    Mutating transactions always remain under ming-store-control, which
    re-resolves the exact APT candidate and verifies the final dpkg state.
    """
    which = which or shutil.which
    exists = exists or (lambda path: pathlib.Path(path).is_file())
    daemon = any(exists(path) for path in (
        "/usr/libexec/packagekitd", "/usr/lib/packagekit/packagekitd",
        "/usr/lib/packagekitd",
    ))
    aptcc = any(exists(path) for path in (
        "/usr/lib/packagekit-backend/libpk_backend_aptcc.so",
        "/usr/lib/x86_64-linux-gnu/packagekit-backend/libpk_backend_aptcc.so",
    ))
    available = bool(which("pkcon") and daemon and aptcc)
    return {
        "available": available,
        "mode": "query_only" if available else "disabled",
        "fallback": "apt_provider",
        "root_re_resolve_required": True,
        "reason": "ready" if available else "packagekitd_or_aptcc_missing",
    }


def _load_core():
    candidates = (
        pathlib.Path(__file__).with_name("ming-store-core.py"),
        pathlib.Path("/usr/local/lib/ming-os/ming-store-core.py"),
    )
    for path in candidates:
        if not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location("ming_store_core_for_ui", path)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    raise RuntimeError("Ming 应用商店核心组件缺失，请重新安装系统组件。")


def gtk_dependency_status(importer=None):
    importer = importer or importlib.import_module
    try:
        gi = importer("gi")
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except (ImportError, AttributeError, ValueError) as exc:
        return {
            "ok": False,
            "state": "gtk_unavailable",
            "error": "图形组件不可用，无法打开 Ming 应用商店。",
            "detail": str(exc)[:300],
        }
    return {"ok": True, "state": "ready"}


class StoreController:
    def __init__(
            self, catalog=None, deb_inspector=None, command_runner=None,
            version_comparator=None, process_spawner=None, handoff_root=None,
            handoff_timeout=960, handoff_poll_interval=0.25,
            desktop_refresher=None):
        self.core = _load_core()
        self.catalog = catalog if catalog is not None else self.core.default_catalog(include_spark=True)
        self.deb_inspector = deb_inspector or self._inspect_deb
        self.command_runner = command_runner or subprocess.run
        self.process_spawner = process_spawner or subprocess.Popen
        self.version_comparator = version_comparator or self._version_is_newer
        self.last_refresh_status = []
        self._spark_refresh_lock = threading.Lock()
        self._spark_refresh_status = None
        if handoff_root is None:
            state_home = os.environ.get("XDG_STATE_HOME")
            state_home = pathlib.Path(state_home) if state_home else pathlib.Path.home() / ".local/state"
            handoff_root = state_home / "ming-os/store/wine-handoffs"
        self.handoff_root = pathlib.Path(handoff_root)
        try:
            self.handoff_timeout = max(0.0, float(handoff_timeout))
        except (TypeError, ValueError):
            self.handoff_timeout = 960.0
        try:
            self.handoff_poll_interval = max(0.01, float(handoff_poll_interval))
        except (TypeError, ValueError):
            self.handoff_poll_interval = 0.25
        self.desktop_refresher = desktop_refresher or self._refresh_desktop_entries
        self._handoff_threads = {}
        self._handoff_lock = threading.Lock()

    def _ensure_handoff_root(self):
        """Create a private receipt directory and reject link replacement."""
        self.handoff_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            info = self.handoff_root.lstat()
        except OSError as exc:
            raise OSError("Wine 交接结果目录不可用。") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise OSError("Wine 交接结果目录不安全。")
        self.handoff_root.chmod(0o700)
        return self.handoff_root

    @staticmethod
    def _validate_handoff_id(request_id):
        value = str(request_id or "")
        if not SAFE_REQUEST_ID.fullmatch(value):
            raise ValueError("Wine 交接 request_id 无效。")
        return value

    def _handoff_path(self, request_id):
        return self._ensure_handoff_root() / (self._validate_handoff_id(request_id) + ".json")

    def _handoff_request_path(self, request_id):
        return self._ensure_handoff_root() / (self._validate_handoff_id(request_id) + ".request.json")

    def _write_wine_handoff_request(self, request_id, action, app_id, expected_version):
        """Publish only a bounded identity record for the unprivileged Toolbox."""
        request_id = self._validate_handoff_id(request_id)
        if not SAFE_REQUEST_ID.fullmatch(request_id):
            raise ValueError("Wine 交接 request_id 无效。")
        if not self.core.SAFE_ID.fullmatch(str(app_id)):
            raise ValueError("Wine 应用 ID 无效。")
        payload = {
            "schema": WINE_HANDOFF_SCHEMA,
            "request_id": request_id,
            "uid": int(getattr(os, "getuid", lambda: 1000)()),
            "action": str(action),
            "provider": "wine-official",
            "app_id": str(app_id),
            "expected_version": str(expected_version or ""),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        target = self._handoff_request_path(request_id)
        temporary = target.with_name("." + target.name + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(target)
        target.chmod(0o600)
        return payload

    def read_wine_handoff_result(self, request_id, app_id=None):
        """Read and validate one Toolbox receipt; return None while pending."""
        path = self._handoff_path(request_id)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ValueError("无法读取 Wine 安装结果。") from exc
        if (stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
                or info.st_size > 256 * 1024):
            raise ValueError("Wine 安装结果文件不安全。")
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError) as exc:
            raise ValueError("Wine 安装结果格式无效。") from exc
        if not isinstance(result, dict):
            raise ValueError("Wine 安装结果格式无效。")
        if (result.get("schema") != WINE_HANDOFF_RESULT_SCHEMA
                or result.get("request_id") != self._validate_handoff_id(request_id)
                or result.get("provider") != "wine-official"
                or not isinstance(result.get("ok"), bool)
                or str(result.get("state") or "") not in WINE_HANDOFF_TERMINAL_STATES):
            raise ValueError("Wine 安装结果身份或状态无效。")
        if app_id is not None and result.get("app_id") != str(app_id):
            raise ValueError("Wine 安装结果与请求身份不匹配。")
        return result

    @staticmethod
    def _command_return_code(value):
        if isinstance(value, tuple):
            try:
                return int(value[0])
            except (IndexError, TypeError, ValueError):
                return 1
        return int(getattr(value, "returncode", 1))

    def _refresh_desktop_entries(self):
        try:
            completed = self.command_runner(
                ("/usr/local/bin/ming-refresh-desktop-state",),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60, check=False, shell=False,
            )
        except TypeError:
            # Small test doubles and the legacy runner accept only command/timeout.
            try:
                completed = self.command_runner(
                    ("/usr/local/bin/ming-refresh-desktop-state",), timeout=60)
            except (OSError, subprocess.SubprocessError):
                return False
        except (OSError, subprocess.SubprocessError):
            return False
        return self._command_return_code(completed) == 0

    def _record_wine_handoff_result(self, result):
        try:
            self.core.TransactionJournal(self.result_journal_path()).write(result)
        except (OSError, AttributeError, TypeError, ValueError):
            pass

    def _finalize_wine_handoff(self, request, result):
        """Require installer readback, then refresh catalog and desktop state."""
        final = dict(result)
        final.update({
            "request_id": request["request_id"],
            "action": request["action"],
            "provider": "wine-official",
            "app_id": request["app_id"],
        })
        if not result.get("ok") or str(result.get("state")) not in {
                "installed", "installed_with_refresh_warning"}:
            return final
        try:
            provider = self.catalog.registry.get("wine-official")
            refresh = getattr(provider, "refresh_catalog", None)
            if callable(refresh):
                refresh()
            state = provider.installed_state(request["app_id"])
        except (KeyError, OSError, RuntimeError, ValueError, AttributeError) as exc:
            final.update({
                "ok": False, "state": "readback_failed",
                "message": "Wine 安装完成但状态读回失败：%s" % exc,
            })
            return final
        if not isinstance(state, dict) or not state.get("installed"):
            final.update({
                "ok": False, "state": "readback_failed",
                "message": "Wine 安装完成但未确认应用状态。",
            })
            return final
        final["installed_state"] = state
        desktop_ok = bool(result.get("refresh_ok", True))
        try:
            desktop_ok = bool(self.desktop_refresher()) and desktop_ok
        except (OSError, RuntimeError, TypeError, ValueError):
            desktop_ok = False
        final["refresh_ok"] = desktop_ok
        if not desktop_ok:
            final.update({
                "ok": False, "state": "refresh_warning",
                "message": "软件已安装，但桌面入口刷新失败。",
            })
        else:
            final.update({"ok": True, "state": "succeeded", "message": "Wine 应用已安装并完成状态确认。"})
        return final

    def _monitor_wine_handoff(self, request, progress_callback):
        request_id = request["request_id"]
        deadline = time.monotonic() + self.handoff_timeout
        final = None
        while time.monotonic() <= deadline:
            try:
                receipt = self.read_wine_handoff_result(request_id, request["app_id"])
            except ValueError as exc:
                final = {
                    "ok": False, "state": "toolbox_result_invalid",
                    "request_id": request_id, "action": request["action"],
                    "provider": "wine-official", "app_id": request["app_id"],
                    "message": str(exc),
                }
                break
            if receipt is not None:
                final = self._finalize_wine_handoff(request, receipt)
                break
            time.sleep(self.handoff_poll_interval)
        if final is None:
            final = {
                "ok": False, "state": "toolbox_handoff_timeout",
                "request_id": request_id, "action": request["action"],
                "provider": "wine-official", "app_id": request["app_id"],
                "message": "Ming 工具箱未在限定时间内返回安装结果，请查看工具箱日志后重试。",
            }
        self._record_wine_handoff_result(final)
        with self._handoff_lock:
            self._handoff_threads.pop(request_id, None)
        if progress_callback is not None:
            progress_callback({
                "state": final.get("state", "failed"),
                "label": TRANSACTION_PHASE_LABELS.get(final.get("state"), final.get("state")),
                "result": final,
            })

    def _start_wine_handoff_monitor(self, request, progress_callback):
        request_id = request["request_id"]
        with self._handoff_lock:
            current = self._handoff_threads.get(request_id)
            if current is not None and current.is_alive():
                return
            thread = threading.Thread(
                target=self._monitor_wine_handoff,
                args=(request, progress_callback),
                name="ming-store-wine-handoff", daemon=True,
            )
            self._handoff_threads[request_id] = thread
            thread.start()

    @staticmethod
    def _version_is_newer(installed, candidate):
        try:
            completed = subprocess.run(
                ["dpkg", "--compare-versions", str(installed), "lt", str(candidate)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=10, check=False, shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return completed.returncode == 0

    def search(self, query="", source_id=None):
        if source_id in (None, "", "all"):
            source_id = None
        if source_id is not None and source_id not in self.core.ALLOWED_PROVIDERS:
            raise ValueError("软件来源无效。")
        return self.catalog.search(str(query or "").strip(), source_id=source_id)

    def featured_apps(self, query="", category=None, wine_only=False):
        terms = str(query or "").casefold().split()
        result = []
        for entry in self.core.load_featured_catalog():
            if category is not None and entry["category"] != category:
                continue
            if wine_only and not any(source_id == "wine-official" for source_id, _app_id in entry["sources"]):
                continue
            search_text = " ".join((entry["name"], entry["category"], *entry["aliases"],
                                    *(app_id for _source_id, app_id in entry["sources"]))).casefold()
            if all(term in search_text for term in terms):
                result.append(entry)
        return result

    def featured_variants(self, entry):
        variants = []
        for source_id, app_id in entry["sources"]:
            variant = {"source_id": source_id, "app_id": app_id, "item": None}
            try:
                provider = self.catalog.registry.get(source_id)
                item = provider.get(app_id)
                state = provider.installed_state(app_id)
                if source_id == "debian-apt" and not state.get("installed"):
                    try:
                        resolved = provider.resolve(app_id)
                    except self.core.AptIndexRequired:
                        item["apt_index_required"] = True
                    else:
                        item["resolved_version"] = resolved["resolved_version"]
                variant["item"] = {**item, "_installed_state": state}
            except KeyError:
                variant["reason"] = "当前来源目录没有此软件。"
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
                variant["reason"] = str(exc) or "来源暂不可用。"
            variants.append(variant)
        return variants

    @staticmethod
    def providers_for_section(section):
        try:
            return tuple(SECTION_PROVIDERS[str(section)])
        except KeyError as exc:
            raise ValueError("商店栏目无效。") from exc

    def search_section(self, query="", section="sources", source_id=None):
        allowed = self.providers_for_section(section)
        if source_id in (None, "", "all"):
            source_ids = allowed
        else:
            if source_id not in allowed:
                raise ValueError("软件来源不属于当前栏目。")
            source_ids = (source_id,)
        result = []
        seen = set()
        variant_positions = {}
        for current in source_ids:
            for item in self.catalog.search(str(query or "").strip(), source_id=current):
                package = item.get("package_name") or item.get("app_id")
                identity = (current, package)
                if identity in seen:
                    continue
                seen.add(identity)
                if (source_id in (None, "", "all")
                        and current in {"spark-public", "debian-apt"}):
                    if package in variant_positions:
                        index = variant_positions[package]
                        if current == "debian-apt" and not result[index].get("enabled"):
                            result[index] = item
                        continue
                    variant_positions[package] = len(result)
                result.append(item)
        return result

    def refresh_section(self, section, force=False):
        statuses = []
        for source_id in self.providers_for_section(section):
            statuses.append(self.refresh_provider(source_id, force=force))
        self.last_refresh_status = statuses
        return statuses

    def refresh_provider(self, source_id, force=False):
        """Reuse one recent live Spark refresh while typing or switching views."""
        if source_id != "spark-public":
            return self._refresh_provider(source_id)
        queued = time.monotonic()
        with self._spark_refresh_lock:
            cached = self._spark_refresh_status
            if cached and (
                    cached[0] >= queued or
                    (not force and queued - cached[0] < 90)):
                return dict(cached[1])
            result = self._refresh_provider(source_id)
            self._spark_refresh_status = (time.monotonic(), dict(result))
            return result

    def _refresh_provider(self, source_id):
        """Refresh one provider and return a truthful UI status record."""
        provider = self.catalog.registry.get(source_id)
        refresh = getattr(provider, "refresh_catalog", None)
        if refresh is None:
            return {
                "source_id": source_id, "ok": True, "count": 0,
                "using_cache": False, "message": "",
            }
        try:
            items = refresh()
            provider_state = str(getattr(provider, "catalog_state", "ready"))
            using_cache = provider_state in {"stale", "browse-only"}
            if provider_state == "partial":
                return {
                    "source_id": source_id, "ok": False, "count": len(items),
                    "using_cache": False,
                    "message": "部分星火目录暂不可用；已验证的软件仍可安装。",
                }
            if using_cache:
                cache_warning = str(getattr(provider, "cache_warning", "") or "").strip()
                message = (
                    "来源暂不可用，正在使用缓存目录。"
                    if provider_state == "stale" else
                    "来源暂不可用，当前仅提供公开目录浏览。"
                )
                if cache_warning:
                    message = "%s %s" % (message, cache_warning)
                return {
                    "source_id": source_id, "ok": False, "count": len(items),
                    "using_cache": True, "message": message,
                }
            return {
                "source_id": source_id, "ok": True, "count": len(items),
                "using_cache": False, "message": "",
            }
        except Exception as exc:
            provider_state = str(getattr(provider, "catalog_state", "unavailable"))
            using_cache = provider_state in {"stale", "browse-only"}
            return {
                "source_id": source_id, "ok": False, "error": str(exc),
                "using_cache": using_cache,
                "message": (
                    ("来源暂不可用，正在使用缓存目录。 %s" % str(
                        getattr(provider, "cache_warning", "") or "").strip()).strip()
                    if using_cache
                    else "来源暂不可用，请稍后重试。"
                ),
            }

    def _inventory_items(self, items):
        items = list(items)
        snapshot = getattr(self.catalog, "installed_states", None)
        states = snapshot(items) if callable(snapshot) else None
        inventory = []
        for item in items:
            current = dict(item)
            key = (current["source_id"], current["app_id"])
            try:
                state = states[key] if states is not None else self.catalog.installed_state(*key)
            except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                state = {
                    "installed": False, "version": None,
                    "architecture": None, "state": "status_unavailable",
                }
            current["_installed_state"] = state
            inventory.append(current)
        return inventory

    def inventory(self, query="", source_id=None, section=None):
        matches = self.search_section(query, section, source_id) if section else self.search(query, source_id)
        return self._inventory_items(matches)

    def inventory_page(self, query="", source_id=None, limit=80, offset=0, section=None):
        """Read one bounded page without losing the full-catalog search index."""
        try:
            page_size = max(1, min(int(limit), 200))
            start = max(0, int(offset))
        except (TypeError, ValueError):
            page_size, start = 80, 0
        matches = self.search_section(query, section, source_id) if section else self.search(query, source_id)
        return {
            "items": self._inventory_items(matches[start:start + page_size]),
            "total": len(matches),
            "offset": start,
            "limit": page_size,
            "has_more": start + page_size < len(matches),
        }

    def flathub_action(self, action, app_id=None, confirmed=False):
        command = [FLATHUB_HELPER, action]
        if app_id:
            command.append(app_id)
        if confirmed:
            command.append("--confirm")
        if action in {"enable", "install", "update", "remove"} and self.live_mode():
            return {"error": "Live 模式只能浏览，暂不更改此用户的软件源。"}
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, check=False,
                timeout=940 if action in {"install", "update", "remove"} else 75)
            result = json.loads(completed.stdout or "{}")
            if not isinstance(result, dict) or (completed.returncode and not result.get("error")):
                raise ValueError("invalid source response")
            return result
        except FileNotFoundError:
            return {"error": "此镜像尚未包含 Flathub 管理组件。"}
        except (OSError, ValueError, subprocess.SubprocessError):
            return {"error": "无法读取 Flathub 状态，请稍后重试。"}

    def discovery(self):
        return self.core.load_discovery_catalog(
            getattr(self, "discovery_catalog_root", None))

    def categories(self, section=None):
        grouped = {}
        items = self.search_section("", section) if section else self.search("")
        for item in items:
            categories = item.get("categories") or ["其他"]
            for category in categories:
                grouped.setdefault(str(category), []).append(item)
        return grouped

    def installed_apps(self, section=None):
        result = []
        for item in self.inventory("", section=section):
            state = item["_installed_state"]
            if state.get("state") == "status_unavailable":
                raise self.core.StoreError("无法读取部分安装状态，刷新后再试。")
            if not state.get("installed"):
                continue
            current = dict(item)
            current["installed_version"] = state.get("version")
            current["installed_architecture"] = state.get("architecture")
            result.append(current)
        return result

    def available_updates(self, section=None):
        updates = []
        for item in self.installed_apps(section=section):
            if not item.get("enabled", True):
                continue
            try:
                provider = self.catalog.registry.get(item["source_id"])
                resolved = provider.resolve(item["app_id"])
            except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                continue
            candidate = resolved.get("resolved_version") or resolved.get("version")
            installed = item.get("installed_version")
            if not installed or not candidate or candidate == "candidate":
                continue
            if self.version_comparator(installed, candidate):
                current = dict(item)
                current["available_version"] = candidate
                updates.append(current)
        return updates

    @staticmethod
    def failure_records(path):
        records = []
        try:
            lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            return records
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and item.get("state") in {
                "failed", "timeout", "runtime_missing", "authorization_failed",
                "network_failed", "dependency_failed", "dpkg_lock",
                "readback_failed", "refresh_warning", "live_blocked", "integrity_failed",
            }:
                records.append(item)
        return records[-100:]

    @staticmethod
    def read_log(path=None, limit=100):
        path = pathlib.Path(path or StoreController.result_journal_path())
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        records = []
        core = _load_core()
        for line in lines[-max(1, min(int(limit), 500)):]:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                records.append(core.redact(item))
        return records

    def retry_failure(self, record):
        if not isinstance(record, dict):
            raise ValueError("失败记录格式无效。")
        source = str(record.get("provider") or "")
        app_id = str(record.get("app_id") or "")
        action = "refresh" if record.get("state") == "refresh_warning" else str(record.get("action") or "")
        if action not in ("install", "update", "remove", "refresh"):
            raise ValueError("失败记录中的操作无效。")
        if source not in self.core.ALLOWED_PROVIDERS or not self.core.SAFE_ID.fullmatch(app_id):
            raise ValueError("失败记录中的软件身份无效。")
        return self.run_transaction(action, source, app_id)

    @staticmethod
    def diagnostic_command(upload=False, confirmed=False):
        if upload:
            if not confirmed:
                raise PermissionError("上传诊断前必须由用户明确确认。")
            return ["/usr/local/bin/ming-diagnostic-upload"]
        return ["/usr/local/bin/ming-diagnostic-bundle"]

    def run_diagnostic(self, upload=False, confirmed=False, timeout=180):
        command = self.diagnostic_command(upload=upload, confirmed=confirmed)
        try:
            completed = self.command_runner(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout,
                check=False, shell=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "state": "diagnostic_unavailable", "message": str(exc)}
        return {
            "ok": completed.returncode == 0,
            "state": "diagnostic_ready" if completed.returncode == 0 else "diagnostic_failed",
            "message": self.core.redact(
                (completed.stdout or completed.stderr or "").strip()[:1000]),
        }

    @staticmethod
    def _inspect_deb(path):
        completed = subprocess.run(
            [
                "dpkg-deb", "--field", str(path),
                "Package", "Version", "Architecture", "Description",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=15, check=False, shell=False,
        )
        if completed.returncode != 0:
            raise ValueError("无法读取 DEB 软件信息。")
        lines = completed.stdout.splitlines()
        if len(lines) < 3:
            raise ValueError("DEB 软件信息不完整。")
        return {
            "package": lines[0].strip(),
            "version": lines[1].strip(),
            "architecture": lines[2].strip(),
            "description": "\n".join(lines[3:]).strip(),
        }

    def local_deb_detail(self, source):
        raw = str(source)
        if "://" in raw:
            raise ValueError("只允许选择本地 DEB 文件。")
        path = pathlib.Path(source)
        if path.is_symlink():
            raise ValueError("不接受符号链接形式的安装文件。")
        if path.suffix.lower() != ".deb" or not path.is_file():
            raise ValueError("请选择有效的本地 .deb 文件。")
        if path.stat().st_size > 2 * 1024 * 1024 * 1024:
            raise ValueError("安装文件超过 2 GiB 限制。")
        details = self.deb_inspector(path.resolve(strict=True))
        if not isinstance(details, dict):
            raise ValueError("DEB 检查结果无效。")
        package = str(details.get("package") or "")
        architecture = str(details.get("architecture") or "")
        if not self.core.SAFE_ID.fullmatch(package):
            raise ValueError("DEB 包名无效。")
        if architecture not in ("amd64", "all"):
            raise ValueError("该 DEB 架构不受支持。")
        return {
            "ok": True,
            "state": "review_required",
            "source_type": "local-deb",
            "path": str(path.resolve()),
            "package": package,
            "version": str(details.get("version") or ""),
            "architecture": architecture,
            "description": str(details.get("description") or ""),
            "notice": "确认软件来源后，将通过 Ming 受限授权链安装。",
        }

    def create_transaction(self, action, source_id, app_id, runtime_root=None):
        if action not in ("install", "update", "remove", "refresh"):
            raise ValueError("操作不在白名单内。")
        provider = self.catalog.registry.get(source_id)
        item = provider.get(app_id)
        if action in ("install", "update"):
            try:
                item = provider.resolve(app_id)
            except self.core.AptIndexRequired:
                if source_id != "debian-apt" or action != "install":
                    raise
                # Root independently checks the source, architecture and
                # signed candidate after normal polkit authorization.
                item = {**item, "version": "candidate"}
        expected = item.get("resolved_version") or item.get("version")
        if expected == "candidate":
            expected = None
        request_id = secrets.token_hex(16)
        payload = {
            "schema": self.core.TRANSACTION_SCHEMA,
            "request_id": request_id,
            "uid": int(getattr(os, "getuid", lambda: 1000)()),
            "action": action,
            "provider": source_id,
            "app_id": app_id,
            "expected_version": expected,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        self.core.StoreTransactionRequest.from_dict(payload)
        root = pathlib.Path(runtime_root or (
            pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
            / "ming-os/store/requests"
        ))
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = root / (request_id + ".json")
        temporary = root / ("." + request_id + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.chmod(0o600)
        temporary.replace(target)
        return payload

    @staticmethod
    def live_mode():
        if pathlib.Path("/run/live").exists() or pathlib.Path("/lib/live/mount").exists():
            return True
        try:
            return "boot=live" in pathlib.Path("/proc/cmdline").read_text(
                encoding="utf-8", errors="replace").split()
        except OSError:
            return False

    @staticmethod
    def result_journal_path():
        return pathlib.Path.home() / ".local/state/ming-os/store/transactions.jsonl"

    @staticmethod
    def _report_progress(callback, state, **detail):
        if callback is not None:
            callback({"state": state, "label": TRANSACTION_PHASE_LABELS.get(state, state), **detail})

    def run_transaction(
            self, action, source_id, app_id, timeout=1260,
            progress_callback=None):
        if self.live_mode():
            result = {
                "ok": False, "state": "live_blocked",
                "message": "Live 模式只能浏览。请先安装系统并完成账户设置。",
            }
            self._report_progress(progress_callback, "failed", result=result)
            return result
        if action in ("install", "update"):
            try:
                provider = self.catalog.registry.get(source_id)
                getter = getattr(provider, "get", None)
                catalog_item = getter(app_id) if callable(getter) else provider.resolve(app_id)
            except (KeyError, RuntimeError, ValueError) as exc:
                result = {
                    "ok": False, "state": "provider_unavailable", "action": action,
                    "provider": source_id, "app_id": app_id, "message": str(exc),
                }
                self._report_progress(progress_callback, "failed", result=result)
                return result
            if catalog_item.get("installation_mode") == "user-provided":
                result = {
                    "ok": False, "state": "local_artifact_required", "action": action,
                    "provider": source_id, "app_id": app_id,
                    "message": str(catalog_item.get("installation_note") or
                                    "请先取得安装文件，再从本地安装入口继续。"),
                }
                self._report_progress(progress_callback, "failed", result=result)
                return result

        if source_id == "wine-official" and action in ("install", "update"):
            try:
                item = self.catalog.registry.get(source_id).resolve(app_id)
            except (KeyError, RuntimeError, ValueError) as exc:
                result = {
                    "ok": False, "state": "provider_unavailable",
                    "action": action, "provider": source_id, "app_id": app_id,
                    "message": str(exc),
                }
                self._report_progress(progress_callback, "failed", result=result)
                return result
            request_id = secrets.token_hex(16)
            expected_version = item.get("resolved_version") or item.get("version")
            try:
                self._write_wine_handoff_request(
                    request_id, action, item.get("app_id", app_id), expected_version)
            except (OSError, ValueError, TypeError) as exc:
                result = {
                    "ok": False, "state": "toolbox_unavailable", "action": action,
                    "provider": source_id, "app_id": app_id,
                    "message": "无法建立安全的工具箱交接请求：%s" % exc,
                }
                self._report_progress(progress_callback, "failed", result=result)
                return result
            command = self.wine_handoff_command(item.get("app_id", app_id), request_id=request_id)
            try:
                self.process_spawner(command, shell=False)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                result = {
                    "ok": False, "state": "toolbox_unavailable", "action": action,
                    "provider": source_id, "app_id": app_id,
                    "message": "Ming 工具箱无法打开：%s" % exc,
                }
            else:
                result = {
                    "ok": False, "state": "toolbox_handoff_pending", "action": action,
                    "provider": source_id, "app_id": app_id,
                    "request_id": request_id,
                    "result_path": str(self._handoff_path(request_id)),
                    "message": "已请求 Ming 工具箱下载、校验并安装，安装结果尚未确认，正在等待最终结果。",
                }
            self._report_progress(progress_callback, result["state"], result=result)
            if result.get("state") == "toolbox_handoff_pending":
                self._start_wine_handoff_monitor({
                    "request_id": request_id, "action": action,
                    "provider": source_id, "app_id": item["app_id"],
                    "expected_version": expected_version,
                }, progress_callback)
            return result
        try:
            payload = self.create_transaction(action, source_id, app_id)
            command = self.authorization_command(action, payload["request_id"])
            self._report_progress(progress_callback, "awaiting_authorization")
            completed = self.command_runner(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout,
                check=False, shell=False,
            )
            self._report_progress(progress_callback, "readback")
            raw = (completed.stdout or completed.stderr or "").strip().splitlines()
            try:
                result = json.loads(raw[-1]) if raw else {}
            except (ValueError, TypeError):
                result = {}
            if not isinstance(result, dict) or "state" not in result:
                result = {
                    "ok": False, "state": "authorization_failed",
                    "message": "授权被取消，或系统没有返回可读结果。",
                }
            result.update({
                "request_id": payload["request_id"], "action": action,
                "provider": source_id, "app_id": app_id,
            })
        except subprocess.TimeoutExpired:
            result = {
                "ok": False, "state": "timeout", "action": action,
                "provider": source_id, "app_id": app_id,
                "request_id": payload["request_id"],
                "message": "软件操作超时，请检查网络后重试。",
            }
        except OSError:
            result = {
                "ok": False, "state": "runtime_missing", "action": action,
                "provider": source_id, "app_id": app_id,
                "request_id": locals().get("payload", {}).get("request_id"),
                "message": "系统授权或软件管理组件缺失。",
            }
        except (KeyError, RuntimeError, ValueError) as exc:
            result = {
                "ok": False, "state": "failed", "action": action,
                "provider": source_id, "app_id": app_id,
                "request_id": locals().get("payload", {}).get("request_id"),
                "message": str(exc),
            }
        try:
            self.core.TransactionJournal(self.result_journal_path()).write(result)
        except OSError:
            pass
        terminal = result.get("state") if result.get("state") in TRANSACTION_PHASE_LABELS else "failed"
        self._report_progress(progress_callback, terminal, result=result)
        return result

    def stage_local_deb(self, source, runtime_root=None):
        detail = self.local_deb_detail(source)
        source_path = pathlib.Path(detail["path"])
        request_id = secrets.token_hex(16)
        root = pathlib.Path(runtime_root or (
            pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
            / "ming-os/store/local-deb"
        ))
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = root / (request_id + ".deb")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        source_fd = os.open(source_path, flags)
        try:
            source_stat = os.fstat(source_fd)
            if not source_stat.st_size or source_stat.st_size > 2 * 1024 * 1024 * 1024:
                raise ValueError("DEB 文件大小无效。")
            target_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(source_fd, "rb", closefd=False) as source_stream, \
                        os.fdopen(target_fd, "wb", closefd=True) as target_stream:
                    shutil.copyfileobj(source_stream, target_stream, 1024 * 1024)
            except Exception:
                _unlink_if_exists(target)
                raise
        finally:
            os.close(source_fd)
        return target

    def install_local_deb(self, source, timeout=960):
        if self.live_mode():
            return {
                "ok": False, "state": "live_blocked",
                "message": "Live 模式只能浏览。请先安装系统并完成账户设置。",
            }
        staged = self.stage_local_deb(source)
        try:
            completed = self.command_runner(
                ["/usr/local/bin/ming-authorized-action", "package", "install", str(staged)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout, check=False, shell=False,
            )
            raw = (completed.stdout or completed.stderr or "").strip().splitlines()
            try:
                result = json.loads(raw[-1]) if raw else {}
            except (ValueError, TypeError):
                result = {}
            if not isinstance(result, dict) or "state" not in result:
                result = {
                    "ok": False, "state": "authorization_failed",
                    "message": "授权被取消，或安装器没有返回可读结果。",
                }
            return result
        finally:
            _unlink_if_exists(staged)

    @staticmethod
    def authorization_command(action, request_id):
        if action not in ("install", "update", "remove", "refresh"):
            raise ValueError("操作不在白名单内。")
        if not SAFE_REQUEST_ID.fullmatch(str(request_id)):
            raise ValueError("request_id 无效。")
        return [
            "/usr/local/bin/ming-authorized-action", "store", action,
            str(request_id),
        ]

    @staticmethod
    def wine_handoff_command(app_id, request_id=None):
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", str(app_id)):
            raise ValueError("Wine 应用 ID 无效。")
        command = WINE_HANDOFF_COMMAND + (str(app_id),)
        if request_id is not None:
            if not SAFE_REQUEST_ID.fullmatch(str(request_id)):
                raise ValueError("Wine 交接 request_id 无效。")
            command += ("--store-request", str(request_id))
        return command


def _build_window(application, controller, initial_query="", local_deb=None):
    from gi.repository import Adw, Gio, GLib, Gtk

    window = Adw.ApplicationWindow(application=application)
    if os.environ.get("MING_LOW_RESOURCE") == "1":
        window.add_css_class("ming-low-resource")
    if os.environ.get("MING_REDUCED_MOTION") == "1":
        window.add_css_class("ming-reduced-motion")
    window.set_title(APP_NAME)
    window.set_size_request(510, 420)
    window.set_default_size(980, 680)
    window.add_css_class("ming-store")

    header = Adw.HeaderBar()
    title = Gtk.Label(label=APP_NAME)
    title.add_css_class("title")
    header.set_title_widget(title)
    search = Gtk.SearchEntry(placeholder_text="搜索应用名称或功能")
    search.set_text(initial_query)
    source = Gtk.DropDown.new_from_strings(list(source_labels_for_section("official")))
    try:
        featured_categories = tuple(dict.fromkeys(
            entry["category"] for entry in controller.featured_apps()))
    except controller.core.InvalidCatalog:
        featured_categories = ()
    featured_category = Gtk.DropDown.new_from_strings(["全部分类", *featured_categories, "Wine 兼容入口"])
    featured_category.set_visible(False)
    featured_back = Gtk.Button(icon_name="go-previous-symbolic")
    featured_back.set_tooltip_text("返回上一页")
    featured_back.set_visible(False)
    section_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
    section_box.add_css_class("ming-store-section-toggle")
    section_official = Gtk.Label(label=STORE_SECTION_LABELS["official"])
    section_official.add_css_class("ming-store-section-label")
    section_box.append(section_official)
    refresh_catalog = Gtk.Button(label="刷新目录")
    refresh_catalog.set_tooltip_text("重新读取当前栏目的软件目录")
    controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    controls.add_css_class("ming-store-controls")
    for margin in ("start", "end", "top", "bottom"):
        getattr(controls, "set_margin_" + margin)(8 if margin in ("top", "bottom") else 12)
    search.set_hexpand(True)
    controls.append(featured_back)
    controls.append(section_box)
    controls.append(search)
    controls.append(source)
    controls.append(featured_category)
    controls.append(refresh_catalog)

    split = Adw.OverlaySplitView()
    split.set_collapsed(False)
    sidebar_toggle = Gtk.Button(icon_name="sidebar-show-symbolic")
    sidebar_toggle.set_tooltip_text("选择首页、分类或软件管理")
    sidebar_toggle.set_visible(False)
    sidebar_toggle.connect("clicked", lambda _btn: split.set_show_sidebar(not split.get_show_sidebar()))
    header.pack_start(sidebar_toggle)
    sidebar = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
    sidebar.add_css_class("ming-store-sidebar")
    for name in NAVIGATION:
        row = Gtk.ListBoxRow()
        row.add_css_class("ming-store-navigation-row")
        row.set_child(Gtk.Label(label=NAVIGATION_LABELS[name], xalign=0))
        row.page_name = name
        sidebar.append(row)
    split.set_sidebar(sidebar)
    results = Gtk.FlowBox()
    results.set_selection_mode(Gtk.SelectionMode.NONE)
    # Keep the catalogue dense on normal screens while allowing one column on
    # genuinely narrow windows.  A fixed one-column minimum made every app
    # consume an entire row on the installed system.
    results.set_min_children_per_line(2)
    results.set_max_children_per_line(5)
    results.set_row_spacing(12)
    results.set_column_spacing(12)
    results.set_homogeneous(False)
    results.add_css_class("ming-store-results")
    results.set_valign(Gtk.Align.START)
    main_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    intro.add_css_class("ming-store-discovery")
    intro.set_visible(False)
    headline = Gtk.Label(label="找你常用的应用", xalign=0)
    headline.set_wrap(True)
    headline.add_css_class("ming-store-headline")
    intro.append(headline)
    intro_copy = Gtk.Label(label="聊天、办公、网盘和影音，从这里开始。支持直接安装或访问官方渠道。", xalign=0)
    intro_copy.set_wrap(True)
    intro.append(intro_copy)
    intro_links = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    browse_button = Gtk.Button(label="浏览分类")
    browse_button.add_css_class("suggested-action")
    manage_button = Gtk.Button(label="软件管理")
    intro_links.append(browse_button)
    intro_links.append(manage_button)
    intro.append(intro_links)
    main_content.append(intro)
    recommendations = Gtk.Label(label="常用应用", xalign=0)
    recommendations.add_css_class("ming-store-feature-heading")
    recommendations.set_visible(False)
    main_content.append(recommendations)
    main_content.append(results)
    scroller = Gtk.ScrolledWindow(child=main_content, hexpand=True, vexpand=True)
    split.set_content(scroller)
    current_page = {"name": "home"}
    current_section = {"name": "official"}
    back_target = {"show": None}
    page_generation = {"value": 0}

    breakpoint = Adw.Breakpoint.new(
        Adw.BreakpointCondition.parse("max-width: 699px"))
    breakpoint.add_setter(split, "collapsed", True)
    breakpoint.add_setter(sidebar_toggle, "visible", True)
    window.add_breakpoint(breakpoint)
    grid_breakpoint = Adw.Breakpoint.new(
        Adw.BreakpointCondition.parse("max-width: 560px"))
    # The narrowest breakpoint replaces, rather than layers over, the wider one.
    grid_breakpoint.add_setter(split, "collapsed", True)
    grid_breakpoint.add_setter(sidebar_toggle, "visible", True)
    grid_breakpoint.add_setter(results, "min-children-per-line", 1)
    grid_breakpoint.add_setter(results, "max-children-per-line", 2)
    window.add_breakpoint(grid_breakpoint)

    def clear_results():
        intro.set_visible(False)
        recommendations.set_visible(False)
        while results.get_first_child() is not None:
            results.remove(results.get_first_child())

    def add_message(title_text, subtitle="", tone="neutral"):
        row = Adw.ActionRow(title=title_text, subtitle=subtitle)
        if hasattr(row, "set_use_markup"):
            row.set_use_markup(False)
        row.add_css_class("ming-store-card")
        row.add_css_class("ming-store-message")
        if tone in ("loading", "empty", "error", "warning", "success"):
            row.add_css_class("ming-store-message-" + tone)
        child = Gtk.FlowBoxChild()
        child.set_child(row)
        results.append(child)
        return row

    def load_page_async(loader, renderer, empty_title, empty_subtitle):
        page_generation["value"] += 1
        generation = page_generation["value"]
        finished = {"value": False}
        timeout_id = {"value": 0}
        clear_results()
        add_message(*page_load_presentation(), tone="loading")

        def cancel_timeout():
            source_id = timeout_id["value"]
            if source_id:
                try:
                    GLib.source_remove(source_id)
                except (TypeError, ValueError):
                    pass
                timeout_id["value"] = 0

        def on_timeout():
            if generation != page_generation["value"] or finished["value"]:
                return False
            finished["value"] = True
            # Invalidate callbacks already queued by a slow provider.
            page_generation["value"] += 1
            clear_results()
            add_message(*page_load_presentation(timed_out=True), tone="warning")
            timeout_id["value"] = 0
            return False

        timeout_id["value"] = GLib.timeout_add_seconds(
            STORE_PAGE_TIMEOUT_SECONDS, on_timeout)

        def worker():
            try:
                payload = loader()
                error = None
            except Exception as exc:
                payload, error = [], str(exc)

            def apply():
                if generation != page_generation["value"] or finished["value"]:
                    return False
                finished["value"] = True
                cancel_timeout()
                clear_results()
                if error:
                    add_message(*page_load_presentation(error=error), tone="error")
                elif not payload:
                    add_message(empty_title, empty_subtitle, tone="empty")
                else:
                    renderer(payload)
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, name="ming-store-page-loader", daemon=True).start()

    def update_progress(row, button, event):
        state = str(event.get("state") or "failed")
        button.set_label(TRANSACTION_PHASE_LABELS.get(state, "处理中"))
        message = str(event.get("label") or TRANSACTION_PHASE_LABELS.get(state, state))
        status_label = getattr(row, "_status_label", None)
        if status_label is not None:
            status_label.set_text(message)
            status_label.set_visible(True)
            status_label.add_css_class("ming-store-status")
            status_label.add_css_class("ming-store-status-pending")
        elif hasattr(row, "set_subtitle"):
            row.set_subtitle(message)
        return False

    def set_row_result(row, button, result):
        presentation = operation_presentation(result)
        status_label = getattr(row, "_status_label", None)
        if status_label is not None:
            status_label.set_text(presentation["message"])
            status_label.set_visible(True)
            status_label.add_css_class("ming-store-status")
            for tone in ("success", "warning", "error", "pending"):
                status_label.remove_css_class("ming-store-status-" + tone)
            status_label.add_css_class("ming-store-status-" + presentation["tone"])
        else:
            row.set_subtitle(presentation["message"])
        button.set_label(presentation["retry_label"])
        button.store_action = presentation["retry_action"]
        if presentation["tone"] == "success":
            previous = str(result.get("action") or "")
            button.store_action = "install" if previous == "remove" else "remove"
            button.set_label("安装" if previous == "remove" else "卸载")
        button.set_sensitive(button.store_action is not None)
        return False

    def run_item_action(_clicked, row, button, item, confirmed_remove=False):
        action = str(getattr(button, "store_action", "install") or "")
        if action not in ("install", "update", "remove", "refresh"):
            return
        if action == "remove" and not confirmed_remove:
            name = str(item.get("name") or item.get("package_name") or item["app_id"])
            dialog = Adw.MessageDialog.new(window, "卸载软件？", "将请求系统卸载「%s」。" % name)
            if hasattr(dialog, "set_body_use_markup"):
                dialog.set_body_use_markup(False)
            dialog.add_response("cancel", "取消")
            dialog.add_response("remove", "卸载")
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")
            dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.connect("response", lambda _dialog, answer:
                           run_item_action(_clicked, row, button, item, True) if answer == "remove" else None)
            dialog.present()
            return
        button.set_sensitive(False)
        update_progress(row, button, {"state": "resolving"})

        def progress(event):
            GLib.idle_add(update_progress, row, button, event)

        def worker():
            try:
                result = controller.run_transaction(
                    action, item["source_id"], item["app_id"],
                    progress_callback=progress,
                )
            except Exception as exc:
                result = {
                    "ok": False, "state": "failed", "action": action,
                    "message": "操作未完成：%s" % exc,
                }
            GLib.idle_add(set_row_result, row, button, result)

        threading.Thread(target=worker, name="ming-store-transaction", daemon=True).start()

    def action_button(row, item, forced_action=None):
        installed = item.get("_installed_state") or {"installed": False}
        action = forced_action or ("remove" if installed.get("installed") else "install")
        labels = {"install": "安装", "update": "更新", "remove": "卸载", "refresh": "重试刷新"}
        button = Gtk.Button(label=labels[action], valign=Gtk.Align.CENTER)
        button.store_action = action
        homepage = official_link(item)
        if homepage and item.get("installation_mode") == "user-provided":
            website_button = Gtk.Button(label="访问官网", valign=Gtk.Align.CENTER)
            website_button.set_tooltip_text("打开软件官方页面；不会自动安装")
            website_button.connect(
                "clicked",
                lambda *_args: Gio.AppInfo.launch_default_for_uri(homepage, None),
            )
            action_box = getattr(row, "_action_box", None)
            if action_box is not None:
                action_box.append(website_button)
            else:
                row.add_suffix(website_button)
        if controller.live_mode():
            button.set_sensitive(False)
            button.set_tooltip_text("Live 模式只能浏览，请先安装系统并完成账户设置。")
        elif installed.get("state") == "status_unavailable":
            button.set_sensitive(False)
            button.set_label("状态未知")
            button.set_tooltip_text("当前无法读取安装状态，请刷新后再操作。")
        elif action == "remove" and item.get("protected"):
            button.set_sensitive(False)
            button.set_label("系统组件")
            button.set_tooltip_text("此软件由系统管理，不能卸载。")
        elif (action != "remove" and not item.get("enabled", True)
              and item.get("installation_mode") != "user-provided"):
            button.set_sensitive(False)
            button.set_label("暂不可安装")
            button.set_tooltip_text(str(item.get("disabled_reason") or "来源身份尚未固定。"))
        elif (item.get("installation_mode") == "user-provided"
              and not installed.get("installed")):
            button.set_label(
                "选择 Wine 安装包" if item.get("source_id") == "wine-official"
                else "使用本地 DEB")
            button.set_tooltip_text(str(item.get("installation_note") or
                                        "请先从官方渠道取得安装文件，再从本地安装入口确认。"))
            button.connect("clicked", choose_user_artifact, row, button, item)
        elif item.get("source_id") == "wine-official":
            if installed.get("installed"):
                button.set_sensitive(False)
                button.set_label("请在工具箱卸载")
                button.set_tooltip_text("Wine 应用由 Ming 工具箱管理其独立兼容环境。")
            else:
                button.set_label("在工具箱安装")
                button.set_tooltip_text("下载、校验和安装将在 Ming 工具箱中完成。")
                button.connect("clicked", run_item_action, row, button, item)
        else:
            button.connect("clicked", run_item_action, row, button, item)
        action_box = getattr(row, "_action_box", None)
        if action_box is not None:
            action_box.append(button)
        else:
            row.add_suffix(button)
        return button

    def choose_user_artifact(_clicked, row, button, item):
        """Open the native picker and route the selected file to its owner."""
        dialog = Gtk.FileDialog(title=(
            "选择 Wine 安装包" if item.get("source_id") == "wine-official"
            else "选择本地 DEB 软件包"))

        def finish(_dialog, result):
            try:
                selected = dialog.open_finish(result)
                path = selected.get_path()
            except GLib.Error:
                return
            if not path:
                return
            button.set_sensitive(False)
            if item.get("source_id") == "wine-official":
                command = (
                    "/usr/local/bin/ming-toolbox", "--install-windows", path)
                try:
                    controller.process_spawner(command, shell=False)
                    set_row_result(row, button, {
                        "ok": True, "state": "toolbox_handoff_pending",
                        "message": "已打开 Ming 工具箱，请继续确认安装。",
                    })
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    set_row_result(row, button, {
                        "ok": False, "state": "failed", "message": str(exc),
                    })
            else:
                load_local_deb_async(path)

        dialog.open(window, None, finish)

    def build_detail(item):
        clear_results()
        name = str(item.get("name") or item.get("app_id") or "未知软件")
        row = add_message(name, str(item.get("description") or "暂无软件介绍。"))
        action_button(row, item)
        source_name = SOURCES.get(item.get("source_id"), item.get("source_id", "未知来源"))
        identity = item.get("identity") or {}
        add_message("软件来源", "%s；安装前由系统重新解析并校验。" % source_name)
        add_message(
            "版本与身份",
            "%s · %s · %s" % (
                item.get("resolved_version") or item.get("version") or "待解析",
                ", ".join(item.get("architectures") or ["未知架构"]),
                identity.get("type") or "身份待确认",
            ),
        )
        add_message("许可说明", str(item.get("license") or "请查看软件厂商许可协议。"))
        if item.get("installation_note"):
            add_message("安装说明", str(item["installation_note"]))

    def add_software_row(item, forced_action=None, open_detail=None):
        source_name = SOURCES.get(item.get("source_id"), item.get("source_id", ""))
        version = item.get("available_version") or item.get("installed_version") or item.get("version") or ""
        if version == "candidate":
            version = "按仓库解析"
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("ming-store-card")
        card.add_css_class("ming-store-app-card")
        card.set_size_request(240, 184)
        card.set_hexpand(False)
        card.set_vexpand(False)
        icon_name = app_icon_name(item)
        icon_url = str(item.get("icon_url") or "")
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(64)
        icon.set_halign(Gtk.Align.CENTER)
        icon.add_css_class("ming-store-card-icon")
        if icon_url.startswith("file://"):
            try:
                icon.set_from_file(icon_url[7:])
            except (OSError, TypeError, ValueError):
                pass
        card.append(icon)
        title = Gtk.Label(label=str(item.get("name") or item.get("app_id") or "未知软件"))
        title.set_halign(Gtk.Align.CENTER)
        title.set_ellipsize(3)
        title.set_max_width_chars(24)
        title.add_css_class("ming-store-card-title")
        card.append(title)
        summary = str(item.get("summary") or item.get("description") or "暂无软件介绍。")
        summary_label = Gtk.Label(label=summary, wrap=True, xalign=0)
        summary_label.set_lines(2)
        summary_label.set_ellipsize(3)
        summary_label.add_css_class("ming-store-card-summary")
        card.append(summary_label)
        meta = Gtk.Label(
            label=item.get("featured_label") or "%s · %s · %s" % (
                item.get("package_name", item.get("app_id", "")),
                version or "待解析", source_name,
            ), xalign=0,
        )
        meta.set_ellipsize(3)
        meta.add_css_class("ming-store-card-meta")
        card.append(meta)
        action_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        action_box.set_halign(Gtk.Align.END)
        action_box.add_css_class("ming-store-card-actions")
        status_label = Gtk.Label(label="", wrap=True, xalign=0)
        status_label.set_visible(False)
        status_label.add_css_class("ming-store-card-meta")
        card.append(status_label)
        card.append(action_box)
        card._action_box = action_box
        card._status_label = status_label
        detail = Gtk.Button(icon_name="go-next-symbolic", valign=Gtk.Align.CENTER)
        detail.set_tooltip_text("查看软件详情与来源")
        detail.connect("clicked", lambda _button: open_detail() if open_detail else build_detail(item))
        action_box.append(detail)
        if item.get("app_id") and item.get("source_id"):
            action_button(card, item, forced_action=forced_action)
        child = Gtk.FlowBoxChild()
        child.set_halign(Gtk.Align.START)
        child.set_hexpand(False)
        child.set_vexpand(False)
        child.set_size_request(240, 184)
        child.set_child(card)
        results.append(child)
        return card

    def selected_source():
        return source_id_for_selection(current_section["name"], source.get_selected())

    def show_home():
        featured_back.set_visible(False)
        query = search.get_text()
        source_id = selected_source()
        if (not query.strip() and source_id == "all" and current_section["name"] == "official"
                and show_discovery()):
            return
        section = current_section["name"]
        try:
            curated = search_discovery(controller.discovery(), query) if source_id == "all" and section == "official" else []
        except controller.core.InvalidCatalog:
            curated = []
        page_generation["value"] += 1
        generation = page_generation["value"]
        finished = {"value": False}
        timeout_id = {"value": 0}
        clear_results()
        add_message(*home_empty_presentation([], [], refreshing=True), tone="loading")

        def cancel_home_timeout():
            source_id = timeout_id["value"]
            if source_id:
                try:
                    GLib.source_remove(source_id)
                except (TypeError, ValueError):
                    pass
                timeout_id["value"] = 0

        def on_home_timeout():
            if generation != page_generation["value"] or finished["value"]:
                return False
            # A slow provider must not invalidate its own in-flight result:
            # keep the generation valid and only tell the user loading is
            # slow.  The late snapshot/refresh callbacks below still render
            # normally and replace this notice.
            add_message("来源响应较慢", "软件目录仍在加载，完成后会自动显示。", tone="warning")
            timeout_id["value"] = 0
            return False

        timeout_id["value"] = GLib.timeout_add_seconds(
            STORE_HOME_TIMEOUT_SECONDS, on_home_timeout)

        def render_home_page(page, statuses=None, refreshing=False):
            if generation != page_generation["value"] or finished["value"]:
                return
            statuses = controller.last_refresh_status if statuses is None else statuses
            page = page if isinstance(page, dict) else {"items": []}
            items = page.get("items") or []
            clear_results()
            if curated:
                add_featured_cards(curated, show_home)
            if not items and not curated:
                title_subtitle = home_empty_presentation(
                    items, statuses, refreshing=refreshing)
                if title_subtitle:
                    tone = "loading" if refreshing else ("error" if any(
                        not status.get("ok") for status in statuses or ()) else "empty")
                    add_message(*title_subtitle, tone=tone)
                return
            warnings = [status for status in statuses or () if not status.get("ok")]
            for item in items:
                add_software_row(item)
            if warnings:
                add_message("来源暂不可用", warnings[0].get(
                    "message", "正在使用缓存目录，请稍后重试。"), tone="warning")
            if refreshing:
                add_message("正在刷新目录", "已显示缓存或本地目录，联网刷新完成后会自动更新。", tone="loading")
            if page.get("has_more"):
                add_message(
                    "目录较大",
                    "已显示 %d/%d 个软件；请输入关键词继续搜索。" % (
                        len(items), page["total"]),
                )

        def worker():
            try:
                snapshot = controller.inventory_page(
                    query, source_id, limit=80, section=section)
                snapshot_error = None
            except Exception as exc:
                snapshot, snapshot_error = {"items": []}, str(exc)

            def apply_snapshot():
                if generation != page_generation["value"] or finished["value"]:
                    return False
                clear_results()
                if snapshot_error:
                    add_featured_cards(curated, show_home)
                    add_message(*page_load_presentation(error=snapshot_error), tone="error")
                else:
                    render_home_page(snapshot, statuses=(), refreshing=True)
                return False

            GLib.idle_add(apply_snapshot)

            statuses = []
            for provider_id in controller.providers_for_section(section):
                if source_id not in (None, "", "all") and provider_id != source_id:
                    continue
                try:
                    statuses.append(controller.refresh_provider(provider_id))
                except Exception as exc:
                    statuses.append({
                        "source_id": provider_id, "ok": False,
                        "using_cache": False,
                        "message": "来源暂不可用，请稍后重试：%s" % exc,
                    })
            controller.last_refresh_status = statuses
            try:
                refreshed = controller.inventory_page(
                    query, source_id, limit=80, section=section)
                refresh_error = None
            except Exception as exc:
                refreshed, refresh_error = {"items": []}, str(exc)

            def apply_refresh():
                if generation != page_generation["value"] or finished["value"]:
                    return False
                if refresh_error:
                    clear_results()
                    add_featured_cards(curated, show_home)
                    add_message("来源暂不可用", str(refresh_error), tone="error")
                else:
                    render_home_page(refreshed, statuses=statuses, refreshing=False)
                finished["value"] = True
                cancel_home_timeout()
                return False

            GLib.idle_add(apply_refresh)

        threading.Thread(target=worker, name="ming-store-home-loader", daemon=True).start()

    def add_featured_cards(entries, returndest):
        badges = {"微信": "微", "QQ": "QQ", "钉钉": "钉", "飞书": "飞",
                  "腾讯会议": "会", "WPS Office": "W", "百度网盘": "盘", "7-Zip": "7z"}
        for entry in entries:
            status = ("查看安装来源" if entry.get("sources") else
                      "官网另行下载" if entry.get("official_download_page") else "暂无已验证来源")
            name = entry["name"]
            button = Gtk.Button(tooltip_text=name + " · " + status)
            button.add_css_class("ming-store-feature")
            button.set_size_request(234, -1)
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            badge = Gtk.Label(label=badges.get(name, name[:1].upper()), valign=Gtk.Align.CENTER)
            badge.add_css_class("ming-store-feature-badge")
            if entry["category"] in {"办公", "设计", "开发"}:
                badge.add_css_class("work")
            elif entry["category"] == "工具":
                badge.add_css_class("tools")
            line.append(badge)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
            title = Gtk.Label(label=name, xalign=0, ellipsize=3, max_width_chars=24)
            title.add_css_class("ming-store-card-title")
            labels.append(title)
            subtitle = Gtk.Label(label=status, xalign=0, ellipsize=3)
            subtitle.add_css_class("ming-store-feature-subtitle")
            labels.append(subtitle)
            line.append(labels)
            line.append(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            button.set_child(line)
            button.connect("clicked", lambda _button, selected=entry: show_featured_detail(selected, returndest))
            child = Gtk.FlowBoxChild()
            child.set_child(button)
            results.append(child)

    def show_discovery():
        try:
            groups = controller.discovery()
        except controller.core.InvalidCatalog:
            return False
        page_generation["value"] += 1
        clear_results()
        intro.set_visible(True)
        recommendations.set_visible(True)
        add_featured_cards(groups[0]["items"], show_home)
        return True

    def show_featured_detail(entry, returndest):
        back_target["show"] = returndest
        featured_back.set_visible(True)

        def render_variants(variants):
            add_message(entry["name"], entry["category"])
            if entry.get("compatibility_note"):
                add_message("兼容提醒", entry["compatibility_note"], tone="warning")
            homepage = entry.get("official_download_page")
            if homepage:
                row = add_message("厂商官网", "请在官网选择 Linux 软件包；商店不会自动安装。")
                link = Gtk.Button(label="前往官网下载")
                link.connect("clicked", lambda *_args: Gio.AppInfo.launch_default_for_uri(homepage, None))
                row.add_suffix(link)
            if not variants and not homepage:
                add_message("暂无已验证来源", "可返回首页，或选择其他应用。", tone="empty")
            for variant in variants:
                source_name = SOURCES[variant["source_id"]]
                item = variant["item"]
                if item is None:
                    add_message(source_name, variant["reason"], tone="warning")
                    continue
                state = item["_installed_state"]
                version = state.get("version") if state.get("installed") else item.get("resolved_version")
                details = [source_name]
                if version:
                    details.append(("已安装 " if state.get("installed") else "可用版本 ") + version)
                if item.get("apt_index_required"):
                    details.append("首次安装会先联网刷新软件源")
                if variant["source_id"] == "wine-official":
                    details.append("Windows 兼容入口，非兼容性认证")
                if item.get("installation_note"):
                    details.append(item["installation_note"])
                row = add_message(item["name"], " · ".join(details))
                action_button(row, item)

        if not entry["sources"]:
            page_generation["value"] += 1
            clear_results()
            render_variants([])
            return

        def selected_variants():
            if any(source_id == "spark-public" for source_id, _ in entry["sources"]):
                controller.refresh_provider("spark-public")
            return controller.featured_variants(entry)

        load_page_async(selected_variants, render_variants,
                        entry["name"], "尚未接入可用的商店来源。")

    def show_featured():
        featured_back.set_visible(False)
        page_generation["value"] += 1
        clear_results()
        selected = featured_category.get_selected()
        category = featured_categories[selected - 1] if 0 < selected <= len(featured_categories) else None
        try:
            entries = controller.featured_apps(search.get_text(), category,
                                               wine_only=selected == len(featured_categories) + 1)
        except controller.core.InvalidCatalog as exc:
            add_message("精选目录暂不可用", str(exc), tone="error")
            return
        if not entries:
            add_message("没有匹配的软件", "试试其他名称或分类。", tone="empty")
        # Reuse vetted official links and compatibility notes when listing
        # the original featured catalog as well as home-entry cards.
        try:
            curated = {entry["name"]: entry for group in controller.discovery() for entry in group["items"]}
        except controller.core.InvalidCatalog:
            curated = {}
        add_featured_cards([curated.get(entry["name"], entry) for entry in entries], show_featured)

    def show_categories():
        page_generation["value"] += 1
        clear_results()
        featured_back.set_visible(False)
        try:
            groups = controller.discovery()[1:]
        except controller.core.InvalidCatalog:
            groups = []
        for group in groups:
            row = add_message(group["title"], "已整理 %d 个常用应用" % len(group["items"]))
            button = Gtk.Button(label="查看分类", valign=Gtk.Align.CENTER)

            def open_group(_button, selected=group):
                def render_group():
                    page_generation["value"] += 1
                    clear_results()
                    back_target["show"] = show_categories
                    featured_back.set_visible(True)
                    add_message(selected["title"], "选一款应用查看来源与兼容信息。")
                    add_featured_cards(selected["items"], render_group)
                render_group()

            button.connect("clicked", open_group)
            row.add_suffix(button)
        directory = add_message("更多软件分类", "展开当前来源中的完整分类。")
        more = Gtk.Button(label="浏览全部分类", valign=Gtk.Align.CENTER)
        directory.add_suffix(more)

        def open_directory(_button):
            section = current_section["name"]
            back_target["show"] = show_categories
            featured_back.set_visible(True)

            def render_directory(grouped):
                for category, items in sorted(grouped.items()):
                    row = add_message(category, "%d 个软件" % len(items))
                    button = Gtk.Button(label="查看", valign=Gtk.Align.CENTER)

                    def open_category(_clicked, selected_category=category):
                        back_target["show"] = lambda: open_directory(None)
                        load_page_async(
                            lambda: [item for item in controller.inventory("", section=section)
                                     if selected_category in (item.get("categories") or ["其他"])],
                            lambda selected_items: [add_software_row(item) for item in selected_items],
                            "分类为空", "该分类当前没有可用软件。",
                        )

                    button.connect("clicked", open_category)
                    row.add_suffix(button)

            load_page_async(lambda: controller.categories(section=section), render_directory,
                            "暂无分类", "软件目录当前为空。")

        more.connect("clicked", open_directory)

    def filtered_management(items, query):
        terms = query.casefold().split()
        return [item for item in items if all(
            term in (" ".join(str(item.get(key) or "") for key in ("name", "package_name", "app_id"))).casefold()
            for term in terms)]

    def show_installed():
        query = search.get_text()
        load_page_async(
            lambda: filtered_management(controller.installed_apps(section=current_section["name"]), query),
            lambda items: [add_software_row(item, forced_action="remove") for item in items],
            "没有匹配的已安装软件", "试试其他关键词，或回到首页安装软件。",
        )

    def show_updates():
        query = search.get_text()
        load_page_async(
            lambda: filtered_management(controller.available_updates(section=current_section["name"]), query),
            lambda items: [add_software_row(item, forced_action="update") for item in items],
            "没有匹配的可用更新", "已安装软件当前没有可验证的新版本，或没有匹配所输入的名称。",
        )

    flathub_job = {"pending": False}

    def show_sources():
        if flathub_job["pending"]:
            page_generation["value"] += 1
            clear_results()
            add_message("正在处理 Flathub 软件", "首次下载运行时可能需要几分钟。可以浏览其他页面，完成后这里会刷新。", tone="loading")
            return

        def load():
            status = controller.flathub_action("status")
            if status.get("available") and status.get("enabled"):
                return status, controller.flathub_action("catalog"), controller.flathub_action("list")
            return status, {}, {}

        def run_source_action(action, app_id=None):
            button_name = {"enable": "启用", "install": "安装", "update": "更新", "remove": "卸载"}[action]

            def confirm(body):
                dialog = Adw.MessageDialog.new(window, button_name + " Flathub？" if app_id is None
                                               else button_name + "此应用？", body)
                if hasattr(dialog, "set_body_use_markup"):
                    dialog.set_body_use_markup(False)
                dialog.add_response("cancel", "取消")
                dialog.add_response("ok", button_name)
                dialog.set_default_response("cancel")
                dialog.set_close_response("cancel")
                dialog.set_response_appearance(
                    "ok", Adw.ResponseAppearance.DESTRUCTIVE if action == "remove"
                    else Adw.ResponseAppearance.SUGGESTED)

                def confirmed(_dialog, answer):
                    if answer != "ok":
                        return

                    if flathub_job["pending"]:
                        return
                    flathub_job["pending"] = True
                    show_sources()

                    def worker():
                        try:
                            result = controller.flathub_action(action, app_id, confirmed=True)
                        except Exception as exc:
                            result = {"error": str(exc)}

                        def finish():
                            flathub_job["pending"] = False
                            if current_page["name"] != "sources":
                                return False
                            message = result.get("error")
                            clear_results()
                            add_message("未完成" if message else "操作已完成",
                                        message or "已核对当前账号中的软件状态。",
                                        tone="error" if message else "success")
                            refresh_button = Gtk.Button(label="查看最新状态")
                            refresh_button.connect("clicked", lambda *_args: show_sources())
                            add_message("Flathub", "只管理当前账号的 Flatpak 应用。").add_suffix(refresh_button)
                            return False

                        GLib.idle_add(finish)

                    threading.Thread(target=worker, name="ming-store-flathub-write", daemon=True).start()

                dialog.connect("response", confirmed)
                dialog.present()

            if action == "install":
                def planned(result):
                    if result.get("error"):
                        add_message("无法计算安装信息", result["error"], tone="warning")
                        return
                    sizes = []
                    for label, key in (("应用", "remote_info"), ("基础运行时", "runtime_info")):
                        match = re.search(r"(?mi)^\s*Download:\s*([\d.,]+\s*[KMGT]?B)\b",
                                          str(result.get(key, "")))
                        if match:
                            sizes.append(label + "约 " + match.group(1))
                    if result.get("runtime_installed"):
                        sizes.append("当前账号已具备基础运行时")
                    confirm("；".join(sizes) + ("。\n" if sizes else "") +
                            "首次安装可能还会下载显卡与语言扩展。软件只装到当前账号。")
                load_page_async(lambda: controller.flathub_action("plan", app_id),
                                planned, "未取得估算", "请刷新后再试。")
            else:
                body = ("签名验证保持开启。只为当前账号添加来源，不改变星火、Debian 或系统更新。"
                        if action == "enable" else "只操作当前账号从此来源安装的应用；不会自动清理共用运行时。")
                confirm(body)

        def render(payload):
            status, catalog, installed = payload
            row = add_message("Flathub（可选）", "用户级安装，独立于普通 DEB。首次使用可能需要下载额外运行时。")
            if status.get("error"):
                add_message("来源暂不可用", status["error"], tone="warning")
                return
            if not status.get("available"):
                add_message("尚未安装 Flatpak", "可先从 Debian 安装 Flatpak，再回来启用；商店不会自动启用。")
                return
            if not status.get("enabled"):
                button = Gtk.Button(label="启用来源", valign=Gtk.Align.CENTER)
                button.connect("clicked", lambda *_args: run_source_action("enable"))
                row.add_suffix(button)
                return
            if catalog.get("error") or installed.get("error"):
                add_message("无法读取软件状态", catalog.get("error") or installed.get("error"), tone="warning")
                return
            managed, other = installed.get("managed", {}), set(installed.get("other_origins", ()))
            for entry in catalog.get("applications", []):
                app_id = entry["app_id"]
                if app_id in other:
                    add_message(entry["name"], "已通过其它源安装，不在这里接管。")
                    continue
                state = managed.get(app_id)
                item = add_message(entry["name"],
                                   ("已安装 " + str(state.get("version") or "") if state else "可查看安装大小")
                                   + " · Flathub · 仅当前账号")
                for action, label in (("update", "更新"), ("remove", "卸载")) if state else (("install", "查看安装信息"),):
                    button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
                    button.connect("clicked", lambda _btn, act=action, ident=app_id: run_source_action(act, ident))
                    item.add_suffix(button)

        load_page_async(load, render, "没有来源数据", "请稍后重试。")

    def show_logs(_button=None):
        page_generation["value"] += 1
        clear_results()
        records = controller.read_log(limit=100)
        if not records:
            add_message("暂无商店日志", "完成一次软件操作后会在这里显示脱敏记录。")
        for record in reversed(records):
            add_message(
                str(record.get("app_id") or "系统记录"),
                "%s · %s" % (record.get("state", "unknown"), record.get("message") or record.get("detail") or ""),
            )

    def run_diagnostic(button, upload=False, confirmed=False):
        button.set_sensitive(False)
        button.set_label("处理中")

        def worker():
            result = controller.run_diagnostic(upload=upload, confirmed=confirmed)

            def finish():
                button.set_sensitive(True)
                button.set_label("上传脱敏诊断" if upload else "生成脱敏诊断")
                add_message("诊断结果", result.get("message") or "诊断操作未完成。")
                return False

            GLib.idle_add(finish)

        threading.Thread(target=worker, name="ming-store-diagnostic", daemon=True).start()

    def confirm_diagnostic_upload(button):
        dialog = Adw.MessageDialog.new(
            window, "上传脱敏诊断？",
            "只会在你确认后上传诊断包。上传前客户端会脱敏，服务器还会再次检查。",
        )
        dialog.add_response("cancel", "取消")
        dialog.add_response("upload", "确认上传")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def response(_dialog, response_id):
            if response_id == "upload":
                run_diagnostic(button, upload=True, confirmed=True)

        dialog.connect("response", response)
        dialog.present()

    def show_failures():
        page_generation["value"] += 1
        clear_results()
        tools = add_message("日志与诊断", "日志只显示脱敏内容；上传必须再次确认。")
        log_button = Gtk.Button(label="查看日志", valign=Gtk.Align.CENTER)
        log_button.connect("clicked", show_logs)
        bundle_button = Gtk.Button(label="生成脱敏诊断", valign=Gtk.Align.CENTER)
        bundle_button.connect("clicked", run_diagnostic, False, False)
        upload_button = Gtk.Button(label="上传脱敏诊断", valign=Gtk.Align.CENTER)
        upload_button.connect("clicked", confirm_diagnostic_upload)
        tools.add_suffix(log_button)
        tools.add_suffix(bundle_button)
        tools.add_suffix(upload_button)
        records = controller.failure_records(controller.result_journal_path())
        if not records:
            add_message("暂无失败记录", "失败、授权取消和刷新警告会显示在这里。")
        for record in reversed(records):
            row = add_message(
                str(record.get("app_id") or "未知软件"),
                str(record.get("message") or record.get("state") or "操作未完成。"),
            )
            if record.get("provider") and record.get("app_id"):
                item = {
                    "app_id": record["app_id"], "source_id": record["provider"],
                    "enabled": True,
                }
                action = "refresh" if record.get("state") == "refresh_warning" else record.get("action")
                if action in ("install", "update", "remove", "refresh"):
                    action_button(row, item, forced_action=action)

    def render_local_deb(path, detail):
        clear_results()
        row = add_message(
            "本地 DEB：" + detail["package"],
            "%s · %s" % (detail["version"], detail["architecture"]),
        )
        add_message("来源说明", "这是用户选择的本地文件，不属于受信软件目录；确认来源后才会请求授权。")
        add_message("安装说明", detail["notice"])
        button = Gtk.Button(label="确认并安装", valign=Gtk.Align.CENTER)
        row.add_suffix(button)

        def run_local_action(_clicked):
            button.set_sensitive(False)
            button.set_label("等待授权")

            def worker():
                try:
                    result = controller.install_local_deb(path)
                except Exception as exc:
                    result = {"ok": False, "state": "failed", "message": str(exc)}
                GLib.idle_add(set_row_result, row, button, result)

            threading.Thread(target=worker, name="ming-store-local-deb", daemon=True).start()

        button.connect("clicked", run_local_action)

    def load_local_deb_async(path):
        page_generation["value"] += 1
        generation = page_generation["value"]
        clear_results()
        add_message("正在检查本地 DEB", "正在读取包名、版本和架构，不会直接执行该文件。", tone="loading")

        def worker():
            try:
                detail, error = controller.local_deb_detail(path), None
            except Exception as exc:
                detail, error = None, str(exc)

            def apply():
                if generation != page_generation["value"]:
                    return False
                if error:
                    clear_results()
                    add_message("无法读取本地 DEB", error, tone="error")
                else:
                    render_local_deb(path, detail)
                return False

            GLib.idle_add(apply)

        threading.Thread(target=worker, name="ming-store-deb-inspector", daemon=True).start()

    def show_page(name):
        if current_page["name"] != name:
            search.set_text("")
        current_page["name"] = name
        scroller.get_vadjustment().set_value(0)
        is_featured = name == "featured"
        featured_category.set_visible(is_featured)
        featured_back.set_visible(False)
        section_box.set_visible(not is_featured)
        source.set_visible(not is_featured)
        refresh_catalog.set_visible(name == "home")
        source.set_visible(name == "home")
        section_box.set_visible(name == "home")
        search.set_visible(name in {"home", "featured", "installed", "updates"})
        {
            "home": show_home,
            "featured": show_featured,
            "categories": show_categories,
            "installed": show_installed,
            "updates": show_updates,
            "failures": show_failures,
            "sources": show_sources,
        }.get(name, show_home)()
        if split.get_collapsed():
            split.set_show_sidebar(False)

    def on_navigation(_listbox, row):
        if row is not None:
            show_page(getattr(row, "page_name", "home"))

    sidebar.connect("row-selected", on_navigation)

    def navigate_to(name):
        sidebar.select_row(sidebar.get_row_at_index(NAVIGATION.index(name)))

    browse_button.connect("clicked", lambda _button: navigate_to("categories"))
    manage_button.connect("clicked", lambda _button: navigate_to("installed"))
    def on_search_changed(*_args):
        if current_page["name"] == "featured":
            show_featured()
        elif current_page["name"] == "home":
            show_home()
        elif current_page["name"] == "installed":
            show_installed()
        elif current_page["name"] == "updates":
            show_updates()

    search.connect("search-changed", on_search_changed)
    featured_category.connect("notify::selected", lambda *_args: show_featured())
    featured_back.connect("clicked", lambda _button: (back_target["show"] or show_featured)())
    source.connect("notify::selected", lambda *_args: show_home() if current_page["name"] == "home" else None)
    def refresh_current_catalog(_button):
        refresh_catalog.set_sensitive(False)
        generation = page_generation["value"]
        def worker():
            error = None
            try:
                controller.refresh_section(current_section["name"], force=True)
            except Exception as exc:
                error = str(exc)

            def finish():
                refresh_catalog.set_sensitive(True)
                if generation != page_generation["value"]:
                    return False
                if error:
                    clear_results()
                    add_message("来源暂不可用", error, tone="error")
                else:
                    show_page(current_page["name"])
                return False

            GLib.idle_add(finish)
        threading.Thread(target=worker, name="ming-store-catalog-refresh", daemon=True).start()
    refresh_catalog.connect("clicked", refresh_current_catalog)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    content.append(controls)
    content.append(split)
    toolbar = Adw.ToolbarView()
    toolbar.add_top_bar(header)
    toolbar.set_content(content)
    window.set_content(toolbar)
    source.set_visible(True)
    if local_deb:
        load_local_deb_async(local_deb)
    else:
        sidebar.select_row(sidebar.get_row_at_index(0))
    return window


def configure_store_renderer(environ=None):
    """Prefer the software GTK renderer on Ming's X11 desktop."""
    environ = os.environ if environ is None else environ
    backend = environ.get("GDK_BACKEND", "").split(",", 1)[0].strip().lower()
    session = environ.get("XDG_SESSION_TYPE", "").strip().lower()
    x11 = backend == "x11" or (not backend and (
        session == "x11" or (not session and environ.get("DISPLAY") and
                             not environ.get("WAYLAND_DISPLAY"))
    ))
    if x11:
        # Unaccelerated X11 guests can map GTK4 windows but present only
        # black frames. Honor any deliberate renderer override.
        environ.setdefault("GSK_RENDERER", "cairo")


def _prepare_x11_store_window_background(window):
    """Paint the native Store surface with its canvas color before X11 maps it."""
    try:
        import ctypes
        import gi
        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11
        display = window.get_display()
        if (not isinstance(display, GdkX11.X11Display) or display.is_composited()
                or not window.has_css_class("ming-store")):
            return False
        found, canvas = window.get_style_context().lookup_color("canvas")
        if not found:
            return False

        class XColor(ctypes.Structure):
            _fields_ = (("pixel", ctypes.c_ulong), ("red", ctypes.c_ushort),
                        ("green", ctypes.c_ushort), ("blue", ctypes.c_ushort),
                        ("flags", ctypes.c_char), ("pad", ctypes.c_char))

        x11 = ctypes.CDLL("libX11.so.6")
        display_pointer = ctypes.c_void_p
        xid_type = ctypes.c_ulong
        signatures = (
            ("XOpenDisplay", display_pointer, (ctypes.c_char_p,)),
            ("XDefaultScreen", ctypes.c_int, (display_pointer,)),
            ("XDefaultColormap", xid_type, (display_pointer, ctypes.c_int)),
            ("XAllocColor", ctypes.c_int, (display_pointer, xid_type, ctypes.POINTER(XColor))),
            ("XSetWindowBackground", ctypes.c_int, (display_pointer, xid_type, xid_type)),
            ("XSync", ctypes.c_int, (display_pointer, ctypes.c_int)),
            ("XCloseDisplay", ctypes.c_int, (display_pointer,)),
        )
        for name, result, arguments in signatures:
            fn = getattr(x11, name)
            fn.restype, fn.argtypes = result, arguments
        # Cairo has not submitted its first frame when XFWM maps this window.
        # Give the actual X drawable its existing CSS canvas, not an overlay.
        window.realize()
        surface = window.get_surface()
        xid = surface.get_xid() if isinstance(surface, GdkX11.X11Surface) else 0
        if not xid:
            return False
        # Flush GTK's window creation before opening a second X connection.
        display.sync()
        conn = x11.XOpenDisplay(display.get_name().encode())
        if not conn:
            return False
        try:
            colormap = x11.XDefaultColormap(conn, x11.XDefaultScreen(conn))
            color = XColor(0, *(round(component * 65535)
                               for component in (canvas.red, canvas.green, canvas.blue)),
                           b"\x07", b"\x00")
            if not x11.XAllocColor(conn, colormap, ctypes.byref(color)):
                return False
            x11.XSetWindowBackground(conn, xid, color.pixel)
            x11.XSync(conn, 0)
            return True
        finally:
            x11.XCloseDisplay(conn)
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        # With no native X11 helper, let GTK present normally.
        return False


def run_gui(initial_query="", local_deb=None):
    configure_store_renderer()
    status = gtk_dependency_status()
    if not status["ok"]:
        print(json.dumps(status, ensure_ascii=False), file=sys.stderr)
        return 2
    from gi.repository import Adw, Gdk, Gtk

    application = Adw.Application(application_id=APP_ID)

    def activate(app):
        provider = Gtk.CssProvider()
        provider.load_from_data(MING_MINT_CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        try:
            controller = StoreController()
            window = _build_window(
                app, controller, initial_query=initial_query, local_deb=local_deb)
        except Exception as exc:
            window = Adw.ApplicationWindow(application=app)
            window.set_title(APP_NAME)
            window.set_content(Gtk.Label(label="商店暂不可用：%s" % exc, wrap=True))
        _prepare_x11_store_window_background(window)
        window.present()

    application.connect("activate", activate)
    return application.run([])


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--search", default="")
    parser.add_argument("--featured", action="store_true", help="输出精选软件清单（JSON）")
    parser.add_argument("--inspect-deb")
    parser.add_argument("--local-deb")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args(argv)
    if args.featured:
        try:
            print(json.dumps(StoreController().featured_apps(args.search), ensure_ascii=False, indent=2))
        except (OSError, RuntimeError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0
    if args.status:
        print(json.dumps(gtk_dependency_status(), ensure_ascii=False))
        return 0
    local_deb = args.local_deb or args.inspect_deb
    if args.inspect_deb:
        try:
            result = StoreController().local_deb_detail(args.inspect_deb)
        except (OSError, RuntimeError, ValueError) as exc:
            print(json.dumps({"ok": False, "state": "inspection_failed", "error": str(exc)}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0
    return run_gui(args.search, local_deb=args.local_deb)


if __name__ == "__main__":
    raise SystemExit(main())
