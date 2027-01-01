"""Use real native Store controls with the same no-network/no-install boundaries."""
import os
import unittest

import test_market_gtk27 as prior
import test_office_catalog2702 as routes


@unittest.skipUnless(os.environ.get("MING_MARKET_GTK27") == "1", "isolated Debian GTK lab only")
class OfficeMarketGTK(prior.MarketGTK):
    test_native_market = None

    def test_office_website_and_held_package_controls(self):
        for index, (key, (url, terms)) in enumerate(routes.OfficeCatalog.WEB.items(), 1):
            self.record_case("search:" + key, self.search_case, index, terms[1], (key,))
            self.record_case("detail:" + key, self.detail_case, index, key, terms[0], url)
            if key in self.report["details"]:
                self.assertEqual(self.report["details"][key]["channel"], "官方网页版")
                self.assertIn("打开网页版", self.report["details"][key]["actual_buttons"])
        self.record_case("detail:shimo-office", self.detail_case, 7, "shimo-office", "石墨 Office",
                         "https://shimooffice.com/download/")
        if "shimo-office" in self.report["details"]:
            held = self.report["details"]["shimo-office"]
            self.assertEqual(held["channel"], "厂商 Linux 安装包 · 待验证")
            self.assertIn("前往官方下载页", held["actual_buttons"])
            self.assertIn("书面授权", held["source_text"])
        self.assertFalse(self.report["errors"], self.report["errors"])
        self.assertEqual(len(self.report["queries"]), 6)
        self.assertEqual(len(self.report["details"]), 7)
        self.report["scenario_completed"] = True


if __name__ == "__main__":
    # Do not collect OfficeCatalog, whose controller assertions are run separately.
    unittest.main(verbosity=2)
