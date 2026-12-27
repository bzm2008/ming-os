# 职责：dock —— 常驻应用图标、运行中指示点、角标、点击分派、自动刷新。
#       本文件是**呈现层**，只做三件事：
#         ① 建窗口（优先 override-redirect）并按 dock_geometry 定位
#         ② 把 dock_model.DockItem 变成 GTK 控件（图标 / 角标 / 指示点 / 高亮）
#         ③ 把 dock_model.ClickDecision 分派成真实动作（启动 / 激活 / 循环）
#       **所有"该显示什么"的决策都在 dock_model.py**（纯逻辑、245 条测试覆盖），
#       本文件不含任何业务判断 —— 这是两个文件能分别单测的前提。
# 契约：docs/design/ming-desktop-config-schema.md（§1.4 dock.* / §2.3 dock 布局 / §5 令牌）
#       docs/design/ming-desktop-ewmh-matrix.md（§1 边界、§2.2 _NET_CLIENT_LIST、
#       §2.4 _NET_ACTIVE_WINDOW、§5.3 window type、§5.9 占位图标）
# 状态：M3 第 2 步（呈现层）。策略层 dock_model.py 已完成。
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么是 override-redirect，而不是像顶栏那样让 WM 管理 ---
# 顶栏（panel.py）走受管窗口：它需要参与焦点/工作区/栈序。dock 相反 ——
# 它是**常驻贴边面板**，任何时刻被 WM reparent、加框、抢焦点都是错的：
#   · ming-wm 的 wintype_is_unmanaged() 已把 _NET_WM_WINDOW_TYPE_DOCK 当
#     unmanaged（不加框、不 reparent），但 workarea 不按 strut 收缩
#     （wm.c:1037/1818 传 struts=NULL）→ 受管路径下最大化窗口会盖住 dock。
#   · override-redirect 是唯一让 WM 彻底不参与的做法（notifications.py 同理）。
# 所以顺序固定为：realize（X 窗口此时才存在）→ set_override_redirect
#   → set_window_type(DOCK) → present（map）→ place。
# X11 协议规定 override_redirect 只在 **map 时**被读取，顺序错了等于没设。
# 退化路径：set_override_redirect 返回 False（没有 Xlib / 不是 X11 会话）时
#   退回受管窗口 + set_decorated(False)，并**自己**写 _NET_WM_STRUT_PARTIAL，
#   否则最大化窗口会盖住 dock。日志里会明确记这一行。
#
# --- 为什么不做 plank 那种"鼠标划过放大" ---
# 用户明确要求：老机器上放大动效卡。dock_model.DEFAULT_SETTINGS 的 zoom 默认
# 已是 False（契约写 true，本实现刻意不同，见该文件 §1.4 注释）。本文件因此
# **没有**任何 motion/hover 放大代码，也不读 zoom 键 —— 保留键是给设置页的。
# hover 只做一件事：背景色 100ms 淡入淡出（见 build_stylesheet）。
# 不做位移、缩放、放大 —— 那些在 2GB 地板机上会卡。
#
# --- 为什么 _NET_ACTIVE_WINDOW 的发送器写在这里而不是 x11.py ---
# x11.py 目前只有 set_override_redirect / set_window_type / raise_window /
# send_moveresize（文件头写明"只有 moveresize"），没有客户端消息的通用发送器。
# 本步骤的任务边界是"只写 dock.py"，所以 send_active_window() 在这里**复用**
# x11.py 的 ctypes 结构（XEvent / XClientMessageEvent / CLIENT_MESSAGE /
# 掩码常量 / SOURCE_PAGER）和它的 Xlib 加载器 _load_xlib()，不重复造 Xlib 样板。
# ⚠ 待办：dock 落地验证后应把 send_active_window() 搬进 x11.py，与
#   send_moveresize 并列（届时本文件删掉这个函数即可）。
import ctypes
import os
import shlex
import subprocess
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, Gio, GLib, Gtk   # noqa: E402

from . import dock_model as model               # noqa: E402
from . import x11 as x11_mod                    # noqa: E402
from .tokens import load_css            # noqa: E402

# ---------------------------------------------------------------------------
# 常量：EWMH 属性名（都是 **原子名**，不是色值）
# ---------------------------------------------------------------------------
NET_CLIENT_LIST = "_NET_CLIENT_LIST"
NET_ACTIVE_WINDOW = "_NET_ACTIVE_WINDOW"
NET_WM_NAME = "_NET_WM_NAME"
_TOOL_TITLES = {title.encode("utf-8"): title for title in model.MING_TOOL_PAGES}
NET_WM_STATE = "_NET_WM_STATE"
NET_WM_STATE_SKIP_TASKBAR = "_NET_WM_STATE_SKIP_TASKBAR"
NET_WM_WINDOW_TYPE = "_NET_WM_WINDOW_TYPE"
NET_WM_STRUT_PARTIAL = "_NET_WM_STRUT_PARTIAL"
# 契约 §5.3：dock 自己的窗口类型。x11.py 只有 NOTIFICATION 那个常量，这里补 DOCK。
WINDOW_TYPE_DOCK = "_NET_WM_WINDOW_TYPE_DOCK"

DESKTOP_SUFFIX = ".desktop"

# 右键菜单的动作 → 中文文案。顺序由 dock_model.menu_actions 决定，这里只负责显示。
MENU_LABELS = {
    model.MENU_PIN: "固定到 Dock",
    model.MENU_UNPIN: "从 Dock 移除",
    model.MENU_NEW_WINDOW: "新开窗口",
    model.MENU_CLOSE_ALL: "关闭全部窗口",
    model.MENU_OPEN_TRASH: "打开回收站",
}
# 契约 §2.3 的 app_id 是反向域名（os.ming.app.files），而 .desktop 文件名是
# ming-files.desktop。两者之间的推导规则见 derive_app_id()。
MING_DESKTOP_PREFIX = "ming-"
MING_APP_ID_PREFIX = "os.ming.app."

# X11 协议常量（固定值，不是设计值）。
_ANY_PROPERTY_TYPE = 0
_XA_STRING = 31
_XA_WINDOW = 33
_XA_CARDINAL = 6
_PROPERTY_CHANGE_MASK = 1 << 22
_PROPERTY_NOTIFY = 28

# 令牌缺失时的兜底（**不是设计值**，只是"没有令牌也不至于崩"）。
# 正常路径一定拿到令牌；与 tokens.py 的 _FALLBACK 同一性质。
_FALLBACK_TOKEN = {
    "size-dock-item": 48,
    "space-2": 8,
    "space-3": 12,
    "radius-lg": 10,
    "font-size-caption": 11,
    "border-width": 1,
}
# 没有显示器信息时的防御尺寸（panel.py 的 _FALLBACK_SCREEN_WIDTH 同款）。
_FALLBACK_SCREEN_WIDTH = 1280
_FALLBACK_SCREEN_HEIGHT = 800


def _log(message):
    """诊断日志。走 stderr（session 会把子进程 stderr 收进会话日志）。"""
    import sys
    sys.stderr.write("ming-shell[dock]: %s\n" % message)
    sys.stderr.flush()


# ---------------------------------------------------------------------------
# .desktop → DesktopEntry（dock 的条目来源）
# ---------------------------------------------------------------------------
def derive_app_id(stem):
    """`.desktop` 文件名（去后缀）→ 契约 §2.3 的 app_id。

    规则（**本实现的判断**，因为契约只给了两边样例、没给推导公式）：
      · `ming-files`      → `os.ming.app.files`   （Ming 自带应用）
      · `org.gnome.Calc`  → `org.gnome.Calc`      （第三方/Flatpak，文件名即 id）
    依据：契约 §2.3 的冻结默认固定项正是 (os.ming.app.files, ming-files.desktop)
    这样的成对形态，而 §2.2/§2.4 又把 `os.ming.app.<name>` 作为 Ming 应用的
    统一 id 前缀。第三方应用没有 `ming-` 前缀，Freedesktop 惯例就是"文件名即
    app id"，所以原样返回。

    ⚠ 这个推导必须与 **pinned 列表的写法一致**：build_dock_items 用
    `entry_map[entry.app_id]` 查固定项，app_id 对不上就会把每个固定项都判成
    invalid（.desktop 不存在 → 置灰 + 点不动）。所以推导规则是集成正确性的
    关键点之一，不是格式化细节。
    """
    stem = (stem or "").strip()
    if not stem:
        return ""
    if stem.startswith(MING_DESKTOP_PREFIX):
        return MING_APP_ID_PREFIX + stem[len(MING_DESKTOP_PREFIX):]
    return stem


