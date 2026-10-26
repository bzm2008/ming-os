# 职责：直发 X11 客户端消息的极简封装（**不依赖 GTK / PyGObject**）。
#       目前只需要一件事：把顶层窗口移到 (0,0) —— 即 _NET_MOVERESIZE_WINDOW。
#       拆成独立模块有两个好处：
#         ① 纯 ctypes，可在没有 GTK 的机器上单测（macOS 上也能跑位掩码用例）
#         ② 后续 dock/OSD 要发别的 EWMH 消息时，有一个统一的落点
# 契约：docs/design/ming-desktop-ewmh-matrix.md（§1 边界：shell 不写 root 的
#       _NET_* 属性，但**可以**发客户端消息请求 WM 动作）
#       EWMH 规范 §_NET_MOVERESIZE_WINDOW
# 状态：M3 第 1 步（只有 moveresize）
# 负责人：ming-shell（桌面外壳）
#
# 为什么不用 xdotool：它是外部进程依赖，目标系统上不一定装；而且调用外部
# 进程定位窗口会引入时序竞态（窗口可能还没 realize）。这里直接用 Xlib。
import ctypes
import ctypes.util

# X11 常量（只列用到的）。
CLIENT_MESSAGE = 33
SUBSTRUCTURE_NOTIFY_MASK = 1 << 19
SUBSTRUCTURE_REDIRECT_MASK = 1 << 20

# EWMH gravity（ICCCM WM_SIZE_HINTS 的 gravity 值）。
GRAVITY_NORTH_WEST = 1
GRAVITY_STATIC = 10

# _NET_MOVERESIZE_WINDOW 的 source indication（EWMH）。
SOURCE_APPLICATION = 1
SOURCE_PAGER = 2

# XChangeWindowAttributes 的 value-mask 位（X11 协议固定值）。
# 通知气泡要 override-redirect：WM 完全不参与（不 reparent、不加框、不抢焦点）。
# ⚠ 必须**在 map 之前**设置 —— X11 里 override_redirect 只影响后续的 map。
CW_OVERRIDE_REDIRECT = 1 << 9

# XChangeProperty 的 format / mode / XA_ATOM（X11 协议固定值）。
PROP_MODE_REPLACE = 0
XA_ATOM = 4

# 通知气泡的窗口类型（EWMH §_NET_WM_WINDOW_TYPE_NOTIFICATION）。
WINDOW_TYPE_NOTIFICATION = "_NET_WM_WINDOW_TYPE_NOTIFICATION"
NET_WM_WINDOW_TYPE = "_NET_WM_WINDOW_TYPE"


def moveresize_flags(gravity=GRAVITY_NORTH_WEST, source=SOURCE_APPLICATION,
                     set_x=True, set_y=True, set_w=False, set_h=False):
    """构造 _NET_MOVERESIZE_WINDOW 的 data.l[0] 位掩码。

    EWMH 定义：
      bits 0-7   : gravity
      bits 8-11  : source indication（1=application, 2=pager）
      bits 12-15 : 哪些字段有效 —— bit12=X, bit13=Y, bit14=W, bit15=H
    """
    flags = (gravity & 0xFF) | ((source & 0x0F) << 8)
    if set_x:
        flags |= 1 << 12
    if set_y:
        flags |= 1 << 13
    if set_w:
        flags |= 1 << 14
    if set_h:
        flags |= 1 << 15
    return flags


class XClientMessageEvent(ctypes.Structure):
    """XClientMessageEvent（64 位下 96 字节）。

    int type(4+pad4) / ulong serial(8) / Bool send_event(4+pad4) /
    Display*(8) / Window(8) / Atom(8) / int format(4+pad4) / long data[5](40)
    """

    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("l0", ctypes.c_long),
        ("l1", ctypes.c_long),
        ("l2", ctypes.c_long),
        ("l3", ctypes.c_long),
        ("l4", ctypes.c_long),
    ]


class XEvent(ctypes.Union):
    """XEvent 是 192 字节的 union（24 个 long）。"""

    _fields_ = [
        ("xclient", XClientMessageEvent),
        ("pad", ctypes.c_long * 24),
    ]


def _load_xlib():
    name = ctypes.util.find_library("X11")
    if not name:
        return None
    try:
        lib = ctypes.CDLL(name)
    except OSError:
        return None
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XInternAtom.restype = ctypes.c_ulong
    lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    lib.XDefaultRootWindow.restype = ctypes.c_ulong
    lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    lib.XSendEvent.restype = ctypes.c_int
    lib.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                               ctypes.c_long, ctypes.POINTER(XEvent)]
    lib.XFlush.argtypes = [ctypes.c_void_p]
    lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    return lib


# --- override-redirect 与窗口类型（通知气泡用；gtk4 的 Python 绑定没有暴露
#     override_redirect，只能直发 Xlib）------------------------------------
class XSetWindowAttributes(ctypes.Structure):
    """XSetWindowAttributes（Xlib.h）。这里只用到 override_redirect 字段，
    但必须给全字段以保证结构体大小/偏移正确（C 侧是 15 个字段）。"""

    _fields_ = [
        ("background_pixmap", ctypes.c_ulong),
        ("background_pixel", ctypes.c_ulong),
        ("border_pixmap", ctypes.c_ulong),
        ("border_pixel", ctypes.c_ulong),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("cursor", ctypes.c_ulong),
    ]


