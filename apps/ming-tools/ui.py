"""Single-session GTK4 shell with lazy page construction."""
import importlib.util
from pathlib import Path
import os
import sqlite3
import time

from agenda import Agenda
import journal
import media
from notebook import Notebook
from photos import Photos
from widgets import HERE, Gtk, Gdk, Adw, GLib, Gio, box, column, button, label, icon, choose, scroll


PAGES = {
    "notes": ("便签与待办", "铭笺"),
    "calendar": ("日历提醒", "铭记"),
    "photos": ("照片", "铭览"),
    "video": ("视频", "铭影"),
    "archive": ("压缩解压", "铭解"),
    "print": ("打印扫描", "铭印"),
}


def feature(name, title, subtitle):
    return box(icon(name, 70),
               column(label(title, "headline"), label(subtitle, "sub", wrap=True), gap=4, hexpand=True),
               css="banner", gap=20)


def line(title, detail, *actions):
    return box(column(label(title, "name"), label(detail, "sub", wrap=True), gap=4, hexpand=True),
               *actions, css="row")


class Video:
    def __init__(self, window):
        self.window = window
        self.video = self.subtitle = None
        self.name = label("尚未选择视频", "name", hexpand=True)
        self.sub = label("使用内嵌字幕或选择外挂字幕", "sub", hexpand=True)
        self.clear = button("移除", lambda: self.set_subtitle(None), visible=False)
        self.play = button("播放视频", lambda: self.launch(media.play), "primary", sensitive=False)
        self.assist = button("媒体助手", lambda: self.launch(media.assist), sensitive=False)
        self.widget = scroll(column(
            feature("video", "本地播放", "用 mpv 播放视频。按空格暂停，F 切换全屏，J 切换字幕。"),
            box(self.name, button("选择视频", self.open), css="row"),
            box(self.sub, self.clear, button("选择字幕", self.choose_subtitle), css="row"),
            box(self.play, self.assist, margin_top=6),
            label("媒体助手可以为选定片段生成字幕。是否发送音频，由你在助手中确认。", "sub", wrap=True),
            gap=15))

    def open(self):
        choose(self.window, "选择视频", self.load, extensions=media.VIDEOS)

    def load(self, paths):
        video = media.checked(paths[0], media.VIDEOS)
        subtitle = media.checked(paths[1], media.SUBTITLES) if len(paths) == 2 else None
        if len(paths) > 2:
            raise ValueError("请选择一个视频和一份可选字幕。")
        self.video = video
        self.name.set_text(video.name)
        self.name.set_tooltip_text(str(video))
        self.play.set_sensitive(True)
        self.assist.set_sensitive(True)
        self.set_subtitle(subtitle)

    def choose_subtitle(self):
        choose(self.window, "选择外挂字幕", lambda paths: self.set_subtitle(paths[0]), extensions=media.SUBTITLES)

    def set_subtitle(self, path):
        self.subtitle = media.checked(path, media.SUBTITLES) if path else None
        self.sub.set_text(path.name if path else "使用内嵌字幕或选择外挂字幕")
        self.sub.set_tooltip_text(str(path) if path else None)
        self.clear.set_visible(bool(path))

    def launch(self, kind):
        try:
            if kind == media.play:
                self.window.run(kind(self.video, self.subtitle), "mpv")
            else:
                self.window.run(kind(self.video), "媒体助手")
        except (OSError, ValueError):
            self.window.notify("找不到视频或字幕，请重新选择。")


class Archive:
    def __init__(self, window):
        self.window = window
        self.widget = scroll(column(
            feature("archive", "整理文件", "选择本机文件，在归档管理器中确认保存位置和格式。"),
            line("创建压缩包", "选择一个或多个文件，或打包整个文件夹。",
                 button("选文件夹", lambda: self.create("select_folder")),
                 button("选文件", lambda: self.create("open_multiple"), "primary")),
            line("查看与解压", "先查看包内文件，再选择解压位置。", button("打开压缩包", self.open)),
            line("归档管理器", "直接管理压缩包和其中的文件。", button("启动", lambda: self.load([]))),
            gap=14))

    def load(self, paths, create=False):
        self.window.run(media.archive(paths, create), "归档管理器（file-roller）")

    def open(self):
        choose(self.window, "打开压缩包", self.load)

    def create(self, kind):
        choose(self.window, "选择要压缩的内容", lambda paths: self.load(paths, True), kind=kind)


