"""Official high-value references remain noninstallable until lifecycle approval."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ecosystem_store21", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)

APPS = {
    "esearch": ("https://github.com/xushengfeng/eSearch/releases", store.MARKET.TOOLS, ("eSearch", "截屏", "屏幕识字")),
    "cherrystudio": ("https://github.com/CherryHQ/cherry-studio/releases", store.MARKET.AI, ("Cherry Studio", "樱桃工作室", "智能对话")),
    "onlyoffice": ("https://www.onlyoffice.com/download-desktop", store.MARKET.OFFICE, ("ONLYOFFICE", "文档套件", "办公文档")),
    "siyuan": ("https://b3log.org/siyuan/download.html", store.MARKET.OFFICE, ("思源笔记", "siyuan", "双链笔记")),
    "typora": ("https://typora.io/", store.MARKET.OFFICE, ("Typora", "Markdown 编辑器")),
}

class EcosystemReferences(unittest.TestCase):
    def test_official_hold_routes_are_discoverable_but_never_installable(self):
        controller = store.StoreController()
        vendor = controller.catalog.registry.get("vendor-official")
        raw = {row["app_id"]: row for row in json.loads((ROOT / "assets/ming-store-catalog/vendor-official.json").read_text())["applications"]}
        with mock.patch.object(store, "_store_packages", return_value={}), mock.patch(
            "urllib.request.OpenerDirector.open", side_effect=AssertionError("search must be offline")
        ):
            for key, (url, category, queries) in APPS.items():
                with self.subTest(key=key):
                    item = vendor.get(key)
                    self.assertEqual(store.official_link(item), url)
                    self.assertEqual("前往官方下载页", store.website_label(item))
                    self.assertEqual("厂商 Linux 安装包 · 待验证", store.channel_caption(item))
                    self.assertEqual(item["availability"], "hold")
                    self.assertFalse(item["enabled"])
                    self.assertTrue(item["protected"])
                    self.assertEqual(item["identity"], {"type": "website"})
                    self.assertEqual(item["architectures"], [])
                    self.assertEqual(item["package_name"], "")
                    self.assertNotIn("download_url", item)
                    self.assertFalse(vendor.installed_state(key)["installed"])
                    with self.assertRaises(controller.core.ProviderUnavailable):
                        vendor.resolve(key)
                    for changes in (
                        {"vendor_homepage": "https://other.invalid/"},
                        {"download_url": "https://example.invalid/package.deb"},
                        {"enabled": True}, {"package_name": key}, {"availability": "direct"},
                        {"installation_mode": "catalog"}, {"protected": False},
                    ):
                        with self.assertRaises(controller.core.InvalidCatalog):
                            vendor._validate_item(dict(raw[key], **changes))
                    for query in queries:
                        hits = [r for r in store._store_inventory(controller, query, "vendor-official")["items"]
                                if r["app_id"] == key]
                        self.assertEqual(len(hits), 1, query)
                        self.assertIn(category, store.MARKET.groups(hits[0]))
                        self.assertRegex(store.MARKET.title(hits[0]), "[一-鿿]")
                    featured = [r for r in controller.featured_apps(category=category)
                                if ["vendor-official", key] in r["sources"]]
                    self.assertEqual(len(featured), 1)
                    self.assertEqual(featured[0]["sources"], [["vendor-official", key]])
        self.assertIn("沙盒", vendor.get("siyuan")["installation_note"])
        self.assertIn("授权", vendor.get("typora")["installation_note"])
        self.assertIn("配置", vendor.get("onlyoffice")["installation_note"])
        for key in ("esearch", "cherrystudio"):
            self.assertIn("沙盒", vendor.get(key)["installation_note"])
            self.assertIn("未", vendor.get(key)["installation_note"])


if __name__ == "__main__":
    unittest.main()
