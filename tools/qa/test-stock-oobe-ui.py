import importlib.util
from pathlib import Path
import sys
import unittest

base = Path(__file__).parent
for name, path in (("oobe", base/"stock-oobe-ui.py"), ("gates", base/"stock-install-gates.py")):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

from gates import norm
from oobe import password_prompt, completed, prompt_signals, completion_checkpoint


class Gates(unittest.TestCase):
    def test_completion_needs_serial_readback_and_acknowledgement(self):
        ready = "MING_QA_OOBE_CATEGORICAL_MONITOR_READY"
        prefix = "MING_QA_OOBE_CATEGORICAL_EVENTS "
        event = prefix + '["status_ready","configured_marker_written","completion_dialog_ack","fullname_verified"]'
        self.assertEqual(completion_checkpoint([event]), {})
        self.assertEqual(completion_checkpoint([ready, event, prefix+'[42]']), {
            "admin_verified": True, "marker_written": True, "completion_ack": True,
            "fullname_verified": True,
        })
        self.assertEqual(completion_checkpoint([ready, prefix+'["status_ready","fullname_update_failed"]']), {
            "admin_verified": True, "marker_written": False, "completion_ack": False,
            "fullname_verified": False,
        })

    def test_exact_prompts(self):
        self.assertTrue(password_prompt(norm, "Ming OS 管理员初始化（1/2）\n请输入新的管理员密码（第 1 次）", 1))
        self.assertTrue(password_prompt(norm, "Ming OS 管理员初始化 2/2\n请再次输入同一密码 第 2 次", 2))
        self.assertTrue(completed(norm, "完成\n本机管理员已建立。\n开机仍会自动进入桌面\n开始使用"))

    def test_wrong_establish_or_auth_dialog(self):
        prompt = "Ming OS 管理员初始化 1/2\n请输入新的管理员密码 第 1 次"
        for raw, number in ((prompt, 2), (prompt+"\nAuthentication", 1),
                            (prompt+"\n系统安全窗口创建本机管理员密码", 1),
                            (prompt+"\nMing Terminal", 1),
                            ("Ming OS 管理员初始化 1/2\n请输入管理员密码", 1),
                            (prompt+"\n请再次输入同一密码", 1)):
            with self.subTest(raw=raw):
                self.assertFalse(password_prompt(norm, raw, number))
        self.assertFalse(completed(norm, "无法完成\n请重试\n开始使用"))


    def test_categorical_only_when_local_setup_text_is_partial(self):
        raw = "Ming OS 管理员初始化 1/2 | 候选随机回显 unknown-text"
        self.assertEqual(prompt_signals(norm, raw), {"setup_title", "first_step_indicator"})
        self.assertFalse(password_prompt(norm, raw, 1))
        self.assertEqual(prompt_signals(norm, "身份验证 / 显示其他字段"), {"polkit_auth"})
        self.assertEqual(prompt_signals(norm, "全然陌生的文字 without categories"), set())
        self.assertEqual(prompt_signals(norm, "  "), {"ocr_empty"})


if __name__ == "__main__":
    unittest.main()
