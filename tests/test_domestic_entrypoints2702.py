"""Verify useful publisher routes without promoting packages or login paths."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("domestic_entrypoints_store", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)

ROUTES = {
    "qwenwork": ("千问办公", "https://qwenwork.cn/download", "hold", "前往官方下载页"),
    "qwenwork-web": ("千问办公网页版", "https://qwenwork.cn/signin", "website", "打开网页版"),
    "crossdesk": ("CrossDesk远程", "https://www.crossdesk.cn/download/", "hold", "前往官方下载页"),
    "tonghuashun-data": ("同花顺数据中心", "https://data.10jqka.com.cn/", "website", "打开网页版"),
}


class DomesticEntrypoints(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.vendor = self.controller.catalog.registry.get("vendor-official")
        for switch in (
            mock.patch.object(store, "_store_packages", return_value={}),
            mock.patch.object(store.subprocess, "run", side_effect=AssertionError("reading these routes must not launch a process")),
            mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("search must not access the network")),
        ):
            switch.start()
            self.addCleanup(switch.stop)

    def lookup(self, query):
        result = store._store_inventory(self.controller, query, "vendor-official")
        self.assertEqual([], result["statuses"])
        return [row["app_id"] for row in result["items"]]

    def test_chinese_search_reaches_distinct_vendor_and_web_options(self):
        for key, (query, url, availability, action) in ROUTES.items():
            with self.subTest(key=key):
                ids = self.lookup(query)
                self.assertEqual(ids.count(key), 1, (query, ids))
                if key.endswith(("-web", "-data")) or key == "crossdesk":
                    self.assertEqual(ids[0], key, (query, ids))
                row = self.vendor.get(key)
                self.assertEqual(store.official_link(row), url)
                self.assertEqual((row["availability"], store.website_label(row)), (availability, action))
        self.assertEqual(self.lookup("千问")[0], "qianwen")
        self.assertEqual(self.lookup("豆包")[0], "doubao")
        self.assertEqual(self.vendor.get("doubao")["availability"], "website")

    def test_recommendations_keep_variants_in_the_same_brand(self):
        for category, key, variants in (
            ("AI效率", "qwenwork", ["qwenwork", "qwenwork-web"]),
            ("财经行情", "tonghuashun", ["tonghuashun", "tonghuashun-data"]),
            ("远程控制", "crossdesk", ["crossdesk"]),
        ):
            with self.subTest(key=key):
                found = [
                    entry for entry in self.controller.featured_apps(category=category)
                    if ["vendor-official", key] in entry["sources"]
                ]
                self.assertEqual(len(found), 1)
                self.assertEqual(variants, [row["app_id"] for row in self.controller.featured_variants(found[0])])

    def test_verified_pages_are_not_package_sources(self):
        for key, (_, url, _, _) in ROUTES.items():
            with self.subTest(key=key), tempfile.TemporaryDirectory() as staging:
                row = self.vendor.get(key)
                self.assertEqual(row["identity"], {"type": "website"})
                self.assertEqual(row["installation_mode"], "website")
                self.assertFalse(row["enabled"])
                self.assertTrue(row["protected"])
                self.assertNotIn("download_url", row)
                self.assertFalse(self.vendor.installed_state(key)["installed"])
                self.assertEqual(store.official_link(dict(row, vendor_homepage=url + "?unreviewed=1")), "")
                for action in ("install", "update", "remove", "refresh"):
                    with self.assertRaisesRegex(ValueError, "不能执行软件包操作"):
                        self.controller.create_transaction(action, "vendor-official", key, runtime_root=staging)
                self.assertEqual(list(Path(staging).iterdir()), [])
                with self.assertRaises(self.controller.core.ProviderUnavailable):
                    self.vendor.resolve(key)


if __name__ == "__main__":
    unittest.main()
