#!/usr/bin/env python3
# 职责：`place()` 的**失败语义**回归 —— "报成功但没动"是本项目反复出现的形态。
# 契约：docs/design/ming-desktop-config-schema.md §1.4（dock.position / hide_mode）
#       docs/design/ming-desktop-dbus-api.md §1.5（隐藏顺序：先清 strut → 等 WM → 再 unmap）
# 状态：M3 缺陷修复（PM 在真 ming-wm 会话里实测到 dock 渲染在顶部而非底部）
# 负责人：ming-shell（呈现层）
#
# 为什么这个文件必须存在
# ----------------------
# `surface.move_resize()` 对**已映射**的 GTK4 surface 会被 GTK 自己的布局/尺寸协商
# 覆盖 —— 调用返回成功，**窗口不动**。PM 实测：
#     geometry() = (0, 694, 1024, 74)    ← 算得对
#     place()    = True                  ← 报成功
#     xwininfo   = y=0                   ← 但没动
# 这是"静默失败"，单靠"返回值是 True"永远抓不到。本文件把"必须读回校验"
# 钉成断言，防止有人为了省事又退回 `surface.move_resize`。

import os
import sys
import unittest

_HERE = os.path.dirname(os.path.realpath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import x11  # noqa: E402


class PlaceFailureSemanticsTests(unittest.TestCase):
    """`place()` 必须在"没真到位"时返回 False。

    ⚠ 本类**不 import `dock`** —— `dock.py` 顶部 `import gi`，在没有 PyGObject
    的机器（Mac / CI）上会 `ModuleNotFoundError`。这里直接读源码文本做断言，
    与 `desktop/wm/tests` 用 `MING_WM_SRC_DIR` 注入源码目录是同一个思路：
    **把"接线是否正确"变成可在任何平台跑的文本断言。**
    """

    @staticmethod
    def _place_source():
        import pathlib
        path = pathlib.Path(_PKG_ROOT) / "ming_shell" / "dock.py"
        text = path.read_text(encoding="utf-8")
        # 抽出 `def place(self):` 到下一个同缩进的 `def ` 之间的正文
        lines = text.splitlines()
        start = None
        for i, line in enumerate(lines):
            if line.strip().startswith("def place(self)"):
                start = i
                break
        assert start is not None, "dock.py 里找不到 def place(self)"
        body = []
        for line in lines[start + 1:]:
            stripped = line.strip()
            if stripped.startswith("def ") and line.startswith("    def "):
                break
            body.append(line)
        return "\n".join(body)

    def test_place_does_not_use_surface_move_resize(self):
        """🔒 源码级护栏：不准退回 `surface.move_resize`。

        它是 GTK4 对已映射 surface 不可靠的那条路径（见文件头）。
        这条断言比任何单测都重要 —— 因为它防的是"有人觉得 ctypes 麻烦、
        改回一行 GTK API"这种退化。
        """
        code_lines = [
            line for line in self._place_source().splitlines()
            if not line.lstrip().startswith("#")
        ]
        code = "\n".join(code_lines)
        self.assertNotIn(
            "surface.move_resize(", code,
            "place() 不能调 surface.move_resize —— GTK4 对已映射 surface 会忽略它，"
            "返回成功但窗口不动（实测过）。用 x11.move_resize（XMoveResizeWindow）。")

    def test_place_verifies_with_get_geometry(self):
        """`place()` 必须读回几何校验（证明"到位"而不是"发出去了"）。"""
        self.assertIn("get_geometry", self._place_source(),
                      "place() 必须用 get_geometry() 读回校验 —— "
                      "否则又回到'报 True 但没动'的静默失败")

    def test_place_uses_x11_move_resize(self):
        """OR 路径必须走 `x11.move_resize`（ctypes XMoveResizeWindow）。"""
        src = self._place_source()
        self.assertIn("x11_mod.move_resize", src.replace(" ", ""),
                      "OR 路径必须调 x11_mod.move_resize")


class X11MoveResizeTests(unittest.TestCase):
    """`x11.move_resize` / `get_geometry` 的参数与失败语义。"""

    def test_move_resize_rejects_empty_xid(self):
        self.assertFalse(x11.move_resize(0, 0, 0, 100, 100))

    def test_move_resize_rejects_nonpositive_size(self):
        """宽或高 <= 0 必须拒绝 —— X 会报 BadValue，但更该在 Python 层拦住。"""
        for w, h in ((0, 100), (100, 0), (-1, 100), (100, -1)):
            self.assertFalse(x11.move_resize(1, 0, 0, w, h),
                             "width=%r height=%r 应被拒绝" % (w, h))

    def test_move_resize_rejects_non_numeric(self):
        self.assertFalse(x11.move_resize(1, "abc", 0, 100, 100))
        self.assertFalse(x11.move_resize(1, 0, None, 100, 100))

    def test_get_geometry_rejects_empty_xid(self):
        """拿不到 xid 必须返回 None（"无法确认"），不是 0 也不抛。"""
        self.assertIsNone(x11.get_geometry(0))

    def test_get_geometry_returns_none_for_bogus_xid(self):
        """不存在的窗口读不回 → None。**不能**返回假的 (0,0,0,0) ——
        那会让调用方以为"窗口在原点且尺寸为 0"，即"已到位"。
        """
        got = x11.get_geometry(0xDEADBEEF)
        self.assertIsNone(got)

    def test_argtypes_are_declared(self):
        """🔒 护栏：两个函数必须声明 argtypes。

        不声明的话 `Display*`（64 位指针）会被 ctypes 按默认 C int（32 位）传，
        **指针截断成野指针 → 段错误而不是异常**。本项目已踩过两次
        （`XCloseDisplay` / `XChangeProperty`），都是只在 64 位 + ASLR 下暴露。
        """
        import ctypes
        lib = x11._load_xlib()
        if lib is None:
            self.skipTest("本机没有 libX11（非 X11 环境）")
        self.assertTrue(x11._load_xlib_move(lib), "原型声明失败")
        for fn, expected in (
            (lib.XMoveResizeWindow,
             [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
              ctypes.c_int, ctypes.c_uint, ctypes.c_uint]),
            (lib.XGetGeometry,
             [ctypes.c_void_p, ctypes.c_ulong,
              ctypes.POINTER(ctypes.c_ulong),
              ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
              ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
              ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]),
        ):
            self.assertEqual(list(fn.argtypes), expected,
                             "%s 的 argtypes 不对 —— 会导致段错误" % fn.__name__)


class _ErrorDeliveringLib(object):
    """假 Xlib：`XSync` 时把排队的协议错误交给**当前**错误处理器。

    复刻真实 Xlib 的关键行为：错误是异步的，请求当下不报，往返（XSync /
    XCloseDisplay）时才回调处理器；没装处理器 → 默认处理器 `exit(1)`。
    """

    DISPLAY = 0xD15

    def __init__(self, fail_requests=()):
        self.fail_requests = set(fail_requests)
        self.handler = None          # 当前装着的处理器（None = Xlib 默认 → 退出）
        self.pending = []
        self.calls = []
        self.default_handler_fired = False
        self._events = []            # 持有 XErrorEvent，防 GC

    class _Fn(object):
        def __init__(self, impl):
            self.impl = impl
            self.restype = None
            self.argtypes = None

        def __call__(self, *args):
            return self.impl(*args)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        impl = getattr(type(self), "_impl_" + name, None)
        if impl is None:
            fn = self._Fn(lambda *_a: 1)          # 只用来挂原型的函数（argtypes 等）
        else:
            fn = self._Fn(impl.__get__(self))
        object.__setattr__(self, name, fn)
        return fn

    def _queue(self, request_code, xid):
        if request_code in self.fail_requests:
            self.pending.append((3, request_code, xid))   # 3 = BadWindow

    def _impl_XOpenDisplay(self, _name):
        return self.DISPLAY

    def _impl_XCloseDisplay(self, _d):
        self.calls.append("XCloseDisplay")
        self._deliver()

    def _impl_XFlush(self, _d):
        self.calls.append("XFlush")

    def _impl_XSync(self, _d, _discard):
        self.calls.append("XSync")
        self._deliver()
        return 1

    def _impl_XSetErrorHandler(self, handler):
        import ctypes
        self.calls.append("XSetErrorHandler")
        previous = self.handler
        if handler is None or isinstance(handler, int):
            self.handler = None if not handler else handler
        else:
            self.handler = handler
        if previous is None:
            return None
        return ctypes.cast(previous, ctypes.c_void_p).value

    def _impl_XMoveResizeWindow(self, _d, xid, *_rest):
        self.calls.append("XMoveResizeWindow")
        self._queue(12, xid)                              # 12 = X_ConfigureWindow
        return 1

    def _impl_XRaiseWindow(self, _d, xid):
        self.calls.append("XRaiseWindow")
        self._queue(12, xid)
        return 1

    def _impl_XGetGeometry(self, _d, xid, *_rest):
        self.calls.append("XGetGeometry")
        # XGetGeometry 是同步请求：错误当场经处理器送达，返回 0
        if 14 in self.fail_requests:
            self.pending.append((9, 14, xid))             # 9 = BadDrawable
            self._deliver()
            return 0
        return 1

    def _deliver(self):
        from ming_shell import x11 as _x11
        import ctypes
        while self.pending:
            code, req, xid = self.pending.pop(0)
            if self.handler is None:
                self.default_handler_fired = True       # 真实环境此处进程已退出
                continue
            ev = _x11.XErrorEvent(type=0, display=self.DISPLAY, resourceid=xid,
                                  serial=1, error_code=code, request_code=req,
                                  minor_code=0)
            self._events.append(ev)
            handler = self.handler
            if isinstance(handler, int):
                handler = _x11.X_ERROR_HANDLER(handler)
            handler(self.DISPLAY, ctypes.pointer(ev))


class X11ErrorTrapTests(unittest.TestCase):
    """对不存在的窗口发请求，必须**返回失败**，不能让 Xlib 默认处理器杀进程。

    回归：gate 在 Xvfb 下跑 shell 测试时进程以 `BadWindow (X_ConfigureWindow)`
    退出 —— `move_resize` 对假 xid 调 `XMoveResizeWindow`，没装错误处理器。
    """

    def _patch(self, lib):
        from unittest import mock
        return mock.patch.object(x11, "_load_xlib", return_value=lib)

    def test_move_resize_bad_window_returns_false_without_default_handler(self):
        lib = _ErrorDeliveringLib(fail_requests={12})
        with self._patch(lib):
            self.assertFalse(x11.move_resize(0x2A, 0, 0, 10, 10))
        self.assertFalse(lib.default_handler_fired,
                         "BadWindow 落到了 Xlib 默认处理器（真实环境 = 进程退出）")
        self.assertIsNone(lib.handler, "错误处理器没有恢复")

    def test_move_resize_syncs_before_closing_display(self):
        """错误必须在**本处理器作用期内**收回：XSync 在恢复处理器与关连接之前。"""
        lib = _ErrorDeliveringLib()
        with self._patch(lib):
            self.assertTrue(x11.move_resize(0x2A, 0, 0, 10, 10))
        calls = lib.calls
        self.assertLess(calls.index("XMoveResizeWindow"), calls.index("XSync"))
        restore = len(calls) - 1 - calls[::-1].index("XSetErrorHandler")
        self.assertLess(calls.index("XSync"), restore)
        self.assertLess(restore, calls.index("XCloseDisplay"))

    def test_get_geometry_bad_drawable_returns_none(self):
        lib = _ErrorDeliveringLib(fail_requests={14})
        with self._patch(lib):
            self.assertIsNone(x11.get_geometry(0xDEADBEEF))
        self.assertFalse(lib.default_handler_fired)
        self.assertIsNone(lib.handler)

    def test_raise_window_bad_window_returns_false(self):
        lib = _ErrorDeliveringLib(fail_requests={12})
        with self._patch(lib):
            self.assertFalse(x11.raise_window(0x2A))
        self.assertFalse(lib.default_handler_fired)

    def test_trap_forwards_other_connections_errors_to_previous_handler(self):
        """只截本连接的错误；别的连接（如 GDK 的）交还给原处理器。"""
        import ctypes
        seen = []

        @x11.X_ERROR_HANDLER
        def previous(display, event):
            seen.append((display, event.contents.error_code))
            return 0

        class Lib(object):
            pass

        lib = Lib()
        state = {"handler": previous}

        def set_handler(h):
            old = state["handler"]
            state["handler"] = h
            return ctypes.cast(old, ctypes.c_void_p).value if old else None

        lib.XSetErrorHandler = _ErrorDeliveringLib._Fn(set_handler)
        lib.XSync = _ErrorDeliveringLib._Fn(lambda *_a: 1)
        trap = x11._XErrorTrap(lib, 0x1)
        with trap:
            ev = x11.XErrorEvent(display=0x2, error_code=3)
            state["handler"](0x2, ctypes.pointer(ev))       # 别的连接
            ev2 = x11.XErrorEvent(display=0x1, error_code=9)
            state["handler"](0x1, ctypes.pointer(ev2))      # 本连接
        self.assertEqual(seen, [(0x2, 3)])
        self.assertEqual([e[0] for e in trap.errors], [9])

    def test_trap_is_noop_on_lib_without_error_api(self):
        class Bare(object):
            pass
        with x11._XErrorTrap(Bare(), 0x1) as trap:
            pass
        self.assertEqual(trap.errors, [])

    def test_real_x_server_bad_xid_does_not_kill_process(self):
        """真 X server（Linux + DISPLAY）：对假 xid 调三个函数，进程必须活着。

        放子进程里跑 —— 回归时 Xlib 会 `exit(1)`，不能把整个测试进程带走。
        """
        import subprocess
        if not os.environ.get("DISPLAY") or x11._load_xlib() is None:
            self.skipTest("需要真实 X server（DISPLAY）与 libX11")
        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "from ming_shell import x11\n"
            "print(x11.move_resize(0x2A, 0, 0, 10, 10),"
            " x11.get_geometry(0xDEADBEEF), x11.raise_window(0x2A))\n"
            "print('ALIVE')\n" % _PKG_ROOT)
        proc = subprocess.run([sys.executable, "-c", code],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("False None False", proc.stdout)
        self.assertIn("ALIVE", proc.stdout)
        self.assertNotIn("X Error of failed request", proc.stderr)


class LogSignatureTests(unittest.TestCase):
    """`_log()` 只接受一个参数 —— 传多了是 TypeError（本 bug 已出现过 4 处）。"""

    def test_no_log_call_passes_extra_args(self):
        """🔒 源码级护栏：`_log(...)` 不准传多余参数。

        实际发生过：`panel.py` 有 4 处 `_log(msg, 0, 0)`，而 `app._log`
        只接受 1 个参数 → 一旦走到就 TypeError。
        其中一处是 `topbar.enabled=false` 的分支 —— **用户关掉顶栏，shell 直接崩。**
        """
        import pathlib
        import re
        root = pathlib.Path(_PKG_ROOT) / "ming_shell"
        bad = []
        for path in sorted(root.glob("*.py")):
            # 跳过 macOS AppleDouble 资源叉（`._xxx.py`）。
            # 它们是 Mac→Linux 用 tar 同步时产生的，二进制伪文件，
            # 不是源码；读它会 UnicodeDecodeError。
            # 根治办法是同步时带 `COPYFILE_DISABLE=1`（已在 PM 的同步命令里加上），
            # 这里做防御性跳过 —— 免得测试因为环境噪音而红。
            if path.name.startswith("._"):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                # 匹配 `_log(` 后面出现两个及以上逗号分隔的参数
                m = re.search(r"_log\((.+)\)", line)
                if not m:
                    continue
                args = m.group(1)
                # 简单计数：顶层逗号（忽略字符串内的，_log 的参数基本都是字面量）
                depth = 0
                commas = 0
                in_str = None
                for ch in args:
                    if in_str:
                        if ch == in_str:
                            in_str = None
                        continue
                    if ch in "\"'":
                        in_str = ch
                    elif ch in "([{":
                        depth += 1
                    elif ch in ")]}":
                        depth -= 1
                    elif ch == "," and depth == 0:
                        commas += 1
                if commas >= 1:
                    bad.append("%s:%d %s" % (path.name, lineno, line.strip()))
        self.assertEqual(bad, [], "_log() 只接受 1 个参数，以下调用传多了：\n"
                                 + "\n".join(bad))


if __name__ == "__main__":
    unittest.main()
