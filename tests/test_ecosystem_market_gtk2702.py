"""Bounded real GTK regression across independently verified catalog areas."""
import os
import unittest

import test_market_gtk27 as prior


# Independent expectations for the composed Store UI. Other routes still have
# their dedicated controller/GTK evidence; the cross-area pass deliberately
# avoids repeating every previous appearance and lifecycle experiment.
SEARCHES = (
    ("QQ", ("qq",)),
    ("ＱＱ浏览器", ("qq-browser",)),
    ("夸克", ("quark", "quark-browser")),
    ("Quark Drive", ("quark",)),
    ("金山WPS", ("wps",)),
    ("金山文档", ("kingsoft-docs",)),
    ("钉钉DingTalk", ("dingtalk",)),
    ("飞书文档", ("feishu-docs",)),
    ("石墨Office", ("shimo-office",)),
    ("石墨文档", ("shimo-docs",)),
    ("语雀", ("yuque",)),
    ("移动彩云", ("china-mobile-cloud",)),
    ("１２３网盘", ("123-cloud",)),
    ("腾讯WorkBuddy", ("workbuddy",)),
    ("嘉立创EDA", ("lceda-pro",)),
    ("DeepSeek", ("deepseek",)),
    ("DeepSeek Harness", ("deepseek-harness",)),
    ("Kimi", ("kimi",)),
    ("Kimi Code Desktop", ("kimi-code",)),
    ("豆包", ("doubao",)),
    ("千问", ("qianwen",)),
    ("东财", ("eastmoney",)),
    ("金融", ("eastmoney", "tonghuashun", "dazhihui", "tongdaxin")),
)
VENDOR_DETAILS = (
    ("qq-browser", "QQ浏览器", "https://browser.qq.com/", "仅提供官网", "访问官网"),
    ("quark", "夸克网盘", "https://pan.quark.cn/", "官方网页版", "打开网页版"),
    ("quark-browser", "夸克浏览器", "https://www.quark.cn/", "仅提供官网", "访问官网"),
    ("115life", "115网盘", "https://115.com/115/T988755.html", "厂商 Linux 安装包 · 待验证", "前往官方下载页"),
    ("123-cloud", "123云盘", "https://yun.123pan.cn/", "官方网页版", "打开网页版"),
    ("kingsoft-docs", "金山文档", "https://www.kdocs.cn/welcome", "官方网页版", "打开网页版"),
    ("shimo-docs", "石墨文档", "https://shimo.im/welcome", "官方网页版", "打开网页版"),
    ("shimo-office", "石墨Office", "https://shimooffice.com/download/", "厂商 Linux 安装包 · 待验证", "前往官方下载页"),
    ("youdao-note", "有道云笔记", "https://note.youdao.com/web/", "官方网页版", "打开网页版"),
    ("lceda-pro", "嘉立创EDA", "https://prodocs.lceda.cn/cn/faq/client-version/", "厂商 Linux 安装包 · 待验证", "前往官方下载页"),
    ("deepseek-harness", "DeepSeek Harness", "https://www.deepseek.com/zh/download/", "厂商安装方式 · 待验证", "前往官方下载页"),
    ("kimi-code", "Kimi Code Desktop", "https://www.kimi.com/code/docs/kimi-code-desktop/getting-started.html", "厂商 Linux 安装包 · 待验证", "前往官方下载页"),
    ("eastmoney", "东方财富", "https://quote.eastmoney.com/center/", "官方网页版", "打开网页版"),
    ("tonghuashun", "同花顺", "https://download.10jqka.com.cn/ths/linux/", "厂商安装方式 · 待验证", "前往官方下载页"),
    ("dazhihui", "大智慧", "https://www.gw.com.cn/", "仅提供官网", "访问官网"),
    ("tongdaxin", "通达信", "https://www.tdx.com.cn/", "仅提供官网", "访问官网"),
    ("wps", "WPS", "https://linux.wps.cn/", "官方来源 · 本地选择 DEB", "获取 WPS"),
    ("feishu", "飞书", "https://www.feishu.cn/download", "厂商原生 DEB", "安装"),
    ("workbuddy", "WorkBuddy", "https://www.workbuddy.cn/", "厂商原生 DEB", "安装"),
)
APT_DETAILS = (
    ("librecad", "DXF 制图"),
    ("thonny", "Python 编程入门"),
    ("kdenlive", "非线性剪辑"),
)


