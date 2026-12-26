"""三段任务栏的真尺寸、溢出菜单与全屏联动测试。"""

import os
import sys
import unittest
from unittest import mock
from types import SimpleNamespace
from contextlib import nullcontext

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
from ming_shell import dock_model, layout27, shell_model


class LayoutTests(unittest.TestCase):
    def test_reference(self):
        plan = layout27.layout((0, 0, 1440, 900), 9)
        self.assertEqual(plan.left, (22, 813, 179, 68))
        self.assertEqual(plan.middle, (433, 813, 573, 68))
        self.assertEqual(plan.right, (1131, 813, 287, 68))
        self.assertEqual(plan.strut(), [0, 0, 0, 87] + [0] * 6 + [22, 1417])
        self.assertEqual(plan.strut(2), [0, 0, 0, 174] + [0] * 6 + [44, 2835])

    def test_no_overlap(self):
        for width in (320, 480, 640, 719, 720, 800, 1024, 1159, 1160, 1280, 1920):
            for count in (1, 5, 9, 24, 100):
                plan = layout27.layout((125, 25, width, 768), count)
                left, middle, right = plan.left, plan.middle, plan.right
                self.assertGreater(left[0], 125)
                self.assertLess(left[0] + left[2], middle[0])
                self.assertLess(middle[0] + middle[2], right[0])
                self.assertLess(right[0] + right[2], 125 + width)
                self.assertLess(middle[1] + middle[3], 25 + 768)
                self.assertGreaterEqual(middle[2], min(count, plan.capacity) * plan.icon)

    def test_overflow_keeps_order_and_targets(self):
        items = [dock_model.DockItem(str(i), pinned=True, exec_argv=["app", str(i)])
                 for i in range(24)]
        items.append(dock_model.trash_item())
        visible = layout27.fold(layout27.fold(items, 14), 5)
        self.assertEqual(len(visible), 5)
        self.assertEqual(visible[:4] + visible[-1].folded, items)
        self.assertEqual(dock_model.decide_click(visible[-1]).reason, "overflow")
        self.assertEqual(dock_model.decide_click(visible[-1].folded[0]).exec_argv,
                         ["app", "4"])

    def test_fullscreen_preserves_visibility_intent(self):
        # 装配真实协调方法，仅 X11 读属性和 GTK 显示操作用替身。
        from test_dock_render import _install_fake_gi, _restore
        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import taskbar27 as bar
            state = shell_model.ShellState()
            service = SimpleNamespace(visibility=shell_model.DockVisibility(),
                                      emit_visibility_signal=mock.Mock())
            changes = []
            def apply(visible):
                state.dock_visible = visible
                changes.append(visible)
                return True
            app = SimpleNamespace(shell_service=service, shell_state=state,
                                  notifications=mock.Mock(), apply_set_dock_visible=apply)
            target = bar.Taskbar.__new__(bar.Taskbar)
            target.application, target.monitor = app, (0, 0, 1024, 768)
            target._display = target._lib = 1
            target._read_active = lambda: 42
            target.reveal = bar.Reveal()
            target._fullscreen_input = target._hover_timer = None
            with mock.patch.object(bar, "FullscreenInput", side_effect=lambda lib, xid: mock.Mock(xid=xid)), \
                    mock.patch.object(bar, "GLib"), \
                    mock.patch.object(bar.dock, "monitor_geometry", return_value=target.monitor), \
                    mock.patch.object(bar.x11, "_XErrorTrap", return_value=nullcontext()), \
                    mock.patch.object(bar.dock, "_intern", return_value=33), \
                    mock.patch.object(bar.dock, "get_property") as read:
                for full in (True, True, False, True, False):
                    if len(changes) == 3:
                        service.visibility.apply(False, state.fullscreen_count)
                    read.return_value = (4, 32, [33] if full else [])
                    bar.Taskbar._check_screen(target)
            self.assertEqual(changes, [False, True, False])
            self.assertEqual(state.fullscreen_count, 0)
            self.assertEqual(service.emit_visibility_signal.call_count, 3)
        finally:
            _restore(saved)
