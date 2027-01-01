"""Native Ming Care window and shared UI for the on-demand resource monitor."""
from collections import Counter
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import threading
import time
import traceback

import importlib.util
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gdk, Gtk, Pango

import control
import metrics
import storage
from metrics import size
from storage import CareError


HERE = Path(__file__).resolve().parent
CARE = {
    "home": ("电脑体检", "view-grid-symbolic"),
    "cleanup": ("缓存清理", "user-trash-symbolic"),
    "startup": ("启动管理", "media-playback-start-symbolic"),
    "devices": ("硬件与网络", "preferences-system-symbolic"),
    "security": ("安全防护", "security-high-symbolic"),
    "vault": ("恢复与隔离", "folder-symbolic"),
}
MONITOR = {
    "windows": ("应用窗口", "view-grid-symbolic"),
    "processes": ("全部进程", "view-list-symbolic"),
    "resources": ("资源趋势", "utilities-system-monitor-symbolic"),
}


def box(*children, gap=10, css=None, vertical=False, **kwargs):
    widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                     spacing=gap, **kwargs)
    if css:
        widget.add_css_class(css)
    for child in children:
        widget.append(child)
    return widget


def column(*children, **kwargs):
    return box(*children, vertical=True, **kwargs)


def label(text, css=None, wrap=False, **kwargs):
    node = Gtk.Label(label=text, xalign=0, **kwargs)
    if wrap:
        node.set_wrap(True)
        node.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    else:
        node.set_ellipsize(Pango.EllipsizeMode.END)
    if css:
        node.add_css_class(css)
    return node


# Same 24 px outline grid as Settings. The live image may have a minimal icon theme.
GLYPHS = {
    "view-grid-symbolic": "M3 4H10V11H3ZM14 4H21V11H14ZM3 15H10V21H3ZM14 15H21V21H14Z",
    "user-trash-symbolic": "M3 6H21M9 6V3H15V6M5 6L6 21H18L19 6M10 10V17M14 10V17",
    "media-playback-start-symbolic": "M6 4L20 12L6 20Z",
    "preferences-system-symbolic": "M5 5H19V19H5ZM9 9H15V15H9ZM9 2V5M15 2V5M9 19V22M15 19V22M2 9H5M2 15H5M19 9H22M19 15H22",
    "security-high-symbolic": "M12 2L21 6V11Q21 18 12 22Q3 18 3 11V6ZM8 12L11 15L16 9",
    "folder-symbolic": "M3 5H9L12 8H21V20H3ZM3 10H21",
    "utilities-system-monitor-symbolic": "M2 12H7L10 4L14 20L17 12H22",
    "document-save-symbolic": "M3 14V20H21V14M12 3V15M7 10L12 15L17 10",
    "preferences-desktop-display-symbolic": "M2 4H22V17H2ZM12 17V21M8 21H16",
    "view-list-symbolic": "M3 5H5M9 5H21M3 12H5M9 12H21M3 19H5M9 19H21",
    "software-update-available-symbolic": "M3 11A9 9 0 0 1 19 6L21 8M21 3V8H16M21 13A9 9 0 0 1 5 18L3 16M3 21V16H8",
    "drive-harddisk-symbolic": "M2 14L6 5H18L22 14V20H2ZM2 14H22M6 17h.1M10 17h.1",
    "network-wired-symbolic": "M2 8Q12 0 22 8M5 12Q12 6 19 12M8 16Q12 12 16 16M12 20h.1",
    "avatar-default-symbolic": "M16 7A4 4 0 1 1 8 7A4 4 0 1 1 16 7M4 21Q4 14 12 14T20 21",
    "emblem-ok-symbolic": "M3 12A9 9 0 1 1 21 12A9 9 0 1 1 3 12M8 12L11 15L16 9",
    "dialog-information-symbolic": "M3 12A9 9 0 1 1 21 12A9 9 0 1 1 3 12M12 7V8M12 11V17",
}
GLYPHS["computer-symbolic"] = GLYPHS["preferences-desktop-display-symbolic"]
GLYPHS["application-x-executable-symbolic"] = "M3 4H21V20H3ZM3 9H21M7 6.5H7.1"


