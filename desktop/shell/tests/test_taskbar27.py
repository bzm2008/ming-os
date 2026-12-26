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
        plan = layout27.layout((0, 0, 1280, 800), 10)
        self.assertEqual(plan.left, (20, 724, 160, 60))
        self.assertEqual(plan.middle, (377, 724, 526, 60))
        self.assertEqual(plan.right, (1008, 724, 252, 60))
        self.assertEqual(plan.strut(), [0, 0, 0, 76] + [0] * 6 + [20, 1259])
        self.assertEqual(plan.strut(2), [0, 0, 0, 152] + [0] * 6 + [40, 2519])
        self.assertEqual((plan.icon, plan.gap, plan.inset), (38, 12, 16))
        self.assertEqual((plan.start, plan.overview), ((50, 754), (150, 754)))
        self.assertEqual((plan.control, plan.power), ((1185, 754), (492, 679)))
        self.assertEqual([plan.center(i) for i in (0, 4, 6, 8)],
                         [(409, 754), (609, 754), (709, 754), (821, 754)])
        with self.assertRaises(IndexError):
            plan.center(10)

    def test_ming_text_size_does_not_scale_gaps_or_reduce_pointer_targets(self):
        css = ".section { font-size: 16px; padding: 8px; }"
        self.assertEqual(layout27.text_styles(css,1), css)
        self.assertIn("font-size: 20px; padding: 8px",layout27.text_styles(css,1.25))
        self.assertIn("font-size: 32px; padding: 8px",layout27.text_styles(css,2.0))
        for invalid in (None,False,"1.5",float("nan"),float("inf"),-.2):
            self.assertEqual(layout27.text_factor(invalid),1)
        for width,height in [(1024,768),(1280,800),(1366,768),(1920,1080)]:
            for mode in ("normal", "compact"):
                for scale in (1,1.25,1.5,1.75,2):
                    d=layout27.layout((130,44,width,height),10,{"size_mode":mode},scale)
                    self.assertGreaterEqual(d.capacity,10)
                    self.assertGreaterEqual(d.hit,44)
                    self.assertLess(d.middle[0]+d.middle[2],d.right[0])
                    self.assertLessEqual(d.panel_width+2*d.panel_left,width)
                    self.assertLessEqual(d.center_width+2*d.panel_left,width)
                    self.assertEqual(d.left[3],52 if mode=="compact" else 60)

    def test_smart_custom_and_touch_sizes(self):
        monitor = (125, 25, 1024, 768)
        small = layout27.layout(monitor, 10)
        self.assertEqual((small.left[3], small.icon, small.inset), (52, 32, 12))
        big = layout27.layout(monitor, 10, dict(size_mode="large"))
        self.assertEqual((big.left[3], big.icon, big.hit), (68, 44, 48))
        self.assertEqual(big.middle_y, 25 + 768 - 16 - 34)
        self.assertEqual(layout27.layout(monitor, 10, {"icon_size": 60}).icon, 60)
        self.assertEqual(layout27.preferences({"size_mode": [], "icon_size": True, "opacity": []}),
                         dict(size_mode="auto", icon_size=38, opacity=94))
        self.assertEqual(layout27.preferences({"icon_size": 200, "opacity": -5}),
                         dict(size_mode="custom", icon_size=96, opacity=35))

    def test_mixed_monitors_scaling_and_popover_edges(self):
        for width, height in ((1024, 768), (1280, 800), (1366, 768), (1920, 1080), (3840, 2160)):
            for factor in (1, 1.25, 1.5, 2):
                monitor = (240, 12, int(width / factor), int(height / factor))
                for mode in layout27.SIZE_MODES:
                    plan = layout27.layout(monitor, 100, dict(size_mode=mode, icon_size=96))
                    self.assertLess(plan.left[0] + plan.left[2], plan.middle[0])
                    self.assertLess(plan.middle[0] + plan.middle[2], plan.right[0])
                    self.assertEqual(plan.middle[1] + plan.reserve, monitor[1] + monitor[3])
                    for index in range(plan.capacity):
                        x, y = plan.center(index)
                        self.assertLessEqual(plan.middle[0], x - plan.hit // 2)
                        self.assertLessEqual(x + plan.hit // 2, plan.middle[0] + plan.middle[2])
                    for anchor in (32, plan.right[2] - 18):
                        shift = plan.popup_offset(anchor, plan.center_width)
                        x = plan.right[0] + anchor + shift - plan.center_width / 2
                        self.assertGreaterEqual(x, monitor[0] + 16)
                        self.assertLessEqual(x + plan.center_width, monitor[0] + monitor[2] - 16)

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
            target.window = mock.Mock()
            target._scale = target.window.get_scale_factor.return_value = 1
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
