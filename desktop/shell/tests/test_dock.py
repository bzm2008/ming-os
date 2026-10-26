# 职责：dock 策略层（ming_shell/dock_model.py）的**纯逻辑单测** —— 不需要 GTK、
#       不需要 X server、不需要 Linux。macOS 上 `python3 -m unittest` 直接跑。
#       覆盖：settings 契约键钳制、角标文案、窗口分组/排序、点击决策、
#             多窗口循环（含回绕）、像素布局（居中/压缩间距/溢出）、
#             WM_CLASS → 应用解析（契约 §6.4 优先级链）、.desktop 解析、
#             strut 与 dock 窗口几何。
# 契约：docs/design/ming-desktop-config-schema.md §1.4 dock.* / §2.3 dock 布局
#       docs/design/ming-desktop-ewmh-matrix.md §2.2/§2.4/§6.4
#       Desktop Entry Specification（Exec 字段码、[Desktop Entry] 组）
# 状态：M3 第 2 步（dock 策略层；呈现层 dock.py 仍是 skeleton）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_dock.py' -v
#
# 说明：本文件只测**已存在的实现**，不修改 dock_model.py。文末 TestKnownBugs
#       一组用 @unittest.expectedFailure 固定了 4 类已发现的缺陷（见各组注释）。
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import dock_model as dm     # noqa: E402


# ---------------------------------------------------------------------------
# 测试夹具：造 WindowInfo / DesktopEntry 的短构造器
# ---------------------------------------------------------------------------
def win(xid, instance="firefox", klass="Firefox", **kw):
    return dm.WindowInfo(xid, instance, klass, **kw)


def three_windows(instance="firefox", klass="Firefox", start=1):
    return [win(start + i, instance, klass) for i in range(3)]


def firefox_entry():
    return dm.parse_desktop(
        "[Desktop Entry]\n"
        "Name=Firefox\n"
        "GenericName=Web Browser\n"
        "Icon=firefox\n"
        "Exec=firefox %u\n"
        "Type=Application\n"
        "StartupWMClass=Navigator\n",
        app_id="org.mozilla.firefox", desktop_file="firefox.desktop")


def item(count, xids=None, key="k", **kw):
    """造一个 DockItem；xids 缺省为 1..count（与 build_dock_items 的产出形态一致）。"""
    if xids is None:
        xids = list(range(1, count + 1))
    return dm.DockItem(key, count=count, xids=xids, **kw)


# ---------------------------------------------------------------------------
# A. normalize_settings —— 契约 §1.4 的键钳制（契约 §0.1：越界回退，不崩溃）
# ---------------------------------------------------------------------------
class TestNormalizeSettings(unittest.TestCase):
    def test_empty_dict_fills_all_defaults(self):
        got = dm.normalize_settings({})
        self.assertIs(got["visible"], True)
        self.assertEqual(got["position"], "bottom")
        self.assertEqual(got["icon_size"], 48)
        self.assertEqual(got["hide_mode"], "intellihide")
        # 返回的是完整字典（契约 §1.4 的全部键都在）
        self.assertEqual(set(got), set(dm.DEFAULT_SETTINGS))

    def test_none_settings_is_not_fatal(self):
        self.assertEqual(dm.normalize_settings(None), dm.DEFAULT_SETTINGS)

    def test_position_top_is_clamped_to_default(self):
        # POSITIONS 不含 top（契约：不支持 top，避免与顶栏冲突）→ 回退默认 bottom
        got = dm.normalize_settings({"position": "top"})
        self.assertEqual(got["position"], "bottom")
        self.assertNotIn("top", dm.POSITIONS)
        self.assertEqual(dm.normalize_settings({"position": "left"})["position"], "left")
        self.assertEqual(dm.normalize_settings({"position": "right"})["position"], "right")

    def test_icon_size_clamped_to_contract_range(self):
        self.assertEqual(dm.normalize_settings({"icon_size": 999})["icon_size"],
                         dm.ICON_SIZE_MAX)
        self.assertEqual(dm.normalize_settings({"icon_size": 1})["icon_size"],
                         dm.ICON_SIZE_MIN)
        # 合法值原样保留
        self.assertEqual(dm.normalize_settings({"icon_size": 64})["icon_size"], 64)
        self.assertEqual((dm.ICON_SIZE_MIN, dm.ICON_SIZE_MAX, dm.ICON_SIZE_DEFAULT),
                         (32, 96, 48))

    def test_hide_delay_clamped_to_0_2000(self):
        self.assertEqual(dm.normalize_settings({"hide_delay": 5000})["hide_delay"], 2000)
        self.assertEqual(dm.normalize_settings({"hide_delay": -1})["hide_delay"], 0)
        self.assertEqual(dm.normalize_settings({"hide_delay": 300})["hide_delay"], 300)
        # 非数字 → 回退 0（_clamp_int 的 default），不抛异常
        self.assertEqual(dm.normalize_settings({"hide_delay": "abc"})["hide_delay"], 0)

    def test_max_items_clamped(self):
        self.assertEqual(dm.normalize_settings({"max_items": 999})["max_items"],
                         dm.MAX_ITEMS_MAX)
        self.assertEqual(dm.normalize_settings({"max_items": 1})["max_items"],
                         dm.MAX_ITEMS_MIN)

    def test_unknown_keys_dropped_known_kept(self):
        got = dm.normalize_settings({"bogus": 1, "icon_size": 64})
        self.assertNotIn("bogus", got)
        self.assertEqual(got["icon_size"], 64)

    def test_boolean_flags_are_coerced(self):
        # bool() 语义：非空字符串为 True（"false" 也是 True —— 见 TestKnownBugs）
        self.assertIs(dm.normalize_settings({"visible": 0})["visible"], False)
        self.assertIs(dm.normalize_settings({"zoom": 1})["zoom"], True)
        self.assertIs(dm.normalize_settings({})["zoom"], False)   # 出厂默认关（文件头 ①）


