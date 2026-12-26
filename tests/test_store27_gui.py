"""GTK smoke and deterministic queue tests. No download, install or authorization."""
import importlib.util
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
            "vlc\tii \t1.2\tamd64\nold\trc \t2\tall\nheld\thi \t3\tamd64\nbad\tiF \t2\tall\n", ""))
        self.assertEqual({"vlc", "held"}, set(store._store_packages(runner)))
        runner.assert_called_once()
        self.assertEqual("dpkg-query", runner.call_args.args[0][0])
        self.assertFalse(runner.call_args.kwargs["shell"])

    def test_store_resources_are_local_svg(self):
        for name in ("office", "store", "compass", "download", "circle-check", "layout-grid",
                     "chart-no-axes-column", "refresh-cw", "folder-open", "circle-alert", "settings"):
            ET.parse(store.STORE_ART / (name + ".svg"))
        for name, _summary in store.STORE_COPY.values():
            ET.parse(store.STORE_ART / (name + ".svg"))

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
        app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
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
        search.set_text("vlc")
        wait(lambda: len(named("store-shortcut")) == 1 and "VLC 媒体播放器" in labels())
        named("store-shortcut")[0].emit("clicked")
        wait(lambda: "软件介绍" in labels())
        self.assertEqual([], events)
        install = next(item for item in widgets() if isinstance(item, Gtk.Button)
                       and item.get_label() == "安装" and item.get_mapped())
        install.emit("clicked")
        wait(lambda: len(events) == 1 and "重试" in labels())
        next(item for item in widgets() if isinstance(item, Gtk.Button)
             and item.get_tooltip_text() == "下载管理").emit("clicked")
        wait(lambda: "测试授权取消" in labels())
        next(item for item in widgets() if isinstance(item, Gtk.Button)
             and item.get_label() == "重试" and item.get_mapped()).emit("clicked")
        wait(lambda: "测试事务完成" in labels())
        self.assertEqual([("install", "debian-apt", "vlc")] * 2, events)