@lru_cache(maxsize=40)
def glyph(name, pixels):
    from gi.repository import GdkPixbuf
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{pixels*2}" height="{pixels*2}" '
           f'viewBox="0 0 24 24"><path d="{GLYPHS[name]}" fill="none" stroke="#246858" '
           'stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/></svg>')
    loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
    loader.write(svg.encode())
    loader.close()
    return Gdk.Texture.new_for_pixbuf(loader.get_pixbuf())


def icon(name, css=None, pixels=19):
    try:
        image = Gtk.Image.new_from_paintable(glyph(name, pixels))
    except (GLib.Error, ImportError, KeyError):
        image = Gtk.Image.new_from_icon_name(name)
    image.set_pixel_size(pixels)
    image.set_valign(Gtk.Align.CENTER)
    if css:
        image.add_css_class(css)
    return image


def button(title, callback, css="action"):
    node = Gtk.Button(label=title, valign=Gtk.Align.CENTER, css_classes=[css])
    node.connect("clicked", lambda _: callback())
    return node


def clear(node):
    while node.get_first_child():
        node.remove(node.get_first_child())


def line(title, detail, *actions, symbol=None):
    row = box(gap=12, css="line")
    if symbol:
        row.append(icon(symbol, "symbol"))
    row.append(column(label(title, "name", wrap=True), label(detail, "secondary", wrap=True),
                      gap=2, hexpand=True, valign=Gtk.Align.CENTER))
    for action in actions:
        row.append(action)
    return row


def error_message(error):
    if isinstance(error, CareError):
        return str(error)
    if isinstance(error, FileNotFoundError):
        return "找不到文件、原目录或所需组件，请刷新后重试。"
    if isinstance(error, PermissionError):
        return "没有权限。请选择自己的文件或检查目录权限。"
    if isinstance(error, OSError):
        return "读写失败，请检查磁盘空间、挂载状态和路径。"
    return "操作未完成，请刷新后重试。"


class Metric:
    def __init__(self, title, color):
        self.heading = label(title, "secondary")
        self.value = label("—", "reading")
        self.progress = Gtk.ProgressBar()
        self.widget = column(self.heading, self.value, self.progress, gap=4, css="metric",
                             hexpand=True)
        self.widget.add_css_class(color)

    def update(self, value, percent):
        self.value.set_text(value)
        self.progress.set_fraction((percent or 0) / 100)