class Devices:
    def __init__(self, window):
        self.widget = scroll(column(
            feature("print", "打印与扫描", "先连接 USB 设备，或让设备与电脑接入同一网络。"),
            line("打印机与队列", "添加打印机，检查驱动、默认设备和等待中的任务。",
                 button("管理打印机", lambda: window.run(media.printer(), "打印机管理器（system-config-printer）"),
                        "primary")),
            line("USB 连接与驱动状态", "区分 USB 枚举、型号匹配和打印队列，连接设备后自动刷新。",
                 button("检测 USB 打印机", lambda: window.run(["/usr/local/bin/ming-printer-status"], "USB 打印机检测"))),
            line("扫描文档", "预览页面、调整扫描范围，保存为 PDF 或图片。",
                 button("打开扫描仪", lambda: window.run(["/usr/bin/simple-scan"], "文档扫描仪（simple-scan）"))),
            line("打印 PDF", "在铭阅中打开 PDF，再按 Ctrl+P 选择打印机。",
                 button("打开铭阅", lambda: window.run(["/usr/local/bin/ming-reader"], "铭阅"))),
            gap=14))


class Window(Adw.ApplicationWindow):
    def __init__(self, app, page="notes", files=()):
        super().__init__(application=app, default_width=948, default_height=618)
        self.add_css_class("tools")
        self.overlay = Adw.ToastOverlay()
        self.set_content(self.overlay)
        self.page = None
        self.nav = {}
        self.pages = {}
        self.closed = False
        self.notifications = True
        try:
            self.db = journal.Journal(journal.data_path())
        except (OSError, sqlite3.Error):
            self.db = None
        self.rail = column(label("常用工具", "brand"), css="rail", gap=5, width_request=158)
        for key, (name, brand) in PAGES.items():
            item = button("", lambda k=key: self.navigate(k), "nav", tooltip_text=brand)
            item.set_child(box(icon(key, 25), label(name), gap=10))
            self.nav[key] = item
            self.rail.append(item)
        mountains = Gtk.Picture.new_for_filename(str(HERE / "landscape.svg"))
        mountains.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.rail.append(Gtk.Box(vexpand=True))
        self.rail.append(mountains)
        self.header = Adw.HeaderBar()
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, self.header)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        self.heading = label("", "heading")
        self.header.set_title_widget(self.heading)
        self.stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False, vexpand=True, hexpand=True,
                               margin_start=20, margin_end=20, margin_top=9, margin_bottom=19)
        self.overlay.set_child(box(self.rail, column(self.header, self.stack, gap=0, hexpand=True), gap=0))
        self.manager = Adw.StyleManager.get_default()
        self.appearance = self.manager.connect("notify::dark", self.theme)
        self.theme()
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.key)
        self.add_controller(keys)
        self.connect("close-request", self.closing)
        self.navigate(page, files)
        self.next_check = 0
        self.clock = GLib.timeout_add_seconds(1, self.tick)
        self.tick()

    def theme(self, *_):
        if self.manager.get_dark():
            self.add_css_class("night")
        else:
            self.remove_css_class("night")

    def notify(self, message):
        if not self.closed:
            self.overlay.add_toast(Adw.Toast(title=message, timeout=5, use_markup=False))

    def run(self, argv, title):
        def finished(process, result):
            try:
                process.wait_check_finish(result)
            except GLib.Error:
                self.notify(f"{title} 未能完成操作，请检查组件或所选文件。")
        try:
            process = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDERR_SILENCE)
            process.wait_check_async(None, finished)
        except GLib.Error:
            self.notify(f"无法启动{title}，请检查是否已安装。")

    def tick(self):
        if self.page == "calendar" and self.db:
            self.pages["calendar"].tick()
        now = time.monotonic()
        if self.db and now >= self.next_check:
            self.next_check = now + 15
            try:
                count = len(self.db.collect_due(int(time.time())))
            except sqlite3.Error:
                self.next_check += 45
                self.notify("本机提醒暂时不可用，将自动重试。")
                return True
            if count:
                if self.page == "calendar":
                    self.pages["calendar"].refresh()
                text = f"有 {count} 项日历提醒已到时间，请打开日历查看。"
                self.notify(text)
                if self.notifications and os.access("/usr/bin/notify-send", os.X_OK):
                    self.run(["/usr/bin/notify-send", "日历提醒", text], "桌面通知")
        return True

    def key(self, _, key, code, state):
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        page = self.pages.get(self.page)
        if not page:
            return False
        if self.page == "notes":
            if page.panel.get_visible():
                if key == Gdk.KEY_Escape:
                    page.cancel_ai()
                    return True
                return False
            if ctrl and key in (Gdk.KEY_n, Gdk.KEY_f, Gdk.KEY_s):
                {Gdk.KEY_n: page.new, Gdk.KEY_f: page.search.grab_focus, Gdk.KEY_s: page.flush}[key]()
                return True
        if ctrl and key == Gdk.KEY_o and hasattr(page, "open") and self.page != "notes":
            page.open()
            return True
        if self.page == "photos" and key in (Gdk.KEY_Left, Gdk.KEY_Right):
            page.step(-1 if key == Gdk.KEY_Left else 1)
            return True
        return False

    def open_note(self, key):
        self.navigate("notes")
        self.pages["notes"].open(key)

    def navigate(self, name, files=()):
        if name not in PAGES:
            return
        if self.page == "notes" and self.db:
            notes = self.pages["notes"]
            if not notes.flush():
                return
            notes.cancel_ai()
        if self.page == "calendar" and self.db:
            self.pages["calendar"].reset()
        if self.page:
            self.nav[self.page].remove_css_class("selected")
        self.page = name
        self.nav[name].add_css_class("selected")
        title, brand = PAGES[name]
        self.set_title(f"{title} · {brand}")
        self.set_icon_name("ming-" + name)
        self.heading.set_text(f"{title}   ·   {brand}")
        if not self.stack.get_child_by_name(name):
            if not self.db and name in ("notes", "calendar"):
                node = label("无法读取本机便签。请检查个人文件夹的权限和可用空间后重新打开。", "sub", wrap=True)
            else:
                factory = {"notes": Notebook, "calendar": Agenda, "photos": Photos,
                           "video": Video, "archive": Archive, "print": Devices}[name]
                self.pages[name] = factory(self)
                node = self.pages[name].widget
            self.stack.add_named(node, name)
        page = self.pages.get(name)
        if name == "notes" and page:
            if page.current and page.current["revision"] != self.db.fetch(page.current["id"])["revision"]:
                page.load(page.current["id"])
            else:
                page.refresh()
        if name == "calendar" and page:
            page.refresh()
        self.stack.set_visible_child_name(name)
        if files and name in ("photos", "video", "archive"):
            try:
                page.load(files)
            except (OSError, ValueError) as error:
                self.notify(str(error) if isinstance(error, ValueError) else "无法读取文件，请检查权限。")

    def closing(self, *_):
        if "photos" in self.pages and self.pages["photos"].saving:
            self.notify("正在保存图片，请稍候。")
            return True
        if "notes" in self.pages:
            notes = self.pages["notes"]
            if not notes.flush():
                return True
            notes.cancel_ai()
        if "photos" in self.pages:
            self.pages["photos"].close()
        GLib.source_remove(self.clock)
        self.manager.disconnect(self.appearance)
        self.closed = True
        if self.db:
            self.db.db.close()
        return False


def style():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(HERE / "style.css"))
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, 610)


def launch(page, files):
    GLib.set_prgname("ming-tools")
    app = Adw.Application(application_id="os.ming.Tools", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)

    def command(application, args):
        requested = args.get_arguments()[1:]
        initial = requested[0] if requested and requested[0] in PAGES else "notes"
        paths = [Path(p) for p in requested[1:]]
        window = application.get_active_window()
        if not window:
            style()
            window = Window(application, initial, paths)
        else:
            window.navigate(initial, paths)
        window.present()
        return 0

    app.connect("command-line", command)
    return app.run(["ming-tools", page, *map(str, files)])