def applications_dirs():
    """XDG Base Directory 规范里 applications/ 的搜索路径（按优先级）。"""
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share")
    dirs = [os.path.join(data_home, "applications")]
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    for entry in data_dirs.split(":"):
        entry = entry.strip()
        if entry:
            dirs.append(os.path.join(entry, "applications"))
    return dirs


def read_desktop_entries(dirs=None):
    """扫 .desktop 文件 → list[DesktopEntry]（同名的只取**先出现**的那个目录）。

    读不到任何目录不致命：返回空列表，dock 退化为"只有固定项且全部置灰"，
    外壳照常运行（契约 §0.1 的降级原则）。
    """
    seen = set()
    entries = []
    for directory in (dirs if dirs is not None else applications_dirs()):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if not name.endswith(DESKTOP_SUFFIX) or name in seen:
                continue
            path = os.path.join(directory, name)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            seen.add(name)
            entries.append(model.parse_desktop(
                text,
                app_id=derive_app_id(model.desktop_stem(name)),
                desktop_file=path))
    return entries


# ---------------------------------------------------------------------------
# Xlib：属性读取 + 客户端消息（复用 x11.py 的加载器与结构体）
# ---------------------------------------------------------------------------
class XPropertyEvent(ctypes.Structure):
    """XPropertyEvent（X11 事件 union 的 PropertyNotify 成员）。

    type(4+pad4) / serial(8) / send_event(4+pad4) / Display*(8) /
    Window(8) / Atom(8) / Time(8) / int state(4+pad4)
    """

    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("atom", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("state", ctypes.c_int),
    ]


def _xlib():
    """取带好原型的 Xlib；没有 Xlib（macOS/容器）返回 None。

    **复用** x11.py 的 _load_xlib()（它已经设好 XOpenDisplay / XInternAtom /
    XDefaultRootWindow / XSendEvent / XFlush / XCloseDisplay 的原型），
    这里只补 dock 额外需要的几个。
    """
    lib = x11_mod._load_xlib()
    if lib is None:
        return None
    try:
        lib.XGetWindowProperty.restype = ctypes.c_int
        lib.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long,
            ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_void_p)]
        lib.XFree.restype = ctypes.c_int
        lib.XFree.argtypes = [ctypes.c_void_p]
        lib.XGetAtomName.restype = ctypes.c_void_p
        lib.XGetAtomName.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        lib.XSelectInput.restype = ctypes.c_int
        lib.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                     ctypes.c_long]
        lib.XPending.restype = ctypes.c_int
        lib.XPending.argtypes = [ctypes.c_void_p]
        lib.XNextEvent.restype = ctypes.c_int
        lib.XNextEvent.argtypes = [ctypes.c_void_p,
                                   ctypes.POINTER(x11_mod.XEvent)]
        lib.XConnectionNumber.restype = ctypes.c_int
        lib.XConnectionNumber.argtypes = [ctypes.c_void_p]
        lib.XChangeProperty.restype = ctypes.c_int
        lib.XChangeProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    except AttributeError:
        return None
    return lib


def _intern(display, lib, name):
    """intern 一个原子名；失败返回 0。"""
    try:
        return lib.XInternAtom(display, name.encode("utf-8"), 0)
    except Exception:                        # noqa: BLE001 - 绝不让外壳崩
        return 0


def _atom_name(display, lib, atom):
    """原子 → 名字；失败返回 ""（调用方按"未知类型"处理，不过滤）。"""
    if not atom:
        return ""
    try:
        pointer = lib.XGetAtomName(display, atom)
        if not pointer:
            return ""
        try:
            return ctypes.string_at(pointer).decode("utf-8", "replace")
        finally:
            lib.XFree(pointer)
    except Exception:                        # noqa: BLE001
        return ""


