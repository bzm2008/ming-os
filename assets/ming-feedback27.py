#!/usr/bin/env python3
"""Ming feedback center. Private drafts, no log collection or automatic delivery."""
import argparse
import datetime as dt
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import threading
from typing import NamedTuple


SCHEMA = "ming.diagnostic.v1"
HOST = "ming.sca-hub.cn"
ROUTE = "/api/ming-diagnostics/reports"
ENDPOINT = "https://" + HOST + ROUTE
POLICY = Path("/etc/ming-os/feedback27-policy.json")
ID = re.compile(r"[0-9a-f]{32}")
VERSION = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}(?:-(?:alpha|beta|rc|preview)(?:\.[0-9]{1,3})?)?")
LIMIT = 500
MAX_RECORD = 8192


class Issue(NamedTuple):
    category: str
    component: str
    step: str
    summary: str


# Report vocabulary is closed. No arbitrary command line argument, file name,
# description, pasted text, log property or attachment can supply a wire field.
ISSUES = {
    "manual": Issue("其他问题", "系统", "未指定", "反馈系统使用问题"),
    "E_WIFI_INLINE": Issue("网络与蓝牙", "设置中心 · 无线网络", "显示密码输入框", "无法打开无线网络密码框"),
    "E_WIFI_SCAN_RECORD": Issue("网络与蓝牙", "设置中心 · 无线网络", "读取扫描结果", "无法选择扫描到的网络"),
    "E_WIFI_AUTH_REQUIRED": Issue("网络与蓝牙", "设置中心 · 无线网络", "身份验证", "无线网络认证未通过"),
    "E_WIFI_TIMEOUT": Issue("网络与蓝牙", "设置中心 · 无线网络", "建立连接", "无线网络连接超时"),
    "E_WIFI_CONNECT_FAILED": Issue("网络与蓝牙", "设置中心 · 无线网络", "建立连接", "无法连接无线网络"),
    "E_PACKAGE_BUSY": Issue("应用商店", "软件安装", "申请安装锁", "软件安装器正忙"),
    "E_RESOLVER_FAILED": Issue("应用商店", "软件安装", "解析安装依赖", "无法满足软件包依赖"),
    "E_INSTALL_NOT_VERIFIED": Issue("应用商店", "软件安装", "确认安装状态", "无法确认软件是否安装成功"),
    "E_LAUNCH_NOT_READY": Issue("应用商店", "软件安装", "验证启动入口", "软件安装后无法启动"),
    "E_DESKTOP_REFRESH_FAILED": Issue("应用商店", "软件安装", "刷新桌面入口", "桌面未显示新安装的软件"),
    "desktop": Issue("桌面与任务栏", "桌面", "使用桌面", "桌面或任务栏显示异常"),
    "power": Issue("电源与关机", "电源管理", "关闭系统", "无法正常关机"),
    "E_POWER_SLOW": Issue("电源与关机", "电源管理", "等待重启或关机", "确认后等待超过 30 秒"),
    "E_RECORDER_CAPTURE": Issue("铭录", "录制工作台", "开始录制", "无法开始录制"),
    "E_RECORDER_SAVE": Issue("铭录", "录制工作台", "保存录制", "无法保存本次录制"),
    "E_PAPYRUS_EXPORT": Issue("Papyrus", "文档工作台", "导出文档", "无法导出文档"),
    "E_STORAGE_OFFLINE": Issue("我的存储", "文件管理器", "跨盘复制", "已加入的数据空间离线"),
    "video": Issue("浏览器与视频", "浏览器", "播放视频", "网页视频无法正常播放"),
    # Keep the original nineteen entries byte-compatible with deployed
    # clients. The following are symptom categories, not inferred root causes.
    "E_INSTALL_SUMMARY_STUCK": Issue("系统安装", "安装程序", "点击安装后仍停在摘要", "确认安装后没有进入进度页"),
    "E_INSTALL_EXISTING_PARTITION": Issue("系统安装", "安装程序 · 分区", "选择已有 Linux 分区", "无法选用已有 Linux 分区"),
    "E_INSTALL_RESTART_STUCK": Issue("系统安装", "安装程序", "安装完成后立即重启", "点击完成重启后长期停留在关机界面"),
    "E_INSTALL_BOOT_MENU_REQUIRED": Issue("系统安装", "系统引导", "正常启动已安装系统", "默认启动失败，手动选择 Ming OS 可启动"),
    "E_INSTALL_INIT_MISSING": Issue("系统安装", "系统引导", "启动镜像或系统时执行 init", "启动日志提示无法执行 /init"),
    "E_OTA_AB_STATUS_UNVERIFIED": Issue("系统更新", "设置中心 · 系统更新", "检查 A/B 槽位状态", "已有 A/B 安装但页面无法验证槽位或误报需要备份盘"),
    "E_OTA_DOWNLOAD_FAILED": Issue("系统更新", "系统更新 · 下载", "下载更新包", "无法完成更新包下载"),
    "E_OTA_SIGNATURE_REJECTED": Issue("系统更新", "系统更新 · 安全校验", "验证更新签名和文件完整性", "更新签名或完整性校验未通过"),
    "E_OTA_STAGE_FAILED": Issue("系统更新", "系统更新 · 安装", "准备或安装已验证更新", "无法完成系统更新暂存"),
    "E_FIREWALL_STATUS_UNVERIFIED": Issue("安全与远程连接", "设置中心 · 安全", "核实防火墙规则状态", "防火墙状态暂时无法核实"),
    "E_FIREWALL_SWITCH_FAILED": Issue("安全与远程连接", "设置中心 · 防火墙", "更改防火墙保护设置", "防火墙设置未能应用"),
    "E_SSH_ENABLE_FAILED": Issue("安全与远程连接", "设置中心 · 远程终端", "开启远程终端服务", "无法开启或确认 SSH 远程终端"),
    "E_USB_WIFI_NOT_DETECTED": Issue("USB 与硬件", "USB 无线网卡", "插入 USB 无线网卡", "插上 USB 无线网卡后未出现可用无线接口"),
    "E_USB_PRINTER_NOT_DETECTED": Issue("USB 与硬件", "打印机", "连接 USB 打印机", "USB 打印机未被识别或未生成打印入口"),
    "E_USB_DEVICE_NOT_DETECTED": Issue("USB 与硬件", "USB 外部设备", "连接其他 USB 设备", "插入其他 USB 设备后没有识别到设备"),
    "E_ETHERNET_STATUS_MISMATCH": Issue("网络与蓝牙", "设置中心 · 有线网络", "读取已连接网卡的地址状态", "实际可联网但页面显示 IP 或 DNS 未获取"),
    "E_WIFI_BROADCOM_INTERFACE_MISSING": Issue("网络与蓝牙", "无线网络诊断", "读取 Broadcom 无线接口", "Broadcom 无线桥已绑定但没有可用无线接口"),
    # These names are emitted by ming-device-control or the package installer;
    # accepting them never includes the controller's raw reason or details.
    "E_WIFI_RFKILL": Issue("网络与蓝牙", "设置中心 · 无线网络", "检查无线电开关", "无线电被禁用，无法连接无线网络"),
    "E_WIFI_NETWORK_GONE": Issue("网络与蓝牙", "设置中心 · 无线网络", "连接已选热点", "无线热点在连接时消失"),
    "E_WIFI_PERMISSION": Issue("网络与蓝牙", "设置中心 · 无线网络", "申请无线连接权限", "NetworkManager 拒绝无线连接请求"),
    "E_WIFI_READBACK_PENDING": Issue("网络与蓝牙", "设置中心 · 无线网络", "确认无线连接状态", "尚不能确认无线连接结果"),
    "E_PACKAGE_PENDING": Issue("应用商店", "软件安装", "等待软件包完成配置", "软件包安装后仍等待配置"),
}
CODES = tuple(ISSUES)