# ---------------------------------------------------------------------------
# B. badge_text —— 角标文案（实现判断：0/1 不显示，>99 封顶 "99+"）
# ---------------------------------------------------------------------------
class TestBadgeText(unittest.TestCase):
    def test_zero_and_one_show_nothing(self):
        self.assertEqual(dm.badge_text(0), "")
        # 1 个窗口不显示角标：运行指示点已经在说"在跑"，角标只表达"不止一个"
        self.assertEqual(dm.badge_text(1), "")

    def test_two_through_badge_max_are_plain_numbers(self):
        self.assertEqual(dm.badge_text(2), "2")
        self.assertEqual(dm.badge_text(3), "3")
        self.assertEqual(dm.badge_text(99), "99")
        self.assertEqual(dm.badge_text(dm.BADGE_MAX), "99")

    def test_above_badge_max_is_capped(self):
        self.assertEqual(dm.BADGE_MAX, 99)
        self.assertEqual(dm.badge_text(100), "99+")
        self.assertEqual(dm.badge_text(1000), "99+")

    def test_degenerate_inputs(self):
        self.assertEqual(dm.badge_text(0), "")
        self.assertEqual(dm.badge_text(-5), "")     # 负数按 <=1 处理
        self.assertEqual(dm.badge_text(None), "")


