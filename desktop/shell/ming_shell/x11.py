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
        with _XErrorTrap(lib, display) as trap:
            result = lib.XChangeWindowAttributes(
                display, xid, CW_OVERRIDE_REDIRECT, ctypes.byref(attributes))
            lib.XFlush(display)
        return result != 0 and not trap.errors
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
        with _XErrorTrap(lib, display) as trap:
            result = lib.XChangeProperty(
                display, xid, property_atom, XA_ATOM, 32, PROP_MODE_REPLACE,
                ctypes.byref(value), 1)
            lib.XFlush(display)
        return result != 0 and not trap.errors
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
        with _XErrorTrap(lib, display) as trap:
            lib.XRaiseWindow(display, xid)
            lib.XFlush(display)
        return not trap.errors
    except Exception:                       # noqa: BLE001
        return False
    finally:
        lib.XCloseDisplay(display)


def _load_xlib_move(lib):
    """补上移动/读几何需要的两个函数原型（失败返回 False，不抛）。

    ⚠ **必须声明 argtypes**：`XMoveResizeWindow` 的第一个参数是 `Display*`
    （64 位指针）。不声明的话 ctypes 按默认 C int（32 位）传，指针被截断成
    野指针 → **段错误而不是异常**。本文件里 `XChangeProperty` / `XCloseDisplay`
    都踩过同一个坑（见 `write_cardinal_array` 的注释）。
    """
    try:
        lib.XMoveResizeWindow.restype = ctypes.c_int
        lib.XMoveResizeWindow.argtypes = [
            ctypes.c_void_p,   # Display*
            ctypes.c_ulong,    # Window
            ctypes.c_int,      # x
            ctypes.c_int,      # y
            ctypes.c_uint,     # width
            ctypes.c_uint,     # height
        ]
        lib.XGetGeometry.restype = ctypes.c_int
        lib.XGetGeometry.argtypes = [
            ctypes.c_void_p,                 # Display*
            ctypes.c_ulong,                  # Drawable
            ctypes.POINTER(ctypes.c_ulong),  # Window *root_return
            ctypes.POINTER(ctypes.c_int),    # int *x_return
            ctypes.POINTER(ctypes.c_int),    # int *y_return
            ctypes.POINTER(ctypes.c_uint),   # unsigned int *width_return
            ctypes.POINTER(ctypes.c_uint),   # unsigned int *height_return
            ctypes.POINTER(ctypes.c_uint),   # unsigned int *border_width_return
            ctypes.POINTER(ctypes.c_uint),   # unsigned int *depth_return
        ]
    except AttributeError:
        return False
    return True


# --- X 错误陷阱 -------------------------------------------------------------
# 为什么必须有：Xlib 的**默认**错误处理器收到任何协议错误（BadWindow /
# BadDrawable …）都会打印 "X Error of failed request" 然后 `exit(1)`。
# 本模块的函数拿调用方给的 xid 直发请求；窗口在"取 xid"与"发请求"之间
# 被销毁（真实竞态），或者测试给了假 xid，**整个进程就被 Xlib 杀掉** ——
# `except Exception` 拦不住，因为根本不是 Python 异常。
# 实际症状：gate 在 Xvfb 下跑 shell 测试时进程以
# `BadWindow (X_ConfigureWindow)` 退出（XMoveResizeWindow 对不存在的窗口）。
#
# 做法：请求前装一个临时处理器，结束时 `XSync` 把服务器的错误全部收回来，
# 再恢复原处理器。错误只记录不退出；**只截本连接的错误**，别的连接
# （例如 GDK 自己的）原样转交给先前的处理器，不吞别人的错。


class XErrorEvent(ctypes.Structure):
    """XErrorEvent（Xlib.h）。"""

    _fields_ = [
        ("type", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("resourceid", ctypes.c_ulong),
        ("serial", ctypes.c_ulong),
        ("error_code", ctypes.c_ubyte),
        ("request_code", ctypes.c_ubyte),
        ("minor_code", ctypes.c_ubyte),
    ]


X_ERROR_HANDLER = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(XErrorEvent))