def resolve_initial_issue(value):
    # A caller may be newer than this feedback UI. Open a generic draft
    # instead of losing the report; never store, display, or transmit the
    # unrecognized string itself. Payload validation remains strict.
    if isinstance(value, str) and value in ISSUES:
        return value, False
    return "manual", True


def system_version():
    try:
        version = Path("/etc/ming-version").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return "unknown"
    return version if VERSION.fullmatch(version) else "unknown"


def current_minute():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


# Additional defense for notes stored locally. Free text never leaves the device,
# even if it contains an identifier that is impossible to recognize by pattern.
PRIVATE = re.compile(
    r"(?:password|passphrase|passwd|secret|authorization|cookie|token|api[_-]?key|"
    r"credential|serial|b?ssid|hostname|user(?:name)?|account|密码|口令|账号|用户名|无线网络名称|密钥)"
    r"\s*(?:[:=：]|是|为)\s*.+|(?:Bearer\s+|sk-)[A-Za-z0-9_.-]+|"
    r"(?:https?://|file:|/|[a-z]:\\)\S+|[\w.+-]+@[\w.-]+\.[a-z]+|"
    r"(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}|(?:[0-9]{1,3}\.){3}[0-9]{1,3}|"
    r"(?<!\d)1[3-9]\d{9}(?!\d)|-----BEGIN .*PRIVATE KEY-----[\s\S]*", re.I)


