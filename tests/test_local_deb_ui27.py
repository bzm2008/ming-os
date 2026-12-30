"""Local DEB review tests. Build only a fixture and replace privileged execution."""
import importlib.util
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ming_store_deb_ui", ROOT / "assets/ming-store.py")
STORE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STORE)


class DebReviewResults(unittest.TestCase):
    def test_installed_warnings_do_not_offer_another_install(self):
        for state in ("installed_without_launcher", "installed_with_refresh_warning"):
            outcome, text = STORE._local_deb_outcome({
                "ok": False, "state": state, "installed": True, "error": "已安装，桌面入口异常"})
            self.assertEqual("warning", outcome)
            self.assertIn("桌面入口异常", text)
        for result in ({"ok": False, "state": "installed"}, {}, {"state": "authorization_failed"}):
            self.assertEqual("retry", STORE._local_deb_outcome(result)[0])

    def test_source_changed_during_copy_is_cleaned_without_authorization(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(
                os.environ, {"XDG_RUNTIME_DIR": directory}):
            source = pathlib.Path(directory) / "sample.deb"
            source.write_bytes(b"first")
            stamp = STORE._local_deb_stamp(source)
            authorize = mock.Mock()
            controller = STORE.StoreController(
                catalog=object(), command_runner=authorize, deb_inspector=lambda _: {
                    "package": "demo", "version": "1.0", "architecture": "all"})
            controller.live_mode = lambda: False

            def copy_then_change(reader, writer, length):
                writer.write(reader.read())
                source.write_bytes(b"changed")

            with mock.patch.object(STORE.shutil, "copyfileobj", side_effect=copy_then_change):
                result = controller.install_local_deb(source, reviewed=stamp)
            authorize.assert_not_called()
            self.assertEqual("file_changed", result["state"])
            self.assertFalse(list((source.parent / "ming-os/store/local-deb").iterdir()))

    def test_replaced_file_requires_fresh_review_even_with_same_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "demo.deb"
            path.write_bytes(b"first")
            stamp = STORE._local_deb_stamp(path)
            other = path.with_name("other.deb")
            other.write_bytes(b"other")
            other.replace(path)
            self.assertNotEqual(stamp, STORE._local_deb_stamp(path))


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


@unittest.skipUnless(os.environ.get("DISPLAY") and shutil.which("dpkg-deb")
                     and importlib.util.find_spec("gi"),
                     "requires Xvfb, dpkg-deb and PyGObject")
class LocalDebGtkReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not STORE.gtk_dependency_status()["ok"]:
            raise unittest.SkipTest("requires GTK 4 and libadwaita")
        from gi.repository import Adw, Gdk, Gio, GLib, Gtk
        Adw.init()
        if not hasattr(Adw, "Dialog"):
            raise unittest.SkipTest("requires libadwaita 1.5+")
        cls.Gtk, cls.GLib = Gtk, GLib
        cls.app = Adw.Application(application_id="os.ming.Tests.LocalDeb", flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        css = Gtk.CssProvider()
        css.load_from_data(STORE.MING_MINT_CSS.encode("utf-8"))
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(
            display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        cls.addClassCleanup(Gtk.StyleContext.remove_provider_for_display, display, css)

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = pathlib.Path(work.name).resolve()
        self.source = self.root / "本地示例安装包.deb"
        package = self.root / "build"
        control = package / "DEBIAN" / "control"
        control.parent.mkdir(parents=True)
        control.write_text(
            "Architecture: all\nDescription: 本地测试软件包\n 仅用于界面验证 <b>演示</b>\n"
            "Maintainer: Test <test@example.invalid>\nVersion: 2:1.0~rc1-1\n"
            "Package: ming+demo\n", encoding="utf-8")
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(package), str(self.source)],
                       check=True, capture_output=True, timeout=20)
        runtime = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.root)})
        runtime.start()
        self.addCleanup(runtime.stop)
        self.calls = []

        def authorize(command, **options):
            staged = pathlib.Path(command[-1])
            self.calls.append((command, options["shell"], staged.read_bytes(),
                               stat.S_IMODE(staged.stat().st_mode)))
            result = ({"ok": False, "state": "authorization_failed"} if len(self.calls) == 1
                      else {"ok": True, "state": "installed", "installed": True})
            return subprocess.CompletedProcess(command, int(not result["ok"]), json.dumps(result), "")

        self.controller = STORE.StoreController(catalog=object(), command_runner=authorize)
        self.controller.live_mode = lambda: False
        self.controller.featured_apps = lambda: []

    def wait(self, condition):
        context = self.GLib.MainContext.default()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            context.iteration(False)
            if condition():
                return
            time.sleep(.002)
        self.fail("GTK did not reach expected state: %s" % self.labels())

    def labels(self):
        if not hasattr(self, "body"):
            return []
        return [item.get_text() for item in descendants(self.body)
                if isinstance(item, self.Gtk.Label)]

    def widget(self, css):
        return next(item for item in descendants(self.body) if item.has_css_class(css))

    def open_review(self, risk=False):
        self.window = STORE._build_window(self.app, self.controller, local_deb=str(self.source))
        self.addCleanup(self.window.destroy)
        self.window.present()
        self.wait(lambda: self.window.get_visible_dialog() is not None)
        self.dialog = self.window.get_visible_dialog()
        self.body = self.dialog.get_child()
        self.confirm = self.widget("deb-confirm")
        self.cancel = self.widget("deb-cancel")
        if risk:
            self.wait(lambda: self.widget("deb-risk-ack").get_mapped())
        else:
            self.wait(lambda: self.confirm.get_sensitive() and self.confirm.get_mapped())

    def test_local_remote_control_warning_is_required_for_each_read(self):
        # APT must observe the same synthetic name and version as the GTK inspector.
        # The empty test package contains no maintainer scripts or binaries.
        folder = self.root / "build"
        control = folder / "DEBIAN/control"
        control.write_text(control.read_text().replace("ming+demo", "uuyc").replace(
            "2:1.0~rc1-1", "4.53.0.8311-1"))
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(folder), str(self.source)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.open_review(risk=True)
        self.assertNotIn("重新检查", self.labels())
        self.assertIn("远程服务与数据清理风险", self.labels())
        check = self.widget("deb-risk-ack")
        self.assertFalse(check.get_active())
        self.assertFalse(self.confirm.get_sensitive())
        self.confirm.emit("clicked")
        self.assertFalse(self.calls)
        check.set_active(True)
        self.assertTrue(self.confirm.get_sensitive())
        check.set_active(False)
        self.assertFalse(self.confirm.get_sensitive())
        self.cancel.emit("clicked")
        self.assertFalse(self.calls)

    def test_ding_held_release_requires_separate_choice_and_cancels_without_install(self):
        # Synthetic metadata only. No third-party code or maintainer scripts.
        folder = self.root / "build"
        control = folder / "DEBIAN/control"
        control.write_text(control.read_text().replace("ming+demo", "com.alibabainc.dingtalk")
                           .replace("2:1.0~rc1-1", "9.0.0.261201001"))
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(folder), str(self.source)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.open_review(risk=True)
        self.assertIn("此版本未通过隔离检查", self.labels())
        self.assertIn("我了解此版本的权限和应用隔离风险", self.labels())
        check = self.widget("deb-risk-ack")
        self.assertFalse(check.get_active())
        self.assertFalse(self.confirm.get_sensitive())
        self.confirm.emit("clicked")
        self.assertFalse(self.calls)
        check.set_active(True)
        self.assertTrue(self.confirm.get_sensitive())
        check.set_active(False)
        self.assertFalse(self.confirm.get_sensitive())
        self.cancel.emit("clicked")
        self.assertFalse(self.calls)

    def wps_removal_dialog(self):
        from gi.repository import Adw
        version = "12.1.2.30327.AK.preread.sw"
        controller = STORE.StoreController()
        controller.live_mode = lambda: False
        controller.run_transaction = mock.Mock(side_effect=AssertionError("unexpected authorization"))
        controller.process_spawner = mock.Mock()
        apt = controller.catalog.registry.get("debian-apt")
        apt.appstream_paths = ()
        packages = {"wps-office": dict(installed=True, version=version, architecture="amd64")}
        def select(cls, predicate):
            return [w for w in descendants(self.body) if isinstance(w, cls) and w.get_mapped() and predicate(w)]

        def dialogs():
            return [w for w in self.Gtk.Window.list_toplevels()
                    if isinstance(w, Adw.MessageDialog) and w.get_mapped() and "卸载" in w.get_heading()]

        with mock.patch.object(STORE, "_store_packages", return_value=packages):
            self.body = STORE._build_window(self.app, controller)
            self.addCleanup(self.body.destroy)
            self.body.present()
            ready = lambda: select(self.Gtk.Button, lambda w: w.has_css_class("store-shortcut"))
            self.wait(ready)
            search, = select(self.Gtk.SearchEntry, lambda _: True)
            search.set_text("金山办公")
            def wps():
                return [b for b in ready() if "厂商官方" in (b.get_tooltip_text() or "") and
                        any(isinstance(w, self.Gtk.Label) and
                        w.get_text()=="WPS Office（金山办公）" for w in descendants(b))]
            self.wait(lambda: len(ready()) < 8 and len(wps()) == 1)
            wps()[0].emit("clicked")
            def actions():
                return select(self.Gtk.Button, lambda w: getattr(w, "store_action", None) == "remove"
                              and w.get_label() == "卸载")
            self.wait(actions)
            self.assertEqual(len(actions()), 1)
            actions()[0].emit("clicked")
            self.wait(dialogs)
            dialog, = dialogs()
            self.assertEqual(dialog.get_default_response(), "cancel")
            self.assertEqual(dialog.get_close_response(), "cancel")
            self.assertIn(version, dialog.get_body())
            self.assertIn("隔离用户目录", dialog.get_body())
            self.assertEqual(dialog.get_response_label("accept"), "检查后卸载")
            return controller, dialog, dialogs, select

    def test_wps_removal_shows_installed_version_and_cancel_never_queues(self):
        controller, dialog, dialogs, _ = self.wps_removal_dialog()
        cancel, = [w for w in descendants(dialog) if isinstance(w, self.Gtk.Button)
                   and w.get_mapped() and w.get_label() == "取消"]
        cancel.emit("clicked")
        self.wait(lambda: not dialogs())
        controller.run_transaction.assert_not_called()

    def finish_removal_fixture(self, state, *, unavailable=False, observe=None):
        controller, dialog, dialogs, select = self.wps_removal_dialog()
        ok = state in ("succeeded", "refresh_warning")
        controller.run_transaction.side_effect = None
        controller.run_transaction.return_value = dict(
            ok=ok, state=state, provider="vendor-official", app_id="wps",
            installed_state={"installed": False} if ok else {},
            message="软件操作已完成。" if ok else "WPS 卸载收尾脚本未完成。请先用铭卫检查软件包。")
        if observe and state == "succeeded":
            observe(self, "confirm", dialog, "检查后卸载")
        with mock.patch.object(pathlib.Path, "lstat", return_value=object()):
            retained = STORE._wps_existing_notice()
        accept, = [w for w in descendants(dialog) if isinstance(w, self.Gtk.Button)
                   and w.get_mapped() and w.get_label() == "检查后卸载"]
        def buttons(title):
            return select(self.Gtk.Button, lambda w: w.get_label() == title)
        with mock.patch.object(STORE, "_wps_existing_notice",
                               return_value=STORE.WPS_UNREADABLE if unavailable else retained), \
                mock.patch.object(STORE, "after_vendor_review",
                                  side_effect=lambda _d, _w, _schedule, submit, _blocked: submit()):
            accept.emit("clicked")
            self.wait(lambda: not dialogs() and buttons("检查软件包"))
            self.assertFalse(buttons("获取 WPS") or buttons("卸载") or buttons("重试"))
            if ok:
                self.assertIn("已卸载", self.labels())
                self.assertEqual("已保留原有目录" in self.labels(), not unavailable)
                self.assertEqual("暂时无法确认原有目录" in self.labels(), unavailable)
            else:
                self.assertNotIn("已卸载", self.labels())
            self.assertEqual(bool(buttons("重试刷新")), state=="refresh_warning")
            if observe:
                observe(self, state, self.body, "检查软件包")
            check, = buttons("检查软件包")
            check.emit("clicked")
            controller.process_spawner.assert_called_once_with(("/usr/local/bin/ming-care", "--page", "check"),
                                                               shell=False)
            if not ok:
                downloads, = select(self.Gtk.Button, lambda w: w.get_tooltip_text()=="下载管理")
                downloads.emit("clicked")
                self.wait(lambda: buttons("安装与更新历史") and buttons("检查软件包"))
                self.assertFalse(buttons("重试") or buttons("卸载"))
                if observe:
                    observe(self, "downloads", self.body, "检查软件包")
                check, = buttons("检查软件包")
                check.emit("clicked")
                self.assertEqual(controller.process_spawner.call_count, 2)
                controller.process_spawner.assert_called_with(("/usr/local/bin/ming-care", "--page", "check"),
                                                             shell=False)
            controller.run_transaction.assert_called_once_with(
                "remove", "vendor-official", "wps", progress_callback=mock.ANY,
                reviewed_removal="12.1.2.30327.AK.preread.sw")

    def test_confirmed_removal_blocks_new_copy_and_offers_check(self):
        self.finish_removal_fixture("succeeded")

    def test_refresh_warning_keeps_confirmed_removal_and_does_not_invent_directory(self):
        self.finish_removal_fixture("refresh_warning", unavailable=True)

    def test_incomplete_removal_goes_to_care_in_detail_and_downloads(self):
        self.finish_removal_fixture("readback_failed")

    def test_wps_install_from_file_also_discloses_observed_runtime_risk(self):
        folder = self.root / "build"
        control = folder / "DEBIAN/control"
        control.write_text(control.read_text().replace("ming+demo", "wps-office")
                           .replace("2:1.0~rc1-1", "12.1.2.30327.AK.preread.sw"))
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(folder), str(self.source)],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        self.open_review()
        self.assertTrue(self.widget("deb-office-warning").get_visible())
        self.assertIn("关闭沙盒", self.widget("deb-office-warning").get_text())
        self.cancel.emit("clicked")
        self.assertFalse(self.calls)

    def test_wps_existing_directory_allows_readback_but_never_authorization(self):
        folder = self.root / "build"
        control = folder / "DEBIAN/control"
        control.write_text(control.read_text().replace("ming+demo", "wps-office")
                           .replace("2:1.0~rc1-1", "12.1.2.30327.AK.preread.sw"))
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(folder), str(self.source)],
                       check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20)
        self.controller.process_spawner=mock.Mock()
        self.controller.install_local_deb=mock.Mock(side_effect=AssertionError("must not reinstall"))
        with mock.patch.object(STORE,"_wps_existing_notice",return_value="已有目录，暂停覆盖。") as seen:
            self.open_review()
            self.assertIn("已有目录，暂停覆盖。", self.labels())
            self.assertIn("重新检查", self.labels())
            self.confirm.emit("clicked")
            self.wait(lambda:seen.call_count==2 and self.confirm.get_sensitive())
            check=self.widget("deb-check-packages")
            self.assertTrue(check.get_visible())
            check.emit("clicked")
            self.controller.process_spawner.assert_called_once_with(
                ("/usr/local/bin/ming-care","--page","check"),shell=False)
            self.controller.install_local_deb.assert_not_called()
            self.assertFalse(self.calls)

    def test_missing_deb_message_does_not_expose_local_directories(self):
        self.source=self.root/"missing-example.deb"
        self.open_review()
        self.assertTrue(any("找不到安装包" in s for s in self.labels()))
        self.assertFalse(any(str(self.root) in s or "Errno" in s for s in self.labels()))
        self.assertFalse(self.calls)

    def test_pending_configuration_opens_read_only_health_check_without_reinstall(self):
        self.controller.process_spawner = mock.Mock()
        self.controller.install_local_deb = mock.Mock(return_value={
            "ok": False, "state": "configuration_pending", "error": "配置中断"})
        self.open_review()
        check = self.widget("deb-check-packages")
        self.assertFalse(check.get_visible())
        self.confirm.emit("clicked")
        self.wait(check.get_visible)
        self.assertFalse(self.confirm.get_visible())
        self.assertNotIn("重试安装", self.labels())
        self.confirm.emit("clicked")
        check.emit("clicked")
        self.controller.process_spawner.assert_called_once_with(
            ("/usr/local/bin/ming-care", "--page", "check"), shell=False)
        self.controller.install_local_deb.assert_called_once()
        self.assertFalse(self.calls)

    def test_deb_preview_real_fields_details_and_cancel_without_staging(self):
        self.open_review()
        self.assertIn("安装 ming+demo", self.labels())
        self.assertFalse(self.widget("deb-office-warning").get_visible())
        self.assertIn("版本 2:1.0~rc1-1　·　本地安装包", self.labels())
        for value in (self.source.name, str(self.root), "all", self.GLib.format_size(self.source.stat().st_size)):
            self.assertIn(value, self.labels())
        self.assertIn("尚未验证发布者", "".join(self.labels()))
        for action in (self.confirm, self.cancel, self.widget("deb-details")):
            self.wait(lambda: action.get_width() > 0)
            ok, rect = action.compute_bounds(self.window)
            self.assertTrue(ok and rect.get_x() >= 0 and rect.get_y() >= 0)
            self.assertLessEqual(rect.get_x() + rect.get_width(), self.window.get_width())
            self.assertLessEqual(rect.get_y() + rect.get_height(), self.window.get_height())
        self.assertEqual([], self.calls)
        evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
        if evidence and shutil.which("import"):
            until = time.monotonic() + .55
            self.wait(lambda: time.monotonic() >= until)
            directory = pathlib.Path(evidence)
            directory.mkdir(parents=True, exist_ok=True)
            subprocess.run(["import", "-window", "root", str(directory / "local-deb.png")],
                           check=True, timeout=10)
        self.widget("deb-details").emit("clicked")
        self.assertTrue(any(isinstance(item, self.Gtk.Label) and item.get_visible()
                            and "<b>演示</b>" in item.get_text() for item in descendants(self.body)))
        self.cancel.emit("clicked")
        self.wait(lambda: not self.window.get_visible())
        self.assertFalse((self.root / "ming-os/store/local-deb").exists())
        self.assertEqual([], self.calls)

    def test_synthetic_authorization_retries_then_cleans_both_staged_files(self):
        self.open_review()
        self.confirm.emit("clicked")
        self.confirm.emit("clicked")
        self.assertFalse(self.confirm.get_sensitive())
        self.wait(lambda: "重试安装" in self.labels())
        self.assertEqual(1, len(self.calls))
        self.assertTrue(self.confirm.get_sensitive())
        self.confirm.emit("clicked")
        self.wait(lambda: self.cancel.get_label() == "完成")
        self.assertFalse(self.confirm.get_visible())
        self.assertEqual(2, len(self.calls))
        for command, shell, data, mode in self.calls:
            self.assertEqual(["/usr/local/bin/ming-authorized-action", "package", "install"], command[:3])
            self.assertFalse(shell)
            self.assertEqual(self.source.read_bytes(), data)
            self.assertEqual(0o600, mode)
            staged = pathlib.Path(command[-1])
            self.assertEqual(self.root / "ming-os/store/local-deb", staged.parent)
            self.assertFalse(staged.exists())

    def test_changed_file_needs_a_second_review_and_never_authorizes_bad_metadata(self):
        self.open_review()
        original = self.source.read_bytes()
        self.source.write_bytes(b"broken")
        self.confirm.emit("clicked")
        self.wait(lambda: "重新读取" in self.labels())
        self.confirm.emit("clicked")
        self.wait(lambda: "无法读取安装包" in self.labels())
        self.source.write_bytes(original)
        self.confirm.emit("clicked")
        self.wait(lambda: "授权并安装" in self.labels() and self.confirm.get_sensitive())
        self.assertEqual([], self.calls)


if __name__ == "__main__":
    unittest.main()
