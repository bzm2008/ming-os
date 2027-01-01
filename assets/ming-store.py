#!/usr/bin/env python3
"""Ming Store UI shell and dependency-free presentation controller."""


import argparse
import concurrent.futures
import errno
import importlib
import importlib.util
import functools
import json
import os
import pathlib
import re
import secrets
import select
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.parse

def _sound_feedback_module():
    """Optional native session audio; predecessor/partial installs stay silent."""
    try:
        source = pathlib.Path(__file__).resolve()
        local = source.parents[1] / "desktop/shell"
        base = local if (local / "ming_shell/sound_events27.py").is_file() else pathlib.Path("/usr/lib/ming-os")
        if not (base / "ming_shell/sound_events27.py").is_file():
            return None
        if str(base) not in sys.path:
            sys.path.insert(0, str(base))
        from ming_shell import sound_events27
        return sound_events27
    except (ImportError, OSError, RuntimeError, AttributeError):
        return None


def _optional_feedback(event):
    try:
        module = _sound_feedback_module()
        if module is not None:
            module.request(event)
    except Exception:
        # Feedback is deliberately not a prerequisite for the user's task.
        pass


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


@functools.lru_cache(maxsize=1)
def _web_launch():
    source = pathlib.Path(__file__).resolve()
    installed = pathlib.Path("/usr/lib/ming-os/ming_shell/web_launch27.py")
    local = source.parents[1] / "desktop/shell/ming_shell/web_launch27.py"
    module = local if source.parent.name == "assets" and local.is_file() else installed
    if module == installed and not installed.exists() and not pathlib.Path("/etc/ming-os-build.json").exists():
        return None  # predecessor desktops without the 27 shell
    if not module.is_file() or module.resolve() != module or (module == installed and any(
            p.stat().st_uid != 0 or p.stat().st_mode & 0o022 for p in (module, *module.parents))):
        raise ValueError("缺少受信任的应用启动组件，请检查系统安装。")
    spec = importlib.util.spec_from_file_location("ming_web_launch27", module)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


@functools.lru_cache(maxsize=1)
def _install_shortcuts():
    source = pathlib.Path(__file__).resolve()
    installed = pathlib.Path("/usr/lib/ming-os/ming_shell/install_shortcuts.py")
    local = source.parents[1] / "desktop/shell/ming_shell/install_shortcuts.py"
    module = local if source.parent.name == "assets" and local.is_file() else installed
    if not module.is_file() or module.resolve() != module or (module == installed and any(
            p.stat().st_uid != 0 or p.stat().st_mode & 0o022 for p in (module, *module.parents))):
        raise ValueError("桌面快捷方式组件不可用")
    spec = importlib.util.spec_from_file_location("ming_install_shortcuts", module)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def _shortcut_before(package):
    try:
        return _install_shortcuts().deb_state(package)
    except (OSError, ValueError, ImportError, RuntimeError):
        return None


def _shortcut_deb(package, action, before, result, preferred=(), local=False):
    if not sys.platform.startswith("linux") or os.getuid() == 0:
        return False
    try:
        return _install_shortcuts().complete_deb(package, action, before, result,
                                                  preferred, local=local)
    except (OSError, ValueError, ImportError, RuntimeError):
        return False


def launch_from_store(info, gio, files):
    helper = _web_launch()
    return info.launch(files, None) if helper is None else helper.open_desktop(info, gio, files)


