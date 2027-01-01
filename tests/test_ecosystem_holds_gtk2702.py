"""Narrow follow-up of three changed safety-warning texts, not a new matrix."""
import os
import unittest

import test_ecosystem_market_gtk2702 as integrated


@unittest.skipUnless(os.environ.get("MING_MARKET_GTK27") == "1", "isolated Debian GTK lab only")
class ExplicitHoldsGTK(integrated.IntegratedMarketGTK):
    test_cross_domain_routes = None

    def test_three_release_catalog_display_holds(self):
        self.wait(lambda w: w.has_css_class("store-hero-link"), timeout=40)
        for index, (key, query) in enumerate(integrated.APT_DETAILS):
            self.record_case("apt:" + key, self.apt_case, index, key, query)
        self.assertFalse(self.report["errors"], self.report["errors"])
        self.assertEqual(set(self.report["apt_details"]), {"librecad", "thonny", "kdenlive"})
        self.report["scenario_completed"] = True

    def test_three_changed_warnings(self):
        self.wait(lambda w: w.has_css_class("store-hero-link"), timeout=40)
        for index, (key, query) in enumerate(integrated.APT_DETAILS):
            self.record_case("apt:" + key, self.apt_case, index, key, query)
        warnings = {
            "deepseek-harness": ("0.4.0-rc.2", "未验证安全启动", "不自动安装或启动"),
            "kimi-code": ("1.9.0 DEB", "普通用户可改写", "AppArmor", "暂不建议安装"),
        }
        for index, (key, query, url, channel, action) in enumerate(
                detail for detail in integrated.VENDOR_DETAILS if detail[0] in warnings):
            self.record_case("detail:" + key, self.detail_case, index, key, query, url)
            if key in self.report["details"]:
                evidence = self.report["details"][key]
                self.assertEqual(evidence["channel"], channel)
                self.assertIn(action, evidence["actual_buttons"])
                for term in warnings[key]:
                    self.assertIn(term, evidence["source_text"])
        self.assertFalse(self.report["errors"], self.report["errors"])
        self.assertEqual(set(self.report["details"]), set(warnings))
        self.assertEqual(set(self.report["apt_details"]), {"librecad", "thonny", "kdenlive"})
        self.report["scenario_completed"] = True


if __name__ == "__main__":
    unittest.main(verbosity=2)
