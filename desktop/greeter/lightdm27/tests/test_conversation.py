"""Synthetic PAM events only. Neither LightDM nor GTK is imported by this suite."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from conversation import Conversation


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.greeter = Mock()
        self.greeter.get_is_authenticated.return_value = False
        self.greeter.get_in_authentication.return_value = False
        self.greeter.get_authentication_user.return_value = "test-user"
        self.view = Mock()
        self.auth = Conversation(self.greeter, self.view, 1, (RuntimeError,))
        self.auth.select("test-user")
        self.handlers = dict(call.args for call in self.greeter.connect.call_args_list)

    def prompt(self, kind=1):
        self.handlers["show-prompt"](self.greeter, "challenge", kind)

    def complete(self, result):
        self.greeter.get_is_authenticated.return_value = result
        self.handlers["authentication-complete"](self.greeter)

    def test_wait_for_prompt_and_do_not_replay(self):
        self.auth.submit()
        self.greeter.respond.assert_not_called()
        self.prompt()
        self.auth.submit()
        self.auth.submit()
        self.greeter.respond.assert_called_once()
        self.greeter.start_session_sync.assert_not_called()

    def test_multistep_uses_only_lightdm_authentication_result(self):
        self.auth.language = "zh_CN.UTF-8"
        self.prompt(0)
        self.view.prompt.assert_called_with("challenge", False)
        self.auth.submit()
        self.prompt()
        self.view.prompt.assert_called_with("challenge", True)
        self.auth.submit()
        self.greeter.start_session_sync.assert_not_called()
        self.complete(True)
        self.complete(True)
        self.greeter.set_language.assert_called_once_with("zh_CN.UTF-8")
        self.greeter.start_session_sync.assert_called_once_with("ming-session")

    def test_failure_restarts_once_and_requires_new_input(self):
        self.prompt()
        self.auth.submit()
        self.complete(False)
        self.assertEqual(self.greeter.authenticate.call_count, 2)
        self.prompt()
        self.assertEqual(self.greeter.respond.call_count, 1)
        self.complete(False)
        self.assertEqual(self.greeter.authenticate.call_count, 2)
        self.greeter.start_session_sync.assert_not_called()

    def test_switch_cancels_before_beginning_new_authentication(self):
        self.prompt()
        self.greeter.get_in_authentication.return_value = True
        self.auth.select("other-user")
        self.greeter.cancel_authentication.assert_called_once_with()
        self.auth.select("new-user")
        self.prompt()
        self.auth.submit()
        self.greeter.respond.assert_not_called()
        self.complete(True)
        self.greeter.authenticate.assert_called_with("new-user")
        self.greeter.start_session_sync.assert_not_called()

    def test_account_mismatch_is_not_accepted(self):
        self.prompt()
        self.auth.submit()
        self.greeter.get_authentication_user.return_value = "different"
        self.complete(True)
        self.greeter.start_session_sync.assert_not_called()

    def test_promptless_pam_completion_requires_explicit_intent(self):
        self.complete(True)
        self.greeter.start_session_sync.assert_not_called()
        self.greeter.get_is_authenticated.return_value = False
        self.auth.submit()
        self.greeter.start_session_sync.assert_not_called()

    def test_respond_error_never_logs_or_reuses_response(self):
        self.prompt()
        self.greeter.respond.side_effect = RuntimeError("synthetic failure")
        self.auth.submit()
        self.assertEqual(self.auth.phase, "retry")
        self.greeter.start_session_sync.assert_not_called()
        self.assertNotIn("synthetic failure", str(self.view.notify.call_args))

    def test_language_failure_and_session_failure_are_visible(self):
        self.prompt()
        self.auth.submit()
        self.auth.language = "en_US.UTF-8"
        self.greeter.set_language.return_value = False
        self.complete(True)
        self.greeter.start_session_sync.assert_not_called()
        self.assertEqual(self.auth.phase, "retry")
        self.auth.submit()
        self.prompt()
        self.auth.submit()
        self.greeter.set_language.return_value = True
        self.greeter.start_session_sync.return_value = False
        self.complete(True)
        self.assertEqual(self.auth.phase, "retry")