class _XErrorTrap(object):
    """`with _XErrorTrap(lib, display) as trap:` —— 退出时 `trap.errors` 为
    本连接收到的 `(error_code, request_code, resourceid)` 列表。

    缺 `XSetErrorHandler` / `XSync`（测试替身）时退化为空操作，`errors` 恒空。
    """

    def __init__(self, lib, display):
        self.lib = lib
        self.display = display
        self.errors = []
        self._previous = None
        self._installed = False
        self._callback = X_ERROR_HANDLER(self._handle)   # 必须持有引用防 GC

    def _handle(self, display, event):
        try:
            if display == self.display:
                ev = event.contents
                self.errors.append(
                    (int(ev.error_code), int(ev.request_code),
                     int(ev.resourceid)))
                return 0
            if self._previous:
                return X_ERROR_HANDLER(self._previous)(display, event)
        except Exception:                   # noqa: BLE001 - 回调里绝不抛
            pass
        return 0

    def __enter__(self):
        try:
            self.lib.XSetErrorHandler.restype = ctypes.c_void_p
            self.lib.XSetErrorHandler.argtypes = [X_ERROR_HANDLER]
            self.lib.XSync.restype = ctypes.c_int
            self.lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
            self._previous = self.lib.XSetErrorHandler(self._callback)
            self._installed = True
        except (AttributeError, TypeError, ctypes.ArgumentError):
            self._installed = False
        return self

    def __exit__(self, exc_type, exc, tb):
        if not self._installed:
            return False
        try:
            # 把本连接上所有未决请求的错误收回来（仍在本处理器作用下）。
            self.lib.XSync(self.display, 0)
        except Exception:                   # noqa: BLE001
            self.errors.append((-1, -1, 0))
        finally:
            try:
                self.lib.XSetErrorHandler.argtypes = [ctypes.c_void_p]
                self.lib.XSetErrorHandler(self._previous)
            finally:
                self.lib.XSetErrorHandler.argtypes = [X_ERROR_HANDLER]
        return False


def move_resize(xid, x, y, width, height):
    """用 `XMoveResizeWindow` 直接把窗口搬到 (x, y) 并改成 width×height。

    **为什么不走 `surface.move_resize`**：GTK4 对**已映射**的 surface，
    `move_resize` 会被 GTK 自己的布局/尺寸协商覆盖 —— 调用返回成功，
    **窗口不动**。PM 在真 `ming-wm` 会话里实测到过这个静默失败
    （dock 算出的 y=694 正确，但窗口仍在 y=0）。

    `XMoveResizeWindow` 直接发 X11 请求，绕开 GTK 的协商。

    返回 True 只表示 Xlib 接受了这次调用 —— **是否真的动了要用
    `get_geometry()` 读回确认**（调用方有责任校验，不要拿 True 当"已到位"）。
    """
    if not xid:
        return False
    try:
        x = int(x)
        y = int(y)
        width = int(width)
        height = int(height)
    except (TypeError, ValueError):
        return False
    if width <= 0 or height <= 0:
        return False
    lib = _load_xlib()
    if lib is None or not _load_xlib_move(lib):
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        with _XErrorTrap(lib, display) as trap:
            lib.XMoveResizeWindow(display, xid, x, y, width, height)
            lib.XFlush(display)
        return not trap.errors              # BadWindow 等 → False，不再杀进程
    except Exception:                       # noqa: BLE001 - 绝不让外壳崩
        return False
    finally:
        try:
            lib.XCloseDisplay(display)
        except Exception:                   # noqa: BLE001
            pass