def scrub_note(text):
    return PRIVATE.sub("〔已遮盖〕", str(text)[:LIMIT])[:LIMIT]


class Draft(NamedTuple):
    key: str
    issue: str
    version: str
    recorded: str
    repeated: bool = False
    note: str = ""
    receipt: str = ""


def new_draft(issue="manual"):
    return Draft(secrets.token_hex(16), issue, system_version(), current_minute())


def payload(draft):
    issue = ISSUES[draft.issue]
    if not (type(draft.repeated) is bool and
            (draft.version == "unknown" or VERSION.fullmatch(draft.version)) and
            dt.datetime.strptime(draft.recorded, "%Y-%m-%dT%H:%MZ").strftime("%Y-%m-%dT%H:%MZ") == draft.recorded):
        raise ValueError("报告字段无效。")
    return {"schema": SCHEMA, "summary": issue.summary, "component": issue.component,
            "step": issue.step, "error_code": draft.issue if draft.issue.startswith("E_") else None,
            "version": draft.version, "recorded_at": draft.recorded, "reproduced": draft.repeated}


def wire_bytes(draft):
    return json.dumps(payload(draft), ensure_ascii=False, indent=2).encode("utf-8")


def review_text(draft):
    """Readable projection of precisely the closed fields that will be sent."""
    data = payload(draft)
    return "\n".join((
        "问题现象：" + data["summary"],
        "故障模块：" + data["component"],
        "问题步骤：" + data["step"],
        "错误码：" + (data["error_code"] or "未提供"),
        "系统版本：Ming OS " + data["version"],
        "记录时间（UTC）：" + data["recorded_at"],
        "是否可以复现：" + ("已勾选可复现" if data["reproduced"] else "未勾选可复现"),
        "报告格式：" + data["schema"],
    ))


def review_guidance(draft):
    # A manual report is legitimate and remains sendable, but the user must
    # understand that a private note cannot explain it on the server.
    general = ("当前为“其他问题 · 未指定”：开发者只会收到通用问题。"
               "如果下拉列表有符合的现象，请先选择具体类型。"
               if draft.issue == "manual" else "请核对问题现象和错误码是否符合实际。")
    return general + " 备注只保存在本机，不会发送；附件和日志也不会发送。"


def choice_labels():
    # Search by either common Chinese category or a fixed error code.
    return [item.category + " · " + item.step + (" [" + code + "]" if code.startswith("E_") else "")
            for code, item in ISSUES.items()]


