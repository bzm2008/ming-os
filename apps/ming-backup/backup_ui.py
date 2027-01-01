"""Native, demand-driven Ming Backup wizard."""
import errno
from pathlib import Path
import threading
import time

import importlib.util
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from backup_engine import BackupError, preview, execute
from windows_import import GROUPS

HERE = Path(__file__).resolve().parent
PAGES = {
    "backup": ("备份", "给重要文件留一份副本", "选一个文件夹，备份到本机或外接硬盘。写入后会逐个校验文件。",
               "要备份的文件夹", "包含子目录和隐藏文件，跳过链接与其他挂载点。", "开始备份"),
    "restore": ("恢复", "先检查，再恢复", "先核对每个文件的 SHA-256，再把副本恢复到新文件夹。原文件保持不变。",
                "铭备 ZIP 文件", "请选择自己创建或来自可信来源的备份。", "开始恢复"),
    "migrate": ("Windows 迁移", "把熟悉的资料带过来", "只读所选的 Windows 用户文件夹。不会运行程序、安装字体或更改浏览器。",
                "Windows 用户文件夹", "打开 Windows 磁盘 → Users，选中自己的用户名文件夹。", "开始迁移"),
}
PER_PAGE = 6


def box(*widgets, v=False, gap=10, css=None, **kw):
    container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if v else Gtk.Orientation.HORIZONTAL,
                        spacing=gap, **kw)
    if css:
        container.add_css_class(css)
    for child in widgets:
        container.append(child)
    return container


def label(text, css=None, wrap=False, **kw):
    node = Gtk.Label(label=text, xalign=0, **kw)
    if wrap:
        node.set_wrap(True)
        node.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    else:
        node.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
    if css:
        node.add_css_class(css)
    return node


def symbol(name, pixels=20):
    return Gtk.Image(icon_name=name, pixel_size=pixels, valign=Gtk.Align.CENTER)


def button(text, callback, css=None):
    widget = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
    if css:
        widget.add_css_class(css)
    widget.connect("clicked", lambda _: callback())
    return widget


def size(count):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if count < 1024 or unit == "TiB":
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1024


def error_message(exc):
    if isinstance(exc, BackupError):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "无权读取来源或写入目标。请选择自己可以访问的文件夹。"
    if isinstance(exc, OSError):
        return {errno.ENOSPC: "磁盘空间不足，请更换保存位置。",
                errno.EROFS: "目标磁盘只读，请更换保存位置。",
                errno.EFBIG: "目标磁盘不支持这么大的文件，请改用其他磁盘。",
                errno.EEXIST: "目标磁盘无法区分同名文件，请换用其他磁盘。",
                errno.ENOENT: "未找到文件或磁盘，请检查连接并重新选择。"
                }.get(exc.errno, "读写失败。请检查磁盘连接、文件名和访问权限。")
    return "操作未完成，请检查所选位置并重新预览。"


