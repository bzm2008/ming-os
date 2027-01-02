"""Exercise the shipped store registry and offline search. No vendor accounts or packages."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("brand_store", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)
CATALOG = ROOT / "assets/ming-store-catalog"

# DAILY is an editorial priority across sources, not a vendor allowlist.
# These are the only explicit native-repository exceptions to its historical
# vendor-official requirement. Do not infer exceptions from missing vendor rows.
DAILY_APT_CHANNELS = {
    "steam-installer": ("debian-contrib", "steam.desktop", store.MARKET.GAME),
    "blender": ("debian-main", "blender.desktop", store.MARKET.DESIGN),
}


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
        daily = set(store.MARKET.DAILY)
        self.assertLessEqual(set(DAILY_APT_CHANNELS), daily)
        self.assertTrue(set(DAILY_APT_CHANNELS).isdisjoint(self.items))
        self.assertLessEqual(daily - set(DAILY_APT_CHANNELS), self.items.keys())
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

    def test_daily_native_exceptions_have_exact_repository_identity_and_no_synthetic_install(self):
        # Debian AppStream can be absent before index refresh. Editorial
        # discovery must not invent an installable Blender in that state.
        runner = mock.Mock(return_value=(1, "", "candidate unavailable"))
        offline = self.core.DebianAptProvider(CATALOG, runner=runner, appstream_paths=())
        with self.assertRaises(KeyError):
            offline.get("blender")
        with tempfile.TemporaryDirectory() as directory:
            appstream = Path(directory) / "apps.xml"
            appstream.write_text(
                '<components><component type="desktop-application"><id>blender.desktop</id>'
                '<name>Blender</name><pkgname>blender</pkgname><summary>3D modelling</summary>'
                '<categories><category>Graphics</category></categories></component></components>',
                encoding="utf-8")
            apt = self.core.DebianAptProvider(CATALOG, runner=runner, appstream_paths=(appstream,))
            for key, (origin, desktop, category) in DAILY_APT_CHANNELS.items():
                with self.subTest(key=key):
                    row = apt.get(key)
                    self.assertEqual((row["package_name"], row["source_package"]), (key, key))
                    self.assertEqual(row["origin"], origin)
                    self.assertEqual(row["desktop_ids"], [desktop])
                    self.assertEqual(row["architectures"], ["amd64"])
                    self.assertEqual(row["install_method"], "apt")
                    self.assertEqual(row["identity"], {"type": "apt-repository-signature", "required": True})
                    self.assertNotIn("vendor_homepage", row)
                    self.assertNotIn("download_url", row)
                    self.assertIn(category, store.MARKET.groups(row))
                    self.assertRegex(store.MARKET.title(row), "[一-鿿]")
                    self.assertRegex(store.MARKET.summary(row), "[一-鿿]")
                    # An editorial AppStream or static catalog entry does not
                    # itself establish an obtainable trusted install version.
                    with self.assertRaises(self.core.ProviderUnavailable):
                        apt.resolve(key)

    def test_actual_vendor_search_uses_one_identity_per_brand(self):
        # The same local filtering entry point as the GTK search box.
        with mock.patch.object(store, "_store_packages", return_value={}), \
             mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("no network")):
            for query, expected in (
                    ("ＵＵ", {"uuyc"}), ("远程", {"uuyc", "todesk", "sunlogin", "crossdesk", "rustdesk"}),
                    ("腾讯 AI 办公助手", {"workbuddy"}), ("腾讯AI办公助手", {"workbuddy"}),
                    ("腾讯ＡＩ办公助手", {"workbuddy"}), ("金山", {"wps"}), ("办公", {"wps", "workbuddy"}),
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

    def test_consumer_browsers_and_drives_keep_distinct_official_routes(self):
        routes = {
            "quark-browser": ("夸克浏览器", "https://www.quark.cn/", "访问官网", "仅提供官网"),
            "quark": ("夸克网盘", "https://pan.quark.cn/", "打开网页版", "官方网页版"),
            "qq-browser": ("QQ浏览器", "https://browser.qq.com/", "访问官网", "仅提供官网"),
            "uc-browser": ("UC浏览器", "https://www.uc.cn/zh-cn/browser/pc.html", "访问官网", "仅提供官网"),
            "uc-drive": ("UC网盘", "https://drive.uc.cn/", "打开网页版", "官方网页版"),
            "weiyun": ("腾讯微云", "https://www.weiyun.com/", "打开网页版", "官方网页版"),
            "360-secure-browser": ("360安全浏览器", "https://browser.360.cn/se/linux/",
                                   "访问官网", "厂商安装方式 · 待验证"),
            "115life": ("115生活", "https://115.com/115/T988755.html",
                        "前往官方下载页", "厂商 Linux 安装包 · 待验证"),
            "thunder": ("迅雷", "https://www.xunlei.com/", "访问官网", "仅提供官网"),
        }
        for key, (name, url, action, caption) in routes.items():
            with self.subTest(key=key):
                item = self.items[key]
                self.assertEqual(store.MARKET.title(item), name)
                self.assertEqual((store.official_link(item), store.website_label(item),
                                  store.channel_caption(item)), (url, action, caption))
                group = store.MARKET.BROWSER if key.endswith("browser") else store.MARKET.CLOUD
                self.assertIn(group, store.MARKET.groups(item))
                self.assertFalse(item["enabled"])
                self.assertFalse(self.vendor.installed_state(key)["installed"])
                self.assertNotIn(key, self.core.BRAND_DEB_PINS)
                with self.assertRaises(self.core.ProviderUnavailable):
                    self.vendor.resolve(key)
                featured = [row for row in self.controller.featured_apps()
                            if ["vendor-official", key] in row["sources"]]
                self.assertEqual(len(featured), 1)
                self.assertEqual(featured[0]["sources"], [["vendor-official", key]])
        # Even closely related product pages must not be interchangeable.
        for key, wrong in (("quark-browser", routes["quark"][1]), ("uc-drive", routes["uc-browser"][1])):
            with self.subTest(key=key, wrong=wrong), self.assertRaises(self.core.InvalidCatalog):
                self.vendor._validate_item(dict(self.raw[key], vendor_homepage=wrong))

    def test_chinese_cloud_and_browser_queries_in_the_real_store(self):
        with mock.patch.object(store, "_store_packages", return_value={}), \
             mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("no network")):
            samples = {
                "夸克浏览器": ("quark-browser", "quark"),
                "kuakeliulanqi": ("quark-browser", "quark"),
                "夸克网盘": ("quark", "quark-browser"),
                "Quark Drive": ("quark", "quark-browser"),
                "ＱＱ浏览器": ("qq-browser", "qq"),
                "QQ": ("qq", None),
                "UC浏览器": ("uc-browser", "uc-drive"),
                "UC网盘": ("uc-drive", "uc-browser"),
                "腾讯微云": ("weiyun", None),
                "tengxunweiyun": ("weiyun", None),
                "360 安全浏览器": ("360-secure-browser", None),
                "115网盘": ("115life", None),
                "阿里云盘": ("alipan", None),
                "百度网盘": ("baidunetdisk", None),
            }
            for query, (first, excluded) in samples.items():
                with self.subTest(query=query):
                    payload = store._store_inventory(self.controller, query, "vendor-official")
                    self.assertFalse(payload["statuses"])
                    ids = [item["app_id"] for item in payload["items"]]
                    self.assertEqual(len(ids), len(set(ids)))
                    self.assertEqual(ids[:1], [first], ids)
                    self.assertNotIn(excluded, ids)
            for query, expected in (
                ("夸克", {"quark", "quark-browser"}),
                ("网盘", {"baidunetdisk", "alipan", "quark", "uc-drive", "weiyun", "115life"}),
                ("浏览器", {"quark-browser", "qq-browser", "uc-browser", "360-secure-browser"}),
            ):
                with self.subTest(query=query):
                    payload = store._store_inventory(self.controller, query, "vendor-official")
                    ids = {item["app_id"] for item in payload["items"]}
                    self.assertTrue(expected.issubset(ids), ids)

    def test_featured_brands_link_real_variants_once(self):
        featured = self.controller.featured_apps()
        linked = [key for row in featured for provider, key in row["sources"]
                  if provider == "vendor-official"]
        self.assertEqual(len(linked), len(set(linked)))
        self.assertLessEqual(set(store.MARKET.DAILY) - set(DAILY_APT_CHANNELS), set(linked))
        self.assertTrue(set(linked).issubset(self.items))
        for key, (_, _, category) in DAILY_APT_CHANNELS.items():
            with self.subTest(key=key):
                rows = [r for r in featured if any(app_id == key for _, app_id in r["sources"])]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["sources"], [["debian-apt", key]])
                self.assertIn(rows[0], self.controller.featured_apps(category=category))
        for key in ("wps", "wechat", "qq", "dingtalk"):
            row, = [r for r in featured if ["vendor-official", key] in r["sources"]]
            self.assertEqual(row["sources"], [["vendor-official", key], ["wine-official", key + "-wine"]])
        row, = self.controller.featured_apps("企业微信")
        variant, = self.controller.featured_variants(row)
        self.assertEqual(variant["app_id"], "wecom")
        self.assertFalse(variant["item"]["enabled"])
        self.assertEqual(variant["item"]["installation_mode"], "website")
        self.assertFalse(self.controller.featured_apps("Foxit Reader"))


class ReleasePins(unittest.TestCase):
    def setUp(self):
        self.core = store.StoreController().core
        self.pins = self.core.BRAND_DEB_PINS
        self.qa = ROOT / "tools/qa/brands27"

    def approve_for_test(self, key):
        # Only a test-scoped code substitution. No environment, user file,
        # request option, or remotely supplied value can authorize an app.
        return mock.patch.object(self.core, "APPROVED_BRAND_DEBS", frozenset({self.pins[key]["sha256"]}))

    def test_object_matches_qa_audit_and_default_opener_is_closed(self):
        import runpy
        sources = runpy.run_path(str(self.qa / "sources.py"))["STATIC"]
        audited = json.loads((self.qa / "vm-pins.json").read_bytes())
        audited["feishu"] = json.loads((self.qa / "feishu-pin.json").read_bytes())
        self.assertNotIn("wps", self.pins)
        self.assertTrue({"todesk", "qqmusic", "youdao-note", "codebuddy-previous"}.isdisjoint(self.pins))
        self.assertEqual(len({p["package"] for p in self.pins.values()}), len(self.pins))
        for key, pin in self.pins.items():
            with self.subTest(key=key):
                selector, target, size, published = sources[key]
                self.assertEqual((pin.get("selector"), pin["url"], pin["bytes"]), (selector, target, size))
                if published:
                    self.assertEqual(pin["sha256"], published)
                if key in audited:
                    for field in ("package", "version", "desktop", "desktop_sha256", "sha256", "bytes"):
                        self.assertEqual(pin[field], audited[key][field])
                with mock.patch.object(self.core, "APPROVED_BRAND_DEBS", frozenset({key, "0" * 64})):
                    provider = self.core.VendorOfficialProvider(CATALOG)
                    self.assertNotIn("download_url", provider.get(key))
                    with self.assertRaises(self.core.DownloadRejected):
                        self.core.vendor_opener(key)
                    if key in ("dingtalk","feishu"):
                        self.assertTrue(provider.resolve(key)["requires_user_artifact"])
                    else:
                        with self.assertRaises(self.core.ProviderUnavailable):
                            provider.resolve(key)

    def test_observed_ding_release_cannot_trigger_a_store_download(self):
        pin = self.pins["dingtalk"]
        self.assertEqual(pin["version"], "9.0.0.261201001")
        self.assertNotIn(pin["sha256"], self.core.APPROVED_BRAND_DEBS)
        vendor = self.core.VendorOfficialProvider(CATALOG)
        result = vendor.resolve("dingtalk")
        self.assertEqual(result["vendor_homepage"], "https://www.dingtalk.com/download")
        self.assertEqual(result["installation_mode"], "user-provided")
        self.assertTrue(result["requires_user_artifact"])
        self.assertIn("暂停商店直装", result["installation_note"])
        self.assertNotIn("download_url", result)
        self.assertFalse(self.core.matches_brand_deb("dingtalk", result))
        with self.assertRaises(self.core.DownloadRejected):
            self.core.vendor_opener("dingtalk")

    def test_only_exact_identity_resolves_and_no_neighbor_is_promoted(self):
        for key, pin in self.pins.items():
            with self.subTest(key=key), self.approve_for_test(key):
                provider = self.core.VendorOfficialProvider(CATALOG)
                rows = provider.refresh_catalog()
                self.assertEqual({key}, {r["app_id"] for r in rows if r["app_id"] in self.pins
                                         and r.get("availability") == "direct"})
                resolved = provider.resolve(key)
                self.assertTrue(self.core.matches_brand_deb(key, provider.get(key)))
                self.assertTrue(self.core.matches_brand_deb(key, resolved))
                self.assertEqual(resolved["artifact_filename"], pin["url"].split("/")[-1])
                self.assertEqual(resolved["desktop_ids"], [pin["desktop"]])
                self.assertIs(resolved["requires_remote_service_consent"], key == "uuyc")
                for delta in ({"app_id": "another"}, {"version": "0"}, {"resolved_version": "0"},
                              {"enabled": 1}, {"protected": True}, {"desktop_ids": ["other.desktop"]},
                              {"desktop_sha256": "0"*64}, {"package_name": "other"}, {"architectures": ["arm64"]},
                              {"resolved_architecture": "arm64"}, {"download_url": pin["url"] + "?other"},
                              {"download_size": pin["bytes"] - 1}, {"download_size": float(pin["bytes"])},
                              {"identity": {"type": "sha256", "sha256": "0"*64}}, {"sha256": "0"*64},
                              {"installation_mode": "user-provided"}, {"installation_note": ""},
                              {"requires_remote_service_consent": key != "uuyc"}):
                    altered = dict(resolved, **delta)
                    self.assertFalse(self.core.matches_brand_deb(key, altered), delta)
                    with mock.patch.object(provider, "get", return_value=altered):
                        with self.assertRaises(self.core.ProviderUnavailable):
                            provider.resolve(key)

    @staticmethod
    def response(url, size, data=b"", status=200, **headers):
        import io
        response = io.BytesIO(data)
        response.geturl = lambda: url
        response.getcode = lambda: status
        response.headers = {"Content-Length": str(size), **headers}
        return response

    def test_beta_selector_binds_three_exact_https_paths_and_discards_grants(self):
        import urllib.request
        key = "feishu"
        pin = self.pins[key]
        request = urllib.request.Request(pin["url"], headers={"Cookie":"secret", "Range":"bytes=100-"})
        self.assertEqual(self.core.FEISHU_HOSTS, {"lf3-ug-sign.feishucdn.com", "lf6-ug-sign.feishucdn.com","lf9-ug-sign.feishucdn.com",
                                                 "lf26-ug-sign.feishucdn.com"})
        for host in self.core.FEISHU_HOSTS:
            link = pin["url"].replace("lf26-ug-sign.feishucdn.com",host)+"?test=ephemeral"
            data = dict(version_number="Linux-x64-deb@V8.4.23", hash="4e52660e001fb4aaf1f6f53bce493342",
                        download_link=link)
            with mock.patch("urllib.request.build_opener") as build:
                blob = json.dumps(dict(code=0,data=data)).encode()
                first = self.response(pin["selector"],len(blob),blob)
                last = self.response(link,pin["bytes"]-100,status=206,
                     **{"Content-Range":"bytes 100-%d/%d"%(pin["bytes"]-1,pin["bytes"])})
                build.return_value.open.side_effect=[first,last]
                self.core.vendor_opener(key)(request,timeout=30).close()
                a,b = [s.args[0] for s in build.return_value.open.call_args_list]
                self.assertEqual([a.full_url,b.full_url],[pin["selector"],link])
                self.assertFalse(a.has_header("Range") or a.has_header("Cookie") or b.has_header("Cookie"))
                self.assertEqual(b.get_header("Range"), "bytes=100-")
                self.assertTrue(first.closed and last.closed)
        for delta in (dict(hash="f"*32),dict(version_number="different"),
                      *(dict(download_link=value) for value in (
                        link.replace("https:", "http:"),link.replace(host,host+".test"),
                        link.replace(host,"lf123-ug-sign.feishucdn.com"),
                        link.replace(host,"user@"+host),link.replace(host,host+":443"),
                        link+"#frag",link.replace(".deb",".deb.other"),link+"\\\\bad",
                        link+"x"*4097,link+"\\n"))):
            with mock.patch("urllib.request.build_opener") as build:
                meta=json.dumps(dict(code=0,data=dict(data,**delta))).encode()
                build.return_value.open.return_value=self.response(pin["selector"],len(meta),meta)
                with self.assertRaises(self.core.DownloadRejected) as denied:
                    self.core.vendor_opener(key)(request,timeout=20)
                self.assertNotIn("ephemeral",str(denied.exception))
                self.assertEqual(build.return_value.open.call_count,1)

    def test_workbuddy_metadata_must_match_before_any_download(self):
        import urllib.request
        key = "workbuddy"
        pin = self.pins[key]
        doc = dict(version=pin["product_version"], productVersion=pin["product_version"],
                   sha256hash=pin["sha256"], url=pin["url"])
        request = urllib.request.Request(pin["url"], headers={"Cookie": "forbidden"})
        for delta in ({"url": pin["url"] + "?other"}, {"version": "new"}, {"productVersion": "new"},
                      {"sha256hash": "0" * 64}, {}, b"not json", b" " * 131073):
            with self.subTest(delta=str(delta)[:50]), self.approve_for_test(key), \
                 mock.patch("urllib.request.build_opener") as build:
                client = build.return_value
                blob = delta if isinstance(delta, bytes) else json.dumps(dict(doc, **delta)).encode()
                client.open.side_effect = [self.response(pin["selector"], len(blob), blob),
                                           self.response(pin["url"], pin["bytes"])]
                opener = self.core.vendor_opener(key)
                if delta:
                    with self.assertRaises(self.core.DownloadRejected):
                        opener(request, timeout=15)
                    self.assertEqual(client.open.call_count, 1)
                else:
                    opener(request, timeout=15).close()
                    self.assertEqual(client.open.call_count, 2)
                self.assertEqual(client.open.call_args_list[0].args[0].full_url, pin["selector"])
                for call in client.open.call_args_list:
                    self.assertFalse(call.args[0].has_header("Cookie"))

    def test_single_hop_selectors_and_resume_only_at_reviewed_path(self):
        import urllib.request
        for key in ("uuyc", "dingtalk"):
            with self.subTest(key=key), self.approve_for_test(key), \
                 mock.patch("urllib.request.build_opener") as build:
                pin = self.pins[key]
                opener = self.core.vendor_opener(key)
                redirect = build.call_args.args[0]
                client = build.return_value
                req = urllib.request.Request(pin["url"], headers={"Range": "bytes=32-", "Cookie": "private"})
                received = pin["bytes"] - 32
                reply = self.response(pin["url"], received, status=206,
                                      **{"Content-Range": "bytes 32-%d/%d" % (pin["bytes"]-1, pin["bytes"])})
                client.open.return_value = reply
                opener(req, timeout=15).close()
                selector = client.open.call_args.args[0]
                self.assertEqual(selector.full_url, pin["selector"])
                self.assertIsNone(selector.get_header("Cookie"))
                follow = redirect.redirect_request(selector, None, 302, "", {}, pin["url"])
                self.assertEqual(follow.get_header("Range"), "bytes=32-")
                self.assertIsNone(follow.get_header("Cookie"))
                for origin, target in ((follow, pin["url"]), (selector, pin["url"] + ".changed"),
                                       (selector, pin["url"].replace("https:", "http:")),
                                       (selector, pin["url"].replace("https://", "https://not.example/"))):
                    with self.assertRaises(self.core.DownloadRejected):
                        redirect.redirect_request(origin, None, 302, "", {}, target)
                for reply in (self.response(pin["url"], 4), self.response(pin["selector"], pin["bytes"]),
                              self.response(pin["url"], received, status=206)):
                    client.open.return_value = reply
                    with self.assertRaises(self.core.DownloadRejected):
                        opener(req, timeout=15)
                    self.assertTrue(reply.closed)
                client.open.reset_mock()
                for req in (urllib.request.Request(pin["url"] + "?token=fake"),
                            urllib.request.Request(pin["url"], data=b"foo"),
                            urllib.request.Request(pin["url"], headers={"Range": "bytes=-12"})):
                    with self.assertRaises(self.core.DownloadRejected):
                        opener(req, timeout=15)
                client.open.assert_not_called()
