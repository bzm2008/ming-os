"""顶栏工作区名的纯逻辑单测（M7）。

缺陷形态：`panel.py` 里写死 `Gtk.Label(label="工作区 1")`，注释自己写着
"M3 阶段是占位" —— 顶栏**永远**显示「工作区 1」，用户切到第 3 个工作区
顶栏还在说「工作区 1」。这是"界面对用户撒谎"（C 角复核的同一类）。

契约 `:387`：左区第二项 `workspace-name` 显示**当前**工作区名。
契约 `:176`：`workspaces.names` 默认 `["主","工作","娱乐","其他"]`。

本文件只测 `workspace_text()` 的**文本计算**，不碰 GTK/X —— 这样在 Mac
上能跑（读 `_NET_CURRENT_DESKTOP` 那步在 panel 里）。
"""
import unittest

from ming_shell.topbar_model import DEFAULT_DESKTOP_NAMES, workspace_text


class WorkspaceTextTests(unittest.TestCase):
    # -- 基本映射 ---------------------------------------------------------
    def test_first_workspace(self):
        self.assertEqual(workspace_text(0), "工作区 1")

    def test_clamps_are_one_based(self):
        """`_NET_CURRENT_DESKTOP` 是 0 基，显示必须从 1 开始 ——
        否则显示「工作区 0」，用户会以为坏了。"""
        self.assertEqual(workspace_text(1), "工作区 2")
        self.assertEqual(workspace_text(8), "工作区 9")

    # -- 名字表 -----------------------------------------------------------
    def test_uses_contract_default_names(self):
        """有名字表时带上名字。**同时**保留「工作区 N」前缀 ——
        小白看不出「主」「工作」是工作区，得有个明确前缀。"""
        self.assertEqual(workspace_text(0, DEFAULT_DESKTOP_NAMES),
                         "主（工作区 1）")
        self.assertEqual(workspace_text(2, DEFAULT_DESKTOP_NAMES),
                         "娱乐（工作区 3）")

    def test_names_shorter_than_index_does_not_borrow(self):
        """★ 越界时**不许借别的名字**。
        曾出现过：idx=99 用 `99 % 4` 借到「其他」，显示「其他（工作区 100）」——
        名字和工作区对不上，比没有名字更误导。"""
        self.assertEqual(workspace_text(99, DEFAULT_DESKTOP_NAMES),
                         "工作区 100")

    def test_partial_names(self):
        """名字表比工作区数少（WM 只发了两个）—— 前两个有名，第三个没有。"""
        self.assertEqual(workspace_text(1, ["甲", "乙"]), "乙（工作区 2）")
        self.assertEqual(workspace_text(2, ["甲", "乙"]), "工作区 3")

    # -- 读不到 / 脏值 ----------------------------------------------------
    def test_none_reads_as_first(self):
        """`read_root_cardinal` 读不到时返回 None（WM 没起来 / 没这个属性）。
        顶栏**必须**始终有内容 —— 宁可显示保守默认值，也不能让左区塌一块。"""
        self.assertEqual(workspace_text(None), "工作区 1")

    def test_negative_clamps_to_first(self):
        self.assertEqual(workspace_text(-1), "工作区 1")
        self.assertEqual(workspace_text(-99), "工作区 1")

    def test_bool_is_not_int(self):
        """`True` 是 `int` 的子类 —— 不加防护会显示「工作区 2」。
        脏值一律当 0。"""
        self.assertEqual(workspace_text(True), "工作区 1")
        self.assertEqual(workspace_text(False), "工作区 1")

    def test_non_int_and_bad_types(self):
        self.assertEqual(workspace_text("3"), "工作区 1")
        self.assertEqual(workspace_text(3.7), "工作区 1")
        self.assertEqual(workspace_text([2]), "工作区 1")

    def test_names_type_error_does_not_raise(self):
        """names 传了不能下标的东西（比如整数）→ 不能抛，退回默认文案。"""
        self.assertEqual(workspace_text(1, 42), "工作区 2")

    def test_empty_names_tuple(self):
        self.assertEqual(workspace_text(1, ()), "工作区 2")


class WorkspaceTextContractTests(unittest.TestCase):
    """契约锁：默认名表必须与契约 `:176` 逐字一致。"""

    def test_default_names_match_contract(self):
        self.assertEqual(DEFAULT_DESKTOP_NAMES,
                         ("主", "工作", "娱乐", "其他"))

    def test_default_names_length_is_four(self):
        """契约 `:175` `workspaces.count` 默认 4。"""
        self.assertEqual(len(DEFAULT_DESKTOP_NAMES), 4)


class PanelWiringTests(unittest.TestCase):
    """接线不变量：panel.py 里不许再出现写死的工作区文案。

    纯逻辑对但没接上，是本项目反复踩的坑（strut 收集、ShowDesktop、B19 迁移）。
    没有这一条，把 `_refresh_workspace()` 的调用删掉，上面所有用例照样全绿。
    """

    def test_panel_does_not_hardcode_workspace_label(self):
        import pathlib

        src = pathlib.Path(__file__).resolve().parents[1] / "ming_shell" / "panel.py"
        text = src.read_text(encoding="utf-8")
        # 允许出现在 **注释** 里（说明缺陷原形），但不许出现在实际 label 赋值中。
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            self.assertNotIn('Gtk.Label(label="工作区 1")', line,
                             "panel.py 又把工作区文案写死了")

    def test_panel_calls_refresh_workspace(self):
        import pathlib

        src = pathlib.Path(__file__).resolve().parents[1] / "ming_shell" / "panel.py"
        text = src.read_text(encoding="utf-8")
        self.assertIn("_refresh_workspace", text)
        # 必须真被调用（定义 + 至少两处调用：start_clock 和 _on_tick）。
        self.assertGreaterEqual(text.count("_refresh_workspace"), 3,
                                "_refresh_workspace 定义了但没接上 tick")

    def test_panel_reads_current_desktop(self):
        import pathlib

        src = pathlib.Path(__file__).resolve().parents[1] / "ming_shell" / "panel.py"
        text = src.read_text(encoding="utf-8")
        self.assertIn("_NET_CURRENT_DESKTOP", text)


if __name__ == "__main__":
    unittest.main()
