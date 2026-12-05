#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M7 键位补齐的**接线不变量**测试（Python 侧）。

为什么要"读源码断言"而不只测纯逻辑：
    本项目反复踩同一个坑 —— 功能写好了、单测全绿，**但调用点没接上**。
    今晚（M7 补齐键位）就真发生过一次：枚举里加了 `LAUNCHER_TOGGLE`
    而键盘表里漏了对应条目，于是 `handle_key_press` 的
    `(ming_wmkey_action_t)i` **全部偏移一格** ——
    Super+d 写出去的是 `launcher-search`（上一个动作的名字），
    而日志打的是正确的键名。**单测和日志都是绿的。**

    这类 bug 只有两种测法有效：
      ① 端到端跑（需要真 X + 真 WM，Mac 上跑不了）；
      ② 读源码断言"两边对得上"（本文件）。
    ② 不是万能，但它能在 MR 阶段挡住最常见的形态。
"""

import os
import re
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
_WM_C = os.path.join(_REPO, "desktop", "wm", "src", "wm.c")
_WM_H = os.path.join(_REPO, "desktop", "wm", "include", "ming-wm.h")
_APP = os.path.join(_REPO, "desktop", "shell", "ming_shell", "app_gtk.py")


def _read(path):
    with open(path, "r", encoding="utf-8") as fp:
        return fp.read()


def _strip_c_comments(src):
    """剥掉 C 注释。

    **必须剥** —— 今晚 oobe 的护栏就栽在"解释 bug 的注释里写着 gettext"，
    让护栏把自己 `skipTest` 掉了。同一个坑不能踩第二次。
    """
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"//[^\n]*", "", src)
    return src


class WmKeyTableWiringTests(unittest.TestCase):
    """`k_wmkeys[]` 的**下标**必须与动作枚举一一对应。"""

    @classmethod
    def setUpClass(cls):
        cls.src = _strip_c_comments(_read(_WM_C))
        m = re.search(r"typedef enum\s*\{(.*?)MING_WMKEY_COUNT", cls.src, re.S)
        assert m is not None, "找不到 ming_wmkey_action_t 枚举"
        body = m.group(1)
        names = []
        for line in body.split("\n"):
            line = line.strip()
            if not line or not line.startswith("MING_WMKEY_"):
                continue
            names.append(line.split("=")[0].strip().rstrip(","))
        cls.enum_names = names

        t = re.search(
            r"static const ming_wmkey_t k_wmkeys\[MING_WMKEY_COUNT\] = \{(.*?)\n\};",
            cls.src, re.S)
        assert t is not None, "找不到 k_wmkeys 表"
        cls.table_body = t.group(1)

    # -- 1. 表**必须**用指定初始化器 ----------------------------------
    def test_table_uses_designated_initializers(self):
        """表必须写成 `[MING_WMKEY_X] = {...}`，不能是裸列表。

        裸列表的下标由**书写顺序**决定，而分派用的是 `(enum)i` ——
        顺序一错，之后每一项都分派到相邻动作。指定初始化器让下标由枚举
        决定，漏项归零，**结构上不可能再错位**。
        """
        entries = re.findall(r"\[\s*(MING_WMKEY_\w+)\s*\]\s*=", self.table_body)
        self.assertGreater(len(entries), 30,
                           "表项太少（%d），是不是又改回裸列表了？" % len(entries))
        # 每一行的开头必须是 `[...]=`，不允许出现"裸"的 `{ MING_KEYSYM_...`
        bare = re.findall(r"^\s*\{\s*MING_KEYSYM_", self.table_body, re.M)
        self.assertEqual(
            [], bare,
            "发现 %d 条**裸列表**表项 —— 必须改成 [MING_WMKEY_X] = {...}，"
            "否则下标与枚举可能错位" % len(bare))

    # -- 2. 每个表项的下标必须是真实存在的枚举值 ----------------------
    def test_every_designator_is_a_real_enum_value(self):
        entries = re.findall(r"\[\s*(MING_WMKEY_\w+)\s*\]\s*=", self.table_body)
        unknown = [e for e in entries if e not in self.enum_names]
        self.assertEqual([], unknown,
                         "表里用了枚举中不存在的动作：%s" % (unknown,))

    # -- 3. 显式留空的项必须**只有** LAUNCHER_TOGGLE ----------------
    def test_only_launcher_toggle_may_be_empty(self):
        """`sym == 0` 的表项会被 grab 阶段跳过。

        目前**只允许** `LAUNCHER_TOGGLE` 这样（裸 Super 键需要 KeyRelease
        语义，本步没做）。将来若别处也留空，这条会红 —— 那正是提醒
        "别忘了它还没实现"。
        """
        # 指定初始化器下，"留空"就是**整条省略**（零初始化 = sym 为 0）。
        # 也兼容显式写 `{ 0u, ... }` 的形态。
        present = set(re.findall(r"\[\s*(MING_WMKEY_\w+)\s*\]", self.table_body))
        explicit_zero = set(re.findall(
            r"\[\s*(MING_WMKEY_\w+)\s*\]\s*=\s*\{\s*0u?\s*,", self.table_body))
        empty = explicit_zero | ({"MING_WMKEY_LAUNCHER_TOGGLE"}
                                 - {e for e in present
                                    if e not in explicit_zero})
        self.assertEqual({"MING_WMKEY_LAUNCHER_TOGGLE"}, empty,
                         "留空的表项变了：%s（若确实新增了未实现的键位，"
                         "把这里和交付说明一起更新）" % (sorted(empty),))

    # -- 4. 分派里 `i` 的语义必须是"表下标" --------------------------
    def test_dispatch_casts_table_index_to_enum(self):
        """分派必须把**表下标**强转成枚举，这是指定初始化器的前提。"""
        self.assertIn("(ming_wmkey_action_t)i", self.src,
                      "分派不再用 (ming_wmkey_action_t)i —— 如果改成别的"
                      "寻址方式，本文件的 1~3 条假设就失效了，要一起改")

    # -- 5. 新增的关键动作必须在分派里有 case ------------------------
    def test_new_window_actions_are_dispatched(self):
        for action in ("MING_WMKEY_CLOSE", "MING_WMKEY_MINIMIZE",
                       "MING_WMKEY_TOGGLE_ABOVE", "MING_WMKEY_FULLSCREEN",
                       "MING_WMKEY_CYCLE_SAME_APP"):
            self.assertIn("case %s:" % action, self.src,
                          "%s 在表里有，但 wmkey_dispatch 没有 case —— "
                          "按下会掉进 default 什么都不做" % action)


class WmShellChannelTests(unittest.TestCase):
    """WM ↔ shell 的请求通道两端必须同名、同动作。"""

    @classmethod
    def setUpClass(cls):
        cls.wm = _strip_c_comments(_read(_WM_C))
        cls.app = _read(_APP)

    def test_request_file_names_match_on_both_sides(self):
        """两边写的文件名必须一致，否则 WM 写了没人读。"""
        self.assertIn('"shell-request"', self.wm,
                      "wm.c 里没写 shell-request")
        self.assertIn('SHELL_REQUEST_NAME = "shell-request"', self.app,
                      "app_gtk.py 里没定义 SHELL_REQUEST_NAME")
        self.assertIn('"osd-request"', self.wm,
                      "wm.c 里没写 osd-request")
        self.assertIn('OSD_REQUEST_NAME = "osd-request"', self.app,
                      "app_gtk.py 里没定义 OSD_REQUEST_NAME")

    def test_every_wm_action_name_has_a_shell_handler(self):
        """**这是本文件最重要的一条。**

        WM 写出去的每个动作名，shell 那边必须有对应处理器。
        少一条 = 用户按键后什么都没发生，而两边日志都说"成功"。
        """
        wm_actions = set(re.findall(r'shell_write_request\("([a-z\-]+)"\)',
                                    self.wm))
        self.assertGreater(len(wm_actions), 5,
                           "wm.c 里 shell_write_request 太少（%d），"
                           "是不是被改回别的通道了？" % len(wm_actions))

        # 从 app_gtk.py 的 SHELL_REQUEST_ACTIONS 字典里取键
        m = re.search(r"SHELL_REQUEST_ACTIONS\s*=\s*\{(.*?)\n\}", self.app,
                      re.S)
        self.assertIsNotNone(m, "app_gtk.py 里没有 SHELL_REQUEST_ACTIONS")
        shell_actions = set(re.findall(r'"([a-z\-]+)"\s*:',
                                       m.group(1)))
        missing = sorted(wm_actions - shell_actions)
        self.assertEqual([], missing,
                         "WM 会写出这些动作名，但 shell 没有处理器：%s" % (missing,))

    def test_shell_channel_is_actually_attached(self):
        """`_attach_shell_keys()` 必须被真的调用 —— 定义了不调就是死代码。"""
        # 排除方法定义本身那一行
        calls = re.findall(r"^\s+self\._attach_shell_keys\(\)", self.app, re.M)
        self.assertTrue(calls,
                        "_attach_shell_keys() 定义了但没被调用 —— "
                        "快捷键会按下无反应")


class StripCommentsGuardTests(unittest.TestCase):
    """护栏自己也要有护栏：确认 `_strip_c_comments` 真的生效。"""

    def test_strip_removes_line_comments(self):
        self.assertEqual("", _strip_c_comments("// foo").strip())

    def test_strip_removes_block_comments(self):
        self.assertEqual("", _strip_c_comments("/* foo */").strip())

    def test_strip_keeps_code(self):
        self.assertIn("int x", _strip_c_comments("/* c */ int x; // tail"))


if __name__ == "__main__":
    unittest.main()
