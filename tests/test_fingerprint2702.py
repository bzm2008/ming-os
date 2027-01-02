"""Synthetic state + image policy. No user databases, D-Bus, PAM or devices."""
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
profile = runpy.run_path(str(ROOT/"tools/iso27/fingerprint-profile"))
ui = runpy.run_path(str(ROOT/"assets/ming_fingerprint27.py"))
greeter = runpy.run_path(str(ROOT/"desktop/greeter/lightdm27/conversation.py"))
METHOD = greeter["METHOD"]
AGE = """Last password change : Jan 01, 2027
Password expires : never
Password inactive : never
Account expires : never"""
STATE = "sample P 2027-01-01 0 99999 7 -1"
LIGHTDM = """auth requisite pam_nologin.so
@include common-auth
auth optional pam_gnome_keyring.so
@include common-account
@include common-session
"""


class ProfileTests(unittest.TestCase):
    def test_only_local_unexpired_known_password(self):
        valid = ui["valid_password"]
        self.assertTrue(valid("sample", STATE, AGE))
        for change in ("L", "NP", "LK", "?", "deferred", "P\n"):
            self.assertFalse(valid("sample", STATE.replace(" P ", " "+change+" "), AGE))
        self.assertFalse(valid("other", STATE, AGE))
        for broken in ("", AGE + "\n" + AGE, AGE.replace("Jan 01, 2027", "must be changed"),
                       AGE.replace("never", "Jan 01, 2020"), AGE.replace("never", "unknown")):
            self.assertFalse(valid("sample", STATE, broken))

    def test_lightdm_stack_has_no_broad_shortcut(self):
        patch_stack = profile["patch_lightdm"]
        result = patch_stack(LIGHTDM)
        self.assertEqual(result, LIGHTDM.replace("@include common-auth\n", profile["BLOCK"]))
        self.assertEqual(result, patch_stack(result))
        self.assertEqual(profile["METHOD"].splitlines(), [
            "auth sufficient " + profile["SELECTOR"], "auth include common-auth"])
        self.assertIn("max-tries=1 timeout=10", profile["SERVICE"])
        self.assertIn("account include common-account", profile["SERVICE"])
        self.assertIn("AUTH_SELF;", profile["RULES"])
        self.assertNotIn("AUTH_SELF_KEEP", profile["RULES"])
        for bad in (LIGHTDM * 2, LIGHTDM.replace("@include common-account", ""),
                    "auth [success=3 default=ignore] anything\n" + LIGHTDM,
                    "auth sufficient pam_fprintd.so\n" + LIGHTDM):
            with self.assertRaises(ValueError):
                patch_stack(bad)

    def test_global_and_privilege_paths_reject_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("common-auth", "common-account"):
                (root/name).write_text("auth required pam_unix.so\n")
            profile["check_global"](root)
            for name in ("common-auth", "sudo", "polkit-1", "ming-lock", "lightdm-autologin"):
                original = (root/name).read_text() if (root/name).is_file() else ""
                (root/name).write_text("auth sufficient pam_fprintd.so\n")
                with self.assertRaises(ValueError):
                    profile["check_global"](root)
                (root/name).write_text(original)

    def test_worker_config_matches_private_pam(self):
        source = (ROOT/"desktop/lock/src/fingerprint.c").read_text()
        self.assertIn(profile["SERVICE"].replace("\n", "\\n"), source)
        self.assertIn("PAM_DISALLOW_NULL_AUTHTOK", source)
        self.assertIn("pam_acct_mgmt(ph, 0)", source)
        self.assertIn("PAM_RHOST", source)
        self.assertIn("sd_session_is_remote(name) == 0", source)
        self.assertIn("foreground(session, uid)", source)
        self.assertIn(METHOD, source)
        lock = (ROOT/"desktop/lock/src/main.c").read_text()
        self.assertIn("if (fp_scanning && ok)", lock)
        self.assertIn("if (deferred)\n        return lock_deferred_account_valid", lock)
        self.assertIn("return empty && lock_pam_allows_shade", lock)
        self.assertIn("fp_child > 0 || g_privacy_shade || fp_attempts >= 3", lock)

    def test_enrollment_and_removal_require_local_claim_and_readback(self):
        perform = ui["perform"]
        cancel = Mock()
        cancel.is_cancelled.return_value = False
        def perform_fake(operation, fingers, eligible=True):
            obj = Mock()
            obj.fingers.side_effect = fingers
            with patch.dict(sys.modules, {"gi": Mock(), "gi.repository": Mock()}), \
                    patch.dict(perform.__globals__, Sensor=Mock(return_value=obj),
                               eligible=Mock(return_value=eligible), pwd=Mock(), os=Mock()):
                return perform(operation, cancel, Mock()), obj
        state, sensor = perform_fake("check", [], False)
        self.assertEqual(state, "password")
        sensor.call.assert_not_called()
        state, sensor = perform_fake("enroll", [[], [], [ui["FINGER"]]])
        self.assertEqual(state, "enrolled")
        self.assertEqual(sensor.call.call_args_list[0].args, ("Claim", ""))
        self.assertEqual(sensor.call.call_args_list[-1].args, ("Release",))
        state, sensor = perform_fake("delete", [["f"], ["f"], []])
        self.assertEqual(state, "removed")
        sensor.call.assert_any_call("DeleteEnrolledFingers2", interactive=True)
        for operation, fingers in (("delete", [["f"], ["f"], ["f"]]),
                                   ("enroll", [[], [], []]), ("delete", [["f"], ["g"]])):
            with self.assertRaises(ValueError):
                perform_fake(operation, fingers)


