"""Contract tests for creator/learning catalog routes, without mutation."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("creator_market", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)


class CreatorCatalogTests(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.registry = self.controller.catalog.registry
        self.apt = self.registry.get("debian-apt")
        self.apt.appstream_paths = ()
        self.apt.runner = lambda *_args, **_kwargs: (1, "", "")
        self.vendor = self.registry.get("vendor-official")
        for test_patch in (patch.object(store, "_store_packages", return_value={}),
                           patch.object(type(self.apt), "_debian_main_cache", return_value=None),
                           patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline"))):
            test_patch.start()
            self.addCleanup(test_patch.stop)

    def test_native_curation_resolves_in_chinese_without_appstream_and_fails_closed_without_apt(self):
        for query, app, launcher in (
            ("非线性剪辑", "kdenlive", "org.kde.kdenlive.desktop"),
            ("DXF 制图", "librecad", "librecad.desktop"),
            ("Python 编程入门", "thonny", "org.thonny.Thonny.desktop"),
        ):
            with self.subTest(app=app):
                row, = [r for r in store._store_inventory(self.controller, query, "debian-apt")["items"]
                        if r["app_id"] == app]
                self.assertEqual(row["origin"], "debian-main")
                self.assertEqual(row["source_package"], app)
                self.assertEqual(row["desktop_ids"], [launcher])
                self.assertEqual(row["identity"], {"type": "apt-repository-signature", "required": True})
                self.assertFalse(row["enabled"])
                self.assertRegex(store.MARKET.title(row), "[一-鿿]")
                self.assertIn(app, [r[1] for group in self.controller.featured_apps(query)
                                    for r in group["sources"]])

    def test_kdenlive_is_visible_but_cannot_request_a_transaction(self):
        item = self.apt.get("kdenlive")
        self.assertFalse(item["enabled"])
        self.assertIn("受保护", item["disabled_reason"])
        # A transient repository verdict can replace disabled_reason in the
        # display inventory. The lasting editorial hold must still be shown.
        row, = [r for r in store._store_inventory(self.controller, "非线性剪辑", "debian-apt")["items"]
                if r["app_id"] == "kdenlive"]
        self.assertFalse(row["enabled"])
        self.assertIn("受保护", row["installation_note"])
        self.assertIn("libsystemd-shared", row["installation_note"])
        self.assertIn("即使", row["installation_note"])
        with self.assertRaises(self.controller.core.ProviderUnavailable):
            self.apt.resolve("kdenlive")

    def test_debian_lab_success_does_not_bypass_target_iso_hold(self):
        for key in ("librecad", "thonny", "kdenlive"):
            item = self.apt.get(key)
            self.assertFalse(item["enabled"])
            self.assertIn("暂不", item["disabled_reason"])
            if key != "kdenlive":
                self.assertIn("目标 Ming OS 镜像", item["installation_note"])
            # Resolve must reject before attempting a candidate/dependency plan,
            # regardless of available signed packages in AppStream or APT.
            with self.assertRaises(self.controller.core.ProviderUnavailable):
                self.apt.resolve(key)

    def test_jlc_eda_is_a_firmly_held_official_download_not_an_install(self):
        row, = [r for r in store._store_inventory(self.controller, "嘉立创EDA", "vendor-official")["items"]
                if r["app_id"] == "lceda-pro"]
        self.assertEqual(store.official_link(row), "https://prodocs.lceda.cn/cn/faq/client-version/")
        self.assertEqual(store.website_label(row), "前往官方下载页")
        self.assertIn("待验证", store.channel_caption(row))
        self.assertFalse(row["enabled"])
        self.assertEqual(row["availability"], "hold")
        self.assertEqual(row["identity"], {"type": "website"})
        self.assertEqual(row["package_name"], "")
        for action in ("install", "update", "remove"):
            with self.assertRaises(ValueError):
                self.controller.create_transaction(action, "vendor-official", "lceda-pro")

    def test_existing_brand_holds_and_web_routes_do_not_gain_install_actions(self):
        for app in ("qqmusic", "zwcad"):
            self.assertEqual(self.vendor.get(app)["availability"], "hold")
        for app in ("netease-cloud-music", "bilibili", "iqiyi", "youku", "tencent-video", "douyin", "meitu", "pixso"):
            row = self.vendor.get(app)
            self.assertEqual(row["availability"], "website")
            self.assertFalse(row["enabled"])
            self.assertEqual(store.website_label(row), "打开网页版")
        self.assertEqual(self.vendor.get("vscode")["installation_mode"], "user-provided")
        self.assertEqual(self.apt.get("steam-installer")["origin"], "debian-contrib")


if __name__ == "__main__":
    unittest.main()
