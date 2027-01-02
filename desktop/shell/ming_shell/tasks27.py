"""多任务切换。每个客户窗口一张卡片，不合并同一应用的多个窗口。"""

from gi.repository import Gdk, GLib, Gtk

from . import dock, tasks_model as model, x11
from .desktop import button, icon
from .menus27 import column, focus_window, present_overlay, text
from .window_preview import WindowPreview


class Overview:
    def __init__(self, owner):
        self.owner = owner
        self.window = Gtk.Window(title="Ming 多任务切换")
        self.window.add_css_class("ming27")
        self.window.add_css_class("tasks27")
        self.window.connect("close-request", self._dismiss)
        self.selected = 0
        self.tasks = []
        self.cards = {}
        self.reader = None
        self.watch = None
        self.draw_next = None
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.window.add_controller(keys)
        body = column()
        self.window.set_child(body)
        head = Gtk.Box(spacing=10)
        head.add_css_class("tasks-heading")
        head.append(icon("panels-top-left-white", 23))
        head.append(text("多任务切换", "heading", xalign=0))
        head.append(Gtk.Box(hexpand=True))
        self.prev = button(icon("chevron-left-white", 19), "上一页", lambda: self.move(-4))
        self.counter = text("")
        self.next = button(icon("chevron-right-white", 19), "下一页", lambda: self.move(4))
        for widget in (self.prev, self.counter, self.next):
            head.append(widget)
        head.append(Gtk.Box(hexpand=True))
        self.hint = text("Alt + Tab", "keycap")
        head.append(self.hint)
        self.hint_text = text("切换窗口")
        head.append(self.hint_text)
        back = Gtk.Button(label="Esc　返回")
        back.connect("clicked", self._dismiss)
        head.append(back)
        desktop = Gtk.Button(label="显示桌面")
        desktop.connect("clicked", self._show_desktop)
        head.append(desktop)
        body.append(head)
        self.grid = Gtk.Grid(row_spacing=12, column_spacing=46, halign=Gtk.Align.CENTER,
                             valign=Gtk.Align.CENTER, vexpand=True)
        body.append(self.grid)
        self.empty = text("当前工作区没有打开的窗口", "heading", vexpand=True)
        body.append(self.empty)
        self.error = text("", "task-error", visible=False)
        body.append(self.error)
        self.bottom = Gtk.Box()
        body.append(self.bottom)

    def _property(self, xid, name):
        return dock.get_property(self.owner._display, self.owner._lib, xid, name)[2]

    def _scan(self):
        owner = self.owner
        if not owner._open_display():
            return []
        lib, display = owner._lib, owner._display
        root = lib.XDefaultRootWindow(display)
        excluded = {root, getattr(self.window, "ming_xid", None)}
        excluded.update(getattr(surface, "ming_xid", None) for surface in owner.surfaces)
        active = owner._read_active()
        windows = owner._read_windows()
        entries = {entry.app_id: entry for entry in owner._entries}
        tasks = []
        with x11._XErrorTrap(lib, display):
            current = (self._property(root, "_NET_CURRENT_DESKTOP") or [0])[0]
            hidden = dock._intern(display, lib, "_NET_WM_STATE_HIDDEN")
            delete = dock._intern(display, lib, "WM_DELETE_WINDOW")
            for window in windows:
                xid = window.xid
                workspace = (self._property(xid, "_NET_WM_DESKTOP") or [None])[0]
                if not model.eligible(window, current, workspace,
                                      hidden in self._property(xid, dock.NET_WM_STATE), excluded):
                    continue
                excluded.add(xid)
                title = ""
                for prop in ("_NET_WM_NAME", "WM_NAME", "_NET_WM_VISIBLE_NAME"):
                    title = model.decode_title((self._property(xid, prop) or [b""])[0])
                    if title:
                        break
                application_id = ""
                if not window.wm_class and not window.wm_instance:
                    application_id = model.decode_title(
                        (self._property(xid, "_GTK_APPLICATION_ID") or [b""])[0])
                closable = bool(delete and delete in self._property(xid, "WM_PROTOCOLS"))
                task = model.task_for(window, title, entries, closable, application_id)
                if task:
                    tasks.append(task)
        return sorted(tasks, key=lambda item: item.xid != active)

    def toggle(self):
        if self.window.get_visible():
            self.close()
            return
        app = self.owner.application
        if app.launcher and app.launcher.visible:
            app.launcher.hide()
        self.owner.status.center.popdown()
        self.owner.status.history.popdown()
        self.tasks = self._scan()
        self.initial = self.owner._read_active()
        self.selected = 0
        self.monitor = self.owner.monitor
        self.error.set_visible(False)
        self._render_overview()
        present_overlay(self.window)
        # 保持三段栏可点击，覆盖层本身不冒充全屏应用。
        for surface in self.owner.surfaces:
            x11.raise_window(surface.ming_xid)
        self._highlight()
        self.watch = GLib.timeout_add(300, self._check)
        self._tick = 0

    def _render_overview(self):
        self.reader = (None if getattr(self.owner.application, "lightweight", False)
                       else WindowPreview(self.owner._lib, self.owner._display))
        self._render()

    def refresh_previews(self):
        if self.window.get_visible():
            # _render 先撤销当前页的空闲回调，再替换已有缩略图。保留页码和选中项。
            self._render_overview()

    def _check(self):
        # Alt+Tab 仍归 WM 抓取。焦点转移时退出概览，不抢回键盘焦点。
        if (self.owner._read_active() != self.initial or self.owner.monitor != self.monitor
                or (self.owner.application.launcher and self.owner.application.launcher.visible)):
            self.watch = None
            self.close()
            return False
        self._tick += 1
        if self._tick % 4:
            return True
        current = self._scan()
        if current != self.tasks:
            target = self.tasks[self.selected].xid if self.tasks else None
            self.tasks = current
            self.selected = next((i for i, t in enumerate(current) if t.xid == target), 0)
            self._render()
        return True

    def _clear(self):
        if self.draw_next:
            GLib.source_remove(self.draw_next)
            self.draw_next = None
        while self.grid.get_first_child():
            self.grid.remove(self.grid.get_first_child())
        self.cards.clear()

    def close(self):
        if self.watch:
            GLib.source_remove(self.watch)
            self.watch = None
        if self.window.get_mapped():
            focus_window(self.window, restore=True)
        self.window.set_visible(False)
        self._clear()
        self.tasks = []
        self.reader = None

    def stop(self):
        self.close()
        self.window.destroy()

    def _dismiss(self, *_args):
        self.close()
        return True

    def _show_desktop(self, _button):
        self.close()
        self.owner.application.apply_show_desktop()

    def _request(self, task, closing=False):
        # 复核 XID 和窗口身份，避免操作已经销毁或复用的窗口。
        current = next((t for t in self._scan() if t.xid == task.xid), None)
        if not current or current.app_id != task.app_id or (closing and not current.closable):
            self.error.set_text("窗口状态已变化，请重新选择")
            self.error.set_visible(True)
            return
        send = dock.send_close_window if closing else dock.send_active_window
        # 关闭后让应用自己的未保存提示与新窗口获得焦点。
        self.close()
        if not send(task.xid, display=self.owner._display, lib=self.owner._lib):
            self.toggle()
            self.error.set_text("窗口管理器未收到请求，请重试")
            self.error.set_visible(True)

    def _image(self, task, size):
        if task.app_id in self.owner.art:
            return icon(self.owner.art[task.app_id], size)
        return dock.make_icon(task.icon or "application-x-executable-symbolic", size)

    def _card(self, task, index, size):
        col = column()
        line = Gtk.Box(spacing=9, height_request=46)
        line.append(self._image(task, 25))
        title = text(task.title, "task-caption", xalign=0, hexpand=True, ellipsize=3,
                     single_line_mode=True, max_width_chars=26)
        line.append(title)
        close = button(icon("x-white", 15), "关闭窗口", lambda: self._request(task, True))
        close.add_css_class("task-close")
        close.set_valign(Gtk.Align.CENTER)
        close.set_sensitive(task.closable)
        if not task.closable:
            close.set_tooltip_text("请在应用中关闭此窗口")
        line.append(close)
        col.append(line)
        fallback = column(12, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        fallback.append(self._image(task, min(64, size[1] // 2)))
        fallback.append(text(task.title, ellipsize=3, max_width_chars=19))
        choose = button(fallback, task.title, lambda: self._request(task))
        choose.add_css_class("thumbnail")
        choose.set_overflow(Gtk.Overflow.HIDDEN)
        choose.set_size_request(*size)
        col.append(choose)
        self.cards[index] = choose
        return col

    def _render(self):
        self._clear()
        _, _, width, height = self.monitor
        reserved = self.owner.plan.inset + self.owner.plan.left[3]
        self.bottom.set_size_request(-1, reserved + 14)
        self.hint.set_visible(width >= 900)
        self.hint_text.set_visible(width >= 900)
        pages = (len(self.tasks) + model.PAGE_SIZE - 1) // model.PAGE_SIZE
        page = self.selected // model.PAGE_SIZE
        for widget in (self.prev, self.counter, self.next):
            widget.set_visible(pages > 1)
        self.counter.set_text("%d / %d" % (page + 1, pages))
        self.prev.set_sensitive(page > 0)
        self.next.set_sensitive(page + 1 < pages)
        self.empty.set_visible(not self.tasks)
        self.grid.set_visible(bool(self.tasks))
        size = model.task_size(width, height, reserved)
        first = page * model.PAGE_SIZE
        for offset, task in enumerate(self.tasks[first:first + model.PAGE_SIZE]):
            card = self._card(task, first + offset, size)
            self.grid.attach(card, offset % 2, offset // 2, 1, 1)
        self._highlight()
        if self.reader is None:
            return
        pending = iter(self.cards.items())

        def load_preview():
            # 每个空闲回调只处理一个窗口。关闭或翻页同步撤销未处理请求。
            for index, target in pending:
                pixels = self.reader.read(self.tasks[index].xid, size, rgba=True)
                if pixels:
                    w, h, data = pixels
                    texture = Gdk.MemoryTexture.new(
                        w, h, Gdk.MemoryFormat.R8G8B8A8_PREMULTIPLIED,
                        GLib.Bytes.new(data), w * 4)
                    picture = Gtk.Picture.new_for_paintable(texture)
                    picture.set_can_shrink(True)
                    if hasattr(Gtk, "ContentFit"):
                        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
                    # 图片的自然尺寸不参与网格测量，超宽窗口也不会撑出屏幕。
                    box = Gtk.Overlay()
                    box.set_child(Gtk.Box())
                    box.add_overlay(picture)
                    target.set_child(box)
                return True
            self.draw_next = None
            return False

        self.draw_next = GLib.idle_add(load_preview)

    def _highlight(self):
        for index, target in self.cards.items():
            if index == self.selected:
                target.add_css_class("selected")
                target.grab_focus()
            else:
                target.remove_css_class("selected")

    def move(self, delta):
        previous = self.selected
        self.selected = model.browse(previous, len(self.tasks), delta)
        if previous // model.PAGE_SIZE != self.selected // model.PAGE_SIZE:
            self._render()
        else:
            self._highlight()

    def _key(self, _controller, key, _code, modifiers):
        if modifiers & Gdk.ModifierType.ALT_MASK:
            return False
        if key == Gdk.KEY_Escape:
            return self._dismiss()
        delta = {Gdk.KEY_Left: -1, Gdk.KEY_Right: 1, Gdk.KEY_Up: -2,
                 Gdk.KEY_Down: 2, Gdk.KEY_Page_Up: -4, Gdk.KEY_Page_Down: 4}.get(key)
        if delta:
            self.move(delta)
            return True
        if self.tasks and key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if self.window.get_focus() == self.cards.get(self.selected):
                self._request(self.tasks[self.selected])
                return True
        return False
