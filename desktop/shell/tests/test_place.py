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
