"""Offline catalog presentation through the same controller as the GTK search box."""
import copy
import importlib.util
from pathlib import Path
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("market_store", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)
market = store.MARKET


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.registry = self.controller.catalog.registry
        self.apt = self.registry.get("debian-apt")
        self.apt.appstream_paths = ()
        self.apt.runner = mock.Mock(return_value=(1, "", ""))
        self.vendor = self.registry.get("vendor-official")
        for patcher in (mock.patch.object(store, "_store_packages", return_value={}),
                        mock.patch.object(type(self.apt), "_debian_main_cache", return_value=None),
                        mock.patch.object(store.subprocess, "run", side_effect=AssertionError("no subprocess")),
                        mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("no network"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.registry.get("spark-public").cache_root = ROOT / "tests" / "missing-spark-cache"

    def lookup(self, query, source="all"):
        payload = store._store_inventory(self.controller, query, source)
        self.assertEqual([], payload["statuses"])
        return payload["items"]

    def test_shipped_catalog_is_bilingual_and_does_not_rewrite_records(self):
        rows = self.controller.featured_apps()
        for provider in ("vendor-official", "wine-official", "debian-apt"):
            rows.extend(self.registry.get(provider).search(""))
        before = copy.deepcopy(rows)
        for row in rows:
            self.assertIn(row["name"], market.title(row))
            self.assertRegex(market.title(row), "[一-鿿]")
            self.assertRegex(market.summary(row), "[一-鿿]")
            self.assertNotEqual(market.groups(row), (market.OTHER,), row["name"])
            self.assertTrue(set(market.groups(row)).issubset(market.CATEGORIES))
        self.assertEqual(before, rows)
        self.assertEqual(market.title(self.vendor.get("wps")), "WPS Office（金山办公）")
        self.assertEqual(market.title(self.apt.get("dupeguru")), "dupeGuru（重复文件清理）")

    def test_portable_source_name_is_identifiable_in_chinese(self):
        with mock.patch.object(store.os, "uname", return_value=type("Arch",(),{"machine":"x86_64"})()):
            for query in ("LocalSend", "局域网互传", "同网互传", "jywhc", "手机传文件"):
                found=[r for r in store._portable_search(query) if r["app_id"]=="localsend"]
                self.assertEqual(len(found),1)
                self.assertEqual(market.title(found[0]),"LocalSend（局域网互传）")
                self.assertEqual(market.summary(found[0]),"AppImage · 同一网络下发送文件与文字")
                self.assertIn(market.CLOUD,market.groups(found[0]))

    def test_daily_brand_and_task_queries_rank_real_records_first(self):
        for query, expected in (("wx", "wechat"), ("weixin", "wechat"), ("微信", "wechat"),
                                ("WECHAT", "wechat"), ("腾讯会议", "tencent-meeting"),
                                ("txhy", "tencent-meeting"), ("teng xun hui yi", "tencent-meeting"),
                                ("金山", "wps"), ("办公", "wps"), ("金山 表格", "wps"),
                                ("jinshan", "wps"), ("WPS Office", "wps"), ("jsbg", "wps"),
                                ("wps办公", "wps"), ("dupeGuru", "dupeguru"),
                                ("重复文件", "dupeguru"), ("去重", "dupeguru"),
                                ("lark", "feishu"), ("bdwp", "baidunetdisk"),
                                ("网盘", "baidunetdisk"), ("远程", "remmina")):
            with self.subTest(query=query):
                rows = self.lookup(query)
                if query == "远程":
                    self.assertIn(expected, [r["app_id"] for r in rows])
                else:
                    self.assertEqual(expected, rows[0]["app_id"])
        ids = {row["app_id"] for row in self.lookup("网盘")}
        self.assertTrue({"nutstore", "baidunetdisk", "alipan"} <= ids)
        self.assertFalse({"motrix", "filezilla", "qbittorrent"} & ids)
        self.assertNotIn("dupeguru", {row["app_id"] for row in self.lookup("输入法")})

    def test_joined_chinese_brand_names_find_the_exact_vendor_product(self):
        cases = (
            ("workbuddy", ("腾讯WorkBuddy", "腾讯ｗｏｒｋｂｕｄｄｙ", "tengxunworkbuddy")),
            ("wps", ("金山WPS", "ＷＰＳ金山")),
            ("feishu", ("飞书Lark",)),
            ("dingtalk", ("钉钉ＤｉｎｇＴａｌｋ",)),
            ("todesk", ("ToDesk远程",)),
        )
        for expected, queries in cases:
            vendor_row = self.vendor.get(expected)
            for query in queries:
                with self.subTest(query=query):
                    candidates = self.lookup(query, "vendor-official")
                    self.assertEqual([expected], [item["app_id"] for item in candidates])
                    for field in ("vendor_homepage", "installation_mode", "enabled", "identity"):
                        self.assertEqual(vendor_row[field], candidates[0][field])
        self.assertEqual(["codebuddy"], [row["app_id"] for row in self.lookup("WorkBuddy Code", "vendor-official")])

    def test_future_vendor_hints_need_real_catalog_rows_and_keep_review_state(self):
        # Simulate only in this process. These are not package, install or network tests.
        sample = self.vendor.get("wps")
        pairs = (
            ("uuyc", "网易UU远程", ("ＵＵ", "远程", "网易远程", "uuyuancheng", "远控")),
            ("workbuddy", "WorkBuddy", ("腾讯 AI", "work buddy", "办公助手", "wb")),
            ("sunlogin", "向日葵", ("贝锐", "xiangrikui", "xrk")),
            ("wecom", "企业微信", ("企微", "qiyeweixin", "qywx")),
            ("qqmusic", "QQ 音乐", ("qq音乐", "QQ music", "qqyy")),
            ("netease-cloud-music", "网易云音乐", ("wyy", "wangyiyun", "网易云")),
            ("sogou-pinyin", "搜狗输入法", ("srf", "拼音", "sgsrf")),
        )
        samples = [dict(sample, app_id=key, name=name, package_name="mock-" + key, enabled=False,
                        installation_mode="user-provided", disabled_reason="待核验")
                   for key, name, _ in pairs]
        with mock.patch.object(self.vendor, "search", return_value=[]):
            self.assertEqual([], self.lookup("UU", "vendor-official"))
        with mock.patch.object(self.vendor, "_items", samples):
            for key, name, queries in pairs:
                for query in queries:
                    with self.subTest(query=query):
                        row = next(row for row in self.lookup(query, "vendor-official") if row["app_id"] == key)
                        self.assertFalse(row["enabled"])
                        self.assertEqual(row["name"], name)
                        self.assertEqual(row["disabled_reason"], "待核验")
                        self.assertEqual(row["identity"], sample["identity"])
            self.assertEqual(market.title(samples[1]), "WorkBuddy（腾讯 AI 办公助手）")

    def test_source_filters_apt_checks_and_editorial_no_source_survive(self):
        self.assertEqual([], self.lookup("金山", "debian-apt"))
        self.assertEqual(["wps-wine"], [i["app_id"] for i in self.lookup("金山", "wine-official")])
        row = self.lookup("重复文件清理", "debian-apt")[0]
        self.assertFalse(row["enabled"])
        self.assertIn("dupeguru", self.apt.runner.call_args.args[0])
        self.assertTrue(self.apt.get("dupeguru")["enabled"])
        self.assertEqual(self.controller.featured_apps("wegame")[0]["sources"], [])
        self.assertEqual(self.controller.featured_apps("金山", market.OFFICE)[0]["name"], "WPS Office")
        self.assertEqual(self.controller.featured_apps("txhy", market.TEAM)[0]["name"], "腾讯会议")
        self.assertIn(market.CHAT, market.groups(self.vendor.get("feishu")))
        self.assertIn(market.TEAM, market.groups(self.vendor.get("feishu")))

    def test_dynamic_names_remain_attributed_and_categories_are_localized(self):
        spark = dict(app_id="spark-com.qq.wecom.spark", package_name="com.qq.wecom.spark",
                     source_id="spark-public", name="Example fork", categories=["chat"],
                     summary="Community edition", enabled=False)
        self.assertTrue(market.matches(spark, "企微"))
        self.assertIn("Example fork", market.title(spark))
        self.assertNotIn("腾讯", market.title(spark))
        self.assertIn("Community edition", market.summary(spark))
        self.assertIn("聊天", market.summary(spark))
        self.assertFalse(spark["enabled"])
        dep11 = dict(name="Example browser", categories=["Network", "WebBrowser", "GTK"])
        self.assertEqual((market.BROWSER,), market.groups(dep11))
        self.assertTrue(market.matches(dep11, "liulanqi"))
        self.assertIn("浏览器", market.title(dep11))
        self.assertEqual((market.OTHER,), market.groups(dict(name="Unknown", categories=["GTK"])))

    def test_local_writing_and_transcription_pilots_are_searchable_in_chinese(self):
        vendor=self.registry.get("vendor-official")
        for key,caption,terms in (
            ("note-gen","NoteGen（笔记整理）",("biji","随手记","笔记整理")),
            ("inknote","InkNote（Markdown 写作）",("ink note","xiezuo","文稿")),
            ("noteboard","NoteBoard（本地笔记）",("本地笔记","ziliaozhengli")),
            ("handy","Handy（语音输入）",("口述","听写","yuyinshuru")),
            ("vibe","Vibe（录音转文字）",("会议","字幕","zhuanxie"))):
            row=vendor.get(key)
            self.assertEqual(caption,market.title(row))
            for term in terms:
                self.assertTrue(market.matches(row,term),term)
            self.assertNotIn(key,market.DAILY)
            self.assertEqual([], [k for _,ids in store.DISCOVERY for k in ids if k==key])

    def test_both_local_providers_filter_before_copying_and_return_detached_rows(self):
        class Unrelated(dict):
            def __deepcopy__(self, memo):
                raise AssertionError("search copied a non-matching record")

        for provider in (self.apt, self.registry.get("spark-public")):
            old = dict(app_id="old", name="Old", package_name="old")
            rows = [Unrelated(old) for _ in range(2000)]
            rows.extend([dict(app_id=key, name="Demo " + key, package_name=key,
                              identity={"test": key}) for key in ("second", "first")])
            with mock.patch.object(provider, "_items", rows):
                result = provider.search("Demo", predicate=lambda row: row["app_id"] != "old")
                self.assertEqual(["second", "first"], [row["app_id"] for row in result])
                result[0]["identity"]["test"] = "changed"
                self.assertEqual(provider.get("second")["identity"]["test"], "second")
                self.assertEqual(["first"], [row["app_id"] for row in provider.search("first")])

    def test_portable_search_uses_local_catalog_only_and_never_enters_apt_or_spark(self):
        with mock.patch.object(store.os,"uname",return_value=mock.Mock(machine="x86_64")):
            for generic in ("AppImage", "便携应用"):
                entries=store._portable_search(generic)
                self.assertEqual({v["app_id"] for v in entries},{"saber","localsend"})
                self.assertTrue(all(v["source_id"]=="publisher-appimage"
                                    and "download_url" not in v and "package_name" not in v for v in entries))
            for query in ("Saber","手写","shouxie","课堂"):
                item,=store._portable_search(query)
                self.assertEqual("Saber（手写笔记）",market.title(item))
                self.assertEqual("publisher-appimage",item["source_id"])
                self.assertNotIn("package_name",item)
                self.assertNotIn("download_url",item)
                self.assertNotIn("publisher-appimage",store.SECTION_PROVIDERS["catalog"])
            for held in ("Seafile","VNote","unverified"):
                self.assertFalse(store._portable_search(held))
        with mock.patch.object(store.os,"uname",return_value=mock.Mock(machine="aarch64")):
            self.assertFalse(store._portable_search("Saber"))

    def test_home_stays_curated_and_local_flatpaks_stay_allowlisted(self):
        with mock.patch.object(self.apt, "refresh_catalog", side_effect=AssertionError("full index")):
            preview = store._store_inventory(self.controller, curated=True, home_preview=True)
        self.assertEqual([], preview["statuses"])
        keys = {key for _, group in store.DISCOVERY for key in group}
        self.assertTrue({"wechat", "qq", "uuyc", "workbuddy", "wps", "tencent-meeting"} <= keys)
        self.assertFalse({"dupeguru", "apitrace-gui", "kernelshark", "tkgate"} & keys)
        with mock.patch.object(store.os, "uname", return_value=mock.Mock(machine="x86_64")):
            self.assertEqual({r["app_id"] for r in store._publisher_search("Flatpak")}, store.PUBLISHER_RELEASES)
            self.assertEqual(store._publisher_search("PDF 合并")[0]["name"], "Quick PDF Join")
            self.assertEqual(store._publisher_search("NormCap"), [])


if __name__ == "__main__":
    unittest.main()