def get_geometry(xid):
    """读回窗口**相对其父窗口**的真实几何 `(x, y, width, height)`。

    失败（拿不到 xid / 没有 Xlib / 调用失败）返回 `None` —— 调用方必须把
    `None` 当成"**无法确认**"而不是"没问题"。

    对 override-redirect 的顶层窗口，父窗口就是 root，所以返回值即屏幕坐标。
    受管窗口的父窗口是 WM 的 frame，此时返回值相对 frame —— 需要绝对坐标的
    调用方应自己做坐标转换（或改用 `_NET_FRAME_EXTENTS` 补偿）。
    """
    if not xid:
        return None
    lib = _load_xlib()
    if lib is None or not _load_xlib_move(lib):
        return None
    display = lib.XOpenDisplay(None)
    if not display:
        return None
    try:
        root = ctypes.c_ulong(0)
        gx = ctypes.c_int(0)
        gy = ctypes.c_int(0)
        gw = ctypes.c_uint(0)
        gh = ctypes.c_uint(0)
        border = ctypes.c_uint(0)
        depth = ctypes.c_uint(0)
        with _XErrorTrap(lib, display) as trap:
            ok = lib.XGetGeometry(
                display, xid,
                ctypes.byref(root), ctypes.byref(gx), ctypes.byref(gy),
                ctypes.byref(gw), ctypes.byref(gh),
                ctypes.byref(border), ctypes.byref(depth))
        if not ok or trap.errors:           # BadDrawable → None（"无法确认"）
            return None
        return (int(gx.value), int(gy.value), int(gw.value), int(gh.value))
    except Exception:                       # noqa: BLE001
        return None
    finally:
        try:
            lib.XCloseDisplay(display)
        except Exception:                   # noqa: BLE001
            pass


def write_cardinal_array(xid, name, values):
    """把一组 32 位整数写成窗口的 CARDINAL 数组属性。返回 True 表示 Xlib 接受了。

    用途：`_NET_WM_STRUT_PARTIAL`（顶栏 / dock 保留屏幕边缘用）。

    **为什么放在这里而不是各模块各写一份**：dock 与顶栏都要写同一个属性、同一套
    `(c_ulong * n)` 编组与 `XChangeProperty` 参数。两处各写一份的话，一处改格式
    另一处不同步，症状是"一个保留了边缘，另一个没保留"——而且不会报错。

    **只在受管窗口上有意义**：override-redirect 窗口 WM 不 manage，也就不读它的
    strut。调用方自己保证 xid 是受管窗口。

    **为什么不复用一条长连接**：该属性只在变化时写一次（realize / 尺寸变 /
    收起展开），不是热路径；每次开合一条连接，好过让调用方持有一条可能失效的
    （X server 重启、显示器热插拔）长连接 —— 与同文件
    `set_override_redirect` / `raise_window` 的做法一致。

    任何一步失败都返回 False，绝不抛：写不上 strut 只是"窗口可能被盖住"，
    不该让外壳崩掉。
    """
    if not xid or not name:
        return False
    try:
        values = [int(v) & 0xFFFFFFFF for v in values]
    except (TypeError, ValueError):
        return False
    count = len(values)
    if count <= 0:
        return False
    lib = _load_xlib()
    if lib is None:
        return False
    # ⚠ **必须**先补原型：`XChangeProperty` 的 argtypes 声明在
    # `_load_xlib_extra` 里，而 `_load_xlib` 只声明了另一个子集。
    # 不调这一步，ctypes 会把 `display`（64 位指针）按默认的 C int（32 位）传，
    # 指针被截断成野指针 → **段错误**（本机实测 rc=139）。
    # 这个坑只在 64 位 + ASLR 下暴露，Mac 上跑不到。
    if not _load_xlib_extra(lib):
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        atom = lib.XInternAtom(display, name.encode("utf-8"), 0)
        if not atom:
            return False
        array = (ctypes.c_ulong * count)(*values)
        # format=32 时 Xlib 按 long 逐元素读；64 位机上每个 long 只低 32 位有效，
        # 所以上面统一 `& 0xFFFFFFFF`，与 `_read_property` 的读侧对称。
        with _XErrorTrap(lib, display) as trap:
            result = lib.XChangeProperty(
                display, xid, atom, XA_CARDINAL, 32, PROP_MODE_REPLACE,
                ctypes.byref(array), count)
            lib.XFlush(display)
        return bool(result) and not trap.errors
    except Exception:                       # noqa: BLE001 - 绝不让外壳崩
        return False
    finally:
        try:
            lib.XCloseDisplay(display)
        except Exception:                   # noqa: BLE001
            pass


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


