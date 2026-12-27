"""Authorization scheduling and failure presentation. No real system actions."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest import mock


spec = importlib.util.spec_from_file_location(
    "store_authorization27", Path(__file__).resolve().parents[1] / "assets/ming-store.py")
store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(store)


class ReviewHandoff(unittest.TestCase):
    def setUp(self):
        self.dialog, self.window = mock.Mock(), mock.Mock()
        self.dialog.get_mapped.return_value = True
        self.window.get_mapped.return_value = True
        self.window.is_active.return_value = False
        self.submit, self.blocked = mock.Mock(), mock.Mock()
        schedule = mock.Mock()
        self.clock = mock.Mock(return_value=10)
        store.after_vendor_review(self.dialog, self.window, schedule, self.submit, self.blocked, self.clock)
        period, self.tick = schedule.call_args.args
        self.assertEqual(100, period)

    def test_no_enqueue_until_confirmation_disappears_and_parent_is_stably_active(self):
        self.window.is_active.return_value = True
        self.assertTrue(self.tick())
        self.assertTrue(self.tick())
        self.dialog.get_mapped.return_value = False
        self.assertTrue(self.tick())
        self.window.is_active.return_value = False
        self.assertTrue(self.tick())
        self.window.is_active.return_value = True
        self.assertTrue(self.tick())
        self.submit.assert_not_called()
        self.assertFalse(self.tick())
        self.submit.assert_called_once()
        self.blocked.assert_not_called()

    def test_timeout_or_unmapped_store_creates_no_request(self):
        self.dialog.get_mapped.return_value = False
        self.window.get_mapped.return_value = False
        self.window.is_active.return_value = True
        self.assertTrue(self.tick())
        self.assertTrue(self.tick())
        self.clock.return_value = 15
        self.assertFalse(self.tick())
        self.submit.assert_not_called()
        self.blocked.assert_called_once()


class AuthorizationFeedback(unittest.TestCase):
    def run_result(self, code, payload=""):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], code, payload, "not for UI"))
        controller = store.StoreController(command_runner=runner)
        controller.live_mode = lambda: False
        controller.create_transaction = lambda *_: {"request_id": "a" * 32}
        with tempfile.TemporaryDirectory() as folder:
            controller.result_journal_path = lambda: Path(folder) / "test.jsonl"
            result = controller.run_transaction("install", "vendor-official", "wechat")
        self.assertNotIn("not for UI", str(result))
        runner.assert_called_once()
        return result

    def test_dismissal_agent_missing_and_denial_are_distinct(self):
        for code, expected in ((126, "authorization_cancelled"), (5, "authorization_agent_missing"),
                               (127, "authorization_failed"), (0, "authorization_failed")):
            with self.subTest(code=code):
                result = self.run_result(code)
                self.assertFalse(result["ok"])
                self.assertEqual(expected, result["state"])
                display = store.operation_presentation(result)
                self.assertEqual("install", display["retry_action"])
                if code == 126:
                    self.assertEqual("重新授权", display["retry_label"])
                    self.assertEqual("warning", display["tone"])
                if code == 5:
                    self.assertIn("授权窗口未就绪", display["message"])

    def test_real_helper_result_wins_even_if_exit_code_collides(self):
        payload = {"state": "dependency_failed", "message": "missing dependency", "ok": False}
        self.assertEqual("dependency_failed", self.run_result(5, json.dumps(payload))["state"])

    def pending(self):
        schedule = mock.Mock()
        jobs = store.StoreJobs(None, None, mock.Mock(), schedule)
        job = dict(key="wechat", action="install", notify=mock.Mock(),
                   pause_requested=threading.Event())
        jobs.active = job
        jobs.jobs.append(job)
        jobs._progress(job, {"state": "awaiting_authorization"})
        interval, callback = schedule.call_args.args
        self.assertEqual(30, interval)
        return jobs, job, callback

    def test_long_wait_reminder_never_requeues_or_terminates_install(self):
        jobs, job, callback = self.pending()
        self.assertFalse(callback())
        self.assertIn("Alt+Tab", job["label"])
        self.assertIs(job, jobs.active)
        self.assertEqual("awaiting_authorization", job["state"])
        self.assertNotIn("result", job)
        self.assertFalse(jobs.enqueue({"app_id": "wechat"}, "install"))
        self.assertFalse(job["pause_requested"].is_set())
        jobs._progress(job, {"state": "installing"})
        self.assertNotIn("Alt+Tab", job["label"])

    def test_stale_reminder_does_not_overwrite_progress_or_new_attempt(self):
        for change in ("closed", "new-attempt", "active", "installing", "done"):
            jobs, job, callback = self.pending()
            if change == "closed":
                jobs.closed = True
            elif change == "new-attempt":
                job["pause_requested"] = threading.Event()
            elif change == "active":
                jobs.active = None
            elif change == "done":
                job["result"] = {"ok": True}
            else:
                jobs._progress(job, {"state": "installing"})
            original = job["label"]
            self.assertFalse(callback())
            self.assertEqual(original, job["label"])
