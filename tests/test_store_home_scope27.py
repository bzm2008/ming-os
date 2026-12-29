"""Home projection and full availability checks on the same real, offline catalog."""
import importlib.util
import os
from pathlib import Path
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("store_home27", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)


class HomeScope(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.apt = self.controller.catalog.registry.get("debian-apt")
        self.apt.appstream_paths = ()
        self.apt.runner = mock.Mock(side_effect=self.policy)
        self.managed = [row for row in self.apt.search("") if row.get("origin") == "debian-main"]
        self.assertGreaterEqual(len(self.managed), 188)
        # Even with a matching apt-cache policy, missing trusted metadata must
        # keep a managed item unavailable. No host package system is queried.
        for patcher in (mock.patch.object(store, "_store_packages", return_value={
                "ming-calculator": {"installed": True, "version": "1.0"}}),
                        mock.patch.object(type(self.apt), "_debian_main_cache", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def policy(argv, **_kwargs):
        if argv[:2] != ["apt-cache", "policy"]:
            raise AssertionError("unexpected subprocess")
        result = "".join(
            f"{name}:\n  Candidate: 1\n  Version table:\n     1 500\n"
            "        500 https://deb.debian.org/debian trixie/main amd64 Packages\n"
            for name in argv[2:])
        return 0, result, ""

    def test_home_matches_every_original_heading_without_a_managed_cache(self):
        preview = store._store_inventory(self.controller, curated=True, home_preview=True)
        self.apt._debian_main_cache.assert_not_called()
        requested = set(self.apt.runner.call_args.args[0][2:])
        self.assertTrue(requested)
        self.assertFalse(requested.intersection(item["package_name"] for item in self.managed))
        complete = store._store_inventory(self.controller, curated=True)
        self.apt._debian_main_cache.assert_called_once()
        original = {item["app_id"]: item for item in complete["items"]}
        limited = {item["app_id"]: item for item in preview["items"]}
        self.assertEqual(preview["statuses"], complete["statuses"])
        self.assertTrue(preview["has_office"])
        for _title, keys in store.DISCOVERY:
            self.assertEqual([original[k] for k in keys if k in original],
                             [limited[k] for k in keys if k in limited])
        for item in self.managed:
            self.assertNotIn(item["app_id"], limited)
            checked = original[item["app_id"]]
            self.assertFalse(checked["enabled"])
            self.assertIn("签名", checked["disabled_reason"])
        self.assertIn("cherrytree", {k for k, row in original.items() if store._office_item(row)})

    def test_future_promoted_package_still_requires_trust(self):
        featured = store.DISCOVERY + (("试验", ("cherrytree",)),)
        with mock.patch.object(store, "DISCOVERY", featured):
            preview = store._store_inventory(self.controller, curated=True, home_preview=True)
        item, = [item for item in preview["items"] if item["app_id"] == "cherrytree"]
        self.assertFalse(item["enabled"])
        self.apt._debian_main_cache.assert_called_once()

    def test_filter_or_search_never_uses_a_home_projection(self):
        for overrides in (dict(curated=False), dict(query="vlc"), dict(source_id="debian-apt")):
            with self.assertRaises(ValueError):
                store._store_inventory(self.controller, home_preview=True, **dict({"curated": True}, **overrides))
        rows = store._store_inventory(self.controller, "cherrytree", "debian-apt")["items"]
        self.assertTrue(any(row["app_id"] == "cherrytree" and not row["enabled"] for row in rows))
        self.apt._debian_main_cache.assert_called_once()

    @unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"),
                         "isolated GTK 4 display required")
    def test_native_office_topic_navigation(self):
        if not store.gtk_dependency_status()["ok"]:
            self.skipTest("libadwaita required")
        from gi.repository import Adw, Gio, GLib, Gtk
        Adw.init()
        if not hasattr(Adw, "Dialog"):
            self.skipTest("libadwaita 1.5+ required")
        app = Adw.Application(application_id="os.ming.Tests.HomeScope", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register(None))
        window = store._build_window(app, self.controller)
        self.addCleanup(window.destroy)
        window.present()

        def children(w):
            yield w
            child = w.get_first_child()
            while child:
                yield from children(child)
                child = child.get_next_sibling()

        def wait(match):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                GLib.MainContext.default().iteration(False)
                for widget in children(window):
                    if widget.get_mapped() and match(widget):
                        return widget
                time.sleep(.005)
            self.fail("missing store control")

        wait(lambda w: w.has_css_class("store-hero-link")).emit("clicked")
        name = self.apt.get("cherrytree")["name"]
        wait(lambda w: isinstance(w, Gtk.Label) and w.get_text() == name)
        self.apt._debian_main_cache.assert_called_once()
        wait(lambda w: isinstance(w, Gtk.Button) and w.get_tooltip_text() == "后退").emit("clicked")
        wait(lambda w: w.has_css_class("store-hero-link"))
        self.apt._debian_main_cache.assert_called_once()
        wait(lambda w: isinstance(w, Gtk.Button) and w.get_tooltip_text() == "前进").emit("clicked")
        wait(lambda w: isinstance(w, Gtk.Label) and w.get_text() == name)
        self.assertEqual(self.apt._debian_main_cache.call_count, 2)


    @unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"),
                         "isolated GTK 4 display required")
    def test_search_opens_real_flatpak_review_without_adding_a_remote(self):
        if not store.gtk_dependency_status()["ok"]:
            self.skipTest("libadwaita required")
        from gi.repository import Adw, Gio, GLib, Gtk
        Adw.init()
        app = Adw.Application(application_id="os.ming.Tests.PersonalApps",flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register(None))
        def walk(widget):
            yield widget
            child=widget.get_first_child()
            while child:
                yield from walk(child)
                child=child.get_next_sibling()

        def wait(match):
            deadline=time.monotonic()+15
            while time.monotonic()<deadline:
                GLib.MainContext.default().iteration(False)
                found=next((w for w in walk(window) if w.get_mapped() and match(w)),None)
                if found:
                    return found
                time.sleep(.005)
            self.fail("missing publisher review control")

        with mock.patch.object(self.controller,"live_mode", return_value=False), \
                mock.patch.object(self.controller,"create_transaction",side_effect=AssertionError("no root transaction")), \
                mock.patch("urllib.request.OpenerDirector.open",side_effect=AssertionError("no remote request")):
            window=store._build_window(app,self.controller,initial_query="Quick PDF Join")
            self.addCleanup(window.destroy)
            window.present()
            result=wait(lambda w:isinstance(w,Gtk.Button) and "Quick PDF Join · Flatpak" in (w.get_tooltip_text() or ""))
            result.emit("clicked")
            wait(lambda w:isinstance(w,Gtk.Button) and w.get_label()=="检查软件源与安装计划")
            self.assertTrue(any(isinstance(w,Gtk.Label) and "Flathub" in w.get_text() for w in walk(window)))
            wait(lambda w:isinstance(w,Gtk.Button) and w.get_tooltip_text()=="后退").emit("clicked")
            wait(lambda w:isinstance(w,Gtk.Button) and "Quick PDF Join · Flatpak" in (w.get_tooltip_text() or ""))
