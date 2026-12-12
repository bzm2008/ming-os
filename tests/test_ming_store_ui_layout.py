import pathlib
import unittest
import importlib.util


ROOT = pathlib.Path(__file__).resolve().parents[1]
STORE_UI = ROOT / "assets" / "ming-store.py"


def load_store_ui():
    spec = importlib.util.spec_from_file_location("ming_store_ui_layout", STORE_UI)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MingStoreUiLayoutTests(unittest.TestCase):
    def test_common_catalog_items_resolve_to_real_theme_icons(self):
        ui = load_store_ui()
        self.assertEqual("vlc", ui.app_icon_name({"app_id": "vlc"}))
        self.assertEqual(
            "libreoffice-startcenter",
            ui.app_icon_name({"app_id": "libreoffice"}),
        )
        self.assertEqual(
            "application-x-executable",
            ui.app_icon_name({"app_id": "unknown-app"}),
        )

    def test_store_uses_card_grid_with_icon_name_and_summary(self):
        source = STORE_UI.read_text(encoding="utf-8")
        self.assertRegex(source, r"Gtk\.(?:FlowBox|Grid)")
        self.assertIn("icon_url", source)
        self.assertIn("summary", source)
        self.assertIn("description", source)
        self.assertIn("ming-store-card", source)

    def test_store_cards_keep_stable_dimensions_and_readable_background(self):
        source = STORE_UI.read_text(encoding="utf-8")
        self.assertIn("min-width", source)
        self.assertIn("min-height", source)
        self.assertIn("background: #ffffff", source)
        self.assertIn("set_size_request", source)

    def test_user_provided_vendor_and_wine_entries_are_not_greyed_out(self):
        source = STORE_UI.read_text(encoding="utf-8")
        self.assertIn('item.get("installation_mode") == "user-provided"', source)
        self.assertIn('"使用本地 DEB"', source)
        self.assertIn('"选择 Wine 安装包"', source)
        self.assertIn('"local_artifact_required"', source)
        self.assertIn("def choose_user_artifact", source)
        self.assertIn('controller.process_spawner(command, shell=False)', source)
        self.assertIn('load_local_deb_async(path)', source)

    def test_store_manual_install_guidance_is_chinese_and_explicit(self):
        source = STORE_UI.read_text(encoding="utf-8")
        self.assertIn("Live 模式只能浏览", source)
        self.assertIn("请先从官方渠道取得安装文件", source)

    def test_stale_index_warning_is_exposed_to_the_store_status(self):
        ui = load_store_ui()

        class Provider:
            catalog_state = "stale"
            cache_warning = "缓存目录（签名索引距发布时间约 2.0 天）"

            def refresh_catalog(self):
                return [{"app_id": "spark-demo"}]

        class Registry:
            def get(self, _source_id):
                return Provider()

        controller = ui.StoreController(catalog=type("Catalog", (), {"registry": Registry()})())
        status = controller.refresh_section("official")[0]
        self.assertIn("2.0", status["message"])

    def test_home_timeout_keeps_late_catalog_results(self):
        source = STORE_UI.read_text(encoding="utf-8")
        # The home page must not invalidate its own in-flight load when the
        # spinner deadline fires: a slow network still renders the full list.
        self.assertIn("来源响应较慢", source)
        home_logic = source.split("def show_home():", 1)[1].split("def show_categories():", 1)[0]
        self.assertNotIn("timed_out=True", home_logic)

    def test_store_loads_spark_without_duplicate_startup_warming(self):
        source = STORE_UI.read_text(encoding="utf-8")
        self.assertNotIn("def _warm_catalog", source)
        self.assertIn("_spark_refresh_lock", source)

    def test_home_refresh_reports_each_provider_separately(self):
        source = STORE_UI.read_text(encoding="utf-8")
        # A single failing source (for example Spark without network) must
        # not hide the status of the remaining providers on the home page.
        self.assertIn("for provider_id in controller.providers_for_section(section)", source)

    def test_home_refresh_passes_provider_ids_to_provider_refresh(self):
        source = STORE_UI.read_text(encoding="utf-8")
        self.assertIn("def refresh_provider(self, source_id, force=False)", source)
        self.assertIn("controller.refresh_provider(provider_id)", source)

    def test_refresh_section_calls_each_provider_once(self):
        ui = load_store_ui()
        calls = []

        class Provider:
            catalog_state = "ready"

            def refresh_catalog(self):
                calls.append("official-provider")
                return [{"app_id": "demo"}]

        class Registry:
            def get(self, source_id):
                self.source_id = source_id
                return Provider()

        controller = ui.StoreController(
            catalog=type("Catalog", (), {"registry": Registry()})())
        statuses = controller.refresh_section("official")
        self.assertEqual(["official-provider"] * 4, calls)
        self.assertEqual(["ming-official", "spark-public", "debian-apt", "vendor-official"], [item["source_id"] for item in statuses])
        self.assertTrue(all(item["ok"] for item in statuses))

    def test_local_artifact_picker_keeps_gtk_clicked_argument(self):
        source = STORE_UI.read_text(encoding="utf-8")
        self.assertIn("def choose_user_artifact(_clicked, row, button, item):", source)


if __name__ == "__main__":
    unittest.main()
