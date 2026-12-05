# 测试：components.* 组件开关的规整与回退（contract gap 补齐：components.*）。
# 契约：docs/design/ming-desktop-config-schema.md `:425-438` components
#
# 跑法：
#   cd /Users/mac/ming-os/desktop/shell && python3 -m unittest tests.test_components_model -v
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import components_model as mod


class TestComponentEnabled(unittest.TestCase):
    """通用 component_enabled() 函数的规整与回退逻辑。"""
    
    def test_missing_section(self):
        """components section 缺失 → 回退默认值。"""
        self.assertIs(mod.component_enabled({}, "launcher", default=True), True)
        self.assertIs(mod.component_enabled({}, "launcher", default=False), False)
        self.assertIs(mod.component_enabled({"other": {}}, "osd", default=True), True)
    
    def test_missing_key(self):
        """components 存在但键缺失 → 回退默认值。"""
        settings = {"components": {}}
        self.assertIs(mod.component_enabled(settings, "launcher", default=True), True)
        self.assertIs(mod.component_enabled(settings, "osd", default=False), False)
    
    def test_true(self):
        """components.xxx = true → True。"""
        settings = {"components": {"launcher": True}}
        self.assertIs(mod.component_enabled(settings, "launcher", default=False), True)
    
    def test_false(self):
        """components.xxx = false → False。"""
        settings = {"components": {"osd": False}}
        self.assertIs(mod.component_enabled(settings, "osd", default=True), False)
    
    def test_invalid_type_string(self):
        """非 bool 类型（字符串）→ 回退默认值。"""
        settings = {"components": {"launcher": "true"}}
        self.assertIs(mod.component_enabled(settings, "launcher", default=True), True)
        self.assertIs(mod.component_enabled(settings, "launcher", default=False), False)
    
    def test_invalid_type_number(self):
        """非 bool 类型（数字）→ 回退默认值。"""
        settings = {"components": {"osd": 1}}
        self.assertIs(mod.component_enabled(settings, "osd", default=True), True)
    
    def test_invalid_type_none(self):
        """非 bool 类型（None）→ 回退默认值。"""
        settings = {"components": {"dock": None}}
        self.assertIs(mod.component_enabled(settings, "dock", default=False), False)
    
    def test_non_dict_section(self):
        """components 不是字典 → 回退默认值。"""
        settings = {"components": "broken"}
        self.assertIs(mod.component_enabled(settings, "launcher", default=True), True)
        
        settings = {"components": None}
        self.assertIs(mod.component_enabled(settings, "osd", default=False), False)
    
    def test_non_dict_settings(self):
        """settings 本身不是字典 → 回退默认值。"""
        self.assertIs(mod.component_enabled(None, "launcher", default=True), True)
        self.assertIs(mod.component_enabled("broken", "osd", default=False), False)
        self.assertIs(mod.component_enabled([], "dock", default=True), True)


class TestLauncherEnabled(unittest.TestCase):
    """launcher 组件开关（契约 `:429`）。"""
    
    def test_default(self):
        """launcher 默认 true。"""
        self.assertIs(mod.launcher_enabled({}), True)
        self.assertIs(mod.launcher_enabled({"components": {}}), True)
    
    def test_explicitly_false(self):
        """launcher = false → Win 键无响应（企业模式）。"""
        settings = {"components": {"launcher": False}}
        self.assertIs(mod.launcher_enabled(settings), False)
    
    def test_explicitly_true(self):
        """launcher = true → 启用。"""
        settings = {"components": {"launcher": True}}
        self.assertIs(mod.launcher_enabled(settings), True)


class TestOsdEnabled(unittest.TestCase):
    """osd 组件开关（契约 `:430`）。"""
    
    def test_default(self):
        """osd 默认 true。"""
        self.assertIs(mod.osd_enabled({}), True)
        self.assertIs(mod.osd_enabled({"components": {}}), True)
    
    def test_false(self):
        """osd = false → 音量/亮度 OSD 不显示。"""
        settings = {"components": {"osd": False}}
        self.assertIs(mod.osd_enabled(settings), False)


class TestNotificationsEnabled(unittest.TestCase):
    """notifications 组件开关（契约 `:431`）。"""
    
    def test_default(self):
        """notifications 默认 true。"""
        self.assertIs(mod.notifications_enabled({}), True)
    
    def test_false(self):
        """notifications = false → 通知守护不导出。"""
        settings = {"components": {"notifications": False}}
        self.assertIs(mod.notifications_enabled(settings), False)


