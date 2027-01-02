"""Native one-window transfer workflow. Only the start button opens a listener."""
from pathlib import Path
import subprocess
import sys
import threading

import importlib.util
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from share_server import Host
from ming_share import ShareError, networks, qr_png

HERE = Path(__file__).resolve().parent


def box(*children, vertical=False, gap=12, css=None, **kwargs):
    node = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                   spacing=gap, **kwargs)
    if css:
        node.add_css_class(css)
    for child in children:
        node.append(child)
    return node


def col(*children, **kwargs):
    return box(*children, vertical=True, **kwargs)


def label(text, css=None, **kwargs):
    node = Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, **kwargs)
    if css:
        node.add_css_class(css)
    return node


def button(text, callback, css="action"):
    node = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
    node.add_css_class(css)
    node.connect("clicked", lambda _: callback())
    return node


def image(name, size):
    node = Gtk.Image.new_from_file(str(HERE / name))
    node.set_pixel_size(size)
    return node


def step(number, title, detail):
    badge = label(str(number), "step", valign=Gtk.Align.START)
    badge.set_xalign(.5)
    return box(badge, col(label(title, "heading"), label(detail, "sub"), gap=3, hexpand=True))


def size(value):
    if value < 1024:
        return f"{value} B"
    if value < 1048576:
        return f"{value / 1024:.1f} KiB"
    return f"{value / 1048576:.1f} MiB"