class Window(Adw.ApplicationWindow):
    def __init__(self, app, monitor=False, initial=None):
        self.monitor = monitor
        name, role = ("铭察", "任务管理器") if monitor else ("铭卫", "电脑管家")
        super().__init__(application=app, title=name + " · " + role, default_width=962,
                         default_height=650, icon_name="ming-monitor" if monitor else "ming-care")
        self.home = Path.home()
        self.pages = MONITOR if monitor else CARE
        self.page = None
        self.busy = False
        self.closed = False
        self.cancel = None
        self.last_check = None
        self.snapshot = None
        self.cpu = None
        self.nav = {}
        self.errors = []
        try:
            self.light = control.performance(self.home)
        except (OSError, CareError):
            self.light = False
        self.animations = Gtk.Settings.get_default().get_property("gtk-enable-animations")
        if self.light:
            Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        self.add_css_class("care")
        self.overlay = Adw.ToastOverlay()
        self.set_content(self.overlay)
        self.rail = column(gap=5, css="rail", width_request=178)
        logo = "ming-monitor.svg" if monitor else "ming-care.svg"
        brand = Gtk.Image.new_from_file(str(HERE / logo))
        brand.set_pixel_size(39)
        self.rail.append(box(brand, column(label(name, "logo"), label(role, "secondary"), gap=0),
                             css="brand", gap=11))
        for key, (title, glyph) in self.pages.items():
            self.nav[key] = self.nav_button(title, glyph, lambda k=key: self.navigate(k))
        self.rail.append(Gtk.Box(vexpand=True))
        if monitor:
            self.nav_button("电脑管家", "security-high-symbolic", lambda: self.open("ming-care"))
        else:
            self.nav_button("任务管理器", "utilities-system-monitor-symbolic", lambda: self.open("ming-monitor"))
            self.nav_button("备份与恢复", "document-save-symbolic", lambda: self.open("ming-backup"))
        self.light_button = self.nav_button("轻量模式", "preferences-desktop-display-symbolic", self.mode)
        self.update_mode_label()
        header = Adw.HeaderBar()
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header, light_header=True)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        self.heading = label("", "title")
        header.set_title_widget(self.heading)
        self.reload = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="刷新")
        self.reload.connect("clicked", lambda _: self.navigate(self.page))
        header.pack_start(self.reload)
        self.ai = button("AI 解释", self.explain)
        header.pack_end(self.ai)
        self.busy_title = label("", "secondary", hexpand=True)
        self.stop = button("取消", self.stop_scan)
        self.work = box(Gtk.Spinner(spinning=True), self.busy_title, self.stop, css="toolbar", visible=False)
        self.body = column(gap=13, margin_start=24, margin_end=24, margin_top=4, margin_bottom=22)
        self.scroll = Gtk.ScrolledWindow(child=self.body, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.pane = column(header, self.work, self.scroll, gap=0, hexpand=True)
        self.overlay.set_child(box(self.rail, self.pane, gap=0))
        self.connect("close-request", self.closing)
        if monitor:
            from monitor_ui import Monitor
            self.live = Monitor(self)
        self.navigate(initial if initial in self.pages else next(iter(self.pages)))

    def nav_button(self, title, glyph, callback):
        action = button("", callback, "nav")
        action.set_child(box(icon(glyph), label(title), gap=11))
        self.rail.append(action)
        return action

    def update_mode_label(self):
        title = self.light_button.get_child().get_last_child()
        title.set_text("轻量模式 · 开" if self.light else "轻量模式")
        self.light_button.set_tooltip_text("调整铭卫和铭察的采样频率与动画")

    def mode(self):
        def apply():
            try:
                self.light = control.performance(self.home, not self.light)
            except (CareError, OSError) as error:
                self.notify(error_message(error))
                return
            self.update_mode_label()
            Gtk.Settings.get_default().set_property("gtk-enable-animations", False if self.light else self.animations)
            self.navigate(self.page)
        self.confirm("关闭轻量模式？" if self.light else "开启轻量模式？",
                     "铭察每 5 秒采样一次，铭卫和铭察关闭窗口内动画。关闭后恢复每 2 秒采样和系统动画偏好。"
                     "已打开的另一个应用下次启动时生效。", "关闭" if self.light else "开启", apply)

    def notify(self, message):
        self.overlay.add_toast(Adw.Toast(title=message, timeout=5, use_markup=False))

    def closing(self, *_):
        if self.busy:
            self.notify("请先取消扫描或等待当前操作完成。")
            return True
        self.closed = True
        if self.monitor:
            self.live.pause()
        return False

    def confirm(self, title, body, action, callback, danger=False):
        dialog = Adw.AlertDialog(heading=title, body=body)
        dialog.add_response("back", "取消")
        dialog.add_response("go", action)
        dialog.set_default_response("back")
        dialog.set_close_response("back")
        dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE if danger
                                       else Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda _, answer: callback() if answer == "go" else None)
        dialog.present(self)

    def open(self, command, *args):
        try:
            subprocess.Popen(["/usr/local/bin/" + command, *args], start_new_session=True)
        except OSError:
            self.notify("此组件暂不可用，请在应用商店检查安装状态。")

    def link(self, title, command, *args):
        return button(title, lambda: self.open(command, *args))

    def settings(self, page):
        return self.link("设置", "ming-settings", "--page", page)

    def explain(self, task=None, share=None):
        if not self.snapshot:
            self.notify("等待读数后再试。")
            return
        query = metrics.explanation(self.snapshot, self.cpu, task, share)
        self.confirm("在智能搜索中解释读数？", query + "\n\n只带入以上文字。联网回答需再选择，不包含路径、进程名或窗口标题。",
                     "打开搜索", lambda: self.open("ming-search", "--query", query))

    def run_job(self, title, worker, done, cancel=None):
        if self.busy:
            return
        self.busy = True
        self.cancel = cancel
        self.work.set_visible(True)
        self.stop.set_visible(cancel is not None)
        self.stop.set_sensitive(True)
        self.busy_title.set_text(title)
        for widget in (self.rail, self.body, self.reload, self.ai):
            widget.set_sensitive(False)

        def finish(result, error):
            self.work.set_visible(False)
            self.busy = False
            self.cancel = None
            for widget in (self.rail, self.body, self.reload, self.ai):
                widget.set_sensitive(True)
            if error:
                self.errors.append(error_message(error))
                self.notify(self.errors[-1])
            else:
                done(result)
            return False

        def run():
            try:
                result = worker()
            except Exception as error:
                if not isinstance(error, (OSError, CareError)):
                    traceback.print_exc()
                GLib.idle_add(finish, None, error)
            else:
                GLib.idle_add(finish, result, None)
        threading.Thread(target=run, daemon=True).start()

    def stop_scan(self):
        if self.cancel:
            self.cancel.set()
            self.stop.set_sensitive(False)
            self.busy_title.set_text("正在取消…")

    def navigate(self, key):
        if self.busy or key not in self.pages:
            return
        for page, nav in self.nav.items():
            if key == page:
                nav.add_css_class("here")
            else:
                nav.remove_css_class("here")
        self.page = key
        self.heading.set_text(self.pages[key][0])
        self.ai.set_visible(self.monitor or key == "home")
        clear(self.body)
        self.scroll.get_vadjustment().set_value(0)
        if self.monitor:
            self.live.show(key)
        else:
            getattr(self, "show_" + key)()

    def metric_row(self):
        self.cards = [Metric("CPU 占用", "green"), Metric("内存占用", "blue"), Metric("个人磁盘可用", "gold")]
        self.body.append(box(*(card.widget for card in self.cards), homogeneous=True))

    def readings(self, sample, cpu):
        self.snapshot, self.cpu = sample, cpu
        ram = metrics.percentage(sample.memory - sample.available, sample.memory)
        disk = metrics.percentage(sample.disk - sample.free, sample.disk)
        self.cards[0].update(f"{cpu}%" if cpu is not None else "—", cpu)
        self.cards[1].update(f"{ram}%" if ram is not None else "—", ram)
        self.cards[2].update(size(sample.free) if sample.disk else "—", disk)

    def show_home(self):
        stamp = time.strftime("%H:%M") if not self.last_check else self.last_check[0]
        caption = "本地检查网络、磁盘和系统配置" if not self.last_check else f"{stamp} 完成检查 · 结果见下方"
        text = column(label("快速体检" if not self.last_check else "体检记录", "title"),
                      label(caption, "secondary", wrap=True),
                      box(button("开始体检" if not self.last_check else "重新检查", self.check, "primary")),
                      gap=10, hexpand=True, valign=Gtk.Align.CENTER, margin_top=12, margin_bottom=12)
        art = Gtk.Picture.new_for_filename(str(HERE / "hero.svg"))
        art.set_size_request(220, 152)
        self.body.append(box(text, art, css="banner"))
        self.metric_row()
        previous = metrics.sample(self.home)
        self.readings(previous, None)
        def measure():
            if self.page == "home" and not self.closed:
                fresh = metrics.sample(self.home)
                self.readings(fresh, metrics.load(previous, fresh)[0])
            return False
        GLib.timeout_add(450, measure)
        if self.last_check:
            _, packages, security, smart, net = self.last_check
            self.body.append(label("检查结果", "heading"))
            self.body.append(column(
                line("网络连接", net, self.settings("network"), symbol="network-wired-symbolic"),
                line("磁盘健康", smart, self.settings("storage"), symbol="drive-harddisk-symbolic"),
                line("系统安全", security, self.settings("安全"), symbol="security-high-symbolic"),
                line("软件包检查", packages, self.link("更新中心", "ming-updates"),
                     symbol="software-update-available-symbolic"), gap=0))
        else:
            self.body.append(label("常用操作", "heading"))
            self.body.append(column(
                line("检查更新", "查看系统更新与应用版本", self.link("更新中心", "ming-updates"),
                     symbol="software-update-available-symbolic"),
                line("释放空间", "先预览缓存，再选择要清理的项目", button("查看缓存", lambda: self.navigate("cleanup")),
                     symbol="drive-harddisk-symbolic"),
                line("文件扫描", "用本机病毒库检查文件或文件夹", button("安全防护", lambda: self.navigate("security")),
                     symbol="security-high-symbolic"), gap=0))

    def check(self):
        def inspect():
            packages, security = metrics.audit()
            smart, net = metrics.smart(), metrics.network()
            return time.strftime("%H:%M"), packages, security, smart, net
        def present(result):
            self.last_check = result
            self.navigate("home")
        self.run_job("正在本机核对磁盘、网络、安全服务和软件包…", inspect, present)

    def show_devices(self):
        self.body.append(label("连接与存储", "heading"))
        self.body.append(column(
            line("网络", metrics.network(), self.settings("network"), symbol="network-wired-symbolic"),
            line("个人磁盘", self.free_space(), self.settings("storage"), symbol="drive-harddisk-symbolic"),
            line("健康与软件包", "读取 SMART 信息和未完成的安装记录", button("体检", self.check),
                 symbol="emblem-ok-symbolic"), gap=0))
        self.body.append(box(label("硬件与驱动", "heading", hexpand=True), self.settings("hardware")))
        rows = column(gap=0)
        self.body.append(rows)
        for title, detail in metrics.devices():
            rows.append(line(title, detail))
        self.body.append(label("软件修复", "heading"))
        self.body.append(column(line("应用与依赖", "从商店查看安装状态，按需重新安装", self.link("打开商店", "ming-store")),
                                line("软件下载慢", "检查镜像站连接和软件源", self.link("软件源", "ming-mirrors")), gap=0))

    def free_space(self):
        status = metrics.sample(self.home)
        return f"可用 {size(status.free)} · 总计 {size(status.disk)}" if status.disk else "暂时无法读取容量"

    def show_startup(self):
        self.body.append(label("只修改个人启动项，下次登录时生效。系统组件仅供查看。", "hint", wrap=True))
        try:
            config = Path(os.environ.get("XDG_CONFIG_HOME") or self.home / ".config").relative_to(self.home).as_posix()
            if not storage.valid_path(config):
                raise ValueError
        except ValueError:
            self.body.append(label("配置目录位于个人文件夹外，无法在这里管理。", "secondary", wrap=True))
            return
        def display(result):
            entries, skipped = result
            self.body.append(label(f"发现 {len(entries)} 项 · 跳过 {skipped} 项", "secondary"))
            rows = column(gap=0)
            for item in entries:
                action = "停用" if item.enabled else "启用"
                status = "已启用" if item.enabled else "未启用"
                def toggle(value=item, verb=action):
                    self.confirm(verb + "此启动项？", value.title + "\n" + value.name + "\n下次登录生效，可在这里改回。",
                                 verb, lambda: self.run_job("正在更新启动项…",
                                     lambda: control.toggle_startup(self.home, value, config),
                                     lambda _: self.navigate("startup")))
                suffix = button(action, toggle) if item.editable else label("只读", "secondary")
                rows.append(line(item.title, f"{status} · {item.reason} · {item.name}", suffix))
            self.body.append(rows)
        self.run_job("读取启动项…", lambda: control.startups(self.home, config=config), display)

    def show_cleanup(self):
        self.body.append(line("个人磁盘", self.free_space(), self.settings("storage"), symbol="drive-harddisk-symbolic"))
        self.body.append(label("只列出超过 7 天的缩略图与预览失败记录，以及超过 30 天的字体缓存。"
                               "移入恢复区后仍占用磁盘，清空所选缓存才会释放空间。", "hint", wrap=True))
        def preview(result):
            items, skipped, more = result
            if more:
                self.body.append(label("本次仅列出前 500 个文件，处理后可刷新。", "secondary"))
            if skipped:
                self.body.append(label(f"有 {skipped} 项无法读取或不符合安全条件。", "secondary"))
            if items:
                self.selection([(None, item) for item in items], False)
            else:
                self.body.append(line("没有符合条件的缓存", "已暂存的文件仍可查看",
                                      button("恢复区", lambda: self.navigate("vault"))))
        self.run_job("预览指定缓存目录…", lambda: storage.cache_preview(self.home), preview)

    def show_vault(self):
        self.body.append(label("恢复时不覆盖同名文件。隔离文件不在这里执行，恢复后仍会移除可执行权限。", "hint", wrap=True))
        def preview(result):
            items, bad = result
            if bad:
                self.body.append(label(f"有 {bad} 条记录不完整，已保留原状。", "warning"))
            files = [(key, item) for key, item in items if item.kind == storage.ISOLATED]
            caches = [(key, item) for key, item in items if item.kind in storage.RULES]
            self.body.append(label(f"隔离文件 · {len(files)}", "heading"))
            rows = column(gap=0)
            self.body.append(rows)
            for key, item in files:
                rows.append(line(Path(item.path).name, f"{size(item.size)} · ~/{item.path}",
                                 button("恢复", lambda k=key, i=item: self.batch([(k, i)], "恢复隔离文件"))))
            self.body.append(label(f"暂存缓存 · {len(caches)}", "heading"))
            if caches:
                self.selection(caches, True)
            else:
                self.body.append(label("没有待恢复的缓存。", "secondary"))
        self.run_job("读取本机恢复记录…", lambda: storage.stored_items(self.home), preview)

    def selection(self, items, stored):
        selected = set()
        summary = label("", "accent", hexpand=True)
        panel = column(gap=0)
        page = 0
        actions = []
        def commit(title):
            return self.batch([items[i] for i in sorted(selected)], title)
        for title in (("恢复", "永久清空") if stored else ("移入恢复区",)):
            actions.append(button(title, lambda t=title: commit(t), "danger" if title == "永久清空" else "primary"))
        def update():
            total = sum(items[i][1].size for i in selected)
            summary.set_text(f"已选 {len(selected)} 项 · {size(total)}")
            for action in actions:
                action.set_sensitive(bool(selected))
        def pick(check, index):
            if check.get_active():
                selected.add(index)
            else:
                selected.discard(index)
            update()
        def display(num):
            nonlocal page
            page = num
            clear(panel)
            offset = page * 20
            for i, (_, item) in enumerate(items[offset:offset+20], offset):
                check = Gtk.CheckButton(active=i in selected, tooltip_text="选择该缓存")
                check.connect("toggled", pick, i)
                panel.append(box(check, column(label(item.kind, "name"), label("~/" + item.path, "secondary",
                                 wrap=True), gap=3, hexpand=True), label(size(item.size), "secondary"), css="line"))
            if len(items) > 20:
                back = button("上一页", lambda: display(page-1))
                forth = button("下一页", lambda: display(page+1))
                back.set_sensitive(page > 0)
                forth.set_sensitive(offset+20 < len(items))
                panel.append(box(back, label(f"第 {page+1} 页", hexpand=True), forth))
            self.scroll.get_vadjustment().set_value(0)
            update()
        def all_items():
            if len(selected) == len(items):
                selected.clear()
            else:
                selected.update(range(len(items)))
            display(page)
        self.body.append(box(button(f"全选 / 全不选（{len(items)}）", all_items), summary, *actions))
        self.body.append(panel)
        display(0)

    def batch(self, items, action):
        if not items:
            return
        detail = "、".join(f"{kind} {count} 项" for kind, count in Counter(item.kind for _, item in items).items())
        if len(items) == 1:
            detail += "\n~/" + items[0][1].path
        note = {"恢复隔离文件": "文件可能仍有风险。确认来源可信后再恢复，原位置必须为空。",
                "恢复": "恢复到原目录，遇到同名文件会保留两份。",
                "永久清空": "永久移除这些缓存，此操作无法撤销。隔离文件不会受影响。",
                "移入恢复区": "只移动所选缓存，可在“恢复与隔离”中撤销。"}[action]
        def execute():
            errors = []
            for key, item in items:
                try:
                    if key is None:
                        storage.stage(self.home, item)
                    else:
                        storage.recover(self.home, key, item, purge=action == "永久清空")
                except (CareError, OSError, TypeError, ValueError) as error:
                    errors.append(error_message(error))
            return errors
        def done(errors):
            self.navigate("vault")
            self.notify(f"已处理 {len(items)-len(errors)} 项。" + (f"{len(errors)} 项未完成。{errors[0]}" if errors else ""))
        self.confirm(action + "？", detail + "\n\n" + note, action,
                     lambda: self.run_job("正在逐项核对并处理…", execute, done),
                     action in ("永久清空", "恢复隔离文件"))

    def show_security(self):
        self.body.append(label("按需扫描", "heading"))
        self.body.append(label("在本机检查个人文件，单个文件最大 64 MiB。跳过隐藏项和链接。"
                               "发现匹配项后由你逐个确认隔离，不会自动删除。", "hint", wrap=True))
        scan = button("选择文件", self.choose)
        folder = button("选择文件夹", lambda: self.choose(True), "primary")
        actions = box(folder, scan)
        actions.set_sensitive(False)
        self.body.append(actions)
        self.result = column(gap=6, visible=False)
        self.body.append(self.result)
        rows = column(gap=0)
        self.body.append(rows)
        self.body.append(label("系统保护与权限", "heading"))
        self.body.append(column(
            line("防火墙与安全更新", "可在系统设置中查看并授权变更", self.settings("安全"),
                 symbol="security-high-symbolic"),
            line("前台操作授权", "可在安全设置中撤销智能助手的前台权限", self.settings("安全"),
                 symbol="avatar-default-symbolic"),
            line("传统桌面程序", "这里无法逐个限制摄像头和文件访问", self.link("查看应用", "ming-store"),
                 symbol="application-x-executable-symbolic"), gap=0))
        def available(result):
            engine, db = result
            if not engine:
                rows.append(line("ClamAV 未就绪", "可从应用商店安装或修复引擎",
                                 self.link("查找引擎", "ming-store", "--search=clamav")))
                return
            actions.set_sensitive(bool(db))
            stamp = f"每日库 {db[0]} · {db[1]:%Y-%m-%d}" if db else "尚无每日病毒库，请先更新"
            if all(os.access(name, os.X_OK) for name in control.UPDATE[:2]):
                update = button("更新病毒库", self.update)
            else:
                update = self.link("查找更新工具", "ming-store", "--search=clamav-freshclam")
            rows.append(line(engine, stamp, update))
        self.run_job("读取本机引擎版本…", lambda: (control.engine_version(), control.signatures()), available)

    def update(self):
        def done(version):
            self.navigate("security")
            self.notify(f"病毒库已核对，当前每日库版本 {version}。")
        self.confirm("联网更新病毒库？", "使用 FreshClam 下载官方病毒库，首次下载可能较大。"
                     "系统会请求授权，本次更新不会扫描文件。", "更新",
                     lambda: self.run_job("正在等待授权或下载病毒库…", control.update_signatures, done))

    def choose(self, folder=False):
        kind = "文件夹" if folder else "文件"
        chooser = Gtk.FileDialog(title="选择要检查的" + kind, modal=True)
        def picked(dialog, result):
            try:
                selected = dialog.select_folder_finish(result) if folder else dialog.open_finish(result)
                relative = Path(selected.get_path() or "").relative_to(self.home).as_posix()
                if not control.visible_path(relative):
                    raise ValueError
            except GLib.Error:
                return
            except ValueError:
                self.notify("请选择个人目录内的非隐藏" + kind + "。")
                return
            scope = (f"包含子文件夹，本次最多检查 {control.MAX_FILES} 个文件、共 1 GiB。"
                     if folder else "只检查这个文件。")
            self.confirm("扫描这个" + kind + "？", "~/" + relative + "\n\n" + scope +
                         "扫描可能占用较多内存，可以随时取消。文件会保留在原处。",
                         "扫描", lambda: self.scan(relative, folder))
        if folder:
            chooser.select_folder(self, None, picked)
        else:
            chooser.open(self, None, picked)

    def scan(self, relative, folder=False):
        clear(self.result)
        self.result.set_visible(False)
        self.scroll.get_vadjustment().set_value(0)
        cancel = threading.Event()

        def update(text):
            if self.cancel is cancel and not cancel.is_set():
                self.busy_title.set_text(text)
            return False

        def worker():
            try:
                if folder:
                    return control.scan_folder(self.home, relative, cancel,
                                               progress=lambda text: GLib.idle_add(update, text))
                item, signature = control.scan(self.home, relative, cancel)
                return control.ScanReport(checked=1, matches=[(item, signature)] if signature else [])
            except (CareError, OSError) as error:
                return control.ScanReport(interruption=error_message(error))

        self.run_job("正在统计文件…" if folder else "正在本机扫描所选文件…", worker,
                     lambda report: self.scan_results(relative, report), cancel)

    def scan_results(self, relative, report):
        self.result.set_visible(True)
        warn = report.matches or report.skipped or report.interruption or report.limit or not report.checked
        self.result.append(label(report.summary, "warning" if warn else "accent", wrap=True))
        self.result.append(label("~/" + relative, "secondary", wrap=True))
        if report.skipped:
            reasons = " · ".join(f"{reason} {count} 项" for reason, count in report.skipped.items())
            self.result.append(label(reasons, "secondary", wrap=True))
        if report.limit:
            self.result.append(label(report.limit + "其余内容未检查，请分开选择子文件夹。", "warning", wrap=True))
        if report.checked:
            self.result.append(label("结果仅适用于已查文件，受病毒库和解包范围限制。", "secondary", wrap=True))
        if not report.matches:
            return
        rows = column(gap=0)
        self.result.append(rows)
        changed = {}

        def display(page):
            clear(rows)
            offset = page * 10
            for item, signature in report.matches[offset:offset+10]:
                if item not in changed:
                    action = button("隔离", lambda i=item: handle(i, page), "danger")
                elif changed[item]:
                    action = button("恢复", lambda i=item: handle(i, page))
                    signature += " · 已隔离"
                else:
                    action = label("已恢复", "secondary")
                rows.append(line(signature, f"~/{item.path} · {size(item.size)}", action))
            if len(report.matches) > 10:
                back = button("上一页", lambda: display(page-1))
                forth = button("下一页", lambda: display(page+1))
                back.set_sensitive(page > 0)
                forth.set_sensitive(offset+10 < len(report.matches))
                rows.append(box(back, label(f"第 {page+1} 页", hexpand=True), forth))

        def handle(item, page):
            key = changed.get(item)
            action = "恢复" if key else "隔离"
            note = ("文件可能仍有风险。恢复到原位置，不覆盖同名文件，仍移除可执行权限。"
                    if key else "移入个人隔离区并移除可执行权限。可在此处或“恢复与隔离”中恢复。")
            def execute():
                if key:
                    return storage.recover(self.home, key, item)
                return storage.stage(self.home, item)
            def done(result):
                changed[item] = result
                display(page)
                self.notify("已" + action + "所选文件。")
            self.confirm(action + "所选文件？", "~/" + item.path + "\n\n" + note, action,
                         lambda: self.run_job("正在" + action + "…", execute, done), danger=True)
        display(0)


def style():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(HERE / "style.css"))
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, 610)


def launch(monitor, page):
    program = "ming-monitor" if monitor else "ming-care"
    GLib.set_prgname(program)
    app = Adw.Application(application_id="os.ming.Monitor" if monitor else "os.ming.Care",
                          flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
    def command(application, args):
        requested = args.get_arguments()[1:]
        initial = requested[0] if requested else None
        inspect_now = initial == "check" and not monitor
        if inspect_now:
            initial = "home"
        window = application.get_active_window()
        if not window:
            style()
            window = Window(application, monitor, initial)
        elif initial:
            window.navigate(initial)
        window.present()
        if inspect_now and not window.busy:
            window.check()
        return 0
    app.connect("command-line", command)
    return app.run([program] + ([page] if page else []))
