"""System account UI contracts. No external requests or real account material."""
import os
from pathlib import Path
import runpy
import stat

import pytest

ROOT = Path(__file__).resolve().parents[1]
UI = runpy.run_path(str(ROOT / "system" / "ming-ai" / "sca-account-ui"))
VALID = {
    "verificationUrl": "https://sca-hub.cn/device/authorize?client=ming-desktop",
    "deviceCode": "synthetic_device", "userCode": "QA-1234",
    "interval": 3, "expiresIn": 90,
}


@pytest.mark.parametrize("url", [
    "http://sca-hub.cn/device",
    "https://evil.example/device",
    "https://sca-hub.cn.evil.example/device",
    "https://sca-hub.cn@evil.example/device",
    "https://evil.example@sca-hub.cn/device",
    "https://sca-hub.cn:443/device",
    "https://sca-hub.cn",
    "https://sca-hub.cn//evil.example/",
    "https://sca-hub.cn/a\\b",
    "https://sca-hub.cn/a%5cb",
    "https://sca-hub.cn/a%0Db",
    "https://sca-hub.cn/verify\n",
    "https://sca-hub.cn/verify\tpage",
    "https://sca-hub.cn/word with space",
    "https://sca-hub.cn/\u202e",
    " https://sca-hub.cn/verify",
    "javascript:alert(1)",
])
def test_rejects_nonofficial_or_ambiguous_authorization_link(url):
    with pytest.raises(UI["AccountError"]):
        UI["login_proof"]({**VALID, "verificationUrl": url})


def test_accepts_proof_without_printing_device_code():
    proof = UI["login_proof"](VALID)
    assert proof.url == VALID["verificationUrl"] and proof.user_code == "QA-1234"
    assert "synthetic_device" not in repr(proof)
    with pytest.raises(UI["AccountError"]):
        UI["login_proof"]({**VALID, "interval": True})


def test_status_is_from_only_local_route_and_omits_all_secrets():
    def broker(method, route, **_):
        assert (method, route) == ("GET", "/account?status=1")
        return {"loggedIn": True, "username": "测试账户", "token": "must-not-display",
                "deviceCode": "must-not-display", "sessionRevision": "must-not-display",
                "error": "unknown-value-not-printed"}

    assert UI["account_status"](broker) == {
        "loggedIn": True, "username": "测试账户", "message": "系统账户操作未完成，请稍后重试。",
    }
    assert UI["safe_label"]("名字\u202e.txt") is None


def test_checks_private_socket_ownership_and_rejects_symlink(tmp_path):
    private = tmp_path / "runtime"
    private.mkdir(mode=0o700)
    UI["verify_private"](private, 0o700, stat.S_ISDIR)
    fake = tmp_path / "fake"
    fake.symlink_to(private)
    with pytest.raises(UI["AccountError"], match="权限"):
        UI["verify_private"](fake, 0o700, stat.S_ISDIR)
    os.chmod(private, 0o755)
    with pytest.raises(UI["AccountError"], match="权限"):
        UI["verify_private"](private, 0o700, stat.S_ISDIR)


def test_poll_respects_slow_down_cancellation_and_monotonic_expiry():
    class ClockEvent:
        def __init__(self):
            self.now, self.waits, self.cancel_after = 0, [], None

        def wait(self, delay):
            self.waits.append(delay)
            self.now += delay
            return self.is_set()

        def is_set(self):
            return self.cancel_after is not None and self.now >= self.cancel_after

    proof = UI["login_proof"](VALID)
    states = iter(["pending", "slow_down", "approved"])

    def broker(method, route, payload, **_):
        assert (method, route, payload) == ("POST", "/login/poll", {"deviceCode": "synthetic_device"})
        return {"status": next(states)}

    e = ClockEvent()
    assert UI["poll"](broker, proof, 60, e, clock=lambda: e.now) == "approved"
    assert e.waits == [3, 3, 6]
    e = ClockEvent()
    assert UI["poll"](broker, proof, 1, e, clock=lambda: e.now) == "expired"
    assert e.waits == [1]
    e = ClockEvent()
    e.cancel_after = 2
    assert UI["poll"](broker, proof, 60, e, clock=lambda: e.now) == "cancelled"


def test_mutations_and_broker_status_are_allowlisted():
    with pytest.raises(UI["AccountError"], match="不支持"):
        UI["request"]("POST", "/v1/chat/completions")
    with pytest.raises(UI["AccountError"], match="不支持"):
        UI["request"]("GET", "/account?refresh=1")


def test_settings_and_module_install_the_same_papyrus_independent_launcher():
    settings = (ROOT / "assets" / "ming-settings.py").read_text()
    module = (ROOT / "modules" / "09_ai_services.sh").read_text()
    assert 'SCA_ACCOUNT_MANAGER = "/usr/local/bin/ming-sca-account"' in settings
    assert '[SCA_ACCOUNT_MANAGER, "--status"]' in settings
    assert '[SCA_ACCOUNT_MANAGER], Gio.SubprocessFlags.NONE' in settings
    assert "/usr/bin/papyrus-sca-account" not in settings
    assert 'ming-ai/sca-account-ui" /usr/local/bin/ming-sca-account' in module
    assert "gir1.2-gtk-4.0" in module and "gnome-keyring" in module
