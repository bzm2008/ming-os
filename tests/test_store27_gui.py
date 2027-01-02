"""GTK smoke and deterministic queue tests. No download, install or authorization."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import types
import unittest
from unittest import mock
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("store27", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)


class Store27Tests(unittest.TestCase):
    def test_task_sound_only_verified_active_long_install_or_update(self):
        item = {"source_id": "vendor-official", "app_id": "fixture", "package_name": "fixture"}
        for case in ("complete", "duplicate", "warning", "cancelled", "download",
                     "unverified", "wrong-app", "wrong-action", "short", "closed", "inactive", "remove"):
            cue = mock.Mock()
            jobs = store.StoreJobs(None, None, mock.Mock(), completed_sound=cue)
            jobs._advance = mock.Mock()
            action = "remove" if case == "remove" else "install"
            job = {"item": item, "action": action, "key": "fixture", "notify": None,
                   "state": "active", "sound_started_at": time.monotonic() - (1 if case == "short" else 8)}
            result = {"ok": True, "state": "succeeded", "provider": "vendor-official",
                      "app_id": "fixture", "action": action,
                      "installed_state": {"installed": action != "remove", "version": "1.0"}}
            edits = {"warning": {"state": "refresh_warning"}, "cancelled": {"state": "authorization_cancelled", "ok": False},
                     "download": {"state": "downloading"}, "unverified": {"installed_state": {}},
                     "wrong-app": {"app_id": "different"}, "wrong-action": {"action": "update"}}
            result.update(edits.get(case, {}))
            jobs.closed = case == "closed"
            jobs.active = None if case == "inactive" else job
            jobs.jobs.append(job)
            if case == "duplicate":
                job["result"] = {"already": True}
            jobs._finish(job, result)
            if case == "complete":
                cue.assert_called_once_with("task-complete")
                jobs._finish(job, result)
                cue.assert_called_once_with("task-complete")
            else:
                cue.assert_not_called()
        success = {"state": "installed", "ok": True, "action": "install", "installed": True,
                   "package": "fixture", "version": "1.0"}
        started = time.monotonic() - 8
        self.assertTrue(store.local_sound_completion(success, ("fixture", "1.0"), started))
        self.assertFalse(store.local_sound_completion(success, ("other", "1.0"), started))
        self.assertFalse(store.local_sound_completion(success, ("fixture", "1.0"), time.monotonic()))
        self.assertFalse(store.local_sound_completion(dict(success, state="installed_without_launcher"), ("fixture", "1.0"), started))

    def test_store_prompt_has_exactly_one_scale_class_in_both_directions(self):
        classes = {"ming-store-prompt", "destructive-action"}
        dialog = types.SimpleNamespace(add_css_class=classes.add, remove_css_class=classes.discard)
        for scale in (*store.TYPE_STEPS, *reversed(store.TYPE_STEPS)):
            store._scale_prompt(dialog, scale)
            self.assertEqual(classes, {"ming-type-%d" % scale, "ming-store-prompt", "destructive-action"})
            self.assertIn("window.ming-store-prompt.ming-type-%d { font-size: %gpx; }" %
                          (scale, 14*scale/100), store.MING_MINT_CSS)

    def test_message_width_respects_parent_space_and_shrinks_back_after_scale(self):
        dialog = mock.Mock()
        for percent, area, width in ((200, 1292, 776), (200, 640, 576), (125, 1000, 485), (100, 1000, 388)):
            store._scale_prompt(dialog, percent, area)
            dialog.set_size_request.assert_called_with(width, -1)
            dialog.set_default_size.assert_called_with(width, -1)

    def test_offline_curated_index_is_small_and_uses_one_local_read(self):
        controller = store.StoreController()
        provider = controller.catalog.registry.get("debian-apt")
        with mock.patch.object(provider, "refresh_catalog", side_effect=AssertionError("large index")), \
                mock.patch.object(store, "_store_packages", return_value={
                    "wechat": {"installed": True, "version": "1.0", "architecture": "amd64"},
                }) as readback:
            rows = store._store_inventory(controller, curated=True)["items"]
        readback.assert_called_once()
        entries = {item["app_id"]: item for item in rows}
        self.assertIn("vlc", entries)
        self.assertTrue(entries["wechat"]["_installed_state"]["installed"])
        self.assertFalse(entries["vlc"]["_installed_state"]["installed"])
        self.assertEqual("ming-local", entries["ming-calculator"]["origin"])
        self.assertFalse(entries["ming-calculator"]["_installed_state"]["installed"])

    def test_one_provider_failure_does_not_erase_another_source(self):
        controller = store.StoreController()
        provider = controller.catalog.registry.get("vendor-official")
        with mock.patch.object(provider, "search", side_effect=OSError("offline")), \
                mock.patch.object(store, "_store_packages", return_value=None):
            snapshot = store._store_inventory(controller, "vlc", curated=True)
        self.assertEqual("vendor-official", snapshot["statuses"][0]["source_id"])
        self.assertEqual("vlc", snapshot["items"][0]["app_id"])
        self.assertEqual("status_unavailable", snapshot["items"][0]["_installed_state"]["state"])

    def test_bulk_package_readback_ignores_removed_or_incomplete_packages(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0,
            "vlc\tii \t1.2\tamd64\nold\trc \t2\tall\nheld\thi \t3\tamd64\nbad\tiF \t2\tall\n"
            "broken\tiiR\t4\tamd64\nbroken-held\thiR\t4\tamd64\n", ""))
        self.assertEqual({"vlc", "held"}, set(store._store_packages(runner)))
        runner.assert_called_once()
        self.assertEqual("dpkg-query", runner.call_args.args[0][0])
        self.assertFalse(runner.call_args.kwargs["shell"])

    def test_single_scan_preserves_interruptions_without_treating_them_as_installed(self):
        run=mock.Mock(return_value=subprocess.CompletedProcess([],0,
            "wps-office\trH \t3\tamd64\nother\tii \t4\tamd64\nold\trc \t1\tall\n"
            "held\thi \t2\tamd64\nother\tiF \t1\ti386\nbad\tiiR\t1\tall\n",""))
        packages=store._store_packages(run)
        self.assertEqual(set(packages),{"held"})
        self.assertEqual(set(packages.pending),{"wps-office","other","bad"})
        self.assertIn("卸载中断",packages.pending["wps-office"]["notice"])
        self.assertIn("配置中断",packages.pending["other"]["notice"])
        self.assertIn("需要修复",packages.pending["bad"]["notice"])
        for row in packages.pending.values():
            self.assertFalse(row["installed"])
            self.assertEqual(row["state"],"configuration_pending")
        run.assert_called_once()
        controller=store.StoreController()
        with mock.patch.object(store,"_store_packages",return_value=packages):
            rows=store._store_inventory(controller,"金山",curated=True)["items"]
        office=next(item for item in rows if item["app_id"]=="wps")
        self.assertIn("卸载中断",store._maintenance_notice(office,office["_installed_state"]))

    def test_interrupted_vendor_and_apt_are_consistent_in_featured_and_search(self):
        controller = store.StoreController()
        for source, app in (("vendor-official", "wps"), ("debian-apt", "vlc")):
            provider = controller.catalog.registry.get(source)
            def query(command, timeout):
                self.assertEqual(command[0], "dpkg-query")
                return 0, "ii \t1\tamd64\nrH \t1\ti386\n", ""
            with mock.patch.object(provider, "runner", side_effect=query) as probe:
                row, = controller.featured_variants({"sources": [(source, app)]})
                state = row["item"]["_installed_state"]
                self.assertFalse(state["installed"])
                self.assertEqual(state["state"], "configuration_pending")
                self.assertIn("卸载中断", state["notice"])
                self.assertEqual(probe.call_count, 1)
        for flags in ("rc ", "pc "):
            state = controller.core._installed_deb_state(0, flags + "\t1\tamd64")
            self.assertFalse(state["installed"])
            self.assertNotIn("state", state)
        self.assertEqual("status_unavailable", controller.core._installed_deb_state(2, "")["state"])

    def test_no_blind_retry_after_pending_or_readback_failure(self):
        controller = store.StoreController()
        for state in ("configuration_pending", "readback_failed", "maintenance_hold", "dpkg_broken"):
            record = dict(provider="vendor-official", app_id="wps", action="remove", state=state, ok=False)
            shown = store.operation_presentation(record)
            self.assertEqual((shown["retry_label"], shown["retry_action"]), ("检查软件包", "check"))
            self.assertEqual(store._local_deb_outcome(record)[0], "warning")
            with mock.patch.object(controller, "run_transaction") as transact:
                with self.assertRaisesRegex(ValueError, "铭卫"):
                    controller.retry_failure(record)
                transact.assert_not_called()
        self.assertFalse(store._requires_package_review(dict(state="readback_failed", provider="wine-official")))
        self.assertFalse(store._requires_package_review(dict(state="network_failed")))

    def test_retained_office_data_is_detected_without_following_links_or_opening_files(self):
        with mock.patch.object(Path,"lstat",return_value=object()) as inspect, \
                mock.patch.object(Path,"open",side_effect=AssertionError("read not allowed")), \
                mock.patch.object(Path,"iterdir",side_effect=AssertionError("listing not allowed")):
            self.assertIn("暂不支持覆盖安装",store._wps_existing_notice())
            inspect.assert_called_once()
        with mock.patch.object(Path,"lstat",side_effect=PermissionError):
            self.assertIn("暂停",store._wps_existing_notice())
        with mock.patch.object(Path,"lstat",side_effect=FileNotFoundError):
            self.assertEqual("",store._wps_existing_notice())

    def test_store_resources_are_local_svg(self):
        for name in ("office", "store", "compass", "download", "circle-check", "layout-grid",
                     "chart-no-axes-column", "refresh-cw", "folder-open", "circle-alert", "settings"):
            ET.parse(store.STORE_ART / (name + ".svg"))
        for name, _summary in store.STORE_COPY.values():
            ET.parse(store.STORE_ART / (name + ".svg"))

    def test_store_preview_symbols_are_local_and_distinguish_tasks(self):
        for key, symbol in (("wps","doc"),("qq","messages"),("wechat","chat"),
                            ("uuyc","remote"),("workbuddy","assistant"),("feishu","team"),
                            ("tencent-meeting","meeting"),("dingtalk","agenda"),
                            ("baidunetdisk","cloud"),("youdao-dict","learning"),
                            ("tencent-docs","sheets"),("trae","code"),("unknown","tools")):
            self.assertEqual(store.fallback_art({"app_id":key,"icon":"../../unexpected"}), symbol)
        for symbol in set(store._TOPIC_ART.values()) | {"messages","sheets","agenda","meeting"}:
            path = store.STORE_ART / (symbol + ".svg")
            self.assertFalse(path.is_symlink())
            for elem in ET.parse(path).iter():
                self.assertNotIn(elem.tag.split("}")[-1], ("script","image","foreignObject","use"))
                self.assertFalse(any(attr.split("}")[-1].startswith(("on", "href")) for attr in elem.attrib))

    def test_wps_acquire_action_requires_validated_publisher_channel(self):
        item = dict(app_id="wps", source_id="vendor-official", installation_mode="user-provided",
                    vendor_homepage="https://linux.wps.cn/")
        self.assertTrue(store._wps_handoff_available(item))
        for change in (dict(app_id="other"), dict(installation_mode="website"),
                       dict(vendor_homepage="https://wps.cn.invalid/"), dict(source_id="spark-public")):
            self.assertFalse(store._wps_handoff_available(dict(item, **change)))

    def test_product_detail_requires_an_exact_readback_for_its_own_package(self):
        item = {"app_id": "filezilla", "source_id": "debian-apt"}
        result = dict(action="install", state="succeeded", ok=True, app_id="filezilla",
                      provider="debian-apt", installed_state=dict(installed=True, version="3.68.1-1"))
        self.assertEqual(store.completed_installation(item, result), result["installed_state"])
        for changed in (dict(state="downloading"), dict(ok=False), dict(provider="spark-public"),
                        dict(app_id="another-app"), dict(installed_state={}),
                        dict(installed_state={"installed": True}), dict(action="remove")):
            self.assertIsNone(store.completed_installation(item, dict(result, **changed)))
        removed = dict(result, action="remove", installed_state={"installed": False})
        self.assertEqual(store.completed_installation(item, removed), {"installed": False})
        self.assertEqual(store.completed_installation(item, dict(removed, state="refresh_warning")),
                         {"installed": False})
        self.assertIsNone(store.completed_installation(item, dict(removed, state="refresh_warning", ok=False)))
        self.assertIsNone(store.completed_installation(item, dict(removed, state="refresh_warning", app_id="x")))

    def test_queue_serializes_deduplicates_and_cancels_only_waiting_jobs(self):
        release = threading.Event()
        calls = []
        finished = threading.Event()

        def run(action, provider, app_id, progress_callback):
            calls.append(app_id)
            progress_callback({"state": "awaiting_authorization"})
            release.wait(3)
            return {"ok": True, "state": "succeeded"}

        jobs = store.StoreJobs(types.SimpleNamespace(run_transaction=run),
                               lambda callback, *args: callback(*args), lambda: None)
        first = {"app_id": "one", "source_id": "debian-apt"}
        second = dict(first, app_id="two")
        third = dict(first, app_id="three")
        try:
            self.assertTrue(jobs.enqueue(first, "install"))
            self.assertFalse(jobs.enqueue(first, "install"))
            self.assertTrue(jobs.enqueue(second, "install"))
            self.assertTrue(jobs.enqueue(third, "install", lambda j: finished.set() if j.get("result") else None))
            self.assertFalse(jobs.cancel(jobs.jobs[0]))
            self.assertTrue(jobs.cancel(jobs.jobs[1]))
        finally:
            release.set()
        self.assertTrue(finished.wait(3))
        self.assertEqual(["one", "three"], calls)
        self.assertEqual("cancelled", jobs.jobs[1]["state"])


def descend(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descend(child)
        child = child.get_next_sibling()


@unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"),
                     "requires GTK and X11, e.g. xvfb-run")
class Store27NativeGtkTests(unittest.TestCase):
    def test_discovery_search_and_queue(self):
        if not store.gtk_dependency_status()["ok"]:
            self.skipTest("requires GTK 4 and libadwaita")
        from gi.repository import Adw, Gdk, Gio, GLib, Gtk
        Adw.init()
        if not hasattr(Adw, "Dialog"):
            self.skipTest("requires libadwaita 1.5+")
        app = Adw.Application(application_id="os.ming.Tests.StoreDiscovery", flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        provider = Gtk.CssProvider()
        provider.load_from_data(store.MING_MINT_CSS.encode("utf-8"))
        display = Gdk.Display.get_default()
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.addCleanup(Gtk.StyleContext.remove_provider_for_display, display, provider)
        controller = store.StoreController()
        apt = controller.catalog.registry.get("debian-apt")
        apt.appstream_paths = ()
        apt.runner = lambda *_, **kw: (0, "vlc:\n  Candidate: 3.0.1\n  Version table:\n     3.0.1 500\n"
                                      "        500 https://deb.debian.org/debian trixie/main amd64 Packages\n", "")
        # Isolated queue test. Model a single signed candidate independent of the
        # packages on the test runner. Actual APT resolution has its own VM lane.
        review = controller.core.install_review()
        preview = review.load()._plan(dict(name="vlc", version="3.0.1", architecture="amd64",
                    source="Debian trixie main", sha256="c"*64, previous_version=None,
                    archive_bytes=2048, cached=False, download_bytes=2048,
                    installed_bytes=8192, size_known=True), [])
        controller.repository_preview = mock.Mock(return_value=preview)
        controller.live_mode = lambda: False
        events = []

        def transaction(action, source, app_id, progress_callback):
            events.append((action, source, app_id))
            progress_callback({"state": "awaiting_authorization"})
            if len(events) == 1:
                return {"ok": False, "state": "authorization_failed", "message": "测试授权取消"}
            return {"ok": True, "state": "succeeded", "message": "测试事务完成"}

        controller.run_transaction = transaction
        window = store._build_window(app, controller)
        self.addCleanup(window.destroy)
        window.present()

        def widgets():
            return list(descend(window))

        def named(style):
            return [item for item in widgets() if item.has_css_class(style) and item.get_mapped()]

        def labels():
            return [item.get_text() for item in widgets() if isinstance(item, Gtk.Label) and item.get_mapped()]

        def wait(condition):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                if condition():
                    return
                time.sleep(.003)
            self.fail("GTK timed out, visible labels: %r" % labels())

        wait(lambda: len(named("store-shortcut")) >= 8)
        until = time.monotonic() + .55
        wait(lambda: time.monotonic() >= until)
        self.assertIn("轻松办公，从这里开始", labels())
        self.assertIn("微信", labels())
        self.assertIn("下载管理", labels())
        self.assertIn("管理", labels())
        for page in ("downloads", "local", "sources"):
            row = next(item for item in widgets() if getattr(item, "page_name", "") == page)
            ok, rect = row.compute_bounds(window)
            self.assertTrue(ok and row.get_mapped() and rect.get_y() >= 0, page)
            self.assertLessEqual(rect.get_y() + rect.get_height(), window.get_height(), page)
        cards = named("store-app")
        self.assertGreater(cards[0].get_width(), 240)
        self.assertLess(cards[0].get_width(), window.get_width() / 2)
        evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
        if evidence and shutil.which("import"):
            directory = Path(evidence)
            directory.mkdir(parents=True, exist_ok=True)
            subprocess.run(["import", "-window", "root", str(directory / "store-home.png")],
                           check=True, timeout=10)
        search = next(item for item in widgets() if isinstance(item, Gtk.SearchEntry))
        self.assertLessEqual(search.get_width(), 310)
        search.set_text("vlc")
        wait(lambda: len(named("store-shortcut")) == 1 and "VLC 媒体播放器" in labels())
        named("store-shortcut")[0].emit("clicked")
        wait(lambda: "软件介绍" in labels() and review.summary(preview) in labels())
        self.assertIn("依赖已满足", review.summary(preview))
        self.assertIn("下载 2.0 KiB", review.summary(preview))
        self.assertEqual(controller.repository_preview.call_args[0][0]["app_id"], "vlc")
        self.assertEqual([], events)
        install = next(item for item in widgets() if isinstance(item, Gtk.Button)
                       and item.get_label() == "安装" and item.get_mapped())
        install.emit("clicked")
        wait(lambda: len(events) == 1 and "重试" in labels())
        next(item for item in widgets() if isinstance(item, Gtk.Button)
             and item.get_tooltip_text() == "下载管理").emit("clicked")
        wait(lambda: "测试授权取消" in labels())
        cards = named("ming-store-message")
        self.assertTrue(cards)
        self.assertTrue(all(isinstance(item.get_parent(), Gtk.ListBox) for item in cards))
        retry = next(item for item in widgets() if isinstance(item, Gtk.Button)
                     and item.get_label() == "重试" and item.get_mapped())
        # Leave high-idle background work pending until the retry result
        # appears. Terminal state and its redraw must not require an idle UI.
        blocker = GLib.idle_add(lambda: GLib.SOURCE_CONTINUE, priority=GLib.PRIORITY_HIGH_IDLE)
        try:
            retry.emit("clicked")
            # The active control must survive its own callback. Even a second
            # immediate click cannot submit another authorization.
            self.assertIs(retry.get_root(), window)
            retry.emit("clicked")
            wait(lambda: "测试事务完成" in labels())
        finally:
            GLib.source_remove(blocker)
        self.assertEqual([("install", "debian-apt", "vlc")] * 2, events)
        self.assertGreaterEqual(controller.repository_preview.call_count, 3)

        sidebar = next(item for item in widgets() if isinstance(item, Gtk.ListBox)
                       and item.has_css_class("ming-store-sidebar"))
        sidebar.select_row(next(item for item in widgets() if getattr(item, "page_name", "") == "sources"))
        wait(lambda: "联网核验" in labels() and "检查与修复" in labels())
        self.assertTrue(any("Ming 镜像内置" in label for label in labels()))
        self.assertTrue(any("厂商直供" in label for label in labels()))
        if evidence and shutil.which("import"):
            until = time.monotonic() + .4
            wait(lambda: time.monotonic() >= until)
            subprocess.run(["import", "-window", "root", str(directory / "store-sources.png")],
                           check=True, timeout=10)
        controller.process_spawner = mock.Mock()
        next(item for item in widgets() if isinstance(item, Gtk.Button)
             and item.get_label() == "检查与修复" and item.get_mapped()).emit("clicked")
        controller.process_spawner.assert_called_once_with(("/usr/local/bin/ming-mirrors",), shell=False)
        blocker = GLib.idle_add(lambda: GLib.SOURCE_CONTINUE, priority=GLib.PRIORITY_HIGH_IDLE)
        try:
            sidebar.select_row(next(item for item in widgets() if getattr(item, "page_name", "") == "updates"))
            wait(lambda: "打开更新中心" in labels() and "其他已安装软件" in labels())
        finally:
            GLib.source_remove(blocker)
        window.open_search("Visual Studio Code")
        wait(lambda: search.get_text() == "Visual Studio Code" and "VS Code（代码编辑器）" in labels())
        self.assertEqual(2, len(events))

    @unittest.skipUnless(os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "requires a private session bus")
    def test_secondary_process_forwards_search_to_first_window(self):
        import sys
        import tempfile
        if not store.gtk_dependency_status()["ok"]:
            self.skipTest("requires GTK 4 and libadwaita")
        from gi.repository import Adw
        if not hasattr(Adw, "Dialog"):
            self.skipTest("requires libadwaita 1.5+")
        # Use a separate application ID and never activate a user's real store.
        program = """
