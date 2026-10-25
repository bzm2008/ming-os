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