def _load_xlib_extra(lib):
    """补上只有通知窗口需要的三个函数原型（失败就返回 False，不抛）。"""
    try:
        lib.XChangeWindowAttributes.restype = ctypes.c_int
        lib.XChangeWindowAttributes.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.POINTER(XSetWindowAttributes)]
        lib.XChangeProperty.restype = ctypes.c_int
        lib.XChangeProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        lib.XRaiseWindow.restype = ctypes.c_int
        lib.XRaiseWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    except AttributeError:
        return False
    return True


def set_override_redirect(xid):
    """把已创建但**尚未 map** 的窗口设成 override-redirect。

    返回 True 表示 Xlib 接受了请求。X11 协议规定 override_redirect 只在
    map 时被读取，所以本函数必须在窗口 map 之前调用 —— 调用方（notifications.py）
    的时序是：realize → set_override_redirect → set_window_type → present。

    为什么要 OR：契约 §6.2 要求通知"不得改变焦点、_NET_ACTIVE_WINDOW 或工作区"。
    受管窗口一定会被 ming-wm 走 manage 路径（focus 策略/栈序/工作区），
    override-redirect 是唯一能让 WM 彻底不管的做法（WM 侧 wm.c:770 也明确
    跳过 override_redirect 窗口）。
    """
    if not xid:
        return False
    lib = _load_xlib()
    if lib is None or not _load_xlib_extra(lib):
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        attributes = XSetWindowAttributes()
        # 只把 override_redirect 置 1；其余字段由 mask 决定不参与。
        attributes.override_redirect = 1
        result = lib.XChangeWindowAttributes(
            display, xid, CW_OVERRIDE_REDIRECT, ctypes.byref(attributes))
        lib.XFlush(display)
        return result != 0
    except Exception:                       # noqa: BLE001 - 绝不让外壳崩
        return False
    finally:
        lib.XCloseDisplay(display)


def set_window_type(xid, type_name=WINDOW_TYPE_NOTIFICATION):
    """设置 _NET_WM_WINDOW_TYPE（ATOM 数组，单个元素）。

    override-redirect 窗口不会被 WM 读类型，但合成器（ming-wm 的 composite.c）
    与调试工具会读，且契约 §6.2 明确要求通知以
    `_NET_WM_WINDOW_TYPE_NOTIFICATION` 绘制。所以两个都设。
    """
    if not xid or not type_name:
        return False
    lib = _load_xlib()
    if lib is None or not _load_xlib_extra(lib):
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        property_atom = lib.XInternAtom(display, NET_WM_WINDOW_TYPE.encode(), 0)
        value_atom = lib.XInternAtom(display, type_name.encode(), 0)
        if not property_atom or not value_atom:
            return False
        value = ctypes.c_ulong(value_atom)
        result = lib.XChangeProperty(
            display, xid, property_atom, XA_ATOM, 32, PROP_MODE_REPLACE,
            ctypes.byref(value), 1)
        lib.XFlush(display)
        return result != 0
    except Exception:                       # noqa: BLE001
        return False
    finally:
        lib.XCloseDisplay(display)


def raise_window(xid):
    """把窗口提到栈顶（通知堆叠顺序由 SHELL 决定，见 EWMH §4.11）。"""
    if not xid:
        return False
    lib = _load_xlib()
    if lib is None or not _load_xlib_extra(lib):
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        lib.XRaiseWindow(display, xid)
        lib.XFlush(display)
        return True
    except Exception:                       # noqa: BLE001
        return False
    finally:
        lib.XCloseDisplay(display)


def send_moveresize(xid, x, y, width=None, height=None,
                    gravity=GRAVITY_NORTH_WEST):
    """请求 WM 把窗口 xid 移到 (x,y)（可选同时改宽高）。

    返回 True 表示消息已发出（不代表 WM 一定照做 —— WM 可以拒绝）。
    任何一步失败都返回 False，绝不抛异常：定位失败不应该让外壳崩掉。
    """
    if not xid:
        return False
    lib = _load_xlib()
    if lib is None:
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        atom = lib.XInternAtom(display, b"_NET_MOVERESIZE_WINDOW", 0)
        if not atom:
            return False
        root = lib.XDefaultRootWindow(display)
        if not root:
            return False
        flags = moveresize_flags(
            gravity=gravity,
            source=SOURCE_APPLICATION,
            set_x=True, set_y=True,
            set_w=width is not None, set_h=height is not None,
        )
        event = XEvent()
        event.xclient.type = CLIENT_MESSAGE
        event.xclient.serial = 0
        event.xclient.send_event = 1            # True
        event.xclient.display = display
        event.xclient.window = xid
        event.xclient.message_type = atom
        event.xclient.format = 32
        event.xclient.l0 = flags
        event.xclient.l1 = int(x)
        event.xclient.l2 = int(y)
        event.xclient.l3 = int(width) if width is not None else 0
        event.xclient.l4 = int(height) if height is not None else 0
        sent = lib.XSendEvent(
            display, root, 0,
            SUBSTRUCTURE_REDIRECT_MASK | SUBSTRUCTURE_NOTIFY_MASK,
            ctypes.byref(event))
        lib.XFlush(display)
        return bool(sent)
    finally:
        lib.XCloseDisplay(display)