# ---------------------------------------------------------------------------
# C. build_dock_items —— 分组与排序（契约 §2.3：固定项在前，运行区按首次出现）
# ---------------------------------------------------------------------------
class TestBuildDockItems(unittest.TestCase):
    def test_empty_client_list_and_no_pinned(self):
        # 空 _NET_CLIENT_LIST 不崩，且没有项
        self.assertEqual(dm.build_dock_items([], [], []), [])

    def test_single_window(self):
        items = dm.build_dock_items([], [win(1)], [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].count, 1)
        self.assertEqual(items[0].xids, [1])
        self.assertTrue(items[0].running)
        self.assertFalse(items[0].pinned)
        self.assertEqual(items[0].region, dm.REGION_RUNNING)
        # 匹配不到 .desktop → 契约 §6.4 兜底 key + 占位图标
        self.assertEqual(items[0].key, "wmclass:firefox")
        self.assertEqual(items[0].icon, dm.PLACEHOLDER_ICON)

    def test_three_same_wm_class_merged_into_one_item(self):
        items = dm.build_dock_items([], three_windows(), [])
        self.assertEqual(len(items), 1)                 # 合并成一个图标
        self.assertEqual(items[0].count, 3)             # + 角标数字
        self.assertEqual(items[0].badge, "3")
        self.assertEqual(items[0].xids, [1, 2, 3])      # 顺序 = _NET_CLIENT_LIST 序
        self.assertEqual(items[0].window_count, 3)

    def test_two_different_classes_make_two_items(self):
        windows = [win(1, "firefox", "Firefox"), win(2, "gedit", "Gedit")]
        items = dm.build_dock_items([], windows, [])
        self.assertEqual(len(items), 2)
        self.assertEqual([i.key for i in items], ["wmclass:firefox", "wmclass:gedit"])
        self.assertEqual([i.count for i in items], [1, 1])

    def test_pinned_but_not_running(self):
        items = dm.build_dock_items(
            [("org.mozilla.firefox", "firefox.desktop")], [], [firefox_entry()])
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].pinned)
        self.assertFalse(items[0].running)
        self.assertEqual(items[0].count, 0)
        self.assertEqual(items[0].badge, "")
        self.assertEqual(items[0].region, dm.REGION_PINNED)
        self.assertEqual(items[0].name, "Firefox")
        self.assertEqual(items[0].icon, "firefox")
        self.assertEqual(items[0].indicator, "none")

    def test_pinned_and_running_stays_in_pinned_region(self):
        items = dm.build_dock_items(
            [("org.mozilla.firefox", "firefox.desktop")],
            [win(7)], [firefox_entry()], active_xid=7)
        self.assertEqual(len(items), 1)                 # 不重复出现
        got = items[0]
        self.assertTrue(got.pinned)
        self.assertTrue(got.running)
        self.assertEqual(got.count, 1)
        self.assertEqual(got.region, dm.REGION_PINNED)  # 仍留在固定区
        self.assertTrue(got.active)                     # _NET_ACTIVE_WINDOW 命中
        self.assertEqual(got.indicator, "on")

    def test_pinned_missing_desktop_is_invalid_but_kept(self):
        # 契约 §2.3：保留条目 + 置灰，不自动删除
        items = dm.build_dock_items([("os.ming.app.gone", "gone.desktop")], [], [])
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0].invalid)
        self.assertEqual(items[0].icon, dm.PLACEHOLDER_ICON)
        self.assertEqual(items[0].exec_argv, [])
        self.assertEqual(dm.decide_click(items[0]).action, dm.ACTION_NONE)

    def test_pinned_order_is_display_order(self):
        pinned = [("os.ming.app.b", "b.desktop"), ("os.ming.app.a", "a.desktop")]
        items = dm.build_dock_items(pinned, [], [])
        self.assertEqual([i.key for i in items], ["os.ming.app.b", "os.ming.app.a"])

    def test_pinned_first_then_running(self):
        windows = [win(1, "gedit", "Gedit")]
        items = dm.build_dock_items(
            [("org.mozilla.firefox", "firefox.desktop")], windows, [firefox_entry()])
        self.assertEqual([i.pinned for i in items], [True, False])
        self.assertEqual(items[1].key, "wmclass:gedit")

    def test_running_order_follows_first_appearance(self):
        windows = [win(1, "gedit", "Gedit"), win(2, "firefox", "Firefox"),
                   win(3, "gedit", "Gedit")]
        items = dm.build_dock_items([], windows, [])
        self.assertEqual([i.key for i in items], ["wmclass:gedit", "wmclass:firefox"])
        self.assertEqual([i.count for i in items], [2, 1])
        self.assertEqual(items[0].first_seen, 0)
        self.assertEqual(items[1].first_seen, 1)

    def test_show_running_false_hides_unpinned(self):
        items = dm.build_dock_items(
            [("org.mozilla.firefox", "firefox.desktop")],
            [win(1, "gedit", "Gedit")], [firefox_entry()], show_running=False)
        self.assertEqual([i.key for i in items], ["org.mozilla.firefox"])
        self.assertFalse(items[0].running)

    def test_show_trash_appends_trash_item(self):
        items = dm.build_dock_items([], [], [], show_trash=True)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].key, dm.TRASH_KEY)
        self.assertEqual(items[0].region, dm.REGION_TRASH)
        self.assertEqual(items[0].icon, dm.TRASH_ICON)
        self.assertFalse(items[0].running)

    def test_max_items_folds_tail_into_overflow(self):
        pinned = [("p%d" % i, "p%d.desktop" % i) for i in range(6)]
        items = dm.build_dock_items(pinned, [], [], max_items=4)
        self.assertEqual(len(items), 4)                  # 3 项 + 1 个"更多"
        self.assertEqual(items[-1].key, dm.OVERFLOW_KEY)
        self.assertEqual(items[-1].name, "更多")
        self.assertEqual(items[-1].count, 3)             # 被折叠的应用数
        self.assertEqual(items[-1].badge, "3")

    def test_default_limit_keeps_six_pinned(self):
        pinned = dm.default_pinned()
        self.assertEqual(len(pinned), 6)
        self.assertEqual(len(dm.build_dock_items(pinned, [], [])), 6)

    def test_indices_are_contiguous(self):
        windows = [win(1, "gedit", "Gedit"), win(2, "firefox", "Firefox")]
        items = dm.build_dock_items(
            [("org.mozilla.firefox", "firefox.desktop")], windows, [firefox_entry()])
        self.assertEqual([i.index for i in items], list(range(len(items))))

    def test_non_dockable_windows_are_filtered(self):
        windows = [win(1, "a", "A", skip_taskbar=True),
                   win(2, "b", "B", window_type="_NET_WM_WINDOW_TYPE_DOCK"),
                   win(3, "c", "C", window_type="_NET_WM_WINDOW_TYPE_TOOLTIP"),
                   win(4, "d", "D")]
        items = dm.build_dock_items([], windows, [])
        self.assertEqual([i.key for i in items], ["wmclass:d"])
        self.assertFalse(dm.is_dockable(None))

    def test_active_xid_marks_only_matching_item(self):
        windows = [win(1, "firefox", "Firefox"), win(2, "gedit", "Gedit")]
        items = dm.build_dock_items([], windows, [], active_xid=2)
        self.assertEqual([i.active for i in items], [False, True])
        # active_xid=0 / None 都表示"没有激活窗口"
        self.assertEqual([i.active for i in dm.build_dock_items([], windows, [], active_xid=0)],
                         [False, False])
        self.assertEqual([i.active for i in dm.build_dock_items([], windows, [])],
                         [False, False])

    def test_count_matches_xids_length(self):
        items = dm.build_dock_items([], three_windows(), [])
        for got in items:
            self.assertEqual(got.count, len(got.xids))


