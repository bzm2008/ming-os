# 职责：启动器**纯逻辑层**（ming_shell/launcher_model.py）的单测 —— 过滤、
#       搜索、排序、选中项移动、可见性状态机、扫描路径优先级、去重。
#       **不需要 gi、不需要 X、不需要 Linux**（macOS 上直接跑）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §1.1（第 111-127 行）全屏遮罩+搜索框+应用网格、幂等 I-0、
#              "打开时不清空搜索词但选中项回第一项"
#         §1.2（第 129-140 行）幂等 I-0、焦点恢复、启动后关闭的时机
#         §1.3（第 142-150 行）I-1、**500 ms 去抖**
#         §1.7（第 216-220 行）仅在**实际**变化时发信号
#         §3.1（第 351 行）"按字母序，保证稳定"（本文件排序规则的依据）
#         §4.1（第 422 行）"精确 > 前缀 > 模糊"（搜索排序的依据）
#       docs/design/ming-desktop-ipc-summary.md §5.2（第 176-188 行）
# 状态：M3 第 4 步（启动器策略层）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_launcher_model.py' -v
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import dock_model as dm            # noqa: E402
from ming_shell import launcher_model as lm       # noqa: E402


def entry(text, app_id=None, desktop_file=None):
    """造一个 DesktopEntry（复用真实的 parse_desktop，不手搓字段）。"""
    return dm.parse_desktop(text, app_id=app_id, desktop_file=desktop_file)


def app(app_id="app", name="App", generic="", icon="icon", argv=None,
        keywords=None):
    # 注意 `argv=None` 与 `argv=[]` 必须区分：前者是"没给，用默认 argv"，
    # 后者是"明确没有 argv"（can_launch 为 False 的用例要靠它）。
    return lm.LauncherApp(app_id=app_id, name=name, generic_name=generic,
                          icon=icon,
                          exec_argv=[app_id] if argv is None else argv,
                          keywords=keywords or [])


def desktop(name, extra="", argv=None, app_id=None):
    """造一段 .desktop 文本 + 解析成条目。"""
    exe = " ".join(argv or [name.lower().replace(" ", "-")])
    return entry(
        "[Desktop Entry]\n"
        "Name=%s\n"
        "Exec=%s\n"
        "Type=Application\n"
        "%s" % (name, exe, extra),
        app_id=app_id or name.lower().replace(" ", "-"))