class GreeterTests(unittest.TestCase):
    def setUp(self):
        self.backend, self.view = Mock(), Mock()
        self.backend.get_in_authentication.return_value = False
        self.backend.get_authentication_user.return_value = "sample"
        self.auth = greeter["Conversation"](self.backend, self.view, 1, (RuntimeError,))
        self.auth.select("sample")

    def choice(self):
        self.auth._prompt(self.backend, METHOD, 0)

    def test_no_unrequested_scan_or_login(self):
        self.auth.use_fingerprint()
        self.backend.respond.assert_not_called()
        self.choice()
        self.backend.respond.assert_not_called()
        self.auth.use_fingerprint()
        self.backend.respond.assert_called_once_with("fingerprint")
        self.view.take_response.assert_not_called()
        self.backend.start_session_sync.assert_not_called()
        self.backend.get_is_authenticated.return_value = True
        self.auth._complete(self.backend)
        self.backend.start_session_sync.assert_called_once_with("ming-session")

    def test_password_never_answers_a_method_or_unrelated_prompt(self):
        self.choice()
        self.auth.submit()
        self.backend.respond.assert_called_once_with("password")
        self.view.take_response.assert_not_called()
        self.auth._prompt(self.backend, "Token:", 1)
        self.view.take_response.assert_not_called()

    def test_wrong_password_remains_visible_on_return_to_sensor_choice(self):
        self.choice()
        self.auth.submit()
        self.auth._prompt(self.backend, "密码：", 1)
        self.backend.get_is_authenticated.return_value = False
        self.auth._complete(self.backend)
        self.view.reset_mock()
        self.choice()
        self.view.prompt.assert_called_once_with("密码", True)
        self.view.notify.assert_called_once_with("验证失败，请检查输入后重试。", True)
        self.view.fingerprint.assert_called_with("指纹登录")
        self.view.take_response.assert_not_called()
        self.backend.start_session_sync.assert_not_called()
        self.assertEqual(self.backend.respond.call_count, 2)

    def test_password_still_works(self):
        self.choice()
        self.auth.submit()
        self.auth._prompt(self.backend, "密码：", 1)
        self.view.take_response.assert_called_once()
        self.assertEqual(self.backend.respond.call_count, 2)

    def test_cancel_does_not_accept_a_late_result(self):
        self.choice()
        self.auth.use_fingerprint()
        self.backend.get_in_authentication.return_value = True
        self.auth.cancel_scan()
        self.backend.cancel_authentication.assert_called_once()
        self.backend.get_is_authenticated.return_value = True
        self.auth._complete(self.backend)
        self.backend.start_session_sync.assert_not_called()

    def test_wrong_user_cannot_start_session(self):
        self.choice()
        self.auth.use_fingerprint()
        self.backend.get_is_authenticated.return_value = True
        self.backend.get_authentication_user.return_value = "other"
        self.auth._complete(self.backend)
        self.backend.start_session_sync.assert_not_called()

    def test_three_attempts_then_only_password(self):
        for _ in range(3):
            self.choice()
            self.auth.use_fingerprint()
            self.auth._prompt(self.backend, "Password:", 1)
            self.view.take_response.assert_not_called()
            self.backend.get_is_authenticated.return_value = False
            self.auth._complete(self.backend)
        self.choice()
        self.auth.use_fingerprint()
        self.assertEqual(self.backend.respond.call_count, 3)
        self.auth.submit()
        self.backend.respond.assert_called_with("password")
        self.backend.start_session_sync.assert_not_called()


if __name__ == "__main__":
    unittest.main()
