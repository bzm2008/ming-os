"""Drive the actual pane callbacks with fake GTK and a synthetic in-memory channel."""
from pathlib import Path
import queue
from types import SimpleNamespace as NS
import sys
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/ming-compat"))
import portable_ui27 as ui
sys.path.pop(0)


class Widget:
    def __init__(self, **props):
        self.props = props
        self.handlers = {}
        self.children = []
        self.sensitive = True
        self.focused = False
        self.style = []

    def connect(self, name, func):
        self.handlers[name] = func

    def append(self, child):
        self.children.append(child)

    def remove(self, child):
        self.children.remove(child)

    def get_first_child(self):
        return next(iter(self.children), None)

    def add_css_class(self, name):
        self.style.append(name)

    def set_focusable(self, value):
        self.focusable = value

    def grab_focus(self):
        self.focused = True

    def get_root(self):
        return self.window

    def set_label(self, label):
        self.props["label"] = label

    def set_sensitive(self, value):
        self.sensitive = value

    def set_fraction(self, value):
        self.props["fraction"] = value

    def click(self):
        assert self.sensitive
        self.handlers["clicked"](self)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class PanelTest(unittest.TestCase):
    def setUp(self):
        self.events = queue.Queue()
        self.apply_started = threading.Event()
        self.go = threading.Event()
        self.addCleanup(self.go.set)
        self.app = Mock()
        self.gio = NS(Subprocess=Mock(), SubprocessFlags=NS(STDOUT_SILENCE=1, STDERR_SILENCE=2))
        self.gtk = NS(Box=Widget, Label=Widget, Button=Widget, ProgressBar=Widget,
                      Align=NS(START=1), Orientation=NS(VERTICAL=2))
        self.glib = NS(idle_add=lambda cb, *args: self.events.put((cb, args)), format_size=lambda s: f"{s} bytes")
        self.product = NS(name="示例", current=NS(size=4096, version="2.0"), repo="Sample/Test")
        self.installed = None
        self.review = Mock(side_effect=self.plan)
        self.apply = Mock(side_effect=self.commit)
        self.provider = patch.multiple(ui.channel, _entry=Mock(return_value=self.product),
                                       review=self.review, apply=self.apply)
        self.provider.start()
        self.addCleanup(self.provider.stop)
        self.addCleanup(ui._ACTIVE.clear)
        self.root = self.build()

    def build(self, wrap=True, app_id="sample"):
        pane = ui._Pane(app_id, self.gtk, NS(WrapBox=Widget) if wrap else NS(), self.gio,
                        self.glib, NS(WrapMode=NS(WORD_CHAR=1)))
        pane.box.window = NS(get_application=lambda: self.app)
        return pane.box

    def plan(self, app_id, action="auto"):
        assert threading.current_thread() is not threading.main_thread()
        if action == "auto":
            action = "install" if not self.installed else "current" if self.installed["version"] == "2.0" else "update"
        return dict(app_id=app_id, action=action, installed=self.installed, target=self.product.current,
                    can_rollback=action == "current", description=f"审核 {action} · https://github.com/Sample/Test\n"
                    "SHA256 " + "a" * 64 + "\n位置 /mnt/授权盘/目录\n未验证厂商签名。")

    def record(self, version="2.0"):
        return dict(managed_id="a" * 64, installed_file="/mnt/授权盘/installed.AppImage", size=4096, version=version)

    def commit(self, plan, *, confirmed, cancel, progress):
        assert threading.current_thread() is not threading.main_thread()
        assert confirmed is True
        action = plan["action"]
        if action in ("install", "update"):
            progress(123, 4096)
            progress(4096, 4096)
        self.installed = None if action == "remove" else self.record("1.0" if action == "rollback" else "2.0")
        return dict(app_id=plan["app_id"], action=action, ok=True, installed=self.installed)

    def dispatch_one(self):
        cb, args = self.events.get(timeout=2)
        self.assertIs(cb(*args), False)

    def drain(self):
        while ui._ACTIVE or not self.events.empty():
            self.dispatch_one()
        self.assertEqual(self.app.hold.call_count, self.app.release.call_count)

    def button(self, title, root=None):
        return next(w for w in (root or self.root).walk()
                    if "clicked" in w.handlers and w.props["label"] == title)

    def click(self, title):
        self.button(title).click()
        self.drain()

    def text(self, root=None):
        return "\n".join(w.props["label"] for w in (root or self.root).walk()
                         if "label" in w.props and "clicked" not in w.handlers)

    def test_lifecycle_explicit_confirmations_and_never_auto_open(self):
        self.review.assert_not_called()
        self.click("查看本机状态")
        self.click("预览安装")
        self.assertIn("未验证厂商签名", self.text())
        self.assertIn("/mnt/授权盘/目录", self.text())
        self.assertTrue(self.root.children[0].focused)
        stale = self.button("确认安装")
        self.click("取消")
        stale.click()
        self.apply.assert_not_called()
        self.click("预览安装")
        confirm = self.button("确认安装")
        confirm.click()
        confirm.click()
        self.drain()
        self.assertEqual(self.apply.call_count, 1)
        self.assertIn("已安装 2.0", self.text())
        self.assertIn("installed.AppImage", self.text())
        for preview, verb in (("回退…", "回退"), ("预览更新", "更新"), ("卸载…", "卸载")):
            count = self.apply.call_count
            self.click(preview)
            self.assertEqual(self.apply.call_count, count)
            self.click("确认" + verb)
            self.assertEqual(self.apply.call_count, count + 1)
        self.assertIn("尚未安装", self.text())
        self.gio.Subprocess.new.assert_not_called()
        self.assertEqual([c.args[0]["action"] for c in self.apply.call_args_list],
                         ["install", "rollback", "update", "remove"])

    def test_launch_rechecks_exact_record_and_uses_only_managed_id(self):
        self.installed = self.record()
        self.click("查看本机状态")
        self.installed = dict(self.installed, managed_id="b" * 64)
        self.click("打开")
        self.gio.Subprocess.new.assert_not_called()
        self.assertIn("已变化", self.text())
        self.click("重试检查")
        self.click("打开")
        self.gio.Subprocess.new.assert_called_once_with([ui.channel.APPIMAGE, "run", "b" * 64], 3)
        self.assertIn("已发送打开请求", self.text())
        self.apply.assert_not_called()

    def block(self, plan, *, cancel, progress, **_):
        self.stop = cancel
        self.apply_started.set()
        progress(512, 4096)
        if not self.go.wait(2):
            raise TimeoutError
        if cancel.is_set():
            raise ui.channel.Problem("已取消")
        raise AssertionError

    def begin(self):
        self.click("查看本机状态")
        self.click("预览安装")
        self.button("确认安装").click()
        self.assertTrue(self.apply_started.wait(2))

    def test_cancel_and_retry_only_reviews(self):
        self.apply.side_effect = self.block
        self.begin()
        self.dispatch_one()
        self.assertIn("12%", self.text())
        self.button("取消下载").click()
        self.assertTrue(self.stop.is_set())
        self.go.set()
        self.drain()
        self.assertIn("已取消", self.text())
        self.click("重试检查")
        self.assertEqual(self.apply.call_count, 1)
        self.assertIn("尚未安装", self.text())

    def test_detach_cancels_and_blocks_duplicate_page_until_worker_finishes(self):
        self.apply.side_effect = self.block
        self.begin()
        self.root.get_parent = lambda: None
        self.root.handlers["notify::parent"](self.root, None)
        self.assertTrue(self.stop.is_set())
        old = self.text()
        other = self.build(wrap=False)
        self.button("查看本机状态", other).click()
        self.assertIn("上一项操作", self.text(other))
        self.go.set()
        self.drain()
        self.assertEqual(old, self.text())
        self.assertEqual(self.apply.call_count, 1)
        self.button("重试检查", other).click()
        self.drain()
        self.assertIn("尚未安装", self.text(other))

    def test_close_after_commit_boundary_does_not_kill_worker(self):
        def committed(plan, **kwargs):
            self.apply_started.set()
            self.go.wait(2)
            return self.commit(plan, **kwargs)

        self.apply.side_effect = committed
        self.begin()
        self.root.handlers["unrealize"](self.root)
        self.assertEqual(self.app.hold.call_count, self.app.release.call_count + 1)
        self.go.set()
        self.drain()
        self.assertEqual(self.installed, self.record())
        self.gio.Subprocess.new.assert_not_called()
        self.assertEqual(self.review.call_count, 2)

    def test_error_redaction_and_failed_thread_start_release(self):
        self.review.side_effect = RuntimeError("https://example.invalid/?sig=hidden")
        self.click("查看本机状态")
        self.assertNotIn("hidden", self.text())
        with patch.object(threading.Thread, "start", side_effect=RuntimeError):
            self.click("重试检查")
        self.assertIn("后台任务", self.text())

    def test_unknown_product_and_wrapped_metadata(self):
        with patch.object(ui.channel, "_entry", side_effect=ui.channel.Problem("未审核")):
            box = self.build()
            self.assertIn("未审核", self.text(box))
            self.assertFalse(any("clicked" in w.handlers for w in box.walk()))
        self.click("查看本机状态")
        self.click("预览安装")
        for node in self.root.walk():
            if "label" in node.props and "clicked" not in node.handlers:
                self.assertTrue(node.props["wrap"])
                self.assertEqual(node.props["wrap_mode"], 1)

    def test_readback_notice_survives_follow_up_review_failure(self):
        self.click("查看本机状态")
        self.click("预览安装")
        self.review.side_effect = ui.channel.Problem("无法再次检查授权盘。")
        self.click("确认安装")
        self.assertIn("已安装。无法再次检查授权盘。", self.text())
        self.assertEqual(self.apply.call_count, 1)
        self.gio.Subprocess.new.assert_not_called()

    def test_held_record_keeps_status_and_explicit_removal_only(self):
        item = ui.channel._HELD_SABER
        ui.channel._entry.return_value = item
        with patch.object(ui.channel.os, "confstr", return_value="glibc 2.41", create=True):
            reason = ui.channel.compatibility_notice(item)
            self.root = self.build(app_id="saber")
        self.assertIn("需要 GLIBC 2.43", self.text())
        self.assertIn("本机为 GLIBC 2.41", self.text())
        self.assertIn("暂不提供安装/更新", self.text())
        status = dict(action="unavailable", installed=None, target=item.current, description=reason, can_rollback=False)
        self.review.side_effect = None
        self.review.return_value = status
        self.click("查看本机状态")
        self.assertIn("尚未安装", self.text())
        self.assertEqual([w.props["label"] for w in self.root.walk() if "clicked" in w.handlers], ["刷新状态"])
        record = dict(self.record(item.previous.version), managed_id=item.previous.sha256, size=item.previous.size)
        self.review.return_value = dict(status, installed=record)
        self.click("刷新状态")
        self.assertIn("已安装 1.37.2", self.text())
        self.assertIn("installed.AppImage", self.text())
        self.assertEqual([w.props["label"] for w in self.root.walk() if "clicked" in w.handlers],
                         ["刷新状态", "卸载…"])
        self.review.return_value = dict(status, action="remove", description="保留个人资料")
        self.click("卸载…")
        self.assertIn("保留个人资料", self.text())
        self.assertFalse(self.button("确认卸载").focused)
        self.apply.assert_not_called()
        self.gio.Subprocess.new.assert_not_called()
