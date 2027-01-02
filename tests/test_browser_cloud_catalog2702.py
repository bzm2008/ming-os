"""Verify official cloud pages through the Store's source and search boundaries."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "assets/ming-store-catalog"
SPEC = importlib.util.spec_from_file_location("cloud_store2702", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)


class OfficialCloudRoutes(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.core = self.controller.core
        self.provider = self.core.VendorOfficialProvider(CATALOG)
        self.raw = {row["app_id"]: row for row in json.loads(
            (CATALOG / "vendor-official.json").read_bytes())["applications"]}

    def test_desktop_browser_route_is_searchable_without_pretending_to_be_a_deb(self):
        routes = {
            "china-mobile-cloud": ("中国移动云盘", "移动彩云", "zhongguoyidongyunpan",
                                   "https://yun.139.com/w/"),
            "123-cloud": ("123云盘", "１２３网盘", "123yunpan", "https://yun.123pan.cn/"),
        }
        with mock.patch.object(store, "_store_packages", return_value={}), \
             mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline search")):
            for app_id, (name, alias, pinyin, url) in routes.items():
                with self.subTest(app=app_id):
                    for query in (name, alias, pinyin, "网盘"):
                        result = store._store_inventory(self.controller, query, "vendor-official")
                        self.assertFalse(result["statuses"])
                        ids = [item["app_id"] for item in result["items"]]
                        self.assertEqual(ids.count(app_id), 1, (query, ids))
                        if query != "网盘":
                            self.assertEqual(ids[:1], [app_id], (query, ids))
                    item = self.provider.get(app_id)
                    self.assertEqual(store.MARKET.title(item), name)
                    self.assertIn(store.MARKET.CLOUD, store.MARKET.groups(item))
                    self.assertEqual(store.official_link(item), url)
                    self.assertEqual(store.website_label(item), "打开网页版")
                    self.assertEqual(store.channel_caption(item), "官方网页版")
                    self.assertFalse(self.provider.installed_state(app_id)["installed"])
                    with self.assertRaises(self.core.ProviderUnavailable):
                        self.provider.resolve(app_id)
                    self.assertNotIn(app_id, self.core.BRAND_DEB_PINS)
                    for edits in (
                        {"vendor_homepage": url + "?file=other"},
                        {"vendor_homepage": "https://www.123pan.com/"},
                        {"download_url": url + "unreviewed.deb"},
                        {"enabled": True, "protected": False, "package_name": "not-a-webapp"},
                        {"installation_mode": "user-provided", "install_method": "vendor-deb"},
                    ):
                        with self.subTest(edits=edits), self.assertRaises(self.core.InvalidCatalog):
                            self.provider._validate_item(dict(self.raw[app_id], **edits))
                    featured = [row for row in self.controller.featured_apps()
                                if ["vendor-official", app_id] in row["sources"]]
                    self.assertEqual(len(featured), 1)

    def test_cloud_and_remote_safety_holds_are_not_relaxed_to_advertise_availability(self):
        for app_id in ("115life", "360-secure-browser", "uuyc", "todesk", "sunlogin", "crossdesk"):
            with self.subTest(app=app_id):
                item = self.provider.get(app_id)
                self.assertFalse(item["enabled"])
                self.assertNotIn("download_url", item)
                with self.assertRaises(self.core.ProviderUnavailable):
                    self.provider.resolve(app_id)
        self.assertIn("应用入口", self.provider.get("115life")["installation_note"])
        self.assertIn("文件关联", self.provider.get("115life")["installation_note"])
        baidu = self.provider.resolve("baidunetdisk")
        self.assertTrue(baidu["requires_user_artifact"])
        self.assertNotIn("download_url", baidu)


if __name__ == "__main__":
    unittest.main()