# ---------------------------------------------------------------------------
# D. decide_click / next_cycle_index —— 无窗口启动 / 单窗口激活 / 多窗口循环
# ---------------------------------------------------------------------------
class TestDecideClick(unittest.TestCase):
    def test_no_window_launches(self):
        decision = dm.decide_click(item(0, xids=[], exec_argv=["firefox", "%u"][:1]))
        self.assertEqual(decision.action, dm.ACTION_LAUNCH)
        self.assertEqual(decision.exec_argv, ["firefox"])

    def test_no_window_and_no_exec_is_none(self):
        # 没有窗口也没有启动命令 → 什么也不做（绝不能静默失败地"启动"）
        decision = dm.decide_click(item(0, xids=[]))
        self.assertEqual(decision.action, dm.ACTION_NONE)
        self.assertEqual(decision.reason, "no-window-no-exec")

    def test_single_window_activates(self):
        decision = dm.decide_click(item(1, xids=[42]))
        self.assertEqual(decision.action, dm.ACTION_ACTIVATE)
        self.assertEqual(decision.window, 42)
        self.assertEqual(decision.cycle_index, 0)
        self.assertEqual(decision.cycle_total, 1)

    def test_three_windows_cycle(self):
        decision = dm.decide_click(item(3, xids=[11, 22, 33]))
        self.assertEqual(decision.action, dm.ACTION_CYCLE)
        self.assertEqual(decision.cycle_total, 3)
        self.assertEqual(decision.cycle_index, 0)        # last_index=-1 → 从 0 开始
        self.assertEqual(decision.window, 11)
        self.assertEqual(decision.reason, "multi-window")

    def test_cycle_advances_then_wraps(self):
        target = item(3, xids=[11, 22, 33])
        self.assertEqual(dm.decide_click(target, last_index=0).cycle_index, 1)
        self.assertEqual(dm.decide_click(target, last_index=1).cycle_index, 2)
        # 回绕是关键：最后一个窗口的"下一个"必须回到 0，否则最后一个是死路
        self.assertEqual(dm.decide_click(target, last_index=2).cycle_index, 0)
        self.assertEqual(dm.decide_click(target, last_index=2).window, 11)

    def test_next_cycle_index_progression_and_wrap(self):
        self.assertEqual([dm.next_cycle_index(i, 3) for i in range(3)], [1, 2, 0])
        self.assertEqual(dm.next_cycle_index(0, 2), 1)
        self.assertEqual(dm.next_cycle_index(1, 2), 0)

    def test_next_cycle_index_initial_behavior(self):
        # last_index=-1（首次点击）→ 0；越界的 last_index 同样回落到 0
        self.assertEqual(dm.next_cycle_index(-1, 3), 0)
        self.assertEqual(dm.next_cycle_index(3, 3), 0)
        self.assertEqual(dm.next_cycle_index(99, 3), 0)
        self.assertEqual(dm.next_cycle_index(None, 3), 0)

    def test_next_cycle_index_uses_active_window_when_no_history(self):
        # 当前激活窗口在应用内 → 从它的下一个开始
        self.assertEqual(dm.next_cycle_index(-1, 3, active_index=1), 2)
        self.assertEqual(dm.next_cycle_index(-1, 3, active_index=2), 0)   # 回绕
        self.assertEqual(dm.next_cycle_index(-1, 3, active_index=None), 0)
        # 显式的 last_index 优先于 active_index
        self.assertEqual(dm.next_cycle_index(0, 3, active_index=2), 1)

    def test_next_cycle_index_degenerate_counts(self):
        self.assertEqual(dm.next_cycle_index(-1, 0), -1)
        self.assertEqual(dm.next_cycle_index(0, 0), -1)
        self.assertEqual(dm.next_cycle_index(-1, 1), 0)
        self.assertEqual(dm.next_cycle_index(5, 1), 0)

    def test_decide_click_uses_active_xid_for_initial_cycle(self):
        # 首次点击时，当前激活窗口的"下一个"才是用户期望的切换目标
        decision = dm.decide_click(item(3, xids=[11, 22, 33]), active_xid=22)
        self.assertEqual(decision.cycle_index, 2)
        self.assertEqual(decision.window, 33)

    def test_invalid_item_does_nothing(self):
        decision = dm.decide_click(dm.DockItem("gone", invalid=True, count=0))
        self.assertEqual(decision.action, dm.ACTION_NONE)
        self.assertEqual(decision.reason, "invalid-desktop")

    def test_none_item_does_nothing(self):
        decision = dm.decide_click(None)
        self.assertEqual(decision.action, dm.ACTION_NONE)
        self.assertEqual(decision.reason, "no-item")

    def test_trash_item_launches_only_with_exec(self):
        self.assertEqual(dm.decide_click(dm.trash_item()).action, dm.ACTION_NONE)
        with_exec = dm.DockItem(dm.TRASH_KEY, region=dm.REGION_TRASH,
                                exec_argv=["ming-files", "trash:///"])
        decision = dm.decide_click(with_exec)
        self.assertEqual(decision.action, dm.ACTION_LAUNCH)
        self.assertEqual(decision.reason, "trash")


