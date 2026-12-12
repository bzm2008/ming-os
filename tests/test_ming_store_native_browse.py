import importlib.util
import pathlib
import unittest

ASSETS = pathlib.Path(__file__).resolve().parents[1] / "assets"
SPEC = importlib.util.spec_from_file_location("mingcore", ASSETS / "ming-store-core.py")
core = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(core)


def row(source, pkg, name=None, category="chat", mode=None):
    return {"source_id": source, "app_id": ("spark-" if source == "spark-public" else "") + pkg,
            "name": name or pkg, "package_name": pkg, "enabled": True,
            "install_method": mode or ("spark-deb" if source == "spark-public" else "apt"),
            "categories": [category], "identity": {"sha256": "a" * 64},
            "resolved_architecture": "amd64", "resolved_version": "2.0", "architectures": ["amd64"]}


class Provider:
    def __init__(self, items, runner=None, state="ready"):
        self.items = items
        self.runner = runner
        self.catalog_state = state
        self.cache_trusted = state in {"ready", "partial"}

    def search(self, query):
        assert not query
        return self.items


class NativeBrowseTests(unittest.TestCase):
    def mock_runner(self, args, timeout):
        self.commands.append(args)
        if args == ["dpkg", "--print-architecture"]:
            return 0, "amd64\n", ""
        text = "".join(
            "%s:\n  Candidate: 1.2\n  Version table:\n     1.2 500\n        500 https://deb.debian.org/debian trixie/main amd64 Packages\n" % p
            for p in args[2:])
        return 0, text, ""

    def setUp(self):
        self.commands = []
        self.spark = Provider([row("spark-public", "qq", "QQ"), row("spark-public", "zapp", "通讯工具"),
                               row("spark-public", "wine", "虚拟软件", mode="spark-wine-deb")])
        self.deb = Provider([row("debian-apt", "qq", "QQ", "InstantMessaging"),
                             row("debian-apt", "drawing", "画图", "Graphics")], self.mock_runner)
        self.cat = core.StoreCatalog(core.ProviderRegistry({"spark-public": self.spark, "debian-apt": self.deb}))

    def test_paging_deduplicates_alternates_and_batches_page_only(self):
        result = self.cat.browse_native_apps(category="沟通协作", limit=1)
        self.assertEqual(3, result["total"])
        self.assertTrue(result["has_more"])
        self.assertEqual(1, len(result["items"]))
        self.assertEqual("spark-public", result["items"][0]["primary"]["source_id"])
        self.assertEqual(["spark-public", "debian-apt"], [r["source_id"] for r in result["items"][0]["routes"]])
        self.assertEqual([["dpkg", "--print-architecture"], ["apt-cache", "policy", "qq"]], self.commands)
        self.assertEqual({"沟通协作": 3, "设计制作": 1}, result["categories"])

    def test_disabled_cache_never_hides_debian(self):
        self.spark.cache_trusted = False
        page = self.cat.browse_native_apps("QQ")
        card = page["items"][0]
        self.assertEqual("debian-apt", card["primary"]["source_id"])
        self.assertEqual("cached-only", card["routes"][0]["availability"])
        self.assertEqual("stale", page["sources"]["spark-public"])

    def test_arch_and_wine_do_not_get_direct_buttons(self):
        self.spark.items[0]["resolved_architecture"] = "arm64"
        self.assertEqual("debian-apt", self.cat.browse_native_apps("QQ")["items"][0]["primary"]["source_id"])
        self.assertIsNone(self.cat.browse_native_apps("虚拟软件")["items"][0]["primary"])

    def test_reference_sample_keeps_debian_fallback_and_blocks_installed_only(self):
        policy = """qq:amd64:
  Candidate: 1.2
  Version table:
 *** 1.2 100
        100 /var/lib/dpkg/status
     1.1 500
        500 https://deb.debian.org/debian trixie/main amd64 Packages
drawing:
  Candidate: 3.4
  Version table:
     3.4 500
        500 https://deb.debian.org/debian trixie/main amd64 Packages
unrequested:
  Candidate: 8.0
  Version table:
     8.0 500
        500 https://deb.debian.org/debian trixie/main amd64 Packages
"""
        self.assertEqual({"drawing": "3.4"}, core.native_apt_candidates(policy, {"qq", "drawing"}))

    def test_same_display_title_is_not_a_package_identity(self):
        self.spark.items.append(row("spark-public", "another-qq", "QQ"))
        self.assertEqual({"qq", "another-qq"},
                         {x["package_name"] for x in self.cat.browse_native_apps("QQ")["items"]})

    def test_first_eight_recommendations_have_five_exact_new_routes(self):
        apps = {item["name"]: item["sources"] for item in core.load_discovery_catalog(ASSETS / "ming-store-catalog")[0]["items"]}
        expected = {"QQ": "spark-linuxqq", "钉钉": "spark-com.alibabainc.dingtalk",
                    "飞书": "spark-bytedance-feishu-stable", "腾讯会议": "spark-wemeet",
                    "WPS Office": "spark-wps-office"}
        for name, target in expected.items():
            self.assertEqual(["spark-public", target], apps[name][0])
        self.assertNotIn("百度网盘", apps)


    def test_dep11_real_archive_desktop_id_mapping(self):
        raw = """
Type: desktop-application
ID: org.example.Viewer
Package: example-viewer
Name:
  C: Example Viewer
Launchable:
  desktop-id:
  - org.example.Viewer.desktop
  - https://example.invalid/
"""
        rows = core.parse_dep11_yaml(raw)
        self.assertEqual(["org.example.Viewer.desktop"], rows[0]["desktop_ids"])

    def test_dep11_loader_rejects_python_object_constructors(self):
        self.assertEqual([], core.parse_dep11_yaml(
            "---\n!!python/object/apply:builtins.print ['must not execute']\n"))
