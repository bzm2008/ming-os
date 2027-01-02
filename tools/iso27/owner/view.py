#!/usr/bin/python3 -IB
"""Unprivileged local first-boot prompt. No session or account operations."""
import ctypes
import json
import runpy
import os
from pathlib import Path
import pwd
import secrets
import stat
import sys

STYLE = b"""
window { background: linear-gradient(145deg, #e2f5ed, #e6eff7); color: #183832; }
.owner-card { background: #ffffff; border: 1px solid #cfdfd9; border-radius: 20px; padding: 26px 32px; }
.owner-brand { color: #087358; font-weight: 600; font-size: 15px; }
.owner-title { font-weight: 700; font-size: 26px; }
.owner-hint { color: #496962; font-size: 14px; }
.owner-warning { color: #a33d13; font-size: 14px; }
passwordentry { min-height: 40px; border: 1px solid #a9c3bb; border-radius: 10px; padding: 0 12px; }
passwordentry:focus-within { border: 2px solid #087358; }
button { background: #087358; color: white; min-height: 36px; border-radius: 10px; }
.owner-code { font-family: monospace; font-size: 22px; font-weight: 600; color: #07584b; }
button.secondary { color: #155f51; background: #ebf6f2; }
button:focus-visible { outline: 2px solid #163c32; outline-offset: 2px; }
"""


def validate(one, two):
    if not (8 <= len(one) <= 127 and one.strip() and all(c.isprintable() for c in one)):
        return "请输入 8 至 127 个可见字符。"
    if one != two:
        return "两次密码不一致，请重新输入。"
    return ""


def focus_window(window):
    # There is no window manager or desktop session on this private display.
    x = ctypes.CDLL("libX11.so.6")
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    display = x.XOpenDisplay(None)
    if not display:
        raise RuntimeError()
    try:
        x.XSetInputFocus(display, window.get_surface().get_xid(), 2, 0)
        x.XSync(display, 0)
    finally:
        x.XCloseDisplay(display)