class Drafts:
    def __init__(self, path=None):
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        self.path = Path(path) if path is not None else state / "ming-os" / "feedback27"

    def check(self):
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.path.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise PermissionError("反馈目录需要由当前用户独占。")

    def save(self, draft):
        self.check()
        payload(draft)
        if not ID.fullmatch(draft.key) or (draft.receipt and not ID.fullmatch(draft.receipt)):
            raise ValueError("报告编号无效。")
        draft = draft._replace(note=scrub_note(draft.note))
        data = json.dumps(draft._asdict(), ensure_ascii=False).encode("utf-8")
        if len(data) > MAX_RECORD:
            raise ValueError("报告过长。")
        tmp = self.path / ("." + secrets.token_hex(16))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path / (draft.key + ".json"))
        finally:
            tmp.unlink(missing_ok=True)
        return draft

    def history(self):
        self.check()
        drafts = []
        for path in self.path.glob("*.json"):
            if not ID.fullmatch(path.stem):
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as handle:
                    info = os.fstat(fd)
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                            or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > MAX_RECORD):
                        continue
                    draft = Draft(**json.loads(handle.read(MAX_RECORD + 1)))
                if (draft.key != path.stem or not isinstance(draft.note, str)
                        or not isinstance(draft.receipt, str) or (draft.receipt and not ID.fullmatch(draft.receipt))):
                    continue
                payload(draft)
                drafts.append(draft._replace(note=scrub_note(draft.note)))
            except (KeyError, TypeError, ValueError, OSError, RecursionError):
                continue
        return sorted(drafts, key=lambda record: record.recorded, reverse=True)


def delivery_enabled():
    """Only enable a reviewed deployment. No endpoint or credential overrides."""
    try:
        info = POLICY.lstat()
        parent = POLICY.parent.lstat()
        if not stat.S_ISREG(info.st_mode) or not stat.S_ISDIR(parent.st_mode) or info.st_size > 1024:
            return False
        if any(entry.st_uid != 0 or entry.st_mode & 0o022 for entry in (info, parent)):
            return False
        config = json.loads(POLICY.read_text(encoding="utf-8"))
        return (isinstance(config, dict) and config.get("verified") is True and
                config == {"verified": True, "schema": SCHEMA, "endpoint": ENDPOINT})
    except (ValueError, OSError, RecursionError):
        return False


def post_report(body):
    if not delivery_enabled():
        raise PermissionError("上报服务尚未启用。")
    # Scallion accepts JSON through express.json; no multipart file or bundle.
    connection = http.client.HTTPSConnection(HOST, timeout=15, context=ssl.create_default_context())
    try:
        connection.request("POST", ROUTE, body=body, headers={
            "Content-Type": "application/json; charset=utf-8", "Accept": "application/json", "X-Ming-Consent": "reviewed-v1"})
        response = connection.getresponse()
        return response.status, response.read(4097)
    finally:
        connection.close()


def submit(draft, *, confirmed=False, transport=post_report):
    if confirmed is not True or draft.receipt:
        raise PermissionError("请先确认这份未发送的报告。")
    status, raw = transport(wire_bytes(draft))
    if status == 429:
        raise ValueError("发送过于频繁，请稍后重试。")
    if status != 201 or len(raw) > 4096:
        raise ValueError("未取得有效回执。")
    result = json.loads(raw)
    if (not isinstance(result, dict) or result.get("ok") is not True
            or not isinstance(result.get("report_id"), str) or not ID.fullmatch(result["report_id"])):
        raise ValueError("服务端回执无效。")
    return draft._replace(receipt=result["report_id"])


