"""Ming 27 LightDM greeter for X11. The only installed backend is LightDM."""

from pathlib import Path
import sys

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

from conversation import Conversation
from touch27 import keyboard


ART = Path(__file__).resolve().with_name("art")
WALLPAPER = Path("/usr/share/backgrounds/ming/terrace.png")
POWER = {"suspend": "睡眠", "restart": "重启", "shutdown": "关机"}


def image(name, size):
    icon = Gtk.Image.new_from_file(str(ART / (name + ".svg")))
    icon.set_pixel_size(size)
    icon.set_valign(Gtk.Align.CENTER)
    return icon


def column(gap=0, **kwargs):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap, **kwargs)


def action(title, callback, glyph=None):
    row = Gtk.Box(spacing=9, halign=Gtk.Align.CENTER)
    if glyph:
        row.append(image(glyph, 20))
    row.append(Gtk.Label(label=title))
    widget = Gtk.Button(child=row)
    widget.connect("clicked", lambda _: callback())
    return widget


def short_label(value, css):
    label = Gtk.Label(label=value, ellipsize=3, max_width_chars=16)
    label.add_css_class(css)
    return label


def locale_title(code, fallback):
    lang = code.split(".")[0].lower()
    return {"zh_cn": "简体中文", "zh_tw": "繁體中文", "en_us": "English (US)",
            "en_gb": "English (UK)"}.get(lang, fallback or code)


def read_status():
    """Only display devices reported by the local kernel; no session commands."""
    items = []
    try:
        for net in Path("/sys/class/net").iterdir():
            if net.name != "lo" and (net / "operstate").read_text().strip() == "up":
                items.append(("wifi" if (net / "wireless").exists() else "ethernet-port", ""))
                break
    except OSError:
        pass
    try:
        for supply in Path("/sys/class/power_supply").iterdir():
            if (supply / "type").read_text().strip() != "Battery":
                continue
            charge = int((supply / "capacity").read_text())
            if 0 <= charge <= 100:
                items.append(("battery", "%d%%" % charge))
                break
    except (OSError, ValueError):
        pass
    return items