# ---------------------------------------------------------------------------
# root 属性读取 + `_NET_SHOWING_DESKTOP` 客户端消息（M3 第 3 步）
# ---------------------------------------------------------------------------
# 职责：给 `ShowDesktop()` 补上"能力探测"与"真的发一条消息"两块。
#
# --- 能力探测为什么读 `_NET_SUPPORTED`，而不是"属性存在" ---
#
# EWMH 规定 WM 用 `_NET_SUPPORTED` 声明它**实现了**哪些提示；root 上某个属性
# 是否存在只说明"WM 写过它一次"（多数 WM 启动即写 0），混淆了"能力"与"状态"。
# 更糟的是存在"写属性但不处理 ClientMessage"的 WM —— 探测属性存在性会让
# SHELL 认为可用，用户点了却毫无反应（正是任务书禁止的"假成功"）。
# 所以探测源只有一个：`_NET_SUPPORTED` 里有没有 `_NET_SHOWING_DESKTOP`
# （ming-wm 在 ewmh.c:116 早已列进去）。
#
# --- 状态为什么仍然读 root 属性 ---
#
# 契约 §1.4 第 159 行："状态以 `_NET_SHOWING_DESKTOP` 为唯一真相"，且**不要**
# 新增 ShowDesktopChanged 信号。所以 SHELL 每次切换前读一次 root 属性拿"当前
# 状态"，再发"显式设置"的客户端消息（ming-wm 的
# ming_showing_desktop_parse_request() 只认 0/1，不认取反）。
NET_SUPPORTED = "_NET_SUPPORTED"
NET_SHOWING_DESKTOP = "_NET_SHOWING_DESKTOP"
ANY_PROPERTY_TYPE = 0
XA_CARDINAL = 6

# 一次最多读多少项（`_NET_SUPPORTED` 在真机上约 60–120 个原子，4096 足够）。
_PROPERTY_MAX_ITEMS = 4096


def _load_xlib_props(lib):
    """补上读属性需要的原型（失败返回 False，不抛）。"""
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
    except AttributeError:
        return False
    return True


def _read_property(lib, display, xid, name, req_type=ANY_PROPERTY_TYPE):
    """读一个 X 属性 → (format, values)。不存在/失败返回 (0, [])。

    format 32 的值在 64 位 Xlib 里各占一个 long 的低 32 位，统一 `& 0xFFFFFFFF`。
    **任何失败都返回空值**：读属性失败不该让外壳崩掉（降级 = 当作"没有能力"）。
    """
    try:
        atom = lib.XInternAtom(display, name.encode("utf-8"), 0)
    except Exception:                        # noqa: BLE001
        return 0, []
    if not atom:
        return 0, []
    actual_type = ctypes.c_ulong()
    actual_format = ctypes.c_int()
    nitems = ctypes.c_ulong()
    bytes_after = ctypes.c_ulong()
    data = ctypes.c_void_p()
    try:
        status = lib.XGetWindowProperty(
            display, xid, atom, 0, _PROPERTY_MAX_ITEMS, 0, req_type,
            ctypes.byref(actual_type), ctypes.byref(actual_format),
            ctypes.byref(nitems), ctypes.byref(bytes_after),
            ctypes.byref(data))
    except Exception:                        # noqa: BLE001
        return 0, []
    if status != 0 or not data:
        return 0, []
    try:
        fmt = actual_format.value
        count = int(nitems.value)
        if fmt == 32:
            array = ctypes.cast(
                data, ctypes.POINTER(ctypes.c_ulong * max(1, count))).contents
            return fmt, [int(array[i]) & 0xFFFFFFFF for i in range(count)]
        if fmt == 8:
            return fmt, [ctypes.string_at(data, count)]
        return fmt, []
    except Exception:                        # noqa: BLE001
        return 0, []
    finally:
        try:
            lib.XFree(data)
        except Exception:                    # noqa: BLE001
            pass


