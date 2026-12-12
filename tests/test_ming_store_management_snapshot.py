import importlib.util
from pathlib import Path
import unittest


def core_module():
    path = Path(__file__).resolve().parents[1] / "assets/ming-store-core.py"
    spec = importlib.util.spec_from_file_location("store_snapshot_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StoreManagementTests(unittest.TestCase):
    def test_native_items_share_one_read_and_respect_multiarch(self):
        core = core_module()
        calls = []

        def runner(command, timeout):
            calls.append(command)
            return 0, (
                "demo\tii \t2.3\tamd64\n"
                "demo\tii \t2.1\ti386\n"
                "wechat\tii \t4.1.13.24\tamd64\n"
                "libreoffice\trc \t\t\n"), ""

        catalog = core.default_catalog(runner=runner, include_spark=True)
        items = [
            {"source_id": "debian-apt", "app_id": "demo", "package_name": "demo",
             "architectures": ["amd64"]},
            {"source_id": "spark-public", "app_id": "spark-demo", "package_name": "demo",
             "architectures": ["amd64"]},
            {"source_id": "vendor-official", "app_id": "wechat", "package_name": "wechat",
             "architectures": ["amd64"]},
        ] + [
            {"source_id": "debian-apt", "app_id": "demo-%d" % i,
             "package_name": "uninstalled-%d" % i, "architectures": ["amd64"]}
            for i in range(100)
        ]
        states = catalog.installed_states(items)
        self.assertEqual(1, len(calls))
        self.assertEqual(["dpkg-query", "-W"], calls[0][:2])
        self.assertEqual(103, len(states))
        self.assertEqual("2.3", states[("debian-apt", "demo")]["version"])
        self.assertEqual(states[("debian-apt", "demo")], states[("spark-public", "spark-demo")])
        self.assertTrue(states[("vendor-official", "wechat")]["installed"])
        self.assertFalse(states[("debian-apt", "demo-99")]["installed"])

    def test_unreadable_native_snapshot_marks_status_unknown(self):
        core = core_module()
        catalog = core.default_catalog(runner=lambda *_args, **_kw: (2, "", "read failed"))
        states = catalog.installed_states([{"source_id": "debian-apt", "app_id": "demo",
                                           "package_name": "demo", "architectures": ["amd64"]}])
        self.assertEqual("status_unavailable", states[("debian-apt", "demo")]["state"])

    def test_discovery_has_real_catalog_references_with_concrete_compatibility(self):
        core = core_module()
        sections = core.load_discovery_catalog()
        first = sections[0]["items"]
        self.assertEqual("常用应用", sections[0]["title"])
        self.assertEqual(["微信", "QQ", "钉钉"], [item["name"] for item in first[:3]])
        self.assertIn(["spark-public", "spark-wechat"], first[0]["sources"])
        self.assertIn("SSE4.1", first[0]["compatibility_note"])
        self.assertTrue(all(not row["official_download_page"] for group in sections for row in group["items"]))
        self.assertEqual([["spark-public", "spark-bytedance-feishu-stable"]],
                         next(row["sources"] for row in first if row["name"] == "飞书"))

    def test_recommendation_search_matches_chinese_and_aliases_without_duplicates(self):
        path = Path(__file__).resolve().parents[1] / "assets/ming-store.py"
        spec = importlib.util.spec_from_file_location("store_discovery_search_test", path)
        ui = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ui)
        groups = core_module().load_discovery_catalog()
        for query, names in ((" 飞书 ", ["飞书"]), ("VOOV", ["腾讯会议"]),
                             ("QQ 音乐", []), ("netease-cloud-music-gtk", ["网易云音乐（开源 GTK 客户端）"]), ("unmatched", []), (" ", [])):
            self.assertEqual(names, [entry["name"] for entry in ui.search_discovery(groups, query)])
