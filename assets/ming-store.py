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
NAVIGATION = ("home", "featured", "categories", "installed", "updates", "failures")
NAVIGATION_LABELS = {
    "home": "首页",
    "featured": "精选 50 款",
    "categories": "分类",
    "installed": "已安装",
    "updates": "更新",
    "failures": "失败记录",
}
SOURCES = {
    "all": "全部来源",
    "ming-official": "Ming 官方",
    "debian-apt": "Debian / Ming 仓库",
    "vendor-official": "厂商官方",
    "wine-official": "Ming Wine 兼容目录",
}
STORE_SECTIONS = ("official",)
STORE_SECTION_LABELS = {"official": "官方软件与下载"}
SECTION_PROVIDERS = {
    "official": ("ming-official", "debian-apt", "vendor-official"),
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
.ming-store-app-card { width: 240px; min-width: 240px; max-width: 240px; min-height: 218px; }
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
.ming-deb-review {
    background: #fbfdfc;
    color: #1c3632;
    font-family: "Noto Sans CJK SC", sans-serif;
    font-size: 15px;
    padding: 18px 30px 24px;
}
.ming-deb-review .deb-caption { font-size: 16px; font-weight: 700; }
.ming-deb-review .deb-heading { font-size: 26px; font-weight: 750; }
.ming-deb-review .deb-muted { color: #59736c; }
.ming-deb-review .deb-accent { color: #07745a; }
.ming-deb-review .deb-icon {
    background: linear-gradient(145deg, #20a37c, #087259);
    color: white;
    border-radius: 18px;
    padding: 15px;
    box-shadow: 0 2px 4px alpha(#113b2d, .14);
}
.ming-deb-review .deb-metadata { border: 1px solid #d7e6e0; border-radius: 16px; padding: 16px 18px; }
.ming-deb-review .deb-notice { color: #88480c; background: #fff3e1; border-radius: 15px; padding: 15px 18px; }
.ming-deb-review .deb-notice .deb-body { font-size: 14px; }
.ming-deb-review .deb-error { color: #a43329; }
.ming-deb-review .deb-actions button { min-height: 34px; padding: 5px 18px; border-radius: 11px; }
.ming-deb-review .deb-actions button.deb-cancel { background: white; color: #24443b; border: 1px solid #c8dbd4; }
.ming-deb-review .deb-actions button.deb-confirm { background: #08745b; color: white; font-weight: 700; }
.ming-deb-review .deb-actions button.deb-confirm:hover { background: #065f4b; }
.ming-deb-review .deb-actions button.deb-details { padding: 4px; color: #08745b; }
.ming-deb-review .deb-actions button:disabled { opacity: .55; }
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
    """Return provider IDs exposed by the active top-level store section.

    The UI exposes one official catalog. Live third-party repository adapters
    are intentionally absent from this user-facing path.
    """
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
        self.catalog = catalog if catalog is not None else self.core.default_catalog()
        self.deb_inspector = deb_inspector or self._inspect_deb
        self.command_runner = command_runner or subprocess.run
        self.process_spawner = process_spawner or subprocess.Popen
        self.version_comparator = version_comparator or self._version_is_newer
        self.last_refresh_status = []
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
                    resolved = provider.resolve(app_id)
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
        for current in source_ids:
            for item in self.catalog.search(str(query or "").strip(), source_id=current):
                identity = (current, item.get("package_name") or item.get("app_id"))
                if identity in seen:
                    continue
                seen.add(identity)
                result.append(item)
        return result

    def refresh_section(self, section):
        statuses = []
        for source_id in self.providers_for_section(section):
            statuses.append(self.refresh_provider(source_id))
        self.last_refresh_status = statuses
        return statuses

    def refresh_provider(self, source_id):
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

    def inventory(self, query="", source_id=None, section=None):
        inventory = []
        matches = self.search_section(query, section, source_id) if section else self.search(query, source_id)
        for item in matches:
            current = dict(item)
            try:
                state = self.catalog.installed_state(
                    current["source_id"], current["app_id"])
            except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                state = {
                    "installed": False, "version": None,
                    "architecture": None, "state": "status_unavailable",
                }
            current["_installed_state"] = state
            inventory.append(current)
        return inventory

    def inventory_page(self, query="", source_id=None, limit=80, offset=0, section=None):
        """Read a bounded page without losing the full-catalog search index."""
        try:
            page_size = max(1, min(int(limit), 200))
            start = max(0, int(offset))
        except (TypeError, ValueError):
            page_size, start = 80, 0
        matches = self.search_section(query, section, source_id) if section else self.search(query, source_id)
        selected = matches[start:start + page_size]
        inventory = []
        for item in selected:
            current = dict(item)
            try:
                state = self.catalog.installed_state(
                    current["source_id"], current["app_id"])
            except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                state = {
                    "installed": False, "version": None,
                    "architecture": None, "state": "status_unavailable",
                }
            current["_installed_state"] = state
            inventory.append(current)
        return {
            "items": inventory,
            "total": len(matches),
            "offset": start,
            "limit": page_size,
            "has_more": start + len(selected) < len(matches),
        }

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
                "readback_failed", "refresh_warning", "live_blocked",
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
        try:
            completed = subprocess.run(
                [
                    "dpkg-deb", "--field", str(path),
                    "Package", "Version", "Architecture", "Description",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                timeout=15, check=False, shell=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            raise ValueError("无法读取 DEB 软件信息。") from exc
        if completed.returncode != 0:
            raise ValueError("无法读取 DEB 软件信息。")

        required = {"package", "version", "architecture"}
        expected = required | {"description"}
        fields = {}
        description = []
        current = None
        # dpkg-deb labels the fields and may emit them in a different order.
        for line in completed.stdout.rstrip("\n").split("\n"):
            if line.startswith((" ", "\t")):
                if current != "description":
                    raise ValueError("DEB 软件信息格式无效。")
                continuation = line[1:].rstrip()
                description.append("" if continuation == "." else continuation)
                continue
            name, separator, value = line.partition(":")
            current = name.lower()
            if not separator or current not in expected or current in fields:
                raise ValueError("DEB 软件信息格式无效。")
            fields[current] = value.strip()

        if not all(fields.get(name) for name in required):
            raise ValueError("DEB 软件信息不完整。")
        if "description" in fields:
            fields["description"] = "\n".join([fields["description"]] + description).strip()
        return fields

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
        version = str(details.get("version") or "")
        architecture = str(details.get("architecture") or "")
        if not self.core.SAFE_PACKAGE.fullmatch(package):
            raise ValueError("DEB 包名无效。")
        if not re.fullmatch(r"[0-9A-Za-z.+:~\-]+", version):
            raise ValueError("DEB 版本无效。")
        if architecture not in ("amd64", "all"):
            raise ValueError("该 DEB 架构不受支持。")
        return {
            "ok": True,
            "state": "review_required",
            "source_type": "local-deb",
            "path": str(path.resolve()),
            "package": package,
            "version": version,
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
            item = provider.resolve(app_id)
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
            self, action, source_id, app_id, timeout=960,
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


def _local_deb_stamp(path):
    """Notice replacements between displaying a local file and authorizing it."""
    info = pathlib.Path(path).lstat()
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)


def _local_deb_outcome(result):
    """A launcher or refresh warning after install must not offer to reinstall."""
    state = result.get("state")
    if state == "installed" and result.get("ok") is True:
        return "complete", "软件已安装。"
    if result.get("installed") is True and state in (
            "installed_without_launcher", "installed_with_refresh_warning"):
        return "warning", result.get("error") or "软件已安装，请检查桌面启动入口。"
    message = result.get("message") or result.get("error")
    if state == "authorization_failed" and not message:
        message = "授权未完成，请确认后重试。"
    return "retry", message or "无法确认安装结果，请检查系统安装状态后重试。"


def _present_local_deb(window, controller, path, standalone=False):
    """Review an untrusted file without touching the install path until confirmation."""
    from gi.repository import Adw, Gio, GLib, Gtk, Pango

    dialog = Adw.Dialog(title="软件安装", content_width=596, content_height=560)
    dialog.set_presentation_mode(Adw.DialogPresentationMode.FLOATING)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    body.add_css_class("ming-deb-review")
    dialog.set_child(body)

    def label(text, style="", **options):
        widget = Gtk.Label(label=text, xalign=0, **options)
        if style:
            widget.add_css_class(style)
        if options.get("wrap"):
            widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        return widget

    def package_icon(size):
        icon = Gio.ThemedIcon.new_from_names([
            "package-x-generic-symbolic", "application-x-addon-symbolic",
            "system-software-install-symbolic", "folder-symbolic"])
        return Gtk.Image(gicon=icon, pixel_size=size, valign=Gtk.Align.CENTER)

    header = Gtk.Box(spacing=10)
    symbol = package_icon(20)
    symbol.add_css_class("deb-accent")
    header.append(symbol)
    header.append(label("软件安装", "deb-caption", hexpand=True))
    close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="关闭")
    close.add_css_class("flat")
    header.append(close)
    body.append(header)

    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                vexpand=True, propagate_natural_height=True, max_content_height=465)
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=17)
    scroll.set_child(content)
    body.append(scroll)
    heading = Gtk.Box(spacing=18)
    icon = package_icon(42)
    icon.add_css_class("deb-icon")
    heading.append(icon)
    titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True,
                     valign=Gtk.Align.CENTER)
    name = label("正在读取安装包…", "deb-heading", ellipsize=Pango.EllipsizeMode.END)
    version = label("", "deb-muted", ellipsize=Pango.EllipsizeMode.END)
    titles.append(name)
    titles.append(version)
    heading.append(titles)
    content.append(heading)

    grid = Gtk.Grid(column_spacing=30, row_spacing=12, visible=False)
    grid.add_css_class("deb-metadata")
    values = []
    for index, caption in enumerate(("文件名", "文件位置", "安装包大小", "软件包架构")):
        grid.attach(label(caption, "deb-muted"), 0, index, 1, 1)
        value = label("", hexpand=True, selectable=True, ellipsize=Pango.EllipsizeMode.MIDDLE)
        values.append(value)
        grid.attach(value, 1, index, 1, 1)
    content.append(grid)
    notice = Gtk.Box(spacing=12)
    notice.add_css_class("deb-notice")
    notice.append(Gtk.Image(icon_name="dialog-warning-symbolic", pixel_size=21, valign=Gtk.Align.START))
    notice_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
    notice_text.append(label("请确认软件来源", "deb-caption"))
    notice_text.append(label("此文件来自本地，尚未验证发布者。请仅安装从可信渠道获取的软件。",
                             "deb-body", wrap=True))
    notice.append(notice_text)
    content.append(notice)
    description = label("", wrap=True, selectable=True, visible=False)
    content.append(description)
    feedback = Gtk.Box(spacing=10, visible=False)
    spinner = Gtk.Spinner()
    feedback.append(spinner)
    status = label("", wrap=True)
    feedback.append(status)
    body.append(feedback)

    actions = Gtk.Box(spacing=12)
    actions.add_css_class("deb-actions")
    details = Gtk.ToggleButton(sensitive=False)
    details.add_css_class("flat")
    details.add_css_class("deb-details")
    detail_title = Gtk.Box(spacing=5)
    detail_title.append(label("查看安装详情"))
    arrow = Gtk.Image(icon_name="pan-down-symbolic")
    detail_title.append(arrow)
    details.set_child(detail_title)
    actions.append(details)
    actions.append(Gtk.Box(hexpand=True))
    cancel = Gtk.Button(label="取消")
    cancel.add_css_class("deb-cancel")
    actions.append(cancel)
    confirm = Gtk.Button(sensitive=False)
    confirm.add_css_class("deb-confirm")
    confirm_title = Gtk.Box(spacing=7)
    lock = Gtk.Image(icon_name="changes-prevent-symbolic")
    confirm_title.append(lock)
    confirm_text = label("授权并安装")
    confirm_title.append(confirm_text)
    confirm.set_child(confirm_title)
    actions.append(confirm)
    body.append(actions)

    phase = "loading"
    reviewed = None

    def toggle_details(button):
        expanded = button.get_active()
        description.set_visible(expanded)
        arrow.set_from_icon_name("pan-up-symbolic" if expanded else "pan-down-symbolic")
        if expanded:
            description.grab_focus()

    def closed(_dialog):
        nonlocal phase
        phase = "closed"
        if standalone:
            window.close()

    def set_status(message, style="deb-muted"):
        for css_class in ("deb-muted", "deb-error", "deb-accent"):
            status.remove_css_class(css_class)
        status.add_css_class(style)
        status.set_text(str(message)[:320])
        spinner.set_visible(phase == "installing")
        spinner.set_spinning(phase == "installing")
        feedback.set_visible(bool(message))

    def inspected(detail, stamp, error):
        nonlocal reviewed, phase
        if phase != "loading":
            return False
        if error:
            phase = "inspection_failed"
            name.set_text("无法读取安装包")
            version.set_text(pathlib.Path(path).name)
            set_status(error, "deb-error")
            lock.set_visible(False)
            confirm_text.set_text("重新读取")
            confirm.set_sensitive(True)
            return False
        reviewed = stamp
        source = pathlib.Path(detail["path"])
        name.set_text("安装 " + detail["package"])
        name.set_tooltip_text(detail["package"])
        version.set_text("版本 " + detail["version"] + "　·　本地安装包")
        fields = (source.name, str(source.parent), GLib.format_size(stamp[-1]),
                  detail["architecture"])
        for widget, value in zip(values, fields):
            widget.set_text(value)
            widget.set_tooltip_text(value)
        grid.set_visible(True)
        description.set_text("\n".join(filter(None, [
            "包名　" + detail["package"], "版本　" + detail["version"],
            "路径　" + str(source), detail["notice"], detail["description"][:4096]])))
        details.set_sensitive(True)
        phase = "review"
        lock.set_visible(True)
        confirm_text.set_text("授权并安装")
        live = controller.live_mode()
        set_status("Live 模式只能浏览，请先安装系统并完成账户设置。" if live else "")
        confirm.set_sensitive(not live)
        if live:
            phase = "blocked"
        return False

    def inspect():
        nonlocal phase
        phase = "loading"
        confirm.set_sensitive(False)
        details.set_active(False)
        details.set_sensitive(False)
        grid.set_visible(False)
        name.set_text("正在读取安装包…")
        version.set_text("")
        set_status("")

        def worker():
            try:
                stamp = _local_deb_stamp(path)
                detail = controller.local_deb_detail(path)
                if stamp != _local_deb_stamp(path):
                    raise ValueError("文件在读取时已变化，请重新读取。")
                GLib.idle_add(inspected, detail, stamp, "")
            except Exception as exc:
                GLib.idle_add(inspected, None, None, str(exc) or "无法读取本地文件。")

        try:
            threading.Thread(target=worker, name="ming-store-deb-inspector", daemon=True).start()
        except RuntimeError:
            inspected(None, None, "无法启动安装包检查，请重试。")

    def finished(result):
        nonlocal phase
        if phase != "installing":
            return False
        dialog.set_can_close(True)
        close.set_sensitive(True)
        cancel.set_sensitive(True)
        outcome, message = _local_deb_outcome(result)
        if outcome == "retry":
            changed = result.get("state") == "file_changed"
            phase = "inspection_failed" if changed else "review"
            lock.set_visible(not changed)
            confirm_text.set_text("重新读取" if changed else "重试安装")
            confirm.set_sensitive(True)
            set_status(message, "deb-error")
        else:
            phase = "complete"
            set_status(message, "deb-accent" if outcome == "complete" else "deb-error")
            cancel.set_label("完成")
            confirm.set_visible(False)
        return False

    def submit(_button):
        nonlocal phase
        if phase == "inspection_failed":
            inspect()
            return
        if phase != "review":
            return
        phase = "installing"
        dialog.set_can_close(False)
        for button in (cancel, confirm, close):
            button.set_sensitive(False)
        confirm_text.set_text("正在处理…")
        set_status("正在请求系统授权并安装软件，请等待系统返回结果。")

        def worker():
            try:
                if reviewed != _local_deb_stamp(path):
                    result = {"state": "file_changed", "message": "安装包已变化，请重新读取并确认。"}
                else:
                    result = controller.install_local_deb(path)
            except Exception as exc:
                result = {"state": "failed", "message": str(exc)}
            GLib.idle_add(finished, result)

        try:
            threading.Thread(target=worker, name="ming-store-local-deb", daemon=True).start()
        except RuntimeError:
            finished({"state": "failed", "message": "无法启动安装任务，请重试。"})

    details.connect("toggled", toggle_details)
    cancel.connect("clicked", lambda _button: dialog.close())
    close.connect("clicked", lambda _button: dialog.close())
    confirm.connect("clicked", submit)
    dialog.connect("closed", closed)
    dialog.set_focus(cancel)
    dialog.present(window)
    inspect()
    return dialog


def _build_window(application, controller, initial_query="", local_deb=None):
    from gi.repository import Adw, Gio, GLib, Gtk

    window = Adw.ApplicationWindow(application=application)
    if os.environ.get("MING_LOW_RESOURCE") == "1":
        window.add_css_class("ming-low-resource")
    if os.environ.get("MING_REDUCED_MOTION") == "1":
        window.add_css_class("ming-reduced-motion")
    window.set_title(APP_NAME)
    window.set_default_size(980, 680)
    window.add_css_class("ming-store")

    header = Adw.HeaderBar()
    title = Gtk.Label(label=APP_NAME)
    title.add_css_class("title")
    header.set_title_widget(title)
    search = Gtk.SearchEntry(placeholder_text="搜索软件")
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
    featured_back.set_tooltip_text("返回精选清单")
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
    scroller = Gtk.ScrolledWindow(child=results, hexpand=True, vexpand=True)
    split.set_content(scroller)
    current_page = {"name": "home"}
    current_section = {"name": "official"}
    page_generation = {"value": 0}

    breakpoint = Adw.Breakpoint.new(
        Adw.BreakpointCondition.parse("max-width: 699px"))
    breakpoint.add_setter(split, "collapsed", True)
    window.add_breakpoint(breakpoint)
    grid_breakpoint = Adw.Breakpoint.new(
        Adw.BreakpointCondition.parse("max-width: 560px"))
    grid_breakpoint.add_setter(results, "min-children-per-line", 1)
    grid_breakpoint.add_setter(results, "max-children-per-line", 2)
    window.add_breakpoint(grid_breakpoint)

    def clear_results():
        while results.get_first_child() is not None:
            results.remove(results.get_first_child())

    def add_message(title_text, subtitle="", tone="neutral"):
        row = Adw.ActionRow(title=title_text, subtitle=subtitle)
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

    def run_item_action(_clicked, row, button, item):
        action = str(getattr(button, "store_action", "install") or "")
        if action not in ("install", "update", "remove", "refresh"):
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
        elif action == "remove" and item.get("protected"):
            button.set_sensitive(False)
            button.set_label("系统组件")
            button.set_tooltip_text("此软件由系统管理，不能卸载。")
        elif (not item.get("enabled", True)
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
            if item.get("source_id") == "wine-official":
                button.set_sensitive(False)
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
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("ming-store-card")
        card.add_css_class("ming-store-app-card")
        card.set_size_request(240, 218)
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
        child.set_size_request(240, 218)
        child.set_child(card)
        results.append(child)
        return card

    def selected_source():
        return source_id_for_selection(current_section["name"], source.get_selected())

    def show_home():
        query = search.get_text()
        source_id = selected_source()
        section = current_section["name"]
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
            if not items:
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
                    add_message("来源暂不可用", str(refresh_error), tone="error")
                else:
                    render_home_page(refreshed, statuses=statuses, refreshing=False)
                finished["value"] = True
                cancel_home_timeout()
                return False

            GLib.idle_add(apply_refresh)

        threading.Thread(target=worker, name="ming-store-home-loader", daemon=True).start()

    def show_featured_detail(entry):
        featured_back.set_visible(True)
        if not entry["sources"]:
            page_generation["value"] += 1
            clear_results()
            add_message(entry["name"], "尚未接入可用的商店来源。", tone="empty")
            return

        def render_variants(variants):
            add_message(entry["name"], entry["category"])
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
                if variant["source_id"] == "wine-official":
                    details.append("Windows 兼容入口，非兼容性认证")
                if item.get("installation_note"):
                    details.append(item["installation_note"])
                row = add_message(item["name"], " · ".join(details))
                action_button(row, item)

        load_page_async(lambda: controller.featured_variants(entry), render_variants,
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
        for entry in entries:
            status = "已有来源入口" if entry["sources"] else "尚未上架"
            add_software_row(
                {"name": entry["name"], "summary": " / ".join(entry["aliases"]) or entry["category"],
                 "featured_label": " · ".join((entry["category"], status))},
                open_detail=lambda selected_entry=entry: show_featured_detail(selected_entry),
            )

    def show_categories():
        page_generation["value"] += 1
        clear_results()
        grouped = controller.categories(section=current_section["name"])
        if not grouped:
            add_message("暂无分类", "软件目录当前为空。")
        for category, items in sorted(grouped.items()):
            row = add_message(category, "%d 个软件" % len(items))
            button = Gtk.Button(label="查看", valign=Gtk.Align.CENTER)

            def open_category(_button, selected_category=category):
                load_page_async(
                    lambda: [
                        item for item in controller.inventory("", section=current_section["name"])
                        if selected_category in (item.get("categories") or ["其他"])
                    ],
                    lambda selected_items: [add_software_row(item) for item in selected_items],
                    "分类为空", "该分类当前没有可用软件。",
                )

            button.connect("clicked", open_category)
            row.add_suffix(button)

    def show_installed():
        load_page_async(
            lambda: controller.installed_apps(section=current_section["name"]),
            lambda items: [add_software_row(item, forced_action="remove") for item in items],
            "暂无已安装软件", "从首页选择软件即可安装。",
        )

    def show_updates():
        load_page_async(
            lambda: controller.available_updates(section=current_section["name"]),
            lambda items: [add_software_row(item, forced_action="update") for item in items],
            "暂无可用更新", "已安装软件当前没有可验证的新版本。",
        )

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
        dialog.add_responses("cancel", "取消", "upload", "确认上传")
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

    def load_local_deb_async(path):
        return _present_local_deb(window, controller, path, standalone=bool(local_deb))

    def show_page(name):
        current_page["name"] = name
        is_featured = name == "featured"
        featured_category.set_visible(is_featured)
        featured_back.set_visible(False)
        section_box.set_visible(not is_featured)
        source.set_visible(not is_featured)
        refresh_catalog.set_visible(not is_featured)
        {
            "home": show_home,
            "featured": show_featured,
            "categories": show_categories,
            "installed": show_installed,
            "updates": show_updates,
            "failures": show_failures,
        }.get(name, show_home)()
        if split.get_collapsed():
            split.set_show_sidebar(False)

    def on_navigation(_listbox, row):
        if row is not None:
            show_page(getattr(row, "page_name", "home"))

    sidebar.connect("row-selected", on_navigation)
    def on_search_changed(*_args):
        if current_page["name"] == "featured":
            show_featured()
        elif current_page["name"] == "home":
            show_home()

    search.connect("search-changed", on_search_changed)
    featured_category.connect("notify::selected", lambda *_args: show_featured())
    featured_back.connect("clicked", lambda _button: show_featured())
    source.connect("notify::selected", lambda *_args: show_home() if current_page["name"] == "home" else None)
    def refresh_current_catalog(_button):
        refresh_catalog.set_sensitive(False)
        generation = page_generation["value"]
        def worker():
            error = None
            try:
                controller.refresh_section(current_section["name"])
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
        window.connect("map", lambda _window: load_local_deb_async(local_deb)
                       if window.get_visible_dialog() is None else None)
    else:
        sidebar.select_row(sidebar.get_row_at_index(0))
    return window


def _warm_catalog(controller):
    """Warm both sections in the background so switching tabs is instant.

    The home page drives its own refresh for the active section; the other
    section only needs its provider caches populated once.  Failures are
    ignored here because the section pages surface their own per-source
    status when the user actually opens them.
    """

    def warm():
        for section in STORE_SECTIONS:
            try:
                controller.refresh_section(section)
            except Exception:
                continue

    threading.Thread(target=warm, name="ming-store-catalog-warmup", daemon=True).start()


def run_gui(initial_query="", local_deb=None):
    status = gtk_dependency_status()
    if not status["ok"]:
        print(json.dumps(status, ensure_ascii=False), file=sys.stderr)
        return 2
    from gi.repository import Adw, Gdk, Gio, Gtk

    # A file opened while the store is already running needs its own review.
    application = (Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
                   if local_deb else Adw.Application(application_id=APP_ID))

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
            if not local_deb:
                _warm_catalog(controller)
        except Exception as exc:
            window = Adw.ApplicationWindow(application=app)
            window.set_title(APP_NAME)
            window.set_content(Gtk.Label(label="商店暂不可用：%s" % exc, wrap=True))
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