def _atom_names(lib, display, atoms):
    """原子 id 列表 → 名字列表（取不到名字的跳过）。"""
    names = []
    for atom in atoms:
        if not atom:
            continue
        try:
            pointer = lib.XGetAtomName(display, atom)
        except Exception:                    # noqa: BLE001
            continue
        if not pointer:
            continue
        try:
            names.append(ctypes.string_at(pointer).decode("utf-8", "replace"))
        except Exception:                    # noqa: BLE001
            pass
        finally:
            try:
                lib.XFree(pointer)
            except Exception:                # noqa: BLE001
                pass
    return names


def read_supported_atoms(property_name=NET_SUPPORTED):
    """读 root 的 `_NET_SUPPORTED` → (名字列表, 说明)。

    没有 X / 没有该属性 / 读失败都返回 `([], 原因)` —— 调用方据此判定
    "WM 不声明该能力"，即**不可用**（fail-closed，不猜）。
    """
    lib = _load_xlib()
    if lib is None:
        return [], "no libX11（无 X 环境，视为 WM 无能力声明）"
    if not _load_xlib_props(lib):
        return [], "libX11 缺少读属性所需的符号"
    display = lib.XOpenDisplay(None)
    if not display:
        return [], "XOpenDisplay 失败（DISPLAY 不可用）"
    try:
        root = lib.XDefaultRootWindow(display)
        if not root:
            return [], "XDefaultRootWindow 返回 0"
        fmt, values = _read_property(lib, display, root, property_name)
        if fmt != 32 or not values:
            return [], "root 上没有 %s（或格式不是 ATOM[]）" % property_name
        names = _atom_names(lib, display, values)
        if not names:
            return [], "%s 里的原子名都读不出来" % property_name
        return names, "%s: %d 个原子" % (property_name, len(names))
    finally:
        lib.XCloseDisplay(display)


def publish_lock_art(code):
    """Publish one system-art enum. Never expose a user path or picture data."""
    if type(code) is not int or code not in (0, 1, 2, 3):
        return False
    lib = _load_xlib()
    if lib is None or not _load_xlib_props(lib):
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        root = lib.XDefaultRootWindow(display)
        return write_cardinal_array(root, "_MING_LOCK_ART", [code])
    finally:
        lib.XCloseDisplay(display)


def read_root_cardinal(name):
    """读 root 上一个 CARDINAL 属性 → (值, 说明)；读不到返回 (None, 原因)。"""
    lib = _load_xlib()
    if lib is None:
        return None, "no libX11"
    if not _load_xlib_props(lib):
        return None, "libX11 缺少读属性所需的符号"
    display = lib.XOpenDisplay(None)
    if not display:
        return None, "XOpenDisplay 失败"
    try:
        root = lib.XDefaultRootWindow(display)
        if not root:
            return None, "XDefaultRootWindow 返回 0"
        fmt, values = _read_property(lib, display, root, name, XA_CARDINAL)
        if fmt != 32 or not values:
            return None, "root 上没有 %s" % name
        return int(values[0]), "%s = %d" % (name, int(values[0]))
    finally:
        lib.XCloseDisplay(display)


def read_cardinal_array(name, xid=None):
    """读某个窗口（默认 root）上的 CARDINAL 数组属性 → list[int]；失败返回 None。

    与 `read_root_cardinal()` 的区别：那个只返回 `values[0]`（给单值属性用），
    本函数返回**全部**元素 —— `_NET_WORKAREA` 是 4×N（每工作区一份 x/y/w/h），
    只看第一个值会漏掉多工作区。

    **为什么顶栏需要读它**：`write_cardinal_array` 成功只代表"属性写进去了"；
    ming-wm 收到 PropertyNotify 时会重新查窗口 attributes，若那一刻窗口还不
    VIEWABLE，它按契约 §2.8 跳过这条 strut。客户端读回 workarea 才能知道
    "我的 strut 到底生效了没有"，进而自愈。

    任何失败返回 None（不抛）—— 读不到不该让外壳崩。
    """
    lib = _load_xlib()
    if lib is None:
        return None
    if not _load_xlib_props(lib):
        return None
    display = lib.XOpenDisplay(None)
    if not display:
        return None
    try:
        target = xid if xid else lib.XDefaultRootWindow(display)
        if not target:
            return None
        with _XErrorTrap(lib, display) as trap:
            fmt, values = _read_property(lib, display, target, name, XA_CARDINAL)
        if trap.errors or fmt != 32 or values is None:
            return None
        return [int(v) for v in values]
    finally:
        try:
            lib.XCloseDisplay(display)
        except Exception:                    # noqa: BLE001
            pass


