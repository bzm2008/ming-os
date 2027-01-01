#!/usr/bin/python3 -I
"""铭阅 · A single-page Poppler viewer, one GTK window per local file."""
import importlib.util
import json
import math
from pathlib import Path
import sys
import threading

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Poppler", "0.18")
gi.require_foreign("cairo")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango, Poppler

import reader
import summary


def style():
    terrace = Path("/usr/share/backgrounds/ming/terrace.png")
    if HERE.parent != Path("/usr/local/lib/ming-os"):
        terrace = HERE.parents[1] / "desktop/design/wallpapers/terrace.png"
    backdrop = f'url("{terrace.as_uri()}")' if terrace.is_file() else "none"
    provider = Gtk.CssProvider()
    provider.load_from_data((HERE / "style.css").read_text().replace("__TERRACE__", backdrop).encode())
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def box(*widgets, vertical=False, css="", gap=8, **options):
    group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                    spacing=gap, **options)
    if css:
        group.add_css_class(css)
    for widget in widgets:
        group.append(widget)
    return group


def label(text, css="muted", **options):
    return Gtk.Label(label=text, xalign=0, css_classes=[css], **options)


def action(title, callback, icon=None, css="flat"):
    button = Gtk.Button(css_classes=[css])
    if icon:
        button.set_icon_name(icon)
        button.set_tooltip_text(title)
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
    else:
        button.set_label(title)
    button.connect("clicked", lambda _: callback())
    return button


def scroll(child):
    return Gtk.ScrolledWindow(child=child, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)


def text_view(content, editable=False):
    view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, editable=editable,
                        top_margin=18, bottom_margin=18, left_margin=20, right_margin=20,
                        pixels_below_lines=5)
    buf = view.get_buffer()
    buf.set_text(content)
    buf.place_cursor(buf.get_start_iter())
    return view