def get_property(display, lib, xid, name, req_type=_ANY_PROPERTY_TYPE, *, max_bytes=None):
    """读一个 X 属性 → (actual_type, format, values)；不存在返回 (0, 0, [])。

    format 32 的值按 `long` 读回（Xlib 在 64 位上把每个 32 位值放进一个 long
    的低 32 位），所以统一 `& 0xFFFFFFFF`。format 8 返回单元素 list[bytes]。
    任何失败都返回空值 —— 读属性失败不该让 dock 崩掉。
    """
    if not display or not lib or not xid:
        return 0, 0, []
    atom = _intern(display, lib, name)
    if not atom:
        return 0, 0, []
    actual_type = ctypes.c_ulong()
    actual_format = ctypes.c_int()
    nitems = ctypes.c_ulong()
    bytes_after = ctypes.c_ulong()
    data = ctypes.c_void_p()
    try:
        # XGetWindowProperty 的长度单位是 4 字节。受限读取拒绝截断值。
        length = 4096 if max_bytes is None else (max_bytes + 3) // 4
        status = lib.XGetWindowProperty(
            display, xid, atom, 0, length, 0, req_type,
            ctypes.byref(actual_type), ctypes.byref(actual_format),
            ctypes.byref(nitems), ctypes.byref(bytes_after),
            ctypes.byref(data))
    except Exception:                        # noqa: BLE001
        return 0, 0, []
    if status != 0 or not data:
        return 0, 0, []
    try:
        fmt = actual_format.value
        count = nitems.value
        if max_bytes is not None and (bytes_after.value or count * fmt // 8 > max_bytes):
            return 0, 0, []
        if fmt == 32:
            array = ctypes.cast(
                data, ctypes.POINTER(ctypes.c_ulong * max(1, count))).contents
            values = [int(array[i]) & 0xFFFFFFFF for i in range(count)]
        elif fmt == 8:
            values = [ctypes.string_at(data, count)]
        else:
            values = []
        return actual_type.value, fmt, values
    except Exception:                        # noqa: BLE001
        return 0, 0, []
    finally:
        try:
            lib.XFree(data)
        except Exception:                    # noqa: BLE001
            pass


def read_wm_class(display, lib, xid):
    """读 WM_CLASS → (instance, class)。缺失返回 ("", "")。

    X 里 WM_CLASS 是**两个** NUL 结尾的字符串拼在一起（instance\\0Class\\0），
    畸形输入（只有一个串）由 dock_model.normalize_wm_class 兜住。
    """
    kind, fmt, values = get_property(display, lib, xid, "WM_CLASS")
    if fmt != 8 or not values:
        return "", ""
    parts = [part for part in values[0].split(b"\x00") if part]
    if not parts:
        return "", ""
    instance = parts[0].decode("utf-8", "replace")
    klass = parts[1].decode("utf-8", "replace") if len(parts) > 1 else ""
    if model.is_ming_tools(instance, klass) and (
            kind != _XA_STRING or values[0] != parts[0] + b"\0" + parts[1] + b"\0"):
        # 普通应用保留原有宽松解析；缺终止符、空字段或额外字段不能触发标题读取。
        return instance, ""
    return instance, klass


def read_window_type(display, lib, xid):
    """读 _NET_WM_WINDOW_TYPE 的第一个原子名（契约 §5.3）。缺失返回 ""。"""
    _, fmt, values = get_property(display, lib, xid, NET_WM_WINDOW_TYPE)
    if fmt != 32 or not values:
        return ""
    return _atom_name(display, lib, values[0])


def read_skip_taskbar(display, lib, xid):
    """_NET_WM_STATE 里有没有 _NET_WM_STATE_SKIP_TASKBAR（契约 §3.3）。"""
    _, fmt, values = get_property(display, lib, xid, NET_WM_STATE)
    if fmt != 32 or not values:
        return False
    for atom in values:
        if _atom_name(display, lib, atom) == NET_WM_STATE_SKIP_TASKBAR:
            return True
    return False


def read_active_xid(display, lib):
    """_NET_ACTIVE_WINDOW 的值（没有激活窗口 → 0）。"""
    if not display or not lib:
        return 0
    root = lib.XDefaultRootWindow(display)
    _, fmt, values = get_property(
        display, lib, root, NET_ACTIVE_WINDOW, _XA_WINDOW)
    if fmt != 32 or not values:
        return 0
    return int(values[0])


def _read_tool_title(display, lib, xid, tools_xids):
    """只返回六种已知常量。订阅在读取前，避免两者之间遗漏同窗口切页。"""
    with x11_mod._XErrorTrap(lib, display):
        if tools_xids is not None:
            lib.XSelectInput(display, xid, _PROPERTY_CHANGE_MASK)
            tools_xids.add(xid)
        utf8 = _intern(display, lib, "UTF8_STRING")
        if not utf8:
            return ""
        kind, fmt, values = get_property(display, lib, xid, NET_WM_NAME, utf8, max_bytes=32)
        if kind == utf8 and fmt == 8 and values:
            return _TOOL_TITLES.get(values[0], "")
    return ""


def read_windows(display, lib, *, tools_xids=None):
    """读 _NET_CLIENT_LIST + 每个窗口的 WM_CLASS/类型/状态 → list[WindowInfo]。

    **只读、不过滤**：过滤（SKIP_TASKBAR / window type）是 dock_model.is_dockable
    的职责（契约 §2.2 明确"_NET_CLIENT_LIST 含全部 managed 窗口，任务栏过滤是
    PAGER 的责任"）。本函数只把 X 上的事实翻译成 WindowInfo。

    `has_icon` 一律 False：dock 的图标来自 .desktop 的 Icon 键（契约 §5.9），
    不读 _NET_WM_ICON —— 那条路要处理 ARGB 位图，M3 不做。
    只对 Ming 工具主窗口提取固定页面名，其他窗口不读取标题。
    """
    if not display or not lib:
        return []
    root = lib.XDefaultRootWindow(display)
    _, fmt, xids = get_property(display, lib, root, NET_CLIENT_LIST, _XA_WINDOW)
    if fmt != 32:
        return []
    windows = []
    for xid in xids:
        if not xid:
            continue
        instance, klass = read_wm_class(display, lib, xid)
        window = model.WindowInfo(
            xid,
            wm_instance=instance,
            wm_class=klass,
            skip_taskbar=read_skip_taskbar(display, lib, xid),
            window_type=read_window_type(display, lib, xid),
        )
        if (window.ming_tools and not window.skip_taskbar
                and window.window_type in ("", "_NET_WM_WINDOW_TYPE_NORMAL")):
            window.title = _read_tool_title(display, lib, xid, tools_xids)
        windows.append(window)
    return windows


def send_active_window(xid, *, timestamp=0, source=x11_mod.SOURCE_PAGER,
                       display=None, lib=None):
    """请求 WM 激活（并 raise）窗口 xid —— EWMH §2.4 的 _NET_ACTIVE_WINDOW。

    返回 True 表示消息已发出（**不代表** WM 一定照做）。

    ⚠ source 必须是 **pager(2)**，不能是 application(1)：
      EWMH §2.4 + 本项目契约 §2.4 规定 source=1 的请求要做**焦点窃取防护**
      （timestamp 早于当前焦点窗口最近一次用户交互 → 拒绝并只标
      DEMANDS_ATTENTION），而 timestamp==0（CurrentTime）的 source=1 请求
      "按无用户意图处理，不激活"。用户点 dock 图标是**明确的用户意图**，
      属于 pager 语义；用 source=1 会得到"点了没反应"，正是要避免的缺陷。
      （ming-wm 侧 wm.c:2197 收到 _NET_ACTIVE_WINDOW 会 raise_window +
      focus_window，走与 WM 自己点任务栏**同一条**焦点路径。）
    """
    if not xid:
        return False
    own_display = display is None
    if own_display:
        lib = lib or _xlib()
        if lib is None:
            return False
        try:
            display = lib.XOpenDisplay(None)
        except Exception:                    # noqa: BLE001
            return False
        if not display:
            return False
    try:
        atom = _intern(display, lib, NET_ACTIVE_WINDOW)
        if not atom:
            return False
        root = lib.XDefaultRootWindow(display)
        if not root:
            return False
        # 结构与 x11.py:send_moveresize 完全同款（XEvent / XClientMessageEvent），
        # 只是 message_type 与 data 不同 —— 所以复用它，不重造 ctypes 样板。
        event = x11_mod.XEvent()
        event.xclient.type = x11_mod.CLIENT_MESSAGE
        event.xclient.serial = 0
        event.xclient.send_event = 1            # True
        event.xclient.display = display
        event.xclient.window = int(xid)
        event.xclient.message_type = atom
        event.xclient.format = 32
        event.xclient.l0 = int(timestamp)       # data[0] = 时间戳
        event.xclient.l1 = int(source)          # data[1] = source indication
        event.xclient.l2 = 0
        event.xclient.l3 = 0
        event.xclient.l4 = 0
        sent = lib.XSendEvent(
            display, root, 0,
            x11_mod.SUBSTRUCTURE_REDIRECT_MASK
            | x11_mod.SUBSTRUCTURE_NOTIFY_MASK,
            ctypes.byref(event))
        lib.XFlush(display)
        return bool(sent)
    except Exception as exc:                 # noqa: BLE001 - 绝不崩外壳
        _log("warning: 发送 _NET_ACTIVE_WINDOW 失败（xid=%s）: %s" % (xid, exc))
        return False
    finally:
        if own_display:
            try:
                lib.XCloseDisplay(display)
            except Exception:                # noqa: BLE001
                pass


NET_CLOSE_WINDOW = "_NET_CLOSE_WINDOW"


def send_close_window(xid, *, timestamp=0, display=None, lib=None):
    """请求 WM 关闭窗口 xid —— EWMH 的 _NET_CLOSE_WINDOW。

    返回 True 表示消息已发出，不代表窗口已经关了。这是"关闭全部窗口"菜单
    的执行器：对每个窗口发一次，由窗口管理器走正常的关闭流程（应用可以
    弹"未保存"提示），而不是直接 XKillClient。
    """
    if not xid:
        return False
    own_display = display is None
    if own_display:
        lib = lib or _xlib()
        if lib is None:
            return False
        try:
            display = lib.XOpenDisplay(None)
        except Exception:                    # noqa: BLE001
            return False
        if not display:
            return False
    try:
        atom = _intern(display, lib, NET_CLOSE_WINDOW)
        if not atom:
            return False
        root = lib.XDefaultRootWindow(display)
        if not root:
            return False
        event = x11_mod.XEvent()
        event.xclient.type = x11_mod.CLIENT_MESSAGE
        event.xclient.serial = 0
        event.xclient.send_event = 1
        event.xclient.display = display
        event.xclient.window = int(xid)
        event.xclient.message_type = atom
        event.xclient.format = 32
        event.xclient.l0 = int(timestamp)
        event.xclient.l1 = x11_mod.SOURCE_PAGER
        event.xclient.l2 = 0
        event.xclient.l3 = 0
        event.xclient.l4 = 0
        sent = lib.XSendEvent(
            display, root, 0,
            x11_mod.SUBSTRUCTURE_REDIRECT_MASK
            | x11_mod.SUBSTRUCTURE_NOTIFY_MASK,
            ctypes.byref(event))
        lib.XFlush(display)
        return bool(sent)
    except Exception as exc:                 # noqa: BLE001
        _log("warning: 发送 _NET_CLOSE_WINDOW 失败（xid=%s）: %s" % (xid, exc))
        return False
    finally:
        if own_display:
            try:
                lib.XCloseDisplay(display)
            except Exception:                # noqa: BLE001
                pass


def set_cardinal_array(display, lib, xid, name, values):
    """把一组 32 位整数写成窗口的 CARDINAL 数组属性（_NET_WM_STRUT_PARTIAL 用）。

    只在**受管窗口**退化路径下调用：override-redirect 窗口的 strut 会被 WM
    忽略（WM 不 manage 它，也就不读它的 strut）。
    """
    if not display or not lib or not xid:
        return False
    atom = _intern(display, lib, name)
    if not atom:
        return False
    count = len(values)
    if count <= 0:
        return False
    array = (ctypes.c_ulong * count)(*[int(v) & 0xFFFFFFFF for v in values])
    try:
        result = lib.XChangeProperty(
            display, xid, atom, _XA_CARDINAL, 32, x11_mod.PROP_MODE_REPLACE,
            ctypes.byref(array), count)
        lib.XFlush(display)
        return bool(result)
    except Exception:                        # noqa: BLE001
        return False


def launch_argv(argv):
    """用 argv 启动一个应用。返回 True 表示启动请求已发出。

    首选 `Gio.AppInfo`：它走 GLib 的启动语义（g_shell_parse_argv 解析、
    正确的环境与 cwd、StartupNotify 处理），与"用户从应用抽屉启动"一致。
    退路是 `subprocess.Popen(..., start_new_session=True)`：不继承 shell、
    独立会话（dock 退出不会带走应用），并且**不经过 shell**（argv 已经是
    .desktop 的 Exec 解析结果，dock_model.parse_exec 已去掉字段码）。

    为什么不让 Gio 直接读 .desktop 文件：ClickDecision 只带 exec_argv
    （契约的 decide_click 契约面），拿 .desktop 路径要额外查表；而 argv 是
    模型已经验证过的东西（空 argv → ACTION_NONE，根本走不到这里）。
    """
    if not argv:
        return False
    argv = [str(part) for part in argv]
    try:
        commandline = " ".join(shlex.quote(part) for part in argv)
        info = Gio.AppInfo.create_from_commandline(
            commandline, None, Gio.AppInfoCreateFlags.NONE)
        if info is not None:
            info.launch(None, None)
            return True
    except Exception as exc:                 # noqa: BLE001 - Gio 不可用就退路
        _log("Gio.AppInfo 启动失败，退回 subprocess: %s" % exc)
    try:
        subprocess.Popen(argv, start_new_session=True, close_fds=True)
        return True
    except Exception as exc:                 # noqa: BLE001
        _log("启动失败 %r: %s" % (argv, exc))
        return False


# ---------------------------------------------------------------------------
# 图标 / 角标 / 指示点（都是"把模型字段变成控件"，不含判断）
# ---------------------------------------------------------------------------
def make_icon(name, pixel_size):
    """item.icon → Gtk.Image。

    三种形态（契约 §5.9 的回退链，缺一不可）：
      · 空 / None        → PLACEHOLDER_ICON（**唯一**占位图标，不得有多种）
      · 绝对路径且存在   → new_from_file（图标名 API 会把路径当主题名查，
                           查不到就静默空白 —— notifications.py 踩过这个坑）
      · 其它             → new_from_icon_name
    坏图片 / 坏名字都不致命：退回占位图标，绝不让 dock 崩掉。
    """
    size = max(1, int(pixel_size or 0))
    name = (name or "").strip()
    if name.startswith("/"):
        if os.path.exists(name):
            try:
                image = Gtk.Image.new_from_file(name)
                image.set_pixel_size(size)
                return image
            except Exception:                # noqa: BLE001 - 坏图片不致命
                pass
        image = Gtk.Image.new_from_icon_name(model.PLACEHOLDER_ICON)
        image.set_pixel_size(size)
        return image
    image = Gtk.Image.new_from_icon_name(name or model.PLACEHOLDER_ICON)
    image.set_pixel_size(size)
    return image


def build_stylesheet(tokens):
    """dock 的样式表 —— **零字面色值**（所有颜色都是令牌引用）。

    与 tokens.py:build_stylesheet 同款做法：
      · 颜色 → tokens.color(name)（>=4.16 是 var(--ming-*)，4.14 是 @--ming-color-*）
      · 尺寸 → tokens.get_size(name) 以 Python 值注入（4.14 的 CSS 层无法表达
        非颜色变量，写死字面值等于硬编码令牌）
      · 阴影 → tokens.get_raw("shadow-dock")（值本身来自令牌，不是本文件写的）
    """
    if tokens is None:
        return ""
    dock_bg = tokens.color("color-dock-bg")
    border = tokens.color("color-border")
    accent = tokens.color("color-accent")
    accent_text = tokens.color("color-accent-text")
    accent_soft = tokens.color("color-accent-soft")
    text = tokens.color("color-text")
    disabled = tokens.color("color-text-disabled")
    shadow = tokens.get_raw("shadow-dock", "none")

    radius = tokens.get_size("radius-lg", _FALLBACK_TOKEN["radius-lg"])
    # 胶囊外形：窗口圆角用厚度的一半，视觉上就是一个完整的胶囊。
    # 图标按钮仍用 radius-lg，两者分开，避免按钮被裁成半圆。
    capsule = tokens.get_size("size-dock-item", 48) + 2 * tokens.get_size(
        "space-3", 12)
    pad = tokens.get_size("space-1", 4)
    border_w = tokens.get_size("border-width", _FALLBACK_TOKEN["border-width"])
    caption = tokens.get_size("font-size-caption",
                              _FALLBACK_TOKEN["font-size-caption"])
    dot = max(2, tokens.get_size("space-1", 4) // 2)
    badge_pad = max(1, tokens.get_size("space-1", 4) // 2)

    return """
/* ming-shell dock（M3 第 2 步）。**所有颜色都是令牌引用**：
 * >=GTK4.16 走 var(--ming-*)，4.14 走 @--ming-color-*（define-color）。
 * 尺寸来自 tokens.json（见 ming_shell/tokens.py:get_size）。
 * 动效只保留一条：hover 时背景色 100ms 淡入淡出。
 * 刻意没有位移、缩放、放大 —— 2GB 地板机上那些会卡（见文件头）。 */
window.ming-dock {
  background-color: %(dock_bg)s;
  border: %(border_w)dpx solid %(border)s;
  border-radius: %(capsule)dpx;
  box-shadow: %(shadow)s;
}
.ming-dock-box {
  padding: %(pad)dpx;
}
button.ming-dock-item {
  background: none;
  background-image: none;
  border: none;
  box-shadow: none;
  border-radius: %(radius)dpx;
  padding: %(pad)dpx;
  min-width: 0;
  min-height: 0;
}
/* 运行中 + 当前激活：用强调色的柔和底色，**不放大**（不动效） */
button.ming-dock-item:hover {
  background-color: %(accent_soft)s;
}
button.ming-dock-item {
  transition: background-color 100ms ease;
}
button.ming-dock-item.ming-dock-item-active {
  background-color: %(accent_soft)s;
  box-shadow: inset 0 0 0 %(border_w)dpx %(accent)s;
}
/* 契约 §2.3：.desktop 不存在的固定项置灰但保留 */
button.ming-dock-item.ming-dock-item-invalid {
  opacity: 0.45;
}
.ming-dock-indicator {
  background-color: %(accent)s;
  border-radius: %(radius)dpx;
  min-width: %(dot)dpx;
  min-height: %(dot)dpx;
}
.ming-dock-indicator-bar {
  min-width: %(dot)dpx;
  min-height: %(bar)dpx;
}
.ming-dock-indicator-underline {
  min-width: %(dot)dpx;
  min-height: %(border_w)dpx;
}
.ming-dock-indicator-none {
  background-color: transparent;
  min-width: 0;
  min-height: 0;
}
.ming-dock-badge {
  background-color: %(accent)s;
  color: %(accent_text)s;
  border-radius: %(radius)dpx;
  font-size: %(caption)dpx;
  font-weight: bold;
  padding: 0 %(badge_pad)dpx;
  min-width: %(badge_min)dpx;
}
.ming-dock-tooltip {
  color: %(text)s;
}
.ming-dock-item-invalid .ming-dock-tooltip {
  color: %(disabled)s;
}
""" % {
        "dock_bg": dock_bg,
        "border": border,
        "border_w": border_w,
        "radius": radius,
        "capsule": capsule,
        "pad": pad,
        "shadow": shadow,
        "accent": accent,
        "accent_text": accent_text,
        "accent_soft": accent_soft,
        "text": text,
        "disabled": disabled,
        "caption": caption,
        "dot": dot,
        "bar": max(2, dot),
        "badge_pad": badge_pad,
        "badge_min": max(dot, tokens.get_size("space-2", 8)),
    }


# ---------------------------------------------------------------------------
# 屏幕几何
# ---------------------------------------------------------------------------
def monitor_geometry():
    """主显示器的 (x, y, width, height)。

    **必须**用主显示器而不是 root 宽高：root 可能横跨所有屏，用 root 会让
    dock 跑到副屏去（dock_model.dock_geometry 的 docstring 明确写了这条，
    顶栏 panel.py:_screen_width 也踩过同一个坑）。
    """
    display = Gdk.Display.get_default()
    if display is None:
        return 0, 0, _FALLBACK_SCREEN_WIDTH, _FALLBACK_SCREEN_HEIGHT
    try:
        monitors = display.get_monitors()
        if monitors is None or monitors.get_n_items() == 0:
            return 0, 0, _FALLBACK_SCREEN_WIDTH, _FALLBACK_SCREEN_HEIGHT
        # 部分 GTK 4 后端只有显示器列表，首屏仍有真实几何。
        primary = getattr(display, "get_primary_monitor", None)
        chosen = primary() if primary else None
        if chosen is None:
            chosen = monitors.get_item(0)
        if chosen is None:
            return 0, 0, _FALLBACK_SCREEN_WIDTH, _FALLBACK_SCREEN_HEIGHT
        geometry = chosen.get_geometry()
        width = int(geometry.width or 0)
        height = int(geometry.height or 0)
        if width <= 0 or height <= 0:
            return 0, 0, _FALLBACK_SCREEN_WIDTH, _FALLBACK_SCREEN_HEIGHT
        return int(geometry.x or 0), int(geometry.y or 0), width, height
    except Exception:                        # noqa: BLE001
        return 0, 0, _FALLBACK_SCREEN_WIDTH, _FALLBACK_SCREEN_HEIGHT


# ---------------------------------------------------------------------------
# dock 窗口
# ---------------------------------------------------------------------------
class Dock:
    """dock 的呈现层。由 app_gtk.py 创建并持有；不自己 run 主循环。"""

    def __init__(self, application=None, tokens=None, tokens_detail="",
                 settings=None, pinned=None):
        self.application = application
        self.tokens = tokens
        self.tokens_detail = tokens_detail
        # 模型负责把所有 dock.* 键规整成一份完整合法的字典（缺键补默认、
        # 越界回退、b 键走 _as_bool）—— 呈现层不再做任何取值校验。
        self.settings = model.normalize_settings(settings)
        self._pinned = model.normalize_pinned(
            pinned if pinned is not None else model.default_pinned())

        self._items = []
        self._buttons = []
        self._drag_pin = None
        self._entries = []
        self._entries_loaded = False
        self._last_index = {}                # item.key → 上次循环到的下标
        self._active_xid = 0
        self._xid = 0
        self._override_redirect = False
        self._display = None
        self._lib = None
        self._event_source = None
        self._watched_atoms = set()
        self._tools_xids = set()
        self._tools_name_atom = 0
        self._refresh_pending = False
        self._warned_no_x = False

        # 用 Gtk.Window 而不是 Gtk.ApplicationWindow：dock **不是**用户窗口，
        # 不该参与 Gtk.Application 的"最后一个窗口关闭即退出"计数（顶栏已经是
        # ApplicationWindow，负责让外壳常驻）。
        self.window = Gtk.Window()
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        self.window.set_can_focus(False)
        # 兜底：万一 OR 失败被 WM manage，至少不进任务栏/分页器。
        # GTK4 删除了 set_skip_taskbar_hint / set_skip_pager_hint()（GTK3-only）。本栈里也不需要：老 Xfce 的任务栏/翻页器
        # 已被 ming-wm + dock 取代，而 dock 就是本系统的任务栏 —— 跳过自己没有意义。
        # 真要设，等价物是 x11 的 _NET_WM_STATE_SKIP_TASKBAR（见 x11.py 的 write_cardinal_array）。
        # pass
        self.window.add_css_class("ming-dock")
        self.window.set_title("Ming dock")
        # dock 是常驻表面：**不许被关掉**（一次误触会让 dock 消失）。
        self.window.connect("close-request", self._on_close_request)

        self._build_content()
        self._install_actions()
        self._apply_tokens()
        self._fit_to_screen()

    def _install_actions(self):
        """注册右键菜单和"更多"列表用的动作。

        PopoverMenu 的动作名是 "dock.xxx"，所以动作组的前缀必须是 "dock"。
        动作挂在窗口上而不是应用上：dock 不是 ApplicationWindow，应用级动作
        它收不到。
        """
        # 假 GTK（测试）没有 SimpleActionGroup：菜单动作注册不了，但其余
        # 接线仍要能测。真 GTK 环境里这个分支不会走到。
        factory = getattr(Gio, "SimpleActionGroup", None)
        if factory is None:
            return
        group = factory()
        for name in (model.MENU_PIN, model.MENU_UNPIN, model.MENU_NEW_WINDOW,
                     model.MENU_CLOSE_ALL, model.MENU_OPEN_TRASH):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", self._on_menu_action, name)
            group.add_action(action)
        folded = Gio.SimpleAction.new("open-folded",
                                      GLib.VariantType.new("i"))
        folded.connect("activate", self._on_open_folded)
        group.add_action(folded)
        self.window.insert_action_group("dock", group)

    # -- 令牌 ---------------------------------------------------------
    def _token(self, name):
        """取尺寸令牌；tokens 缺失时用 _FALLBACK_TOKEN（不崩）。"""
        fallback = _FALLBACK_TOKEN.get(name, 0)
        if self.tokens is None:
            return fallback
        return self.tokens.get_size(name, fallback)

    def icon_size(self):
        """图标像素尺寸。

        优先级：用户偏好（settings.dock.icon_size，模型已钳到 32–96）
        → 令牌 size-dock-item（设计默认）。契约 §1.4 把 icon_size 放在
        settings.json（用户偏好），令牌是设计默认值，两者不是一回事。
        """
        return int(self.settings.get("icon_size") or self._token("size-dock-item"))

    def position(self):
        return self.settings.get("position", "bottom")

    def _apply_tokens(self):
        """把 dock 样式表装到 display。tokens 为 None 时用 GTK 默认样式（不崩）。

        **热切换要能重复调**：`build_stylesheet()` 把尺寸令牌（icon-size /
        padding / radius / font-size）以字面数字注入 CSS，颜色才走变量。
        所以换令牌时必须重装 dock 自己这份。

        重装走 `tokens.attach_window_css()`：先装载成功再摘旧的 ——
        换失败时旧样式还在。
        """
        if self.tokens is None:
            return False
        from . import tokens as tokens_mod
        css = build_stylesheet(self.tokens)
        if not css:
            _log("warning: dock 样式表为空，保留旧样式")
            return False
        ok, _detail = tokens_mod.attach_window_css(
            "dock", Gtk, Gdk, Gtk.CssProvider(), css)
        return ok

    def rebuild_for_tokens(self, tokens):
        """换令牌并重排（热切换入口）。

        dock 的尺寸（icon-size / thickness）也是构造成时算的，所以
        `size_request` 必须跟着重算，否则图标变大但窗口高度不变 → 裁切。
        **不销毁窗口**，只改尺寸请求 + 重新定位。
        """
        self.tokens = tokens
        applied = False
        try:
            applied = self._apply_tokens()
        except Exception as exc:             # noqa: BLE001
            _log("dock: 重装样式表失败 %s: %s（旧样式保留）"
                 % (type(exc).__name__, exc))
        try:
            self._fit_to_screen()
            self.place()
        except Exception as exc:             # noqa: BLE001
            _log("dock: 重排失败 %s: %s（保持旧尺寸）" % (type(exc).__name__, exc))
        return applied

    # -- 内容 ---------------------------------------------------------
    def _on_close_request(self, _window):
        """dock 不接受关闭：返回 True 阻止销毁（外壳常驻）。"""
        return True

    def _build_content(self):
        vertical = self.position() in ("left", "right")
        orientation = (Gtk.Orientation.VERTICAL if vertical
                       else Gtk.Orientation.HORIZONTAL)
        box = Gtk.Box(orientation=orientation, spacing=self._token("space-2"))
        box.add_css_class("ming-dock-box")
        box.set_valign(Gtk.Align.CENTER if vertical else Gtk.Align.END)
        box.set_halign(Gtk.Align.CENTER)
        self.box = box
        self.window.set_child(box)

    def _clear_box(self):
        """清空 box 的所有子控件（GTK4 的遍历方式：get_first_child + remove）。"""
        child = self.box.get_first_child()
        while child is not None:
            self.box.remove(child)
            child = self.box.get_first_child()

    # -- 几何 ---------------------------------------------------------
    def _thickness(self):
        """胶囊的厚度（图标 + 内边距 + 边框），模型算。"""
        return model.dock_thickness(
            self.icon_size(),
            padding=self._token("space-3"),
            border=self._token("border-width"))

    def geometry(self):
        """dock 窗口矩形 (x, y, width, height) —— 全部由模型算，本文件不算。

        胶囊外形：窗口只占内容那么长，居中，离屏幕边缘留 space-3 的空隙。
        内容长度按"当前项数"算；还没有项时（首次 place，刷新还没跑）按默认
        固定项数估算，避免窗口先铺满再缩回来闪一下。
        """
        x, y, width, height = monitor_geometry()
        thickness = self._thickness()
        count = len(self._items) or len(model.default_pinned())
        extent = model.dock_content_extent(
            count, self.icon_size(), self._token("space-2"),
            margin=self._token("space-3"))
        return model.dock_geometry(x, y, width, height, self.position(),
                                   thickness, inset=self._token("space-3"),
                                   content_extent=extent)

    def _fit_to_screen(self):
        """按 geometry() 设窗口尺寸。返回 (x, y, w, h)。"""
        x, y, width, height = self.geometry()
        self.window.set_default_size(width, height)
        self.window.set_size_request(width, height)
        return x, y, width, height

    def _lookup_xid(self):
        """从 GdkX11 表面取 X11 window id；失败返回 0。"""
        surface = self.window.get_surface()
        if surface is None:
            return 0
        try:
            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11
        except (ValueError, ImportError):
            return 0
        try:
            return GdkX11.X11Surface.get_xid(surface) or 0
        except Exception:                    # noqa: BLE001
            return 0

    def place(self):
        """把 dock 移到 geometry() 算出的位置。**返回 True 只代表读回校验通过。**

        两条路径：
          · OR 窗口 → `x11.move_resize()`（ctypes `XMoveResizeWindow`）
          · 受管退化 → `_NET_MOVERESIZE_WINDOW`

        **为什么不再用 `surface.move_resize`**：GTK4 对**已映射**的 surface，
        该方法会被 GTK 自己的布局/尺寸协商覆盖 —— 调用返回成功，**窗口不动**。
        PM 在真 `ming-wm` 会话里实测到过：`geometry()` 算出 `(0, 694, 1024, 74)`
        完全正确，`place()` 返回 `True`，但 `xwininfo` 显示窗口仍在 `y=0`
        （dock 渲染在屏幕顶部居中而不是底部）。**这是"报告成功但没生效"的
        静默失败**，所以本方法现在**必须读回校验**。

        失败语义（任一成立即返回 False，并记 warning）：
          · Xlib 调用失败 / 拿不到 xid
          · 调完 `get_geometry()` 读不回来（无法确认）
          · 读回的 (x, y) 与目标不一致（窗口没动）

        **宽度/高度不做严格相等校验**：GTK 会在 `size_request` 与实际分配之间
        留 ±1~2px 的协商余量，拿它当失败会造成假警报。位置才是本方法的职责。
        """
        x, y, width, height = self.geometry()
        if self._override_redirect and self._xid:
            if not x11_mod.move_resize(self._xid, x, y, width, height):
                _log("warning: dock place 失败（move_resize）xid=0x%08x 目标=(%d,%d)"
                     % (self._xid, x, y))
                return False
            got = x11_mod.get_geometry(self._xid)
            if got is None:
                _log("warning: dock place 无法读回几何（xid=0x%08x），"
                     "不能确认已到位" % self._xid)
                return False
            gx, gy = got[0], got[1]
            # ±2px 容差：边框/GTK 协商会让位置差 1~2px，不算失败。
            if abs(gx - x) > 2 or abs(gy - y) > 2:
                _log("warning: dock place 报成功但未到位：目标 (%d,%d) "
                     "实际 (%d,%d) xid=0x%08x"
                     % (x, y, gx, gy, self._xid))
                return False
            return True

        if self._xid:
            # 受管退化路径：只能**请求** WM 移动，读回的是相对 frame 的坐标，
            # 不能直接与屏幕坐标比对 —— 所以只校验"消息发出去了"，
            # 并在日志里写明这一层的证据强度。
            sent = x11_mod.send_moveresize(self._xid, x, y, width, height)
            if not sent:
                _log("warning: dock place 失败（_NET_MOVERESIZE_WINDOW 未发出）"
                     "xid=0x%08x" % self._xid)
            return sent

        _log("warning: dock place 失败：既没有 OR 也没有 xid")
        return False

    def _apply_strut(self):
        """受管退化路径下写 _NET_WM_STRUT_PARTIAL（契约 §1.4 hide_mode 硬约束）。

        OR 窗口不需要：WM 不 manage 它，也就不读它的 strut。
        hide_mode=never 时**常写**；intellihide/autohide 在隐藏时必须清零 ——
        本步骤不实现自动隐藏（见交付说明），所以这里只写"显示时"的值。
        """
        if not self._xid or self._display is None or self._lib is None:
            return False
        gx, gy, gw, gh = self.geometry()
        _, _, sw, sh = monitor_geometry()
        # 胶囊只占一段：strut 的区间收窄到它实际占用的范围，最大化窗口
        # 只需要让出这一段，而不是整条屏幕边。
        if self.position() in ("left", "right"):
            occupied = (gy, gy + gh - 1)
        else:
            occupied = (gx, gx + gw - 1)
        values = model.strut_values(self.position(), sw, sh, self._thickness(),
                                    occupied=occupied)
        return set_cardinal_array(
            self._display, self._lib, self._xid, NET_WM_STRUT_PARTIAL, values)

    def _clear_strut(self):
        """把 _NET_WM_STRUT_PARTIAL 清零（契约 §1.5 隐藏顺序的第一步）。

        契约 §1.5 第 180-181 行："隐藏必须同时把 strut 清零（0,0,0,0），且顺序为：
        先清 strut → 等 ming-wm 重算 → 再 unmap 窗口。反过来会留下 64 px 空白
        （真实 bug）。"
        OR 路径下不需要（WM 不 manage 它，也就不读它的 strut），返回 True 表示
        "无需清零即已满足"——**不是**失败。
        """
        if not self._xid or self._display is None or self._lib is None:
            return True
        if self._override_redirect:
            return True
        return set_cardinal_array(
            self._display, self._lib, self._xid, NET_WM_STRUT_PARTIAL,
            [0, 0, 0, 0])

    # -- 可见性（Shell1.SetDockVisible 的效果施加点，契约 §1.5）---------
    def set_visible(self, visible):
        """map / unmap dock 窗口。返回 True 表示窗口状态已按请求改变。

        ⚠ 这是**实际可见性**，不是用户意图：意图由 shell_model.DockVisibility
        保存（契约 §1.5："与'自动隐藏的当前瞬时可见性'是两件事"）。调用方
        （ShellApplication.apply_set_dock_visible）负责先过全屏抑制判定。

        隐藏顺序严格按契约 §1.5：
          ① 清 strut（_clear_strut）
          ② XFlush，让 ming-wm 收到 PropertyNotify 并重算 _NET_WORKAREA
          ③ 才 unmap 窗口（set_visible(False)）
        第②步的"等"是异步的：这里只能 flush 后立刻 unmap，**真正的时序正确性
        需要真 ming-wm + 真 X 才能验证**（见交付说明的"未验证"清单）。
        已知风险：WM 若在 unmap 之后才处理 PropertyNotify，会短暂出现
        "dock 没了但 workarea 还没恢复"的窗口 —— 方向是对的（不会留下空白），
        因为 strut 是先清的。
        """
        visible = bool(visible)
        if not visible:
            self._clear_strut()
            if self._display is not None and self._lib is not None:
                try:
                    self._lib.XFlush(self._display)
                except Exception:            # noqa: BLE001
                    pass
        try:
            self.window.set_visible(visible)
        except Exception as exc:             # noqa: BLE001 - 不能因此崩外壳
            _log("warning: dock set_visible(%s) 失败: %s" % (visible, exc))
            return False
        if visible:
            # 显示：先 map，再写 strut（隐藏顺序的反向 —— 先有窗口才有 strut
            # 的意义；写早了会在窗口未映射时短暂收缩 workarea）。
            # OR 路径不写：WM 不 manage OR 窗口，也就不读它的 strut
            # （与 _clear_strut 的提前返回同一口径，否则两条路径不对称）。
            self.place()
            if not self._override_redirect:
                self._apply_strut()
        return True

    # -- X 连接 -------------------------------------------------------
    def _open_display(self):
        """打开并缓存一个 X display（属性读取与事件订阅共用同一条连接）。"""
        if self._display is not None:
            return self._display
        self._lib = _xlib()
        if self._lib is None:
            return None
        try:
            self._display = self._lib.XOpenDisplay(None)
        except Exception:                    # noqa: BLE001
            self._display = None
        return self._display

    def _read_windows(self):
        """读 _NET_CLIENT_LIST → list[WindowInfo]；没有 X 时返回 []（只警告一次）。"""
        if self._open_display() is None:
            if not self._warned_no_x:
                self._warned_no_x = True
                _log("warning: 打不开 X display；dock 只显示固定项（无运行中窗口）")
            return []
        tools_xids = set()
        windows = read_windows(self._display, self._lib, tools_xids=tools_xids)
        self._tools_xids = tools_xids
        return windows

    def _read_active(self):
        """读 _NET_ACTIVE_WINDOW；没有 X 时返回 0。

        ⚠ 必须先 `_open_display()`：refresh() 里本函数**早于** _read_windows()
        被调用，如果这里不主动开连接，首次刷新会拿到 active_xid=0 —— 表现为
        "dock 起来了，但当前应用没高亮，点一下别的窗口才高亮"。
        """
        if self._open_display() is None:
            return 0
        return read_active_xid(self._display, self._lib)

    # -- 刷新 ---------------------------------------------------------
    def refresh(self):
        """读 X → 重建 items → 重绘。返回新的 items（便于测试/排障）。"""
        self._active_xid = self._read_active()
        if not self._entries_loaded:
            # 只在第一次刷新时扫盘（**不是**每次 PropertyNotify 都扫）：
            # XDG applications/ 可能有几百个 .desktop 文件，每次切窗口都重扫
            # 在 2 GB 地板上是可见的卡顿。新装应用后要重扫 → 见 reload_entries()。
            self._entries = read_desktop_entries()
            self._entries_loaded = True
        items = model.build_dock_items(
            self._pinned,
            self._read_windows(),
            self._entries,
            self._active_xid,
            settings=self.settings,
            show_trash=bool(self.settings.get("show_trash")),
        )
        self._items = items
        self._render(items)
        return items

    def reload_entries(self):
        """强制重扫 .desktop（新装/卸载应用后调用；Settings1 热更新用）。

        默认路径不重扫：dock 的刷新频率是"每次切窗口"，扫盘不能挂在那个路径上。
        """
        self._entries_loaded = False
        return self.refresh()

    def _render(self, items):
        """把 items 重绘进 box。布局参数全部来自 model.layout_items。"""
        self._clear_box()
        self._buttons = []
        x, y, width, height = self.geometry()
        available = model.dock_axis_extent(self.position(), width, height)
        slots, spacing, overflow = model.layout_items(
            len(items),
            self.icon_size(),
            self._token("space-2"),
            available,
            margin=self._token("space-3"),
            min_spacing=0,
        )
        if overflow:
            # 压缩到 min_spacing 仍放不下：从左边开始排（右侧裁掉），并记一行
            # 日志。真正的"更多"折叠由 build_dock_items 的 max_items 负责，
            # 这里是像素级兜底（用户把 icon_size 调到 96 时会发生）。
            _log("warning: dock 项放不下（%d 项 × %dpx > %dpx），从左侧排布"
                 % (len(items), self.icon_size(), available))
        # ⚠ 只消费 slot.size，**不**用 slot.start 做绝对定位：
        #   居中由 GTK 的 Box 自己算（halign CENTER），与 layout_items 的
        #   "居中留白均分"是同一结果；overflow 时 halign 改 START，也与
        #   layout_items 的 start=margin（从左边排、右侧裁掉）一致。
        #   用绝对定位反而会与 Box 的测量打架（GTK4 没有 set_position）。
        self.box.set_spacing(spacing)
        self.box.set_halign(Gtk.Align.START if overflow else Gtk.Align.CENTER)
        for item, slot in zip(items, slots):
            button = self._build_item(item, slot)
            self.box.append(button)
            self._buttons.append(button)
        return self._buttons

    def _build_item(self, item, slot):
        """一个 dock 项 = Gtk.Button(Overlay(图标, 角标, 指示点))。"""
        button = Gtk.Button()
        button.add_css_class("ming-dock-item")
        if item.active:
            button.add_css_class("ming-dock-item-active")
        if item.invalid:
            button.add_css_class("ming-dock-item-invalid")
        button.set_size_request(slot.size, slot.size)
        button.set_tooltip_text(self._tooltip(item))
        button.set_child(self._build_item_content(item))
        button.connect("clicked", self._on_item_clicked, item)
        self._attach_menu(button, item)
        self._attach_drag(button, item)
        return button

    @staticmethod
    def _tooltip(item):
        """tooltip 文案：应用名 +（可选）窗口数 / 失效说明。

        为什么用应用名而不是窗口标题：多窗口合并成一个图标后，标题会随
        当前窗口变来变去，tooltip 跟着闪。
        """
        name = item.name or item.app_id or item.key
        notes = []
        if item.overflow:
            notes.append("%d 个应用" % item.count)
        elif item.count > 1:
            notes.append("%d 个窗口" % item.count)
        if item.invalid:
            notes.append("已失效（.desktop 不存在）")
        if not notes:
            return name
        return "%s（%s）" % (name, "，".join(notes))

    def _build_item_content(self, item):
        overlay = Gtk.Overlay()
        overlay.set_child(make_icon(item.icon, self.icon_size()))
        badge = self._build_badge(item.badge)
        if badge is not None:
            overlay.add_overlay(badge)
        indicator = self._build_indicator(item)
        if indicator is not None:
            overlay.add_overlay(indicator)
        return overlay

    @staticmethod
    def _build_badge(text):
        """角标：`badge_text()` 非空才建控件（空串 → 不显示任何东西）。

        为什么"空就不建"而不是"建了再隐藏"：GTK 里 hidden 控件仍参与
        Overlay 的测量，会把图标挤出可用区域。少一个控件少一处布局歧义。
        """
        if not text:
            return None
        label = Gtk.Label(label=str(text))
        label.add_css_class("ming-dock-badge")
        label.set_halign(Gtk.Align.END)
        label.set_valign(Gtk.Align.START)
        return label

    def _build_indicator(self, item):
        """运行指示点：item.indicator == "none" 时不建（没有运行的就不画）。

        样式由 settings.dock.indicator_style 决定（dot/bar/underline/none，
        契约 §1.4）。模型只给"是否运行"的事实（item.indicator 是 on/none），
        具体形状是呈现层的事 —— 所以样式类在这里加。
        """
        if item.indicator == "none":
            return None
        style = self.settings.get("indicator_style", "dot")
        if style == "none":
            return None
        dot = Gtk.Box()
        dot.add_css_class("ming-dock-indicator")
        if style in ("bar", "underline"):
            dot.add_css_class("ming-dock-indicator-%s" % style)
        dot.set_halign(Gtk.Align.CENTER)
        dot.set_valign(Gtk.Align.END)
        return dot

    # -- 点击 ---------------------------------------------------------
    def _on_item_clicked(self, _button, item):
        """Gtk.Button clicked → 模型决策 → 分派。"""
        decision = model.decide_click(
            item,
            active_xid=self._active_xid,
            last_index=self._last_index.get(item.key, -1))
        if decision.action == model.ACTION_CYCLE and decision.cycle_index >= 0:
            # 记住循环位置，下次点同一个图标就切到**下一个**窗口。
            self._last_index[item.key] = decision.cycle_index
        return self.dispatch(decision)

    # -- 右键菜单 -----------------------------------------------------
    def _attach_menu(self, button, item):
        """给图标挂右键菜单。菜单内容完全由 model.menu_actions 决定。

        没有动作的项（"更多"折叠项）不挂菜单，避免弹出一个空菜单。
        """
        actions = model.menu_actions(item)
        if not actions:
            return
        menu = Gio.Menu()
        for action in actions:
            menu.append(MENU_LABELS.get(action, action),
                        "dock.%s" % action)
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(button)
        popover.set_has_arrow(False)
        button._dock_popover = popover
        gesture = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        gesture.connect("pressed", self._on_right_click, item, popover)
        button.add_controller(gesture)

    def _on_right_click(self, _gesture, _n, x, y, item, popover):
        """右键按下：弹出菜单，并把这次的目标记下来供动作回调读取。"""
        self._menu_target = item
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        popover.popup()

    def _on_menu_action(self, _action, _param, name):
        """菜单动作分派。目标是弹出菜单时记下的那个图标。"""
        item = getattr(self, "_menu_target", None)
        if item is None:
            return
        if name == model.MENU_PIN:
            self._pinned = model.pin_item(self._pinned, item)
            self._persist_pinned()
        elif name == model.MENU_UNPIN:
            self._pinned = model.unpin_item(self._pinned, item.app_id)
            self._persist_pinned()
        elif name in (model.MENU_NEW_WINDOW, model.MENU_OPEN_TRASH):
            launch_argv(item.exec_argv)
            return
        elif name == model.MENU_CLOSE_ALL:
            for xid in list(item.xids):
                send_close_window(xid, display=self._display, lib=self._lib)
        self.refresh()

    def _persist_pinned(self):
        """把固定列表写回 settings.json 的 dock.pinned。

        写失败只记日志，不打断交互：内存里的顺序已经改了，下次启动会
        回到上次成功写入的状态，这是可以接受的降级。
        """
        try:
            from .dock_settings27 import write_dock_option
            write_dock_option("pinned", [app_id for app_id, _ in self._pinned])
        except Exception as exc:             # noqa: BLE001
            _log("warning: 固定列表写回失败: %s" % exc)

    # -- 拖动排序 -----------------------------------------------------
    def _attach_drag(self, button, item):
        """固定项可以拖动重排。运行区的图标没有固定顺序，不参与拖动。"""
        if not item.pinned:
            return
        source = Gtk.DragSource()
        source.set_actions(Gdk.DragAction.MOVE)
        source.connect("prepare", self._on_drag_prepare, item)
        source.connect("drag-end", self._end_drag_pin)
        button.add_controller(source)
        # GObject 只在这里用到，不放模块顶部：测试用的假 gi 没有这个模块，
        # 放顶部会让整份呈现层测试无法导入。真 GTK 环境里它一定存在；
        # 假环境里拖动不可用，跳过即可，不影响其余接线。
        try:
            from gi.repository import GObject
        except ImportError:
            return
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        target.connect("accept", lambda *_: self._drag_pin is not None)
        target.connect("drop", self._on_drop, item)
        button.add_controller(target)

    def _on_drag_prepare(self, _source, _x, _y, item):
        """仅本次本地拖动有效，不向其他应用发送应用 ID。"""
        self._drag_pin = (item.app_id, uuid4().hex)
        return Gdk.ContentProvider.new_for_value(self._drag_pin[1])

    def _end_drag_pin(self, *_):
        self._drag_pin = None

    def _on_drop(self, _target, value, _x, _y, item):
        """放下：把被拖的固定项插到目标位置，写回并重绘。"""
        if not self._drag_pin or value != self._drag_pin[1]:
            return False
        moved = self._drag_pin[0]
        self._drag_pin = None
        if moved == item.app_id or moved not in dict(self._pinned):
            return False
        self._pinned = model.reorder_pinned(self._pinned, moved, item.app_id)
        self._persist_pinned()
        self.refresh()
        return True

    # -- 点击 ---------------------------------------------------------
    def dispatch(self, decision):
        """按 ClickDecision.action 分派 —— **四路，不做任何额外判断**。

        ACTION_LAUNCH   → 用 exec_argv 启动
        ACTION_ACTIVATE → _NET_ACTIVE_WINDOW（decision.window 是唯一那个窗口）
        ACTION_CYCLE    → 同上（decision.window 是下一个窗口）
        ACTION_NONE     → 什么都不做（失效固定项 / 没有 exec 的项）

        返回实际执行的动作（便于测试与排障；ACTION_NONE 表示忽略）。
        """
        if decision is None:
            return model.ACTION_NONE
        action = decision.action
        if action == model.ACTION_LAUNCH:
            if decision.reason == "overflow":
                self._popup_overflow(decision.item_key)
                return action
            launch_argv(decision.exec_argv)
            return action
        if action in (model.ACTION_ACTIVATE, model.ACTION_CYCLE):
            # ACTIVATE 与 CYCLE 的动作**完全一样**（都是"把 decision.window
            # 拿到前面"）—— 区别只在 window 怎么选（模型的事）。所以合并处理，
            # 不写两份可能漂移的代码。
            send_active_window(decision.window,
                               display=self._display, lib=self._lib)
            return action
        return model.ACTION_NONE

    def _popup_overflow(self, key):
        """弹出"更多"里被折叠的应用列表。点其中一项就按普通图标的规则处理。

        没有被折叠的内容时不弹（空菜单比没有菜单更让人困惑）。
        """
        item = next((i for i in self._items if i.key == key and i.overflow), None)
        if item is None or not item.folded:
            return
        menu = Gio.Menu()
        for index, folded in enumerate(item.folded):
            menu.append(folded.name or folded.app_id,
                        "dock.open-folded(%d)" % index)
        button = next((b for b, i in zip(self._buttons, self._items)
                       if i.key == key), None)
        if button is None:
            return
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(button)
        popover.set_has_arrow(False)
        self._overflow_items = list(item.folded)
        self._overflow_popover = popover
        popover.popup()

    def _on_open_folded(self, _action, param):
        """"更多"列表里点了一项：按普通图标的点击规则处理。"""
        index = param.get_int32() if param is not None else -1
        folded = getattr(self, "_overflow_items", [])
        if not 0 <= index < len(folded):
            return
        popover = getattr(self, "_overflow_popover", None)
        if popover is not None:
            popover.popdown()
        self._on_item_clicked(None, folded[index])

    # -- PropertyNotify 订阅 ------------------------------------------
    def subscribe(self):
        """订阅 root 的 _NET_CLIENT_LIST / _NET_ACTIVE_WINDOW 变化。

        为什么用 XSelectInput 自己排空事件，而不是 Gdk 的事件过滤器：
        GTK4 删掉了 widget 的 event 信号与 Gdk 事件过滤器，X11 下能拿到 root
        的 PropertyNotify 的唯一办法就是直接对 root XSelectInput，再把 X 连接
        的 fd 挂到 GLib 主循环上自己 XNextEvent 排空（本函数 + _on_x_events）。

        失败不致命：没有 X / 没有 Xlib 时返回 False，dock 仍然可用（只显示
        固定项），只是不会自动刷新。所以这里**不抛**。
        """
        if self._open_display() is None:
            _log("warning: 无法订阅 root 属性变化（dock 不会自动刷新）")
            return False
        try:
            root = self._lib.XDefaultRootWindow(self._display)
            if not root:
                return False
            # PropertyChangeMask 是唯一能收到 root 属性变化的掩码。
            self._lib.XSelectInput(self._display, root, _PROPERTY_CHANGE_MASK)
            self._lib.XFlush(self._display)
            self._tools_name_atom = _intern(self._display, self._lib, NET_WM_NAME)
            self._watched_atoms = {
                atom for atom in (
                    _intern(self._display, self._lib, NET_CLIENT_LIST),
                    _intern(self._display, self._lib, NET_ACTIVE_WINDOW),
                ) if atom
            }
            fd = self._lib.XConnectionNumber(self._display)
            if fd < 0:
                return False
            self._event_source = GLib.io_add_watch(
                fd, GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN,
                self._on_x_events)
            return True
        except Exception as exc:             # noqa: BLE001 - 绝不崩外壳
            _log("warning: 订阅 root 属性变化失败: %s" % exc)
            return False

    def _on_x_events(self, fd, condition):
        """X 连接可读：排空事件，监听根属性和 Ming 工具窗口的切页。

        为什么排空全部事件而不是只看第一个：X 连接上还可能有本窗口的
        ConfigureNotify / Expose 等；只读一个会让它们堆在队列里，下一次可读
        时又触发一遍，形成"事件饥饿"。排空是标准做法。
        """
        changed = False
        try:
            while self._lib.XPending(self._display):
                event = x11_mod.XEvent()
                self._lib.XNextEvent(self._display, ctypes.byref(event))
                prop = ctypes.cast(
                    ctypes.byref(event), ctypes.POINTER(XPropertyEvent)
                ).contents
                if prop.type != _PROPERTY_NOTIFY:
                    continue
                if prop.atom in self._watched_atoms or (
                        prop.atom == self._tools_name_atom and prop.window in self._tools_xids):
                    changed = True
        except Exception as exc:             # noqa: BLE001
            _log("warning: 读 X 事件失败，停止订阅: %s" % exc)
            return GLib.SOURCE_REMOVE
        if changed:
            self._schedule_refresh()
        return GLib.SOURCE_CONTINUE

    def _schedule_refresh(self):
        """合并同一轮里的多个属性变化，只重绘一次。

        一次"切窗口"会连发好几条 PropertyNotify（_NET_ACTIVE_WINDOW、
        _NET_WM_STATE_FOCUSED…）。逐条重绘会把 dock 的图标重建 N 次，
        在 2 GB 地板上是可见的卡顿 —— 所以用 idle 合并。
        """
        if self._refresh_pending:
            return False
        self._refresh_pending = True
        GLib.idle_add(self._flush_refresh)
        return True

    def _flush_refresh(self):
        self._refresh_pending = False
        try:
            self.refresh()
        except Exception as exc:             # noqa: BLE001 - 刷新失败不能崩
            _log("warning: dock 刷新失败: %s" % exc)
        return GLib.SOURCE_REMOVE          # False = 不重复

    # -- 生命周期 -----------------------------------------------------
    def present(self):
        """realize → 设 OR → 设窗口类型 → map → 定位 → 首次刷新 → 订阅。"""
        # 顺序不能变：X11 只在 **map 时** 读 override_redirect（x11.py 的
        # set_override_redirect 注释与 notifications.py 的时序都是这个结论）。
        self.window.realize()
        self._xid = self._lookup_xid()
        if self._xid:
            self._override_redirect = bool(
                x11_mod.set_override_redirect(self._xid))
            if self._override_redirect:
                # 合成器/调试工具会读 window type（契约 §5.3 要求 DOCK）。
                x11_mod.set_window_type(self._xid, WINDOW_TYPE_DOCK)
            else:
                # 退化：没有 Xlib / 不是 X11 会话 → WM 会 manage 这个窗口。
                self.window.set_decorated(False)
                _log("warning: override-redirect 失败（xid=%d），退化为受管窗口："
                     "set_decorated(False) + _NET_WM_STRUT_PARTIAL"
                     % self._xid)
                self._open_display()
                self._apply_strut()
        else:
            # 拿不到 xid（非 X11 后端，例如 Wayland 或纯 offscreen）：
            # dock 仍然出现，但没有 OR、没有 strut —— 如实记日志。
            self.window.set_decorated(False)
            _log("warning: 拿不到 X11 xid；dock 退化为普通无边框窗口")

        self.window.present()
        self.place()
        self.refresh()
        self.subscribe()
        return True

    def stop(self):
        """撤订阅 + 关 X 连接（do_shutdown 调用）。任何一步失败都不抛。"""
        if self._event_source is not None:
            try:
                GLib.source_remove(self._event_source)
            except Exception:                # noqa: BLE001 - 源可能已销毁
                pass
            self._event_source = None
        if self._display is not None and self._lib is not None:
            try:
                self._lib.XCloseDisplay(self._display)
            except Exception:                # noqa: BLE001
                pass
        self._display = None
        self._watched_atoms = set()
        self._tools_xids.clear()
        self._tools_name_atom = 0
        return True

    # -- 供验收/排障读取 ----------------------------------------------
    @property
    def items(self):
        """最近一次刷新得到的 items（避免测试去猜控件状态）。"""
        return self._items

    @property
    def override_redirect(self):
        return self._override_redirect
