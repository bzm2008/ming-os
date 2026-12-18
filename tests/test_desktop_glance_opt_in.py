import ast
from pathlib import Path
from types import SimpleNamespace
import unittest

tree = ast.parse((Path(__file__).parent.parent / "assets/ming-phone-desktop.py").read_text())
entry = next(n for n in ast.walk(tree)
             if isinstance(n, ast.FunctionDef) and n.name == "request_system_location_opt_in")
compiled = compile(ast.Module(body=[entry], type_ignores=[]), str(__file__), "exec")


class Settings:
    def __init__(self, writable=True, initially_on=False):
        self.writable = writable
        self.enabled = initially_on
        self.writes = []

    def is_writable(self, key):
        assert key == "enabled"
        return self.writable

    def get_boolean(self, key):
        assert key == "enabled"
        return self.enabled

    def set_boolean(self, key, value):
        self.writes.append((key, value))
        self.enabled = value
        return True


class LocationOptInTests(unittest.TestCase):
    def invoke(self, settings, outcome, revoke=False):
        events = []

        class Message:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                events.append("dialog")

            def format_secondary_text(self, text):
                assert "其他" in text

            def add_button(self, *_):
                pass

            def set_default_response(self, code):
                assert code == 0

            def run(self):
                if revoke:
                    settings.writable = False
                return outcome

            def destroy(self):
                events.append("destroy")

        ns = {"Gtk": SimpleNamespace(MessageDialog=Message, MessageType=SimpleNamespace(QUESTION=1),
                                     ButtonsType=SimpleNamespace(NONE=0),
                                     ResponseType=SimpleNamespace(CANCEL=0, OK=1))}
        exec(compiled, ns)
        return ns["request_system_location_opt_in"](None, settings, object()), events

    def test_cancel_and_policy_never_change_system(self):
        for setup, outcome, revoke in [(None, 1, False), (Settings(False), 1, False),
                                       (Settings(), 0, False), (Settings(), 1, True)]:
            with self.subTest(setup=setup, outcome=outcome, revoke=revoke):
                result, _ = self.invoke(setup, outcome, revoke)
                self.assertFalse(result)
                if setup:
                    self.assertEqual(setup.writes, [])

    def test_already_on_neither_prompts_nor_writes(self):
        settings = Settings(initially_on=True)
        self.assertEqual(self.invoke(settings, 1), (True, []))
        self.assertEqual(settings.writes, [])

    def test_explicit_accept_changes_only_standard_switch(self):
        settings = Settings()
        self.assertEqual(self.invoke(settings, 1), (True, ["dialog", "destroy"]))
        self.assertEqual(settings.writes, [("enabled", True)])


if __name__ == "__main__":
    unittest.main()
