"""Only request a local recovery prompt. No credential entry in the greeter."""
import os
from pathlib import Path
import pwd
import tempfile


def request():
    user = pwd.getpwnam("lightdm")
    home = Path(user.pw_dir)
    if (os.getuid() != os.geteuid() or user.pw_uid != os.getuid()
            or home.resolve(strict=True) != home or home.stat().st_uid != user.pw_uid):
        raise ValueError()
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as f:
        f.write(b"recover\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, home/".ming-recovery-request")


def add_recovery(view):
    from gi.repository import Gtk, GLib
    if not Path("/usr/libexec/ming-owner-access").is_file() or Path("/run/live/medium").is_mount():
        return
    def start(_):
        try:
            if view._can("restart"):
                request()
                if view.backend.restart():
                    return
        except (OSError, ValueError, KeyError, GLib.Error):
            pass
        info.set_text("无法打开本机恢复，请稍后重试。")

    def show(_):
        if not view._page("忘记密码"):
            return
        info.set_text("请先保存其他会话中的工作。重启后输入本机先前绑定的离线恢复码。"
                      "Scallion 登录不能重置本机密码，恢复码不能解密磁盘。")
        view.chooser.append(info)
        proceed = Gtk.Button(label="重启并恢复")
        proceed.connect("clicked", start)
        proceed.set_sensitive(view._can("restart"))
        view.chooser.append(proceed)
        back = Gtk.Button(label="返回登录")
        back.connect("clicked", lambda _b: view.back())
        view.chooser.append(back)
        back.grab_focus()
    info = Gtk.Label(wrap=True, xalign=0, max_width_chars=23)
    button = Gtk.Button(label="忘记密码")
    button.add_css_class("switch")
    button.connect("clicked", show)
    view.recovery_box.append(button)