class TestDockEnabled(unittest.TestCase):
    """dock 组件开关（契约 `:433`）。"""
    
    def test_default(self):
        """dock 默认 true。"""
        self.assertIs(mod.dock_enabled({}), True)
    
    def test_false(self):
        """dock = false → dock 不显示。"""
        settings = {"components": {"dock": False}}
        self.assertIs(mod.dock_enabled(settings), False)


class TestDesktopIconsEnabled(unittest.TestCase):
    """desktop_icons 组件开关（契约 `:434`）。"""
    
    def test_default(self):
        """desktop_icons 默认 false（唯一默认关的组件）。"""
        self.assertIs(mod.desktop_icons_enabled({}), False)
        self.assertIs(mod.desktop_icons_enabled({"components": {}}), False)
    
    def test_true(self):
        """desktop_icons = true → 创建桌面图标窗口。"""
        settings = {"components": {"desktop_icons": True}}
        self.assertIs(mod.desktop_icons_enabled(settings), True)


class TestScreensaverInhibitEnabled(unittest.TestCase):
    """screensaver_inhibit 组件开关（契约 `:435`）。"""
    
    def test_default(self):
        """screensaver_inhibit 默认 true。"""
        self.assertIs(mod.screensaver_inhibit_enabled({}), True)
    
    def test_false(self):
        """screensaver_inhibit = false → 应用不能抑制锁屏。"""
        settings = {"components": {"screensaver_inhibit": False}}
        self.assertIs(mod.screensaver_inhibit_enabled(settings), False)


class TestMultipleComponents(unittest.TestCase):
    """多个组件同时设置，各自独立生效。"""
    
    def test_multiple(self):
        settings = {
            "components": {
                "launcher": False,
                "osd": True,
                "notifications": False,
                "dock": True,
                "desktop_icons": True,
            }
        }
        self.assertIs(mod.launcher_enabled(settings), False)
        self.assertIs(mod.osd_enabled(settings), True)
        self.assertIs(mod.notifications_enabled(settings), False)
        self.assertIs(mod.dock_enabled(settings), True)
        self.assertIs(mod.desktop_icons_enabled(settings), True)


class TestGuardRails(unittest.TestCase):
    """护栏：防「承诺了但没实现」（项目已知病型）。"""
    
    def test_launcher_false_means_disabled(self):
        """launcher=false 必须真的返回 False，不能 hardcode True。"""
        settings = {"components": {"launcher": False}}
        result = mod.launcher_enabled(settings)
        self.assertIs(result, False, "launcher=false 必须返回 False")
    
    def test_osd_false_means_disabled(self):
        """osd=false 必须返回 False，不能静默忽略。"""
        settings = {"components": {"osd": False}}
        result = mod.osd_enabled(settings)
        self.assertIs(result, False, "osd=false 必须返回 False")
    
    def test_notifications_false_means_disabled(self):
        """notifications=false 必须返回 False。"""
        settings = {"components": {"notifications": False}}
        result = mod.notifications_enabled(settings)
        self.assertIs(result, False, "notifications=false 必须返回 False")
    
    def test_dock_false_means_disabled(self):
        """dock=false 必须返回 False。"""
        settings = {"components": {"dock": False}}
        result = mod.dock_enabled(settings)
        self.assertIs(result, False, "dock=false 必须返回 False")
    
    def test_return_type_is_bool_true(self):
        """返回值必须是 bool True，不能是 truthy 的其它类型（如 1 / "true"）。"""
        settings = {"components": {"launcher": True}}
        result = mod.launcher_enabled(settings)
        self.assertIsInstance(result, bool, "返回值必须是 bool")
        self.assertIs(result, True, "必须是 True 而不是 1")
    
    def test_return_type_is_bool_false(self):
        """返回值必须是 bool False，不能是 0 / None。"""
        settings = {"components": {"launcher": False}}
        result = mod.launcher_enabled(settings)
        self.assertIsInstance(result, bool, "返回值必须是 bool")
        self.assertIs(result, False, "必须是 False 而不是 0 / None")


if __name__ == "__main__":
    unittest.main()