# ---------------------------------------------------------------------------
# ① .desktop 过滤（NoDisplay / Hidden / Terminal / Type / Exec / OnlyShowIn）
# ---------------------------------------------------------------------------
class FilterTest(unittest.TestCase):
    def test_chinese_titles_keep_english_search_names_and_application_identity(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as registry:
            for stem, original, localized in (
                    ("sample", "Example", "示例程序"),
                    ("ming-browser", "Ruoheng Browser", "若蘅浏览器"),
                    ("ming-recorder", "Ming Recorder", "铭录工作台"),
                    ("nm-connection-editor", "Advanced Network Configuration", "高级网络配置")):
                with open(os.path.join(registry, stem + ".desktop"), "w", encoding="utf-8") as handle:
                    handle.write(f"[Desktop Entry]\nName={original}\nName[zh_CN]={localized}\n"
                                 f"Exec={stem} %U\n[Desktop Action New]\nName[zh_CN]=新建\n")
                entries = lm.scan_entries([registry])
                for query in (original, localized):
                    with self.subTest(query=query):
                        apps = lm.build_apps(entries, query=query)
                        self.assertEqual([(a.name, a.app_id, a.exec_argv) for a in apps],
                                         [(localized, lm.derive_app_id(stem), [stem])])

    def test_fallback_labels_do_not_rename_unrelated_or_customized_apps(self):
        for app_id, title, expected in (
                ("os.ming.app.browser", "Ruoheng Browser", "若蘅浏览器"),
                ("os.ming.app.recorder", "Ming Recorder", "铭录工作台"),
                ("nm-connection-editor", "Advanced Network Configuration", "高级网络配置"),
                ("os.ming.app.browser", "我的自定义浏览器", "我的自定义浏览器"),
                ("firefox-esr", "Firefox ESR", "Firefox ESR")):
            with self.subTest(app_id=app_id):
                app_item = lm.build_apps([desktop(title, app_id=app_id)], query=title)[0]
                self.assertEqual(app_item.name, expected)

    def test_plain_application_is_visible(self):
        visible, reason = lm.is_launcher_visible(desktop("Files"))
        self.assertTrue(visible)
        self.assertEqual(reason, "")

    def test_no_display_is_filtered(self):
        """NoDisplay=true：规范语义是"存在但不该出现在菜单里"。"""
        item = desktop("Wayland Check", extra="NoDisplay=true\n")
        visible, reason = lm.is_launcher_visible(item)
        self.assertFalse(visible)
        self.assertIn("NoDisplay", reason)

    def test_hidden_is_filtered(self):
        """Hidden=true：规范语义是"该条目已被删除/屏蔽"。"""
        item = desktop("Gone", extra="Hidden=true\n")
        visible, reason = lm.is_launcher_visible(item)
        self.assertFalse(visible)
        self.assertIn("Hidden", reason)

    def test_terminal_is_filtered(self):
        """Terminal=true：启动器没有终端可附，点了会失败/留孤儿进程。"""
        item = desktop("htop", extra="Terminal=true\n")
        visible, reason = lm.is_launcher_visible(item)
        self.assertFalse(visible)
        self.assertIn("Terminal", reason)

    def test_non_application_type_is_filtered(self):
        """Type=Link/Directory 不是可启动的应用。"""
        item = entry("[Desktop Entry]\nName=Site\nType=Link\nURL=http://x\n")
        visible, reason = lm.is_launcher_visible(item)
        self.assertFalse(visible)
        self.assertIn("Type", reason)

    def test_empty_exec_is_filtered(self):
        """没有 Exec = 点了没有任何反应（假入口）。"""
        item = entry("[Desktop Entry]\nName=NoExec\nType=Application\n")
        visible, reason = lm.is_launcher_visible(item)
        self.assertFalse(visible)
        self.assertIn("Exec", reason)

    def test_only_show_in_other_desktop_is_filtered(self):
        item = desktop("GnomeOnly", extra="OnlyShowIn=GNOME;\n")
        visible, reason = lm.is_launcher_visible(item, ("Ming",))
        self.assertFalse(visible)
        self.assertIn("OnlyShowIn", reason)

    def test_only_show_in_matching_desktop_is_visible(self):
        item = desktop("MingApp", extra="OnlyShowIn=Ming;\n")
        visible, _ = lm.is_launcher_visible(item, ("Ming",))
        self.assertTrue(visible)

    def test_not_show_in_matching_desktop_is_filtered(self):
        item = desktop("NoMing", extra="NotShowIn=Ming;\n")
        visible, reason = lm.is_launcher_visible(item, ("Ming",))
        self.assertFalse(visible)
        self.assertIn("NotShowIn", reason)

    def test_none_entry_is_not_visible(self):
        """None 不崩（防御：扫描出错时上层可能传 None）。"""
        self.assertFalse(lm.is_launcher_visible(None)[0])


# ---------------------------------------------------------------------------
# ② 搜索匹配（Name / GenericName / Keywords / Exec，大小写、中文、空查询）
# ---------------------------------------------------------------------------
class SearchTest(unittest.TestCase):
    def setUp(self):
        self.files = app("os.ming.app.files", "文件", "文件管理器",
                         argv=["ming-files"], keywords=["file", "manager"])
        self.browser = app("os.ming.app.browser", "Firefox", "Web Browser",
                           argv=["firefox"], keywords=["web", "internet"])

    def test_empty_query_matches_everything(self):
        """空查询 → 全部保留（不因为空串就过滤掉所有应用）。"""
        self.assertEqual(len(lm.filter_apps([self.files, self.browser], "")), 2)
        self.assertEqual(len(lm.filter_apps([self.files, self.browser], "   ")), 2)

    def test_name_exact_match_ranks_first(self):
        rank, field = lm.score_app(self.files, "文件")
        self.assertEqual(rank, lm.MATCH_EXACT)
        self.assertEqual(field, "name")

    def test_case_insensitive_match(self):
        """大小写不敏感：用户输入 "firefox" 要命中 "Firefox"。"""
        self.assertEqual(lm.score_app(self.browser, "firefox")[0],
                         lm.MATCH_EXACT)
        self.assertEqual(lm.score_app(self.browser, "FIREFOX")[0],
                         lm.MATCH_EXACT)

    def test_chinese_query_matches_chinese_name(self):
        """中文输入法下的查询必须命中中文 Name（不能用 lower() 糊弄）。"""
        self.assertEqual(lm.score_app(self.files, "文件")[0], lm.MATCH_EXACT)

    def test_generic_name_is_searchable(self):
        rank, field = lm.score_app(self.browser, "Web Browser")
        self.assertEqual(rank, lm.MATCH_EXACT)
        self.assertEqual(field, "generic_name")

    def test_keywords_are_searchable(self):
        rank, field = lm.score_app(self.browser, "internet")
        self.assertEqual(rank, lm.MATCH_EXACT)
        self.assertEqual(field, "keywords")

    def test_exec_program_name_is_searchable(self):
        """用户输入命令名要能命中 —— 但只比 argv[0]。

        注意：Name 字段优先（用户最可能输入的是显示名），所以这里用一个
        **显示名与命令名不同**的应用来证明 exec 真的参与匹配。
        """
        item = app("x", "Web 浏览器", argv=["firefox"])
        rank, field = lm.score_app(item, "firefox")
        self.assertEqual(rank, lm.MATCH_EXACT)
        self.assertEqual(field, "exec")

    def test_exec_arguments_are_not_searchable(self):
        """Exec 的**参数**不参与匹配：否则 --new-window 会让一堆应用互相命中。"""
        item = app("x", "Thing", argv=["thing", "--new-window"])
        self.assertEqual(lm.score_app(item, "new-window")[0], lm.MATCH_NONE)

    def test_prefix_ranks_before_substring(self):
        exact = app("a", "Files")
        prefix = app("b", "Files Extra")
        substring = app("c", "My Files Backup")
        ranked = lm.filter_apps([substring, prefix, exact], "files")
        self.assertEqual([a.app_id for a in ranked], ["a", "b", "c"])
        self.assertEqual([a.match_rank for a in ranked],
                         [lm.MATCH_EXACT, lm.MATCH_PREFIX, lm.MATCH_SUBSTRING])

    def test_no_match_returns_empty_list(self):
        self.assertEqual(lm.filter_apps([self.files], "zzzz"), [])

    def test_single_result_still_works(self):
        result = lm.filter_apps([self.files, self.browser], "文件")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].app_id, "os.ming.app.files")

    def test_query_is_stripped(self):
        """首尾空白不影响匹配（用户从别处粘贴带空格的词）。"""
        self.assertEqual(lm.score_app(self.browser, "  firefox  ")[0],
                         lm.MATCH_EXACT)