CSS = """
window.feedback27 { background: #ffffff; color: #1c3633; font-size: 14px; font-family: "Noto Sans CJK SC", sans-serif; }
window.feedback27:not(.maximized):not(.fullscreen) { border-radius: 20px; }
.feedback27 headerbar { background: #ffffff; border-bottom: 1px solid #dde9e4; padding: 7px 21px; }
.feedback27 windowcontrols button image { background: transparent; }
.feedback27 .brand { font-size: 18px; font-weight: bold; }
.feedback27 .brand-icon { background: #e5f3ee; color: #08735b; border-radius: 11px; padding: 8px; }
.feedback27 .sheet { padding: 19px 31px 16px; }
.feedback27 .page-title { font-size: 25px; font-weight: bold; }
.feedback27 .section-title { font-size: 15px; font-weight: bold; }
.feedback27 .soft { color: #506b64; font-size: 13px; }
.feedback27 .warn { color: #8b4b11; background: #fff3e1; border-radius: 15px; padding: 12px 18px; }
.feedback27 .warn button { color: #8b4b11; }
.feedback27 .preview { background: #f1f7f5; border-radius: 16px; padding: 17px 20px; }
.feedback27 .preview separator { background: #d8e7e1; }
.feedback27 .editor, .feedback27 dropdown > button {
    background: white; color: #1c3633; border: 1px solid #c8dcd5; border-radius: 11px; padding: 9px 13px;
}
.feedback27 .editor:focus-within, .feedback27 dropdown:focus-within > button {
    border-color: #08745b; box-shadow: 0 0 0 3px rgba(8,116,91,.1);
}
.feedback27 textview, .feedback27 textview text { color: #1c3633; background: white; }
.feedback27 .action { color: #08745b; }
.feedback27 .bottom-actions { background: white; padding: 0 31px 24px; }
.feedback27 .footer { border-top: 1px solid #dce8e3; padding-top: 16px; }
.feedback27 .primary, .feedback27 .secondary { border-radius: 12px; padding: 8px 18px; font-weight: bold; }
.feedback27 .primary { background: #08745b; color: white; }
.feedback27 .primary:disabled { background: #e6f0ec; color: #4f6f65; opacity: 1; }
.feedback27 .secondary { color: #24453d; background: white; border: 1px solid #c8dbd4; }
.feedback27 .secondary:hover { background: #eef7f2; }
.feedback27 .primary:hover { background: #06644f; }
.feedback27 .result { color: #086b54; background: #edf7f2; padding: 10px; border-radius: 10px; }
"""