import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location("ming_ui", sys.argv[1])
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
ui.APP_ID = "cn.sca.ming.StoreTest" + sys.argv[2]
marker = pathlib.Path(sys.argv[3])
build = ui._build_window
def observe(app, controller, **kwargs):
    window = build(app, controller, **kwargs)
    search = window.open_search
    def forward(query):
        search(query)
        marker.write_text(query)
        app.quit()
    window.open_search = forward
    marker.write_text("ready")
    return window
ui._build_window = observe
raise SystemExit(ui.main(sys.argv[4:]))
"""
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "dispatch"
            command = [sys.executable, "-c", program, str(ROOT / "assets/ming-store.py"),
                       str(os.getpid()), str(path)]
            process = subprocess.Popen(command)
            try:
                deadline = time.monotonic() + 10
                while not path.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertEqual("ready", path.read_text())
                subprocess.run([*command, "--search", "中文 Visual Studio Code"], check=True, timeout=8)
                self.assertEqual("中文 Visual Studio Code", path.read_text())
                self.assertEqual(0, process.wait(timeout=8))
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)


class Store27SourceTests(unittest.TestCase):
    def test_source_health_uses_only_real_local_candidates(self):
        controller = store.StoreController()
        apt = controller.catalog.registry.get("debian-apt")
        apt.appstream_paths = ()
        apt.runner = mock.Mock(return_value=(0, """ming-checksum:
  Installed: 0.1.0
  Candidate: 0.1.0
  Version table:
 *** 0.1.0 500
        500 file:/usr/share/ming-os/packages/ ./ Packages
        100 /var/lib/dpkg/status