# ---------------------------------------------------------------------------
# ③ 排序（无查询按字母序；契约 §3.1 的"稳定"口径）
# ---------------------------------------------------------------------------
class SortTest(unittest.TestCase):
    def test_alphabetical_order_without_query(self):
        apps = [app("c", "Cherry"), app("a", "Apple"), app("b", "Banana")]
        self.assertEqual([a.name for a in lm.sort_apps(apps)],
                         ["Apple", "Banana", "Cherry"])

    def test_sort_is_case_insensitive(self):
        apps = [app("b", "banana"), app("a", "Apple")]
        self.assertEqual([a.name for a in lm.sort_apps(apps)],
                         ["Apple", "banana"])

    def test_sort_is_stable_for_identical_names(self):
        """同名应用必须有确定顺序（契约 §3.1："保证稳定，便于测试与 diff"）。"""
        apps = [app("z", "Same"), app("a", "Same")]
        first = [a.app_id for a in lm.sort_apps(list(apps))]
        second = [a.app_id for a in lm.sort_apps(list(apps))]
        self.assertEqual(first, second)
        self.assertEqual(first, ["a", "z"])

    def test_sort_does_not_mutate_input_order(self):
        """返回新列表：呈现层可能持有旧列表（不能悄悄被改序）。"""
        apps = [app("c", "Cherry"), app("a", "Apple")]
        lm.sort_apps(apps)
        self.assertEqual([a.name for a in apps], ["Cherry", "Apple"])


