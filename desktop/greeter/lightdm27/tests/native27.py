#!/usr/bin/env python3
"""Exercise GTK widgets on Xvfb without importing LightDM or touching a live seat."""

import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from login27 import Login, Gtk, Gdk, GLib


class FakeGreeter:
    def __init__(self):
        self.handlers = {}
        self.active = False
        self.selected = None
        self.session = []
        self.authorized = False
        self.calls = 0

    def connect(self, name, callback):
        self.handlers[name] = callback

    def get_hide_users_hint(self):
        return False

    def get_show_manual_login_hint(self):
        return True

    def get_select_user_hint(self):
        return "example"

    def get_in_authentication(self):
        return self.active

    def get_authentication_user(self):
        return self.selected

    def authenticate(self, username):
        self.selected = username
        self.active = True
        self.authorized = False
        self.handlers["show-prompt"](self, "Password:", 1)
        return True

    def respond(self, value):
        # Input is synthetic. Do not compare it, keep it or print it.
        self.calls += 1
        self.active = False
        self.authorized = self.calls == 2
        self.handlers["authentication-complete"](self)
        return True

    def get_is_authenticated(self):
        return self.authorized

    def cancel_authentication(self):
        self.active = False
        self.handlers["authentication-complete"](self)
        return True

    def set_language(self, code):
        self.language = code
        return True

    def start_session_sync(self, name):
        self.session.append(name)
        return True


def pump():
    loop = GLib.MainLoop()
    GLib.timeout_add(300, loop.quit)
    loop.run()


def capture(name):
    pump()
    output = os.environ.get("MING_UI_EVIDENCE_DIR")
    if output:
        target = Path(output)
        target.mkdir(parents=True, exist_ok=True)
        subprocess.run(["import", "-window", "root", str(target / (name + ".png"))],
                       check=True, timeout=12)


def main():
    Gtk.init()
    greeter = FakeGreeter()
    user = SimpleNamespace(get_name=lambda: "example", get_display_name=lambda: "小明",
                           get_language=lambda: "zh_CN.UTF-8")
    language = SimpleNamespace(get_name=lambda: "简体中文", get_code=lambda: "zh_CN.UTF-8")
    power = Mock(return_value=True)
    backend = SimpleNamespace(
        PromptType=SimpleNamespace(SECRET=1),
        UserList=SimpleNamespace(get_instance=lambda: SimpleNamespace(get_users=lambda: [user])),
        get_language=lambda: language, get_languages=lambda: [language],
        get_can_shutdown=lambda: True, get_can_restart=lambda: True, get_can_suspend=lambda: False,
        shutdown=power, restart=power, suspend=power)
    view = Login(backend, greeter)
    view.begin()
    try:
        capture("login")
        assert view.field.get_mapped() and isinstance(view.field, Gtk.PasswordEntry)
        assert view.stack.get_height() < view.window.get_height()
        view.field.set_text("mock-input")
        view._key(None, Gdk.KEY_F2, None, None)
        view.manual.set_text("example")
        view.manual.emit("activate")
        pump()
        assert view.field.get_text() == "" and view.input_box.get_sensitive()
        assert view.auth.phase == "prompt" and greeter.calls == 0
        view.field.set_text("mock-input")
        view.field.emit("activate")
        capture("login-error")
        assert not greeter.session and view.field.get_text() == ""
        assert view.message.has_css_class("error")
        view._key(None, Gdk.KEY_F2, None, None)
        view.manual.set_text("second")
        view.manual.emit("activate")
        assert greeter.selected == "second"
        view._key(None, Gdk.KEY_F3, None, None)
        view._set_language("zh_CN.UTF-8")
        view._key(None, Gdk.KEY_F4, None, None)
        view._confirm_power("shutdown")
        capture("login-power")
        power.assert_not_called()
        view._key(None, Gdk.KEY_Escape, None, None)
        view._execute_power()
        power.assert_not_called()
        view.field.set_text("mock-input")
        view.submit.emit("clicked")
        assert greeter.session == ["ming-session"]
        assert greeter.language == "zh_CN.UTF-8"
        print("login27 OK, simulated backend only")
    finally:
        GLib.source_remove(view.indicator_timer)
        view.window.destroy()


if __name__ == "__main__":
    main()
