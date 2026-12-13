import importlib.util
import pathlib
import threading
import time
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
CORE_PATH = ROOT / "assets" / "ming-store-core.py"
UI_PATH = ROOT / "assets" / "ming-store.py"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StoreLoadingRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = load("ming_store_core_loading_regressions", CORE_PATH)
        cls.ui = load("ming_store_ui_loading_regressions", UI_PATH)

    def test_store_uses_software_rendering_for_x11_only(self):
        for start in ({"DISPLAY": ":0"}, {"XDG_SESSION_TYPE": "x11"},
                      {"GDK_BACKEND": "x11", "WAYLAND_DISPLAY": "wayland-0"}):
            with self.subTest(start=start):
                self.ui.configure_store_renderer(start)
                self.assertEqual("cairo", start["GSK_RENDERER"])
        for untouched in ({}, {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"},
                          {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
                          {"GDK_BACKEND": "wayland", "XDG_SESSION_TYPE": "x11"},
                          {"DISPLAY": ":0", "GSK_RENDERER": "ngl"}):
            with self.subTest(untouched=untouched):
                expected = dict(untouched)
                self.ui.configure_store_renderer(untouched)
                self.assertEqual(expected, untouched)

    def test_store_sets_renderer_before_loading_gtk(self):
        from unittest import mock

        def checked_status():
            self.assertEqual("cairo", self.ui.os.environ.get("GSK_RENDERER"))
            return {"ok": False}

        with mock.patch.dict(self.ui.os.environ, {"DISPLAY": ":0"}, clear=True), \
             mock.patch.object(self.ui, "gtk_dependency_status", side_effect=checked_status), \
             mock.patch.object(self.ui.sys, "stderr"):
            self.assertEqual(2, self.ui.run_gui())

    def test_missing_system_package_query_is_a_status_not_a_page_crash(self):
        class Provider:
            source_id = "debian-apt"

            def search(self, _query):
                return [{
                    "app_id": "demo",
                    "package_name": "demo",
                    "name": "Demo",
                    "source_id": self.source_id,
                    "enabled": True,
                }]

            def installed_state(self, _app_id):
                raise FileNotFoundError("dpkg-query is not installed")

        class Registry:
            def get(self, source_id):
                self.provider.source_id = source_id
                return self.provider

            provider = Provider()

        class Catalog:
            registry = Registry()

            def search(self, query, source_id=None):
                return self.registry.get(source_id or "debian-apt").search(query)

            def installed_state(self, source_id, app_id):
                return self.registry.get(source_id).installed_state(app_id)

        page = self.ui.StoreController(catalog=Catalog()).inventory_page(
            "", source_id="debian-apt", limit=20,
        )
        self.assertEqual(1, len(page["items"]))
        self.assertEqual("status_unavailable", page["items"][0]["_installed_state"]["state"])

    def test_default_runner_reports_missing_binary_without_raising(self):
        result = self.core._default_runner(("ming-command-that-does-not-exist",), timeout=1)
        self.assertEqual(127, result[0])
        self.assertTrue(result[2])

    def test_spark_refresh_has_a_hard_deadline_for_a_stalled_fetcher(self):
        gate = threading.Event()

        def stalled_fetcher(_url, _headers=None):
            gate.wait(10)
            return {"status": 200, "headers": {}, "body": "[]"}

        started = time.monotonic()
        provider = self.core.SparkPublicProvider(
            categories=("tools",), fetcher=stalled_fetcher,
            fetch_timeout=0.03, refresh_timeout=0.08,
        )
        with self.assertRaises(self.core.ProviderUnavailable):
            provider.refresh_catalog()
        self.assertLess(time.monotonic() - started, 0.5)
        gate.set()

    def test_spark_refresh_does_not_wait_for_a_stalled_category_worker(self):
        """A category timeout must return without joining the worker thread."""
        gate = threading.Event()

        def stalled_category(*_args, **_kwargs):
            gate.wait(2)
            return {"status": 200, "headers": {}, "body": "[]", "raw_body": b"[]"}

        provider = self.core.SparkPublicProvider(
            categories=("tools",), refresh_timeout=0.05,
        )
        provider._fetch_resource = stalled_category
        started = time.monotonic()
        with self.assertRaises(self.core.ProviderUnavailable):
            provider.refresh_catalog()
        elapsed = time.monotonic() - started
        gate.set()
        self.assertLess(
            elapsed, 0.25,
            "refresh timeout must not wait for ThreadPoolExecutor shutdown",
        )

    def test_home_empty_presentation_distinguishes_refreshing_unavailable_and_empty(self):
        self.assertEqual(
            ("正在读取软件目录", "正在使用已有缓存或等待来源刷新结果。"),
            self.ui.home_empty_presentation([], [], refreshing=True),
        )
        self.assertEqual(
            ("来源暂不可用", "网络不可用，且没有可用的目录缓存。"),
            self.ui.home_empty_presentation(
                [], [{"ok": False, "using_cache": False,
                      "message": "网络不可用，且没有可用的目录缓存。"}],
                refreshing=False,
            ),
        )
        self.assertEqual(
            ("没有找到软件", "请更换关键词或来源。"),
            self.ui.home_empty_presentation([], [{"ok": True}], refreshing=False),
        )

    def test_source_selector_is_scoped_to_the_active_store_section(self):
        providers = self.ui.source_options_for_section("official")
        self.assertEqual(("all", "ming-official", "spark-public", "debian-apt", "vendor-official"), providers)
        self.assertEqual(("official",), self.ui.STORE_SECTIONS)

    def test_source_selector_maps_display_index_without_crossing_sections(self):
        self.assertEqual("all", self.ui.source_id_for_selection("official", 0))
        self.assertEqual("spark-public", self.ui.source_id_for_selection("official", 2))
        self.assertEqual("debian-apt", self.ui.source_id_for_selection("official", 3))
        self.assertEqual("all", self.ui.source_id_for_selection("official", 99))

    def test_store_registers_spark_without_altering_default_system_catalog(self):
        controller = self.ui.StoreController()
        self.assertIn("spark-public", controller.catalog.registry.providers)
        self.assertNotIn("spark-public", self.core.default_catalog().registry.providers)

    def test_store_preference_keeps_debian_selectable_and_uses_it_if_spark_is_untrusted(self):
        deb = {"app_id": "demo", "package_name": "demo", "name": "Demo",
               "source_id": "debian-apt", "enabled": True}

        class Catalog:
            def __init__(self, verified):
                self.spark = dict(deb, source_id="spark-public", enabled=verified)
            def search(self, query, source_id=None):
                return {"spark-public": [self.spark], "debian-apt": [deb]}.get(source_id, [])

        for verified in (True, False):
            controller = self.ui.StoreController(catalog=Catalog(verified))
            items = controller.search_section("demo", section="official")
            self.assertEqual(1, len(items))
            self.assertEqual("spark-public" if verified else "debian-apt", items[0]["source_id"])
            self.assertEqual([deb], controller.search_section("demo", "official", "debian-apt"))

    def test_store_exposes_official_links_for_spark_and_domestic_apps(self):
        catalog = ROOT / "assets" / "ming-store-catalog" / "vendor-official.json"
        import json
        items = json.loads(catalog.read_text(encoding="utf-8"))["applications"]
        ids = {item["app_id"] for item in items}
        self.assertTrue({"spark-store", "wechat", "wps", "qq", "dingtalk"} <= ids)
        spark = next(item for item in items if item["app_id"] == "spark-store")
        self.assertEqual("user-provided", spark["installation_mode"])
        self.assertTrue(spark["vendor_homepage"].startswith("https://"))
        self.assertFalse(spark.get("download_url"))

    def test_store_pages_have_a_bounded_loading_state_and_truthful_timeout(self):
        source = UI_PATH.read_text(encoding="utf-8")
        self.assertIn("STORE_PAGE_TIMEOUT_SECONDS", source)
        self.assertIn("GLib.timeout_add_seconds", source)
        self.assertIn("页面加载超时", source)
        self.assertEqual(
            ("页面加载超时", "软件来源响应时间过长，请检查网络后重试。"),
            self.ui.page_load_presentation(timed_out=True),
        )

    def test_refresh_completion_renders_before_marking_generation_finished(self):
        source = UI_PATH.read_text(encoding="utf-8")
        callback = source.split("        def apply_refresh():", 1)[1].split(
            "\n            GLib.idle_add(apply_refresh)", 1
        )[0]
        self.assertIn("render_home_page(refreshed", callback)
        self.assertLess(
            callback.index("render_home_page(refreshed"),
            callback.index('finished["value"] = True'),
            "refresh results are suppressed by the finished guard",
        )


if __name__ == "__main__":
    unittest.main()