def show(mode="first"):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gdk, GdkX11, GLib, Gtk
    # Same root-installed GTK controls as the greeter. No input service,
    # session bus or virtual keyboard process on this private display.
    sys.path.insert(0, "/usr/lib/ming-os/lightdm27")
    from touch27 import keyboard
    Gtk.init()
    loop = GLib.MainLoop()
    display = Gdk.Display.get_default()
    if not isinstance(display, GdkX11.X11Display):
        raise RuntimeError()
    bounds = display.get_monitors().get_item(0).get_geometry()
    provider = Gtk.CssProvider()
    provider.load_from_data(STYLE)
    Gtk.StyleContext.add_provider_for_display(display, provider, 650)
    window = Gtk.Window(title="设置本机密码", decorated=False)
    window.set_default_size(bounds.width, bounds.height)
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                    halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    panel.add_css_class("owner-card")
    panel.set_size_request(min(400, max(264, bounds.width-102)), -1)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_child(panel)
    window.set_child(scroll)

    def label(text, kind):
        view = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=32)
        view.add_css_class(kind)
        panel.append(view)
        return view

    finished = False
    def finish(payload):
        nonlocal finished
        if not finished:
            finished = os.write(1, payload) == len(payload)
        loop.quit()

    def add_button(caption, invoke, secondary=False):
        btn = Gtk.Button(label=caption)
        if secondary:
            btn.add_css_class("secondary")
        btn.connect("clicked", lambda *_: invoke())
        panel.append(btn)
        return btn

    def clear():
        while panel.get_first_child():
            panel.remove(panel.get_first_child())

    def show_code(payload, digits):
        clear()
        label("请保存离线恢复码", "owner-title")
        label("请抄写到安全的地方。忘记本机密码时可以使用一次。请勿分享，也不要只存放在这台电脑上。", "owner-hint")
        for offset in (0, 20):
            line = " ".join(digits[i:i+4] for i in range(offset, offset+20, 4))
            label(line, "owner-code")
        label("这不是磁盘解密密钥。修改本机密码后请重新生成。", "owner-hint")
        add_button("我已保存", lambda: finish(payload)).grab_focus()

    def confirm_skip():
        clear()
        label("暂不设置密码", "owner-title")
        label("任何能接触这台电脑的人都能查看你的资料、唤醒屏幕或设置首个密码。请仅在自己保管的设备上使用。", "owner-warning")
        label("系统升级与管理操作需要本机密码。稍后可在设置的「Ming 账户」中启用。", "owner-hint")
        add_button("返回设置密码", form).grab_focus()
        add_button("继续进入桌面", lambda: finish(b"DEFER-2702\n"), True)

    def form():
        clear()
        label("Ming OS  ·  设备拥有者", "owner-brand")
        if mode in ("missing", "invalid"):
            label("未启用离线恢复" if mode == "missing" else "恢复码无效或已使用", "owner-title")
            label("本机密码没有改变。如有其他已授权管理员，请联系对方。请勿格式化存有个人资料的磁盘。", "owner-hint")
            return add_button("返回登录", lambda: finish(b"CANCEL-2702\n"))
        if mode == "scallion-unavailable":
            label("账户恢复暂不可用", "owner-title")
            label("没有修改本机密码。请返回登录并使用先前保存的离线恢复码，或重新发起账户恢复。", "owner-hint")
            return add_button("返回登录",lambda:finish(b"CANCEL-2702\n"))
        if mode == "scallion-confirm":
            data=json.loads((Path.home()/".ming-scallion-link").read_text())
            if data.get("purpose") not in ("show","reset"):
                raise ValueError()
            protocol=runpy.run_path("/usr/libexec/ming-scallion-recovery-client")
            url=protocol["approval_url"](data["device"],data["nonce"])
            label("确认重设密码" if data["purpose"]=="reset" else "Scallion 账户恢复","owner-title")
            label("使用另一台设备扫描二维码，在官方 Scallion 页面重新认证并确认本次用途。设备 "+data["device_suffix"]+"，90 秒内有效。","owner-hint")
            import qrcode
            path=Path.home()/"recovery-qr.png"
            qrcode.make(url).save(path)
            picture=Gtk.Picture.new_for_filename(str(path))
            picture.set_size_request(220,220)
            panel.append(picture)
            button=add_button("已在另一台设备确认，继续",lambda:finish(b"APPROVE-2703\n"))
            add_button("取消并返回登录",lambda:finish(b"CANCEL-2702\n"),True)
            return button
        recovery = mode == "recover"
        online_password = mode == "scallion-password"
        label("重设本机密码" if recovery or online_password else "设置本机密码", "owner-title")
        label("输入先前为这台设备保存的 40 位恢复码。原密码将失效，磁盘加密密钥不会改变。" if recovery else
              "登录和解锁这台设备时使用。密码至少 8 位，设置后请再登录一次。", "owner-hint")
        fields = []
        captions = ("离线恢复码", "新密码", "再次输入密码") if recovery else (("新密码", "再次输入密码") if online_password else ("输入本机密码", "再次输入密码"))
        for title in captions:
            field = Gtk.PasswordEntry()
            field.set_property("placeholder-text", title)
            field.set_show_peek_icon(True)
            field.set_hexpand(True)
            field.update_property([Gtk.AccessibleProperty.LABEL], [title])
            line = Gtk.Box(spacing=6)
            line.append(field)
            line.append(keyboard(field))
            panel.append(line)
            fields.append(field)
        create = Gtk.CheckButton(label="创建离线恢复码")
        create.set_visible(not recovery and not online_password)
        panel.append(create)
        note = label("离线恢复不会重置云账户、钥匙串或磁盘密码。" if recovery else
                     "无需联网。建议保存一份恢复码，忘记本机密码时可用。", "owner-hint")

        def submit(*_):
            one, two = [field.get_text() for field in fields[-2:]]
            error = validate(one, two)
            digits = fields[0].get_text().replace(" ", "").replace("-", "") if recovery else ""
            if recovery and (len(digits) != 40 or not digits.isascii() or not digits.isdigit()):
                error = "请输入有效的 40 位数字恢复码。"
            for field in fields:
                field.set_text("")
            if error:
                note.add_css_class("owner-warning")
                note.set_text(error)
                fields[0].grab_focus()
                return
            if not recovery and not online_password and create.get_active():
                digits = "%040d" % secrets.randbelow(10**40)
            payload = ("OWNER-2702\n" + digits + "\n" + one+"\n"+two+"\n").encode("utf-8")
            if digits and not recovery:
                show_code(payload, digits)
            else:
                finish(payload)
        for index in range(len(fields)-1):
            fields[index].connect("activate", lambda _, i=index: fields[i+1].grab_focus())
        fields[-1].connect("activate", submit)
        add_button("继续验证" if online_password else ("重设密码" if recovery else "完成设置"), submit)
        if not recovery and not online_password:
            add_button("以后再说", confirm_skip, True)
        else:
            add_button("返回登录", lambda: finish(b"CANCEL-2702\n"), True)
        fields[0].grab_focus()
        return fields[0]

    first = form()
    def focus():
        focus_window(window)
        first.grab_focus()
        return False

    window.connect("close-request", lambda *_: True)
    window.set_focus(first)
    window.present()
    GLib.idle_add(focus)
    loop.run()
    window.destroy()
    return 0 if finished else 1


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("first", "enroll", "recover", "missing", "invalid",
            "scallion-confirm","scallion-password","scallion-unavailable"):
        return 1
    mode = sys.argv[1]
    if not (sys.flags.isolated and 0 < os.getuid() == os.geteuid() < 1000
            and pwd.getpwuid(os.getuid()).pw_name == ("ming-setup" if mode == "first" else "ming-recover")
            and os.getenv("DISPLAY") == ":71" and os.getenv("XDG_SEAT") == "seat0"
            and Path("/sys/class/tty/tty0/active").read_text().strip() == "tty7"
            and stat.S_ISFIFO(os.fstat(1).st_mode)):
        return 1
    return show(mode)


if __name__ == "__main__":
    raise SystemExit(main())