class Login:
    def __init__(self, backend, greeter):
        self.backend = backend
        self.greeter = greeter
        self.users = {}
        self.locales = {}
        self.pending_power = None
        self.field = None
        self.manual = None
        self.field_keyboard = None
        self.auth = Conversation(greeter, self, backend.PromptType.SECRET, (GLib.Error,),
                                 schedule=GLib.timeout_add)
        self.window = Gtk.Window(title="Ming OS 登录", decorated=False)
        self.window.connect("close-request", lambda *_: True)
        self.window.add_css_class("ming-login")
        screen = Gdk.Display.get_default()
        geo = screen.get_monitors().get_item(0).get_geometry()
        self.window.set_default_size(geo.width, geo.height)
        self.window.fullscreen()
        if geo.height < 670:
            self.window.add_css_class("compact")
        css = Gtk.CssProvider()
        css.load_from_path(str(ART / "login.css"))
        Gtk.StyleContext.add_provider_for_display(screen, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        stage = Gtk.Overlay()
        self.window.set_child(stage)
        try:
            # Downsample before scaling for a low-cost soft backdrop.
            blurred = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(WALLPAPER), 76, 50, True)
            bg = Gtk.Picture.new_for_pixbuf(blurred)
            bg.set_content_fit(Gtk.ContentFit.COVER)
        except GLib.Error:
            bg = Gtk.Box()
        stage.set_child(bg)
        veil = Gtk.Box()
        veil.add_css_class("veil")
        stage.add_overlay(veil)
        top = Gtk.Box(spacing=12, valign=Gtk.Align.START)
        top.add_css_class("top")
        top.append(image("app-mark", 39))
        top.append(Gtk.Label(label="Ming OS · 青岚流光", xalign=0, hexpand=True))
        self.indicators = Gtk.Box(spacing=10)
        self.indicators.add_css_class("indicators")
        self._status()
        self.indicator_timer = GLib.timeout_add_seconds(30, self._status)
        top.append(self.indicators)
        stage.add_overlay(top)
        self.stack = Gtk.Stack(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                               hhomogeneous=False, vhomogeneous=False)
        self.stack.add_css_class("panel")
        self.stack.set_margin_bottom(16)
        self.stack.set_size_request(min(416, geo.width - 32), -1)
        stage.add_overlay(self.stack)
        self._login_card()
        self.chooser = column(10)
        self.stack.add_named(self.chooser, "chooser")
        bottom = Gtk.Box(spacing=18, valign=Gtk.Align.END)
        bottom.add_css_class("bottom")
        self.language_label = short_label("系统语言", "language")
        language = Gtk.Box(spacing=9)
        language.append(image("keyboard", 21))
        language.append(self.language_label)
        language.append(image("chevron-down", 15))
        self.language_button = Gtk.Button(child=language)
        self.language_button.connect("clicked", lambda _: self.languages())
        bottom.append(self.language_button)
        bottom.append(Gtk.Box(hexpand=True))
        bottom.append(action("辅助功能", self.accessibility, "accessibility"))
        bottom.append(action("电源", self.power, "power"))
        stage.add_overlay(bottom)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.window.add_controller(keys)

    def _status(self):
        while self.indicators.get_first_child():
            self.indicators.remove(self.indicators.get_first_child())
        for glyph, detail in read_status():
            self.indicators.append(image(glyph, 23))
            if detail:
                self.indicators.append(Gtk.Label(label=detail))
        return True

    def _login_card(self):
        box = column()
        self.stack.add_named(box, "login")
        # 保持头像和输入区的外部尺寸。边框在父容器，圆角同时裁掉图像四角。
        face = Gtk.Box(halign=Gtk.Align.CENTER)
        face.set_overflow(Gtk.Overflow.HIDDEN)
        face.add_css_class("face")
        face.append(image("avatar", 105))
        box.append(face)
        self.name = short_label("Ming OS", "username")
        self.name.set_max_width_chars(11)
        box.append(self.name)
        self.message = Gtk.Label(label="欢迎回来", wrap=True, max_width_chars=23,
                                 justify=Gtk.Justification.CENTER)
        self.message.add_css_class("message")
        box.append(self.message)
        self.input_box = Gtk.Box(spacing=8)
        self.input_box.add_css_class("input")
        self.input_box.append(image("lock-keyhole", 19))
        self.submit = Gtk.Button(child=image("arrow-right", 21), valign=Gtk.Align.CENTER)
        self.submit.add_css_class("submit")
        self.submit.update_property([Gtk.AccessibleProperty.LABEL], ["登录"])
        self.submit.connect("clicked", lambda _: self.auth.submit())
        self.input_box.append(self.submit)
        box.append(self.input_box)
        self.scan = action("指纹登录", self.auth.use_fingerprint)
        self.scan.add_css_class("switch")
        self.scan.set_visible(False)
        box.append(self.scan)
        self.switch = action("切换用户", self.choose_user, "users-round")
        self.switch.add_css_class("switch")
        box.append(self.switch)
        self.help_button = action("登录帮助", self.login_help, "circle-alert")
        self.help_button.add_css_class("switch")
        self.help_button.set_visible(False)
        box.append(self.help_button)
        self.recovery_box = Gtk.Box(halign=Gtk.Align.CENTER)
        box.append(self.recovery_box)
        if Path(__file__).with_name("recovery27.py").is_file():
            from recovery27 import add_recovery
            add_recovery(self)

    def fingerprint(self, label):
        self.scan.set_visible(bool(label))
        if label:
            self.scan.get_child().get_last_child().set_text(label)

    def login_help(self):
        if not self._page("登录帮助"):
            return
        for message in ("无需联网。请使用你设置的本机密码，Scallion 账户与本机登录分开。",
                        "忘记密码时可使用其他已授权的本机账户恢复，或使用可信恢复介质。请先保护个人资料。"):
            self.chooser.append(Gtk.Label(label=message, wrap=True, xalign=0, max_width_chars=23))
        if self.manual_allowed:
            self.chooser.append(action("使用其他账户 · F2", self.choose_user, "users-round"))
        back = action("返回登录", self.back)
        self.chooser.append(back)
        back.grab_focus()

    def begin(self):
        self.window.present()
        if not self.greeter.get_hide_users_hint():
            for user in self.backend.UserList.get_instance().get_users():
                username = user.get_name()
                if username:
                    self.users[username] = user
        self.manual_allowed = not self.users or self.greeter.get_show_manual_login_hint()
        # The sole local owner can sign in directly. The existing F2 path
        # is still available for a different valid account and for recovery.
        self.switch.set_visible(len(self.users) != 1)
        self.help_button.set_visible(len(self.users) == 1)
        if len(self.users) == 1:
            self.name.set_tooltip_text("按 F2 使用其他本机账户登录")
        for lang in self.backend.get_languages() or ():
            if lang.get_code():
                self.locales[lang.get_code()] = locale_title(lang.get_code(), lang.get_name())
        self.language_button.set_sensitive(bool(self.locales))
        selected = self.greeter.get_select_user_hint()
        if self.users:
            self.auth.select(selected if selected in self.users else next(iter(self.users)))
        else:
            self.choose_user()

    def _key(self, _controller, key, _code, _mods):
        if self.auth.phase == "starting":
            return False
        if key == Gdk.KEY_Escape and self.auth.method == "fingerprint":
            self.auth.cancel_scan()
            return True
        handlers = {Gdk.KEY_F2: self.choose_user, Gdk.KEY_F3: self.languages,
                    Gdk.KEY_F4: self.power, Gdk.KEY_F6: self.accessibility,
                    Gdk.KEY_Escape: self.back}
        if key not in handlers:
            return False
        handlers[key]()
        return True

    def select_user(self, username):
        if getattr(self, "update_recovery_visibility", None):
            self.update_recovery_visibility(username)
        user = self.users.get(username)
        self.name.set_text((user.get_display_name() if user else "") or username)
        code = user.get_language() if user else None
        current = self.backend.get_language()
        default = code or (current.get_code() if current else "")
        self.language_label.set_text(self.locales.get(self.auth.language,
                                     locale_title(default, "系统语言")))
        if self.stack.get_visible_child_name() != "chooser":
            self.stack.set_visible_child_name("login")

    def take_response(self):
        answer = self.field.get_text()
        self.clear()
        return answer

    def clear(self):
        if self.field:
            self.field.set_text("")

    def notify(self, message, error=False):
        self.message.set_text(message)
        (self.message.add_css_class if error else self.message.remove_css_class)("error")

    def busy(self, note):
        self.input_box.set_sensitive(False)
        self.notify(note)

    def retry(self):
        if self.field:
            self.input_box.remove(self.field_keyboard)
            self.field_keyboard = None
            self.input_box.remove(self.field)
            self.field = None
        self.input_box.set_sensitive(True)
        self.submit.grab_focus()

    def prompt(self, prompt, secret):
        self.retry()
        self.field = Gtk.PasswordEntry() if secret else Gtk.Entry()
        if secret:
            self.field.set_show_peek_icon(True)
        hint = (prompt or "").strip()
        if secret and hint.casefold().strip(" :：") in ("password", "密码", "口令", ""):
            hint = "输入登录密码"
        self.field.set_property("placeholder-text", hint or "请输入验证信息")
        self.field.set_hexpand(True)
        self.field.connect("activate", lambda _: self.auth.submit())
        self.input_box.insert_child_after(self.field, self.input_box.get_first_child())
        self.field_keyboard = keyboard(self.field)
        self.input_box.insert_child_after(self.field_keyboard, self.field)
        self.notify("欢迎回来")
        if self.stack.get_visible_child_name() == "login":
            self.field.grab_focus()

    def _page(self, title):
        self.auth.cancel_scan()
        if self.auth.phase == "starting":
            return False
        self.clear()
        self.pending_power = None
        self.manual = None
        while self.chooser.get_first_child():
            self.chooser.remove(self.chooser.get_first_child())
        self.chooser.append(short_label(title, "title"))
        self.stack.set_visible_child_name("chooser")
        return True

    def _list(self, choices, select):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_max_content_height(210)
        scroll.set_propagate_natural_height(True)
        items = column(5)
        for key, title in choices:
            row = Gtk.Button(child=short_label(title, "option"))
            row.connect("clicked", lambda _, k=key: select(k))
            items.append(row)
        scroll.set_child(items)
        self.chooser.append(scroll)
        return items.get_first_child()

    def choose_user(self):
        if not self._page("选择登录账户"):
            return
        first = self._list(((name, "%s  ·  %s" % (user.get_display_name(), name))
                            for name, user in self.users.items()), self._choose)
        if self.manual_allowed:
            self.manual = Gtk.Entry(placeholder_text="输入用户名")
            self.manual.connect("activate", lambda _: self._manual_submit())
            line = Gtk.Box(spacing=6)
            self.manual.set_hexpand(True)
            line.append(self.manual)
            line.append(keyboard(self.manual))
            self.chooser.append(line)
            self.chooser.append(action("继续", self._manual_submit))
        if self.auth.user:
            self.chooser.append(action("返回", self.back))
        if self.manual or first:
            (self.manual or first).grab_focus()

    def _manual_submit(self):
        name = self.manual.get_text().strip()
        if name:
            self._choose(name)

    def _choose(self, username):
        if self.auth.user and self.auth.user != username:
            self.auth.language = None
        self.stack.set_visible_child_name("login")
        self.auth.select(username)

    def languages(self):
        if not self.locales or not self._page("登录后的会话语言"):
            return
        first = self._list(self.locales.items(), self._set_language)
        self.chooser.append(action("返回", self.back))
        if first:
            first.grab_focus()

    def _set_language(self, code):
        self.auth.language = code
        self.language_label.set_text(self.locales[code])
        self.back()

    def accessibility(self):
        name = "large"
        (self.window.remove_css_class if self.window.has_css_class(name)
         else self.window.add_css_class)(name)

    def power(self):
        if not self._page("电源选项"):
            return
        for key, name in POWER.items():
            option = action(name, lambda k=key: self._confirm_power(k))
            option.set_sensitive(self._can(key))
            self.chooser.append(option)
        self.chooser.append(action("取消", self.back))
        self.chooser.get_last_child().grab_focus()

    def _can(self, key):
        try:
            return bool(getattr(self.backend, "get_can_" + key)())
        except GLib.Error:
            return False

    def _confirm_power(self, key):
        if key not in POWER or not self._can(key) or not self._page("确认%s？" % POWER[key]):
            return
        self.pending_power = key
        self.chooser.append(Gtk.Label(label="请先确认其他用户已保存工作。", wrap=True))
        self.chooser.append(action("确认" + POWER[key], self._execute_power))
        self.chooser.append(action("取消", self.back))
        self.chooser.get_last_child().grab_focus()

    def _execute_power(self):
        key, self.pending_power = self.pending_power, None
        if key not in POWER:
            return
        try:
            if self._can(key) and getattr(self.backend, key)():
                self.back()
                return
        except GLib.Error:
            pass
        self._page("电源操作未完成")
        self.chooser.append(action("返回", self.back))

    def back(self):
        self.pending_power = None
        self.clear()
        if not self.auth.user:
            self.choose_user()
            return
        self.stack.set_visible_child_name("login")
        if self.field:
            self.field.grab_focus()
        else:
            self.submit.grab_focus()


def run():
    gi.require_version("LightDM", "1")
    from gi.repository import LightDM
    Gtk.init()
    greeter = LightDM.Greeter.new()
    view = Login(LightDM, greeter)
    try:
        if not greeter.connect_to_daemon_sync():
            return 1
        view.begin()
    except GLib.Error:
        print("ming-lightdm-greeter: cannot initialize LightDM", file=sys.stderr)
        return 1
    GLib.MainLoop().run()
    return 0