# ---------------------------------------------------------------------------
# ④ 选中项移动（上/下/Home/End/边界；契约未规定循环 → 本实现不循环）
# ---------------------------------------------------------------------------
class SelectionTest(unittest.TestCase):
    def test_move_down(self):
        self.assertEqual(lm.move_selection(0, 3, 1), 1)

    def test_move_up(self):
        self.assertEqual(lm.move_selection(2, 3, -1), 1)

    def test_move_does_not_wrap_at_top(self):
        """到顶再按上不动（不循环 —— 见 move_selection 的注释）。"""
        self.assertEqual(lm.move_selection(0, 3, -1), 0)

    def test_move_does_not_wrap_at_bottom(self):
        self.assertEqual(lm.move_selection(2, 3, 1), 2)

    def test_home_and_end(self):
        self.assertEqual(lm.selection_home(3), 0)
        self.assertEqual(lm.selection_end(3), 2)

    def test_empty_list_has_no_selection(self):
        for value in (lm.selection_home(0), lm.selection_end(0),
                      lm.move_selection(0, 0, 1), lm.clamp_selection(5, 0)):
            self.assertEqual(value, -1)

    def test_clamp_brings_out_of_range_back(self):
        """列表刷新后旧下标可能越界 → 必须钳住而不是崩。"""
        self.assertEqual(lm.clamp_selection(99, 3), 2)
        self.assertEqual(lm.clamp_selection(-5, 3), 0)

    def test_single_item_list_stays_put(self):
        self.assertEqual(lm.move_selection(0, 1, 1), 0)
        self.assertEqual(lm.move_selection(0, 1, -1), 0)

    def test_selected_app_returns_none_when_out_of_range(self):
        """越界时返回 None → 呈现层不得启动任何东西（不能拿残留 argv 去执行）。"""
        apps = [app("a", "A")]
        self.assertIsNone(lm.selected_app(apps, 5))
        self.assertIsNone(lm.selected_app([], 0))
        self.assertEqual(lm.selected_app(apps, 0).app_id, "a")

    def test_show_resets_selection_to_first(self):
        """§1.1 第 125 行：打开时选中项回到第一项（与上次选哪项无关）。"""
        self.assertEqual(lm.default_selection_after_show(5), 0)
        self.assertEqual(lm.default_selection_after_show(0), -1)


# ---------------------------------------------------------------------------
# ⑤ 去重 + app_id 推导
# ---------------------------------------------------------------------------
class DedupeTest(unittest.TestCase):
    def test_duplicate_app_id_keeps_first(self):
        """同一个应用被两个目录提供 → 只留一个（先出现的优先）。"""
        first = desktop("Files", argv=["ming-files"], app_id="os.ming.app.files")
        second = desktop("Files Dupe", argv=["other"],
                         app_id="os.ming.app.files")
        apps = lm.build_apps([first, second])
        self.assertEqual(len(apps), 1)
        self.assertEqual(apps[0].name, "Files")
        self.assertEqual(apps[0].exec_argv, ["ming-files"])

    def test_filtered_entries_do_not_take_slots(self):
        """先过滤再排序：被过滤的条目不能占名额（真实 bug 形态）。"""
        hidden = desktop("Hidden App", extra="NoDisplay=true\n", app_id="h")
        shown = desktop("Shown App", app_id="s")
        apps = lm.build_apps([hidden, shown])
        self.assertEqual([a.app_id for a in apps], ["s"])

    def test_entry_without_app_id_is_skipped(self):
        """没有 app_id 无法去重也无法稳定排序 → 跳过。"""
        item = entry("[Desktop Entry]\nName=X\nExec=x\n", app_id="")
        self.assertEqual(lm.build_apps([item]), [])

    def test_derive_app_id_maps_ming_desktop(self):
        self.assertEqual(lm.derive_app_id("ming-files"), "os.ming.app.files")
        self.assertEqual(lm.derive_app_id("ming-terminal"),
                         "os.ming.app.terminal")

    def test_derive_app_id_passes_third_party_through(self):
        self.assertEqual(lm.derive_app_id("org.gnome.Calculator"),
                         "org.gnome.Calculator")

    def test_derive_app_id_matches_dock_rule(self):
        """与 dock.py 的推导规则**逐条一致**（两处实现，必须同口径）。

        dock.derive_app_id 需要 gi，所以这里只比较纯逻辑部分：用 dock_model
        的 desktop_stem + 本文件的规则，覆盖契约 §2.3 的六条默认固定项。
        """
        for app_id, desktop_file in dm.default_pinned():
            stem = dm.desktop_stem(desktop_file)
            self.assertEqual(lm.derive_app_id(stem), app_id,
                             "derive_app_id(%r) 应等于 %r" % (stem, app_id))


