"""Only empty GTK controls in private Xvfb. Never import LightDM, use PAM or enter any data."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import traceback
from types import SimpleNamespace
from unittest.mock import Mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
GREETER = ROOT / "desktop/greeter/lightdm27"
sys.path[:0] = [str(HERE), str(HERE.parent), str(ROOT / "tools/vm27"), str(GREETER)]
from check import guard, children
from PIL import Image
from Xlib import X
from Xlib.display import Display
import greeter_guard as guard_ui
import probe
from update_gui import ocr

OUT = Path("/proof/login-ui.json")


def frame():
    conn = Display()
    try:
        root = conn.screen().root
        assert (root.get_geometry().width, root.get_geometry().height) == probe.SIZE
        raw = root.get_image(0, 0, 1280, 800, X.ZPixmap, 0xffffffff)
        return Image.frombytes("RGB", probe.SIZE, raw.data, "raw", "BGRX")
    finally:
        conn.close()


def detect_action(im, label, rect=probe.CARD):
    # Share the actual guest controller's exact target recognition.
    for mode in (11, 6):
        point = probe.control(ocr(im, rect, "chi_sim", mode, 3, True), rect, label, 3)
        if point:
            return point
    if rect == probe.CARD:
        return probe.owner_button(im, label)


def verify_button(window, button, label, rect, diagnostic=None):
    assert button.get_mapped() and button.is_sensitive()
    im = frame()
    point = guard_ui.action(im, label, diagnostic) or detect_action(im, label, rect)
    ok, bounds = button.compute_bounds(window)
    valid = bool(point and ok and bounds.get_x() <= point[0] < bounds.get_x()+bounds.get_width()
                 and bounds.get_y() <= point[1] < bounds.get_y()+bounds.get_height())
    if diagnostic is not None:
        diagnostic.update(point_found=bool(point), in_target=valid)
        return valid
    assert valid


def login(result):
    from login27 import Login, Gtk, GLib
    import recovery27
    simulated = runpy.run_path(str(GREETER / "tests/native27.py"))
    pump = simulated["pump"]
    greeter = simulated["FakeGreeter"]()
    user = SimpleNamespace(get_name=lambda: "example", get_display_name=lambda: "设备拥有者",
                           get_language=lambda: "zh_CN.UTF-8")
    backend = SimpleNamespace(PromptType=SimpleNamespace(SECRET=1), get_language=lambda: None,
        UserList=SimpleNamespace(get_instance=lambda: SimpleNamespace(get_users=lambda: [user])),
        get_languages=lambda: [], get_can_restart=lambda: True, restart=Mock(return_value=True))
    # Only change eligibility in the mock backend. Never create an owner
    # receipt or request a real restart, even in the private namespace.
    recovery27.supported = lambda username: username == "example"
    recovery27.request = Mock()
    recovery27.Path = lambda path: SimpleNamespace(is_file=lambda: path == "/usr/libexec/ming-owner-access",
                                                   is_mount=lambda: False)
    Gtk.init()
    view = Login(backend, greeter)
    try:
        view.begin()
        pump()
        assert view.field.get_mapped() and view.auth.phase == "prompt"
        im = frame()
        before = guard_ui.blank(im)
        result["empty_card"] = bool(before)
        assert before and not guard_ui.rejected(im, before, {})
        # The callback consumes no credentials. An empty synthetic submit
        # reproduces the greeter's retry UI, including its asynchronous state.
        view.field.emit("activate")
        pump()
        assert greeter.calls == 1 and not greeter.session and view.auth.phase == "prompt"
        assert view.message.get_text() == "验证失败，请检查输入后重试。" and view.message.has_css_class("error")
        assert view.field.get_mapped() and isinstance(view.field, Gtk.PasswordEntry)
        result["rejection_ui"] = True
        result["denial"] = {}
        im = frame()
        result["detected_denial"] = guard_ui.rejected(im, before, result["denial"])
        result["old_combined_ocr"] = any(
            probe.initial_owner.valid_greeter(t) and "验证失败" in t
            for t in (ocr(im, probe.CARD, "chi_sim+eng", 11, 2), ocr(im, probe.CARD, "chi_sim", 6, 2)))
        view.notify("无法验证此账户，请重试或切换用户。", True)
        pump()
        assert not guard_ui.rejected(frame(), before, {})
        result["other_error_rejected"] = True
        view.notify("欢迎回来")
        pump()
        forgot = view.recovery_box.get_first_child()
        result["forgot_button"] = verify_button(view.window, forgot, "忘记密码", (390, 300, 890, 715),
                                                result.setdefault("forgot", {}))
        forgot.emit("clicked")
        pump()
        im = frame()
        result["chooser"] = any("忘记密码" in text and ("离线恢复码" in text or "恢复码不能解密磁盘" in text)
                                for text in (ocr(im, probe.CARD, "chi_sim+eng", 11, 2),
                                             ocr(im, probe.CARD, "chi_sim", 6, 2)))
        proceed, = [w for w in children(view.chooser)
                    if isinstance(w, Gtk.Button) and w.get_label() == "重启并恢复"]
        result["recovery_button"] = verify_button(view.window, proceed, "重启并恢复", (390, 130, 890, 715),
                                                  result.setdefault("proceed", {}))
        proceed.emit("clicked")
        recovery27.request.assert_called_once_with()
        backend.restart.assert_called_once_with()
        result["intercepted_once"] = True
    finally:
        GLib.source_remove(view.indicator_timer)
        view.window.destroy()


def owner(mode):
    from login27 import Gtk, GLib
    surface = runpy.run_path("tools/iso27/owner/view.py")

    def inspect():
        try:
            window, = [w for w in Gtk.Window.list_toplevels() if w.get_mapped()]
            fields = [w for w in children(window) if isinstance(w, Gtk.PasswordEntry) and w.get_mapped()]
            im = frame()
            if mode == "enroll":
                assert len(fields) == 2
                button, = [w for w in children(window) if isinstance(w, Gtk.CheckButton)]
                assert not button.get_active()
                verify_button(window, button, "创建离线恢复码", probe.CARD)
                button.activate()
                assert button.get_active()
            elif mode == "recover":
                assert len(fields) == 3
                assert any(all(phrase in text for phrase in ("重设本机密码", "离线恢复码", "新密码", "再次输入密码"))
                           for text in (ocr(im, probe.CARD, "chi_sim+eng", 11, 2), ocr(im, probe.CARD, "chi_sim", 6, 2)))
            else:
                assert not fields
                button, = [w for w in children(window) if isinstance(w, Gtk.Button)]
                verify_button(window, button, "返回登录", probe.CARD)
            os._exit(0)
        except Exception:
            os._exit(1)

    GLib.timeout_add(750, inspect)
    surface["show"](mode)
    raise RuntimeError("unexpected form completion")


def main():
    report = dict(passed=False, synthetic=True, vm=False, pam=False, controls={})
    try:
        for mode in ("enroll", "recover", "invalid", "missing"):
            child = subprocess.run([sys.executable, "-IB", __file__, mode], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
            report["controls"][mode] = child.returncode == 0
            OUT.write_text(json.dumps(report, indent=2))
        login(report)
        report["passed"] = all(report["controls"].values()) and all(report[k] for k in (
            "detected_denial", "forgot_button", "chooser", "recovery_button", "intercepted_once"))
    except Exception as exc:
        report["lines"] = [f.lineno for f in traceback.extract_tb(exc.__traceback__)[-5:]]
    OUT.write_text(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    guard()
    if len(sys.argv) == 2:
        assert sys.argv[1] in ("enroll", "recover", "invalid", "missing")
        owner(sys.argv[1])
    else:
        raise SystemExit(main())
