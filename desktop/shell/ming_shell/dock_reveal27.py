"""三段栏的全屏临时显示。所有时间为单调毫秒，坐标是 GTK 逻辑像素。"""

import ctypes
from dataclasses import dataclass

from . import x11


@dataclass
class Reveal:
    edge_enabled: bool = True
    visible: bool = False
    edge_since: "int | None" = None
    left_since: "int | None" = None
    swipe_start: "int | None" = None
    wait_for_exit: bool = False

    def show(self):
        self.visible = True
        self.edge_since = self.left_since = self.swipe_start = None

    def dismiss(self):
        self.visible = False
        self.edge_since = self.left_since = self.swipe_start = None
        # Esc 时指针可能仍在底边。必须先离开再重新停留。
        self.wait_for_exit = True

    def sample(self, now, monitor, plan, pointer, menu=False):
        """底边停留 300ms 或触屏向上划出 28px，离开任务栏 800ms 后收起。"""
        x, y, width, height = monitor
        bottom = y + height
        px, py, pressed = pointer if pointer else (x - 1, y - 1, False)
        inside = x <= px < x + width and y <= py < bottom
        edge = inside and py >= bottom - 3
        if not edge:
            self.wait_for_exit = False
        if self.visible:
            # 三段之间及底边到按钮之间可连续移动，不会误收起。
            if menu or (inside and py >= plan.left[1] - 4):
                self.left_since = None
            elif self.left_since is None:
                self.left_since = now
            elif now - self.left_since >= 800:
                self.dismiss()
            return
        if not self.edge_enabled or menu or self.wait_for_exit:
            self.edge_since = self.swipe_start = None
            return
        # X11 的主触点会映射为按下的 Button1。无需创建覆盖游戏底部的输入窗口。
        if pressed and inside:
            if self.swipe_start is None and py >= bottom - 12:
                self.swipe_start = py
            if self.swipe_start is not None and self.swipe_start - py >= 28:
                self.show()
                return
        else:
            self.swipe_start = None
        if not edge:
            self.edge_since = None
        elif self.edge_since is None:
            self.edge_since = now
        elif now - self.edge_since >= 300:
            self.show()


class FullscreenInput:
    """仅在全屏期间使用独立的 X11 连接，避免消费 Dock 的属性订阅事件。"""

    def __init__(self, lib, xid):
        self.lib = lib
        self.xid = xid
        self.display = lib.XOpenDisplay(None)
        self.grabbed = False
        if not self.display:
            return
        display, window, number = ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int
        lib.XQueryPointer.argtypes = [display, window] + [ctypes.POINTER(window)] * 2 + [
            ctypes.POINTER(number)] * 4 + [ctypes.POINTER(ctypes.c_uint)]
        lib.XKeysymToKeycode.argtypes = [display, window]
        lib.XKeysymToKeycode.restype = ctypes.c_ubyte
        lib.XGrabKey.argtypes = [display, number, ctypes.c_uint, window, number, number, number]
        lib.XUngrabKey.argtypes = [display, number, ctypes.c_uint, window]
        lib.XCheckTypedEvent.argtypes = [display, number, ctypes.POINTER(x11.XEvent)]
        self.root = lib.XDefaultRootWindow(self.display)
        self.escape = lib.XKeysymToKeycode(self.display, 0xff1b)

    def bind_escape(self, visible):
        # 只在浮层显示期间、只在当前全屏应用上临时保留 Esc。绝不请求 AnyKey。
        if not self.display or not self.escape or visible == self.grabbed:
            return
        with x11._XErrorTrap(self.lib, self.display) as trap:
            if visible:
                self.lib.XGrabKey(self.display, self.escape, 1 << 15, self.xid, 0, 1, 1)
            else:
                self.lib.XUngrabKey(self.display, self.escape, 1 << 15, self.xid)
        self.grabbed = visible and not trap.errors

    def escape_pressed(self):
        if not self.grabbed:
            return False
        event = x11.XEvent()
        pressed = False
        while self.lib.XCheckTypedEvent(self.display, 2, ctypes.byref(event)):
            pressed = True
        while self.lib.XCheckTypedEvent(self.display, 3, ctypes.byref(event)):
            pass
        return pressed

    def pointer(self, scale):
        if not self.display:
            return None
        root, child = ctypes.c_ulong(), ctypes.c_ulong()
        x, y, dx, dy = (ctypes.c_int() for _ in range(4))
        mask = ctypes.c_uint()
        if self.lib.XQueryPointer(self.display, self.root, *(
                ctypes.byref(value) for value in (root, child, x, y, dx, dy, mask))):
            return x.value // scale, y.value // scale, bool(mask.value & (1 << 8))
        return None

    def close(self):
        if self.display:
            self.lib.XCloseDisplay(self.display)
            self.display = None