# ---------------------------------------------------------------------------
# ⑥ 扫描路径优先级（XDG_DATA_DIRS 顺序、用户目录优先）
# ---------------------------------------------------------------------------
class ScanPathTest(unittest.TestCase):
    def test_user_dir_comes_first(self):
        """$XDG_DATA_HOME/applications 优先级最高（用户覆盖系统）。"""
        dirs = lm.applications_dirs(
            environ={"XDG_DATA_HOME": "/home/u/.local/share",
                     "XDG_DATA_DIRS": "/usr/local/share:/usr/share"},
            home="/home/u")
        self.assertEqual(dirs[0], "/home/u/.local/share/applications")

    def test_xdg_data_dirs_order_is_preserved(self):
        dirs = lm.applications_dirs(
            environ={"XDG_DATA_DIRS": "/a:/b:/c"}, home="/h")
        self.assertEqual(dirs[1:], ["/a/applications", "/b/applications",
                                    "/c/applications"])

    def test_default_xdg_data_dirs(self):
        """未设置 XDG_DATA_DIRS → 规范默认 /usr/local/share:/usr/share。"""
        dirs = lm.applications_dirs(environ={}, home="/h")
        self.assertEqual(dirs, ["/h/.local/share/applications",
                                "/usr/local/share/applications",
                                "/usr/share/applications"])

    def test_empty_entries_are_skipped(self):
        """空路径会变成当前目录（安全问题）→ 必须跳过。"""
        dirs = lm.applications_dirs(
            environ={"XDG_DATA_DIRS": "::/a::"}, home="/h")
        self.assertEqual(dirs, ["/h/.local/share/applications",
                                "/a/applications"])

    def test_duplicate_dirs_are_collapsed(self):
        dirs = lm.applications_dirs(
            environ={"XDG_DATA_HOME": "/usr/share",
                     "XDG_DATA_DIRS": "/usr/share"}, home="/h")
        self.assertEqual(dirs, ["/usr/share/applications"])

    def test_scan_prefers_first_directory_for_same_filename(self):
        """同名 .desktop 以**先出现**的目录为准（用户目录覆盖系统目录）。"""
        import tempfile
        with tempfile.TemporaryDirectory() as user_dir, \
                tempfile.TemporaryDirectory() as sys_dir:
            with open(os.path.join(user_dir, "foo.desktop"), "w",
                      encoding="utf-8") as handle:
                handle.write("[Desktop Entry]\nName=User Foo\nExec=foo\n")
            with open(os.path.join(sys_dir, "foo.desktop"), "w",
                      encoding="utf-8") as handle:
                handle.write("[Desktop Entry]\nName=System Foo\nExec=foo\n")
            entries = lm.scan_entries([user_dir, sys_dir])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].name, "User Foo")

    def test_scan_prefers_second_directory_when_order_is_reversed(self):
        """顺序反转 → 结论也反转（证明"先出现优先"是真的按顺序，不是按名字）。"""
        import tempfile
        with tempfile.TemporaryDirectory() as user_dir, \
                tempfile.TemporaryDirectory() as sys_dir:
            with open(os.path.join(user_dir, "foo.desktop"), "w",
                      encoding="utf-8") as handle:
                handle.write("[Desktop Entry]\nName=User Foo\nExec=foo\n")
            with open(os.path.join(sys_dir, "foo.desktop"), "w",
                      encoding="utf-8") as handle:
                handle.write("[Desktop Entry]\nName=System Foo\nExec=foo\n")
            entries = lm.scan_entries([sys_dir, user_dir])
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].name, "System Foo")

    def test_scan_skips_missing_dirs_and_bad_files(self):
        """读不到的目录/文件不致命（契约 §0.1 降级原则）。"""
        entries = lm.scan_entries(["/nonexistent-dir-xyz"],
                                  reader=lambda path: None)
        self.assertEqual(entries, [])

    def test_scan_uses_real_parse_desktop(self):
        """解析必须**复用** dock_model.parse_desktop（不重写解析）。"""
        text = ("[Desktop Entry]\n"
                "Name=Calc\n"
                "GenericName=Calculator\n"
                "Keywords=math;number;\n"
                "Exec=calc %U\n"
                "NoDisplay=true\n")
        # 用一个真实存在的目录（临时造）来触发 listdir。
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ming-calc.desktop")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            entries = lm.scan_entries([tmp])
        self.assertEqual(len(entries), 1)
        item = entries[0]
        self.assertEqual(item.name, "Calc")
        self.assertEqual(item.generic_name, "Calculator")
        self.assertEqual(item.keywords, ["math", "number"])
        self.assertEqual(item.exec_argv, ["calc"])
        self.assertTrue(item.no_display)
        # app_id 走 derive_app_id 规则
        self.assertEqual(item.app_id, "os.ming.app.calc")