class Window(Adw.ApplicationWindow):
    def __init__(self, app, mode):
        super().__init__(application=app, title="铭备 · 备份与恢复", default_width=848, default_height=635)
        self.add_css_class("backup")
        self.plan = None
        self.busy = False
        self.failure = None
        self.choices = {"Desktop", "Documents", "Pictures", "bookmarks"}
        self.mode = None
        self.tabs = {}
        self.theme = Adw.StyleManager.get_default()
        self.theme_id = self.theme.connect("notify::dark", self.theme_changed)
        self.theme_changed()
        header = Adw.HeaderBar()
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        self.logo = Gtk.Image(pixel_size=31)
        header.pack_start(box(self.logo, label("铭备", "brand"), gap=4))
        self.nav = box(css="nav", gap=0, valign=Gtk.Align.CENTER)
        for key, titles in PAGES.items():
            tab = Gtk.ToggleButton(label=titles[0])
            if self.tabs:
                tab.set_group(self.tabs["backup"])
            tab.connect("toggled", self.switch, key)
            self.tabs[key] = tab
            self.nav.append(tab)
        header.set_title_widget(self.nav)
        self.body = box(v=True, gap=15, margin_start=24, margin_end=24, margin_top=9, margin_bottom=20)
        self.scroll = Gtk.ScrolledWindow(child=Adw.Clamp(child=self.body, maximum_size=860),
                                        hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        self.hint = label("", "sub", wrap=True, hexpand=True)
        self.back = button("上一步", self.previous)
        self.action = button("", self.next, "primary")
        self.progress = Gtk.ProgressBar(visible=False)
        self.status = label("", "warning", wrap=True, visible=False, margin_start=24, margin_end=24,
                            margin_bottom=8)
        footer = box(box(self.hint, self.progress, v=True, gap=6, hexpand=True), self.back,
                     self.action, css="footer", gap=12)
        self.set_content(box(header, self.scroll, self.status, Gtk.Separator(), footer, v=True, gap=0))
        self.connect("close-request", self.closing)
        self.tabs[mode].set_active(True)

    def theme_changed(self, *_):
        if self.theme.get_dark():
            self.add_css_class("dark")
        else:
            self.remove_css_class("dark")

    def closing(self, *_):
        if self.busy:
            self.previous()
            return True
        self.theme.disconnect(self.theme_id)
        return False

    def switch(self, tab, mode):
        if tab.get_active() and not self.busy:
            self.mode = mode
            name = "ming-migrate" if mode == "migrate" else "ming-backup"
            self.set_icon_name(name)
            self.logo.set_from_file(str(HERE / (name + ".svg")))
            self.set_title("Windows 迁移助手" if mode == "migrate" else "铭备 · 备份与恢复")
            self.source = self.destination = None
            self.setup()

    def reset(self, stage):
        self.stage = stage
        while child := self.body.get_first_child():
            self.body.remove(child)
        self.status.set_visible(False)
        self.back.set_visible(stage != "setup")
        self.back.set_sensitive(True)
        self.back.set_label("上一步")
        self.action.set_sensitive(True)
        self.scroll.get_vadjustment().set_value(0)

    def hero(self, title, description):
        image = Gtk.Picture.new_for_filename(str(HERE / "scenery.svg"))
        image.set_size_request(160, 124)
        image.set_content_fit(Gtk.ContentFit.CONTAIN)
        image.set_halign(Gtk.Align.END)
        self.body.append(box(box(label(title, "title", wrap=True), label(description, "sub", wrap=True),
                                 v=True, gap=7, valign=Gtk.Align.CENTER, hexpand=True),
                             image, css="hero", gap=2, overflow=Gtk.Overflow.HIDDEN))

    def row(self, title, detail, glyph, action=None):
        icon = symbol(glyph)
        icon.add_css_class("glyph")
        text = label(detail, "sub", hexpand=True)
        text.set_tooltip_text(detail)
        row = box(icon, box(label(title, "heading"), text, v=True, gap=3,
                            hexpand=True, valign=Gtk.Align.CENTER), gap=13, css="row")
        if action:
            row.append(action)
        return row

    def setup(self):
        self.reset("setup")
        self.plan = None
        _, title, description, source_title, source_hint, _ = PAGES[self.mode]
        self.hero(title, description)
        self.pick_source = button("更换" if self.source else "选择来源", lambda: self.choose(True), "pick")
        self.pick_target = button("更换" if self.destination else "选择位置", lambda: self.choose(False), "pick")
        self.pick_source.set_tooltip_text(source_title)
        self.pick_target.set_tooltip_text("选择保存位置")
        self.body.append(box(
            self.row(source_title, str(self.source or source_hint),
                     "package-x-generic-symbolic" if self.mode == "restore" else "folder-symbolic",
                     self.pick_source), Gtk.Separator(),
            self.row("保存位置", str(self.destination or "可在选择窗口的侧栏打开已连接的外接硬盘。"),
                     "drive-harddisk-symbolic", self.pick_target), v=True, css="card", gap=0))
        if self.mode == "migrate":
            self.checks = {}
            grid = Gtk.Grid(column_homogeneous=True, row_spacing=7, column_spacing=6)
            for i, (key, name) in enumerate(GROUPS.items()):
                check = Gtk.CheckButton(label=name, active=key in self.choices)
                check.connect("toggled", self.toggle, key)
                self.checks[key] = check
                grid.attach(check, i % 3, i // 3, 1, 1)
            self.body.append(box(grid, label("软件建议只按桌面、下载和开始菜单的文件名推测。不会复制 EXE、MSI 或快捷方式。",
                                             "sub", wrap=True), v=True, css="card", gap=9,
                                 margin_bottom=2))
            grid.set_margin_top(10)
            grid.get_parent().get_last_child().set_margin_bottom(10)
        else:
            note = ("备份包未加密。请妥善保管，不要把唯一的副本留在同一块硬盘上。"
                    if self.mode == "backup" else "遇到同名文件夹会自动改名，预览后才会写入。校验通过不代表文件来源可信。")
            self.body.append(box(symbol("dialog-information-symbolic", 17), label(note, "sub", wrap=True)))
        self.hint.set_text("第 1 步　选择来源与保存位置")
        self.action.set_label("预览文件")
        self.ready()

    def toggle(self, check, key):
        if check.get_active():
            self.choices.add(key)
        else:
            self.choices.discard(key)
        self.ready()

    def ready(self):
        self.action.set_sensitive(bool(self.source and self.destination
                                       and (self.mode != "migrate" or self.choices)))

    def choose(self, source):
        opening = source and self.mode == "restore"
        dialog = Gtk.FileDialog(title=PAGES[self.mode][3] if source else "选择保存位置", modal=True)
        if opening:
            archive = Gtk.FileFilter()
            archive.set_name("铭备 ZIP 文件")
            archive.add_suffix("zip")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(archive)
            dialog.set_filters(filters)

        def selected(chooser, result):
            try:
                file = (chooser.open_finish(result) if opening else chooser.select_folder_finish(result))
                path = file.get_path()
                if not path:
                    self.warn("请选择已挂载的本地或外接磁盘。")
                    return
                if source:
                    self.source = Path(path)
                else:
                    self.destination = Path(path)
                self.setup()
            except GLib.Error as error:
                if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                    self.warn("无法打开选择窗口，请重试。")

        if opening:
            dialog.open(self, None, selected)
        else:
            dialog.select_folder(self, None, selected)

    def warn(self, text):
        self.status.set_text(text)
        self.status.set_visible(True)

    def review(self, plan):
        self.reset("review")
        self.plan = plan
        verb = PAGES[self.mode][0]
        self.body.append(box(label(f"{verb}预览", "title", hexpand=True),
                             label(f"{len(plan.entries)} 个文件　{size(plan.total)}", "info")))
        summary = ("备份已通过逐文件校验" if self.mode == "restore" else
                   "将创建未加密的 ZIP 备份" if self.mode == "backup" else "只复制所选资料，不安装应用")
        headline = "已改名，保留原有文件" if plan.collision else summary
        self.body.append(box(self.row(headline, str(plan.output), "folder-new-symbolic"),
                             Gtk.Separator(),
                             label(f"预计需要 {size(plan.required)}　 · 　可用空间 {size(plan.free)}", "sub",
                                   margin_top=8, margin_bottom=8), css="card", gap=0, v=True))
        notes = list(plan.notes)
        if plan.skipped:
            notes.insert(0, f"跳过 {plan.skipped} 项（链接、其他挂载点或不支持的项目）。")
        if notes:
            self.body.append(label("\n".join(notes), "sub", wrap=True))
        self.files = box(v=True, gap=0, css="card")
        self.body.append(self.files)
        self.list_files(0)
        self.hint.set_text("第 2 步　确认清单和保存位置，原文件保持不变。")
        self.action.set_label(PAGES[self.mode][5])
        if plan.free < plan.required:
            self.warn("保存位置空间不足。请返回上一步，改选其他磁盘。")
            self.action.set_sensitive(False)

    def list_files(self, page):
        while child := self.files.get_first_child():
            self.files.remove(child)
        entries = self.plan.entries
        for entry in entries[page * PER_PAGE:(page + 1) * PER_PAGE]:
            title = label(entry.path, hexpand=True, selectable=True)
            title.set_tooltip_text(entry.path)
            self.files.append(box(symbol("text-x-generic-symbolic", 16), title, label(size(entry.size), "sub"),
                                  css="file"))
        pages = (len(entries) + PER_PAGE - 1) // PER_PAGE
        if pages > 1:
            prior = button("上一页", lambda: self.list_files(page - 1))
            prior.set_sensitive(page > 0)
            after = button("下一页", lambda: self.list_files(page + 1))
            after.set_sensitive(page + 1 < pages)
            self.files.append(box(label(f"第 {page + 1} 页，共 {pages} 页", "sub", hexpand=True),
                                  prior, after, margin_top=4, margin_bottom=7))

    def completed(self, path):
        self.reset("done")
        backup = self.mode == "backup"
        self.hero(PAGES[self.mode][0] + "完成", f"已回读并校验 {len(self.plan.entries)} 个文件，共 {size(self.plan.total)}。")
        self.body.append(box(self.row("已保存到", str(path), "emblem-ok-symbolic"),
                             css="card", v=True))
        self.body.append(label(str(path), "sub", selectable=True, wrap=True))
        if self.plan.skipped:
            self.body.append(label(f"另有 {self.plan.skipped} 项已跳过，原件仍在原处。", "attention"))
        if backup:
            self.body.append(label("恢复时，在「恢复」中选择这个 ZIP 文件。请保留原件并妥善保存未加密的备份。",
                                   "sub", wrap=True))
        if self.mode == "migrate":
            self.body.append(label("可将「网页书签.html」导入浏览器。软件建议仅供参考，字体使用前请核对授权。",
                                   "sub", wrap=True))
        self.hint.set_text("第 3 步　副本已校验")
        self.back.set_label("完成")
        self.action.set_label("打开所在文件夹")

    def previous(self):
        if self.busy:
            self.cancel.set()
            self.back.set_sensitive(False)
            self.hint.set_text("正在安全取消…")
        else:
            if self.stage == "done":
                self.source = self.destination = None
            self.setup()

    def next(self):
        if self.busy:
            return
        if self.stage == "done":
            folder = self.destination if self.mode == "backup" else self.plan.output
            try:
                Gio.AppInfo.launch_default_for_uri(folder.as_uri(), None)
            except GLib.Error:
                self.warn("无法打开文件管理器。请复制上方路径手动打开。")
            return
        mode, source, target, choices = self.mode, self.source, self.destination, tuple(self.choices)
        if self.stage == "setup":
            self.run_job(lambda update: preview(mode, source, target, choices, update), self.review)
        else:
            plan = self.plan
            self.run_job(lambda update: execute(plan, update), self.completed)

    def run_job(self, work, on_done):
        self.busy = True
        self.failure = None
        self.body.set_sensitive(False)
        self.nav.set_sensitive(False)
        self.action.set_sensitive(False)
        self.back.set_visible(True)
        self.back.set_label("取消")
        self.hint.set_text("正在准备…")
        self.progress.set_visible(True)
        self.progress.set_fraction(0)
        self.cancel = threading.Event()
        last = 0

        def repaint(message, done, total):
            if self.busy and not self.cancel.is_set():
                self.hint.set_text(message + (f"　{size(done)} / {size(total)}" if total else "…"))
                if total:
                    self.progress.set_fraction(done / total)
                else:
                    self.progress.pulse()
            return False

        def update(message, done=0, total=0):
            nonlocal last
            if self.cancel.is_set():
                raise BackupError("已取消，原文件保持不变。")
            now = time.monotonic()
            if now - last > .1:
                last = now
                GLib.idle_add(repaint, message, done, total)

        def finish(result, error):
            self.busy = False
            self.body.set_sensitive(True)
            self.nav.set_sensitive(True)
            self.progress.set_visible(False)
            if error is not None:
                self.failure = error
                self.setup()
                self.warn(error_message(error))
            else:
                on_done(result)
            return False

        def worker():
            try:
                result = work(update)
            except Exception as exc:
                GLib.idle_add(finish, None, exc)
            else:
                GLib.idle_add(finish, result, None)
        threading.Thread(target=worker, name="ming-backup-io").start()


def style():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(HERE / "style.css"))
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider, 610)


def launch(mode):
    program = "ming-migrate" if mode == "migrate" else "ming-backup"
    app = Adw.Application(application_id="os.ming.Backup", flags=Gio.ApplicationFlags.NON_UNIQUE)

    def activate(application):
        style()
        Window(application, mode).present()

    app.connect("activate", activate)
    return app.run([program])
