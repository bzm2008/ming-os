"""GTK4 shortcuts and phone-style folders on the existing X11 desktop surface."""
from functools import partial
import importlib.util
from pathlib import Path
from uuid import uuid4

from gi.repository import Gdk, Gio, GLib, GObject, Gtk

from . import catalog27, desktop_grid as model, dock, install_shortcuts, launcher_model, tokens
from .desktop import button, icon, lower_surface
from .install_layout27 import Layout as ManagedLayout
from .menus27 import column, focus_window, text


CSS = """
.ming27-desktop .desk-icon { border-radius: 16px; }
.ming27-desktop .desk-icon:focus-visible, .ming27-desktop .picked {
    background: rgba(237,255,247,.63); outline: 2px solid #338b74; outline-offset: -2px;
}
.ming27-desktop .cover {
    background: rgba(239,255,250,.80); border-radius: 15px;
    border: 1px solid rgba(255,255,255,.95); box-shadow: 0 2px 5px rgba(23,79,58,.14);
}
.ming27-desktop .desk-icon.drop-here {
    background: rgba(202,255,232,.92); outline: 2px solid #008463; outline-offset: -2px;
}
.ming27-desktop .frame { background: rgba(90,228,185,.22); border: 1px solid #008463; }
.ming27-desktop .veil { background: rgba(10,55,50,.24); }
.ming27-desktop .folder-card, .ming27-desktop .desk-strip, .desk-popup > contents {
    background: rgba(247,254,250,.98); color: #163931; border: 1px solid white;
    box-shadow: 0 9px 32px rgba(5,52,39,.20); border-radius: 28px;
}
.ming27-desktop .folder-card { padding: 21px 26px 16px; }
.ming27-desktop .folder-card button, .ming27-desktop .desk-strip button,
.desk-popup button {
    text-shadow: none; font-size: 14px; font-weight: 500; color: inherit;
}
.ming27-desktop .folder-card button:hover, .ming27-desktop .desk-strip button:hover,
.desk-popup button:hover, .desk-popup button:focus-visible { background: rgba(52,181,144,.16); }
.ming27-desktop .folder-card .desk-title { font-weight: 700; font-size: 21px; padding: 4px 8px; }
.ming27-desktop .desk-strip { border-radius: 22px; padding: 4px 14px; font-size: 14px; }
.ming27-desktop .desk-action, .desk-popup button { padding: 7px 11px; border-radius: 10px; }
.ming27-desktop .desk-strip .desk-action { background: #08785f; color: white; }
.ming27-desktop .desk-detail { font-size: 13px; opacity: .78; }
.desk-popup > contents { padding: 7px; border-radius: 17px; }
.ming27-desktop.night .folder-card, .ming27-desktop.night .desk-strip,
.ming27-desktop.night .desk-popup > contents {
    background: #163f39; color: #e5fff5; border-color: #447067;
}
.ming27-desktop.night .folder-card .desk-icon:focus-visible { background: #285d50; }
"""


def action(label, callback, tip=None):
    widget = button(text(label), tip or label, callback)
    widget.add_css_class("desk-action")
    return widget


def popup(anchor, actions, point=None):
    pop = Gtk.Popover()
    pop.add_css_class("desk-popup")
    pop.set_has_arrow(False)
    pop.set_parent(anchor)
    if point:
        rect = Gdk.Rectangle()
        rect.x, rect.y = map(int, point)
        rect.width = rect.height = 1
        pop.set_pointing_to(rect)

    def choose(callback):
        pop.popdown()
        callback()

    body = column(2)
    for title, callback in actions:
        item = action(title, partial(choose, callback))
        item.get_child().set_xalign(0)
        body.append(item)
    pop.set_child(body)
    pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
    pop.popup()


def _office_templates():
    path = Path("/usr/local/lib/ming-os/ming-office-templates.py")
    try:
        spec = importlib.util.spec_from_file_location("ming_office_templates", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except (OSError, ImportError):
        return None


def _desktop_directory():
    value = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP)
    directory = Path(value) if value else Path.home() / "Desktop"
    if not directory.is_absolute() or directory == Path("/") or ".." in directory.parts:
        return Path.home() / "Desktop"
    return directory