def build_window(application, issue="manual", drafts=None, transport=None):
    from gi.repository import Adw, Gdk, GLib, Gtk, Pango

    issue, unknown_issue = resolve_initial_issue(issue)
    store = drafts or Drafts()
    enabled = transport is not None or delivery_enabled()
    draft = new_draft(issue)
    busy = False
    window = Adw.ApplicationWindow(application=application, title="错误反馈中心", icon_name="ming-feedback")
    screen = window.get_display().get_monitors().get_item(0).get_geometry()
    window.set_default_size(min(912, screen.width - 64), min(620, screen.height - 124))
    window.add_css_class("feedback27")
    style = Gtk.CssProvider()
    style.load_from_data(CSS.encode())
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def box(vertical=False, spacing=10, **options):
        return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                       spacing=spacing, **options)

    def label(string, css=None, **options):
        widget = Gtk.Label(label=string, xalign=0, **options)
        if options.get("wrap"):
            widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if css:
            widget.add_css_class(css)
        return widget

    def image(name, size=18):
        return Gtk.Image(icon_name=name, pixel_size=size, valign=Gtk.Align.CENTER)

    def button(string, icon=None, css="action"):
        widget = Gtk.Button(valign=Gtk.Align.CENTER)
        if icon:
            content = box(spacing=8)
            content.append(image(icon))
            content.append(label(string))
            widget.set_child(content)
        else:
            widget.set_label(string)
        if css == "action":
            widget.add_css_class("flat")
        widget.add_css_class(css)
        return widget

    toolbar = Adw.ToolbarView()
    toolbar.set_top_bar_style(Adw.ToolbarStyle.FLAT)
    toolbar.set_bottom_bar_style(Adw.ToolbarStyle.FLAT)
    header = Adw.HeaderBar()
    try:
        spec = importlib.util.spec_from_file_location(
            "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
        csd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(csd)
        csd.attach(window, header, light_header=True)
    except (ImportError, OSError, AttributeError):
        pass
    header.set_title_widget(Gtk.Box())
    theme = Gtk.IconTheme.get_for_display(window.get_display())
    if theme.has_icon("ming-feedback"):
        symbol = image("ming-feedback", 36)
    else:
        symbol = image("dialog-information-symbolic", 21)
        symbol.add_css_class("brand-icon")
    header.pack_start(symbol)
    header.pack_start(label("错误反馈中心", "brand"))
    toolbar.add_top_bar(header)
    body = box(True, 16)
    body.add_css_class("sheet")
    toolbar.set_content(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
    window.set_content(toolbar)
    top = box()
    top.append(label("报告问题", "page-title", hexpand=True))
    history = button("我的反馈", "document-open-recent-symbolic")
    top.append(history)
    body.append(top)

    warning = box(spacing=13)
    warning.add_css_class("warn")
    warning.append(image("dialog-warning-symbolic", 24))
    caption = box(True, 4, hexpand=True)
    summary = label("", "section-title", wrap=True)
    caption.append(summary)
    caption.append(label("可以先保存报告，之后再由你确认发送。" if enabled else
                         "上报服务尚未启用。你可以保存到本机，稍后在“我的反馈”中查看。", wrap=True))
    warning.append(caption)
    copy = button("复制错误码", "edit-copy-symbolic")
    warning.append(copy)
    body.append(warning)

    columns = box(spacing=24)
    columns.set_homogeneous(True)
    body.append(columns)
    left = box(True, 10, hexpand=True)
    left.append(label("问题类型", "section-title"))
    choices = Gtk.DropDown.new_from_strings(choice_labels())
    choices.set_enable_search(True)
    choices.set_selected(CODES.index(issue))
    left.append(choices)
    choice_help = label("", "soft", wrap=True)
    left.append(choice_help)
    title = box()
    title.set_margin_top(5)
    title.append(label("当时发生了什么？", "section-title", hexpand=True))
    title.append(label("备注仅保存在本机", "soft"))
    left.append(title)
    editor = box(True, 4)
    editor.add_css_class("editor")
    notes = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, pixels_below_lines=4)
    buffer = notes.get_buffer()
    editor.append(Gtk.ScrolledWindow(child=notes, min_content_height=70,
                                     hscrollbar_policy=Gtk.PolicyType.NEVER))
    counter = label("", "soft", halign=Gtk.Align.END)
    editor.append(counter)
    left.append(editor)
    left.append(label("请勿填写密码、姓名或联系方式。截图和日志不会上传。", "soft", wrap=True))
    columns.append(left)
    preview = box(True, 12, hexpand=True)
    preview.add_css_class("preview")
    columns.append(preview)
    preview_title = box()
    preview_title.append(image("document-properties-symbolic"))
    preview_title.append(label("报告预览", "section-title", hexpand=True))
    preview_title.append(label("发送前可检查", "soft"))
    preview.append(preview_title)
    grid = Gtk.Grid(column_spacing=20, row_spacing=12, vexpand=True)
    fields = []
    for index, field in enumerate(("系统版本", "故障模块", "错误码", "记录时间", "问题步骤")):
        grid.attach(label(field, "soft"), 0, index, 1, 1)
        value = label("", wrap=True, selectable=True, hexpand=True)
        grid.attach(value, 1, index, 1, 1)
        fields.append(value)
    preview.append(grid)
    preview.append(Gtk.Separator())
    consent = box()
    repeated = Gtk.CheckButton(label="可以重复出现", hexpand=True)
    consent.append(repeated)
    view = button("查看内容")
    consent.append(view)
    preview.append(consent)
    result = label("", "result", visible=False, selectable=True, wrap=True)
    actions_area = box(True, 8)
    actions_area.add_css_class("bottom-actions")
    actions_area.append(result)
    footer = box(spacing=12)
    footer.add_css_class("footer")
    footer.append(image("security-high-symbolic"))
    footer.append(label("确认后只发送预览中的结构化信息。备注不会发送。" if enabled else
                        "当前仅在本机保存，不会自动上传。", "soft", wrap=True, hexpand=True))
    save = button("保存到本机", css="secondary")
    send = button("预览并发送" if enabled else "发送未启用", "mail-send-symbolic", "primary")
    send.set_sensitive(enabled)
    footer.append(save)
    footer.append(send)
    actions_area.append(footer)
    toolbar.add_bottom_bar(actions_area)
    small = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 795px"))
    small.add_setter(columns, "orientation", Gtk.Orientation.VERTICAL)
    small.add_setter(columns, "homogeneous", False)
    window.add_breakpoint(small)

    def show_result(message):
        result.set_text(message)
        result.set_visible(True)

    def note_text():
        return buffer.get_text(*buffer.get_bounds(), True)

    def refresh(*_args):
        selected = CODES[choices.get_selected()]
        item = ISSUES[selected]
        summary.set_text(item.summary)
        guidance = review_guidance(draft._replace(issue=selected))
        if unknown_issue and selected == "manual":
            guidance = "未识别到受支持的问题类型，已按通用反馈打开。原始错误码不会发送。 " + guidance
        choice_help.set_text(guidance)
        code = selected if selected.startswith("E_") else ""
        copy.set_visible(bool(code))
        values = ("Ming OS " + draft.version if draft.version != "unknown" else "未读取到版本",
                  item.component, code or "未提供",
                  dt.datetime.strptime(draft.recorded, "%Y-%m-%dT%H:%MZ").replace(
                      tzinfo=dt.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M"), item.step)
        for widget, value in zip(fields, values):
            widget.set_text(value)
        count = buffer.get_char_count()
        if count > LIMIT:
            buffer.delete(buffer.get_iter_at_offset(LIMIT), buffer.get_end_iter())
            return
        counter.set_text("%d / %d" % (count, LIMIT))
        result.set_visible(False)

    def snapshot():
        return draft._replace(issue=CODES[choices.get_selected()], repeated=repeated.get_active(),
                              note=scrub_note(note_text()))

    def controls():
        for widget in (history, choices, notes, repeated, save):
            widget.set_sensitive(not busy)
        send.set_sensitive(enabled and not busy and not draft.receipt)
        if draft.receipt:
            for widget in (choices, notes, repeated, save):
                widget.set_sensitive(False)

    def load(record):
        nonlocal draft
        draft = record
        choices.set_selected(CODES.index(record.issue))
        buffer.set_text(record.note)
        repeated.set_active(record.repeated)
        controls()
        refresh()
        if record.receipt:
            show_result("已发送，报告编号　" + record.receipt)

    def save_draft(_button):
        try:
            record = store.save(snapshot())
        except (OSError, ValueError):
            show_result("无法保存，请检查个人目录权限和磁盘空间。")
            return
        changed = note_text() != record.note
        load(record)
        show_result(("已遮盖可能包含个人信息的内容。" if changed else "") +
                    "报告已保存到本机，可在“我的反馈”中打开。")

    def show_history(_button):
        try:
            records = store.history()
        except OSError:
            show_result("无法读取本机反馈目录，请检查目录权限。")
            return
        dialog = Adw.Dialog(title="我的反馈", content_width=520, content_height=430)
        panel = Adw.ToolbarView()
        panel.add_top_bar(Adw.HeaderBar())
        listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listing.add_css_class("boxed-list")
        panel.set_content(Gtk.ScrolledWindow(child=listing))
        dialog.set_child(panel)

        def select(_row, record):
            dialog.close()
            load(record)

        for record in [new_draft()] + records:
            row = Adw.ActionRow(activatable=True)
            row.set_use_markup(False)
            if record is not None and record in records:
                row.set_title(ISSUES[record.issue].summary)
                row.set_subtitle(record.recorded + (" · 已发送 " + record.receipt if record.receipt else " · 本机草稿"))
            else:
                row.set_title("新建反馈")
            row.connect("activated", select, record)
            listing.append(row)
        dialog.present(window)

    def copied(_button):
        window.get_clipboard().set(snapshot().issue)
        show_result("错误码已复制。")

    def delivered(record, message):
        nonlocal busy
        busy = False
        if record:
            load(record)
            try:
                store.save(record)
            except (OSError, ValueError):
                show_result("已发送，但无法保存回执。请记下报告编号　" + record.receipt)
        else:
            controls()
            show_result(message)
        return False

    def transmit(record):
        nonlocal busy
        if busy or draft.receipt or not enabled or record != snapshot():
            return
        busy = True
        controls()
        show_result("正在发送已确认的报告…")

        def worker():
            try:
                saved = submit(record, confirmed=True, transport=transport or post_report)
            except Exception:
                GLib.idle_add(delivered, None, "未收到有效回执，请检查网络。可以保存到本机，系统不会自动重试。")
            else:
                GLib.idle_add(delivered, saved, "")

        try:
            threading.Thread(target=worker, daemon=True, name="ming-feedback").start()
        except RuntimeError:
            delivered(None, "暂时无法启动发送任务，请稍后重试。")

    def review(_button, confirm=False):
        record = snapshot()
        can_send = confirm and enabled and not record.receipt and not busy
        dialog = Adw.Dialog(title="确认发送这份报告？" if can_send else "报告内容",
                            content_width=520, content_height=465)
        panel = Adw.ToolbarView()
        panel.add_top_bar(Adw.HeaderBar())
        content = box(True, 14)
        for side in ("top", "bottom", "start", "end"):
            getattr(content, "set_margin_" + side)(18)
        content.append(label(
            "将向 " + HOST + " 发送以下字段。备注、附件和日志不会发送。服务器保留报告 30 天。"
            if can_send else "下方是结构化内容，不含本机备注、附件或日志。", wrap=True))
        details = box(True, 10)
        details.append(label(review_guidance(record), "soft", wrap=True))
        details.append(label(review_text(record), wrap=True, selectable=True, valign=Gtk.Align.START))
        technical = Gtk.Expander(label="查看技术字段（与发送内容一致）")
        report = label(wire_bytes(record).decode("utf-8"), "monospace", wrap=True,
                       selectable=True, valign=Gtk.Align.START)
        technical.set_child(report)
        details.append(technical)
        content.append(Gtk.ScrolledWindow(child=details, vexpand=True,
                                          hscrollbar_policy=Gtk.PolicyType.NEVER))
        actions = box(halign=Gtk.Align.END)
        cancel = button("取消" if can_send else "关闭", css="secondary")
        cancel.connect("clicked", lambda _button: dialog.close())
        actions.append(cancel)
        if can_send:
            confirm_button = button("发送报告", css="primary")

            def accept(_button):
                confirm_button.set_sensitive(False)
                dialog.close()
                transmit(record)

            confirm_button.connect("clicked", accept)
            actions.append(confirm_button)
        content.append(actions)
        panel.set_content(content)
        dialog.set_child(panel)
        dialog.set_focus(cancel)
        dialog.present(window)

    choices.connect("notify::selected", refresh)
    buffer.connect("changed", refresh)
    repeated.connect("toggled", refresh)
    copy.connect("clicked", copied)
    history.connect("clicked", show_history)
    save.connect("clicked", save_draft)
    view.connect("clicked", review)
    send.connect("clicked", review, True)
    window.connect("close-request", lambda *_: busy)
    refresh()
    return window


def main():
    parser = argparse.ArgumentParser(description="Ming OS 错误反馈中心")
    parser.add_argument("--issue", default="manual",
                        help="已知固定错误码；未知类型仅打开通用反馈草稿")
    args = parser.parse_args()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio
    app = Adw.Application(application_id="cn.sca.ming.Feedback", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda application: build_window(application, args.issue).present())
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(main())