@unittest.skipUnless(os.environ.get("MING_MARKET_GTK27") == "1", "isolated Debian GTK lab only")
class IntegratedMarketGTK(prior.MarketGTK):
    test_native_market = None

    def apt_case(self, index, key, query):
        provider = self.controller.catalog.registry.get("debian-apt")
        item = provider.get(key)
        title = self.store.MARKET.title(item)
        self.enter_search(query, ())
        card = self.wait(lambda w: isinstance(w, self.Gtk.Button)
                         and w.has_css_class("store-shortcut")
                         and "Debian / Ming 仓库" in (w.get_tooltip_text() or "")
                         and any(label.get_text() == title for label in self.labels(w)), self.page)
        self.reveal(card)
        labels = self.result_measurement(card)
        self.choose(card)
        self.heading(title)
        intro = self.wait(lambda w: isinstance(w, self.Adw.ActionRow)
                          and w.get_title() == "软件介绍", self.page)
        detail = intro._detail_item
        self.assertEqual((detail["app_id"], detail["source_id"]), (key, "debian-apt"))
        self.assertEqual(detail["identity"], {"type": "apt-repository-signature", "required": True})
        source = self.wait(lambda w: isinstance(w, self.Adw.ActionRow) and "Linux 原生" in w.get_subtitle(), self.page)
        self.assertIn(key, source.get_subtitle())
        hold_note = None
        if key == "kdenlive":
            # The APT source row is a dynamic policy verdict. The durable
            # curated safety hold belongs in the separate installation note.
            self.assertFalse(detail["enabled"])
            note = self.wait(lambda w: isinstance(w, self.Adw.ActionRow)
                             and w.get_title() == "安装说明", self.page)
            hold_note = note.get_subtitle()
            self.assertIn("受保护", hold_note)
            self.assertIn("libsystemd-shared", hold_note)
            self.assertIn("即使软件源通过校验也暂不提供安装", hold_note)
            self.assertFalse(self.button(intro, "暂不可安装").get_sensitive())
            self.assertNotIn("安装", self.button_labels(self.page))
        else:
            # A source-only lab may reject the read-only APT plan. Its
            # transaction guard still must never be invoked through this test.
            self.assertIn("Linux 原生", source.get_subtitle())
            self.assertFalse(detail.get("_installed_state", {}).get("installed", False))
        self.report.setdefault("apt_details", {})[key] = {
            "name": title, "source": source.get_subtitle(), "labels": labels,
            "actual_buttons": self.button_labels(self.page),
            "hold": key == "kdenlive", "hold_note": hold_note,
            "install_action_disabled_by_ui": key == "kdenlive", "actually_installed": False,
        }
        self.capture(f"apt-{index:02d}")
        self.choose(self.wait(lambda w: isinstance(w, self.Gtk.Button)
                              and w.get_tooltip_text() == "后退"))

    def test_cross_domain_routes(self):
        self.wait(lambda w: w.has_css_class("store-hero-link"), timeout=40)
        for index, (query, ids) in enumerate(SEARCHES):
            self.record_case("search:" + query, self.search_case, index, query, ids)
        self.record_case("category:财经行情", self.category_case, 0, "财经行情", "eastmoney")
        self.nav("home")
        self.settle(.4)
        for index, (key, query, url, channel, action) in enumerate(VENDOR_DETAILS):
            self.record_case("detail:" + key, self.detail_case, index, key, query, url)
            if key in self.report["details"]:
                evidence = self.report["details"][key]
                self.assertEqual(evidence["channel"], channel, key)
                self.assertIn(action, evidence["actual_buttons"], key)
        for index, (key, query) in enumerate(APT_DETAILS):
            self.record_case("apt:" + key, self.apt_case, index, key, query)
        self.assertFalse(self.report["errors"], self.report["errors"])
        self.assertEqual(len(self.report["queries"]), len(SEARCHES))
        self.assertEqual(len(self.report["details"]), len(VENDOR_DETAILS))
        self.assertEqual(len(self.report.get("apt_details", {})), len(APT_DETAILS))
        self.report["scenario_completed"] = True


if __name__ == "__main__":
    unittest.main(verbosity=2)
