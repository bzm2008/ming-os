"""Use the real GTK search, source badges and click-to-browser boundary."""
import os
import unittest

from test_domestic_entrypoints2702 import ROUTES
import test_market_gtk27 as prior


@unittest.skipUnless(os.environ.get("MING_MARKET_GTK27") == "1", "isolated Debian GTK lab only")
class DomesticEntrypointsGTK(prior.MarketGTK):
    test_native_market = None

    def test_official_web_and_held_native_routes(self):
        self.wait(lambda w: w.has_css_class("store-hero-link"), timeout=40)
        searches = (
            ("千问办公", ("qwenwork", "qwenwork-web")),
            ("金融", ("eastmoney", "tonghuashun", "tonghuashun-data")),
            ("CrossDesk远程", ("crossdesk",)),
        )
        for index, (query, keys) in enumerate(searches):
            self.record_case("search:" + query, self.search_case, index, query, keys)
        for index, (key, (query, url, status, action)) in enumerate(ROUTES.items()):
            self.record_case("detail:" + key, self.detail_case, index, key, query, url)
            evidence = self.report["details"].get(key)
            if evidence is not None:
                self.assertIn(action, evidence["actual_buttons"])
                self.assertEqual(evidence["channel"], "官方网页版" if status == "website" else "厂商 Linux 安装包 · 待验证")
        self.assertFalse(self.report["errors"], self.report["errors"])
        self.assertEqual(set(self.report["details"]), set(ROUTES))
        self.assertEqual(len(self.report["queries"]), len(searches))
        self.report["scenario_completed"] = True


if __name__ == "__main__":
    unittest.main(verbosity=2)