def _load_market():
    for path in (pathlib.Path(__file__).with_name("ming_market27.py"),
                 pathlib.Path("/usr/local/lib/ming-os/ming_market27.py")):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("ming_market27", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise RuntimeError("应用商店中文目录组件缺失，请重新安装系统组件。")


MARKET = _load_market()
TOKENS = load_ui_tokens()


APP_NAME = "Ming 应用商店"
APP_ID = "cn.sca.ming.Store"
NAVIGATION = ("home", "categories", "featured", "downloads", "installed", "updates", "local", "sources", "failures")
NAVIGATION_LABELS = {
    "home": "发现",
    "featured": "编辑精选",
    "downloads": "下载管理",
    "local": "本地安装",
    "categories": "分类",
    "installed": "已安装",
    "updates": "更新",
    "failures": "失败与帮助",
    "sources": "软件源",
}
SOURCES = {
    "all": "全部来源",
    "desktop": "本机应用",
    "ming-official": "Ming 官方",
    "debian-apt": "Debian / Ming 仓库",
    "vendor-official": "厂商官方",
    "wine-official": "Ming Wine 兼容目录",
    "spark-public": "星火公开目录",
    "ming-local": "Ming 镜像内置",
    "local-deb": "本地 DEB",
    "publisher-appimage": "个人应用 · AppImage",
    "flatpak": "Flatpak（可选）",
}
STORE_SECTIONS = ("official",)
STORE_SECTION_LABELS = {"official": "官方软件与下载"}
SECTION_PROVIDERS = {
    "official": ("ming-official", "debian-apt", "vendor-official"),
    "catalog": ("ming-official", "debian-apt", "vendor-official", "wine-official", "spark-public"),
}
# Match a website to its exact publisher record. A host alone is not a
# download policy, and a portal entry can never provide an install target.
# Keep remote catalog data from selecting arbitrary or missing icon names.  The
# aliases below are names shipped by Ming or Debian icon themes. Keep the
# bundled Ming art separate from generic fallbacks for other publishers.
MING_APP_ICONS = {
    "ming-browser": ("ming-browser", "app-world"),
    "ming-calculator": ("ming-calculator", "calc"),
    "ming-music": ("ming-music", "app-music"),
    "ming-recorder": ("ming-recorder", "app-video"),
    "papyrus": ("papyrus-workbench", "app-note"),
    "papyrus-workbench": ("papyrus-workbench", "app-note"),
    "ming-papyrus-workbench": ("papyrus-workbench", "app-note"),
}
APP_ICON_ALIASES = {
    **{key: name for key, (name, _) in MING_APP_ICONS.items()},
    **{name: name for name in (
        "ming-files", "ming-store", "ming-settings", "ming-photos", "ming-terminal", "ming-tea",
        "ming-backup", "ming-migrate", "ming-care", "ming-monitor", "ming-share", "ming-reader",
        "ming-open-package", "ming-compat", "ming-archive", "ming-calendar", "ming-print", "ming-video",
        "ming-notes", "ming-ime", "ming-search", "ming-updates", "ming-checksum", "ming-media-assist",
        "ming-feedback")},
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

window.ming-store { background: #ffffff; color: #1c3734; font: 14px "Noto Sans CJK SC", sans-serif; }
window.ming-store:not(.maximized):not(.fullscreen) { border-radius: 20px; }
window.ming-store windowcontrols button image { background: transparent; }
window.ming-store .store-side { background: linear-gradient(145deg,#ecf6f2,#f0f4f2); padding: 10px 13px; }
window.ming-store .store-side list { background: transparent; padding: 0; border: none; }
window.ming-store .store-side row { color: #1c3734; min-height: 40px; padding: 0 12px; border-radius: 11px; }
window.ming-store .store-side row:selected { background: #ccebe1; color: #006c51; }
window.ming-store .store-side .brand { font-size: 18px; font-weight: 700; margin: 12px 10px 19px; }
window.ming-store .store-side .manager { margin: 17px 12px 6px; font-size: 12px; color: #536e66; }
window.ming-store .store-side .store-settings { padding: 12px 14px; margin: 6px 0; }
window.ming-store .store-header { background: #ffffff; border: none; padding: 12px 17px; }
window.ming-store .store-header .search-field {
    background: #eff5f3; color: #193a33; border-radius: 12px; min-height: 36px;
}
window.ming-store .store-header .search-field entry {
    background: transparent; color: inherit; outline: none; box-shadow: none; border: none;
}
window.ming-store .store-header .search-field:focus-within {
    outline: 2px solid #17664f; outline-offset: -2px;
}
window.ming-store .search-key { font-size: 12px; color: #536e66; margin: 0 12px 0 4px; }
window.ming-store .store-page { padding: 0 30px 20px; }
window.ming-store .store-hero {
    background: linear-gradient(110deg,#dff4ec,#a9dccb);
    border-radius: 18px; min-height: 194px;
}
window.ming-store .store-hero-copy { padding: 20px 2px 20px 28px; }
window.ming-store .store-hero-title { font-size: 27px; font-weight: 750; color: #1b3933; }
window.ming-store .store-kicker { font-size: 12px; color: #176753; font-weight: 700; letter-spacing: 2px; }
window.ming-store .store-subtitle { color: #41685f; font-size: 15px; }
window.ming-store .store-hero-link { background: #08745b; color: white; font-weight: 700; padding: 8px 18px; border-radius: 11px; margin-top: 8px; }
window.ming-store .store-hero-link:hover { background: #045b48; }
window.ming-store .store-heading { font-weight: 700; font-size: 18px; }
window.ming-store .store-heading-row { margin: 15px 0 2px; }
window.ming-store .store-hint { color: #476961; font-size: 12px; }
window.ming-store button.store-more { color: #08745b; padding: 3px 2px 3px 6px; font-weight: 500; }
window.ming-store .store-app-list > flowboxchild { padding: 0; border-radius: 0; border-bottom: 1px solid #e2ece8; }
window.ming-store .store-shortcut { padding: 7px 0; min-height: 56px; border-radius: 12px; }
window.ming-store .store-title { font-size: 15px; font-weight: 700; color: #1c3734; }
window.ming-store .store-summary { color: #536e66; font-size: 13px; font-weight: 400; }
window.ming-store button.store-pill { color: #04674e; background: #e6f3ee; border-radius: 22px; font-weight: 700; min-width: 42px; padding: 5px 11px; }
window.ming-store button.store-pill:hover { background: #cceadd; }
window.ming-store button.store-pill.store-reference { background: #eef2f6; color: #405569; }
window.ming-store button.store-pill.store-reference:hover { background: #dde7f0; }
window.ming-store .store-section { padding: 0; }
window.ming-store .store-job { padding: 10px 0; border-bottom: 1px solid #e2ece8; }
.ming-low-resource, .ming-reduced-motion { box-shadow: none; }
.ming-reduced-motion * { transition-duration: 0ms; animation-duration: 0ms; }
window.ming-store headerbar { background: @surface; }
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
.ming-store-card { background: @surface; border: 1px solid alpha(@text, .09); border-radius: 15px; padding: 12px; }
.ming-store-app-card { min-width: 220px; min-height: 218px; }
.ming-store-card:hover { border-color: alpha(@accent, .45); box-shadow: 0 2px 8px alpha(@text, .08); }
.ming-store-card:focus-within { border-color: alpha(@accent, .65); outline: 2px solid alpha(@accent, .22); outline-offset: 1px; }
.ming-store-card-icon { min-width: 64px; min-height: 64px; margin-bottom: 2px; }
.ming-store-card-title { font-size: 15px; font-weight: 700; }
.ming-store-card-summary { color: @muted; min-height: 42px; }
.ming-store-card-meta { color: @muted; font-size: 11px; }
.ming-store-card-actions { margin-top: 8px; }
.ming-store-card button { min-height: 30px; border-radius: 11px; }
.ming-store-card button.suggested-action { background: @accent; color: white; }
.ming-store-message-list { background: transparent; }
.ming-store-message { min-height: 62px; padding: 12px 14px; margin-bottom: 8px; }
/* These subtitles are the actual instructions, not secondary hints.
   Keep Adwaita's text and surface colors paired for dark and high contrast. */
window.ming-store .store-detail-row { background: @view_bg_color; color: @view_fg_color; }
window.ming-store .store-detail-row label.title { font-weight: 700; }
window.ming-store .store-detail-row label.subtitle {
    font-size: 1em; color: @view_fg_color; opacity: 1;
    margin-right: 8px;
}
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
    font-size: 14px;
    padding: 14px 28px 21px;
}
.ming-deb-review .deb-caption { font-size: 16px; font-weight: 700; }
.ming-deb-review .deb-heading { font-size: 24px; font-weight: 750; }
.ming-deb-review .deb-muted { color: #59736c; }
.ming-deb-review .deb-accent { color: #07745a; }
.ming-deb-review .deb-icon {
    background: linear-gradient(145deg, #20a37c, #087259);
    color: white;
    border-radius: 18px;
    padding: 15px;
    box-shadow: 0 2px 4px alpha(#113b2d, .14);
}
.ming-deb-review .deb-metadata { border: 1px solid #d7e6e0; border-radius: 15px; padding: 14px 16px; }
.ming-deb-review .deb-notice { color: #88480c; background: #fff3e1; border-radius: 15px; padding: 13px 16px; }
.ming-deb-review .deb-notice .deb-body { font-size: 13px; }
.ming-deb-review .deb-error { color: #a43329; }
.ming-deb-review .deb-actions button { min-height: 34px; padding: 5px 18px; border-radius: 11px; }
.ming-deb-review .deb-actions button.deb-cancel { background: white; color: #24443b; border: 1px solid #c8dbd4; }
.ming-deb-review .deb-actions button.deb-confirm { background: #08745b; color: white; font-weight: 700; }
.ming-deb-review .deb-actions button.deb-confirm:hover { background: #065f4b; }
.ming-deb-review .deb-actions button.deb-details { padding: 4px; color: #08745b; }
/* Adwaita also applies a compositing filter to insensitive controls. Keep
   labels readable and indicate unavailable actions with a dashed outline.
   GTK sensitivity, activation and focus behavior are unchanged. */
window.ming-store .ming-deb-review .deb-actions button:disabled {
    background: #edf3f1; color: #47605a; filter: none; opacity: 1;
    outline: 1px dashed currentColor; outline-offset: -3px;
}
"""
for _marker, _token_name in (
    ("#f4f8f6", "canvas"), ("#e6f1ec", "surface_subtle"),
    ("#ffffff", "surface"), ("#17332c", "text"), ("#5e756d", "muted"),
    ("#18785f", "accent"), ("#247a4a", "success"), ("#99651b", "warning"),
    ("#a33e3e", "danger"),
):
    MING_MINT_CSS = MING_MINT_CSS.replace(_marker, TOKENS[_token_name].lower())
# GTK logical display scaling and the user's text setting are independent.
# Absolute px declarations are not affected by text-scaling-factor on Ming X11.
TYPE_STEPS = (100,125,150,175,200)


def store_type_step(factor):
    try:
        value = float(factor)
    except (TypeError, ValueError, OverflowError):
        return 100
    return min(TYPE_STEPS, key=lambda step:abs(step-value*100))


def _store_type_css():
    sizes = {"":14, " .store-title":15, " .store-summary":13, " .store-heading":18,
             " .store-side .brand":18, " .store-side .manager":12, " .search-key":12,
             " .store-hero-title":27, " .store-subtitle":15, " .store-kicker":12,
             " .store-hint":12, " .ming-store-card-title":15, " .ming-store-card-meta":13,
             " .ming-store-status":13, " .ming-deb-review":14, " .ming-deb-review .deb-caption":16,
             " .ming-deb-review .deb-heading":24, " .ming-deb-review .deb-notice .deb-body":13}
    return "\n".join(
        "window.ming-store.ming-type-%d%s { font-size: %gpx; }" % (step,key,px*step/100)
        for step in TYPE_STEPS[1:] for key,px in sizes.items())


MING_MINT_CSS += "\n" + _store_type_css() + "\n"
# Transient Adw message windows do not inherit the parent window's
# stylesheet. Set an absolute base once, independent of X11's Xft DPI.
MING_MINT_CSS += "\n".join(
    "window.ming-store-prompt.ming-type-%d { font-size: %gpx; }" % (step, 14*step/100)
    for step in TYPE_STEPS) + "\n"


def _prompt_width(percent, available):
    # MessageDialog otherwise becomes only 300 px wide when response buttons
    # stack. In Chinese this can push Cancel past a 768 px desktop.
    return min(round(388 * percent / 100), max(1, available - 64))


def _scale_prompt(dialog, percent, available=None):
    for step in TYPE_STEPS:
        flag = "ming-type-%d" % step
        (dialog.add_css_class if step == percent else dialog.remove_css_class)(flag)
    if available is not None:
        width = _prompt_width(percent, available)
        dialog.set_size_request(width, -1)
        dialog.set_default_size(width, -1)


def _store_palette_css(dark, contrast):
    """Color overrides only. Keep the existing light palette and geometry."""
    if not (dark or contrast):
        return ""
    scope = "window.ming-store" + (".store-dark" if dark else ":not(.store-dark)")
    scope += ".store-contrast" if contrast else ":not(.store-contrast)"
    rules = []

    def paint(selectors, style):
        targets = ", ".join((scope + " " + part.strip()).rstrip() for part in selectors.split(","))
        rules.append(targets + " { " + style + " }")

    bg, card, text = ("#10201e", "#1c302e", "#eef9f5")
    muted, accent, line, field = ("#bad4cd", "#81e8c6", "#48635c", "#273f3b")
    side, hero = "linear-gradient(145deg,#192e2a,#182724)", "linear-gradient(110deg,#173b34,#235147)"
    pill, hover, action = "#20483f", "#25584d", "#076b52"
    warning, error = "#ffda9d", "#ffbcb8"
    if contrast:
        bg, text = ("#000000", "#ffffff") if dark else ("#ffffff", "#000000")
        side = card = hero = field = bg
        line = muted = text
        accent, warning, error = (("#89ffdb", "#ffe18e", "#ffbbb9") if dark else
                                  ("#004f3a", "#673900", "#830a16"))
        pill = "#13392f" if dark else "#dcf7ef"
        hover = "#204e41" if dark else "#c4e9dc"
        action = "#00543f"

    paint(", .store-main, headerbar, .store-header", f"background: {bg}; color: {text};")
    paint(".store-side", f"background: {side}; color: {text};")
    paint(".store-side .brand label, .store-side .store-settings label, .store-side row, "
          ".store-title, .store-heading, .store-hero-title", f"color: {text};")
    paint(".store-side row:selected, button.store-pill, button.store-pill.store-reference",
          f"background: {pill}; color: {accent};")
    paint(".store-side row:hover, button.store-pill:hover, button.store-pill.store-reference:hover",
          f"background: {hover};")
    paint(".store-header .search-field", f"background: {field}; color: {text};")
    paint(".store-header .search-field placeholder", f"color: {muted}; opacity: 1;")
    paint(".store-side .manager, .search-key, .store-subtitle, .store-summary, .store-hint, "
          ".ming-store-card-summary, .ming-store-card-meta, .ming-deb-review .deb-muted",
          f"color: {muted};")
    paint(".store-hero", f"background: {hero};")
    paint(".store-kicker, button.store-more, .ming-store-status-pending, .ming-store-status-success, "
          ".ming-deb-review .deb-accent, .ming-deb-review .deb-actions button.deb-details",
          f"color: {accent};")
    paint(".store-job, .store-app-list > flowboxchild, .ming-deb-review .deb-metadata",
          f"border-color: {line};")
    paint(".ming-store-card, .ming-deb-review, .ming-deb-review .deb-actions button.deb-cancel",
          f"background: {card}; color: {text}; border-color: {line};")
    paint(".ming-store-message label.subtitle", f"color: {text}; opacity: 1;")
    paint(".ming-store-message-warning, .ming-deb-review .deb-notice",
          f"background: {bg if contrast else '#402f1c'}; color: {warning}; border-left-color: {warning};")
    paint(".ming-store-message-error",
          f"background: {bg if contrast else '#452528'}; color: {error}; border-left-color: {error};")
    paint(".ming-store-status-error, .ming-deb-review .deb-error", f"color: {error};")
    paint(".ming-store-status-warning", f"color: {warning};")
    paint(".ming-store-message-success, .ming-store-message-loading", f"border-left-color: {accent};")
    paint(".store-hero-link, .ming-store-card button.suggested-action, "
          ".ming-deb-review .deb-actions button.deb-confirm", f"background: {action}; color: white;")
    paint(".store-hero-link:hover, .ming-deb-review .deb-actions button.deb-confirm:hover",
          "background: #004e3d;")
    paint(".ming-store-card button:disabled, .store-app-list button:disabled, "
          ".ming-deb-review .deb-actions button:disabled",
          f"background: {field}; color: {muted}; filter: none; opacity: 1; box-shadow: inset 0 0 0 1px {line};")
    paint(".store-header .search-field:focus-within, .store-side row:focus-visible, "
          ".ming-store-card:focus-within, button:focus-visible",
          f"outline: 2px solid {accent}; outline-offset: -2px;")
    if dark:
        # Only fixed-color line art. Leave logos, package icons and window controls intact.
        paint(".ming-store-navigation-row image, .store-settings > button image, "
              ".store-header .store-line-icon, button.store-more image",
              "-gtk-icon-filter: brightness(0) invert(1);")
    if contrast:
        paint(".store-header .search-field, .store-side row:selected, .store-hero, "
              ".ming-deb-review .deb-notice, button.store-pill",
              f"box-shadow: inset 0 0 0 2px {accent};")
        paint("button:disabled", f"filter: none; opacity: 1; outline: 1px dashed {muted}; outline-offset: -3px;")
    return "\n".join(rules)


for _dark, _contrast in ((True, False), (False, True), (True, True)):
    MING_MINT_CSS += _store_palette_css(_dark, _contrast) + "\n"


def _watch_store_theme(window, manager):
    """Only a realized window subscribes to the process-wide style manager."""
    def realized(owner):
        def sync(*_):
            for name, value in (("store-dark", manager.get_dark()),
                                ("store-contrast", manager.get_high_contrast())):
                (owner.add_css_class if value else owner.remove_css_class)(name)

        def cleanup(widget):
            for handler in watches:
                manager.disconnect(handler)
            widget.disconnect(unrealize)

        watches = [manager.connect(signal, sync) for signal in ("notify::dark", "notify::high-contrast")]
        unrealize = owner.connect("unrealize", cleanup)
        sync()

    window.connect("realize", realized)


SAFE_REQUEST_ID = re.compile(r"[a-f0-9]{32}\Z")
TRANSACTION_PHASE_LABELS = {
    "resolving": "正在解析可信软件来源",
    "downloading": "正在下载软件包",
    "paused": "已暂停",
    "pausing": "正在暂停下载",
    "verifying": "正在校验软件身份与完整性",
    "awaiting_authorization": "等待系统授权。请在系统授权窗口中确认或取消。",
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

    Public repositories stay distinct from the official-only provider group.
    """
    try:
        providers = SECTION_PROVIDERS[str(section)]
    except KeyError as exc:
        raise ValueError("商店栏目无效。") from exc
    return ("all",) + tuple(providers)


@functools.lru_cache(maxsize=1)
def _publisher_sites():
    return dict(_load_core().VENDOR_REVIEWED_PAGES)


def official_link(item):
    """A website is selected by the verified catalog ID, not by the URL or label."""
    if not isinstance(item, dict) or not isinstance(item.get("app_id"),str):
        return ""
    value=item.get("vendor_homepage")
    expected=_publisher_sites().get(item["app_id"])
    if (not expected or value != expected or item.get("source_id") not in (None,"vendor-official")):
        return ""
    parsed=urllib.parse.urlsplit(expected)
    if (parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.port or parsed.fragment):
        return ""
    return expected


def website_label(item):
    if not official_link(item):
        return ""
    return {"web":"打开网页版","download":"前往官方下载页"}.get(item.get("link_role"),"访问官网")


def channel_caption(item):
    if item.get("source_id") == "debian-apt" and item.get("app_id") == "steam-installer":
        return "Linux 原生安装器 · 需32位运行库"
    if item.get("source_id")=="wine-official":
        return "Windows 兼容入口 · 需核对版本"
    if item.get("installation_mode")=="website":
        if item.get("availability")=="hold":
            return ("厂商 Linux 安装包 · 待验证" if item.get("vendor_channel")=="official-deb"
                    else "厂商安装方式 · 待验证")
        return "官方网页版" if item.get("link_role")=="web" else "仅提供官网"
    if item.get("source_id")=="vendor-official":
        if item.get("installation_mode")=="user-provided":
            return "官方来源 · 本地选择 DEB"
        if not item.get("enabled"):
            return "厂商安装包 · 暂停提供"
        return "厂商原生 DEB"
    if item.get("source_id")=="publisher-flatpak":
        return "Flatpak · 个人安装"
    if item.get("source_id")=="publisher-appimage":
        return "AppImage · 个人安装"
    return "Linux 原生"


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


def authorization_error(returncode):
    """For an empty helper response only. Never display raw authorization output."""
    if returncode == 126:
        # The authorization bridge returns 126 on dismissal. Exit 127 is
        # ambiguous and must not be reported as a deliberate cancellation.
        return {"ok": False, "state": "authorization_cancelled", "message": "已取消授权，未开始操作。"}
    if returncode == 5:
        # The installed Ming desktop wrapper checks the graphical agent
        # before exec. A real helper JSON response always takes precedence.
        return {"ok": False, "state": "authorization_agent_missing",
                "message": "系统授权窗口未就绪。请完成账户设置，保存工作并重新登录后再试。"}
    if returncode == 127:
        return {"ok": False, "state": "authorization_failed",
                "message": "未取得系统授权。请检查账户权限和系统授权服务后重试。"}
    return {"ok": False, "state": "authorization_failed",
            "message": "未收到可确认的操作结果。请先检查软件状态，再决定是否重试。"}


def after_vendor_review(dialog, window, schedule, submit, blocked, clock=time.monotonic):
    """A response signal can precede the WM restoring focus to the parent."""
    deadline = clock() + 5
    settled = False

    def check_window():
        nonlocal settled
        if clock() >= deadline:
            blocked()
            return False
        # Require two ticks after unmap so the next authorization dialog
        # does not compete with the previous dialog's delayed focus return.
        ready = not dialog.get_mapped() and window.get_mapped() and window.is_active()
        if ready and settled:
            submit()
            return False
        settled = ready
        return True

    schedule(100, check_window)


def _requires_package_review(result):
    return (result.get("state") in ("configuration_pending", "maintenance_hold", "dpkg_broken")
            or (result.get("state") == "readback_failed" and result.get("provider") not in
                ("wine-official", "toolbox")))


def operation_presentation(result):
    state = str(result.get("state") or "failed")
    if _requires_package_review(result):
        return {"tone": "warning", "retry_label": "检查软件包", "retry_action": "check",
                "message": str(result.get("message") or result.get("error") or
                               "尚未确认软件包状态。请先在铭卫检查，暂勿重复操作。")}
    if state == "authorization_cancelled":
        return {"tone": "warning", "retry_label": "重新授权",
                "retry_action": str(result.get("action") or "install"),
                "message": "已取消授权，未开始操作。"}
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


# A controller, the website allowlist and history rendering use the same
# Python definitions. Import them once per GUI process, as a normal module
# import would. Catalogs, package state and transaction approvals are always
# new. The independent privileged helper still re-resolves every request.
@functools.lru_cache(maxsize=1)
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
        result = []
        for entry in self.core.load_featured_catalog():
            if category is not None and category != entry["category"] and category not in MARKET.groups(entry):
                continue
            if wine_only and not any(source_id == "wine-official" for source_id, _app_id in entry["sources"]):
                continue
            if MARKET.matches(entry, query):
                result.append(entry)
        return sorted(result, key=lambda entry: MARKET.rank(entry, query))

    def featured_variants(self, entry):
        variants = []
        for source_id, app_id in entry["sources"]:
            variant = {"source_id": source_id, "app_id": app_id, "item": None}
            try:
                provider = self.catalog.registry.get(source_id)
                item = provider.get(app_id)
                state = provider.installed_state(app_id)
                if state.get("state") == "configuration_pending":
                    state = _pending_state(state.get("pending_status"))
                elif (source_id == "debian-apt" and not state.get("installed")
                      and state.get("state") != "status_unavailable"):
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
            if not items:
                return {"source_id": source_id, "ok": False, "count": 0, "using_cache": False,
                        "message": "%s目录为空，请检查软件源。" % SOURCES.get(source_id, source_id)}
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

    def source_health(self):
        """Local evidence only. Opening this page must not initiate network I/O."""
        rows = []

        def status(source, count, capability, reason, **more):
            rows.append(dict(source_id=source, count=count, capability=capability,
                             message=reason, **more))

        for key in self.providers_for_section("catalog"):
            try:
                provider = self.catalog.registry.get(key)
                items = provider.search("")
                if key == "debian-apt":
                    provider.availability(items)
                    for local in (True, False):
                        group = [item for item in items if (item.get("origin") == "ming-local") == local]
                        ready = sum(bool(item.get("enabled")) for item in group)
                        status("ming-local" if local else key, len(group),
                               "有可获取版本" if ready else "仅可搜索" if group else "不可用",
                               "本机索引匹配 %d 项。%s" % (ready,
                                 ("由镜像随附，更新由更新中心管理。" if local else
                                  "安装前由 APT 校验签名、依赖和空间。") if ready else
                                 "请检查软件源并刷新索引。"), candidates=ready)
                elif key == "spark-public":
                    count = sum(bool(item.get("enabled")) for item in items)
                    verified = provider.catalog_state == "ready" and provider.cache_trusted and count
                    if verified:
                        detail = "本轮签名索引匹配 %d 项 · %s" % (count, urllib.parse.urlsplit(provider.base_url).hostname)
                    else:
                        detail = provider.last_error or provider.cache_warning or "点击联网核验，检查星火索引签名。"
                    status(key, len(items), "已验签" if verified else "仅可浏览" if items else "未就绪",
                           detail, candidates=count if verified else 0)
                elif not items:
                    status(key, 0, "不可用", "目录为空。请检查发行镜像是否随附目录、签名及公钥。")
                elif key == "wine-official":
                    available = os.access("/usr/local/bin/ming-compat", os.X_OK)
                    status(key, len(items), "兼容助手" if available else "仅可搜索",
                           "自备 Windows 安装包，兼容性需另行检查。" if available else "兼容助手未安装。")
                else:
                    count = 0
                    for item in items:
                        if item.get("enabled") and item.get("installation_mode") == "catalog":
                            try:
                                provider.resolve(item["app_id"])
                                count += 1
                            except self.core.StoreError:
                                pass
                    websites = sum(bool(official_link(item)) for item in items
                                   if item.get("installation_mode") in ("user-provided","website"))
                    status(key, len(items), "有固定版本" if count else "仅官网" if websites else "仅可搜索",
                           ("签名目录已验证，%d 个固定版本。" % count if key == "ming-official" else
                            "厂商直供 %d 项，另有 %d 个官网入口。下载后校验 SHA256。" % (count, websites)),
                           candidates=count)
            except (KeyError, RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
                status(key, 0, "不可用", str(exc)[:300])
        local = bool(shutil.which("dpkg-deb") and os.access("/usr/local/sbin/ming-package-installer", os.X_OK))
        status("local-deb", None, "可检查软件包" if local else "不可用",
               "先核对包名、架构和来源，再授权安装。" if local else "缺少 DEB 管理组件。")
        reviewed = len(_publisher_search(""))
        runtime = bool(shutil.which("flatpak"))
        status("flatpak", reviewed, "按需核验" if runtime and reviewed else "不可用",
               ("已收录 %d 项个人应用。打开详情后再联网检查来源、权限和共享运行时。" % reviewed
                if runtime and reviewed else "本机缺少个人应用组件，或暂无适配当前架构的条目。"))
        return rows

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
        items = self.installed_apps(section=section)
        managed = [item for item in items if item.get("enabled", True)
                   and item.get("source_id") == "debian-apt" and item.get("origin") in ("debian-main", "debian-contrib")]
        trusted_versions = None
        if managed:
            try:
                provider = self.catalog.registry.get("debian-apt")
                trusted_versions = (provider.trusted_debian_archive_versions(managed)
                                    if any(item.get("origin") == "debian-contrib" for item in managed)
                                    else provider.trusted_debian_main_versions(managed))
            except (AttributeError, KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                trusted_versions = {}
        for item in items:
            if not item.get("enabled", True):
                continue
            if (trusted_versions is not None and item.get("source_id") == "debian-apt"
                    and item.get("origin") in ("debian-main", "debian-contrib")):
                candidate = trusted_versions.get(item["app_id"])
            else:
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
                "network_failed", "dependency_failed", "dpkg_lock", "authorization_agent_missing",
                "application_running", "package_busy", "configuration_pending", "maintenance_hold", "dpkg_broken",
                "readback_failed", "refresh_warning", "live_blocked", "integrity_failed",
                "insufficient_space", "install_failed", "provider_unavailable", "paused",
            }:
                records.append(item)
        return records[-100:]

    @staticmethod
    def read_log(path=None, limit=100):
        path = pathlib.Path(path or StoreController.result_journal_path())
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    return []
                offset = max(0, info.st_size - 2 * 1024**2)
                stream.seek(offset)
                lines = stream.read(2 * 1024**2).decode("utf-8", "replace").splitlines()
                if offset and lines:
                    lines = lines[1:]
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
        if _requires_package_review(record):
            raise ValueError("请先用铭卫检查软件包状态，暂勿重复操作。")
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
            label = architecture if re.fullmatch(r"[a-z0-9-]{1,32}", architecture) else "未知"
            raise ValueError("软件包架构不受支持（%s），请选择 amd64 或 all 版本。" % label)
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

    def create_transaction(self, action, source_id, app_id, runtime_root=None, *, reviewed_removal=None):
        if action not in ("install", "update", "remove", "refresh"):
            raise ValueError("操作不在白名单内。")
        provider = self.catalog.registry.get(source_id)
        item = provider.get(app_id)
        if item.get("installation_mode") == "website":
            raise ValueError("此条目不能执行软件包操作。")
        if action in ("install", "update"):
            item = provider.resolve(app_id)
        expected = item.get("resolved_version") or item.get("version")
        if expected == "candidate":
            expected = None
        if action == "remove" and source_id == "vendor-official" and item.get("installation_mode") == "user-provided":
            # A local DEB has no catalog version. Bind the installed object
            # that was shown when the user confirmed, not tomorrow's one.
            actual = provider.installed_state(app_id)
            if (actual.get("installed") is not True or actual.get("version") != reviewed_removal
                    or not isinstance(reviewed_removal, str) or not reviewed_removal
                    or actual.get("architecture") not in ("amd64", "all")):
                raise ValueError("已安装版本已变化或无法确认，请从“已安装”重新选择。")
            expected = reviewed_removal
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

    @staticmethod
    def _stream_transaction(command, progress_callback):
        # v2 can accept a single digest-bound dependency decision. The only
        # other input is the v1 pause byte. No command or URL crosses stdin.
        ask = getattr(progress_callback, "confirm_dependencies", None)
        reviewed = False
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, shell=False) as process:
            try:
                process.stdin.write(b"2" if callable(ask) else b"1")
                process.stdin.flush()
            except BrokenPipeError:
                pass
            final = b""
            pause = getattr(progress_callback, "pause_requested", None)
            downloading = False
            while True:
                if pause and downloading:
                    if pause.is_set():
                        try:
                            process.stdin.write(b"p")
                            process.stdin.flush()
                        except BrokenPipeError:
                            pass
                        pause = None
                    elif not select.select([process.stdout], [], [], .15)[0]:
                        continue
                line = process.stdout.readline(524416)
                if not line:
                    break
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("event") == "dependency-review":
                    downloading = False
                    answer = b"n"
                    try:
                        packet = event.get("plan")
                        if (not reviewed and callable(ask) and type(packet) is dict
                                and re.fullmatch("[0-9a-f]{64}", packet.get("approval", ""))
                                and ask(packet) is True):
                            answer = b"y" + packet["approval"].encode("ascii")
                    except Exception:
                        answer = b"n"
                    reviewed = True
                    try:
                        process.stdin.write(answer)
                        process.stdin.flush()
                    except BrokenPipeError:
                        pass
                    continue
                if event.get("event") == "progress" and event.get("state") in TRANSACTION_PHASE_LABELS:
                    downloading = event["state"] == "downloading"
                    progress_callback(event)
                elif "state" in event:
                    final = line
            return subprocess.CompletedProcess(command, process.wait(), final.decode(errors="replace"), "")

    def run_transaction(
            self, action, source_id, app_id, timeout=960,
            progress_callback=None, *, reviewed_removal=None):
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
            if catalog_item.get("installation_mode") == "website":
                return {"ok":False,"state":"provider_unavailable","action":action,"provider":source_id,
                        "app_id":app_id,"message":"此条目仅提供官方入口，无法在商店直接安装。"}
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
        shortcut_item, shortcut_before = {}, None
        if (self.command_runner is subprocess.run and action in ("install","update","remove")
                and source_id in ("ming-official","debian-apt","vendor-official","spark-public")):
            try:
                shortcut_item = self.catalog.registry.get(source_id).get(app_id)
                if shortcut_item.get("installation_mode") != "website":
                    shortcut_before = _shortcut_before(shortcut_item.get("package_name"))
            except (KeyError, RuntimeError, ValueError, AttributeError):
                shortcut_item = {}
        try:
            extra = {"reviewed_removal": reviewed_removal} if reviewed_removal is not None else {}
            payload = self.create_transaction(action, source_id, app_id, **extra)
            command = self.authorization_command(action, payload["request_id"])
            self._report_progress(progress_callback, "awaiting_authorization")
            if self.command_runner is subprocess.run and progress_callback:
                completed = self._stream_transaction(command, progress_callback)
            else:
                completed = self.command_runner(
                    command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                    timeout=timeout, check=False, shell=False,
                )
            self._report_progress(progress_callback, "readback")
            raw = (completed.stdout or completed.stderr or "").strip().splitlines()
            try:
                result = json.loads(raw[-1]) if raw else {}
            except (ValueError, TypeError):
                result = {}
            if not isinstance(result, dict) or "state" not in result:
                result = authorization_error(completed.returncode)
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
        if shortcut_item.get("package_name") and shortcut_item.get("installation_mode") != "website":
            _shortcut_deb(shortcut_item["package_name"], action, shortcut_before, result,
                          shortcut_item.get("desktop_ids") or ())
        try:
            self.core.TransactionJournal(self.result_journal_path()).write(result)
        except OSError:
            pass
        terminal = result.get("state") if result.get("state") in TRANSACTION_PHASE_LABELS else "failed"
        self._report_progress(progress_callback, terminal, result=result)
        return result

    def repository_preview(self, item):
        policy = self.core.install_review()
        provider = self.catalog.registry.get("debian-apt")
        selected = provider.resolve(item["app_id"])
        target = selected["apt_target"]
        name, split, version = target.partition("=")
        if not split or name != item.get("package_name"):
            raise ValueError("无法确认安装版本，请刷新软件源。")
        return policy.review(target, name, version, local=False)

    @staticmethod
    def _personal_stage_base(size, margin):
        explicit = os.environ.get("XDG_RUNTIME_DIR")
        runtime = pathlib.Path(explicit or ("/run/user/%s" % os.getuid()))
        # Never require a large file to fit in the per-user runtime tmpfs.
        if (size <= 96 * 1024**2 and runtime.is_absolute() and runtime.is_dir()
                and shutil.disk_usage(runtime).free >= size + margin):
            return runtime
        return pathlib.Path.home() / ".cache"

    @staticmethod
    def _check_personal_stage_space(policy, base, size):
        # Selection preview must not create any staging directory.
        probe = base if base.exists() else base.parent
        free = shutil.disk_usage(probe).free
        if free < size + policy.MARGIN:
            raise policy.Refused("个人安装暂存需要 %s（含 %s 余量），可用 %s。请释放空间后重试。" %
                                 (policy.magnitude(size + policy.MARGIN),
                                  policy.magnitude(policy.MARGIN), policy.magnitude(free)),
                                 "insufficient_space")

    def dependency_preview(self, detail):
        policy = self.core.install_review()
        plan = policy.load().preview(detail["path"], detail["package"], detail["version"], local=True)
        try:
            policy.check(plan)
            size = plan["primary"]["archive_bytes"]
            self._check_personal_stage_space(policy, self._personal_stage_base(size, policy.MARGIN), size)
        except policy.Refused as error:
            return plan, str(error)
        except OSError:
            return plan, "无法检查个人安装暂存目录，请确认个人目录可用后重试。"
        return plan, ""

    def stage_local_deb(self, source, runtime_root=None, reviewed=None, approval=None, *, policy=None):
        if reviewed is None:
            reviewed = _local_deb_stamp(source)
        detail = self.local_deb_detail(source)
        source_path = pathlib.Path(detail["path"])
        request_id = secrets.token_hex(16)
        policy = policy or self.core.install_review()
        if runtime_root:
            root = pathlib.Path(runtime_root)
        else:
            try:
                base = self._personal_stage_base(reviewed[-1], policy.MARGIN)
                self._check_personal_stage_space(policy, base, reviewed[-1])
                root = policy.prepare_stage(base)
            except OSError as exc:
                raise ValueError(policy.STAGE_ERROR) from exc
        try:
            if runtime_root:
                root.mkdir(parents=True, exist_ok=True, mode=0o700)
            info = root.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or root.resolve(strict=True) != root):
                raise ValueError("暂存目录需要为你的私有文件夹，请检查目录权限。")
            self._check_personal_stage_space(policy, root, reviewed[-1])
        except OSError as error:
            raise ValueError("无法访问私有暂存目录，请检查磁盘与账户权限。") from error
        target = root / (policy.staged_name(request_id, approval) if approval else request_id + ".deb")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        source_fd = os.open(source_path, flags)
        try:
            source_stat = os.fstat(source_fd)
            if not stat.S_ISREG(source_stat.st_mode) or _deb_stamp(source_stat) != reviewed:
                raise LocalDebChanged()
            if not source_stat.st_size or source_stat.st_size > 2 * 1024 * 1024 * 1024:
                raise ValueError("DEB 文件大小无效。")
            target_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(source_fd, "rb", closefd=False) as source_stream, \
                        os.fdopen(target_fd, "wb", closefd=True) as target_stream:
                    shutil.copyfileobj(source_stream, target_stream, 1024 * 1024)
                    if (_deb_stamp(os.fstat(source_fd)) != reviewed
                            or _local_deb_stamp(source) != reviewed
                            or target_stream.tell() != source_stat.st_size):
                        raise LocalDebChanged()
            except Exception as exc:
                _unlink_if_exists(target)
                if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
                    raise policy.Refused("写入个人安装暂存时空间不足，需要 %s（含余量）。请释放空间后重试。" %
                                         policy.magnitude(reviewed[-1] + policy.MARGIN),
                                         "insufficient_space") from None
                raise
        finally:
            os.close(source_fd)
        return target

    def install_local_deb(self, source, timeout=None, reviewed=None, approval=None):
        if self.live_mode():
            return {
                "ok": False, "state": "live_blocked",
                "message": "Live 模式只能浏览。请先安装系统并完成账户设置。",
            }
        policy = self.core.install_review()
        try:
            if approval is None and self.command_runner is subprocess.run:
                return {"state":"dependency_failed", "message":"请先检查依赖并确认此次安装。"}
            staged = self.stage_local_deb(source, reviewed=reviewed, approval=approval, policy=policy)
        except LocalDebChanged:
            return {"ok": False, "state": "file_changed", "message": "安装包已变化，请重新读取并确认。"}
        except policy.Refused as exc:
            return {"ok": False, "state": exc.code, "message": str(exc)}
        try:
            if self.command_runner is subprocess.run:
                # Fail before asking for a password if any part of the
                # request path is unacceptable to the privileged reader.
                policy = self.core.install_review()
                try:
                    fd, _, expected = policy.private_source(staged, os.getuid(), pathlib.Path.home())
                    os.close(fd)
                    if expected != approval:
                        raise LocalDebChanged()
                except (OSError, policy.Refused, LocalDebChanged):
                    return {"ok":False, "state":"file_changed", "message":policy.STAGE_ERROR}
            shortcut_package, shortcut_before = "", None
            if self.command_runner is subprocess.run:
                try:
                    shortcut_package = self.local_deb_detail(staged)["package"]
                    shortcut_before = _shortcut_before(shortcut_package)
                except (OSError, ValueError, KeyError):
                    pass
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
            if shortcut_package:
                _shortcut_deb(shortcut_package, "install", shortcut_before, result, local=True)
            try:
                self.core.TransactionJournal(self.result_journal_path()).write({
                    "provider": "local-deb", "action": "install",
                    "app_id": result.get("package") or "本地 DEB",
                    "state": result["state"], "version": result.get("version"),
                    "message": _local_deb_outcome(result)[1],
                })
            except OSError:
                pass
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


class LocalDebChanged(ValueError):
    """The file being copied no longer matches the preview."""


def _local_deb_stamp(path):
    """Notice replacements between displaying a local file and authorizing it."""
    return _deb_stamp(pathlib.Path(path).lstat())


def _deb_stamp(info):
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)


def _local_deb_outcome(result):
    """A launcher or refresh warning after install must not offer to reinstall."""
    state = result.get("state")
    if state == "installed" and result.get("ok") is True:
        return "complete", "软件已安装。"
    if _requires_package_review(result):
        return "warning", result.get("error") or result.get("message") or "应用安装未完成，请先检查软件包状态。"
    if result.get("installed") is True and state in (
            "installed_without_launcher", "installed_with_refresh_warning"):
        return "warning", result.get("error") or "软件已安装，请检查桌面启动入口。"
    message = result.get("message") or result.get("error")
    if state == "authorization_failed" and not message:
        message = "授权未完成，请确认后重试。"
    return "retry", message or "无法确认安装结果，请检查系统安装状态后重试。"


def _wps_helper():
    location = pathlib.Path(__file__).resolve()
    base = location.parent if location.parent.name == "assets" else pathlib.Path("/usr/local/lib/ming-os")
    module = base / "ming_wps_handoff.py"
    if not module.is_file() or module.is_symlink():
        raise ValueError("官网交接组件不可用，请检查应用商店更新。")
    spec = importlib.util.spec_from_file_location("ming_wps_handoff", module)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def _checked_wps_plan(helper, source, plan):
    source.check()
    selected = plan.get("primary", {})
    if (plan.get("ok") and (selected.get("sha256"), selected.get("name"), selected.get("architecture"),
            selected.get("version"), selected.get("archive_bytes")) !=
            (helper.SHA256, helper.PACKAGE, helper.ARCH, helper.VERSION, helper.SIZE)):
        raise ValueError("文件与商店核验的 WPS 版本不一致，未进入安装。")


def _present_local_deb(window, controller, path, standalone=False, wps_transfer=None):
    """Review an untrusted file without touching the install path until confirmation."""
    from gi.repository import Adw, Gio, GLib, Gtk, Pango

    dialog = Adw.Dialog(title="软件安装", content_width=568, content_height=600)
    dialog.set_presentation_mode(Adw.DialogPresentationMode.FLOATING)
    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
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
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    scroll.set_child(content)
    body.append(scroll)
    heading = Gtk.Box(spacing=18)
    icon = package_icon(36)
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

    grid = Gtk.Grid(column_spacing=28, row_spacing=10, visible=False)
    grid.add_css_class("deb-metadata")
    values = []
    for index, caption in enumerate(("文件名", "文件位置", "安装包大小", "软件包架构")):
        grid.attach(label(caption, "deb-muted"), 0, index, 1, 1)
        value = label("", hexpand=True, selectable=True, ellipsize=Pango.EllipsizeMode.MIDDLE)
        values.append(value)
        grid.attach(value, 1, index, 1, 1)
    content.append(grid)
    dependency_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, visible=False)
    dependency_box.add_css_class("deb-metadata")
    dependency_box.append(label("依赖检查", "deb-caption"))
    overview = label("", "deb-body", wrap=True, selectable=True)
    dependency_box.append(overview)
    expansion = Gtk.Expander(label="查看依赖明细", hexpand=True, visible=False)
    extra = label("", wrap=True, selectable=True)
    extra.set_margin_top(8)
    expansion.set_child(extra)
    dependency_box.append(expansion)
    content.append(dependency_box)
    notice = Gtk.Box(spacing=12)
    notice.add_css_class("deb-notice")
    notice.append(Gtk.Image(icon_name="dialog-warning-symbolic", pixel_size=21, valign=Gtk.Align.START))
    notice_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
    source_title = label("请确认软件来源", "deb-caption")
    source_hint = label("此文件来自本地，尚未验证发布者。请仅安装从可信渠道获取的软件。",
                        "deb-body", wrap=True)
    notice_text.append(source_title)
    notice_text.append(source_hint)
    office_warning = label("此版 WPS 的网页子进程出现关闭沙盒的参数。建议等待新版，避免打开不可信文件或链接。",
                           "deb-body", wrap=True)
    office_warning.add_css_class("deb-office-warning")
    office_warning.set_visible(False)
    notice_text.append(office_warning)
    office_scope = label("仅支持全新安装。维护程序不能访问用户主目录，新建的共享配置目录仅向当前用户与系统管理员开放。",
                         "deb-body", wrap=True)
    office_scope.set_visible(False)
    notice_text.append(office_scope)
    risk_ack = Gtk.CheckButton(visible=False)
    risk_text = label("", wrap=True)
    risk_ack.set_child(risk_text)
    risk_ack.add_css_class("deb-risk-ack")
    notice_text.append(risk_ack)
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
    check_packages = Gtk.Button(label="检查软件包", visible=False, halign=Gtk.Align.START)
    check_packages.add_css_class("deb-check-packages")
    body.append(check_packages)

    def check_packages_now(_button):
        if not check_packages.get_visible() or phase not in ("complete", "dependency_failed"):
            return
        try:
            controller.process_spawner(("/usr/local/bin/ming-care", "--page", "check"), shell=False)
        except (OSError, ValueError, subprocess.SubprocessError):
            set_status("无法打开铭卫。请从商店的“失败与帮助”查看安装记录。", "deb-error")

    check_packages.connect("clicked", check_packages_now)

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
    approval = None
    reviewed_identity = None
    started_at = None

    def can_submit():
        return (phase == "review" and not controller.live_mode()
                and (not risk_ack.get_visible() or risk_ack.get_active()))

    def risk_changed(_check):
        if phase == "review":
            confirm.set_sensitive(can_submit())

    risk_ack.connect("toggled", risk_changed)

    def toggle_details(button):
        expanded = button.get_active()
        description.set_visible(expanded)
        arrow.set_from_icon_name("pan-up-symbolic" if expanded else "pan-down-symbolic")
        if expanded:
            description.grab_focus()

    def closed(_dialog):
        nonlocal phase
        phase = "closed"
        if wps_transfer:
            wps_transfer.cleanup()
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

    def inspected(detail, stamp, error, plan=None, issue=""):
        nonlocal reviewed, phase, approval, reviewed_identity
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
        reviewed_identity = (detail.get("package"), detail.get("version"))
        source = pathlib.Path(detail["path"])
        name.set_text("安装 WPS Office（金山办公）" if wps_transfer else "安装 " + detail["package"])
        name.set_tooltip_text(detail["package"])
        version.set_text("版本 " + detail["version"] + "　·　本地安装包")
        fields = (source.name, str(source.parent), GLib.format_size(stamp[-1]),
                  detail["architecture"])
        for widget, value in zip(values, fields):
            widget.set_text(value)
            widget.set_tooltip_text(value)
        grid.set_visible(True)
        if wps_transfer and plan and plan.get("ok"):
            source_title.set_text("已比对金山官网样本")
            source_hint.set_text("文件大小、SHA256、包名、版本和架构均与商店记录一致。未验证厂商签名。请自行阅读厂商协议。")
            values[1].set_text("本次下载的私有暂存目录")
        office_warning.set_visible(detail["package"] == "wps-office" and
                                   detail["version"] == "12.1.2.30327.AK.preread.sw")
        office_scope.set_visible(office_warning.get_visible())
        if detail["package"] == "wps-office" and not controller.live_mode():
            notice = _wps_existing_notice()
            if notice:
                phase = "dependency_failed"
                approval = None
                check_packages.set_visible(True)
                lock.set_visible(False)
                confirm_text.set_text("重新检查")
                confirm.set_sensitive(True)
                set_status(notice, "deb-error")
                return False
        if detail["package"] == "uuyc":
            source_title.set_text("远程服务与数据清理风险")
            source_hint.set_text("已核查的 UU 远程 4.53.0.8311-1 安装后会启动系统级远控服务。"
                                 "厂商卸载脚本还会清理多个本地账户的配置及远程协助资料。请核对版本并先备份。")
            risk_text.set_text("我了解远控服务会自启，卸载可能清理其他用户的配置")
            risk_ack.set_visible(not issue and not controller.live_mode())
        elif detail["package"] == "com.alibabainc.dingtalk" and detail["version"] == "9.0.0.261201001":
            source_title.set_text("此版本未通过隔离检查")
            source_hint.set_text("同版本钉钉在测试中安装了高权限辅助程序，启动时检测到影响沙盒的参数。"
                                 "尚未验证本地文件的发布者。建议取消安装，等待新版。")
            risk_text.set_text("我了解此版本的权限和应用隔离风险")
            risk_ack.set_visible(not issue and not controller.live_mode())
        if plan is not None:
            policy = controller.core.install_review()
            dependency_box.set_visible(True)
            if plan.get("ok"):
                overview.set_text(policy.summary(plan))
                expansion.set_visible(bool(plan["dependencies"]))
                extra.set_text(policy.detail_lines(plan))
                approval = policy.approval(plan) if not issue else None
            else:
                overview.set_text("尚不能安全安装此软件包")
            if issue:
                phase = "dependency_failed"
                check_packages.set_visible(plan.get("code") == "dpkg_broken")
                lock.set_visible(False)
                confirm_text.set_text("重新检查")
                confirm.set_sensitive(True)
                set_status(issue, "deb-error")
                return False
        description.set_text("\n".join(filter(None, [
            "包名　" + detail["package"], "版本　" + detail["version"],
            "路径　" + str(source), detail["notice"], detail["description"][:4096]])))
        details.set_sensitive(True)
        phase = "review"
        lock.set_visible(True)
        confirm_text.set_text("授权并安装")
        live = controller.live_mode()
        set_status("Live 模式只能浏览，请先安装系统并完成账户设置。" if live else "")
        confirm.set_sensitive(can_submit())
        if live:
            phase = "blocked"
        return False

    def inspect():
        nonlocal phase, approval, reviewed_identity
        phase = "loading"
        approval = None
        reviewed_identity = None
        risk_ack.set_visible(False)
        risk_ack.set_active(False)
        office_warning.set_visible(False)
        office_scope.set_visible(False)
        check_packages.set_visible(False)
        source_title.set_text("请确认软件来源")
        source_hint.set_text("此文件来自本地，尚未验证发布者。请仅安装从可信渠道获取的软件。")
        dependency_box.set_visible(False)
        expansion.set_expanded(False)
        expansion.set_visible(False)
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
                plan, problem = (None, "") if controller.live_mode() else controller.dependency_preview(detail)
                if wps_transfer:
                    _checked_wps_plan(_wps_helper(), wps_transfer, plan or {})
                if stamp != _local_deb_stamp(path):
                    raise ValueError("文件在读取时已变化，请重新读取。")
                GLib.idle_add(inspected, detail, stamp, "", plan, problem)
            except FileNotFoundError:
                GLib.idle_add(inspected, None, None, "找不到安装包。请检查文件是否已移动，或重新连接存放文件的设备。")
            except PermissionError:
                GLib.idle_add(inspected, None, None, "没有读取这个安装包的权限。请选择你有权访问的文件。")
            except OSError:
                GLib.idle_add(inspected, None, None, "暂时无法读取安装包，请检查文件和存储设备后重试。")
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
        check_packages.set_visible(_requires_package_review(result))
        if outcome == "retry":
            risk_ack.set_sensitive(True)
            changed = result.get("state") in ("file_changed","candidate_changed","network_failed",
                                               "dependency_failed","insufficient_space")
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
            if local_sound_completion(result, reviewed_identity, started_at):
                _optional_feedback("task-complete")
        return False

    def submit(_button):
        nonlocal phase, started_at
        if phase in ("inspection_failed", "dependency_failed"):
            inspect()
            return
        if not can_submit():
            return
        phase = "installing"
        started_at = time.monotonic()
        risk_ack.set_sensitive(False)
        dialog.set_can_close(False)
        for button in (cancel, confirm, close):
            button.set_sensitive(False)
        confirm_text.set_text("正在处理…")
        set_status("正在请求系统授权并安装软件，请等待系统返回结果。")

        def worker():
            try:
                if wps_transfer:
                    wps_transfer.check()
                if reviewed != _local_deb_stamp(path):
                    result = {"state": "file_changed", "message": "安装包已变化，请重新读取并确认。"}
                else:
                    result = controller.install_local_deb(path, reviewed=reviewed, approval=approval)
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


STORE_ART = pathlib.Path(__file__).with_name("ming-store-art27")
if not STORE_ART.is_dir():
    STORE_ART = pathlib.Path("/usr/local/lib/ming-os/ming-store-art27")

# Editorial choices are just IDs. Missing applications never become store records.
DISCOVERY = (
    ("常用软件", ("wechat", "wps", "uuyc", "workbuddy", "qq", "papyrus", "ming-papyrus-workbench",
                "ming-browser", "libreoffice", "firefox-esr")),
    ("聊天与协作", ("qq", "tencent-meeting", "feishu", "dingtalk", "wecom", "tencent-docs")),
    ("远程与网盘", ("uuyc", "baidunetdisk", "todesk", "sunlogin", "alipan", "quark", "nutstore", "remmina")),
    ("轻量好用", ("ming-calculator", "ming-recorder", "ming-tea", "mpv", "flameshot",
                "7zip", "simple-scan", "keepassxc", "remmina")),
    ("影音与创作", ("ming-music", "qqmusic", "netease-cloud-music", "bilibili", "vlc", "obs-studio", "mpv")),
)
DESKTOP_APPS = {
    "ming-browser": ("ming-browser.desktop", "ruoheng-browser.desktop"),
    "papyrus": ("papyrus.desktop", "papyrus-workbench.desktop"),
    "ming-calculator": ("ming-calculator.desktop",),
    "ming-music": ("ming-music.desktop",),
    "ming-recorder": ("ming-recorder.desktop",),
    "ming-tea": ("ming-tea.desktop",),
}
STORE_COPY = {
    "papyrus": (MING_APP_ICONS["papyrus"][1], "文档、表格与 PDF 工作台"),
    "ming-papyrus-workbench": (MING_APP_ICONS["ming-papyrus-workbench"][1], "文档、表格与 PDF 工作台"),
    "ming-browser": (MING_APP_ICONS["ming-browser"][1], "浏览网页，随时查找资料"),
    "ming-calculator": (MING_APP_ICONS["ming-calculator"][1], "日常计算与百分比换算"),
    "ming-music": (MING_APP_ICONS["ming-music"][1], "搜索本地音乐与整理歌单"),
    "ming-recorder": (MING_APP_ICONS["ming-recorder"][1], "截图、录屏与轻剪辑"),
    "ming-tea": ("chat", "随时可用的个人助理"),
    "firefox-esr": ("world", "浏览网页，管理书签与标签页"),
    "libreoffice": ("note", "文档、表格与演示文稿"),
    "vlc": ("play", "轻松播放本地影音文件"),
    "mpv": ("media", "轻量视频播放器"),
    "7zip": ("archive", "在终端压缩和解压文件"),
    "flameshot": ("image", "区域截图与快速标注"),
    "keepassxc": ("lock", "管理本地密码库"),
    "simple-scan": ("scan", "扫描文档与照片"),
    "audacity": ("music", "录制和编辑音频"),
    "gimp": ("image", "修图与图像合成"),
    "inkscape": ("note", "绘制矢量插图"),
    "obs-studio": ("video", "录屏与直播推流"),
    "thunderbird": ("mail", "收发邮件与管理日程"),
    "wechat": ("chat", "微信 Linux 版，聊天与文件传输"),
    "qq": ("messages", "QQ Linux 版，消息与群聊"),
    "tencent-meeting": ("meeting", "腾讯会议 Linux 版，参加和安排会议"),
    "wps": ("doc", "文档、表格与演示文稿"),
    "tencent-docs": ("sheets", "多人协作编辑表格与文档"),
    "dingtalk": ("agenda", "团队沟通与考勤"),
    "thunder": ("archive", "文件下载管理"),
    "qqmusic": ("music", "音乐播放"),
    "netease-cloud-music": ("music", "音乐播放"),
}

# Bundled topic symbols, never a remote path or an imitation of a publisher logo.
_TOPIC_ART = {
    MARKET.OFFICE: "note", MARKET.CHAT: "chat", MARKET.TEAM: "team", MARKET.AI: "assistant",
    MARKET.REMOTE: "remote", MARKET.CLOUD: "cloud", MARKET.MEDIA: "play", MARKET.BROWSER: "world",
    MARKET.LEARN: "learning", MARKET.DEV: "code", MARKET.DESIGN: "image", MARKET.GAME: "media",
}


def fallback_art(item):
    known = STORE_COPY.get(item.get("app_id"))
    return known[0] if known else _TOPIC_ART.get(MARKET.groups(item)[0], "tools")


def _wps_handoff_available(item):
    return (item.get("source_id") == "vendor-official" and item.get("app_id") == "wps"
            and item.get("installation_mode") == "user-provided"
            and official_link(item) == "https://linux.wps.cn/")


class _StorePackages(dict):
    """Keep completed and interrupted operations distinct after one dpkg scan."""
    def __init__(self):
        super().__init__()
        self.pending = {}


def _pending_label(flags):
    if not re.fullmatch(r"[uihrp][ncHUFtWi]R?", flags):
        return ""
    if flags.endswith("R"):
        return "软件包需要修复"
    if flags[0] in "rp" and flags[1] in "HUF":
        return "卸载中断"
    return {"H":"安装中断", "F":"配置中断", "U":"等待配置",
            "W":"等待关联任务", "t":"待处理触发器"}.get(flags[1], "")


def _pending_state(flags):
    label = _pending_label(flags or "") or "软件包状态未确认"
    return {"installed": False, "state": "configuration_pending",
            "notice": label + "。请先保存工作并在铭卫检查软件包状态，暂勿重复安装或卸载。"}


WPS_UNREADABLE = "暂时无法核对 WPS 的目录状态，已暂停获取和安装。请先检查软件包。"


def _wps_existing_notice():
    # Match the installer's fresh-only rule. Never open a file or enumerate
    # entries in the vendor directory, even to identify a previous account.
    try:
        pathlib.Path("/opt/kingsoft").lstat()
    except FileNotFoundError:
        return ""
    except OSError:
        return WPS_UNREADABLE
    return ("检测到已有 WPS 目录。为保护原有资料，暂不支持覆盖安装或重新安装。"
            "无需再次下载，请勿手动清理目录。")


def _maintenance_notice(item, state):
    if state.get("state") == "configuration_pending":
        return state.get("notice") or _pending_state(state.get("pending_status"))["notice"]
    if (not state.get("installed") and state.get("state") != "status_unavailable"
            and _wps_handoff_available(item)):
        return _wps_existing_notice()
    return ""


def _store_packages(runner=subprocess.run):
    """One local read for all visible apps, including vendor-provided packages."""
    try:
        result = runner(["dpkg-query", "-W", "-f=${Package}\t${db:Status-Abbrev}\t${Version}\t${Architecture}\n"],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                        check=False, shell=False, timeout=10)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    if result.returncode:
        return None
    installed = _StorePackages()
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        # The third dpkg flag is significant. In particular, iiR is a
        # damaged package that requires reinstallation, not a usable app.
        if len(fields) != 4:
            continue
        name, flags, version, arch = fields
        flags = flags.strip()
        if flags in ("ii", "hi"):
            installed[name] = {"installed": True, "version": version, "architecture": arch}
        else:
            if _pending_label(flags):
                installed.pending[name] = _pending_state(flags)
    # If architectures disagree, never treat the incomplete package as ready.
    for name in installed.pending:
        installed.pop(name, None)
    return installed


_MANAGEMENT_PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,199}(?::[a-z0-9-]{1,40})?\Z")
_MANAGEMENT_IMAGE_RE = re.compile(r"(?:[a-f0-9]{12}|[a-f0-9]{64})\Z")
_MANAGEMENT_WINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_MANAGEMENT_FLATPAK_RE = re.compile(
    r"app/[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*){2,}"
    r"/[A-Za-z0-9][A-Za-z0-9_.-]{0,199}/[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\Z")
_MANAGEMENT_MAX_OUTPUT = 4 * 1024**2


def _management_size(value):
    return value if type(value) is int and 0 < value <= 2**50 else None


def _management_text(value, limit=120):
    # These values are display-only and may originate in third-party receipts.
    return "".join(c for c in value if c.isprintable()).strip()[:limit] if isinstance(value, str) else ""


def _management_read(argv, runner=subprocess.run, timeout=5):
    try:
        result = runner(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                        shell=False, timeout=timeout, encoding="utf-8", errors="replace")
        return result if len(result.stdout) <= _MANAGEMENT_MAX_OUTPUT else None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def _management_packages(runner=subprocess.run):
    """dpkg status for the manager only; Installed-Size is package metadata."""
    result = _management_read(["/usr/bin/dpkg-query", "--admindir=/var/lib/dpkg", "-W",
        "-f=${Package}\t${db:Status-Abbrev}\t${Version}\t${Architecture}\t"
        "${Installed-Size}\t${Essential}\t${Protected}\t${Priority}\n"], runner)
    if result is None or result.returncode:
        return None
    packages, duplicate = {}, set()
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) != 8:
            continue
        name, flags, version, arch, kib, essential, protected, priority = fields
        if not _MANAGEMENT_PACKAGE_RE.fullmatch(name) or ":" in name or not re.fullmatch(r"[a-z0-9-]{1,40}", arch):
            continue
        if name in packages:
            duplicate.add(name)
        packages[name] = {
            "installed": flags.strip() in ("ii", "hi"), "version": _management_text(version),
            "architecture": arch, "size": _management_size(int(kib) * 1024) if re.fullmatch(r"[0-9]{1,13}", kib) else None,
            "protected": essential == "yes" or protected == "yes" or priority in ("required", "important"),
        }
    # A management row represents a package, not an arbitrarily picked architecture.
    return {name: item for name, item in packages.items() if name not in duplicate}


def _management_desktop(path, uid, languages):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022
                    or not 0 < info.st_size <= 64 * 1024):
                return None
            data = source.read(64 * 1024 + 1).decode("utf-8")
        if len(data) > 64 * 1024:
            return None
    except (OSError, UnicodeError):
        return None
    # Parse only presentation fields in [Desktop Entry]. In particular Exec
    # and DBusActivatable are never interpreted or passed to a launcher.
    name_keys = ["Name[" + tag + "]" for tag in languages if re.fullmatch(r"[A-Za-z_@-]{1,32}", tag)]
    fields, active = {}, False
    for line in data.splitlines():
        line = line.strip()
        if line.startswith("["):
            if active:
                break
            active = line == "[Desktop Entry]"
        elif active:
            key, sep, value = line.partition("=")
            if sep and key in (*name_keys, "Name", "Type", "Hidden", "NoDisplay"):
                if key in fields:
                    return None
                fields[key] = value
    if fields.get("Type") != "Application" or any(
            fields.get(key, "").lower() == "true" for key in ("Hidden", "NoDisplay")):
        return None
    for rank, key in enumerate((*name_keys, "Name")):
        name = _management_text(fields.get(key))
        if name:
            return rank, name
    return None


def _management_debs(packages, *, runner=subprocess.run, applications=pathlib.Path("/usr/share/applications"),
                     trusted_uid=None, languages=()):
    """Identify a visible app only through a non-diverted, unambiguous dpkg owner."""
    if packages is None:
        return [], False
    try:
        if applications.resolve(strict=True) != applications:
            return [], False
        checked = (applications, *applications.parents) if trusted_uid is None else (applications,)
        trusted_uid = 0 if trusted_uid is None else trusted_uid
        for path in checked:
            info = path.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != trusted_uid or info.st_mode & 0o022:
                return [], False
    except OSError:
        return [], False
    result = _management_read(["/usr/bin/dpkg-query", "--admindir=/var/lib/dpkg", "--search",
                               str(applications / "*.desktop")], runner)
    if result is None or result.returncode not in (0, 1):
        return [], False
    # Code 1 with no owners is normal on an installation without Debian GUI apps.
    if result.returncode == 1 and result.stdout:
        return [], False
    matching, blocked = {}, set()
    for line in result.stdout.splitlines():
        owners, sep, file = line.partition(": ")
        if not sep:
            continue
        path = pathlib.Path(file)
        if path.parent != applications or path.suffix != ".desktop":
            continue
        parsed = owners.split(", ")
        if len(parsed) != 1 or not _MANAGEMENT_PACKAGE_RE.fullmatch(parsed[0]):
            blocked.add(path)  # diversions and shared file records are not application identities
            continue
        package, _, arch = parsed[0].partition(":")
        state = packages.get(package, {})
        if state.get("installed") and (not arch or state.get("architecture") == arch):
            matching.setdefault(path, set()).add(package)
        else:
            blocked.add(path)
    named = {}
    for path, owners in matching.items():
        if path in blocked or len(owners) != 1:
            continue
        descriptor = _management_desktop(path, trusted_uid, languages)
        if descriptor:
            package = next(iter(owners))
            choice = (*descriptor, path.name)
            if package not in named or choice < named[package]:
                named[package] = choice
    return [dict(kind="deb", id=package, name=value[1], desktop_id=value[2], route="inspect",
                 origin="来源未与商店核实", **packages[package])
            for package, value in sorted(named.items())], True


def _management_compatible(runner=subprocess.run):
    # Installed compatibility helper does the user's reads with its existing
    # AppImage and libflatpak validators. A broken lane never hides other formats.
    result = _management_read(["/usr/local/bin/ming-open-package", "--inventory"], runner, timeout=7)
    if result is None or result.returncode:
        return {"unavailable": ["AppImage", "Flatpak", "Windows"]}
    try:
        report = json.loads(result.stdout)
        if isinstance(report, dict) and report.get("schema") == 1 and all(
                isinstance(report.get(key), list) for key in ("appimages", "flatpaks", "wine", "unavailable")):
            return report
    except (ValueError, RecursionError):
        pass
    return {"unavailable": ["AppImage", "Flatpak", "Windows"]}


def _management_rows(catalog, debs, compatible, packages=None, portable=()):
    rows = {}
    packages = packages or {}
    for item in debs:
        rows[("deb", item["id"])] = item
    for item in catalog:
        state = item.get("_installed_state", {})
        if not state.get("installed") or item.get("installation_mode") == "website":
            continue
        key = item.get("package_name") or item["app_id"]
        wine = item.get("source_id") == "wine-official"
        kind = "wine" if wine else "deb"
        identity = (item.get("wine_app_id") or item["app_id"]) if wine else key
        current = rows.get((kind, identity), {})
        package = {} if wine else packages.get(key, {})
        if current.get("item") is not None:
            continue
        protected = bool(current.get("protected") or package.get("protected")
                         or item.get("protected") or state.get("protected"))
        rows[(kind, identity)] = dict(kind=kind, id=identity, name=MARKET.title(item),
            version=_management_text(state.get("version")), size=current.get("size") or package.get("size"),
            desktop_id=current.get("desktop_id"),
            protected=protected, route="inspect" if protected else "wine" if wine else "catalog", item=item,
            origin=("管理渠道：" + SOURCES.get(item.get("source_id"), "应用商店")) if not protected
            else "系统软件包")
    for item in compatible.get("flatpaks", ()):
        if not isinstance(item, dict):
            continue
        ref = _management_text(item.get("ref"), 660)
        scope = item.get("scope")
        if (ref != item.get("ref") or not _MANAGEMENT_FLATPAK_RE.fullmatch(ref)
                or scope not in ("user", "system")):
            continue
        installation = _management_text(item.get("installation"), 80) if scope == "system" else ""
        rows.setdefault(("flatpak", scope, installation, ref), dict(kind="flatpak", id=ref,
            name=_management_text(item.get("name")) or ref.split("/")[1], scope=scope,
            installation=installation, version=_management_text(item.get("version")),
            size=_management_size(item.get("installed_size")), origin=_management_text(item.get("origin")),
            signed=item.get("can_update") is True, route="flatpak" if scope == "user" else "inspect"))
    recognized = {item["_installed_state"].get("managed_id"): item for item in portable
                  if item.get("_installed_state", {}).get("managed_id")}
    for item in compatible.get("appimages", ()):
        if not isinstance(item, dict):
            continue
        app_id = item.get("app_id")
        if (not isinstance(app_id, str) or not _MANAGEMENT_IMAGE_RE.fullmatch(app_id)
                or item.get("ok") is not True or item.get("state") != "installed"):
            continue
        recipe = recognized.get(app_id)
        approved = None
        if recipe and recipe["_installed_state"].get("sha256") == item.get("sha256"):
            approved = recipe
        rows.setdefault(("appimage", app_id), dict(kind="appimage", id=app_id,
            name=MARKET.title(approved) if approved else _management_text(item.get("name")) or app_id[:12],
            version=_management_text(approved["_installed_state"].get("version")) if approved else "",
            origin="与商店目录匹配" if approved else "本机托管文件",
            size=_management_size(item.get("size")),
            route="catalog" if approved else "appimage", item=approved))
    for item in compatible.get("wine", ()):
        if not isinstance(item, dict):
            continue
        app_id = item.get("app_id")
        if (not isinstance(app_id, str) or not _MANAGEMENT_WINE_RE.fullmatch(app_id)
                or item.get("state") not in ("installed", "installed_with_refresh_warning")):
            continue
        rows.setdefault(("wine", app_id), dict(kind="wine", id=app_id,
            name=_management_text(item.get("name")) or app_id, origin="本机托管的兼容环境",
            version="", route="wine"))
    order = {"deb": 0, "flatpak": 1, "appimage": 2, "wine": 3}
    return sorted(rows.values(), key=lambda row: (order[row["kind"]], row["name"].casefold(), row["id"]))


# These are separate, unprivileged Flatpak plans. They must not enter the
# DEB queue, the system transaction helper, or automatic bulk updates.
# The review catalog also holds candidates. Graphs remains off the shelf
# after a nonzero exit when saving a real project in the isolated task lab.
PUBLISHER_RELEASES = frozenset(("com.github.huluti.Curtail",
                               "io.github.mihnea_radulescu.quickpdfjoin"))


def _publisher_dir():
    here = pathlib.Path(__file__).resolve()
    if here.parent == pathlib.Path("/usr/local/bin"):
        return pathlib.Path("/usr/local/lib/ming-os/ming-compat")
    if here.parent.name == "assets":
        return here.parents[1] / "apps/ming-compat"
    return None


def _publisher_search(query):
    """Local, fixed search results. No queries to Flathub during typing."""
    directory = _publisher_dir()
    if directory is None or os.uname().machine not in ("x86_64", "amd64"):
        return []
    path = directory / "publisher_catalog27.py"
    if path.is_symlink() or not path.is_file() or path.resolve() != path:
        return []
    spec = importlib.util.spec_from_file_location("ming_reviewed_catalog", path)
    data = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(data)
    results = []
    for item in data.APPLICATIONS:
        if item["app_id"] not in PUBLISHER_RELEASES:
            continue
        row = dict(item, source_id="publisher-flatpak", summary="Flatpak · " + item["summary"],
                   categories=[item["category"]], _installed_state={})
        if MARKET.matches(row, query):
            results.append(row)
    return results


# Only immutable local data is considered for search. The compatibility
# centre separately binds every operation to the two exact reviewed releases.
PORTABLE_APPS = {
    "saber": ("Saber", "课堂手写笔记与草图", ("办公文档", "学习教育")),
    "localsend": ("LocalSend", "同一网络下发送文件与文字", ("网盘与下载", "聊天社交")),
}
_COMPAT_IMPORT = threading.RLock()


def _portable_search(query):
    if os.uname().machine not in ("x86_64","amd64"):
        return []
    items=[]
    for key,(name,summary,groups) in PORTABLE_APPS.items():
        row = dict(app_id=key, name=name, summary="AppImage · "+summary, categories=list(groups),
                   source_id="publisher-appimage", _installed_state={})
        if MARKET.matches(row,query):
            items.append(row)
    return items


def _portable_module(ui=False):
    directory = _publisher_dir()
    if not directory or not sys.platform.startswith("linux") or os.uname().machine not in ("x86_64","amd64"):
        raise ValueError("个人应用组件不可用。")
    names = ("packages","portable_store27") + (("portable_ui27",) if ui else ())
    with _COMPAT_IMPORT:
        for name in names:
            path=directory/(name+".py")
            if (path.resolve(strict=True) != path or not path.is_file()
                    or (name in sys.modules and getattr(sys.modules[name],"__file__","") != str(path))
                    or (pathlib.Path("/usr/local") in directory.parents and any(
                        p.stat().st_uid!=0 or p.stat().st_mode & 0o022 for p in (path,*path.parents)))):
                raise ValueError("个人应用组件来源不一致。")
        sys.path.insert(0,str(directory))
        try:
            module=importlib.import_module(names[-1])
        finally:
            sys.path.remove(str(directory))
        if any(getattr(sys.modules.get(name),"__file__","") != str(directory/(name+".py")) for name in names):
            raise ValueError("个人应用组件不匹配。")
        return module


def _portable_installed():
    """For background use only. Never download, start an app, or install here."""
    rows=[]
    partial=False
    if not sys.platform.startswith("linux"):
        return rows,partial
    for item in _portable_search(""):
        try:
            status = _portable_module().installed_status(item["app_id"], with_identity=True)
            if status:
                item["_installed_state"] = status
                rows.append(item)
        except (ImportError,OSError,ValueError,RuntimeError):
            partial=True
    return rows,partial


def _publisher_panel(app_id):
    directory = _publisher_dir()
    if app_id not in PUBLISHER_RELEASES or directory is None or not sys.platform.startswith("linux"):
        raise ValueError("此应用尚未完成本机安装核验。")
    names = ("packages","flatpak27","publisher_catalog27","publisher27","publisher_ui27")
    for name in names:
        path = directory / (name + ".py")
        if (path.resolve(strict=True) != path or not path.is_file()
                or (name in sys.modules and getattr(sys.modules[name], "__file__", "") != str(path))):
            raise ValueError("个人应用组件来源不一致，请重新打开商店。")
    sys.path.insert(0, str(directory))
    try:
        ui = importlib.import_module("publisher_ui27")
    finally:
        sys.path.remove(str(directory))
    return ui.widget(app_id)


def previous_applications(items, records):
    """Journal entries are hints only. Never trust a URL, path, title or command from a receipt."""
    last = {}
    for record in records:
        if (type(record) is not dict or record.get("ok") is not True or
                record.get("state") not in ("succeeded","refresh_warning") or
                record.get("action") not in ("install","update","remove")):
            continue
        source, identity = record.get("provider"), record.get("app_id")
        if source not in ("ming-official","vendor-official","debian-apt") or not isinstance(identity,str):
            continue
        if not isinstance(record.get("installed_state"), dict):
            continue
        valid = record["action"] != "remove"
        if record["installed_state"].get("installed") is valid:
            last[(source,identity)] = valid
    matches = []
    for item in items:
        state = item.get("_installed_state") or {}
        if (last.get((item.get("source_id"), item.get("app_id"))) and item.get("enabled") is True
                and not item.get("protected") and item.get("installation_mode") != "user-provided"
                and state.get("installed") is False
                and state.get("state") not in ("status_unavailable","configuration_pending")):
            matches.append(item)
    return matches


def _office_item(item):
    return MARKET.OFFICE in MARKET.groups(item)


def _store_inventory(controller, query="", source_id="all", curated=False, *, home_preview=False,
                     updates_only=False):
    """Keep the first paint independent of the full on-disk AppStream index."""
    if home_preview and (not curated or query or source_id != "all"):
        raise ValueError("首页预览只适用于未筛选的推荐页。")
    if updates_only and (curated or home_preview or query or source_id != "all"):
        raise ValueError("更新检查需要所有软件来源。")
    packages = _store_packages()
    has_office = False
    items, statuses, identities = [], [], {}
    if updates_only and packages is None:
        statuses.append({"ok": False, "source_id": "debian-apt", "message": "无法读取软件包安装状态。"})

    def installed_candidate(item):
        # Only a read-side filter. Keep installed packages, all their competing
        # providers and their trusted-index checks. A website is never a package.
        return (packages is not None and item.get("installation_mode") != "website"
                and bool((packages.get(item.get("package_name") or item["app_id"]) or {}).get("installed")))
    section = "official" if curated else "catalog"
    aliases = {}
    if query:
        try:
            for entry in controller.featured_apps(query):
                for provider_id, app_id in entry["sources"]:
                    aliases.setdefault(provider_id, []).append(app_id)
        except controller.core.StoreError:
            pass
    for provider_id in controller.providers_for_section(section):
        if source_id not in (None, "", "all", provider_id):
            continue
        try:
            provider = controller.catalog.registry.get(provider_id)
            if curated and isinstance(provider, controller.core.DebianAptProvider):
                provider = controller.core.DebianAptProvider(provider.catalog_root, runner=provider.runner,
                                                             appstream_paths=())
            # Filter the provider's validated local records. Hints cannot add a
            # product, bypass source selection or replace availability checks.
            if query:
                ids = set(aliases.get(provider_id, ()))

                def selected(item):
                    return item["app_id"] in ids or MARKET.matches(item, query)

                if isinstance(provider, (controller.core.CatalogProvider, controller.core.SparkPublicProvider)):
                    matches = provider.search("", predicate=selected)
                else:
                    matches = [item for item in provider.search("") if selected(item)]
            elif updates_only and provider_id != "wine-official":
                # Avoid copying, ranking and running apt-cache policy for the
                # entire uninstalled AppStream catalog on a cold Updates page.
                if isinstance(provider, (controller.core.CatalogProvider, controller.core.SparkPublicProvider)):
                    matches = provider.search("", predicate=installed_candidate)
                else:
                    matches = [item for item in provider.search("") if installed_candidate(item)]
            else:
                matches = provider.search("")
            if isinstance(provider, controller.core.DebianAptProvider):
                if home_preview:
                    # The banner needs only the existence of a collection. Never
                    # expose unchecked records to a card, detail, or action. Keep
                    # every heading's full selection and same-package alternatives.
                    has_office = any(_office_item(item) for item in matches)
                    ids = {key for _, keys in DISCOVERY for key in keys}
                    ids.update(DESKTOP_APPS)
                    ids.add("ming-papyrus-workbench")
                    matches = [item for item in matches if item["app_id"] in ids
                               or item["package_name"] in identities]
                provider.availability(matches)
            if provider_id == "spark-public" and source_id == provider_id and not matches and not provider.cache_trusted:
                statuses.append({"ok": False, "source_id": provider_id,
                                 "message": provider.last_error or "请在「软件源」中联网核验星火目录。"})
            if provider_id == "ming-official" and source_id == provider_id and not provider.search(""):
                statuses.append({"ok": False, "source_id": provider_id, "message": "Ming 官方签名目录为空。"})
        except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            statuses.append({"ok": False, "source_id": provider_id, "message": str(exc)})
            continue
        for raw in matches:
            item = dict(raw)
            package = item.get("package_name") or item["app_id"]
            state = (packages.get(package) or getattr(packages, "pending", {}).get(package) or {"installed":False}
                     if packages is not None else {"installed": False, "state":"status_unavailable"})
            if item.get("installation_mode") == "website":
                # An installed package with the same name could be entirely
                # unrelated. Never merge it with a vendor's read-only entry.
                package = ("website", item["app_id"])
                state = {"installed": False, "state": "web_only"}
            if provider_id == "wine-official":
                state = provider.installed_state(item["app_id"])
            if provider_id == "vendor-official" and item.get("installation_mode") == "catalog":
                try:
                    provider.resolve(item["app_id"])
                except controller.core.StoreError as exc:
                    item.update(enabled=False, disabled_reason=str(exc))
            item["_installed_state"] = state
            if package in identities:
                identities[package].setdefault("_alternatives", []).append(item)
                continue
            identities[package] = item
            items.append(item)
    if not home_preview:
        items.sort(key=lambda item: MARKET.rank(item, query))
    payload = {"items": items, "statuses": statuses}
    if home_preview:
        payload["has_office"] = has_office
    return payload


def _update_center_state():
    # Share the update center's owner list and its bounded cache reader. The
    # cache is display-only and can never contribute a transaction target.
    for path in (pathlib.Path("/usr/local/lib/ming-os/ming-updates/updates.py"),
                 pathlib.Path(__file__).resolve().parents[1] / "apps/ming-updates/updates.py"):
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("ming_update_store_view", path)
            center = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(center)
            data = center.load(center.CACHEDIR / "summary-v1.json")
            if data.get("schema") != 1:
                data = {}
            return set(center.APP_LABELS), data, center.valid_apps(data.get("apps"))
        except (ImportError, OSError, AttributeError, ValueError, TypeError):
            return set(), {}, []
    return set(), {}, []


def _low_memory():
    if os.environ.get("MING_LOW_RESOURCE") == "1":
        return True
    try:
        info = pathlib.Path("/proc/meminfo").read_text()
        match = re.search(r"^MemTotal:\s+(\d+) kB", info, re.M)
        return bool(match and int(match[1]) <= 4 * 1024**2)
    except OSError:
        return False


# No tone for immediate UI actions or for entering an authorization prompt.
LONG_SOUND_SECONDS = 3.0


def _long_enough(started_at):
    return isinstance(started_at, (int, float)) and time.monotonic() - started_at >= LONG_SOUND_SECONDS


def local_sound_completion(result, reviewed_identity, started_at):
    return bool(isinstance(result, dict) and result.get("ok") is True
                and result.get("action") == "install" and result.get("installed") is True
                and result.get("state") == "installed"
                and isinstance(reviewed_identity, tuple) and all(reviewed_identity)
                and reviewed_identity == (result.get("package"), result.get("version"))
                and _long_enough(started_at))


def completed_installation(item, result):
    """Only update the visible product from its own confirmed dpkg state."""
    state = result.get("installed_state")
    if (result.get("ok") is not True or result.get("state") not in ("succeeded", "refresh_warning")
            or result.get("provider") != item.get("source_id")
            or result.get("app_id") != item.get("app_id")
            or result.get("action") not in ("install", "update", "remove")
            or not isinstance(state, dict)
            or state.get("installed") is not (result["action"] != "remove")):
        return None
    if state["installed"] and (not isinstance(state.get("version"), str) or not state["version"]):
        return None
    return dict(state)


class StoreJobs:
    """Serialize authorizations. A paused download relinquishes its place."""
    def __init__(self, controller, dispatch, changed, schedule=None, completed_sound=None):
        self.schedule = schedule
        self.completed_sound = completed_sound
        self.controller = controller
        self.dispatch = dispatch
        self.changed = changed
        self.jobs = []
        self.active = None
        self.closed = False
        self.review_handler = None

    def pending(self, item):
        key = item.get("package_name") or item["app_id"]
        return next((job for job in self.jobs if job["key"] == key and not job.get("result")), None)

    def enqueue(self, item, action, notify=None):
        if self.closed or self.pending(item):
            return False
        job = {"item": item, "key": item.get("package_name") or item["app_id"],
               "action": action, "notify": notify, "state": "queued", "label": "等待处理"}
        self.jobs.append(job)
        self._publish(job)
        self._advance()
        return True

    def pause(self, job):
        if job["state"] == "queued":
            job.update(state="paused", label="已暂停排队")
        elif job["state"] == "downloading":
            job["pause_requested"].set()
            job.update(state="pausing", label="正在暂停下载")
        else:
            return False
        self._publish(job)
        return True

    def resume(self, job):
        if job["state"] != "paused" or self.closed:
            return False
        job.update(state="queued", label="等待继续")
        self._publish(job)
        self._advance()
        return True

    def cancel(self, job):
        if job["state"] not in ("queued", "paused"):
            return False
        self._finish(job, {"state": "cancelled", "message": "已取消排队。"})
        return True

    def _publish(self, job):
        if job["notify"]:
            job["notify"](job)
        self.changed()

    def _finish(self, job, result):
        if job.get("result"):
            return
        if result.get("state") == "paused":
            job.update(state="paused", label="下载已暂停，继续时重新验证来源")
            self.active = None
            self._publish(job)
            self._advance()
            return
        # Bind feedback to a genuine successful install/update result for
        # this active job. Do not sonify refresh-warning, unrelated/missing
        # state, cancellation, download-only, duplicate, or a closed Store.
        sound_ok = (not self.closed and self.active is job
                    and job["action"] in ("install", "update")
                    and result.get("action") == job["action"]
                    and result.get("state") == "succeeded"
                    and completed_installation(job["item"], result) is not None
                    and _long_enough(job.get("sound_started_at")))
        job["result"] = dict(result, action=job["action"])
        job["state"] = result.get("state", "failed")
        job["label"] = operation_presentation(job["result"])["message"]
        self._publish(job)
        if sound_ok and self.completed_sound is not None:
            try:
                self.completed_sound("task-complete")
            except Exception:
                pass
        job["notify"] = None
        if self.active is job:
            self.active = None
        completed = [entry for entry in self.jobs if entry.get("result")]
        for old in completed[:-50]:
            self.jobs.remove(old)
        self._advance()

    def _authorization_reminder(self, job):
        # No timeout may terminate authentication or an APT transaction. Keep this
        # job pending and deduplicated until its actual terminal response.
        if self.schedule is None:
            return
        attempt = job["pause_requested"]

        def remind():
            if (not self.closed and self.active is job and not job.get("result")
                    and job["state"] == "awaiting_authorization" and job["pause_requested"] is attempt):
                job["label"] = ("等待授权已超时，任务仍在等待。请用 Alt+Tab 切换到系统授权窗口，"
                                "确认或取消本次操作。请勿重复提交。")
                self._publish(job)
            return False

        self.schedule(30, remind)

    def _progress(self, job, event):
        if job.get("result"):
            return
        state = event.get("state")
        if event.get("result") and state != "toolbox_handoff_pending":
            if state != "paused":
                self._finish(job, event["result"])
            return
        if state == "downloading" and job["pause_requested"].is_set():
            return
        job["state"] = state
        job["label"] = str(event.get("label") or TRANSACTION_PHASE_LABELS.get(state, "处理中"))
        if state == "awaiting_authorization":
            self._authorization_reminder(job)
        if state == "downloading":
            done, total = event.get("received"), event.get("total")
            percent = event.get("percent")
            if total and done is not None:
                percent = 100 * done / total
            if percent is not None:
                job["label"] += " · %.0f%%" % percent
            if done is not None:
                job["label"] += " · %.1f MiB" % (done / 1024**2)
            if event.get("host"):
                job["label"] += " · " + event["host"]
        self._publish(job)

    def _advance(self):
        if self.closed or self.active:
            return
        job = next((entry for entry in self.jobs if entry["state"] == "queued"), None)
        if not job:
            return
        self.active = job
        job["sound_started_at"] = time.monotonic()
        job["pause_requested"] = threading.Event()
        item = job["item"]
        self._progress(job, {"state": "resolving"})

        def progress(event):
            self.dispatch(self._progress, job, event)

        progress.pause_requested = job["pause_requested"]

        def should_confirm(packet):
            if self.closed or self.active is not job or job.get("result"):
                return False
            if packet["primary"]["name"] != item.get("package_name"):
                return False
            if "approved" in job:
                return packet["approval"] == job["approved"]
            return bool(self.review_handler and self.review_handler(job,packet))

        def transact():
            if self.review_handler and job["action"] in ("install","update"):
                progress.confirm_dependencies = should_confirm
                if item["source_id"] == "debian-apt" and self.controller.command_runner is subprocess.run:
                    policy = self.controller.core.install_review()
                    try:
                        plan = self.controller.repository_preview(item)
                        packet = policy.confirm_packet(plan)
                    except (policy.Refused, ValueError, RuntimeError, OSError) as failure:
                        return {"state":getattr(failure,"code","dependency_failed"),"ok":False,
                                "message":str(failure)[:260]}
                    if plan["dependencies"] and not should_confirm(packet):
                        return {"state":"authorization_cancelled","ok":False,
                                "message":"已取消安装，没有更改系统。"}
                    job["approved"] = packet["approval"]
            if self.closed:
                return {"state":"cancelled","ok":False,"message":"商店已关闭，尚未开始安装。"}
            extra = {}
            if job["action"] == "remove" and item.get("installation_mode") == "user-provided":
                extra["reviewed_removal"] = item.get("_removal_version")
            return self.controller.run_transaction(job["action"], item["source_id"], item["app_id"],
                                                   progress_callback=progress, **extra)

        def worker():
            try:
                result = transact()
            except Exception as exc:
                result = {"state": "failed", "message": "操作未完成：%s" % exc}
            if not isinstance(result, dict):
                result = {"state": "failed", "message": "未收到可读取的操作结果。"}
            if result.get("state") != "toolbox_handoff_pending":
                self.dispatch(self._finish, job, result)

        try:
            threading.Thread(target=worker, name="ming-store-transaction", daemon=True).start()
        except RuntimeError:
            self._finish(job, {"state": "failed", "message": "无法启动软件任务，请重试。"})


def _build_window(application, controller, initial_query="", local_deb=None):
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

    def text(value, style, **kwargs):
        label = Gtk.Label(label=value, xalign=0, **kwargs)
        label.add_css_class(style)
        return label

    def art(name, size, fallback="application-x-executable"):
        path = STORE_ART / (name + ".svg")
        image = (Gtk.Image.new_from_file(str(path)) if path.is_file()
                 else Gtk.Image.new_from_icon_name(fallback))
        image.set_pixel_size(size)
        image.set_halign(Gtk.Align.CENTER)
        image.set_valign(Gtk.Align.CENTER)
        return image

    def icon_button(name, tooltip, size=20):
        button = Gtk.Button(child=art(name, size), tooltip_text=tooltip)
        button.get_child().add_css_class("store-line-icon")
        button.add_css_class("flat")
        return button

    window = Adw.ApplicationWindow(application=application, title=APP_NAME)
    window.set_icon_name("ming-store")
    if os.environ.get("MING_LOW_RESOURCE") == "1":
        window.add_css_class("ming-low-resource")
    if os.environ.get("MING_REDUCED_MOTION") == "1":
        window.add_css_class("ming-reduced-motion")
    screen = window.get_display().get_monitors().get_item(0).get_geometry()
    type_settings = None
    try:
        schemas = Gio.SettingsSchemaSource.get_default()
        schema = schemas.lookup("org.gnome.desktop.interface",True)
        if schema and schema.has_key("text-scaling-factor"):
            type_settings = Gio.Settings.new_full(schema,None,None)
    except (AttributeError, TypeError, GLib.Error):
        pass
    initial_type = store_type_step(type_settings.get_double("text-scaling-factor") if type_settings else 1)
    window.set_default_size(min(1070 + (initial_type-100)*3, max(460,screen.width-64)),
                            min(680 + (initial_type-100)*2, max(410,screen.height-124)))
    window.add_css_class("ming-store")
    _watch_store_theme(window, Adw.StyleManager.get_default())
    split = Adw.OverlaySplitView()
    split.set_min_sidebar_width(180)
    split.set_max_sidebar_width(196)
    split.set_sidebar_width_fraction(.195)
    window.set_content(split)
    side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    side.add_css_class("store-side")
    brand = Gtk.Box(spacing=12)
    brand.add_css_class("brand")
    brand.append(art("store", 30, "system-software-install"))
    brand.append(Gtk.Label(label="应用商店"))
    side.append(Gtk.WindowHandle(child=brand))
    sidebar = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
    sidebar.add_css_class("ming-store-sidebar")
    nav = {}
    nav_icons = {"home": "compass", "categories": "layout-grid", "featured": "chart-no-axes-column",
                 "downloads": "download", "installed": "circle-check", "updates": "refresh-cw",
                 "local": "folder-open", "sources": "sources", "failures": "circle-alert"}
    for name in NAVIGATION:
        row = Gtk.ListBoxRow()
        row.add_css_class("ming-store-navigation-row")
        line = Gtk.Box(spacing=12)
        line.append(art(nav_icons[name], 18))
        line.append(Gtk.Label(label=NAVIGATION_LABELS[name], xalign=0, hexpand=True))
        if name == "downloads":
            count_label = text("", "store-kicker", visible=False)
            line.append(count_label)
        row.set_child(line)
        row.page_name = name
        sidebar.append(row)
        nav[name] = row

    def section_header(row, _previous):
        if row.page_name == "downloads" and row.get_header() is None:
            row.set_header(text("管理", "manager"))

    sidebar.set_header_func(section_header)
    side.append(Gtk.ScrolledWindow(child=sidebar, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
    settings_box = Gtk.Box(spacing=14)
    settings_box.append(art("settings", 20))
    settings_box.append(Gtk.Label(label="商店设置"))
    settings = Gtk.MenuButton(child=settings_box, always_show_arrow=False)
    settings.add_css_class("flat")
    settings.add_css_class("store-settings")
    source = Gtk.DropDown.new_from_strings(list(source_labels_for_section("catalog")))
    refresh_catalog = Gtk.Button(label="刷新目录")
    options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    options.append(text("搜索范围", "store-title"))
    options.append(source)
    options.append(refresh_catalog)
    menu = Gtk.Popover(child=options)
    settings.set_popover(menu)
    side.append(settings)
    split.set_sidebar(side)

    header = Adw.HeaderBar()
    header.add_css_class("store-header")
    try:
        spec = importlib.util.spec_from_file_location(
            "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
        csd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(csd)
        csd.attach(window, header)
    except (ImportError, OSError, AttributeError):
        pass
    fold = Gtk.Button(icon_name="open-menu-symbolic", tooltip_text="侧栏", visible=False)
    fold.connect("clicked", lambda *_: split.set_show_sidebar(True))
    header.pack_start(fold)
    previous = icon_button("chevron-left", "后退")
    following = icon_button("chevron-right", "前进")
    header.pack_start(previous)
    header.pack_start(following)
    search_frame = Gtk.Box(width_request=300, valign=Gtk.Align.CENTER, css_classes=["search-field"])
    search = Gtk.SearchEntry(placeholder_text="搜索应用和游戏", hexpand=True)
    search.set_width_chars(1)
    search_frame.append(search)
    key_hint = text("Ctrl + K", "search-key")
    search_frame.append(key_hint)
    current_type = [initial_type]
    def hint_visibility(*_):
        key_hint.set_visible(not search.get_text() and current_type[0] < 150)
    search.connect("notify::text", hint_visibility)
    search.set_text(initial_query)
    header.pack_start(search_frame)
    header.set_title_widget(Gtk.Box())
    downloads = icon_button("download", "下载管理")
    header.pack_end(downloads)
    try:
        available = {group for entry in controller.featured_apps() for group in MARKET.groups(entry)}
        featured_categories = tuple(group for group in MARKET.CATEGORIES if group in available)
    except controller.core.InvalidCatalog:
        featured_categories = ()
    featured_category = Gtk.DropDown.new_from_strings(["全部分类", *featured_categories, "Wine 兼容入口"])
    featured_category.set_visible(False)
    featured_back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="返回精选清单", visible=False)
    header.pack_end(featured_category)
    header.pack_start(featured_back)
    page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    page.add_css_class("store-page")
    results = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE)
    results.set_min_children_per_line(2)
    results.set_max_children_per_line(5)
    results.set_row_spacing(12)
    results.set_column_spacing(12)
    results.set_homogeneous(False)
    results.add_css_class("ming-store-results")
    scroller = Gtk.ScrolledWindow(child=page, hexpand=True, vexpand=True,
                                  hscrollbar_policy=Gtk.PolicyType.NEVER)
    scroller.add_css_class("store-main")
    toolbar = Adw.ToolbarView()
    toolbar.set_top_bar_style(Adw.ToolbarStyle.FLAT)
    toolbar.add_top_bar(header)
    toolbar.set_content(scroller)
    split.set_content(toolbar)
    current_page = {"name": "home"}
    current_section = {"name": "catalog"}
    page_generation = {"value": 0}
    catalog_lock = threading.Lock()
    history, future = [], []
    breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 840px"))
    breakpoint.add_setter(split, "collapsed", True)
    breakpoint.add_setter(fold, "visible", True)
    breakpoint.add_setter(search_frame, "width-request", 210)
    window.add_breakpoint(breakpoint)
    grid_breakpoint = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 680px"))
    grid_breakpoint.add_setter(results, "min-children-per-line", 1)
    grid_breakpoint.add_setter(results, "max-children-per-line", 2)
    grid_breakpoint.add_setter(split, "collapsed", True)
    grid_breakpoint.add_setter(fold, "visible", True)
    grid_breakpoint.add_setter(search_frame, "width-request", 120)
    window.add_breakpoint(grid_breakpoint)

    def prompt_space():
        surface = window.get_surface()
        monitor = window.get_display().get_monitor_at_surface(surface) if surface else None
        area = monitor.get_geometry() if monitor else screen
        return min(area.width, window.get_width() or area.width)

    def wrap_identifier(parent, text, *, heading=False):
        # Do not insert spaces or soft hyphens into a reviewed version,
        # host or package name. Prefer word breaks but allow a long token
        # to wrap in a narrow column. Leave other labels untouched.
        if not text or (not heading and not re.search(r"[A-Za-z0-9._:/+~-]{14,}", text)):
            return
        children = [parent]
        while children:
            node = children.pop()
            if isinstance(node, Gtk.Label) and node.get_text() == text:
                node.set_wrap(True)
                node.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                # Automatic hyphens are misleading in product names and
                # versions. Preserve all other accessibility/style attributes.
                if hasattr(Pango, "attr_insert_hyphens_new"):
                    attributes = node.get_attributes()
                    attributes = attributes.copy() if attributes is not None else Pango.AttrList()
                    attributes.change(Pango.attr_insert_hyphens_new(False))
                    node.set_attributes(attributes)
                # Adwaita can select either its wide or compact heading.
                if not heading:
                    return
            child = node.get_first_child()
            while child is not None:
                children.append(child)
                child = child.get_next_sibling()

    def present_prompt(dialog):
        wrap_identifier(dialog, dialog.get_heading(), heading=True)
        wrap_identifier(dialog, dialog.get_body())
        dialog.add_css_class("ming-store-prompt")
        _scale_prompt(dialog, current_type[0], prompt_space())
        dialog.present()

    def sync_type(*_):
        percent = store_type_step(type_settings.get_double("text-scaling-factor") if type_settings else 1)
        current_type[0]=percent
        for transient in Gtk.Window.list_toplevels():
            if (transient.get_transient_for() is window and
                    transient.has_css_class("ming-store-prompt")):
                _scale_prompt(transient, percent, prompt_space())
        for step in TYPE_STEPS[1:]:
            flag="ming-type-%d" % step
            (window.add_css_class if step == percent else window.remove_css_class)(flag)
        width=196+round((percent-100)*1.16)
        # Update both the sidebar and active results without rebuilding the
        # selection or losing a user's current search, focus and scroll path.
        split.set_min_sidebar_width(min(180,width))
        split.set_max_sidebar_width(width)
        split.set_min_sidebar_width(width-12)
        split.set_sidebar_width_fraction(.195 if percent<150 else .245)
        hint_visibility()
        child = page.get_first_child()
        while child is not None:
            if isinstance(child,Gtk.FlowBox) and child.has_css_class("store-app-list"):
                child.set_max_children_per_line(1 if percent>=150 else 2)
            child = child.get_next_sibling()

    sync_type()
    type_watch = (type_settings.connect("changed::text-scaling-factor",sync_type) if type_settings else None)

    def clear_results():
        while results.get_first_child() is not None:
            results.remove(results.get_first_child())
        while page.get_first_child() is not None:
            page.remove(page.get_first_child())
        scroller.get_vadjustment().set_value(0)

    def add_message(title_text, subtitle="", tone="neutral"):
        row = Adw.ActionRow()
        row.set_use_markup(False)
        row.set_title(str(title_text))
        row.set_subtitle(str(subtitle))
        wrap_identifier(row, str(title_text))
        wrap_identifier(row, str(subtitle))
        row.add_css_class("ming-store-card")
        row.add_css_class("ming-store-message")
        if tone in ("loading", "empty", "error", "warning", "success"):
            row.add_css_class("ming-store-message-" + tone)
        # Adw.ActionRow inherits Gtk.ListBoxRow. Keyboard focus and button
        # activation rely on a real list parent even in a single-message card.
        group = page.get_last_child()
        if not isinstance(group, Gtk.ListBox) or not group.has_css_class("ming-store-message-list"):
            group = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            group.add_css_class("ming-store-message-list")
            page.append(group)
        group.append(row)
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

            # Deliver at the same priority as the deadline. A finished
            # worker must not lose its result to continuous GTK redraws.
            GLib.idle_add(apply, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=worker, name="ming-store-page-loader", daemon=True).start()

    def update_progress(row, button, event):
        state = str(event.get("state") or "failed")
        button.set_label("排队中" if state == "queued" else "处理中")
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
            if previous == "refresh":
                button.store_action = None
                button.set_label("已刷新")
            else:
                button.store_action = "install" if previous == "remove" else "remove"
                button.set_label("安装" if previous == "remove" else "卸载")
        button.set_sensitive(button.store_action is not None)
        return False

    download_refresh = {"source": 0}

    def render_download_changes():
        download_refresh["source"] = 0
        if not jobs.closed and current_page["name"] == "downloads":
            show_downloads()
        return GLib.SOURCE_REMOVE

    def job_changed():
        count = sum(not job.get("result") for job in jobs.jobs)
        count_label.set_text(str(count))
        count_label.set_visible(bool(count))
        # A retry click is still executing on the old row. Coalesce state
        # changes and let the worker start before rebuilding its controls.
        if current_page["name"] == "downloads" and not download_refresh["source"] and not jobs.closed:
            # Limit progress redraws to at most 25 per second. A spinning
            # in-flight row must not starve completion on a busy GTK context.
            download_refresh["source"] = GLib.timeout_add(40, render_download_changes)

    # idle_add still defers execution beyond the current signal. Dispatch
    # queue state at regular main-loop priority, not idle priority, so a
    # stream of redraws cannot leave a finished task marked as resolving.
    def deliver_job(callback, *args):
        return GLib.idle_add(callback, *args, priority=GLib.PRIORITY_DEFAULT)

    jobs = StoreJobs(controller, deliver_job, job_changed, GLib.timeout_add_seconds,
                     completed_sound=_optional_feedback)

    def dependency_dialog(packet, answer=None):
        policy = controller.core.install_review()
        report = Adw.MessageDialog.new(window,
            "补齐依赖并继续安装？" if answer else "依赖检查", policy.summary(packet))
        region = Gtk.ScrolledWindow(vexpand=False, min_content_height=80, max_content_height=210,
                                    propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        details = Gtk.Label(label=policy.detail_lines(packet), xalign=0, wrap=True, selectable=True)
        details.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        details.set_max_width_chars(42)
        region.set_child(details)
        report.set_extra_child(region)
        report.add_response("cancel", "取消" if answer else "关闭")
        report.set_close_response("cancel")
        report.set_default_response("cancel")
        if answer:
            report.add_response("install", "补齐依赖并安装")
            report.connect("response", lambda _dialog, key: answer(key == "install"))
        present_prompt(report)
        return report

    def approve_dependencies(job, packet):
        # The waiting thread owns no GTK widgets and cannot acknowledge the
        # plan itself. Timeout, loss of the originating job and close all deny.
        done = threading.Event()
        result = []
        def decide(accepted):
            if not done.is_set():
                result.append(bool(accepted) and not jobs.closed and jobs.active is job)
                done.set()
        def present():
            if jobs.closed or jobs.active is not job or done.is_set():
                decide(False)
                return False
            try:
                jobs._progress(job, {"state":"dependencies","label":"等待确认安装依赖"})
                dialog = dependency_dialog(packet, decide)
                def expire():
                    if not done.is_set() or jobs.closed:
                        decide(False)
                        dialog.close()
                    return False
                GLib.timeout_add_seconds(150, expire)
            except Exception:
                decide(False)
            return False
        GLib.idle_add(present)
        for _ in range(320):
            if done.wait(.5):
                return bool(result and result[0] and not jobs.closed)
            if jobs.closed:
                break
        decide(False)
        return False

    jobs.review_handler = approve_dependencies

    def confirm_or_enqueue(item, action, notify=None):
        if action == "check":
            launch_helper("ming-care", "--page", "check")
            return
        local_remove = (action == "remove" and item.get("source_id") == "vendor-official"
                        and item.get("installation_mode") == "user-provided")
        if local_remove:
            installed = item.get("_installed_state") or {}
            version = installed.get("version")
            if not installed.get("installed") or not isinstance(version, str) or not version:
                add_message("未提交卸载", "请从“已安装”重新选择软件并核对版本。", "warning")
                return
            item = dict(item, _removal_version=version)
            if item.get("app_id") == "wps":
                if version != "12.1.2.30327.AK.preread.sw":
                    add_message("未提交卸载", "尚未核实这个 WPS 版本的卸载行为。请先保留个人资料。", "warning")
                    return
                detail = ("此版本原有的卸载脚本会清理其他用户的设置。商店将隔离用户目录并检查当前版本。"
                          "如无法确认保护已生效，将停止卸载。请先保存文档并完全退出 WPS。")
            else:
                detail = "请先保存工作并退出应用。卸载将调用软件包自己的维护脚本，请确认已备份重要资料。"
            dialog = Adw.MessageDialog.new(window, "卸载%s？" % item["name"], "版本 " + version + "\n\n" + detail)
            dialog.add_response("cancel", "取消")
            dialog.add_response("accept", "检查后卸载")
            dialog.set_response_appearance("accept", Adw.ResponseAppearance.DESTRUCTIVE)
        elif (item.get("source_id") == "vendor-official" and action in ("install", "update")
              and item.get("installation_mode") == "catalog"):
            host = urllib.parse.urlsplit(item["download_url"]).hostname
            dialog = Adw.MessageDialog.new(
                window, "从厂商下载并安装%s？" % item["name"],
                "%s · amd64 · %s\n%s\n\n商店通过 HTTPS 下载并核对项目记录的 SHA256，未验证厂商签名。"
                "授权后会安装软件及所需依赖。请阅读并遵守厂商许可，首次启动时由你确认相关协议。"
                % (item["version"], GLib.format_size(item["download_size"]), host),
            )
            dialog.add_response("cancel", "取消")
            dialog.add_response("accept", "继续授权")
        else:
            jobs.enqueue(item, action, notify)
            return
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def response(_dialog, response_id):
            if response_id != "accept" or jobs.closed or jobs.pending(item):
                return

            def blocked():
                if jobs.closed or jobs.pending(item):
                    return
                message = "返回商店窗口超时，未请求系统授权。请回到商店后重试。"
                if notify:
                    notify({"state": "timeout", "result": {
                        "ok": False, "state": "timeout", "action": action, "message": message}})
                else:
                    add_message("尚未开始操作", message, "warning")

            after_vendor_review(_dialog, window, GLib.timeout_add,
                                lambda: jobs.enqueue(item, action, notify), blocked)

        dialog.connect("response", response)
        present_prompt(dialog)

    def run_item_action(_clicked, row, button, item):
        action = str(getattr(button, "store_action", "install") or "")
        if action == "check":
            launch_helper("ming-care", "--page", "check")
            return
        if action not in ("install", "update", "remove", "refresh"):
            return
        if jobs.pending(item):
            navigate("downloads")
            return

        def notify(job):
            if job.get("result"):
                if job["state"] == "cancelled":
                    button.set_sensitive(True)
                    button.set_label({"install": "安装", "update": "更新",
                                      "refresh": "重试刷新", "remove": "卸载"}[action])
                    if hasattr(row, "_status_label"):
                        row._status_label.set_visible(False)
                    elif hasattr(row, "set_subtitle"):
                        row.set_subtitle(job["label"])
                else:
                    confirmed = completed_installation(item, job["result"])
                    if confirmed is not None:
                        item["_installed_state"] = confirmed
                        # Do not steal navigation from a user who has already left
                        # the detail page, or open the application automatically.
                        if (getattr(row, "_detail_item", None) is item and row.get_root() is window):
                            build_detail(item, completion=job["result"]["action"],
                                         refresh_warning=job["result"]["state"] == "refresh_warning")
                            return
                    set_row_result(row, button, job["result"])
            else:
                button.set_sensitive(False)
                update_progress(row, button, job)

        confirm_or_enqueue(item, action, notify)

    def show_downloads():
        page_generation["value"] += 1
        clear_results()
        heading("下载管理")
        if not jobs.jobs:
            add_message("暂无下载任务", "在应用页面选择安装或更新后，可在这里查看进度。", "empty")
        latest = {job["key"]: job for job in jobs.jobs}
        for job in reversed(jobs.jobs):
            item = job["item"]
            action = {"install": "安装", "update": "更新", "remove": "卸载", "refresh": "刷新"}[job["action"]]
            row = add_message("%s · %s" % (item.get("name") or job["key"], action), job["label"])
            row.add_css_class("store-detail-row")
            if job["state"] in ("paused", "queued", "downloading"):
                paused = job["state"] == "paused"
                toggle = Gtk.Button(label="继续" if paused else "暂停", valign=Gtk.Align.CENTER)
                toggle.connect("clicked", lambda _button, selected=job, fn=jobs.resume if paused else jobs.pause:
                               fn(selected))
                row.add_suffix(toggle)
            if job["state"] in ("queued", "paused"):
                cancel = Gtk.Button(label="取消排队", valign=Gtk.Align.CENTER)
                cancel.connect("clicked", lambda _button, selected=job: jobs.cancel(selected))
                row.add_suffix(cancel)
            elif not job.get("result"):
                row.add_prefix(Gtk.Spinner(spinning=True))
            elif job["state"] != "cancelled":
                presentation = operation_presentation(job["result"])
                retry = presentation["retry_action"]
                if retry and latest[job["key"]] is job:
                    button = Gtk.Button(label=presentation["retry_label"], valign=Gtk.Align.CENTER)
                    button.connect("clicked", lambda _button, selected=item, act=retry: confirm_or_enqueue(selected, act))
                    row.add_suffix(button)
        past = Gtk.Button(label="安装与更新历史", halign=Gtk.Align.START)
        past.connect("clicked", lambda *_: navigate("history", render=show_logs))
        page.append(past)
        history_link = Gtk.Button(label="查看历史失败记录与诊断", halign=Gtk.Align.START)
        history_link.add_css_class("flat")
        history_link.connect("clicked", lambda *_: navigate("failures"))
        page.append(history_link)

    def desktop_entry(item):
        if item.get("installation_mode")=="website":
            return None
        ids = item.get("desktop_ids") or []
        if not ids and item.get("package_name"):
            ids = [item["package_name"] + ".desktop"]
        for desktop_id in ids:
            if not SAFE_ICON_NAME.fullmatch(str(desktop_id)) or not desktop_id.endswith(".desktop"):
                continue
            for base in ("/usr/local/share/applications", "/usr/share/applications"):
                path = pathlib.Path(base) / desktop_id
                if not path.is_file():
                    continue
                info = Gio.DesktopAppInfo.new_from_filename(str(path))
                if info and info.should_show():
                    return info
                # Only a specifically curated file viewer may expose its
                # root-owned NoDisplay MIME association in the Store.
                if (info and item.get("launch_mode") == "open-file"
                        and base == "/usr/share/applications" and info.get_boolean("NoDisplay")
                        and not info.get_is_hidden() and info.get_string("Type") == "Application"
                        and set(item.get("file_mime_types") or ()).issubset(info.get_supported_types() or ())
                        and (info.supports_files() or info.supports_uris())):
                    return info
        return None

    def open_label(item):
        return "打开文件" if item.get("launch_mode") == "open-file" else "打开"

    def open_app(_button, app, item=None):
        if item and item.get("launch_mode") == "open-file":
            dialog = Gtk.FileDialog(title="选择要打开的本地文件")
            allowed = Gtk.FileFilter()
            allowed.set_name("支持的文件")
            for mime in item["file_mime_types"]:
                allowed.add_mime_type(mime)
            for pattern in item.get("file_patterns", []):
                allowed.add_pattern(pattern)
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(allowed)
            dialog.set_filters(filters)

            def finished(_dialog, result):
                try:
                    selected = dialog.open_finish(result)
                except GLib.Error:
                    return
                if not selected.get_path():
                    add_message("无法打开文件", "请选择本机的文件。", "error")
                    return
                try:
                    launch_from_store(app, Gio, [selected])
                except (GLib.Error, OSError, ValueError) as exc:
                    add_message("无法打开软件", str(exc), "error")

            dialog.open(window, None, finished)
            return
        try:
            launch_from_store(app, Gio, [])
        except (GLib.Error, OSError, ValueError) as exc:
            add_message("无法打开软件", str(exc), "error")

    def local_desktop_apps(query):
        for key, ids in DESKTOP_APPS.items():
            app = desktop_entry({"desktop_ids": ids})
            if not app:
                continue
            item = {"app_id": key, "source_id": "desktop", "desktop_ids": ids,
                    "name": app.get_display_name(), "summary": app.get_description() or "",
                    "_installed_state": {"installed": True}, "protected": True}
            if MARKET.matches(item, query):
                yield item

    def with_desktop(items, query):
        keys = {item["app_id"] for item in items}
        return [app for app in local_desktop_apps(query)
                if app["app_id"] not in keys and not (app["app_id"] == "papyrus"
                                                       and "ming-papyrus-workbench" in keys)] + items

    def open_website(url):
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except GLib.Error:
            add_message("暂时无法打开浏览器", "请检查默认浏览器后重试。", "warning")

    wps_pending = {"cancel": None}

    def wps_entry(selected=None):
        """Receive a user-requested website file. The UI never handles a download grant."""
        if jobs.closed or wps_pending["cancel"] is not None or controller.live_mode():
            return
        notice = _wps_existing_notice()
        if notice:
            add_message("已暂停获取 WPS", notice, "warning")
            return
        helper = _wps_helper()
        stop = threading.Event()
        wps_pending["cancel"] = stop
        info = Adw.MessageDialog.new(window, "获取 WPS Office（金山办公）",
            ("请在临时浏览器窗口中点击金山官网的 64 位 DEB 下载按钮，保持默认保存位置。"
             "核验后会返回商店，安装前仍需你确认。完成或取消后只关闭这次临时窗口。")
            if selected is None else "即将核对所选文件是否与本次金山官网的安装包一致。")
        progress = Gtk.ProgressBar(show_text=True)
        progress.set_text("等待官网下载" if selected is None else "准备核验")
        info.set_extra_child(progress)
        info.add_response("cancel","取消")
        info.set_close_response("cancel")
        info.set_default_response("cancel")
        info.connect("response", lambda *_:stop.set())
        present_prompt(info)
        application.hold()

        def completed(result, message):
            accepted = not jobs.closed and not stop.is_set()
            try:
                if wps_pending["cancel"] is stop:
                    wps_pending["cancel"] = None
                info.close()
                if result is not None:
                    if not accepted:
                        result.cleanup()
                    else:
                        try:
                            result.check()
                            _present_local_deb(window,controller,result.path,wps_transfer=result)
                        except Exception:
                            result.cleanup()
                            raise
                elif accepted:
                    warning = Adw.MessageDialog.new(window,"WPS 下载或核验未完成",message)
                    warning.add_response("stop","关闭")
                    warning.add_response("retry","重新获取")
                    warning.set_default_response("stop")
                    warning.set_close_response("stop")
                    warning.connect("response", lambda _, response: wps_entry() if response=="retry" else None)
                    present_prompt(warning)
            except Exception:
                if not jobs.closed:
                    add_message("无法交接 WPS 安装包", "文件已变化或无法读取，请重新获取。", "warning")
            finally:
                application.release()
            return False

        def show_progress(received, total):
            if not stop.is_set() and wps_pending["cancel"] is stop:
                progress.set_fraction(max(0.,min(received/total,1.)))
                progress.set_text(("文件已核验" if received==total else
                    "%s / %s" % (GLib.format_size(received),GLib.format_size(total))))
            return False

        def worker():
            last = [0.]
            def report(received,total):
                now = time.monotonic()
                if received==total or now-last[0]>=.25:
                    last[0]=now
                    GLib.idle_add(show_progress,received,total)
            try:
                result = (helper.verify_local(selected,cancel=stop,progress=report)
                          if selected is not None else helper.download(cancel=stop,progress=report))
                GLib.idle_add(completed,result,"")
            except helper.HandoffError as error:
                GLib.idle_add(completed,None,str(error))
            except Exception:
                GLib.idle_add(completed,None,"未能完成官网文件核验。请检查网络和可用空间。")
        try:
            threading.Thread(target=worker,name="wps-official-review",daemon=False).start()
        except RuntimeError:
            completed(None,"无法启动核验任务，请重试。")

    def ask_wps():
        dialog = Adw.MessageDialog.new(window, "从金山官网获取 WPS？",
            "将打开独立的临时浏览器窗口，约下载 575 MB。只检查此次下载的 DEB，不读取其他下载。"
            "若已下载相同版本，也可直接选择本地文件。\n\n"
            "当前核验的 30327 版有网页子进程隔离风险，建议等待新版。仅支持全新安装，新建的配置目录限制其他账户访问。")
        dialog.add_response("cancel","取消")
        dialog.add_response("local","已有 DEB")
        dialog.add_response("site","前往官网下载")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        def choose(_window, answer):
            if jobs.closed:
                return
            if answer=="site":
                wps_entry()
            elif answer=="local":
                picker=Gtk.FileDialog(title="选择 WPS 官方 64 位 DEB")
                def finish(obj, result):
                    try:
                        local=obj.open_finish(result)
                        if local and local.get_path():
                            wps_entry(local.get_path())
                    except GLib.Error:
                        pass
                picker.open(window,None,finish)
        dialog.connect("response",choose)
        present_prompt(dialog)

    def action_button(row, item, forced_action=None):
        installed = item.get("_installed_state") or {"installed": False}
        action = forced_action or ("remove" if installed.get("installed") else "install")
        labels = {"install": "安装", "update": "更新", "remove": "卸载", "refresh": "重试刷新"}
        button = Gtk.Button(label=labels[action], valign=Gtk.Align.CENTER)
        button.store_action = action
        homepage = official_link(item)
        branded_wps = _wps_handoff_available(item)
        if not forced_action and homepage and item.get("source_id") == "vendor-official" and not (
                branded_wps and not installed.get("installed") and not controller.live_mode()):
            website_button = Gtk.Button(label=website_label(item), valign=Gtk.Align.CENTER)
            website_button.set_tooltip_text("在浏览器打开官方页面，软件不会自动安装")
            website_button.connect(
                "clicked",
                lambda *_args: open_website(homepage),
            )
            action_box = getattr(row, "_action_box", None)
            if action_box is not None:
                action_box.append(website_button)
            else:
                row.add_suffix(website_button)
            if item.get("installation_mode")=="website":
                return website_button
        if item.get("installation_mode")=="website":
            button.set_label("官网地址未核实")
            button.set_sensitive(False)
        elif jobs.pending(item):
            button.set_label("查看进度")
            button.connect("clicked", lambda *_: navigate("downloads"))
        elif installed.get("state") == "status_unavailable":
            button.set_label("状态未知")
            button.set_sensitive(False)
        elif controller.live_mode():
            button.set_sensitive(False)
            button.set_tooltip_text("Live 模式只能浏览，请先安装系统并完成账户设置。")
        elif forced_action == "refresh":
            button.connect("clicked", run_item_action, row, button, item)
        elif _maintenance_notice(item, installed):
            button.store_action = "check"
            button.set_label("检查软件包")
            button.connect("clicked", lambda *_: launch_helper("ming-care", "--page", "check"))
        elif action == "remove" and item.get("protected"):
            button.set_sensitive(False)
            button.set_label("系统组件")
            button.set_tooltip_text("此软件由系统管理，不能卸载。")
        elif (not item.get("enabled", True) and action != "remove"
              and item.get("installation_mode") != "user-provided"):
            button.set_sensitive(False)
            button.set_label("暂不可安装")
            button.set_tooltip_text(str(item.get("disabled_reason") or "来源身份尚未固定。"))
        elif branded_wps and not installed.get("installed"):
            button.set_label("获取 WPS")
            button.set_tooltip_text("官网获取或核验已下载的 64 位安装包")
            button.connect("clicked", lambda *_:ask_wps())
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
                command = ("/usr/local/bin/ming-compat", path)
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

    def build_detail(item, completion=None, refresh_warning=False):
        if item.get("source_id") == "publisher-appimage":
            remember_detail(lambda: build_detail(item))
            page_generation["value"] += 1
            clear_results()
            heading(MARKET.title(item))
            if controller.live_mode():
                add_message("请在安装系统后使用", "试用环境不会安装或更改个人应用。")
                return
            try:
                if item.get("app_id") not in PORTABLE_APPS:
                    raise ValueError("未知个人应用")
                page.append(_portable_module(ui=True).widget(item["app_id"]))
            except (ImportError,OSError,ValueError,RuntimeError):
                add_message("个人应用组件不可用", "请检查兼容中心和当前系统版本。", "warning")
            return
        if item.get("source_id") == "publisher-flatpak":
            remember_detail(lambda: build_detail(item))
            page_generation["value"] += 1
            clear_results()
            heading(item["name"])
            add_message("个人应用 · Flathub", "仅为当前用户安装。软件源、运行时和应用将分开确认。")
            if controller.live_mode():
                add_message("请在安装系统后使用", "试用环境不会添加个人软件源。")
                return
            try:
                pane = _publisher_panel(item["app_id"])
                pane.set_propagate_natural_height(True)
                pane.set_max_content_height(490)
                page.append(pane)
            except (ImportError, OSError, ValueError, RuntimeError):
                add_message("个人应用组件不可用", "请检查兼容中心和 Flatpak 组件。", "warning")
            return
        if not completion:
            remember_detail(lambda: build_detail(item))
        page_generation["value"] += 1
        clear_results()
        title = MARKET.title(item) or item.get("name") or item.get("app_id")
        heading(title)
        state = item.get("_installed_state") or {}
        status = {"install": "已安装", "update": "已更新", "remove": "已卸载"}.get(completion)
        if status and state.get("installed"):
            status += " · " + str(state["version"])
        row = add_message(status or "软件介绍", summary(item))
        row.add_css_class("store-detail-row")
        row._detail_item = item
        row.add_prefix(app_icon(item))
        if state.get("installed"):
            app = desktop_entry(item)
            if app:
                launch = Gtk.Button(label=open_label(item), valign=Gtk.Align.CENTER)
                launch.add_css_class("store-pill")
                launch.connect("clicked", open_app, app, item)
                row.add_suffix(launch)
        primary_action = None
        if item.get("source_id") != "desktop":
            primary_action = action_button(row, item)
        notice = _maintenance_notice(item, state)
        if notice:
            headline = ("请先检查软件包" if state.get("state") == "configuration_pending"
                        else "暂时无法确认原有目录" if notice == WPS_UNREADABLE else "已保留原有目录")
            add_message(headline, notice, "warning").add_css_class("store-detail-row")
        if refresh_warning:
            refresh_row = add_message("桌面入口尚未刷新", "软件包操作已完成，无需重复安装或卸载。", "warning")
            action_button(refresh_row, item, forced_action="refresh")
        if item.get("origin") == "ming-local" and state.get("installed"):
            managed = add_message("独立更新", "此应用的更新和版本检查由统一更新中心管理。")
            row_button(managed, "打开更新中心", lambda: launch_helper("ming-updates"))
        if item["source_id"] == "debian-apt" and item.get("enabled") and not state.get("installed") and not notice:
            preview = add_message("安装前检查", "正在检查所需空间和其他软件包…")
            generation = page_generation["value"]

            checking = primary_action.get_sensitive() and primary_action.get_label() == "安装"
            if checking:
                primary_action.set_sensitive(False)
                primary_action.set_label("检查中")

            def apply_plan(available, message, packet=None):
                if page_generation["value"] == generation:
                    preview.set_subtitle(message)
                    if available and packet and packet["dependencies"]:
                        row_button(preview, "查看依赖明细", lambda: dependency_dialog(packet))
                    if checking and not jobs.pending(item):
                        primary_action.set_label("安装" if available else "暂不可安装")
                        primary_action.set_sensitive(available)
                        if not available:
                            row_button(preview, "重新检查", lambda: build_detail(item))
                            row_button(preview, "检查软件源", lambda: navigate("sources"))
                return False

            def plan():
                packet = None
                try:
                    policy = controller.core.install_review()
                    receipt = controller.repository_preview(item)
                    packet = policy.confirm_packet(receipt)
                    available, message = True, policy.summary(packet)
                except (KeyError, RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
                    available = False
                    message = str(error)[:260] if isinstance(error, ValueError) else "暂时无法预估。请检查软件源后重试。"
                GLib.idle_add(apply_plan, available, message, packet)

            threading.Thread(target=plan, name="ming-store-apt-plan", daemon=True).start()
        for variant in [item] + item.get("_alternatives", []):
            source_name = variant.get("repository") or SOURCES.get(variant["source_id"], variant["source_id"])
            parts = [variant.get("package_name"), channel_caption(variant),
                     "、".join(variant.get("architectures", []))]
            version = variant.get("resolved_version") or variant.get("version")
            if variant.get("disabled_reason"):
                parts.append(variant["disabled_reason"])
            elif variant.get("installation_mode") == "user-provided":
                parts.append("自备安装包" if variant["source_id"] == "wine-official" else
                             "官网获取或选择已有文件" if _wps_handoff_available(variant) else "需自行获取安装包")
            elif version and version != "candidate":
                parts.append("可用版本 " + version)
            variant_state = variant.get("_installed_state") or {}
            if variant_state.get("installed"):
                parts.append("已安装 " + str(variant_state.get("version") or ""))
            source_row = add_message(source_name, " · ".join(filter(None, parts)))
            source_row.add_css_class("store-detail-row")
            if variant is not item:
                action_button(source_row, variant)
            if variant.get("installation_mode") == "website":
                continue
            if variant.get("disabled_reason") and not variant.get("compatibility_state"):
                row_button(source_row, "检查软件源", lambda: navigate("sources"))
            if variant["source_id"] in {"wine-official", "vendor-official"} or variant.get("compatibility_state"):
                row_button(source_row, "兼容助手", lambda selected=variant:
                           launch_helper("ming-compat", "--search", selected["name"]))
        for title_text, key in (("许可说明", "license"), ("安装说明", "installation_note"),
                                ("软件依赖", "dependencies"), ("下载大小", "download_size"),
                                ("安装后空间", "installed_size")):
            value = item.get(key)
            if key == "installation_note" and value == item.get("disabled_reason"):
                continue
            if value:
                if isinstance(value, list):
                    value = "、".join(value)
                elif isinstance(value, int):
                    value = GLib.format_size(value)
                add_message(title_text, value).add_css_class("store-detail-row")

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
        title = Gtk.Label(label=MARKET.title(item), tooltip_text=MARKET.title(item))
        title.set_halign(Gtk.Align.CENTER)
        title.set_ellipsize(3)
        title.set_max_width_chars(24)
        title.add_css_class("ming-store-card-title")
        card.append(title)
        summary = MARKET.summary(item)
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
            if (item.get("_installed_state") or {}).get("installed"):
                app = desktop_entry(item)
                if app:
                    launch = Gtk.Button(label=open_label(item))
                    launch.connect("clicked", open_app, app, item)
                    action_box.append(launch)
            if item.get("source_id") != "desktop":
                action_button(card, item, forced_action=forced_action)
        child = Gtk.FlowBoxChild()
        child.set_halign(Gtk.Align.START)
        child.set_hexpand(False)
        child.set_vexpand(False)
        child.set_size_request(240, 218)
        child.set_child(card)
        if results.get_parent() is None:
            page.append(results)
        results.append(child)
        return card

    def summary(item):
        default = STORE_COPY.get(item.get("app_id"), ("", ""))[1]
        return default if default and not item.get("summary") and not item.get("description") else MARKET.summary(item)

    def app_icon(item):
        native = MING_APP_ICONS.get(item.get("app_id"))
        if native:
            name, fallback = native
            if Gtk.IconTheme.get_for_display(window.get_display()).has_icon(name):
                return Gtk.Image(icon_name=name, pixel_size=48, valign=Gtk.Align.CENTER)
            return art(fallback, 48)
        installed = item.get("_installed_state", {}).get("installed")
        entry = desktop_entry(item) if installed else None
        if entry and entry.get_icon():
            return Gtk.Image(gicon=entry.get_icon(), pixel_size=48, valign=Gtk.Align.CENTER)
        name = app_icon_name(item)
        theme = Gtk.IconTheme.get_for_display(window.get_display())
        if name != "application-x-executable" and theme.has_icon(name):
            return Gtk.Image(icon_name=name, pixel_size=48, valign=Gtk.Align.CENTER)
        return art(fallback_art(item), 48)

    def heading(title_text, more=None, lightweight=False):
        line = Gtk.Box(spacing=12)
        line.add_css_class("store-heading-row")
        line.append(text(title_text, "store-heading", hexpand=not lightweight, wrap=True))
        if lightweight:
            hint = text("为低内存电脑推荐", "store-hint", hexpand=True, ellipsize=Pango.EllipsizeMode.END)
            hint.set_tooltip_text("优先展示轻量工具。安装前可在详情中检查依赖和磁盘空间。")
            line.append(hint)
        if more:
            more_label = Gtk.Box(spacing=6)
            more_label.append(Gtk.Label(label="查看全部"))
            more_label.append(art("chevron-right", 14))
            button = Gtk.Button(child=more_label)
            button.add_css_class("flat")
            button.add_css_class("store-more")
            button.connect("clicked", lambda _button: more())
            line.append(button)
        page.append(line)

    def shortcuts(items):
        grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                           min_children_per_line=1, max_children_per_line=1 if current_type[0]>=150 else 2, column_spacing=26)
        grid.add_css_class("store-app-list")
        for item in items:
            row = Gtk.Box(spacing=8, width_request=300)
            row.add_css_class("store-app")
            body = Gtk.Box(spacing=12)
            body.append(app_icon(item))
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                            valign=Gtk.Align.CENTER, hexpand=True)
            label = MARKET.title(item)
            description = summary(item)
            for value, role in ((label,"store-title"),(description,"store-summary")):
                caption = text(value,role,max_width_chars=34,hexpand=True,wrap=True,lines=2,
                               ellipsize=Pango.EllipsizeMode.END)
                caption.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
                caption.set_tooltip_text(value)
                words.append(caption)
            body.append(words)
            tooltip = " · ".join((item["name"], description, MARKET.groups(item)[0],
                                  SOURCES.get(item["source_id"], item["source_id"])))
            detail = Gtk.Button(child=body, hexpand=True, tooltip_text=tooltip)
            detail.add_css_class("flat")
            detail.add_css_class("store-shortcut")
            detail.connect("clicked", lambda _button, selected=item: build_detail(selected))
            row.append(detail)
            button = Gtk.Button(valign=Gtk.Align.CENTER)
            button.add_css_class("store-pill")
            state = item["_installed_state"]
            app = desktop_entry(item) if state.get("installed") else None
            if item.get("source_id") in ("publisher-flatpak","publisher-appimage"):
                button.set_label("查看")
                button.connect("clicked", lambda _, selected=item: build_detail(selected))
            elif jobs.pending(item):
                button.set_label("进度")
                button.connect("clicked", lambda *_: navigate("downloads"))
            elif app:
                button.set_label(open_label(item))
                button.connect("clicked", open_app, app, item)
            else:
                if _maintenance_notice(item, state):
                    caption = "需检查" if state.get("state")=="configuration_pending" else "详情"
                elif state.get("installed"):
                    caption = "已安装"
                elif item.get("installation_mode") == "website":
                    caption = "网页版" if item.get("link_role")=="web" else (
                        "待验证" if item.get("availability")=="hold" else "官网")
                elif item.get("installation_mode") == "user-provided":
                    caption = ("兼容" if item["source_id"] == "wine-official" else
                               "获取" if _wps_handoff_available(item) and not controller.live_mode() else "详情")
                elif not item.get("enabled") or state.get("state") == "status_unavailable" or controller.live_mode():
                    caption = "详情"
                else:
                    caption = "安装"
                if caption in ("官网", "网页版", "待验证", "兼容"):
                    button.add_css_class("store-reference")
                button.set_label(caption)
                button.connect("clicked", lambda _button, selected=item: build_detail(selected))
            row.append(button)
            grid.append(row)
        page.append(grid)

    def paged_shortcuts(items):
        # Bound GTK widget creation even for very large AppStream categories.
        offset = 0
        more = Gtk.Button(label="显示更多", halign=Gtk.Align.CENTER)

        def next_page(*_args):
            nonlocal offset
            if more.get_parent():
                page.remove(more)
            shortcuts(items[offset:offset + 32])
            offset += 32
            if offset < len(items):
                page.append(more)

        more.connect("clicked", next_page)
        next_page()

    def collection(title_text, items):
        remember_detail(lambda: collection(title_text, items))
        page_generation["value"] += 1
        clear_results()
        heading(title_text)
        paged_shortcuts(items)

    def show_office(*_args):
        remember_detail(show_office)

        def read():
            with catalog_lock:
                return _store_inventory(controller, curated=True)

        def render(payload):
            office = [item for item in with_desktop(payload["items"], "") if _office_item(item)]
            heading("办公专题")
            if office:
                paged_shortcuts(office)
            else:
                add_message("暂无办公软件", "请检查软件源。", tone="empty")
            for status in payload["statuses"]:
                add_message("部分来源暂不可用", status["message"], "warning")

        load_page_async(read, render, "暂无办公软件", "请检查软件源。")

    def discovery(items, has_office):
        lookup = {item["app_id"]: item for item in items}
        if has_office or any(_office_item(item) for item in items):
            hero = Gtk.Box()
            hero.set_overflow(Gtk.Overflow.HIDDEN)
            hero.add_css_class("store-hero")
            copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7,
                           valign=Gtk.Align.CENTER, hexpand=True)
            copy.add_css_class("store-hero-copy")
            copy.append(text("编辑精选", "store-kicker"))
            copy.append(text("轻松办公，从这里开始", "store-hero-title", wrap=True))
            copy.append(text("文档、表格、演示，一站配齐。", "store-subtitle", wrap=True))
            link = Gtk.Box(spacing=8)
            link.append(Gtk.Label(label="查看专题"))
            link.append(art("arrow-right", 17))
            button = Gtk.Button(child=link, halign=Gtk.Align.START)
            button.add_css_class("store-hero-link")
            button.connect("clicked", show_office)
            copy.append(button)
            hero.append(copy)
            if (STORE_ART / "office.svg").is_file():
                banner = Gtk.Picture.new_for_filename(str(STORE_ART / "office.svg"))
                banner.set_can_shrink(True)
                banner.set_content_fit(Gtk.ContentFit.CONTAIN)
                banner.set_halign(Gtk.Align.FILL)
                hero.append(banner)
            page.append(hero)
        used = set()
        low = _low_memory()
        for caption, keys in (sorted(DISCOVERY, key=lambda pair: pair[0] != "轻量好用") if low else DISCOVERY):
            selected = [lookup[key] for key in keys if key in lookup]
            if caption == "轻量好用" and low:
                selected = [app for app in selected if app.get("enabled") or app["_installed_state"].get("installed")]
            visible = [item for item in selected if item["app_id"] not in used][:4]
            if not visible:
                continue
            used.update(item["app_id"] for item in visible)
            heading(caption, lambda name=caption, entries=selected: collection(name, entries),
                    lightweight=low and caption == "轻量好用")
            shortcuts(visible)
        heading("浏览软件目录")
        all_apps = Gtk.Button(label="查看所有应用与游戏", halign=Gtk.Align.START)
        all_apps.connect("clicked", lambda *_: navigate("catalog"))
        page.append(all_apps)

    def show_home():
        query = search.get_text().strip()
        section = current_section["name"]
        source_id = source_id_for_selection(section, source.get_selected())
        curated = not query and source_id == "all" and current_page["name"] == "home"
        page_generation["value"] += 1
        generation = page_generation["value"]
        finished = {"value": False}
        clear_results()
        add_message(*home_empty_presentation([], [], refreshing=True), tone="loading")

        def on_home_timeout():
            if generation == page_generation["value"] and not finished["value"]:
                add_message("来源响应较慢", "软件目录仍在加载，完成后会自动显示。", tone="warning")
            return False

        timeout_id = GLib.timeout_add_seconds(STORE_HOME_TIMEOUT_SECONDS, on_home_timeout)

        def render_home_page(payload):
            clear_results()
            items = payload["items"]
            if source_id == "all":
                items = with_desktop(items, query)
                if query:
                    items += _publisher_search(query) + _portable_search(query)
                    items.sort(key=lambda item: MARKET.rank(item, query))
            elif source_id == "spark-public":
                row = add_message("星火公开目录", "缓存仅供浏览，联网核验后才能安装匹配签名的软件。")
                row_button(row, "联网核验", check_spark)
            if curated and (items or payload.get("has_office")):
                discovery(items, payload.get("has_office", False))
            elif not items:
                row = add_message(*home_empty_presentation([], payload["statuses"]), tone="empty")
                row_button(row, "检查软件源", lambda: navigate("sources"))
                if query:
                    row_button(row, "查找兼容方案", lambda: launch_helper("ming-compat", "--search", query))
            else:
                heading("搜索结果 · %d" % len(items) if query else "所有应用 · %d" % len(items))
                paged_shortcuts(items)
            for status in payload["statuses"]:
                add_message("部分来源暂不可用", status["message"], "warning")

        def worker():
            try:
                with catalog_lock:
                    if generation != page_generation["value"]:
                        return
                    refreshed = _store_inventory(controller, query, source_id, curated, home_preview=curated)
            except Exception as exc:
                refreshed = {"items": [], "statuses": [{"ok": False, "message": str(exc)}]}

            def apply_refresh():
                if generation != page_generation["value"]:
                    return False
                if GLib.MainContext.default().find_source_by_id(timeout_id):
                    GLib.source_remove(timeout_id)
                render_home_page(refreshed)
                finished["value"] = True
                return False

            GLib.idle_add(apply_refresh, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=worker, name="ming-store-home-loader", daemon=True).start()

    def show_featured_detail(entry):
        featured_back.set_visible(True)
        if not entry["sources"]:
            page_generation["value"] += 1
            clear_results()
            row = add_message(entry["name"], "尚未接入可用的商店来源。", tone="empty")
            row_button(row, "查找兼容方案", lambda: launch_helper("ming-compat", "--search", entry["name"]))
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
                details = [source_name, channel_caption(item)]
                notice = _maintenance_notice(item, state)
                if notice:
                    details.append(notice)
                if version:
                    details.append(("已安装 " if state.get("installed") else "可用版本 ") + version)
                if variant["source_id"] == "wine-official":
                    details.append("Windows 兼容入口，非兼容性认证")
                if item.get("installation_note"):
                    details.append(item["installation_note"])
                row = add_message(MARKET.title(item), " · ".join(details))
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
                {"name": MARKET.title(entry), "summary": MARKET.summary(entry),
                 "featured_label": " · ".join((MARKET.groups(entry)[0], status))},
                open_detail=lambda selected_entry=entry: show_featured_detail(selected_entry),
            )

    def full_index():
        with catalog_lock:
            return _store_inventory(controller)

    def show_categories():
        def render(payload):
            grouped = {name: [] for name in MARKET.CATEGORIES}
            personal = _publisher_search("")
            for item in with_desktop(payload["items"], "") + personal + _portable_search(""):
                for group in MARKET.groups(item):
                    grouped[group].append(item)
            heading("分类")
            if personal:
                row = add_message("个人应用 · Flathub", "使用独立的沙盒和共享运行时。安装前可查看权限。")
                row_button(row, "浏览", lambda: collection("个人应用 · Flathub", personal))
            if not any(grouped.values()):
                add_message("暂无分类", "软件目录当前为空。")
            for name, items in grouped.items():
                if not items:
                    continue
                examples = "、".join(MARKET.title(item) for item in items[:3])
                row = add_message(name, "%d 个条目 · %s" % (len(items), examples))
                button = Gtk.Button(label="查看", valign=Gtk.Align.CENTER)
                button.connect("clicked", lambda _, title=name, entries=items: collection(title, entries))
                row.add_suffix(button)
            for status in payload["statuses"]:
                add_message("部分来源暂不可用", status["message"], "warning")

        load_page_async(full_index, render, "暂无分类", "软件目录当前为空。")

    def show_installed():
        def scan_debs():
            tags = os.environ.get("LANGUAGE", "").split(":")
            tags.extend(os.environ.get(name, "") for name in ("LC_ALL", "LC_MESSAGES", "LANG"))
            languages = []
            for tag in tags:
                tag = tag.split(".")[0]
                for choice in (tag, tag.split("_")[0]):
                    if choice and choice not in languages:
                        languages.append(choice)
            packages = _management_packages()
            debs, ready = _management_debs(packages, languages=tuple(languages[:12]))
            return packages, debs, ready

        def load():
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as inventory:
                debs_job = inventory.submit(scan_debs)
                compat_job = inventory.submit(_management_compatible)
                payload = full_index()
                history = getattr(controller, "read_log", None)
                payload["previous"] = previous_applications(payload["items"], history(limit=500) if history else [])
                portable, partial_portable = _portable_installed()
                packages, debs, has_debs = debs_job.result()
                compat = compat_job.result()
            visible = list(payload["items"])
            visible.extend(alt for item in payload["items"] for alt in item.get("_alternatives", ())
                           if alt.get("source_id") == "wine-official")
            payload["managed"] = _management_rows(visible, debs, compat, packages, portable)
            payload["debs_ready"] = has_debs
            payload["partial"] = compat.get("unavailable", []) + (["商店便携版"] if partial_portable else [])
            return payload

        def inspect_managed(item):
            remember_detail(lambda: inspect_managed(item))
            page_generation["value"] += 1
            clear_results()
            heading(item["name"])
            if item.get("protected"):
                add_message("系统组件", "为保护桌面和系统更新，应用商店不从此处卸载。")
            elif item["kind"] == "flatpak":
                add_message("系统范围的 Flatpak", "这份安装供整台电脑使用。商店不会以当前账户修改它。"
                            "需要更新或移除时，请使用原来的系统级安装工具。")
            else:
                add_message("已识别的软件包", "包名：" + item["id"] +
                            "。未能从受信任的商店目录核实来源，不直接更新或卸载。请从原安装渠道管理。")
            row_button(add_message("应用管理"), "返回", lambda: navigate("installed"))

        def manage_app(item):
            route = item["route"]
            if route == "catalog":
                build_detail(item["item"])
            elif route == "flatpak":
                launch_helper("ming-open-package", "--manage-flatpak", item["id"])
            elif route == "appimage":
                launch_helper("ming-open-package", "--manage-appimage", item["id"])
            elif route == "wine":
                launch_helper("ming-compat", "--manage", item["id"])
            else:
                inspect_managed(item)

        def render(payload):
            heading("应用管理")
            option = add_message("安装后自动添加到桌面", "仅商店和本地 DEB 新安装的可验证图形应用；关闭后保留已有快捷方式。")
            try:
                inbox = _install_shortcuts().Inbox()
                toggle = Gtk.Switch(active=inbox.enabled(), valign=Gtk.Align.CENTER)
                toggle.set_sensitive(not controller.live_mode() and os.getuid()!=0)
                def toggle_shortcut(widget, _property):
                    try:
                        inbox.set_enabled(widget.get_active())
                    except (OSError, ValueError):
                        widget.handler_block(handler)
                        widget.set_active(inbox.enabled())
                        widget.handler_unblock(handler)
                        add_message("无法保存桌面快捷方式设置", "请检查个人配置目录。", "warning")
                handler = toggle.connect("notify::active", toggle_shortcut)
                option.add_suffix(toggle)
            except (OSError, ValueError, RuntimeError, ImportError):
                option.set_subtitle("桌面快捷方式设置组件不可用。")
            row = add_message("查看已安装的软件", "按实际安装格式分组。卸载前会另行确认。"
                              "不扫描无法安全识别的散装脚本、手动解压文件或未托管的程序。")
            row_button(row, "刷新", show_installed)
            pending = [entry for entry in payload["items"] if
                       entry["_installed_state"].get("state") == "configuration_pending"]
            if pending:
                names = "、".join(MARKET.title(i) for i in pending[:3])
                suffix = " 等软件的操作尚未完成。" if len(pending) > 3 else " 的操作尚未完成。"
                row = add_message("软件包需要检查", names + suffix, "warning")
                row_button(row, "检查软件包", lambda: launch_helper("ming-care", "--page", "check"))
            if not payload["debs_ready"]:
                add_message("部分 Debian 应用暂不可用", "无法核对软件包状态或应用归属。请稍后刷新。", "warning")
            partial = [_management_text(name, 30) for name in payload["partial"]]
            if any(partial):
                add_message("部分应用暂不可用", "未能完整核对：" + "、".join(filter(None, partial)) + "。", "warning")
            if payload["previous"]:
                previous_apps = payload["previous"]
                row = add_message("找回应用", "历史记录中有 %d 个应用当前未安装。可查看新版本，逐个确认后重新安装。" % len(previous_apps))
                row_button(row, "查看", lambda: collection("找回应用", previous_apps))
            if not payload["managed"] and payload["debs_ready"] and not any(partial):
                add_message("未找到可识别的已安装应用", "可以在发现页浏览更多应用。", "empty")
            for name, key in (("Debian 软件包", "deb"), ("Flatpak", "flatpak"),
                              ("AppImage", "appimage"), ("Windows 兼容应用", "wine")):
                items = [item for item in payload["managed"] if item["kind"] == key]
                if items:
                    heading(name + " · " + str(len(items)))
                    managed_page(items)
            # Retain existing built-in launchers that are not represented by an
            # installed Debian identity; these remain protected, not removals.
            known_ids = {i["id"] for i in payload["managed"] if i["kind"] == "deb"}
            known_desktop = {i.get("desktop_id") for i in payload["managed"] if i["kind"] == "deb"}
            native = [i for i in local_desktop_apps("") if i["app_id"] not in known_ids
                      and not known_desktop.intersection(i["desktop_ids"])
                      and not (i["app_id"] == "papyrus" and "ming-papyrus-workbench" in known_ids)]
            if native:
                heading("系统内置入口")
                paged_shortcuts(native)
            for status in payload["statuses"]:
                add_message("部分来源暂不可用", status["message"], "warning")

        def managed_page(items):
            # Starting a fresh section creates a separate list. More app rows
            # are inserted before its own pagination control, not in another section.
            pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            group = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            group.add_css_class("ming-store-message-list")
            pane.append(group)
            page.append(pane)
            offset = 0
            more = Gtk.Button(label="显示更多", halign=Gtk.Align.CENTER)

            def next_rows(*_args):
                nonlocal offset
                for item in items[offset:offset + 24]:
                    row = Adw.ActionRow()
                    row.set_use_markup(False)
                    row.set_title(item["name"])
                    row.add_css_class("ming-store-card")
                    chunks = ["版本 " + item["version"] if item.get("version") else "版本未知"]
                    size = _management_size(item.get("size"))
                    if size:
                        chunks.append(("约 " if item["kind"] in ("deb", "flatpak") else "") + GLib.format_size(size))
                    else:
                        chunks.append("大小未知")
                    if item["kind"] == "flatpak":
                        chunks.append("当前账户" if item["scope"] == "user" else
                                      ("整台电脑 " + item.get("installation", "")).strip())
                    if item.get("origin"):
                        chunks.append(item["origin"])
                        if item.get("signed"):
                            chunks.append("来源已启用签名校验")
                    elif item["kind"] == "flatpak":
                        chunks.append("来源未知")
                    if item.get("protected"):
                        chunks.append("系统保护")
                    elif item["route"] == "inspect":
                        chunks.append("只读")
                    subtitle = " · ".join(chunks)
                    row.set_subtitle(subtitle)
                    wrap_identifier(row, item["name"])
                    wrap_identifier(row, subtitle)
                    button = row_button(row, "详情" if item["route"] == "inspect" else "管理",
                                        lambda selected=item: manage_app(selected))
                    row.set_activatable_widget(button)
                    if item["route"] == "wine" and item.get("item"):
                        row_button(row, "商店详情", lambda selected=item["item"]: build_detail(selected))
                    group.append(row)
                offset += 24
                if offset >= len(items) and more.get_parent():
                    pane.remove(more)

            if len(items) > 24:
                pane.append(more)
                more.connect("clicked", next_rows)
            next_rows()

        load_page_async(load, render, "暂无已安装软件", "可以在发现页浏览更多应用。")

    def launch_helper(name, *args):
        try:
            controller.process_spawner(("/usr/local/bin/" + name, *args), shell=False)
        except (OSError, ValueError, subprocess.SubprocessError):
            add_message("无法打开管理工具", "请检查系统是否已安装 " + name + "。", "error")

    def row_button(row, label, callback):
        button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
        button.add_css_class("store-pill")
        button.connect("clicked", lambda *_: callback())
        row.add_suffix(button)
        return button

    def show_local_catalog():
        remember_detail(show_local_catalog)

        def read():
            with catalog_lock:
                payload = _store_inventory(controller, source_id="debian-apt", curated=True)
            return [item for item in payload["items"] if item.get("origin") == "ming-local"]

        def render(items):
            heading("Ming 镜像内置")
            row = add_message("随系统提供的独立应用", "卸载后可从镜像内置仓库重新安装，版本以本机索引为准。")
            row_button(row, "更新中心", lambda: launch_helper("ming-updates"))
            shortcuts(items)

        load_page_async(read, render, "内置目录为空", "请检查软件源。")

    def show_sources():
        def read():
            with catalog_lock:
                return controller.source_health()

        def browse(key):
            options = source_options_for_section("catalog")
            index = options.index(key)
            if source.get_selected() == index:
                navigate("home")
            else:
                search.set_text("")
                source.set_selected(index)

        def render(rows):
            heading("软件源")
            add_message("安装前会再次核验来源", "Live 模式只能浏览，安装系统后才能授权。" if controller.live_mode()
                        else "以下为本机目录状态。实际下载还受网络、依赖和可用空间影响。")
            for info in rows:
                key = info["source_id"]
                count = " · %d 项" % info["count"] if info["count"] is not None else ""
                row = add_message(SOURCES[key] + count + " · " + info["capability"], info["message"])
                if key == "ming-local" and info["count"]:
                    row_button(row, "浏览", show_local_catalog)
                if key == "debian-apt":
                    row_button(row, "检查与修复", lambda: launch_helper("ming-mirrors"))
                if key == "spark-public":
                    row_button(row, "联网核验", check_spark)
                if key == "local-deb":
                    row_button(row, "本地安装", lambda: navigate("local"))
                if key == "wine-official":
                    row_button(row, "兼容助手", lambda: launch_helper("ming-compat"))
                if info.get("count") and key in source_options_for_section("catalog"):
                    row_button(row, "浏览", lambda selected=key: browse(selected))
            again = Gtk.Button(label="重新读取本机状态", halign=Gtk.Align.START)
            again.connect("clicked", lambda *_: show_sources())
            page.append(again)

        load_page_async(read, render, "没有软件源", "请检查系统目录。")

    spark_running = False

    def check_spark():
        nonlocal spark_running
        if spark_running:
            return
        spark_running = True
        page_generation["value"] += 1
        generation = page_generation["value"]
        clear_results()
        heading("星火公开目录")
        add_message("正在联网核验", "检查签名、发布时间和软件包摘要。可以先浏览其他页面。", "loading")

        def finish(status):
            nonlocal spark_running
            spark_running = False
            if page_generation["value"] == generation:
                show_sources()
            return False

        def worker():
            status = controller.refresh_provider("spark-public")
            GLib.idle_add(finish, status)

        threading.Thread(target=worker, name="ming-store-spark-check", daemon=True).start()

    def show_updates():
        def check_updates():
            owners, cache, managed = _update_center_state()
            with catalog_lock:
                payload = _store_inventory(controller, updates_only=True)
            updates = []
            unavailable = False
            for item in payload["items"]:
                state = item["_installed_state"]
                if item.get("origin") == "ming-local" or item.get("package_name") in owners:
                    continue
                if state.get("state") == "status_unavailable" or (
                        state.get("installed") and not item.get("enabled")):
                    unavailable = True
                if not state.get("installed") or not item.get("enabled") or item.get("installation_mode") == "user-provided":
                    continue
                try:
                    # The inventory already queried APT in bulk. Authorization
                    # still re-resolves the exact candidate on both sides.
                    if item["source_id"] == "debian-apt":
                        candidate = item.get("resolved_version")
                    else:
                        provider = controller.catalog.registry.get(item["source_id"])
                        resolved = provider.resolve(item["app_id"])
                        candidate = resolved.get("resolved_version") or resolved.get("version")
                    if (candidate and candidate not in ("candidate", state["version"])
                            and controller.version_comparator(state["version"], candidate)):
                        updates.append(dict(item, available_version=candidate, installed_version=state["version"]))
                except (KeyError, OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                    unavailable = True
            personal,partial = _portable_installed()
            return {"items": updates, "partial": unavailable or partial or bool(payload["statuses"]),
                    "portable": [i for i in personal if i["_installed_state"]["update"]],
                    "cache": cache, "managed": managed}

        def render(payload):
            heading("更新")
            cache = payload["cache"]
            available = ["%s %s" % (item["label"], item["candidate"]) for item in payload["managed"]]
            if isinstance(cache.get("system_version"), str) and cache["system_version"]:
                available.append("系统 " + cache["system_version"][:80])
            detail = "、".join(available) or "打开更新中心查看系统和独立应用状态。"
            if cache.get("status") not in ("current", "ready"):
                detail = "检查未完成，已有结果可能过期。" + detail
            checked = cache.get("checked_at")
            if isinstance(checked, (float, int)) and 0 < checked <= time.time() + 300:
                detail += " · 上次检查 " + time.strftime("%m 月 %d 日 %H:%M", time.localtime(checked))
            row = add_message("统一更新中心", detail)
            row_button(row, "打开更新中心", lambda: launch_helper("ming-updates"))
            heading("其他已安装软件")
            if payload["partial"]:
                add_message("部分软件未能检查更新", "请稍后重试或在商店设置中刷新目录。", "warning")
            elif not payload["items"] and not payload["portable"]:
                add_message("本机目录未发现新版本", "可在软件源页面检查镜像与索引。")
            if payload["portable"]:
                shortcuts(payload["portable"])
            for item in payload["items"]:
                add_software_row(item, forced_action="update")

        load_page_async(check_updates, render, "暂无可用更新", "已安装软件当前没有可验证的新版本。")

    def show_logs(_button=None):
        page_generation["value"] += 1
        clear_results()
        heading("安装与更新历史")
        records = controller.read_log(limit=100)
        if not records:
            add_message("暂无商店日志", "完成一次软件操作后会在这里显示脱敏记录。")
        for record in reversed(records):
            action = {"install": "安装", "update": "更新", "remove": "卸载",
                      "refresh": "刷新"}.get(record.get("action"), "操作")
            origin = record.get("provider")
            installed = record.get("installed_state") or {}
            version = installed.get("version") if isinstance(installed, dict) else None
            details = [record.get("timestamp"), SOURCES.get(origin, origin), version or record.get("version"),
                       record.get("message") or record.get("detail") or record.get("state")]
            add_message("%s · %s" % (record.get("app_id") or "系统记录", action),
                        " · ".join(str(part) for part in details if part))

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
        if os.path.isfile("/usr/local/bin/ming-feedback"):
            try:
                subprocess.Popen(["/usr/local/bin/ming-feedback"], start_new_session=True)
            except OSError:
                add_message("无法打开错误反馈中心", "请稍后从开始菜单打开错误反馈。")
            return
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
        present_prompt(dialog)

    def show_failures():
        page_generation["value"] += 1
        clear_results()
        tools = add_message("日志与诊断", "日志只显示脱敏内容；上传必须再次确认。")
        log_button = Gtk.Button(label="查看日志", valign=Gtk.Align.CENTER)
        log_button.connect("clicked", show_logs)
        bundle_button = Gtk.Button(label="生成脱敏诊断", valign=Gtk.Align.CENTER)
        bundle_button.connect("clicked", run_diagnostic, False, False)
        upload_button = Gtk.Button(label="反馈问题", valign=Gtk.Align.CENTER)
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
            if _requires_package_review(record):
                row_button(row, "检查软件包", lambda: launch_helper("ming-care", "--page", "check"))
            elif record.get("provider") == "local-deb":
                row_button(row, "重新选包", lambda: navigate("local"))
            elif record.get("provider") in controller.core.ALLOWED_PROVIDERS and record.get("app_id"):
                item = {
                    "app_id": record["app_id"], "source_id": record["provider"],
                    "enabled": True,
                }
                action = "refresh" if record.get("state") == "refresh_warning" else record.get("action")
                if action in ("install", "update", "remove", "refresh"):
                    action_button(row, item, forced_action=action)

    def load_local_deb_async(path):
        return _present_local_deb(window, controller, path, standalone=bool(local_deb))

    def show_local():
        page_generation["value"] += 1
        clear_results()
        heading("本地安装")
        compat = add_message("Windows 安装包", "先搜索 Linux 原生版本，再检查 EXE 或 MSI 的兼容性。")
        row_button(compat, "兼容助手", lambda: launch_helper("ming-compat"))
        row = add_message("选择本地 DEB 软件包", "也可以把文件拖入窗口。检查文件信息后，由你确认是否安装。")
        choose = Gtk.Button(label="选择文件", valign=Gtk.Align.CENTER)
        choose.connect("clicked", choose_user_artifact, row, choose, {})
        row.add_suffix(choose)

    def dropped(_target, file, _x, _y):
        path = file.get_path()
        if not path or window.get_visible_dialog():
            return False
        load_local_deb_async(path)
        return True

    drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
    drop.connect("drop", dropped)
    window.add_controller(drop)
    restoring = False
    changing_selection = False
    current_view = None

    def update_history():
        previous.set_sensitive(bool(history))
        following.set_sensitive(bool(future))

    def record(view):
        nonlocal current_view
        if not restoring and current_view and current_view != view:
            history.append(current_view)
            del history[:-24]
            future.clear()
        current_view = view
        update_history()

    def remember_detail(render):
        if not restoring:
            record((current_page["name"], search.get_text(), render))

    def navigate(name, query="", render=None):
        nonlocal changing_selection
        changing_selection = True
        try:
            sidebar.select_row(nav.get(name, nav["home"]))
            if query != search.get_text():
                search.set_text(query)
        finally:
            changing_selection = False
        current_page["name"] = name
        record((name, query, render))
        featured_category.set_visible(name == "featured")
        featured_back.set_visible(False)
        if split.get_collapsed():
            split.set_show_sidebar(False)
        if render:
            render()
            return
        {
            "home": show_home, "catalog": show_home, "featured": show_featured,
            "categories": show_categories, "installed": show_installed, "updates": show_updates,
            "downloads": show_downloads, "local": show_local, "failures": show_failures,
            "sources": show_sources, "history": show_logs,
        }[name]()

    def travel(origin, destination):
        nonlocal current_view, restoring
        if not origin:
            return
        destination.append(current_view)
        restoring = True
        try:
            navigate(*origin.pop())
        finally:
            restoring = False
        update_history()

    def on_navigation(_listbox, row):
        if row is not None and not changing_selection:
            navigate(row.page_name)

    def on_search_changed(*_args):
        if changing_selection or not current_view or search.get_text() == current_view[1]:
            return
        name = "featured" if current_page["name"] == "featured" else "home"
        navigate(name, search.get_text())

    def shortcut(_keys, key, _code, mods):
        if key in (Gdk.KEY_k, Gdk.KEY_K) and mods & Gdk.ModifierType.CONTROL_MASK:
            search.grab_focus()
            search.select_region(0, -1)
            return True
        if key == Gdk.KEY_Left and mods & Gdk.ModifierType.ALT_MASK:
            travel(history, future)
            return True
        return False

    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", shortcut)
    window.add_controller(keys)
    previous.connect("clicked", lambda *_: travel(history, future))
    following.connect("clicked", lambda *_: travel(future, history))
    sidebar.connect("row-selected", on_navigation)
    sidebar.connect("row-activated", lambda _box, row: navigate(row.page_name)
                    if current_view and (current_view[2] or current_view[1] or current_view[0] == "catalog") else None)
    downloads.connect("clicked", lambda *_: navigate("downloads"))
    search.connect("search-changed", on_search_changed)
    featured_category.connect("notify::selected", lambda *_args: show_featured())
    featured_back.connect("clicked", lambda _button: show_featured())
    source.connect("notify::selected", lambda *_: navigate("home", search.get_text()))

    def refresh_current_catalog(_button):
        refresh_catalog.set_sensitive(False)
        menu.popdown()
        generation = page_generation["value"]

        def finish(statuses):
            refresh_catalog.set_sensitive(True)
            if generation != page_generation["value"]:
                return False
            failures = [status for status in statuses if not status["ok"]]
            if failures:
                row = add_message("部分来源暂不可用", failures[0]["message"], "warning")
                row_button(row, "查看软件源", lambda: navigate("sources"))
            else:
                navigate(current_page["name"], search.get_text())
            return False

        _warm_catalog(controller, catalog_lock, lambda statuses: GLib.idle_add(finish, statuses))

    refresh_catalog.connect("clicked", refresh_current_catalog)
    def close_window(_window):
        # Do not launch queued authorization requests after the user exits.
        page_generation["value"] += 1
        current_page["name"] = "closed"
        if not jobs.closed and type_watch is not None:
            type_settings.disconnect(type_watch)
        jobs.closed = True
        if wps_pending["cancel"] is not None:
            wps_pending["cancel"].set()
        if download_refresh["source"]:
            GLib.source_remove(download_refresh["source"])
            download_refresh["source"] = 0
        for job in list(jobs.jobs):
            if job["state"] in ("queued", "paused"):
                jobs.cancel(job)
        return False

    def open_search(query):
        source.set_selected(0)
        navigate("home", query)

    window.open_search = open_search
    window.connect("close-request", close_window)
    if local_deb:
        window.connect("map", lambda _window: load_local_deb_async(local_deb)
                       if window.get_visible_dialog() is None else None)
    else:
        navigate("home", initial_query)
    return window


def _warm_catalog(controller, lock, done):
    """Rebuild the full local provider indexes only on explicit user refresh."""
    def warm():
        statuses = []
        with lock:
            for section in STORE_SECTIONS:
                for provider_id in controller.providers_for_section(section):
                    try:
                        statuses.append(controller.refresh_provider(provider_id))
                    except Exception as exc:
                        statuses.append({"source_id": provider_id, "ok": False, "message": str(exc)})
            controller.last_refresh_status = statuses
        done(statuses)

    threading.Thread(target=warm, name="ming-store-catalog-warmup", daemon=True).start()


def run_gui(initial_query="", local_deb=None):
    status = gtk_dependency_status()
    if not status["ok"]:
        print(json.dumps(status, ensure_ascii=False), file=sys.stderr)
        return 2
    from gi.repository import Adw, Gdk, Gio, Gtk

    # A file opened while the store is already running needs its own review.
    application = (Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
                   if local_deb else Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE))

    def activate(app, query=""):
        existing = app.get_active_window()
        if existing:
            if query and hasattr(existing, "open_search"):
                existing.open_search(query)
            existing.present()
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(MING_MINT_CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        try:
            controller = StoreController()
            window = _build_window(
                app, controller, initial_query=query, local_deb=local_deb)
        except Exception as exc:
            window = Adw.ApplicationWindow(application=app)
            window.set_title(APP_NAME)
            window.set_content(Gtk.Label(label="商店暂不可用：%s" % exc, wrap=True))
        window.present()

    if local_deb:
        application.connect("activate", activate)
        return application.run([])

    def command_line(app, command):
        arguments = command.get_arguments()
        activate(app, arguments[-1] if len(arguments) > 1 else "")
        return 0

    application.connect("command-line", command_line)
    return application.run([sys.argv[0], "--", initial_query])


def main(argv=None):
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--search", default="")
    parser.add_argument("--featured", action="store_true", help="输出精选软件清单（JSON）")
    parser.add_argument("--inspect-deb")
    parser.add_argument("--local-deb")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--sources", action="store_true", help="输出本机软件源状态（不联网）")
    parser.add_argument("--check-spark", action="store_true", help="联网核验星火目录并输出各来源状态")
    args = parser.parse_args(argv)
    if args.sources or args.check_spark:
        controller = StoreController()
        if args.check_spark:
            controller.refresh_provider("spark-public")
        rows = controller.source_health()
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return int(args.check_spark and not any(row.get("candidates") for row in rows
                                               if row["source_id"] == "spark-public"))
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
