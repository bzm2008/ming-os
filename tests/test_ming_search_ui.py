"""Synthetic GTK4 UI. Run under a private xvfb-run display, never a user's desktop."""
import importlib.util
import gc
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import weakref
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / "apps/ming-search"


@unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"),
                     "requires GTK4 / libadwaita and a private Xvfb display")
class NativeSearch(unittest.TestCase):
    def test_closed_windows_are_collectable(self):
        with patch.object(sys, "path", [str(SOURCE), *sys.path]):
            spec = importlib.util.spec_from_file_location("search_lifetime_ui", SOURCE / "main.py")
            ui = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ui)
        ui.Adw.init()
        app = ui.Adw.Application(application_id="os.ming.Tests.WindowLifetime",
                                flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register(None))

        class Fixture:
            apps = [ui.Hit("示例", "Example", "app", "sample.desktop")]
            recent, icons = [], {}

        def pump():
            loop = ui.GLib.MainLoop()
            ui.GLib.timeout_add(100, loop.quit)
            loop.run()

        refs = []
        for _ in range(6):
            desktop = Fixture()
            window = ui.SearchWindow(app, desktop)
            window.present()
            window.tabs["应用"].set_active(True)
            window.entry.set_text("Example")
            pump()
            self.assertEqual(window.hits, desktop.apps)
            refs.append([weakref.ref(obj) for obj in (window, desktop, window.entry, window.results)])
            window.close()
            del window, desktop
            pump()
            self.assertFalse(app.get_windows())
        # Only the test requests collection. Do not impose a GC pause on users.
        gc.collect()
        remaining = [sum(ref() is not None for ref in column) for column in zip(*refs)]
        self.assertEqual(remaining, [0, 0, 0, 0], "window, catalog, entry, rows still reachable")

    def test_runtime_budget(self):
        with patch.object(sys, "path", [str(SOURCE), *sys.path]):
            spec = importlib.util.spec_from_file_location("search_budget_ui", SOURCE / "main.py")
            ui = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ui)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"MING_WM_LOW_MEMORY": "0"}):
            settings, memory = Path(tmp) / "settings.json", Path(tmp) / "memory"
            memory.write_text("MemTotal: 2000000 kB\nMemAvailable: 1190000 kB\n")
            self.assertEqual(ui.reuse_budget(settings, memory), 50_000)
            for doc in ('{"appearance":{"lightweight":true}}', '{"appearance.lightweight":true}', '{'):
                settings.write_text(doc)
                self.assertEqual(ui.reuse_budget(settings, memory), 0)
            settings.write_text('{"appearance":{"lightweight":false}}')
            with patch.dict(os.environ, {"MING_WM_LOW_MEMORY": "1"}):
                self.assertEqual(ui.reuse_budget(settings, memory), 0)
            memory.write_text("MemAvailable: 524288 kB\n")
            self.assertEqual(ui.reuse_budget(settings, memory), 0)
            memory.write_text("MemAvailable: invalid\n")
            self.assertEqual(ui.reuse_budget(settings, memory), 0)

    def test_deferred_catalog_and_fast_input(self):
        with patch.object(sys, "path", [str(SOURCE), *sys.path]):
            spec = importlib.util.spec_from_file_location("search_catalog_ui", SOURCE / "main.py")
            ui = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ui)
        ui.Adw.init()
        app = ui.Adw.Application(application_id="os.ming.Tests.Catalog",
                                flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register(None))
        events = []
        entry = ui.Hit("日历", "Calendar", "app", "calendar.desktop")

        class FakeDesktop(ui.Desktop):
            def __init__(self):
                self.recent, self.icons = [], {}

            @ui.cached_property
            def apps(self):
                events.append("apps")
                return [entry]

            def load_recents(self):
                events.append("recent")

            def files(self, query, token):
                return [], False

        window = ui.SearchWindow(app, FakeDesktop())
        self.addCleanup(window.destroy)
        self.assertEqual(events, [])
        self.assertEqual(window.hits[0].target, "network")
        window.present()
        # Command line prefill and fast typing can precede the first frame.
        for query in ("日", "calendar", "日期", "CALENDAR", "日历"):
            window.entry.set_text(query)
        self.assertEqual(window.hits[0], entry)
        self.assertEqual(events, ["apps"])
        first = window.results.get_row_at_index(0)
        window.render([ui.Hit("日历.txt", "本地", "file", "/fake/日历.txt")])
        self.assertIs(first, window.results.get_row_at_index(0))
        self.assertEqual(window.hits[0], entry)
        loop = ui.GLib.MainLoop()
        ui.GLib.timeout_add(400, loop.quit)
        loop.run()
        self.assertEqual(events, ["apps", "recent"])
        self.assertEqual(window.hits[0], entry)
        window.entry.set_text("新的非公开关键词")
        stale = window.job
        self.assertIsNotNone(stale)
        window.close()
        self.assertTrue(stale.cancelled)
        self.assertIsNone(window.pending)
        self.assertIsNone(window.desktop)
        self.assertFalse(window.entry.get_text())
        self.assertFalse(window.hits)
        self.assertIsNone(window.results.get_row_at_index(0))
        window.finish_files(stale, [entry], False)
        self.assertFalse(window.hits)
        self.assertEqual(ui.catalog_terms.cache_info().currsize, 0)
        reopened = ui.SearchWindow(app, FakeDesktop())
        self.addCleanup(reopened.destroy)
        self.assertFalse(reopened.entry.get_text())
        self.assertEqual(reopened.hits[0].target, "network")
        self.assertFalse(reopened.preedit or reopened.ime_confirming)

    def test_navigation_preview_cancel_and_reversible_review(self):
        with patch.object(sys, "path", [str(SOURCE), *sys.path]):
            spec = importlib.util.spec_from_file_location("search_ui27", SOURCE / "main.py")
            ui = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ui)
        ui.Adw.init()
        app = ui.Adw.Application(application_id="os.ming.Tests.Search",
                                flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register(None))
        ui.style()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        folder = root / "Desktop"
        folder.mkdir()
        for name in ["春游.jpg", "山谷.png", "清晨的湖泊.jpg"]:
            (folder / name).write_text("fixture", encoding="utf-8")
        checks, requests, opened, stopped, failures = [], [], [], [], []
        account = {"username": "演示账户", "revision": "a" * 64}

        class Fixture:
            apps = [ui.Hit("铭算", "计算器", "app", "ming-calculator.desktop")]
            icons = {}
            recent = []
            home = root
            desktop = folder

            def files(self, query, token):
                return [], False

            def request_ai(self, mode, packet, done):
                if mode == "account":
                    assert packet is None
                    checks.append(done)
                else:
                    assert mode == "send"
                    requests.append((packet, done))
                return lambda: stopped.append(mode)

            def open(self, hit):
                opened.append(hit)
                return False

        def pump():
            loop = ui.GLib.MainLoop()
            ui.GLib.timeout_add(230, loop.quit)
            loop.run()
            if failures:
                raise failures[0]

        def shot(name):
            pump()
            self.assertLessEqual(window.get_width(), 800)
            self.assertLessEqual(window.get_height(), 680)
            evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
            if evidence and shutil.which("import"):
                dest = Path(evidence)
                dest.mkdir(parents=True, exist_ok=True)
                subprocess.run(["import", "-window", "root", str(dest / f"search-{name}.png")],
                               check=True, timeout=10)

        def children(widget):
            yield widget
            child = widget.get_first_child()
            while child:
                yield from children(child)
                child = child.get_next_sibling()

        def click(title):
            next(w for w in children(window.panel) if isinstance(w, ui.Gtk.Button)
                 and w.get_label() == title).emit("clicked")
            pump()

        def content():
            area = next(w for w in children(window.panel) if isinstance(w, ui.Gtk.TextView))
            return area.get_buffer().get_property("text")

        prev = sys.excepthook
        sys.excepthook = lambda _type, error, _tb: failures.append(error)
        self.addCleanup(setattr, sys, "excepthook", prev)
        window = ui.SearchWindow(app, Fixture())
        self.addCleanup(window.destroy)
        window.present()
        window.entry.grab_focus()
        shot("home")
        self.assertFalse(window.ai.get_sensitive())
        window.entry.set_text("连不上 Wi-Fi")
        shot("offline")
        self.assertEqual("network", window.hits[0].target)
        delegate = window.entry.get_delegate()
        delegate.emit("preedit-changed", "wangluo")
        self.assertFalse(window.tab_bar.get_can_target())
        self.assertEqual(window.tab_bar.get_opacity(), 0)
        for key in (ui.Gdk.KEY_Down, ui.Gdk.KEY_Escape, ui.Gdk.KEY_Return):
            self.assertFalse(window.key(None, key, 0, 0))
            self.assertEqual("network", window.results.get_selected_row().hit.target)
        delegate.emit("preedit-changed", "")
        window.entry.emit("activate")
        self.assertFalse(opened)
        self.assertFalse(requests)
        self.assertTrue(window.get_visible() and window.tab_bar.get_can_target())
        self.assertEqual(window.tab_bar.get_opacity(), 1)
        window.release_key(None, ui.Gdk.KEY_Return, 0, 0)
        window.key(None, ui.Gdk.KEY_Down, 0, 0)
        self.assertEqual("hardware", window.results.get_selected_row().hit.target)
        window.key(None, ui.Gdk.KEY_Up, 0, 0)
        window.entry.emit("activate")
        self.assertEqual(["network"], [item.target for item in opened])
        self.assertFalse(checks)
        self.assertFalse(requests)
        window.entry.set_text("我的网络为什么总是断开？")
        window.ai.emit("clicked")
        click("取消")
        self.assertEqual(["account"], stopped)
        window.ai.emit("clicked")
        checks[0](account)
        self.assertIsNotNone(window.cancel_request)
        self.assertFalse(any(isinstance(w, ui.Gtk.TextView) for w in children(window.panel)))
        checks[1](account)
        shot("consent")
        labels = " ".join(w.get_label() for w in children(window.panel) if isinstance(w, ui.Gtk.Label))
        self.assertIn(account["username"], labels)
        self.assertNotIn(account["revision"], labels)
        preview = content()
        self.assertIn("我的网络为什么", preview)
        self.assertFalse(requests)
        window.key(None, ui.Gdk.KEY_Escape, 0, 0)
        self.assertFalse(requests)
        window.ai.emit("clicked")
        checks[-1](account)
        click("确认联网发送")
        self.assertEqual([{"confirmed": preview, "revision": account["revision"]}], [req[0] for req in requests])
        click("停止等待")
        self.assertEqual(["account", "send"], stopped)
        requests[0][1]({"answer": "迟到的回复"})
        self.assertIs(window.main, window.stack.get_visible_child())
        count = len(checks)
        window.entry.set_text("总结文档")
        window.entry.emit("activate")
        area = next(w for w in children(window.panel) if isinstance(w, ui.Gtk.TextView))
        area.get_buffer().set_text("只分享这一段\u202e")
        self.assertEqual(count, len(checks))
        click("预览发送内容")
        account["revision"] = "b" * 64
        checks[-1](account)
        self.assertIn("只分享这一段", content())
        self.assertIn("\\u202e", content())
        self.assertNotIn("我的网络为什么", content())
        summary = content()
        click("确认联网发送")
        self.assertEqual({"confirmed": summary, "revision": account["revision"]}, requests[1][0])
        requests[1][1]({"answer": "<b>普通文字</b> ming-store --search test"})
        self.assertEqual("<b>普通文字</b> ming-store --search test", content())
        self.assertEqual(1, len(opened))
        window.back()
        window.ai.emit("clicked")
        checks[-1]({"error": "请先登录 Ming 账户。"})
        self.assertIn("登录", content())
        self.assertEqual(2, len(requests))
        click("Ming 账户")
        self.assertEqual("account", opened[-1].target)
        self.assertIs(window.main, window.stack.get_visible_child())
        window.entry.set_text("整理桌面图片")
        window.entry.emit("activate")
        shot("organize")
        self.assertTrue((folder / "山谷.png").exists())
        click("确认整理")
        self.assertTrue((folder / "桌面图片/山谷.png").exists())
        window.undo.emit("clicked")
        self.assertTrue((folder / "山谷.png").exists())
        window.entry.set_text("88 × 12.5%")
        self.assertEqual("11", window.hits[0].target)
        old = window.theme.get_color_scheme()
        self.addCleanup(window.theme.set_color_scheme, old)
        window.theme.set_color_scheme(ui.Adw.ColorScheme.FORCE_DARK)
        shot("dark")
        window.ai.emit("clicked")
        window.close()
        pump()
        self.assertEqual(["account", "send", "account"], stopped)
        self.assertTrue(window.private)
        self.assertIsNone(window.panel.get_first_child())
        self.assertIsNone(window.undo_plan)
        self.assertFalse(window.entry.get_text())
        checks[-1](account)
        self.assertEqual(2, len(requests))
        self.assertIsNone(window.panel.get_first_child())