# ---------------------------------------------------------------------------
# E. layout_items —— 居中 / 压缩间距 / 溢出（纯像素，零 GTK）
# ---------------------------------------------------------------------------
class TestLayoutItems(unittest.TestCase):
    def test_three_items_are_laid_out_left_to_right(self):
        slots, spacing, overflow = dm.layout_items(3, 48, 8, 800)
        self.assertEqual([s.start for s in slots], [320, 376, 432])
        self.assertEqual([s.size for s in slots], [48, 48, 48])
        self.assertEqual([s.index for s in slots], [0, 1, 2])
        self.assertEqual(spacing, 8)
        self.assertFalse(overflow)
        # 步长 = item_size + spacing
        self.assertEqual(slots[1].start - slots[0].start, 48 + 8)

    def test_zero_items_returns_empty(self):
        slots, spacing, overflow = dm.layout_items(0, 48, 8, 800)
        self.assertEqual(slots, [])
        self.assertEqual(spacing, 8)
        self.assertFalse(overflow)

    def test_single_item_is_centered(self):
        slots, _, overflow = dm.layout_items(1, 48, 8, 800)
        self.assertEqual(len(slots), 1)
        # (800 - 48) // 2 = 376 —— 居中
        self.assertEqual(slots[0].start, 376)
        self.assertFalse(overflow)

    def test_items_are_centered_as_a_block(self):
        slots, _, _ = dm.layout_items(3, 48, 8, 800)
        needed = 3 * 48 + 2 * 8
        left = slots[0].start
        right = 800 - (slots[-1].start + slots[-1].size)
        self.assertEqual(left, right)                 # 两侧留白相等
        self.assertEqual(left, (800 - needed) // 2)

    def test_overflow_shrinks_spacing_then_flags_overflow(self):
        # 20 项 × 48 = 960 > 200：先压间距到 0，仍放不下 → overflow=True，从 0 起排
        slots, spacing, overflow = dm.layout_items(20, 48, 8, 200)
        self.assertEqual(len(slots), 20)
        self.assertEqual(spacing, 0)
        self.assertTrue(overflow)
        self.assertEqual(slots[0].start, 0)
        # 硬约束：图标不得重叠（步长 >= item_size）
        for prev, cur in zip(slots, slots[1:]):
            self.assertGreaterEqual(cur.start - prev.start, 48)

    def test_spacing_is_shrunk_before_overflow(self):
        # 5 × 48 = 240；可用 260 → 间距 8 时总宽 272 放不下，压到 5 刚好放下
        slots, spacing, overflow = dm.layout_items(5, 48, 8, 260)
        self.assertEqual(spacing, 5)
        self.assertFalse(overflow)
        self.assertEqual(slots[-1].start + slots[-1].size, 260)

    def test_exact_fit_is_not_overflow(self):
        slots, spacing, overflow = dm.layout_items(3, 48, 8, 160)
        self.assertFalse(overflow)
        self.assertEqual(spacing, 8)
        self.assertEqual(slots[0].start, 0)

    def test_margin_reduces_usable_width(self):
        slots, _, overflow = dm.layout_items(3, 48, 8, 800, margin=10)
        self.assertFalse(overflow)
        # usable = 800 - 20 = 780；needed = 160 → start = 10 + (780-160)//2 = 320
        self.assertEqual([s.start for s in slots], [320, 376, 432])

    def test_negative_count_and_zero_available_do_not_crash(self):
        self.assertEqual(dm.layout_items(-3, 48, 8, 800)[0], [])
        slots, spacing, overflow = dm.layout_items(2, 48, 8, 0)
        self.assertTrue(overflow)
        self.assertEqual(spacing, 0)
        self.assertEqual(slots[0].start, 0)


# ---------------------------------------------------------------------------
# F. resolve_app / parse_desktop —— 契约 §6.4 优先级链 + Desktop Entry 规范
# ---------------------------------------------------------------------------
class TestResolveApp(unittest.TestCase):
    def test_class_exact_match(self):
        entry = firefox_entry()
        self.assertEqual(dm.resolve_app("firefox", "Firefox", [entry]),
                         "org.mozilla.firefox")
        # dict 形态也接受
        self.assertEqual(dm.resolve_app("firefox", "Firefox",
                                        {"org.mozilla.firefox": entry}),
                         "org.mozilla.firefox")

    def test_startup_wm_class_has_highest_priority(self):
        entry = firefox_entry()          # StartupWMClass=Navigator
        self.assertEqual(dm.resolve_app("whatever", "Navigator", [entry]),
                         "org.mozilla.firefox")
        self.assertEqual(dm.resolve_app("Navigator", "Navigator", [entry]),
                         "org.mozilla.firefox")

    def test_unknown_app_falls_back_to_wmclass_key(self):
        # 契约 §6.4：匹配失败不得隐藏窗口，用 WM_CLASS.class 原样显示
        self.assertEqual(dm.resolve_app("foo", "Bar", [firefox_entry()]), "wmclass:bar")
        # 兜底 key 稳定 → 未知应用的多窗口仍能合并成一项
        windows = [win(1, "foo", "Bar"), win(2, "foo", "Bar")]
        self.assertEqual(len(dm.build_dock_items([], windows, [])), 1)

    def test_empty_wm_class_resolves_to_empty(self):
        self.assertEqual(dm.resolve_app("", "", [firefox_entry()]), "")
        self.assertEqual(dm.resolve_app(None, None, []), "")

    def test_single_wm_class_string_is_duplicated(self):
        # 畸形 WM_CLASS（只有一个串）→ instance 与 class 同值
        self.assertEqual(dm.normalize_wm_class("Firefox", ""), ("Firefox", "Firefox"))
        self.assertEqual(dm.normalize_wm_class("", "Firefox"), ("Firefox", "Firefox"))
        self.assertEqual(dm.normalize_wm_class(None, None), ("", ""))


class TestParseDesktop(unittest.TestCase):
    def test_normal_text_yields_name_icon_exec(self):
        entry = firefox_entry()
        self.assertEqual(entry.name, "Firefox")
        self.assertEqual(entry.icon, "firefox")
        self.assertEqual(entry.exec_argv, ["firefox"])   # %u 已被剥掉
        self.assertEqual(entry.app_id, "org.mozilla.firefox")
        self.assertEqual(entry.desktop_file, "firefox.desktop")
        self.assertEqual(entry.type, "Application")
        self.assertEqual(entry.startup_wm_class, "Navigator")
        self.assertFalse(entry.missing_name)
        self.assertFalse(entry.missing_icon)
        self.assertEqual(entry.display_name, "Firefox")

    def test_missing_icon_uses_single_placeholder(self):
        entry = dm.parse_desktop("[Desktop Entry]\nName=X\n", app_id="x")
        self.assertTrue(entry.missing_icon)
        self.assertEqual(entry.icon, dm.PLACEHOLDER_ICON)
        self.assertFalse(entry.missing_name)

    def test_missing_name_falls_back_to_generic_then_app_id_tail(self):
        entry = dm.parse_desktop("[Desktop Entry]\nGenericName=Browser\n",
                                 app_id="os.ming.app.browser")
        self.assertTrue(entry.missing_name)
        self.assertEqual(entry.display_name, "Browser")
        bare = dm.parse_desktop("[Desktop Entry]\nIcon=i\n", app_id="os.ming.app.files")
        self.assertEqual(bare.display_name, "files")     # app_id 尾段

    def test_exec_field_codes_are_stripped(self):
        self.assertEqual(dm.parse_exec("ming-files %U"), ["ming-files"])
        self.assertEqual(dm.parse_exec("app %f %F %u %U %d %D %n %N %i %c %k %v %m"),
                         ["app"])
        self.assertEqual(dm.parse_exec('sh -c "a b" %f'), ["sh", "-c", "a b"])
        self.assertEqual(dm.parse_exec(""), [])
        # 畸形（引号不闭合）→ 朴素切分，绝不抛异常
        self.assertEqual(dm.parse_exec('bad "unclosed'), ["bad", '"unclosed'])

    def test_only_desktop_entry_group_is_read(self):
        text = ("[Desktop Entry]\nName=Main\n"
                "[Desktop Action new-window]\nName=New Window\nExec=firefox --new\n")
        entry = dm.parse_desktop(text, app_id="x")
        self.assertEqual(entry.name, "Main")
        self.assertEqual(entry.exec_argv, [])

    def test_empty_or_group_less_text_is_invalid_but_safe(self):
        for text in ("", "[Other]\nName=X\n", "# only comment\n"):
            entry = dm.parse_desktop(text)
            self.assertTrue(entry.missing_name)
            self.assertTrue(entry.missing_icon)
            self.assertEqual(entry.icon, dm.PLACEHOLDER_ICON)

    def test_first_duplicate_key_wins(self):
        # 规范：同名键取第一次出现
        entry = dm.parse_desktop("[Desktop Entry]\nName=First\nName=Second\n")
        self.assertEqual(entry.name, "First")

    def test_boolean_keys(self):
        entry = dm.parse_desktop("[Desktop Entry]\nName=X\nNoDisplay=true\nTerminal=1\n")
        self.assertTrue(entry.no_display)
        self.assertTrue(entry.terminal)


# ---------------------------------------------------------------------------
# G. 其它：空 client list、strut、几何、高亮
# ---------------------------------------------------------------------------
class TestStrutAndGeometry(unittest.TestCase):
    def test_empty_client_list_does_not_crash(self):
        self.assertEqual(dm.build_dock_items([], [], []), [])
        self.assertEqual(dm.build_dock_items(dm.default_pinned(), [], []).__len__(), 6)

    def test_strut_for_each_position(self):
        width, height, thickness = 1920, 1080, 60
        # EWMH 顺序：left, right, top, bottom, 然后四个起止区间
        bottom = dm.strut_values("bottom", width, height, thickness)
        self.assertEqual(bottom, (0, 0, 0, 60, 0, 1079, 0, 1079, 0, 1919, 0, 1919))
        left = dm.strut_values("left", width, height, thickness)
        self.assertEqual(left, (60, 0, 0, 0, 0, 1079, 0, 1079, 0, 1919, 0, 1919))
        right = dm.strut_values("right", width, height, thickness)
        self.assertEqual(right, (0, 60, 0, 0, 0, 1079, 0, 1079, 0, 1919, 0, 1919))

    def test_strut_zero_thickness_clears_everything(self):
        # 隐藏 / 全屏时必须清零（契约 §1.4 hide_mode 硬约束）
        self.assertEqual(dm.strut_values("bottom", 1920, 1080, 0), (0,) * 12)
        self.assertEqual(len(dm.strut_values("left", 1920, 1080, 60)), 12)

    def test_dock_geometry_per_position(self):
        self.assertEqual(dm.dock_geometry(0, 0, 1920, 1080, "bottom", 60),
                         (0, 1020, 1920, 60))
        self.assertEqual(dm.dock_geometry(0, 0, 1920, 1080, "left", 60),
                         (0, 0, 60, 1080))
        self.assertEqual(dm.dock_geometry(0, 0, 1920, 1080, "right", 60),
                         (1860, 0, 60, 1080))
        self.assertEqual(dm.dock_geometry(0, 0, 1920, 1080, "bottom", 60, inset=8),
                         (8, 1020, 1904, 60))

    def test_axis_extent_and_thickness(self):
        self.assertEqual(dm.dock_axis_extent("bottom", 1920, 1080), 1920)
        self.assertEqual(dm.dock_axis_extent("left", 1920, 1080), 1080)
        self.assertEqual(dm.dock_axis_extent("right", 1920, 1080), 1080)
        self.assertEqual(dm.dock_thickness(48), 74)       # 48 + 2*12 + 2*1
        self.assertEqual(dm.dock_thickness(48, padding=6, border=0), 60)


class TestHighlight(unittest.TestCase):
    def test_highlighted_key(self):
        items = [dm.DockItem("a", xids=[1]), dm.DockItem("b", xids=[2, 3])]
        self.assertEqual(dm.highlighted_key(2, items), "b")
        self.assertEqual(dm.highlighted_key(1, items), "a")
        self.assertIsNone(dm.highlighted_key(99, items))
        self.assertIsNone(dm.highlighted_key(None, items))
        self.assertIsNone(dm.highlighted_key(0, items))

    def test_apply_active_reports_change(self):
        items = [dm.DockItem("a", xids=[1]), dm.DockItem("b", xids=[2])]
        self.assertTrue(dm.apply_active(items, 2))
        self.assertEqual([i.active for i in items], [False, True])
        self.assertFalse(dm.apply_active(items, 2))       # 无变化 → 不重绘
        self.assertTrue(dm.apply_active(items, 0))
        self.assertEqual([i.active for i in items], [False, False])


class TestConstants(unittest.TestCase):
    def test_contract_constants(self):
        self.assertEqual(dm.ACTION_LAUNCH, "launch")
        self.assertEqual(dm.ACTION_ACTIVATE, "activate")
        self.assertEqual(dm.ACTION_CYCLE, "cycle")
        self.assertEqual(dm.ACTION_NONE, "none")
        self.assertEqual(dm.BADGE_MAX, 99)
        self.assertEqual((dm.ICON_SIZE_MIN, dm.ICON_SIZE_MAX, dm.ICON_SIZE_DEFAULT),
                         (32, 96, 48))
        self.assertEqual(dm.POSITIONS, ("bottom", "left", "right"))
        self.assertEqual(dm.HIDE_MODES, ("never", "intellihide", "autohide"))
        self.assertEqual(dm.PLACEHOLDER_ICON, "application-x-executable-symbolic")

    def test_default_pinned_matches_contract(self):
        pinned = dm.default_pinned()
        self.assertEqual(len(pinned), 6)
        self.assertEqual(pinned[0][0], "os.ming.app.launcher")   # launcher 始终第一项
        self.assertEqual(dm.UNREMOVABLE_APP_IDS, ("os.ming.app.launcher",))
        for app_id, desktop_file in pinned:
            self.assertTrue(app_id.startswith("os.ming.app."))
            self.assertTrue(desktop_file.endswith(".desktop"))

    def test_normalize_pinned_accepts_both_forms(self):
        self.assertEqual(dm.normalize_pinned(["a", ("b", "b.desktop")]),
                         [("a", ""), ("b", "b.desktop")])
        self.assertEqual(dm.normalize_pinned(["a", "a", "", None, "c"]),
                         [("a", ""), ("c", "")])                # 去重 + 丢弃空项
        self.assertEqual(dm.normalize_pinned(None), [])


# ---------------------------------------------------------------------------
# 已发现的缺陷：**不修改 dock_model.py**，用 expectedFailure 把行为钉住。
# 一旦实现被修好，这些用例会变成 "unexpected success"（unittest 会报告），
# 提醒把装饰器摘掉。
# ---------------------------------------------------------------------------
class TestKnownBugs(unittest.TestCase):
    @unittest.expectedFailure
    def test_bug_startup_wm_class_should_beat_lower_priority_case_insensitively(self):
        """缺陷 1：StartupWMClass 的大小写不敏感匹配被低优先级 key 抢先。

        resolve_app 的扫描顺序是 for case_sensitive in (True, False)，而层内顺序是
        (klass,0),(instance,0),(klass,1),(klass,2)... 于是"大小写敏感的 priority 1/2"
        会压在"大小写不敏感的 priority 0（StartupWMClass）"之上 —— 与文档写的
        "StartupWMClass 单独最高、0 层永远压过 1/2 层"矛盾。

        期望：app.a（StartupWMClass=Navigator，大小写不同应命中）
        实际：app.b（文件名 navigator.desktop 精确命中）
        """
        a = dm.parse_desktop("[Desktop Entry]\nName=A\nStartupWMClass=Navigator\n",
                             app_id="app.a", desktop_file="a.desktop")
        b = dm.parse_desktop("[Desktop Entry]\nName=B\n",
                             app_id="app.b", desktop_file="navigator.desktop")
        self.assertEqual(dm.resolve_app("navigator", "navigator", [a, b]), "app.a")

    @unittest.expectedFailure
    def test_bug_overflow_item_click_raises_indexerror(self):
        """缺陷 2：max_items 折叠出的"更多"项一点击就抛 IndexError。

        build_dock_items 造 OVERFLOW_KEY 项时给了 count=被折叠数、xids=[]，
        decide_click 看到 count>=2 走 ACTION_CYCLE，取 item.xids[index] 越界。
        期望：ACTION_LAUNCH（打开"更多"列表），或至少不抛异常
        实际：IndexError: list index out of range
        """
        pinned = [("p%d" % i, "p%d.desktop" % i) for i in range(6)]
        overflow = dm.build_dock_items(pinned, [], [], max_items=4)[-1]
        self.assertEqual(overflow.key, dm.OVERFLOW_KEY)
        self.assertEqual(dm.decide_click(overflow).action, dm.ACTION_LAUNCH)

    @unittest.expectedFailure
    def test_bug_activate_decision_crashes_when_count_disagrees_with_xids(self):
        """缺陷 3：decide_click 信任 count 却直接用 xids[0]，两者不一致即崩。

        DockItem 的 count 与 xids 是两个独立字段，构造时不校验；任何调用方
        （呈现层 / 未来的 dock.py）传 count=1、xids=[] 就 IndexError。
        期望：ACTION_NONE（无窗口可激活），或按 count=0 处理
        实际：IndexError: list index out of range
        """
        decision = dm.decide_click(dm.DockItem("k", count=1, xids=[]))
        self.assertEqual(decision.action, dm.ACTION_NONE)

    @unittest.expectedFailure
    def test_bug_delays_clamped_to_0_2000_instead_of_contract_ranges(self):
        """缺陷 4：show_delay / autohide_zone / zoom_max / magnification 的钳制区间
        与契约 §1.4 表格不一致 —— 实现统一用了 0..2000。

        契约：show_delay 0–1000、autohide_zone 1–16、zoom_max 110–180、
              magnification 0–200；实现全部钳到 0–2000（下界也丢了）。
        期望：show_delay(5000)==1000、autohide_zone(999)==16、zoom_max(0)==110
        实际：2000、999、0（magnification(9999)→2000，契约上限 200）
        """
        self.assertEqual(dm.normalize_settings({"show_delay": 5000})["show_delay"], 1000)
        self.assertEqual(dm.normalize_settings({"autohide_zone": 999})["autohide_zone"], 16)
        self.assertEqual(dm.normalize_settings({"zoom_max": 0})["zoom_max"], 110)

    @unittest.expectedFailure
    def test_bug_string_booleans_are_truthy(self):
        """缺陷 5：bool 键不解析字符串，settings.json 里写 "false" 会变成 True。

        normalize_settings 用 bool(value)，非空字符串恒为 True；契约 §1.4 的
        b 类型键从 JSON 读到 "false" 时用户以为关了，实际是开的。
        期望：{"visible": "false"} → visible is False
        实际：True
        """
        self.assertIs(dm.normalize_settings({"visible": "false"})["visible"], False)

    @unittest.expectedFailure
    def test_bug_pinned_items_can_be_folded_by_max_items(self):
        """缺陷 6：max_items 折叠会吃掉固定项，与 docstring 的"固定项优先保留"矛盾。

        build_dock_items 的 docstring 写"固定项优先保留（用户明确放上去的不能先
        消失）"，但折叠逻辑只是 items[:limit-1] —— 固定项排在最前面，超限时
        被折叠的恰恰是固定项尾部。
        期望：6 个固定项 + limit=4 时至少保留 launcher，或明确不折叠固定项
        实际：p3/p4/p5 被折叠进"更多"
        """
        pinned = [("p%d" % i, "p%d.desktop" % i) for i in range(6)]
        items = dm.build_dock_items(pinned, [], [], max_items=4)
        self.assertNotIn(dm.OVERFLOW_KEY, [i.key for i in items])


if __name__ == "__main__":
    unittest.main(verbosity=2)
