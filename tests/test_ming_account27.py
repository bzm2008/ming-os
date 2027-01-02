"""Ming account presentation, legacy entry point and native GTK integration.

Only synthetic display data is used. The GTK test can save a window-only
screenshot under Xvfb using MING_ACCOUNT_SCREENSHOT=/absolute/path.png.
"""

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "assets"))
sys.path.insert(0, str(ROOT / "apps/papyrus"))
try:
    import ming_sca_settings as client
    from workbench import sca as papyrus
finally:
    del sys.path[:2]


def test_display_projection_does_not_display_provider_internals(monkeypatch):
    response = {"loggedIn": True, "username": "测试用户", "token": "private", "mode": "paid",
                "plan": {"name": "Pro", "private": "private"},
                "models": [{"id": "auto"}, {"available": False}],
                "usage": {"currency": "CNY", "used": 2.5, "balance": 0, "limit": 2.5},
                "autoFree": {"remaining": 0}, "error": "offline"}
    monkeypatch.setattr(client, "_request", lambda *args, **kwargs: response)
    profile = client.profile()
    assert profile["subscription"] == "Pro · 付费 · 可选模型 1 个"
    assert profile["usage"] == "上次获取的额度 · 套餐预算剩余 ¥0 · 套餐已用 ¥2.5 · 套餐预算上限 ¥2.5 · 套餐内 Auto 剩余 0 次"
    assert "private" not in str(profile)
    response.update(loggedIn=False, error="expired")
    assert client.profile() == {"loggedIn": False, "username": None, "error": "expired"}
    assert client.usage_text({"usage": {"remaining": True, "used": float("inf")}}) == "服务暂未提供额度信息"


def test_system_account_uses_only_authoritative_entitlement_for_display():
    free = client.usage_text({"mode": "free", "usage": {"remaining": 0, "used": 2, "limit": 2},
                              "autoFree": {"remaining": 0}})
    assert free == "Free 剩余 0 次 · 本月已用 2 次 · 月度上限 2 次"
    paid = client.usage_text({"mode": "paid", "usage": {"currency": "CNY", "balance": 0},
                              "autoFree": {"remaining": 1}})
    assert paid == "套餐预算剩余 ¥0 · 套餐内 Auto 剩余 1 次"
    payg = client.usage_text({"mode": "payg", "usage": {"currency": "CNY", "balance": 20}})
    assert payg == "当前账户只有按量余额；系统聊天不会使用这笔余额。"
    assert client.usage_text({"mode": "free", "usage": {"currency": "CNY", "balance": 123}}) == "服务暂未提供额度信息"
    assert client.usage_text({"usage": {"currency": "CNY", "balance": 123}}) == "服务暂未提供额度信息"


def test_legacy_launcher_and_papyrus_preview(monkeypatch, tmp_path):
    settings = tmp_path / "ming-settings"
    module = tmp_path / "ming_sca_settings.py"
    monkeypatch.setattr(papyrus, "SETTINGS", settings)
    monkeypatch.setattr(papyrus, "ACCOUNT_MODULE", module)
    calls = []
    monkeypatch.setattr(papyrus.subprocess, "Popen", calls.append)
    assert not papyrus.shared_settings()
    settings.touch()
    module.touch()
    assert papyrus.shared_settings()
    papyrus.open_settings()
    assert calls == [[str(settings), "--page", "account"]]
    assert "NoDisplay=true" in (ROOT / "apps/papyrus/papyrus-sca-account.desktop").read_text()
    messages = [("user", str(i)) for i in range(10)]
    preview = papyrus.chat_payload("你好", history=messages)
    assert len(preview["messages"]) == 10 and "attached_draft" not in str(preview)

    def transport(method, path, payload):
        assert (method, path) == ("POST", "/v1/chat/completions") and payload == preview
        return {"choices": [{"message": {"content": '{"action":"reply","reply":"收到"}'}}]}

    assert papyrus.decide("你好", history=messages, transport=transport)["reply"] == "收到"


@pytest.mark.skipif(not os.environ.get("DISPLAY") or not importlib.util.find_spec("gi"),
                    reason="requires GTK4, libadwaita and X11, e.g. xvfb-run")
def test_account_page_with_synthetic_service(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    spec = importlib.util.spec_from_file_location("settings_account_test", ROOT / "assets/ming-settings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.Adw.init()
    if not hasattr(module.Adw, "NavigationSplitView"):
        pytest.skip("libadwaita 1.4+ required")
    app = module.Adw.Application(application_id="os.ming.Tests.Account", flags=module.Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    module.USER = "ming"
    module.MingSettings.sca_client = lambda _self: client
    module.run_task_async = lambda task, done: done(task(), None)
    events = []
    preferences = {name: True for name in client.SERVICES}
    preferences["ming-tea.im"] = False
    session = {"loggedIn": True, "revision": "a" * 64, "username": "演示账户"}

    def fake_request(method, path, payload=None, **_kwargs):
        events.append((method, path))
        if path == "/preferences":
            if method == "POST":
                preferences[payload["capability"]] = payload["allowed"]
            return {"capabilities": dict(preferences)}
        if path == "/account-state":
            return session.copy()
        if path in ("/account", "/account?refresh=1"):
            return {**session, "plan": {"name": "Pro"}, "mode": "paid", "models": [{"id": "auto"}],
                    "usage": {"currency": "CNY", "used": 5.2, "balance": 14.8, "limit": 20}}
        pytest.fail("unexpected service call")

    def pump():
        loop = module.GLib.MainLoop()
        module.GLib.timeout_add(320, loop.quit)
        loop.run()

    def widgets(widget):
        yield widget
        child = widget.get_first_child()
        while child is not None:
            yield from widgets(child)
            child = child.get_next_sibling()

    monkeypatch.setattr(client, "_request", fake_request)
    window = module.MingSettings(app, "account")
    try:
        window.present()
        pump()
        assert window.content_stack.get_visible_child_name() == module.PAGE_ALIASES["账户"] == "Ming 账户"
        elements = list(widgets(window))
        rows = {}
        for item in elements:
            if isinstance(item,module.Adw.PreferencesRow):
                # ExpanderRow contains an internal ActionRow with the same title.
                rows.setdefault(item.get_title(),item)
        assert rows["登录状态"].get_subtitle() == "演示账户 · 服务可用"
        assert "¥14.8" in rows["订阅与共享额度"].get_subtitle()
        rows["应用与云服务"].set_expanded(True)
        pump()
        row = rows[client.SERVICES["papyrus.chat"][0]]
        assert row.get_active()
        row.set_active(False)
        assert not preferences["papyrus.chat"] and events.count(("POST", "/preferences")) == 1
        pump()
        screenshot = os.environ.get("MING_ACCOUNT_SCREENSHOT")
        if screenshot:
            assert Path(screenshot).is_absolute() and shutil.which("import")
            module.gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11
            xid = GdkX11.X11Surface.get_xid(window.get_surface())
            subprocess.run(["import", "-window", str(xid), screenshot], check=True, timeout=8)
        refresh = next(item for item in elements if isinstance(item, module.Gtk.Button) and item.get_label() == "刷新")
        session.update(loggedIn=False, error="keyring")
        refresh.emit("clicked")
        assert "密钥环" in rows["登录状态"].get_subtitle()
        assert not rows["订阅与共享额度"].get_visible()
    finally:
        window.close()
        window.destroy()