def print_job(document, page, title):
    job = Gtk.PrintOperation()
    job.set_job_name(title)
    job.set_unit(Gtk.Unit.POINTS)
    job.set_n_pages(document.get_n_pages())
    job.set_current_page(page - 1)

    def render(operation, context, index):
        try:
            source = document.get_page(index)
            width, height = reader.page_size(source)
            factor = min(context.get_width() / width, context.get_height() / height)
            cr = context.get_cairo_context()
            cr.translate((context.get_width() - width * factor) / 2,
                         (context.get_height() - height * factor) / 2)
            cr.scale(factor, factor)
            source.render_for_printing(cr)
        except (GLib.Error, ValueError):
            operation.cancel()
            job.page_failed = True

    job.page_failed = False
    job.connect("draw-page", render)
    return job


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="铭阅 · PDF 阅读器", icon_name="ming-reader")
        self.set_default_size(930, 678)
        self.add_css_class("ming-reader")
        self.theme = Adw.StyleManager.get_default()
        self.theme_id = self.theme.connect("notify::dark", self.update_theme)
        self.update_theme()
        self.closed = False
        self.child = self.notes = self.document = self.detail = None
        self.busy = False
        self.hits = []
        self.match = self.find_job = 0
        self.drag = self.zoom = None
        self.scale = 1.0
        self.stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self.toast = Adw.ToastOverlay(child=self.stack)
        self.set_content(self.toast)
        self.connect("close-request", self.close_window)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.keys)
        self.add_controller(keys)

        self.hint = label("支持搜索、逐页批注与打印。原件始终只读。", wrap=True, justify=Gtk.Justification.CENTER)
        self.choose = action("打开 PDF", self.open_files, css="primary")
        self.choose.set_halign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_file(str(HERE / "ming-reader.svg"))
        icon.set_pixel_size(84)
        hero = box(icon, label("铭阅", "identity", halign=Gtk.Align.CENTER), self.hint, self.choose,
                   vertical=True, gap=16, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER,
                   vexpand=True, css="welcome")
        home_header = Adw.HeaderBar()
        self.window_controls = None
        self.detail_header = None
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, home_header)
            # A standalone updated app may still have the 27.0.1 helper.
            self.window_controls = csd if callable(getattr(csd, "detach", None)) else None
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        self.home = box(home_header, hero, vertical=True, css="home")
        self.stack.add_child(self.home)
        self.create_book()

    def update_theme(self, *_):
        (self.add_css_class if self.theme.get_dark() else self.remove_css_class)("night")

    def inform(self, text):
        self.toast.add_toast(Adw.Toast(title=text, use_markup=False, timeout=4))

    def close_window(self, *_):
        if self.detail and self.unsaved():
            self.discard(self.close)
            return True
        self.closed = True
        self.theme.disconnect(self.theme_id)
        self.cancel_search()
        self.cancel_ai()
        return False

    def create_book(self):
        header = Adw.HeaderBar()
        if self.window_controls:
            self.window_controls.attach(self, header)
        self.name = label("", "heading", ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=28)
        header.set_title_widget(self.name)
        header.pack_start(action("打开 PDF  (Ctrl+O)", self.open_files, "document-open-symbolic"))
        header.pack_start(action("查找  (Ctrl+F)", self.toggle_find, "system-search-symbolic"))
        self.print_button = action("打印原件，不含本机批注  (Ctrl+P)", self.start_print, "document-print-symbolic")
        header.pack_end(self.print_button)
        self.extract = action("选取文字", self.select_text)
        self.extract.set_tooltip_text("选取本页文字、复制或提取 AI 要点")
        header.pack_end(self.extract)

        self.query = Gtk.Entry(hexpand=True, placeholder_text="在 PDF 中查找", max_length=256,
                               primary_icon_name="system-search-symbolic")
        self.query.connect("activate", lambda _: self.find(1))
        self.query.connect("changed", lambda _: self.reset_hits())
        self.matches = label("按回车查找")
        self.searchbar = box(self.query, self.matches, action("上一处", lambda: self.find(-1), "go-up-symbolic"),
                             action("下一处", lambda: self.find(1), "go-down-symbolic"),
                             action("退出查找", self.toggle_find, "window-close-symbolic"),
                             css="search", visible=False)

        self.sheet = Gtk.DrawingArea(hexpand=True, vexpand=True, focusable=True)
        self.sheet_resize_idle = 0
        self.sheet.set_draw_func(self.draw)
        self.sheet.connect("resize", self.resize)
        gesture = Gtk.GestureDrag()
        gesture.connect("drag-begin", self.drag_start)
        gesture.connect("drag-update", self.drag_move)
        gesture.connect("drag-end", self.drag_end)
        self.sheet.add_controller(gesture)
        self.viewport = Gtk.ScrolledWindow(child=self.sheet, vexpand=True, hexpand=True,
                                           css_classes=["desk"])
        # Capture contacts in fixed viewport coordinates before the scroller
        # and document selection compete for them. Wheel input is untouched.
        touch_area = box(self.viewport, gap=0)
        self.pinch_origin = self.pan_origin = None
        # A grouped single-contact gesture rejects the second sequence for
        # both controllers. Keep it exclusive to the pointer-emulating finger
        # and let zoom claim both contacts when detected.
        pan = Gtk.GestureDrag(touch_only=True, exclusive=True)
        pan.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        pan.connect("drag-begin", self.pan_begin)
        pan.connect("drag-update", self.pan_update)
        pan.connect("drag-end", self.pan_end)
        pan.connect("cancel", self.pan_end)
        touch_area.add_controller(pan)
        zoom = Gtk.GestureZoom()
        zoom.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        zoom.connect("begin", self.pinch_begin)
        zoom.connect("scale-changed", self.pinch_scale)
        zoom.connect("end", self.pinch_end)
        zoom.connect("cancel", self.pinch_end)
        touch_area.add_controller(zoom)
        self.note_list = box(vertical=True)
        self.note_count = label("", "heading", hexpand=True)
        self.undo = action("撤销上次批注更改  (Ctrl+Z)", self.revert, "edit-undo-symbolic")
        self.annotate = action("添加本页批注", self.edit_note, css="primary")
        self.sidebar = box(box(self.note_count, self.undo), self.annotate, scroll(self.note_list),
                           label("仅保存在本机，打印时不包含批注。", wrap=True, max_width_chars=16),
                           css="sidebar", vertical=True, width_request=235, gap=12, visible=False)
        self.show_notes = Gtk.ToggleButton(label="批注", css_classes=["notes"])
        self.show_notes.connect("toggled", lambda toggle: self.sidebar.set_visible(toggle.get_active()))
        self.prev = action("上一页  (←)", lambda: self.go(self.number - 1), "go-previous-symbolic")
        self.next = action("下一页  (→)", lambda: self.go(self.number + 1), "go-next-symbolic")
        self.jump = Gtk.Entry(width_chars=4, max_width_chars=6, max_length=6, xalign=0.5,
                              tooltip_text="输入页码并按回车  (Ctrl+L)", input_purpose=Gtk.InputPurpose.DIGITS)
        self.jump.connect("activate", self.jump_to_page)
        self.total = label("")
        self.zoom_label = action("适应宽度", lambda: self.set_zoom(None))
        self.zoom_label.set_tooltip_text("恢复适应宽度  (Ctrl+0)")
        tools = Gtk.CenterBox(css_classes=["bottom"])
        tools.set_start_widget(box(action("缩小", lambda: self.adjust_zoom(-1), "zoom-out-symbolic"),
                                   self.zoom_label, action("放大", lambda: self.adjust_zoom(1), "zoom-in-symbolic"), gap=1))
        tools.set_center_widget(box(self.prev, self.jump, self.total, self.next))
        tools.set_end_widget(self.show_notes)
        self.progress = Gtk.ProgressBar()
        self.book = box(header, self.searchbar, box(touch_area, self.sidebar, gap=0),
                        self.progress, tools, vertical=True, gap=0)
        self.stack.add_child(self.book)

    def open_files(self):
        dialog = Gtk.FileChooserNative(title="打开本机 PDF", action=Gtk.FileChooserAction.OPEN,
                                       transient_for=self, modal=True, select_multiple=True)
        pdf = Gtk.FileFilter()
        pdf.set_name("PDF 文档")
        pdf.add_mime_type("application/pdf")
        dialog.add_filter(pdf)

        def response(chooser, result):
            if result == Gtk.ResponseType.ACCEPT:
                files = chooser.get_files()
                paths = [files.get_item(i).get_path() for i in range(files.get_n_items())]
                open_windows(self.get_application(), paths, self)
            chooser.destroy()

        dialog.connect("response", response)
        dialog.show()

    def load(self, path):
        self.busy = True
        self.choose.set_sensitive(False)
        self.hint.set_text("正在打开本机 PDF…")

        def worker():
            try:
                name, digest, data = reader.snapshot(path)
                document = Poppler.Document.new_from_bytes(GLib.Bytes.new(data), None)
                if not 1 <= document.get_n_pages() <= 999999:
                    raise ValueError("文档页数超出可显示范围。")
                reader.page_size(document.get_page(0))
                GLib.idle_add(self.loaded, name, digest, document)
            except ValueError as error:
                GLib.idle_add(self.failed, str(error))
            except (GLib.Error, OSError, OverflowError):
                GLib.idle_add(self.failed, "无法打开文件。请检查权限、文件是否完整或是否已加密。")

        threading.Thread(target=worker, daemon=True).start()

    def failed(self, reason):
        if not self.closed:
            self.busy = False
            self.choose.set_sensitive(True)
            self.hint.set_text(reason)

    def loaded(self, name, digest, document):
        if self.closed:
            return
        self.busy = False
        self.document = document
        self.count = document.get_n_pages()
        self.name.set_text(name)
        self.set_title(name + " · 铭阅")
        self.total.set_text(f"/  {self.count}")
        permissions = document.get_permissions()
        self.copy_allowed = bool(permissions & Poppler.Permissions.OK_TO_COPY)
        self.extract.set_sensitive(self.copy_allowed)
        self.print_button.set_sensitive(bool(permissions & Poppler.Permissions.OK_TO_PRINT))
        try:
            self.notes = reader.Notebook(digest, self.count)
        except (OSError, ValueError):
            self.inform("本机批注无法读取。原批注已保留，仍可阅读文档。")
            self.show_notes.set_sensitive(False)
        self.stack.set_visible_child(self.book)
        self.go(1)
        self.rebuild_notes()

    def go(self, number, *, finding=False):
        if not 1 <= number <= self.count:
            return False
        try:
            page = self.document.get_page(number - 1)
            self.width, self.height = reader.page_size(page)
        except (ValueError, GLib.Error):
            self.inform("无法显示这一页，请尝试其他页码。")
            return False
        if not finding:
            self.reset_hits()
        self.page, self.number = page, number
        self.drag = self.pinch_origin = self.pan_origin = None
        self.jump.set_text(str(number))
        self.prev.set_sensitive(number > 1)
        self.next.set_sensitive(number < self.count)
        self.progress.set_fraction(number / self.count)
        self.set_zoom(self.zoom)
        self.viewport.get_vadjustment().set_value(0)
        self.viewport.get_hadjustment().set_value(0)
        if not finding:
            self.sheet.grab_focus()
        self.note_status()
        return True

    def jump_to_page(self, entry):
        number = entry.get_text()
        if not number.isdecimal() or not self.go(int(number)):
            entry.set_text(str(self.number))
            self.inform(f"请输入 1 至 {self.count} 的页码。")

    def adjust_zoom(self, direction):
        self.set_zoom(max(0.25, min(4, self.scale * 1.2 ** direction)))

    def set_zoom(self, zoom):
        self.zoom = zoom
        self.sheet.set_content_width(math.ceil(self.width * zoom) + 48 if zoom else 0)
        self.resize(self.sheet, self.sheet.get_width(), 0)
        self.sheet.queue_draw()

    def resize(self, sheet, width, _height):
        if not self.document:
            return
        factor = self.zoom or min(2.0, max(1, width - 48) / self.width)
        # Bound the Cairo surface on very large sheets.
        self.scale = min(factor, 12000 / max(self.height, self.width))
        # The initial fit is calculated inside GTK's size allocation. A
        # content-height request there can be consumed by that same pass,
        # leaving the scroll extent equal to one viewport on a tall PDF.
        if not self.sheet_resize_idle:
            self.sheet_resize_idle = GLib.idle_add(self.measure_sheet)
        self.zoom_label.set_label(f"{round(self.scale * 100)}%" if self.zoom else "适应宽度")

    def measure_sheet(self):
        self.sheet_resize_idle = 0
        if not self.closed and self.document:
            height = math.ceil(self.height * self.scale) + 48
            if self.sheet.get_content_height() != height:
                self.sheet.set_content_height(height)
        return False

    def offset(self, width):
        return (width - self.width * self.scale) / 2, 24

    def draw(self, _, cr, width, height):
        if not self.document:
            return
        x, y = self.offset(width)
        cr.translate(x, y)
        cr.scale(self.scale, self.scale)
        cr.set_source_rgba(0.06, 0.17, 0.13, 0.10)
        for pad in (1, 3, 6):
            cr.rectangle(-pad / 2, 1, self.width + pad, self.height + pad)
            cr.fill()
        cr.rectangle(0, 0, self.width, self.height)
        cr.clip()
        cr.set_source_rgb(1, 1, 1)
        cr.paint()
        self.page.render(cr)
        for index, hit in enumerate(self.hits):
            cr.set_source_rgba(1, 0.64 if index == self.match else 0.87, 0.08, 0.48)
            cr.rectangle(hit.x1, self.height - hit.y2, hit.x2 - hit.x1, hit.y2 - hit.y1)
            cr.fill()
        if self.drag:
            x, y, dx, dy = self.drag
            cr.set_source_rgba(0.02, 0.68, 0.53, 0.23)
            cr.rectangle(x, y, dx, dy)
            cr.fill()

    def pan_begin(self, gesture, _x, _y):
        if not self.document or self.pinch_origin is not None:
            return
        self.pan_origin = (self.viewport.get_hadjustment().get_value(),
                           self.viewport.get_vadjustment().get_value())

    def pan_update(self, gesture, dx, dy):
        if self.pan_origin is not None and self.pinch_origin is None:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            x, y = self.pan_origin
            self.viewport.get_hadjustment().set_value(x - dx)
            self.viewport.get_vadjustment().set_value(y - dy)

    def pan_end(self, *_):
        self.pan_origin = None

    def pinch_begin(self, gesture, _sequence):
        if not self.document:
            return
        self.drag = self.pan_origin = None
        self.pinch_origin = self.scale
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def pinch_scale(self, gesture, factor):
        if self.pinch_origin is None or not math.isfinite(factor) or factor <= 0:
            return
        # GTK reports the ratio from the beginning, not the previous event.
        scale = max(0.25, min(4.0, self.pinch_origin * factor,
                             12000 / max(self.width, self.height)))
        if abs(scale - self.scale) >= 0.002:
            self.set_zoom(scale)

    def pinch_end(self, *_):
        self.pinch_origin = None

    def drag_start(self, gesture, x, y):
        # A finger scrolls the viewport. Keep mouse selection, and leave
        # text extraction available through the explicit permission-aware UI.
        if gesture.get_current_sequence() is not None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        if self.copy_allowed:
            left, top = self.offset(self.sheet.get_width())
            self.drag = ((x - left) / self.scale, (y - top) / self.scale, 0, 0)

    def drag_move(self, gesture, dx, dy):
        if self.drag:
            self.drag = (*self.drag[:2], dx / self.scale, dy / self.scale)
            self.sheet.queue_draw()

    def drag_end(self, gesture, dx, dy):
        if not self.drag:
            return
        x, y = self.drag[:2]
        self.drag = None
        self.sheet.queue_draw()
        if abs(dx) + abs(dy) < 6:
            return
        region = Poppler.Rectangle()
        region.x1, region.x2 = sorted((x, x + dx / self.scale))
        region.y1, region.y2 = sorted((y, y + dy / self.scale))
        selection = self.page.get_selected_text(Poppler.SelectionStyle.GLYPH, region)
        if selection and selection.strip():
            self.select_text(selection)
        else:
            self.inform("没有选到文字，也可使用顶部的「选取文字」。")

    def toggle_find(self):
        visible = not self.searchbar.get_visible()
        self.searchbar.set_visible(visible)
        self.reset_hits()
        if visible:
            self.query.grab_focus()
            self.query.select_region(0, -1)
        else:
            self.sheet.grab_focus()

    def cancel_search(self):
        if self.find_job:
            GLib.source_remove(self.find_job)
            self.find_job = 0

    def reset_hits(self):
        self.cancel_search()
        self.hits = []
        self.matches.set_text("按回车查找")
        self.sheet.queue_draw()

    def find(self, direction):
        self.cancel_search()
        needle = self.query.get_text().strip()
        if not needle:
            self.query.grab_focus()
            return
        if self.hits and 0 <= self.match + direction < len(self.hits):
            self.focus_hit(self.match + direction)
            return
        # Search one page per iteration. Editing the query, navigating or closing cancels it.
        start = self.number - 1 + (direction if self.hits else 0)
        steps = iter(range(self.count))
        self.matches.set_text("正在查找…")

        def step():
            index = next(steps, None)
            if index is None:
                self.matches.set_text("未找到匹配文字")
                self.find_job = 0
                return False
            number = (start + index * direction) % self.count + 1
            page = self.document.get_page(number - 1)
            hits = page.find_text(needle) if page else []
            if not hits or not self.go(number, finding=True):
                return True
            self.hits = hits
            self.find_job = 0
            self.focus_hit(0 if direction == 1 else len(hits) - 1)
            return False

        self.find_job = GLib.idle_add(step)

    def focus_hit(self, index):
        self.match = index
        self.matches.set_text(f"本页 {index + 1} / {len(self.hits)}")
        self.sheet.queue_draw()
        hit = self.hits[index]

        def center():
            if not self.closed and self.hits and self.hits[self.match] is hit:
                for adjustment, point in ((self.viewport.get_vadjustment(), self.height - hit.y2),
                                          (self.viewport.get_hadjustment(), hit.x1)):
                    adjustment.set_value(24 + point * self.scale - adjustment.get_page_size() / 3)
            return False

        GLib.timeout_add(70, center)

    def start_print(self):
        if not self.print_button.get_sensitive():
            self.inform("文档未允许打印。")
            return
        job = print_job(self.document, self.number, self.name.get_text())
        try:
            result = job.run(Gtk.PrintOperationAction.PRINT_DIALOG, self)
            if result == Gtk.PrintOperationResult.ERROR or job.page_failed:
                self.inform("未能打印文档，请检查页面与打印机。")
        except GLib.Error:
            self.inform("未能打开打印服务，请检查打印机设置。")

    def note_status(self):
        if not self.notes:
            return
        present = self.number in self.notes.notes
        self.annotate.set_label("编辑本页批注" if present else "添加本页批注")
        self.show_notes.set_label("批注  •" if present else "批注")
        for page, card in getattr(self, "cards", {}).items():
            (card.add_css_class if page == self.number else card.remove_css_class)("current")

    def rebuild_notes(self):
        if not self.notes:
            return
        while child := self.note_list.get_first_child():
            self.note_list.remove(child)
        self.cards = {}
        self.undo.set_sensitive(self.notes.undo is not None)
        self.note_count.set_text(f"本机批注  ·  {len(self.notes.notes)}")
        if not self.notes.notes:
            self.note_list.append(label("还没有批注", halign=Gtk.Align.CENTER, margin_top=42))
        for page, text in sorted(self.notes.notes.items()):
            card = action("", lambda p=page: self.go(p), css="card")
            preview = label(text.replace("\n", " "), "excerpt", wrap=True, lines=4,
                            wrap_mode=Pango.WrapMode.WORD_CHAR, ellipsize=Pango.EllipsizeMode.END,
                            max_width_chars=15)
            card.set_child(box(label(f"第 {page} 页", "tag"), preview, vertical=True))
            self.cards[page] = card
            self.note_list.append(card)
        self.note_status()

    def revert(self):
        if not self.notes or self.notes.undo is None:
            return
        try:
            page = self.notes.revert()
            self.rebuild_notes()
            self.go(page)
            self.inform("已撤销上次批注更改。")
        except (OSError, ValueError):
            self.inform("无法撤销，请检查权限或重新打开文档。")

    def edit_note(self, addition=""):
        if not self.notes:
            return
        original = self.notes.notes.get(self.number, "")
        draft = "\n\n".join(part for part in (original, addition) if part)
        view = text_view(draft, editable=True)
        buf = view.get_buffer()
        save = action("保存到本机", lambda: apply(buf.get_text(*buf.get_bounds(), True)), css="primary")
        counter = label("")

        def apply(text):
            try:
                self.notes.change(self.number, text)
            except ValueError as error:
                self.inform(str(error))
                return
            except OSError:
                self.inform("无法保存批注，请检查可用空间与权限。")
                return
            self.back()
            self.rebuild_notes()
            self.show_notes.set_active(True)
            self.inform("批注已删除，可撤销。" if text is None else "批注已保存，可撤销。")

        def changed(*_):
            count = buf.get_char_count()
            counter.set_text(f"{count} / {reader.NOTE_LENGTH}")
            save.set_sensitive(0 < count <= reader.NOTE_LENGTH and bool(buf.get_text(*buf.get_bounds(), True).strip()))

        remove = action("删除批注", lambda: apply(None), css="destructive-action")
        remove.set_visible(bool(original))
        self.panel(f"第 {self.number} 页批注", "批注独立保存在本机。原 PDF 和打印内容保持不变。",
                   scroll(view), remove, counter, save)
        self.unsaved = lambda: buf.get_text(*buf.get_bounds(), True) != original
        buf.connect("changed", changed)
        changed()
        buf.place_cursor(buf.get_end_iter())
        view.grab_focus()

    def discard(self, done):
        dialog = Adw.AlertDialog(heading="放弃本次编辑？", body="尚未保存的批注内容会丢失。")
        dialog.add_response("back", "继续编辑")
        dialog.add_response("discard", "放弃")
        dialog.set_default_response("back")
        dialog.set_close_response("back")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)

        def response(_, answer):
            if answer == "discard":
                self.unsaved = lambda: False
                done()

        dialog.connect("response", response)
        dialog.present(self)

    def panel(self, title, hint, content, *actions):
        self.cancel_search()
        self.clear_panel()
        self.unsaved = lambda: False
        header = Adw.HeaderBar(title_widget=label(title, "heading"))
        self.detail_header = header
        if self.window_controls:
            self.window_controls.attach(self, header)
        header.pack_start(action("返回阅读", self.leave, "go-previous-symbolic"))
        hint = label(hint, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        footer = box(Gtk.Box(hexpand=True), *actions)
        body = box(hint, content, footer, gap=15, vertical=True, css="panel")
        self.detail = box(header, body, vertical=True, gap=0)
        self.stack.add_child(self.detail)
        self.stack.set_visible_child(self.detail)

    def clear_panel(self):
        self.cancel_ai()
        if self.detail_header is not None and self.window_controls:
            self.window_controls.detach(self, self.detail_header)
        self.detail_header = None
        if self.detail:
            self.stack.remove(self.detail)
            self.detail = None

    def leave(self):
        if self.unsaved():
            self.discard(self.back)
        else:
            self.back()

    def back(self):
        self.stack.set_visible_child(self.book)
        self.clear_panel()
        self.sheet.grab_focus()

    def select_text(self, selection=None):
        if not self.copy_allowed:
            self.inform("文档未允许复制文字。")
            return
        content = selection if selection is not None else self.page.get_text()
        if not content or not content.strip():
            self.inform("这一页没有可提取的文字。扫描件仍可阅读与批注。")
            return
        if len(content) > 250000:
            self.inform("本页文字过多，请直接在页面上拖选一小段。")
            return
        view = text_view(content)
        buf = view.get_buffer()

        def selected():
            bounds = buf.get_selection_bounds()
            return buf.get_text(*bounds, True) if bounds else ""

        copy = action("复制", lambda: self.get_clipboard().set(selected()))
        add = action("添加到批注", lambda: self.edit_note(selected()))
        brief = action("AI 提取要点", lambda: self.preview(selected()), css="primary")
        count = label("")

        def update(*_):
            value = selected()
            size = len(value)
            copy.set_sensitive(size > 0)
            add.set_sensitive(self.notes is not None and 0 < size <= reader.NOTE_LENGTH)
            brief.set_sensitive(bool(value.strip()) and size <= 6000)
            count.set_text(f"已选 {size} 字符")

        self.panel(f"第 {self.number} 页 · 选取文字", "拖选需要的文字。AI 最多接收 6000 个字符，发送前会再次确认。",
                   scroll(view), count, copy, add, brief)
        buf.connect("notify::cursor-position", update)
        buf.connect("notify::has-selection", update)
        view.grab_focus()
        if selection is not None:
            buf.select_range(*buf.get_bounds())
        update()

    def cancel_ai(self):
        if self.child:
            child, self.child = self.child, None
            child.force_exit()

    def broker(self, mode, data, done):
        flags = Gio.SubprocessFlags
        channels = flags.STDOUT_PIPE | flags.STDERR_SILENCE
        # The local account lookup consumes no request. Never race an
        # unnecessary write to a helper that may have already closed stdin.
        payload = None
        if mode == "send":
            channels |= flags.STDIN_PIPE
            payload = json.dumps(data, ensure_ascii=False)
        elif mode != "account":
            raise ValueError("unknown reader request")
        try:
            child = Gio.Subprocess.new([sys.executable, "-I", str(HERE / "summary.py"), mode], channels)
        except GLib.Error:
            self.ai_error("无法启动 Ming 账户服务。")
            return
        self.child = child

        def finished(process, result):
            if self.child is not child:
                return
            self.child = None
            try:
                _, message, _ = process.communicate_utf8_finish(result)
                reply = json.loads(message)
                if "error" in reply:
                    self.ai_error(reply["error"])
                else:
                    done(reply)
            except (GLib.Error, KeyError, TypeError, ValueError):
                self.ai_error("暂时无法获取要点。")

        child.communicate_utf8_async(payload, None, finished)

    def ai_error(self, message):
        def settings():
            try:
                Gio.Subprocess.new(["/usr/local/bin/ming-settings", "--page", "account"], Gio.SubprocessFlags.NONE)
            except GLib.Error:
                self.inform("请在设置中打开 Ming 账户。")

        self.panel("AI 提取要点", "本机阅读、批注和打印仍可使用。", scroll(text_view(message)),
                   action("Ming 账户", settings), action("返回阅读", self.back, css="primary"))

    def preview(self, selection):
        try:
            confirmed = summary.preview(selection)
        except ValueError:
            self.inform("请选取 1 至 6000 个字符。")
            return

        def ready(account):
            hint = (f"当前账户 {account['username']}。下方是交给系统的完整请求。系统会添加请求编号并按账户选择模型。"
                    "不附加文件、路径和批注。此次联网可能消耗额度。")
            self.panel("发送给 Scallion？", hint, scroll(text_view(confirmed)),
                       action("返回选段", lambda: self.select_text(selection)),
                       action("确认联网发送", lambda: self.send(selection, confirmed, account["revision"]), css="primary"))

        self.panel("检查本机登录状态", "尚未发送选段。", Gtk.Spinner(spinning=True, vexpand=True),
                   action("取消", self.back))
        self.broker("account", {}, ready)

    def send(self, selection, confirmed, revision):
        def completed(reply):
            answer = reply["answer"]
            result = box(label("原文选段", "heading"), scroll(text_view(selection)),
                         label("AI 要点", "heading"), scroll(text_view(answer)), vertical=True)
            append = action("添加到批注草稿", lambda: self.edit_note(answer), css="primary")
            append.set_sensitive(self.notes is not None)
            self.panel("对照原文", "请核对生成内容。添加后仍需保存批注，原 PDF 不会改变。", result,
                       action("返回阅读", self.back), append)

        self.panel("正在提取要点", "停止等待会断开本机连接，已发送的内容无法撤回。",
                   Gtk.Spinner(spinning=True, vexpand=True), action("停止等待", self.back))
        self.broker("send", {"confirmed": confirmed, "revision": revision}, completed)

    def keys(self, _, key, code, state):
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if key == Gdk.KEY_Escape:
            if self.detail:
                self.leave()
            elif self.searchbar.get_visible():
                self.toggle_find()
            else:
                self.show_notes.set_active(False)
            return True
        if self.detail or self.busy:
            return False
        if ctrl and key == Gdk.KEY_o:
            self.open_files()
            return True
        if not self.document:
            return False
        if ctrl:
            if key == Gdk.KEY_l:
                self.jump.grab_focus()
                self.jump.select_region(0, -1)
            elif key == Gdk.KEY_f:
                if not self.searchbar.get_visible():
                    self.toggle_find()
                self.query.grab_focus()
            elif key == Gdk.KEY_p:
                self.start_print()
            elif key == Gdk.KEY_z:
                self.revert()
            elif key == Gdk.KEY_0:
                self.set_zoom(None)
            elif key in (Gdk.KEY_equal, Gdk.KEY_plus, Gdk.KEY_minus):
                self.adjust_zoom(-1 if key == Gdk.KEY_minus else 1)
            else:
                return False
            return True
        if key == Gdk.KEY_F3 and self.searchbar.get_visible():
            self.find(-1 if state & Gdk.ModifierType.SHIFT_MASK else 1)
            return True
        if self.sheet.has_focus():
            pages = {Gdk.KEY_Left: self.number - 1, Gdk.KEY_Right: self.number + 1,
                     Gdk.KEY_Page_Up: self.number - 1, Gdk.KEY_Page_Down: self.number + 1,
                     Gdk.KEY_Home: 1, Gdk.KEY_End: self.count}
            if key in pages:
                return self.go(pages[key])
        return False


def open_windows(app, paths, reuse=None):
    for path in paths:
        window = reuse if reuse and not reuse.document and not reuse.busy else Window(app)
        window.present()
        window.load(path)


def main(args):
    GLib.set_prgname("ming-reader")
    GLib.set_application_name("铭阅")
    app = Adw.Application(application_id="os.ming.Reader", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("startup", lambda _: style())

    def activate(app):
        if args:
            open_windows(app, args)
        else:
            Window(app).present()

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[2:] if sys.argv[1:2] == ["--"] else sys.argv[1:]))