ming-search:
  Candidate: 27
  Version table:
     27 500
        500 https://example.invalid/debian trixie/main amd64 Packages
git:
  Candidate: 2
  Version table:
 *** 2 100
        100 /var/lib/dpkg/status
     1 500
        500 https://deb.debian.org/debian trixie/main amd64 Packages
vlc:
  Candidate: 3
  Version table:
     3 500
        500 https://deb.debian.org/debian trixie/main amd64 Packages
""", ""))
        spark = controller.catalog.registry.get("spark-public")
        spark.fetcher = mock.Mock(side_effect=AssertionError("network"))
        rows = {row["source_id"]: row for row in controller.source_health()}
        apt.runner.assert_called_once()
        self.assertEqual(1, rows["ming-local"]["candidates"])
        self.assertEqual(1, rows["debian-apt"]["candidates"])
        # Count exact development candidates only, without making a launch claim. Runtime
        # holds must not inflate the number of installable desktop releases.
        vendor = controller.catalog.registry.get("vendor-official")
        offered = {item["app_id"] for item in vendor.search("")
                   if item["enabled"] and item["installation_mode"] == "catalog"}
        pilots = json.loads((ROOT / "tools/qa/desktop-pairs27/candidate-intake.json").read_bytes())
        self.assertEqual(offered, {"qq","wechat","tencent-meeting","dbeaver","motrix","marktext","workbuddy","feishu"}
                         | set(pilots))
        self.assertEqual(len(offered), rows["vendor-official"]["candidates"])
        self.assertEqual("不可用", rows["ming-official"]["capability"])
        self.assertFalse(controller.refresh_provider("ming-official")["ok"])
        self.assertEqual(0, rows["spark-public"]["candidates"])
        spark.fetcher.assert_not_called()
        with self.assertRaises(controller.core.ProviderUnavailable):
            apt.resolve("ming-search")

    def test_steam_preflight_reports_missing_runtime_without_changing_architecture(self):
        apt = store.StoreController().catalog.registry.get("debian-apt")
        apt.runner = mock.Mock(return_value=(100, "", "Depends: steam-libs-i386 not installable"))
        with mock.patch.object(apt, "resolve", return_value={"apt_target": "steam-installer=1"}):
            ready, note = apt.install_plan("steam-installer")
        self.assertFalse(ready)
        self.assertIn("32 位运行库", note)
        apt.runner.assert_called_once_with(["apt-get", "-s", "--no-remove", "--no-install-recommends",
                                            "install", "steam-installer=1"], timeout=12)

    def test_vendor_release_is_bound_to_actual_vendor_and_version(self):
        controller = store.StoreController()
        provider = controller.catalog.registry.get("vendor-official")
        release = provider.resolve("dbeaver")
        self.assertEqual(release["version"], release["resolved_version"])
        self.assertEqual(release["identity"]["sha256"], release["sha256"])
        self.assertTrue(release["download_url"].endswith("/" + release["artifact_filename"]))
        for change in ({"download_url": release["download_url"].replace("dbeaver/", "other/")},
                       {"version": "1.0.0"}, {"package_name": "another-application"}):
            with mock.patch.object(provider, "get", return_value=dict(release, **change)):
                with self.assertRaises(controller.core.ProviderUnavailable):
                    provider.resolve("dbeaver")
        beta = provider.resolve("feishu")
        self.assertTrue(controller.core.matches_brand_deb("feishu", beta))
        self.assertEqual(beta["package_name"],"bytedance-feishu-stable")
        self.assertIn("测试版",beta["installation_note"])
        self.assertTrue(provider.resolve("wps")["requires_user_artifact"])
        self.assertFalse(store.official_link({"vendor_homepage": "https://www.feishu.cn:8000/download"}))

    def test_unfinished_configuration_has_no_retry_install_action(self):
        outcome, message = store._local_deb_outcome(dict(
            state="configuration_pending", ok=False, installed=False, error="配置中断"))
        self.assertEqual((outcome, message), ("warning","配置中断"))

    def test_download_pause_releases_queue_and_retries_only_after_resume(self):
        pause = threading.Event()
        paused = threading.Event()
        finished = threading.Event()
        runs = []

        def run(action, source, app_id, progress_callback):
            runs.append(app_id)
            if len(runs) == 1:
                progress_callback({"state": "downloading", "received": 5, "total": 10})
                pause.set()
                progress_callback.pause_requested.wait(4)
                return {"state": "paused"}
            return {"ok": True, "state": "succeeded"}

        def notify(job):
            if job["state"] == "paused":
                paused.set()
            elif job["state"] == "succeeded":
                finished.set()

        jobs = store.StoreJobs(types.SimpleNamespace(run_transaction=run),
                               lambda cb, *args: cb(*args), lambda: None)
        item = {"app_id": "demo", "source_id": "spark-public"}
        jobs.enqueue(item, "install", notify)
        self.assertTrue(pause.wait(3))
        job = jobs.jobs[0]
        self.assertIn("50%", job["label"])
        self.assertTrue(jobs.pause(job))
        self.assertTrue(paused.wait(3))
        self.assertFalse(jobs.enqueue(item, "install"))
        self.assertTrue(jobs.resume(job))
        self.assertTrue(finished.wait(3))
        self.assertEqual(["demo", "demo"], runs)

    def test_real_pipe_transfers_progress_pause_and_terminal_json(self):
        import sys
        events = []

        def progress(event):
            events.append(event)
            progress.pause_requested.set()

        progress.pause_requested = threading.Event()
        helper = """
import json, os, select
assert os.read(0, 1) == b'1'
print(json.dumps(dict(event='progress', state='downloading', percent=30)), flush=True)
assert select.select([0], [], [], 4)[0] and os.read(0, 1) == b'p'
print(json.dumps(dict(ok=False, state='paused')))
"""
        result = store.StoreController._stream_transaction([sys.executable, "-c", helper], progress)
        self.assertEqual(0, result.returncode)
        self.assertEqual(30, events[0]["percent"])
        self.assertEqual("paused", __import__("json").loads(result.stdout)["state"])
