"""Contrast must be read back in the real GTK session, on both visual themes."""
from pathlib import Path
import copy
import runpy
import unittest


check = runpy.run_path(str(Path(__file__).resolve().parents[1]/"tools/qa/market27/summarize.py"))["check_contrast"]


class StoreContrastTests(unittest.TestCase):
    def setUp(self):
        row = [{"text":text, "ink_contrast":{"ratio":7.5}} for text in ("测试简介","测试来源","许可","隔离风险")]
        self.form = {"high_contrast_active":False, "focus_checks":["兼容助手","获取 WPS"],
                     "detail_labels":[{"text":"标题"}]+row, "dark_labels":copy.deepcopy(row)}
        self.case = {"details":{"wps":self.form}}

    def test_requires_requested_boolean_and_original_focus_targets(self):
        self.assertTrue(check(self.case,False))
        self.assertFalse(check(self.case,True))
        self.form["high_contrast_active"]=1
        self.assertFalse(check(self.case,True))
        self.form["high_contrast_active"]=True
        self.assertTrue(check(self.case,True))
        self.form["focus_checks"].pop()
        self.assertFalse(check(self.case,True))

    def test_both_themes_need_all_measurements(self):
        for key in ("detail_labels","dark_labels"):
            with self.subTest(theme=key):
                for ratio in (4.499,0,21.01,float("nan")):
                    data = copy.deepcopy(self.case)
                    data["details"]["wps"][key][-1]["ink_contrast"]["ratio"]=ratio
                    self.assertFalse(check(data,False))
                data = copy.deepcopy(self.case)
                data["details"]["wps"][key][-1]["text"]="无关文字"
                self.assertFalse(check(data,False))
                data["details"]["wps"][key].pop()
                self.assertFalse(check(data,False))
