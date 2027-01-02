"""The Store's real catalogue and navigation logic: AI/finance safety boundaries."""
import copy
import json
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("market_ai_finance_store", ROOT / "assets/ming-store.py")
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)

# Independent verified publisher landing pages, never direct mutable binaries.
TARGETS = {
    "deepseek-harness": ("DeepSeek Harness", "https://www.deepseek.com/zh/download/", "official-other", "hold", "download"),
    "kimi-code": ("Kimi Code", "https://www.kimi.com/code/docs/kimi-code-desktop/getting-started.html", "official-deb", "hold", "download"),
    "eastmoney": ("东方财富", "https://quote.eastmoney.com/center/", "website", "website", "web"),
    "tonghuashun": ("同花顺", "https://download.10jqka.com.cn/ths/linux/", "official-other", "hold", "download"),
    "tonghuashun-data": ("同花顺数据中心", "https://data.10jqka.com.cn/", "website", "website", "web"),
    "dazhihui": ("大智慧", "https://www.gw.com.cn/", "website", "website", "publisher"),
    "tongdaxin": ("通达信", "https://www.tdx.com.cn/", "website", "website", "publisher"),
}


class AiFinanceStoreTests(unittest.TestCase):
    def setUp(self):
        self.controller = ui.StoreController()
        self.vendor = self.controller.catalog.registry.get("vendor-official")
        cleared = self.controller.catalog.registry.get("debian-apt")
        cleared.appstream_paths = ()
        for patcher in (
            mock.patch.object(ui, "_store_packages", return_value={}),
            mock.patch.object(ui.subprocess, "run", side_effect=AssertionError("website-only catalogue must not call subprocess")),
            mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("website-only catalogue must not access network")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def lookup(self, query):
        rows = ui._store_inventory(self.controller, query, "vendor-official")
        self.assertEqual([], rows["statuses"])
        return rows["items"]

    def test_real_store_search_details_and_source_boundaries(self):
        for key, expected in TARGETS.items():
            with self.subTest(key=key):
                name, url, channel, availability, role = expected
                exact = [r for r in self.lookup(name) if r["app_id"] == key]
                self.assertEqual(1, len(exact))
                item = exact[0]
                self.assertEqual((name, url, channel, availability, role),
                                 tuple(item[field] for field in ("name", "vendor_homepage", "vendor_channel", "availability", "link_role")))
                self.assertEqual(url, ui.official_link(item))
                self.assertTrue(ui.website_label(item))
                self.assertEqual("website", item["installation_mode"])
                self.assertEqual({"type": "website"}, item["identity"])
                self.assertTrue(item["protected"])
                self.assertFalse(item["enabled"])
                self.assertEqual("", item["package_name"])
                self.assertEqual([], item["architectures"])
                self.assertIsNone(item["version"])
                self.assertNotIn("download_url", item)
                self.assertNotIn("sha256", item)
                entry = next(r for r in self.controller.featured_apps(name) if ["vendor-official", key] in r["sources"])
                expected_variants = ["tonghuashun", "tonghuashun-data"] if key in {"tonghuashun", "tonghuashun-data"} else [key]
                self.assertEqual(expected_variants, [v["app_id"] for v in self.controller.featured_variants(entry)])

    def test_cannot_install_update_remove_refresh_or_rewrite_reviewed_uri(self):
        for key, (_, url, _, _, _) in TARGETS.items():
            with self.subTest(key=key):
                item = self.vendor.get(key)
                with tempfile.TemporaryDirectory() as tmp:
                    for action in ("install", "update", "remove", "refresh"):
                        with self.assertRaisesRegex(ValueError, "不能执行软件包操作"):
                            self.controller.create_transaction(action, "vendor-official", key, runtime_root=tmp)
                    self.assertEqual([], list(Path(tmp).iterdir()))
                with self.assertRaises(self.controller.core.ProviderUnavailable):
                    self.vendor.resolve(key)
                self.assertEqual("", ui.official_link(dict(item, vendor_homepage=url + "?dummy=1")))
                self.assertEqual("", ui.official_link(dict(item, source_id="spark-public")))
                # Exact static manifest tampering is rejected as well.
                raw = copy.deepcopy(next(r for r in json.loads((ROOT / "assets/ming-store-catalog/vendor-official.json").read_text())["applications"] if r["app_id"] == key))
                for change in ({"vendor_homepage": "https://example.invalid/"}, {"enabled": True},
                               {"download_url": "https://example.invalid/file.deb"}, {"package_name": "spoofed"}):
                    with self.assertRaises(self.controller.core.InvalidCatalog):
                        self.vendor._validate_vendor_row(dict(raw, **change))

    def test_chinese_aliases_and_distinct_ai_products(self):
        for query, key in (
            ("DeepSeek Harness", "deepseek-harness"), ("DSH", "deepseek-harness"), ("深度求索 harness", "deepseek-harness"),
            ("Kimi Code Desktop", "kimi-code"), ("月之暗面 编程", "kimi-code"),
            ("东财", "eastmoney"), ("tonghuashun", "tonghuashun"),
            ("dazhihui", "dazhihui"), ("tdx", "tongdaxin"),
        ):
            with self.subTest(query=query):
                self.assertIn(key, [r["app_id"] for r in self.lookup(query)])
        for query, key in (("DeepSeek", "deepseek"), ("Kimi", "kimi"), ("豆包", "doubao"), ("千问", "qianwen")):
            self.assertEqual(key, self.lookup(query)[0]["app_id"])
            self.assertEqual("website", self.vendor.get(key)["availability"])
        self.assertEqual("hold", self.vendor.get("qwenwork")["availability"])

    def test_finance_category_is_visible_and_bounded(self):
        self.assertIn("财经行情", ui.MARKET.CATEGORIES)
        expected = {"eastmoney", "tonghuashun", "tonghuashun-data", "dazhihui", "tongdaxin"}
        entries = self.controller.featured_apps(category="财经行情")
        self.assertEqual(expected, {key for entry in entries for _, key in entry["sources"]})
        self.assertEqual(expected, {r["app_id"] for r in self.lookup("金融")})
        for key in expected:
            self.assertIn("财经行情", ui.MARKET.groups(self.vendor.get(key)))
            self.assertIn("商店", self.vendor.get(key)["disabled_reason"])  # no native/transaction claim


if __name__ == "__main__":
    unittest.main()