def send_showing_desktop(target):
    """向 root 发 `_NET_SHOWING_DESKTOP` 客户端消息，data.l[0] = 0/1。

    ming-wm 的处理器要求**显式设置**（wm.c 的 MING_ATOM_NET_SHOWING_DESKTOP
    分支 → showing_desktop_apply()），不是取反；发 0/1 才幂等。

    返回 True = 消息已交给 X server（不代表 WM 一定照做）。任何失败返回
    False，绝不抛：显示桌面失败不该让外壳崩掉。
    """
    if target not in (0, 1):
        return False
    lib = _load_xlib()
    if lib is None:
        return False
    display = lib.XOpenDisplay(None)
    if not display:
        return False
    try:
        atom = lib.XInternAtom(display, NET_SHOWING_DESKTOP.encode(), 0)
        if not atom:
            return False
        root = lib.XDefaultRootWindow(display)
        if not root:
            return False
        event = XEvent()
        event.xclient.type = CLIENT_MESSAGE
        event.xclient.serial = 0
        event.xclient.send_event = 1
        event.xclient.display = display
        event.xclient.window = root       # EWMH：发给 root
        event.xclient.message_type = atom
        event.xclient.format = 32
        event.xclient.l0 = int(target)
        event.xclient.l1 = 0
        event.xclient.l2 = 0
        event.xclient.l3 = 0
        event.xclient.l4 = 0
        sent = lib.XSendEvent(
            display, root, 0,
            SUBSTRUCTURE_REDIRECT_MASK | SUBSTRUCTURE_NOTIFY_MASK,
            ctypes.byref(event))
        lib.XFlush(display)
        return bool(sent)
    except Exception:                        # noqa: BLE001
        return False
    finally:
        lib.XCloseDisplay(display)

def read_root_utf8_list(name):
    """读 root 上一个 UTF8_STRING 列表属性 → (list[str], 说明)；失败 (None, 原因)。

    `_NET_DESKTOP_NAMES` 是 UTF8_STRING 列表（各项以 NUL 分隔），不是 CARDINAL。
    契约 `:176` 的默认名是 ["主","工作","娱乐","其他"]。
    读不到时调用方必须退到「工作区 N」，**不能显示空串** ——
    顶栏左区突然塌一块是最吓人的。
    """
    lib = _load_xlib()
    if lib is None:
        return None, "no libX11"
    if not _load_xlib_props(lib):
        return None, "libX11 缺少读属性所需的符号"
    display = lib.XOpenDisplay(None)
    if not display:
        return None, "XOpenDisplay 失败"
    try:
        root = lib.XDefaultRootWindow(display)
        if not root:
            return None, "XDefaultRootWindow 返回 0"
        fmt, values = _read_property(lib, display, root, name)
        if fmt != 8 or not values:
            return None, "root 上没有 %s（或类型不是 8 位）" % name
        raw = values[0]
        # `_read_property` 对 fmt==8 返回 [string_at(...)]，已经是一整块字节。
        parts = [t for t in raw.split(b"\x00") if t]
        if not parts:
            return None, "%s 是空列表" % name
        out = []
        for t in parts:
            try:
                out.append(t.decode("utf-8"))
            except UnicodeDecodeError:
                out.append(t.decode("utf-8", "replace"))
        return out, "%s = %d 项" % (name, len(out))
    finally:
        lib.XCloseDisplay(display)
