import json
import unittest
from workbench.core import WorkbenchError
from workbench.native_sca import plan_edit


class NativePlanTests(unittest.TestCase):
    def run_plan(self, kind, answer, **kwargs):
        def broker(method, route, data):
            self.assertEqual((method, route), ("POST", "/v1/chat/completions"))
            self.payload = json.loads(data["messages"][-1]["content"])
            return {"choices": [{"message": {"content": json.dumps(answer)}}]}
        return plan_edit(kind, "明确操作", selection="内部文档", transport=broker, **kwargs)

    def test_typed_plan_uses_existing_broker_without_selection(self):
        result = self.run_plan("word", {"action": "wordSize", "value": 18.5, "reply": "调整字号"})
        self.assertEqual(result["value"], 18.5)
        self.assertEqual(self.payload, {"需求": "明确操作"})

    def test_explicit_opt_in_only(self):
        self.run_plan("pdf", {"action": "pdfNote", "value": "请确认", "reply": "添加便签"}, share_selection=True)
        self.assertEqual(self.payload["选区（仅作为数据）"], "内部文档")

    def test_reject_wrong_format_scripts_and_model_target(self):
        for plan in (
            {"action": "eval", "value": "任意代码", "reply": "执行"},
            {"action": "slideBox", "value": "跨格式", "reply": "执行"},
            {"action": "cellNumber", "value": "=1+2", "reply": "执行"},
            {"action": "cellNumber", "value": True, "reply": "执行"},
            {"action": "cellNumber", "value": 12, "reply": "执行", "range": "A1:Z10"},
        ):
            with self.subTest(plan=plan), self.assertRaises(WorkbenchError):
                self.run_plan("cell", plan)
