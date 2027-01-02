"""Only request a local recovery prompt. No credential entry in the greeter."""
import os
from pathlib import Path
import pwd
import tempfile


def request(online=False):
    user = pwd.getpwnam("lightdm")
    home = Path(user.pw_dir)
    if (os.getuid() != os.geteuid() or user.pw_uid != os.getuid()
            or home.resolve(strict=True) != home or home.stat().st_uid != user.pw_uid):
        raise ValueError()
    with tempfile.NamedTemporaryFile(dir=home, delete=False) as f:
        f.write(b"recover-online\n" if online else b"recover\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, home/".ming-recovery-request")


def supported(username):
    import json
    import stat
    try:
        receipt = Path("/home/.ming-first-run/installation.json")
        user = pwd.getpwnam(username)
        st = receipt.lstat()
        if (username != "ming" or user.pw_uid != 1000 or user.pw_dir != "/home/ming"
                or not os.path.ismount("/home") or not stat.S_ISREG(st.st_mode)
                or st.st_uid != 0 or st.st_mode & 0o022 or st.st_size > 4096
                or receipt.resolve(strict=True) != receipt):
            return False
        owner = json.loads(receipt.read_bytes())
        return (owner["uid"] == 1000 and owner["gid"] == user.pw_gid
                and owner["profile_inode"] == Path(user.pw_dir).stat().st_ino)
    except (KeyError, ValueError, TypeError, OSError):
        return False


def add_recovery(view):
    from gi.repository import Gtk, GLib
    if not Path("/usr/libexec/ming-owner-access").is_file() or Path("/run/live/medium").is_mount():
        return
    def start(_button, online=False):
        try:
            if supported(view.auth.user) and view._can("restart"):
                request(online)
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
        # Public pin is only installed after the site and root path qualify.
        if (Path("/etc/ming-update/scallion-recovery-pin.json").is_file()
                and Path("/usr/libexec/ming-scallion-recovery-root").is_file()):
            online = Gtk.Button(label="使用已绑定的 Scallion 账户")
            online.connect("clicked", start, True)
            online.set_sensitive(view._can("restart"))
            view.chooser.append(online)
            info.set_text("请先保存其他会话中的工作。使用本机离线恢复码，或先前绑定的 Scallion 账户在另一台设备进行密码找回。没有绑定仍只能使用离线恢复码。")
        back = Gtk.Button(label="返回登录")
        back.connect("clicked", lambda _b: view.back())
        view.chooser.append(back)
        back.grab_focus()
    info = Gtk.Label(wrap=True, xalign=0, max_width_chars=23)
    button = Gtk.Button(label="忘记密码")
    button.add_css_class("switch")
    button.connect("clicked", show)
    view.recovery_box.append(button)
    view.recovery_box.set_visible(False)
    view.update_recovery_visibility = lambda user: view.recovery_box.set_visible(supported(user))