class DesktopGrid:
    def __init__(self, window, stage, shortcuts, art, settings):
        self.window, self.stage, self.art = window, stage, art
        self.defaults = {key: (name, run) for key, name, run in shortcuts}
        self.layout = ManagedLayout(install_shortcuts.default_tiles(self.defaults),
                                    Path(tokens.settings_path()).with_name("desktop-grid.json"))
        self.install_shortcuts = install_shortcuts.Inbox()
        self.layout.before_manual = self.install_shortcuts.invalidate_manual
        self._auto_timer = None
        self.catalog = {}
        self.catalog_loaded = False
        tokens.attach_window_css("desktop-grid", Gtk, Gdk, Gtk.CssProvider(), CSS,
                                 priority=Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
        appearance = settings.get("appearance")
        appearance = appearance if isinstance(appearance, dict) else {}
        theme = settings.get("appearance.theme", appearance.get("theme", "auto"))
        if theme == "dark" or (theme == "auto" and settings.get("appearance.dark", appearance.get("dark"))):
            window.add_css_class("night")

        self.page = self.folder_page = 0
        self.folder = self.card = self.editor = None
        self.drag = self.hover = self.timer = self.preview = self.toast_timer = None
        self.frame = None
        self.selected = set()
        self.icons, self.members = {}, {}
        self.canvas = Gtk.Fixed(focusable=True)
        stage.add_overlay(self.canvas)
        self.pager = self._strip()
        self.veil = Gtk.Overlay(visible=False)
        shade = Gtk.Box()
        shade.add_css_class("veil")
        click = Gtk.GestureClick()
        click.connect("pressed", lambda *_: self.close_folder())
        shade.add_controller(click)
        self.veil.set_child(shade)
        stage.add_overlay(self.veil)
        self.toast = self._strip()
        self.toast.set_can_target(True)
        self.toast.set_visible(False)
        clicks = Gtk.GestureClick(button=0)
        clicks.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        clicks.connect("pressed", self._press)
        stage.add_controller(clicks)
        box = Gtk.GestureDrag()
        box.connect("drag-begin", self._frame_begin)
        box.connect("drag-update", self._frame_move)
        box.connect("drag-end", self._frame_end)
        self.canvas.add_controller(box)
        target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        target.connect("accept", lambda *_: self.drag is not None)
        target.connect("enter", self._motion)
        target.connect("motion", self._motion)
        target.connect("leave", lambda *_: GLib.idle_add(self._leave))
        target.connect("drop", self._drop)
        stage.add_controller(target)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        window.add_controller(keys)
        window.connect("unmap", self._unmap)

    def _strip(self):
        strip = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.END)
        strip.add_css_class("desk-strip")
        self.stage.add_overlay(strip)
        return strip

    @staticmethod
    def _clear(container):
        while container.get_first_child():
            container.remove(container.get_first_child())

    def update_catalog(self, entries, redraw=False):
        old = self.catalog
        self.catalog = {app.app_id: app for app in launcher_model.build_apps(entries)}
        self.catalog_loaded = True
        if self.editor or self.drag or self.folder:
            if self._auto_timer is None:
                self._auto_timer = GLib.timeout_add(750, self._deferred_auto)
        elif self.install_shortcuts.consume(self.layout, self.catalog):
            self.render()
        # Never destroy an in-progress folder rename, drag or selection for an
        # unrelated install. Removed shortcuts stay removable and recover on reinstall.
        def identity(app):
            return (app.name, app.icon) if app else None
        if (redraw and not self.editor and not self.drag and
                any(identity(old.get(key)) != identity(self.catalog.get(key))
                    for tile in self.layout.tiles for key in tile.apps)):
            folder, page = self.folder, self.folder_page
            self.render()
            if folder:
                self.open_folder(folder, page)

    def _deferred_auto(self):
        if self.editor or self.drag or self.folder:
            return True
        self._auto_timer = None
        if self.install_shortcuts.consume(self.layout, self.catalog):
            self.render()
        return False

    def title(self, app):
        if self.catalog_loaded and app not in self.catalog:
            return "应用不可用"
        if app in self.defaults:
            return self.defaults[app][0]
        return self.catalog[app].name if app in self.catalog else app + "（不可用）"

    def _image(self, app, size):
        if app in self.art:
            return icon(self.art[app], size)
        found = self.catalog.get(app)
        if found and found.icon and (Path(found.icon).is_file() if Path(found.icon).is_absolute()
                                     else Gtk.IconTheme.get_for_display(self.window.get_display()).has_icon(found.icon)):
            return dock.make_icon(found.icon, size)
        return icon("app-mark", size)

    def _cover(self, apps):
        cover = Gtk.Grid(row_spacing=3, column_spacing=3, halign=Gtk.Align.CENTER,
                         row_homogeneous=True, column_homogeneous=True)
        cover.set_size_request(55, 55)
        cover.add_css_class("cover")
        for i, key in enumerate(apps[:4]):
            cover.attach(self._image(key, 21), i % 2, i // 2, 1, 1)
        return cover

    def _tile(self, tile, child=None):
        key = child or tile.apps[0]
        folder = tile.folder and not child
        title = tile.name if folder else self.title(key)
        # 让标签用满原来的 100px 格子，避免按七个拉丁字符的自然宽度截断中文。
        body = column(5, valign=Gtk.Align.CENTER)
        body.append(self._cover(tile.apps) if folder else self._image(key, 51 if child else 55))
        label = text(title, ellipsize=3, single_line_mode=True)
        label.set_max_width_chars(7)
        body.append(label)
        tip = f"{title} · {len(tile.apps)} 个应用" if folder else title
        item = button(body, tip, partial(self.open_folder, tile) if folder else partial(self.launch, key))
        item.add_css_class("desk-icon")
        item.set_size_request(model.TILE_WIDTH, model.TILE_HEIGHT)
        self.attach_drag(item, key, "member" if child else "desktop")
        return item

    def resize(self, width, height, reserve=87):
        for strip in (self.pager, self.toast):
            strip.set_margin_bottom(reserve + 17)
        self.cells = model.positions(width, height, reserve)
        self.capacity = len(self.cells)
        self.render()
        if self.layout.read_only:
            self.notice("桌面布局无法读取，已保留原文件")

    def render(self):
        self.close_folder(focus=False)
        self._clear(self.canvas)
        self._clear(self.pager)
        self.selected.clear()
        self.icons.clear()
        last = self.layout.tiles[-1].slot // self.capacity if self.layout.tiles else 0
        self.page = min(last, max(0, self.page))
        for tile in self.layout.tiles:
            page, i = divmod(tile.slot, self.capacity)
            if page == self.page:
                item = self._tile(tile)
                self.icons[tile.apps[0]] = item
                self.canvas.put(item, *self.cells[i])
        self.pager.set_visible(last > 0)
        if last:
            self._pages(self.pager, self.page, last)

    def _pages(self, row, current, last):
        prev = action("‹", partial(self.turn, -1), "上一页 · Page Up")
        prev.set_sensitive(current > 0)
        row.append(prev)
        row.append(text(f"{current + 1}  /  {last + 1}", "desk-detail"))
        nxt = action("›", partial(self.turn, 1), "下一页 · Page Down")
        nxt.set_sensitive(current < last)
        row.append(nxt)

    def turn(self, delta):
        if self.folder:
            self.open_folder(self.folder, self.folder_page + delta)
        else:
            self.page += delta
            self.render()
            self.canvas.grab_focus()

    def open_folder(self, folder, page=0, edit=False):
        self.close_folder(focus=False)
        self._hide_notice()
        self.folder = folder
        self.canvas.set_sensitive(False)
        self.pager.set_sensitive(False)
        card = self.card = column(15, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        card.add_css_class("folder-card")
        head = Gtk.Box(spacing=6)
        if edit:
            self.editor = Gtk.Entry(text=folder.name, max_length=24, width_chars=12, hexpand=True)
            self.editor.connect("activate", lambda *_: self.rename())
            head.append(self.editor)
            head.append(action("完成", self.rename))
        else:
            name = button(text(folder.name, ellipsize=3, xalign=0), "重命名 · F2", self.edit_name)
            name.add_css_class("desk-title")
            name.set_hexpand(True)
            name.get_child().set_max_width_chars(11)
            head.append(name)
            head.append(action("重命名", self.edit_name))
        head.append(action("×", self.close_folder, "关闭 · Esc"))
        card.append(head)
        grid = Gtk.Grid(row_spacing=13, column_spacing=17, halign=Gtk.Align.CENTER)
        grid.set_size_request(334, -1)
        last = (len(folder.apps) - 1) // model.FOLDER_SIZE
        self.folder_page = min(last, max(0, page))
        start = self.folder_page * model.FOLDER_SIZE
        for i, key in enumerate(folder.apps[start:start + model.FOLDER_SIZE]):
            item = self.members[key] = self._tile(folder, key)
            grid.attach(item, i % 3, i // 3, 1, 1)
        card.append(grid)
        footer = Gtk.Box(spacing=6)
        footer.append(text(f"{len(folder.apps)} 个应用", "desk-detail", xalign=0, hexpand=True))
        if last:
            self._pages(footer, self.folder_page, last)
        footer.append(action("解散分组", self.dissolve, "将所有快捷方式放回桌面"))
        card.append(footer)
        self.veil.add_overlay(card)
        self.veil.set_visible(True)
        if edit:
            self.editor.grab_focus()
            self.editor.select_region(0, -1)
        else:
            next(iter(self.members.values())).grab_focus()

    def close_folder(self, focus=True):
        if self.folder:
            tile = self.folder
            self.veil.set_visible(False)
            self.veil.remove_overlay(self.card)
            self.canvas.set_sensitive(True)
            self.pager.set_sensitive(True)
            self.folder = self.card = self.editor = None
            self.members.clear()
            if focus:
                self.icons.get(tile.apps[0], self.canvas).grab_focus()

    def edit_name(self):
        self.open_folder(self.folder, self.folder_page, edit=True)

    def rename(self):
        title = self.editor.get_text().strip()
        if not title:
            self.notice("请输入文件夹名称")
        elif title == self.folder.name:
            self.open_folder(self.folder, self.folder_page)
        else:
            self.change("已重命名", self.layout.rename, self.folder, title,
                        reveal=self.folder.apps[0], reopen=True)

    def dissolve(self):
        self.change("已解散分组，应用仍在桌面", self.layout.dissolve, self.folder)

    def launch(self, key):
        self.close_folder()
        if key in self.defaults and key in self.catalog:
            self.defaults[key][1]()
        elif not catalog27.launch(self.catalog.get(key)):
            self.notice("应用不可用，请在开始菜单中检查")

    def _hide_notice(self):
        if self.toast_timer:
            GLib.source_remove(self.toast_timer)
            self.toast_timer = None
        self.toast.set_visible(False)

    def notice(self, message, undo=False):
        self._hide_notice()
        self._clear(self.toast)
        self.toast.append(text(message))
        if undo:
            self.toast.append(action("撤销", self.undo, "撤销 · Ctrl+Z"))
        self.toast.set_visible(True)
        self.toast_timer = GLib.timeout_add(3600, self._hide_notice)

    def change(self, message, operation, *args, reveal=None, reopen=False):
        try:
            if not operation(*args):
                return
        except (OSError, ValueError):
            self.notice("无法保存桌面布局，已保留原布局")
            return
        tile = self.layout.containing(reveal) if reveal else None
        if tile:
            self.page = tile.slot // self.capacity
        self.render()
        if tile and tile.folder and reopen:
            self.open_folder(tile, tile.apps.index(reveal) // model.FOLDER_SIZE)
            self.members[reveal].grab_focus()
        else:
            (self.icons[tile.apps[0]] if tile else self.canvas).grab_focus()
        self.notice(message, bool(self.layout.history))

    def undo(self):
        self.change("已撤销", self.layout.undo)

    def pin(self, key):
        if self.layout.containing(key):
            self.notice("此应用已在桌面")
        elif key in self.catalog:
            self.change("已添加到桌面", self.layout.place, key, reveal=key)

    @staticmethod
    def _inside(widget, stage, x, y):
        ok, rect = widget.compute_bounds(stage)
        return (ok and rect.get_x() <= x < rect.get_x() + rect.get_width()
                and rect.get_y() <= y < rect.get_y() + rect.get_height())

    def _at(self, x, y):
        return next((key for key, item in (self.members or self.icons).items()
                     if self._inside(item, self.stage, x, y)), None)

    def _paint_selection(self):
        for key, item in self.icons.items():
            (item.add_css_class if key in self.selected else item.remove_css_class)("picked")

    def _press(self, gesture, _count, x, y):
        focus_window(self.window)
        key = self._at(x, y)
        if gesture.get_current_button() == 3:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            if not self.folder and key not in self.selected:
                self.selected = {key} if key else set()
                self._paint_selection()
            self.context(key, (x, y))
        elif not self.folder and key:
            if gesture.get_current_event_state() & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
                self.selected.symmetric_difference_update({key})
                self.icons[key].grab_focus()
            else:
                self.selected.clear()
            self._paint_selection()

    def _frame_begin(self, gesture, x, y):
        if self._at(x, y) or self.folder:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        self.canvas.grab_focus()
        self.start = (x, y)
        self.prior = self.selected.copy() if (
            gesture.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK) else set()
        self.frame = Gtk.Box(can_target=False, visible=False)
        self.frame.add_css_class("frame")
        self.canvas.put(self.frame, x, y)
        self.selected = self.prior.copy()
        self._paint_selection()

    def _frame_move(self, _gesture, dx, dy):
        if self.frame is None:
            return
        x, y = self.start
        self.frame.set_size_request(int(abs(dx)), int(abs(dy)))
        self.canvas.move(self.frame, min(x, x + dx), min(y, y + dy))
        self.frame.set_visible(True)
        self.selected = self.prior | {tile.apps[0] for tile in self.layout.tiles
                                     if tile.apps[0] in self.icons and model.intersects(
                                         self.start, (x + dx, y + dy), self.cells[tile.slot % self.capacity])}
        self._paint_selection()

    def _frame_end(self, *_):
        if self.frame is not None:
            self.canvas.remove(self.frame)
            self.frame = None

    def _selection(self):
        return [key for key in self.icons if key in self.selected]

    def _group_selected(self):
        apps = self._selection()
        if len(apps) > 1 and all(not self.layout.containing(key).folder for key in apps):
            self.change("已创建文件夹", self.layout.group, apps, reveal=apps[0])
        else:
            self.notice("请先选择至少两个应用")

    def _remove(self, key):
        keys = self._selection() if not self.folder and key in self.selected else [key]
        if len(keys) == 1 and not self.folder and self.layout.containing(key).folder:
            self.change("已解散分组，应用仍在桌面", self.layout.dissolve, self.layout.containing(key))
        elif self.folder or all(not self.layout.containing(app).folder for app in keys):
            self.change("已移除快捷方式，应用仍保留", self.layout.unpin, keys)
        else:
            self.notice("所选图标中有文件夹，请先解散分组")

    def _extract(self, key):
        self.change("已移到桌面", self.layout.place, key, reveal=key)

    def _new_office_file(self, office, kind):
        try:
            destination = _desktop_directory()
            destination.mkdir(mode=0o700, parents=True, exist_ok=True)
            document = office.create_blank(destination, kind)
        except (OSError, ValueError):
            self.notice("未能新建办公文件，请检查模板和桌面文件夹")
            return
        self.notice("已在桌面文件夹新建“%s”" % document.name)

    def _show_desktop_folder(self):
        try:
            Gio.Subprocess.new(["/usr/local/bin/ming-files", str(_desktop_directory())],
                               Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.notice("无法打开桌面文件夹，请从文件管理器打开")

    def context(self, key, point=None):
        actions = []
        tile = self.layout.containing(key)
        if self.folder:
            if key:
                actions.extend([("打开", partial(self.launch, key)),
                                ("移到桌面", partial(self._extract, key)),
                                ("移除快捷方式", partial(self._remove, key))])
            actions.extend([("重命名文件夹　F2", self.edit_name), ("解散分组", self.dissolve)])
        else:
            selected = self._selection()
            if len(selected) > 1 and all(not self.layout.containing(app).folder for app in selected):
                actions.extend([("合并为文件夹　Ctrl+G", self._group_selected),
                                ("移除所选快捷方式", partial(self._remove, selected[0]))])
            elif tile and tile.folder:
                actions.extend([("打开文件夹", partial(self.open_folder, tile)),
                                ("重命名　F2", partial(self.open_folder, tile, edit=True)),
                                ("解散分组", partial(self.change, "已解散分组", self.layout.dissolve, tile))])
            elif key:
                actions.extend([("打开", partial(self.launch, key)),
                                ("移除快捷方式", partial(self._remove, key))])
            if key is None:
                office = _office_templates()
                if office is not None:
                    actions.extend((label, partial(self._new_office_file, office, kind))
                                   for kind, label in office.available())
                actions.append(("打开桌面文件夹", self._show_desktop_folder))
            actions.extend([("按名称排列", partial(self.change, "已按名称排列", self.layout.sort, self.title)),
                            ("全选本页　Ctrl+A", self.select_all)])
        if self.layout.history:
            actions.append(("撤销　Ctrl+Z", self.undo))
        anchor = self.stage if point else (self.members or self.icons).get(key, self.canvas)
        popup(anchor, actions, point)

    def select_all(self):
        self.selected = set(self.icons)
        self._paint_selection()

    def _key(self, _keys, code, _hardware, mods):
        focus = self.window.get_focus()
        if focus and focus.get_ancestor(Gtk.Popover):
            return False
        if self.editor:
            if code == Gdk.KEY_Escape:
                self.open_folder(self.folder, self.folder_page)
                return True
            return False
        items = self.members or self.icons
        key = next((app for app, item in items.items() if item == focus), None)
        tile = self.layout.containing(key)
        ctrl = bool(mods & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(mods & Gdk.ModifierType.SHIFT_MASK)
        if code == Gdk.KEY_Escape:
            self.close_folder()
            self.selected.clear()
            self._paint_selection()
            self._hide_notice()
        elif ctrl and code == Gdk.KEY_z:
            self.undo()
        elif ctrl and code == Gdk.KEY_a and not self.folder:
            self.select_all()
        elif ctrl and code == Gdk.KEY_g and not self.folder:
            self._group_selected()
        elif code == Gdk.KEY_F2 and (self.folder or (tile and tile.folder)):
            self.open_folder(self.folder or tile, self.folder_page if self.folder else 0, edit=True)
        elif code == Gdk.KEY_Menu or (shift and code == Gdk.KEY_F10):
            self.context(key)
        elif code == Gdk.KEY_Delete and (key or self.selected):
            self._remove(key or self._selection()[0])
        elif code == Gdk.KEY_BackSpace and self.folder and key:
            self._extract(key)
        elif code in (Gdk.KEY_Page_Down, Gdk.KEY_Page_Up):
            self.turn(1 if code == Gdk.KEY_Page_Down else -1)
        elif key and ctrl and code == Gdk.KEY_space and not self.folder:
            self.selected.symmetric_difference_update({key})
            self._paint_selection()
        elif code in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Left, Gdk.KEY_Right) and items:
            if self.folder:
                step = {Gdk.KEY_Up: -3, Gdk.KEY_Down: 3, Gdk.KEY_Left: -1, Gdk.KEY_Right: 1}
            else:
                rows = sum(x == self.cells[0][0] for x, _ in self.cells)
                step = {Gdk.KEY_Up: -1, Gdk.KEY_Down: 1, Gdk.KEY_Left: -rows, Gdk.KEY_Right: rows}
            delta = step[code]
            if key and ctrl:
                if self.folder:
                    self.change("已调整顺序", self.layout.reorder, self.folder, key,
                                self.folder.apps.index(key) + delta, reveal=key, reopen=True)
                elif 0 <= tile.slot + delta < model.MAX_ITEMS:
                    self.change("已移动图标", self.layout.place, key, tile.slot + delta, True, reveal=key)
            elif self.folder:
                i = self.folder.apps.index(key) + delta if key else self.folder_page * model.FOLDER_SIZE
                if 0 <= i < len(self.folder.apps):
                    if self.folder.apps[i] not in items:
                        self.open_folder(self.folder, i // model.FOLDER_SIZE)
                    self.members[self.folder.apps[i]].grab_focus()
            else:
                visible = {item.slot % self.capacity: item.apps[0] for item in self.layout.tiles
                           if item.apps[0] in self.icons}
                vector = {Gdk.KEY_Up: (0, -1), Gdk.KEY_Down: (0, 1),
                          Gdk.KEY_Left: (-1, 0), Gdk.KEY_Right: (1, 0)}
                index = model.neighbor(self.cells, visible, tile.slot % self.capacity,
                                       vector[code]) if tile else min(visible)
                new = visible[index]
                if shift and key:
                    self.selected.update((key, new))
                    self._paint_selection()
                items[new].grab_focus()
        elif code in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and key:
            items[key].emit("clicked")
        else:
            return False
        return True

    def attach_drag(self, widget, key, origin, menu=None):
        # Both surfaces belong to this process. Transfer no path, command or app
        # identity to an external target, and reject arbitrary text drops.
        source = Gtk.DragSource()
        source.set_actions(Gdk.DragAction.COPY)
        source.connect("prepare", self._prepare, key, origin)
        # The drag source belongs to this widget. Pass no strong reference
        # to the widget as signal data, even while no drag is in progress.
        source.connect("drag-begin", self._begin_drag, menu)
        source.connect("drag-end", self._end_drag, menu)
        widget.add_controller(source)

    def _prepare(self, _source, _x, _y, key, origin):
        self.drag = (key, origin, uuid4().hex)
        return Gdk.ContentProvider.new_for_value(self.drag[2])

    def _begin_drag(self, source, _drag, menu):
        widget = source.get_widget()
        if widget is None:
            return
        self._hide_notice()
        # Offset the drag image so the live cover stays visible beneath the pointer.
        source.set_icon(Gtk.WidgetPaintable.new(widget), 5, 5)
        if menu:
            self.close_folder()
            lower_surface(menu.window)

    def _end_drag(self, _source, _drag, _delete, menu):
        self._leave()
        self.drag = None
        if menu:
            menu.hide()

    def _leave(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        if self.preview:
            item, image = self.preview
            body = item.get_child()
            body.remove(body.get_first_child())
            body.prepend(image)
            item.remove_css_class("drop-here")
        self.hover = self.preview = None

    def _unmap(self, *_):
        if self._auto_timer is not None:
            GLib.source_remove(self._auto_timer)
            self._auto_timer = None
        self._leave()
        self._hide_notice()

    def _motion(self, _target, x, y):
        if not self.drag:
            return Gdk.DragAction(0)
        key, origin, _ = self.drag
        hit = self._at(x, y)
        if hit != self.hover:
            self._leave()
            self.hover = hit
            source = self.layout.containing(key)
            if (hit and not self.folder and (not source or hit not in source.apps)
                    and not (origin == "desktop" and source.folder)):
                self.timer = GLib.timeout_add(model.HOVER_MS, self._preview, hit, key)
        return Gdk.DragAction.COPY

    def _preview(self, hit, key):
        self.timer = None
        if self.drag and self.hover == hit and hit in self.icons:
            item = self.icons[hit]
            body = item.get_child()
            old = body.get_first_child()
            self.preview = (item, old)
            body.remove(old)
            body.prepend(self._cover(self.layout.containing(hit).apps[:3] + (key,)))
            item.add_css_class("drop-here")
        return False

    def _drop(self, _target, value, x, y):
        if not self.drag or value != self.drag[2]:
            return False
        key, origin, _ = self.drag
        hit = self._at(x, y)
        group = hit and hit == self.hover and self.preview
        self._leave()
        if self.folder and self._inside(self.card, self.stage, x, y):
            if hit and hit != key:
                self.change("已调整顺序", self.layout.reorder, self.folder, key,
                            self.folder.apps.index(hit), reveal=key, reopen=True)
            return True
        if group:
            self.change("已合并到文件夹", self.layout.group, [key],
                        self.layout.containing(hit), reveal=key)
        else:
            i = min(range(self.capacity), key=lambda n: (self.cells[n][0] + 50 - x) ** 2
                    + (self.cells[n][1] + 32 - y) ** 2)
            slot = self.page * self.capacity + i
            self.change("已添加到桌面" if origin == "launcher" else "已移动图标",
                        self.layout.place, key, slot, origin == "desktop", reveal=key)
        return True
