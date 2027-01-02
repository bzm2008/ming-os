"""Prove actual Store search, authorized badges, and immutable non-install routes."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("office_store2702", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


class OfficeCatalog(unittest.TestCase):
    WEB = {
        "shimo-docs": ("https://shimo.im/welcome", ("石墨文档", "Shimo", "shimo")),
        "dingtalk-docs": ("https://docs.dingtalk.com/", ("钉钉文档", "dingdingwendang", "钉钉表格")),
        "kingsoft-docs": ("https://www.kdocs.cn/welcome", ("金山文档", "WPS云文档", "kdocs")),
        "yuque": ("https://www.yuque.com/", ("语雀", "yuque", "蚂蚁知识库")),
        "feishu-docs": ("https://docs.feishu.cn/", ("飞书文档", "飞书云文档", "feishuwendang")),
        "youdao-note": ("https://note.youdao.com/web/", ("有道云笔记", "ynote", "有道笔记")),
    }

    def setUp(self):
        self.controller = store.StoreController()
        self.provider = self.controller.catalog.registry.get("vendor-official")
        for patcher in (patch.object(store, "_store_packages", return_value={}),
                        patch.object(store.subprocess, "run", side_effect=AssertionError("offline search called a process")),
                        patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline search attempted network"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def search(self, text):
        return store._store_inventory(self.controller, text, "vendor-official")["items"]

    def test_office_search_uses_real_vendor_rows_not_empty_featured_stubs(self):
        for app_id, (_url, queries) in self.WEB.items():
            for term in queries:
                with self.subTest(app=app_id, query=term):
                    rows = [row for row in self.search(term) if row["app_id"] == app_id]
                    self.assertEqual(len(rows), 1)
                    self.assertIn(store.MARKET.OFFICE, store.MARKET.groups(rows[0]))
                    self.assertEqual(rows[0]["_installed_state"], {"installed": False, "state": "web_only"})
            featured = self.controller.featured_apps(category=store.MARKET.OFFICE)
            self.assertEqual(len([row for row in featured if ["vendor-official", app_id] in row["sources"]]), 1)
        self.assertEqual(self.search("金山文档")[0]["app_id"], "kingsoft-docs")
        self.assertEqual(self.search("钉钉")[0]["app_id"], "dingtalk")
        self.assertEqual(self.search("飞书")[0]["app_id"], "feishu")

    def test_web_routes_cannot_be_mistaken_for_packages_or_mutated(self):
        for app_id, (url, _queries) in self.WEB.items():
            with self.subTest(app=app_id):
                item = self.provider.get(app_id)
                self.assertEqual(store.official_link(item), url)
                self.assertEqual(store.channel_caption(item), "官方网页版")
                self.assertEqual(store.website_label(item), "打开网页版")
                self.assertEqual(item["package_name"], "")
                self.assertFalse(item["enabled"])
                self.assertTrue(item["protected"])
                self.assertFalse(item.get("download_url"))
                with self.assertRaises(self.controller.core.ProviderUnavailable):
                    self.provider.resolve(app_id)
                self.assertEqual(store.official_link(dict(item, vendor_homepage=url + "#other")), "")
                for change in ({"enabled": True}, {"package_name": "arbitrary-deb"}, {"download_url": url}):
                    raw = dict(item)
                    raw.pop("source_id")
                    raw.pop("installation_note")
                    with self.assertRaises(self.controller.core.InvalidCatalog):
                        self.provider._validate_item(dict(raw, **change))

    def test_new_shimo_desktop_is_distinct_and_not_certified(self):
        shimo = self.provider.get("shimo-office")
        self.assertEqual(store.official_link(shimo), "https://shimooffice.com/download/")
        self.assertEqual(store.website_label(shimo), "前往官方下载页")
        self.assertEqual(shimo["availability"], "hold")
        self.assertEqual(shimo["identity"], {"type": "website"})
        with self.assertRaises(self.controller.core.ProviderUnavailable):
            self.provider.resolve("shimo-office")
        self.assertEqual(self.search("石墨Office")[0]["app_id"], "shimo-office")
        self.assertEqual(self.search("石墨文档")[0]["app_id"], "shimo-docs")

    def test_current_safety_gates_are_not_promoted(self):
        for app_id in ("siyuan", "xmind", "qwenwork"):
            item = self.provider.get(app_id)
            self.assertEqual(item["availability"], "hold")
            self.assertFalse(item["enabled"])
            with self.assertRaises(self.controller.core.ProviderUnavailable):
                self.provider.resolve(app_id)
        for app_id in ("wps", "dingtalk"):
            plan = self.provider.resolve(app_id)
            self.assertTrue(plan["requires_user_artifact"])
            self.assertFalse(plan.get("download_url"))
        # Frozen 27.0.1 already promotes only these exact package hashes
        # at runtime, even though the raw fallback JSON looks noninstallable.
        for app_id, version, expected in (
            ("workbuddy", "5.11.8", "916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22"),
            ("feishu", "8.4.23-0", "5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46"),
        ):
            plan = self.provider.resolve(app_id)
            self.assertEqual((plan["version"], plan["sha256"]), (version, expected))


if __name__ == "__main__":
    unittest.main()
