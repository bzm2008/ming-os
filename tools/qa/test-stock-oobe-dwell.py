"""QMP timing and revalidation tests; no desktop, VM, or secrets required."""
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("stock_runner", HERE / "stock-install-runner.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class Transport:
    def __init__(self):
        self.calls = []

    def query(self, command, **kwargs):
        events = kwargs.get("events")
        if events:
            self.calls.append(("button", events[-1]["data"]["down"]))
        else:
            self.calls.append((command, None))


class IntroClick(unittest.TestCase):
    def run_click(self, phase="oobe-name-prompt", *, press_seconds=0.18,
                  fresh="valid intro", double=False, positions=((15000, 16000),) * 2,
                  sleep_error=None):
        transport = Transport()
        guest = runner.Guest(transport, HERE, None)
        guest.predicates[phase] = lambda t: t == "valid intro"
        self.transport = transport
        def dwell(value):
            transport.calls.append(("dwell", value))
            if sleep_error:
                raise sleep_error
        with patch.object(runner, "ppm_dimensions", return_value=(1280, 800)), \
             patch.object(runner.subprocess, "run", return_value=SimpleNamespace(stdout="tsv")), \
             patch.object(runner.G, "tsv_lines", return_value=[]), \
             patch.object(runner.G, "unique_control", side_effect=positions), \
             patch.object(runner.H, "scan_frame", return_value=fresh), \
             patch.object(runner.time, "sleep", side_effect=dwell), redirect_stdout(StringIO()) as output:
            guest.click_label(phase, ("确定", "OK"), .35, double, press_seconds=press_seconds)
        return output.getvalue()

    def test_revalidated_stock_intro_down_dwell_up(self):
        evidence = self.run_click()
        self.assertEqual(self.transport.calls, [
            ("screendump", None), ("button", True), ("dwell", .18), ("button", False)])
        self.assertIn("MING_QA_OOBE_INTRO_ACTION", evidence)

    def test_stale_screen_never_clicks(self):
        with self.assertRaises(runner.ScreenChanged):
            self.run_click(fresh="different modal")
        self.assertEqual(self.transport.calls, [("screendump", None)])

    def test_moved_control_never_clicks(self):
        with self.assertRaisesRegex(RuntimeError, "Control moved"):
            self.run_click(positions=((15000, 16000), (15500, 16000)))
        self.assertEqual(self.transport.calls, [("screendump", None)])

    def test_dwell_never_applies_to_unrelated_or_double_clicks(self):
        for phase, double in (("native-installed-ui", False), ("oobe-name-prompt", True)):
            with self.subTest(phase=phase, double=double):
                with self.assertRaises(ValueError):
                    self.run_click(phase, double=double)
                self.assertEqual(self.transport.calls, [])

    def test_release_even_if_dwell_errors(self):
        with self.assertRaisesRegex(RuntimeError, "simulated"):
            self.run_click(sleep_error=RuntimeError("simulated timer error"))
        self.assertEqual(self.transport.calls[-2:], [("dwell", .18), ("button", False)])


if __name__ == "__main__":
    unittest.main()