class Window(Adw.ApplicationWindow):
    def __init__(self, app, addresses=networks):
        super().__init__(application=app, title="手机互传 · 铭传", icon_name="ming-share", default_width=760, default_height=600)
        self.set_size_request(540, 380)
        self.add_css_class("share")
        self.addresses = addresses
        self.host = self.picker = self.last = self.qr = None
        self.closed = self.starting = False
        self.privacy_grant = None
        self.clock_id = None
        self.style = Adw.StyleManager.get_default()
        self.theme_signal = self.style.connect("notify::dark", self.theme)
        self.theme()
        self.overlay = Adw.ToastOverlay()
        self.set_content(self.overlay)
        header = Adw.HeaderBar()
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        header.set_title_widget(box(image("ming-share.svg", 28), label("手机互传", "brand"),
                                    label("铭传", "sub"), gap=8))
        self.timer = label("", "timer")
        self.stop_button = button("停止共享", self.stop, "stop")
        header.pack_start(self.timer)
        header.pack_end(self.stop_button)
        self.body = col(gap=14, margin_start=24, margin_end=24, margin_top=4, margin_bottom=24)
        clamp = Adw.Clamp(child=self.body, maximum_size=900, tightening_threshold=760)
        self.scroll = Gtk.ScrolledWindow(child=clamp, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.overlay.set_child(col(header, self.scroll, gap=0))
        self.connect("close-request", self.closing)
        self.home()

    def theme(self, *_):
        if self.style.get_dark():
            self.add_css_class("dark")
        else:
            self.remove_css_class("dark")

    def page(self, *rows):
        while self.body.get_first_child():
            self.body.remove(self.body.get_first_child())
        for row in rows:
            self.body.append(row)
        self.scroll.get_vadjustment().set_value(0)

    def toast(self, message):
        self.overlay.add_toast(Adw.Toast(title=message))

    def hero(self, title, detail, eyebrow):
        picture = Gtk.Picture.new_for_filename(str(HERE / "pair.svg"))
        picture.set_size_request(205, 122)
        picture.set_can_shrink(True)
        picture.set_valign(Gtk.Align.CENTER)
        return box(col(label(eyebrow, "sub"), label(title, "title"), label(detail, "sub"),
                       gap=6, hexpand=True, valign=Gtk.Align.CENTER), picture, css="hero")

    def home(self, notice=""):
        self.timer.set_text("")
        self.stop_button.set_visible(False)
        self.last = self.qr = None
        try:
            self.choices = self.addresses()
        except (KeyError, ValueError, OSError, subprocess.SubprocessError):
            self.choices = []
        self.enable = button("开启互传", self.start, "primary")
        self.enable.set_sensitive(bool(self.choices))
        if self.choices:
            self.network = Gtk.DropDown.new_from_strings([f"{n.name}  ·  {n.ip}" for n in self.choices])
            self.network.set_hexpand(True)
            self.network.set_tooltip_text("选择与手机在同一局域网的网卡")
            selector = self.network
        else:
            selector = label("未找到局域网 IPv4 地址。请连接 Wi-Fi 或有线网络后刷新。", "sub", hexpand=True)
        self.page(
            self.hero("手机和电脑互传文件", "手机用浏览器扫码连接，无需安装应用。文件只在局域网内传输。",
                      "当前未开启  ·  不监听网络"),
            col(label("选择电脑所在的局域网", "heading"), box(selector, button("刷新", self.home)),
                Gtk.Separator(), box(label("扫码入口 2 分钟有效，配对成功后 10 分钟自动断开。",
                                           "sub", hexpand=True), self.enable), css="sheet"),
            col(step(1, "只连接自己的手机", "仅在可信局域网使用。临时 HTTPS 证书需核对指纹，部分浏览器不支持。"),
                step(2, "逐个确认文件", "每次一部手机、一个文件，最大 64 MiB。双方选择后传输，不共享文件夹。"),
                css="sheet"))
        if notice:
            self.toast(notice)

    def start(self):
        if self.starting or self.host or not self.choices:
            return
        choice = self.choices[self.network.get_selected()]
        try:
            import ming_permissions27 as permissions
        except ImportError:
            self.toast("缺少局域网授权组件，请在应用商店修复互传。")
            return
        self.starting = True

        def granted(grant, message):
            if self.closed or not grant or not grant.active():
                self.starting = False
                if not self.closed:
                    self.toast(message or "当前无法确认网络授权。")
                return
            self.privacy_grant = grant
            self.start_authorized(choice)

        permissions.request(self, "ming-share", ["listen"], granted)

    def start_authorized(self, choice):
        self.page(col(Gtk.Spinner(spinning=True), label("正在准备临时证书和二维码…", halign=Gtk.Align.CENTER),
                      css="sheet"))

        def prepare():
            host = None
            try:
                if choice not in self.addresses():
                    raise ShareError("网络已改变，请重新选择。")
                if not self.privacy_grant or not self.privacy_grant.active():
                    raise ShareError("局域网访问权限已撤回。")
                host = Host(choice)
                data = qr_png(host.url)
            except (ShareError, ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
                if host:
                    host.stop()
                msg = str(error) if isinstance(error, ShareError) else "无法开启，请检查网络、OpenSSL 和二维码组件。"
                GLib.idle_add(self.prepared, None, msg)
                return
            GLib.idle_add(self.prepared, host, data)

        threading.Thread(target=prepare, daemon=True).start()

    def prepared(self, host, data):
        self.starting = False
        if self.closed:
            if host:
                host.stop()
            return
        if not host:
            self.home(data)
            return
        try:
            self.qr = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
        except GLib.Error:
            host.stop()
            self.home("二维码生成失败，请检查图像组件。")
            return
        if not self.privacy_grant or not self.privacy_grant.active():
            host.stop()
            self.home("局域网访问权限已撤回。")
            return
        self.host = host
        self.stop_button.set_visible(True)
        host.start()
        self.clock_id = GLib.timeout_add(300, self.tick)
        self.tick()

    def tick(self):
        if not self.host:
            return False
        if not self.privacy_grant or not self.privacy_grant.active():
            self.clock_id = None
            self.stop("局域网权限已撤回，已停止共享。")
            return False
        info = self.host.state.status(desktop=True)
        if info["phase"] == "closed":
            self.clock_id = None
            self.stop(info["notice"])
            return False
        minutes, seconds = divmod(info["seconds"], 60)
        self.timer.set_text(f"剩余 {minutes:02}:{seconds:02}")
        item = info["file"]
        marker = (info["phase"], info["notice"], (item["id"], item["state"]) if item else None)
        if self.last != marker:
            self.last = marker
            if info["phase"] == "waiting":
                self.waiting()
            elif info["phase"] == "pending":
                self.pending(info)
            else:
                self.paired(info)
        if item and item["state"] == "active":
            self.progress.set_fraction(item["done"] / max(1, item["size"]))
            self.count.set_text(f"{size(item['done'])} / {size(item['size'])}")
        return True

    def certificate(self):
        digest = self.host.fingerprint
        rows = [" ".join(digest[i:i + 4] for i in range(offset, offset + 32, 4)) for offset in (0, 32)]
        return col(label("临时 HTTPS 证书  ·  SHA-256 指纹", "heading"),
                   label("\n".join(rows), "finger", selectable=True),
                   label("请在手机浏览器的证书详情中逐组核对。指纹不符、无法查看或网络不可信时，请停止共享。",
                         "sub"), gap=7, css="sheet")

    def waiting(self):
        qr = Gtk.Image.new_from_paintable(self.qr)
        qr.set_pixel_size(self.qr.get_width())
        qr.add_css_class("qr")
        qr.set_valign(Gtk.Align.CENTER)
        self.page(
            box(qr, col(label("用手机扫码配对", "title"),
                        label(f"{self.host.network.name}  ·  {self.host.authority}", "sub"),
                        step(1, "打开手机相机", "连接相同的局域网，用手机浏览器打开扫码结果。"),
                        step(2, "检查临时证书", "浏览器可能显示证书警告。核对下方指纹后，在手机上请求配对。"),
                        valign=Gtk.Align.CENTER, hexpand=True), gap=22, css="sheet"),
            self.certificate(),
            label("请勿转发二维码。只接受本次连接，路由器开启设备隔离时可能无法配对。", "sub"))

    def pending(self, info):
        self.qr = None
        code = info["code"]
        self.approve_button = button("数字一致，允许连接", lambda: self.approve(code), "primary")
        self.deny_button = button("拒绝并关闭", lambda: self.stop("已拒绝配对，已停止共享。"), "stop")
        self.page(
            col(label("确认是你的手机", "title"), label("来自 " + info["peer"] + " 的配对请求", "sub"),
                label(code[:3] + " " + code[3:], "code", halign=Gtk.Align.CENTER),
                label("请核对手机上的六位数字。没有发起请求或数字不一致时，请拒绝。", "hint"),
                box(self.deny_button, self.approve_button, halign=Gtk.Align.END), css="sheet"),
            self.certificate())

    def approve(self, code):
        try:
            self.host.state.approve(code)
            self.tick()
        except ShareError as error:
            self.toast(str(error))

    def paired(self, info):
        item = info["file"]
        hero = self.hero("已连接一部手机", "结束后请断开连接。关闭窗口也会立即停止共享。",
                         "HTTPS 直传  ·  " + info["peer"])
        self.stop_button.set_label("断开连接")
        if not item:
            self.send_button = button("选择并发送", lambda: self.choose(), "primary")
            self.page(hero,
                      col(box(col(label("发送到手机", "heading"), label("手机只能接收你选中的单个文件。", "sub"),
                                  gap=4, hexpand=True), self.send_button), Gtk.Separator(),
                          col(label("从手机接收", "heading"), label("在手机上选择文件并发送，再在这里确认保存位置。", "sub"),
                              gap=4), css="sheet", gap=17),
                      label(info["notice"] or "每次一份，最多 64 MiB。请保持手机页面打开。", "info"))
            return
        key, incoming = item["id"], item["direction"] == "upload"
        card = col(label("手机请求发送" if incoming else "发送到手机", "heading"),
                   label(item["name"], "heading", selectable=True), label(size(item["size"]), "sub"), css="sheet")
        self.cancel_button = button("拒绝" if item["state"] == "offered" else "取消传输",
                                    lambda: self.cancel(key), "stop")
        actions = box(self.cancel_button, halign=Gtk.Align.END)
        if item["state"] == "offered":
            self.save_button = button("选择保存位置", lambda: self.choose(item), "primary")
            actions.append(self.save_button)
            card.append(label("请选择本机目录和新文件名，已有文件不会被覆盖。保存位置须支持硬链接，请勿打开来源不明的内容。", "hint"))
        elif item["state"] == "active":
            self.progress = Gtk.ProgressBar()
            self.count = label("", "sub")
            card.append(self.progress)
            card.append(self.count)
        else:
            card.append(label("等待手机上传…" if incoming else "请在手机页面点「接收文件」。", "info"))
        card.append(actions)
        self.page(hero, card)

    def choose(self, item=None):
        host = self.host
        if self.picker or not host:
            return
        self.picker = Gio.Cancellable()
        dialog = Gtk.FileDialog(title="保存到电脑" if item else "发送一个文件到手机",
                                accept_label="确认接收" if item else "发送到手机", modal=True)

        proposed = None
        base = Path("/usr/local/lib/ming-os")
        if item and (base / "ming_storage_routes.py").is_file():
            if str(base) not in sys.path:
                sys.path.insert(0, str(base))
            from ming_storage_routes import lease
            try:
                with lease(Path.home(), "downloads", item["size"]) as folder:
                    if folder:
                        proposed = (folder.path, folder.target)
                        dialog.set_initial_folder(Gio.File.new_for_path(str(folder.path)))
            except (ValueError, OSError):
                self.toast("推荐位置不可用，请手动选择保存位置。")

        def chosen(obj, result):
            self.picker = None
            if host is not self.host or self.closed:
                return
            try:
                file = obj.save_finish(result) if item else obj.open_finish(result)
                path = file.get_path()
                if not path:
                    raise ShareError("请选择本机文件或目录。")
                if item and proposed and Path(path).parent == proposed[0]:
                    with lease(Path.home(), "downloads", item["size"], proposed[1]) as folder:
                        host.state.accept(item["id"], Path(path), directory=folder.directory,
                                          verify_location=folder.validate_transfer)
                elif item:
                    host.state.accept(item["id"], Path(path))
                else:
                    host.state.send(Path(path))
                self.tick()
            except GLib.Error as error:
                if not (error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED)
                        or error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.CANCELLED)):
                    self.toast("无法打开文件选择器。")
            except (OSError, ValueError, ShareError) as error:
                self.toast(str(error) if isinstance(error, ShareError) else "无法访问，请检查权限或选择不含链接的本机路径。")

        if item:
            dialog.set_initial_name(item["name"])
            dialog.save(self, self.picker, chosen)
        else:
            dialog.open(self, self.picker, chosen)

    def cancel(self, key):
        try:
            self.host.state.cancel(key)
            self.tick()
        except ShareError as error:
            self.toast(str(error))

    def stop(self, notice="已停止共享。"):
        self.privacy_grant = None
        if self.picker:
            self.picker.cancel()
            self.picker = None
        if self.clock_id:
            GLib.source_remove(self.clock_id)
            self.clock_id = None
        if self.host:
            self.host.stop()
            self.host = None
        if not self.closed:
            self.stop_button.set_label("停止共享")
            self.home(notice)

    def closing(self, *_):
        self.closed = True
        self.style.disconnect(self.theme_signal)
        self.stop()
        return False


def style():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(HERE / "style.css"))
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, 610)


def launch():
    GLib.set_prgname("ming-share")
    app = Adw.Application(application_id="os.ming.Share")

    def activate(application):
        window = application.get_active_window()
        if not window:
            style()
            window = Window(application)
        window.present()

    app.connect("activate", activate)
    return app.run(["ming-share"])