# ---------------------------------------------------------------------------
# ⑦ 可见性状态机（§1.1 / §1.2 / §1.3 + 500 ms 去抖）
# ---------------------------------------------------------------------------
class VisibilityTest(unittest.TestCase):
    def test_show_reports_change(self):
        state = lm.LauncherVisibility()
        self.assertTrue(state.show())
        self.assertTrue(state.visible)

    def test_show_is_idempotent(self):
        """§1.1 幂等 I-0：已显示时不做任何事（→ 不发信号）。"""
        state = lm.LauncherVisibility(visible=True)
        self.assertFalse(state.show())

    def test_hide_reports_change(self):
        state = lm.LauncherVisibility(visible=True)
        self.assertTrue(state.hide())
        self.assertFalse(state.visible)

    def test_hide_is_idempotent(self):
        """§1.2 幂等 I-0：未显示时无操作。"""
        state = lm.LauncherVisibility(visible=False)
        self.assertFalse(state.hide())

    def test_toggle_twice_returns_to_original(self):
        """§1.3 幂等 I-1：连续两次回到原状态（间隔要大于去抖窗口）。"""
        state = lm.LauncherVisibility()
        self.assertEqual(state.toggle(0), (True, False))
        self.assertEqual(state.toggle(1000), (True, False))
        self.assertFalse(state.visible)

    def test_toggle_is_debounced_within_500ms(self):
        """§1.3 第 150 行：500 ms 内的重复调用只生效一次。"""
        state = lm.LauncherVisibility()
        self.assertEqual(state.toggle(0), (True, False))
        self.assertEqual(state.toggle(100), (False, True))
        self.assertTrue(state.visible, "被去抖的调用不得改变状态")

    def test_toggle_works_again_after_debounce_window(self):
        state = lm.LauncherVisibility()
        state.toggle(0)
        self.assertEqual(state.toggle(lm.TOGGLE_DEBOUNCE_MS), (True, False))

    def test_debounce_constant_is_500ms(self):
        """契约 §1.3 第 150 行写死的数字。"""
        self.assertEqual(lm.TOGGLE_DEBOUNCE_MS, 500)

    def test_debounce_is_shared_with_shell_model(self):
        """决策层与状态机层必须是**同一个**数字（两处分叉 = Win 键偶尔失灵）。"""
        from ming_shell import shell_model
        self.assertEqual(shell_model.LAUNCHER_TOGGLE_DEBOUNCE_MS,
                         lm.TOGGLE_DEBOUNCE_MS)

    def test_unknown_clock_does_not_debounce(self):
        """时钟未知时不去抖 —— 宁可多切一次，也不要让 Win 键永久失灵。"""
        self.assertFalse(lm.is_toggle_debounced(None, 1000))
        self.assertFalse(lm.is_toggle_debounced(1000, None))

    def test_clock_rollback_does_not_debounce(self):
        self.assertFalse(lm.is_toggle_debounced(1000, 500))

    def test_escape_only_closes_when_visible(self):
        """ESC 只在可见时关闭（否则会吞掉应用的 ESC）。"""
        self.assertTrue(lm.escape_should_close(True))
        self.assertFalse(lm.escape_should_close(False))

    def test_close_after_launch_needs_a_launchable_app(self):
        """§1.2 第 140 行：启动后关闭；没有可启动项 → 不关（否则像"点了没反应"）。"""
        self.assertTrue(lm.should_close_after_launch(app("a", "A")))
        self.assertFalse(lm.should_close_after_launch(None))
        self.assertFalse(lm.should_close_after_launch(
            app("b", "B", argv=[])))


