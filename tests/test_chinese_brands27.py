"""Exercise the shipped store registry and offline search. No vendor accounts or packages."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("brand_store", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)
CATALOG = ROOT / "assets/ming-store-catalog"


class DailyBrands(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.core = self.controller.core
        self.vendor = self.core.VendorOfficialProvider(CATALOG)
        self.vendor.runner = mock.Mock(side_effect=AssertionError("no dpkg"))
        self.items = {a["app_id"]: a for a in self.vendor.refresh_catalog()}
        self.raw = {a["app_id"]: a for a in json.loads(
            (CATALOG / "vendor-official.json").read_text())["applications"]}

    def test_reviewed_links_and_honest_channel(self):
        self.assertTrue(set(store.MARKET.DAILY) <= self.items.keys())
        self.assertEqual(set(self.core.VENDOR_REVIEWED_PAGES), set(self.items))
        for key, row in self.items.items():
            with self.subTest(key=key):
                page = urlsplit(row["vendor_homepage"])
                self.assertEqual(page.scheme, "https")
                self.assertEqual(page.hostname, page.netloc)
                self.assertEqual(page.query, "v=5" if key == "todesk" else "")
                self.assertFalse(page.fragment)
                self.assertNotIn(".deb", page.path)
                self.assertIn(row["vendor_channel"], {"official-deb", "official-other", "website"})
                self.assertIn(row["link_role"], {"download", "publisher", "web"})
                if row["enabled"]:
                    self.assertEqual(row["vendor_channel"], "official-deb")
                    self.assertEqual(row["availability"], "local-deb" if
                                     row["installation_mode"] == "user-provided" else "direct")
                else:
                    self.assertIn(row["availability"], {"website", "hold"})
                if key in store.MARKET.DAILY:
                    self.assertRegex(store.MARKET.title(row), "[一-鿿]")
                    self.assertRegex(store.MARKET.summary(row), "[一-鿿]")
        self.assertEqual(self.items["wps"]["package_name"], "wps-office")
        self.assertEqual(store.MARKET.title(self.items["wps"]), "WPS Office（金山办公）")
        self.assertEqual(store.MARKET.title(self.items["workbuddy"]), "WorkBuddy（腾讯 AI 办公助手）")
        self.assertNotIn("codebuddy-previous", self.items)
        self.assertEqual(self.items["codebuddy"]["app_id"], "codebuddy")

    def test_browser_entries_cannot_resolve_or_match_an_installed_package(self):
        for key in self.core.VENDOR_PAGE_IDS:
            with self.subTest(key=key):
                item = self.items[key]
                self.assertFalse(item["enabled"])
                self.assertTrue(item["protected"])
                self.assertEqual(item["installation_mode"], "website")
                self.assertEqual(item["identity"], {"type": "website"})
                self.assertEqual(item["architectures"], [])
                self.assertFalse(self.core.SAFE_PACKAGE.fullmatch(item["package_name"]))
                self.assertNotIn("download_url", item)
                self.assertNotIn("desktop_ids", item)
                self.assertFalse(self.vendor.installed_state(key)["installed"])
                with self.assertRaises(self.core.ProviderUnavailable):
                    self.vendor.resolve(key)
        self.vendor.runner.assert_not_called()
        self.assertIn("远控后台服务和套接字", self.items["uuyc"]["installation_note"])
        self.assertIn("Ubuntu", self.items["uuyc"]["installation_note"])
        self.assertIn("沙盒", self.items["youdao-note"]["disabled_reason"])
        self.assertIn("普通", self.items["wecom"]["disabled_reason"])
        self.assertIn("ARM", self.items["tianyi-cloud"]["disabled_reason"])
        self.assertEqual(self.items["tianyi-cloud"]["vendor_channel"], "official-other")
        self.assertEqual(self.items["alipan"]["link_role"], "web")
        self.assertEqual(self.items["qqmusic"]["link_role"], "download")

    def test_web_page_cannot_supply_a_fake_package_or_change_destination(self):
        for delta in [
                {"enabled": True}, {"enabled": 0}, {"protected": False}, {"app_id": "unknown"},
                {"vendor_homepage": "https://work.weixin.qq.com/?url=other"},
                {"vendor_homepage": "https://work.weixin.qq.com.evil.invalid/"},
                {"vendor_homepage": "https://work.weixin.qq.com@evil.invalid/"},
                {"vendor_homepage": "http://work.weixin.qq.com/"},
                {"vendor_homepage": "https://www.workbuddy.cn/"},
                {"download_url": "https://work.weixin.qq.com/app.deb"},
                {"identity": {"type": "sha256", "sha256": "a"*64}},
                {"package_name": "com.qq.wecom.spark"}, {"desktop_ids": ["other.desktop"]},
                {"availability": "direct"}, {"vendor_channel": "verified-compat"},
                {"installation_mode": "user-provided"}, {"install_method": "vendor-deb"}]:
            with self.subTest(delta=delta), self.assertRaises(self.core.InvalidCatalog):
                self.vendor._validate_item(dict(self.raw["wecom"], **delta))

    def test_actual_vendor_search_uses_one_identity_per_brand(self):
        # The same local filtering entry point as the GTK search box.
        with mock.patch.object(store, "_store_packages", return_value={}), \
             mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("no network")):
            for query, expected in (
                    ("ＵＵ", {"uuyc"}), ("远程", {"uuyc", "todesk", "sunlogin", "crossdesk", "rustdesk"}),
                    ("腾讯 AI 办公助手", {"workbuddy"}), ("金山", {"wps"}), ("办公", {"wps", "workbuddy"}),
                    ("网盘", {"baidunetdisk", "alipan", "quark", "tianyi-cloud"}), ("企微", {"wecom"}),
                    ("tengxunwendang", {"tencent-docs"}), ("qqyy", {"qqmusic"}), ("wyy", {"netease-cloud-music"}),
                    ("sogoupinyin", {"sogou-pinyin"}), ("codebuddy", {"codebuddy"}),
                    ("WorkBuddy Code", {"codebuddy"}), ("bdwp", {"baidunetdisk"})):
                with self.subTest(query=query):
                    payload = store._store_inventory(self.controller, query, "vendor-official")
                    self.assertFalse(payload["statuses"])
                    ids = [r["app_id"] for r in payload["items"]]
                    self.assertEqual(len(set(ids)), len(ids))
                    self.assertTrue(expected.issubset(ids), ids)
                    if query == "WorkBuddy Code":
                        self.assertNotIn("workbuddy", ids)

    def test_featured_brands_link_real_variants_once(self):
        featured = self.controller.featured_apps()
        linked = [key for row in featured for provider, key in row["sources"]
                  if provider == "vendor-official"]
        self.assertEqual(len(linked), len(set(linked)))
        self.assertTrue(set(store.MARKET.DAILY).issubset(linked))
        self.assertTrue(set(linked).issubset(self.items))
        for key in ("wps", "wechat", "qq", "dingtalk"):
            row, = [r for r in featured if ["vendor-official", key] in r["sources"]]
            self.assertEqual(row["sources"], [["vendor-official", key], ["wine-official", key + "-wine"]])
        row, = self.controller.featured_apps("企业微信")
        variant, = self.controller.featured_variants(row)
        self.assertEqual(variant["app_id"], "wecom")
        self.assertFalse(variant["item"]["enabled"])
        self.assertEqual(variant["item"]["installation_mode"], "website")
        self.assertFalse(self.controller.featured_apps("Foxit Reader"))