# ---------------------------------------------------------------------------
# ⑧ build_apps 端到端（过滤 + 去重 + 排序一次走完）
# ---------------------------------------------------------------------------
class BuildAppsTest(unittest.TestCase):
    def test_build_apps_end_to_end(self):
        entries = [
            desktop("Zed", app_id="z"),
            desktop("Alpha", app_id="a"),
            desktop("Hidden", extra="NoDisplay=true\n", app_id="h"),
            desktop("Alpha", app_id="a"),           # 重复 app_id
        ]
        apps = lm.build_apps(entries)
        self.assertEqual([a.name for a in apps], ["Alpha", "Zed"])

    def test_build_apps_with_query_filters_and_ranks(self):
        entries = [
            desktop("Files", app_id="f"),
            desktop("Firefox", app_id="x"),
            desktop("Photos", app_id="p"),
        ]
        apps = lm.build_apps(entries, query="fi")
        # Files 是前缀，Firefox 也是前缀 → 同档按字母序
        self.assertEqual([a.name for a in apps], ["Files", "Firefox"])

    def test_build_apps_empty_input(self):
        self.assertEqual(lm.build_apps([]), [])

    def test_can_launch_reflects_argv(self):
        self.assertTrue(app("a", "A", argv=["a"]).can_launch)
        self.assertFalse(app("b", "B", argv=[]).can_launch)




class FrequentApps(unittest.TestCase):
    def test_factory_captions_do_not_change_search_names_or_user_labels(self):
        for key, name, label in (("papyrus-workbench", "Papyrus 文档工作台", "Papyrus"),
                                 ("os.ming.app.recorder", "铭录工作台", "铭录"),
                                 ("os.ming.app.photos", "照片 · 铭览", "照片"),
                                 ("os.ming.app.photos", "家人照片", "家人照片"),
                                 ("other", "铭录工作台", "铭录工作台")):
            app = lm.LauncherApp(app_id=key, name=name)
            self.assertEqual(lm.frequent_caption(app), label)
            self.assertEqual(app.name, name)

    def test_launcher_prefers_music_over_background_tools_but_keeps_pins(self):
        ids=["org.fcitx.Fcitx5","org.fcitx.fcitx5-config-qt","display-im7.q16","other","os.ming.app.music"]
        entries=[lm.LauncherApp(app_id=key,name=key) for key in ids]
        apps=lm.frequent_apps(entries,{})
        self.assertEqual([e.app_id for e in apps],[ids[i] for i in (4,3,0,1,2)])
        self.assertEqual(lm.frequent_apps(entries,{ids[0]:0})[0].app_id,ids[0])

    def test_keep_pins_and_skip_missing_tools(self):
        ids = ["org.fcitx.Fcitx5", "os.ming.app.calculator", "store", "os.ming.app.ime", "files"]
        entries = [lm.LauncherApp(app_id=k) for k in ids]
        ordered = lm.frequent_apps(entries, {"files":0, "store":1})
        self.assertEqual([a.app_id for a in ordered], [ids[i] for i in (4,2,1,3,0)])
        self.assertEqual([a.app_id for a in entries], ids)
        self.assertEqual(lm.frequent_apps(entries, {ids[0]:0})[0].app_id, ids[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
