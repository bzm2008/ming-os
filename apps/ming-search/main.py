#!/usr/bin/python3 -I
"""Ming 智能搜索 — on-demand GTK4 launcher. Super+Space is bound by the shell."""
from functools import cached_property
from pathlib import Path
import json
import os
import sys
import threading

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ming_search import (BIN, HERE, LIB, SCOPES, Cancelled, Hit, Token, catalog_terms, command,
                         destination, file_action, local_files, search, store_query)
import broker
import pictures


def shell_catalog():
    # An independently upgraded search package may still be running on RC3.
    root = Path("/usr/lib/ming-os") if HERE.parent == LIB else HERE.parents[1] / "desktop/shell"
    if not (root / "ming_shell/catalog27.py").is_file():
        return None
    sys.path.insert(0, str(root))
    try:
        from ming_shell import catalog27
        return catalog27
    finally:
        sys.path.pop(0)


CATALOG = shell_catalog()


IDLE_MS = 50_000
MIN_AVAILABLE_KIB = 768 * 1024


def reuse_budget(settings_path, meminfo_path):
    """Decide at close, never during startup. Uncertain memory or settings fail closed."""
    if os.environ.get("MING_WM_LOW_MEMORY") == "1":
        return 0
    try:
        with meminfo_path.open(encoding="ascii") as source:
            available = next(int(line.split()[1]) for line in source if line.startswith("MemAvailable:"))
        if available < MIN_AVAILABLE_KIB or settings_path.is_symlink():
            return 0
        if settings_path.exists():
            if not settings_path.is_file() or settings_path.stat().st_size > 1024 * 1024:
                return 0
            data = json.loads(settings_path.read_bytes())
            if (not isinstance(data, dict) or not isinstance(data.get("appearance", {}), dict)
                    or data.get("appearance.lightweight") or data.get("appearance", {}).get("lightweight")):
                return 0
    except (OSError, ValueError, IndexError, RecursionError, StopIteration):
        return 0
    return IDLE_MS


def style():
    # Prefer the packaged header-sized image. Source runs and older packages
    # still work with the shared wallpaper, or just the CSS color.
    terrace = HERE / "terrace-preview.png"
    if not terrace.is_file():
        terrace = (Path("/usr/share/backgrounds/ming/terrace.png") if HERE.parent == LIB
                   else HERE.parents[1] / "desktop/design/wallpapers/terrace.png")
    backdrop = f'url("{terrace.as_uri()}")' if terrace.is_file() else "none"
    css = (HERE / "style.css").read_text(encoding="utf-8").replace("__TERRACE__", backdrop)
    provider = Gtk.CssProvider()
    provider.load_from_data(css.encode())
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def column(gap=0, css=None):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap, css_classes=[css] if css else [])


def text(value, css="muted", wrap=False):
    widget = Gtk.Label(label=value, xalign=0, css_classes=[css])
    if wrap:
        widget.set_wrap(True)
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    else:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
    return widget


def connect_click(widget, callback, owner):
    def clicked(_):
        callback()
    if owner is None:
        widget.connect("clicked", clicked)
    else:
        owner.bind_signal(widget, "clicked", clicked)


def button(title, callback, css="flat", *, owner=None):
    widget = Gtk.Button(label=title, css_classes=[css])
    connect_click(widget, callback, owner)
    return widget


def icon_button(name, title, callback, *, owner=None):
    widget = Gtk.Button(icon_name=name, tooltip_text=title, css_classes=["flat", "circular"])
    widget.update_property([Gtk.AccessibleProperty.LABEL], [title])
    connect_click(widget, callback, owner)
    return widget


def scroller(child):
    return Gtk.ScrolledWindow(child=child, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)


def plain_text(value="", editable=False):
    area = Gtk.TextView(editable=editable, cursor_visible=editable, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                        top_margin=14, bottom_margin=14, left_margin=16, right_margin=16,
                        pixels_below_lines=4)
    area.get_buffer().set_text(value)
    return area


def files_allowed():
    config=Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')/'ming/search.json'
    try:
        if config.is_symlink() or config.stat().st_size > 16384 or not config.is_file():
            return False
        data=json.loads(config.read_text())
        return isinstance(data,dict) and data.get('files', True) is True
    except FileNotFoundError:
        return True
    except (OSError, ValueError, RecursionError):
        return False


class Desktop:
    def __init__(self):
        self.home = Path.home()
        self.desktop = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP) or
                            self.home / "Desktop")
        self.icons, self.infos = {}, {}
        self.recent = []
        self.loading = CATALOG is not None
        if self.loading:
            # Do not launch a lower-ranked file on Enter while apps are loading.
            self.apps = []

    def replace_apps(self, entries):
        icons, infos, hits = {}, {}, []
        for app in CATALOG.model.build_apps(entries):
            key = os.path.basename(app.desktop_file)
            if key == "ming-search.desktop":
                continue
            infos[key] = app
            icons[key] = (Gio.FileIcon.new(Gio.File.new_for_path(app.icon))
                          if os.path.isabs(app.icon) else Gio.ThemedIcon.new(app.icon))
            terms = " ".join([app.generic_name, *app.keywords])
            hits.append(Hit(app.name, app.category, "app", key, app.icon, terms))
        self.infos, self.icons, self.apps = infos, icons, hits
        self.active_ids = {name.removesuffix(".desktop") for name in infos}
        self.loading = False

    @cached_property
    def apps(self):
        # The empty home view has four built-in actions. A query supplied
        # before the first frame must still see the complete real catalog.
        apps = []
        for info in Gio.AppInfo.get_all():
            key = info.get_id()
            if not key or key in self.infos or not info.should_show() or key == "ming-search.desktop":
                continue
            self.infos[key] = info
            name = info.get_display_name() or key
            apps.append(Hit(name, info.get_description() or key.removesuffix(".desktop"),
                            "app", key, "application-x-executable-symbolic"))
            icon = info.get_icon()
            if isinstance(icon, (Gio.ThemedIcon, Gio.FileIcon)):
                self.icons[key] = icon
        return sorted(apps, key=lambda item: item.title.casefold())

    def load_recents(self):
        settings = Gtk.Settings.get_default()
        if (files_allowed() and hasattr(Gtk, "RecentManager") and settings.find_property("gtk-recent-files-enabled")
                and settings.get_property("gtk-recent-files-enabled")):
            for item in Gtk.RecentManager.get_default().get_items():
                if item.is_local() and not item.get_private_hint():
                    self.recent.append(item.get_uri())
                    if len(self.recent) == 50:
                        break

    def files(self, query, token):
        if not files_allowed():
            return [], False
        return local_files(self.home, self.recent, query, token)

    def open(self, hit):
        if hit.kind == "app":
            if CATALOG is not None:
                return CATALOG.launch(self.infos.get(hit.target))
            return self.infos[hit.target].launch([], None)
        if hit.kind in ("file", "recent"):
            kind, target = file_action(self.home, hit)
            if kind == "document":
                return Gio.AppInfo.launch_default_for_uri(target, None)
            argv = [BIN + "ming-files", target]
        else:
            argv = command(hit)
        return Gio.Subprocess.new(argv, Gio.SubprocessFlags.NONE) is not None

    def request_ai(self, mode, packet, done):
        # Only the operation name goes in argv. The account check gets no text.
        flags = Gio.SubprocessFlags
        child = Gio.Subprocess.new([sys.executable, "-I", str(HERE / "broker.py"), mode],
                                   flags.STDIN_PIPE | flags.STDOUT_PIPE | flags.STDERR_SILENCE)

        def finished(process, result):
            try:
                _, message, _ = process.communicate_utf8_finish(result)
                reply = json.loads(message) if process.get_successful() else None
            except (GLib.Error, TypeError, ValueError):
                reply = None
            done(reply if isinstance(reply, dict) else {"error": broker.UNAVAILABLE})

        child.communicate_utf8_async(json.dumps(packet) if packet else "", None, finished)
        return child.force_exit


class SearchWindow(Adw.ApplicationWindow):
    def bind_signal(self, widget, name, callback, *args):
        # GTK holds Python callbacks outside the Python GC's reference graph.
        # Disconnect exactly the handlers installed for this window at close.
        self.handlers.append((widget, widget.connect(name, callback, *args)))

    def __init__(self, application, desktop):
        super().__init__(application=application, title="智能搜索", icon_name="ming-search")
        self.set_default_size(696, 526)
        self.add_css_class("ming-search")
        self.desktop = desktop
        self.catalog_watch = None
        self.file_results = []
        self.pending = self.job = self.cancel_request = None
        self.worker = None
        self.notice = ""
        self.scope, self.hits, self.partial = "全部", [], False
        self.chosen = self.undo_plan = None
        self.preedit = self.ime_confirming = False
        self.closed = self.private = False
        self.handlers = []
        self.bind_signal(self, "close-request", self.close_search)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.bind_signal(keys, "key-pressed", self.key)
        self.bind_signal(keys, "key-released", self.release_key)
        self.add_controller(keys)

        self.stack = Gtk.Stack()
        self.set_content(self.stack)
        self.main = column()
        self.stack.add_named(self.main, "search")
        self.panel = column()
        self.stack.add_named(self.panel, "detail")
        handle = Gtk.WindowHandle()
        self.main.append(handle)
        banner = column(10, "banner")
        handle.set_child(banner)
        title = Gtk.Box(spacing=9)
        title.append(text("智能搜索", "identity"))
        title.append(Gtk.Image(icon_name="changes-prevent-symbolic", css_classes=["safe"]))
        local = text("本机检索", "safe")
        local.set_hexpand(True)
        title.append(local)
        title.append(icon_button("window-close-symbolic", "关闭搜索", self.close, owner=self))
        banner.append(title)
        bar = Gtk.Box(spacing=10)
        self.entry = Gtk.Entry(hexpand=True, placeholder_text="查应用、文件、设置，或输入算式",
                               max_length=1024, primary_icon_name="system-search-symbolic")
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ["搜索内容"])
        self.bind_signal(self.entry, "changed", self.refresh)
        self.bind_signal(self.entry, "activate", self.submit_query)
        self.bind_signal(self.entry.get_delegate(), "preedit-changed", self.preedit_changed)
        self.bind_signal(self.entry, "icon-release", self.clear_query)
        bar.append(self.entry)
        self.ai = button("询问 AI", self.preview_ai, "ask", owner=self)
        self.ai.set_tooltip_text("先查看将发往 Scallion 的内容，再决定是否发送")
        bar.append(self.ai)
        banner.append(bar)

        self.tab_bar = tabs = Gtk.Box(spacing=4, css_classes=["tabs"])
        self.tabs = {}
        for name in SCOPES:
            tab = Gtk.ToggleButton(label=name, css_classes=["flat"])
            if self.tabs:
                tab.set_group(self.tabs["全部"])
            self.bind_signal(tab, "toggled", self.set_scope, name)
            self.tabs[name] = tab
            tabs.append(tab)
        tabs.append(Gtk.Box(hexpand=True))
        self.shop = button("商店搜索", self.open_store, owner=self)
        self.shop.set_tooltip_text("在应用商店打开此搜索，可能联网")
        tabs.append(self.shop)
        self.main.append(tabs)
        self.results = Gtk.ListBox(activate_on_single_click=True, css_classes=["results"])
        self.bind_signal(self.results, "row-activated", lambda _, row: self.activate_row(row))
        self.empty = text("没有找到匹配项", "muted", wrap=True)
        self.empty.set_halign(Gtk.Align.CENTER)
        self.results.set_placeholder(self.empty)
        self.scroll = scroller(self.results)
        self.main.append(self.scroll)
        foot = Gtk.Box(spacing=12, css_classes=["foot"])
        self.status = text("")
        self.status.set_hexpand(True)
        foot.append(self.status)
        self.undo = button("撤销整理", self.undo_pictures, owner=self)
        self.undo.set_visible(False)
        foot.append(self.undo)
        foot.append(text("↑ ↓ 选择     ↵ 打开     Esc 关闭"))
        self.main.append(foot)
        self.tabs["全部"].set_active(True)
        self.theme = Adw.StyleManager.get_default()
        self.bind_signal(self.theme, "notify::dark", self.dark)
        self.bind_signal(self.theme, "notify::high-contrast", self.dark)
        self.dark()
        self.catalog_source = None
        self.catalog_tick = self.add_tick_callback(self.queue_catalog) if isinstance(desktop, Desktop) else None

    def queue_catalog(self, *_):
        self.catalog_tick = None
        # Schedule below GTK frame processing. Neither calling present() nor
        # constructing the window synchronously enumerates installed apps.
        if not self.closed:
            self.catalog_source = GLib.idle_add(self.prepare_catalog, priority=GLib.PRIORITY_LOW)
        return False

    def prepare_catalog(self):
        self.catalog_source = None
        self.desktop.load_recents()
        if (self.desktop.recent and not self.job and not self.entry.get_text().strip()
                and self.scope in ("全部", "文件") and self.stack.get_visible_child() == self.main):
            self.refresh()
        if getattr(self.desktop, "loading", False):
            self.catalog_watch = CATALOG.Watch(self.update_apps)
            self.catalog_watch.request(1)
        else:
            _ = self.desktop.apps
        return False

    def update_apps(self, entries):
        if self.closed:
            return
        if entries is None:
            self.desktop.loading = False
            self.inform("暂时无法读取应用，请稍后重新打开搜索")
            return
        self.desktop.replace_apps(entries)
        if self.stack.get_visible_child() == self.main and self.scope in ("应用", "全部", "操作"):
            # Rebuild rows on icon-only upgrades too. Do not repeat file I/O.
            self.hits = []
            self.render(self.file_results)

    def dark(self, *_):
        (self.add_css_class if self.theme.get_dark() else self.remove_css_class)("night")
        (self.add_css_class if self.theme.get_high_contrast() else self.remove_css_class)("contrast")

    def clear_query(self, entry, position):
        if position == Gtk.EntryIconPosition.SECONDARY:
            entry.set_text("")

    def set_scope(self, tab, name):
        if tab.get_active():
            self.scope = name
            self.refresh()
            self.entry.grab_focus_without_selecting()

    def cancel_files(self):
        if self.pending:
            GLib.source_remove(self.pending)
            self.pending = None
        if self.job:
            self.job.cancelled = True
            self.job = None

    def refresh(self, *_):
        if self.closed:
            return
        self.cancel_files()
        self.chosen = None
        self.notice = ""
        query = self.entry.get_text().strip()
        self.entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY,
                                           "edit-clear-symbolic" if query else None)
        self.ai.set_sensitive(bool(query))
        self.partial = False
        self.scroll.get_vadjustment().set_value(0)
        if self.scope in ("全部", "文件") and (query or self.desktop.recent):
            self.job = Token()
            self.pending = GLib.timeout_add(135 if query else 1, self.start_files, query, self.job)
        self.render([])

    def start_files(self, query, token):
        # At most one worker and one debounced query, even on a stalled disk.
        if self.worker and self.worker.is_alive():
            self.pending = GLib.timeout_add(50, self.start_files, query, token)
            return False
        self.pending = None
        desktop = self.desktop

        def worker():
            try:
                token.raise_if_cancelled()
                files, partial = desktop.files(query, token)
            except Cancelled:
                return
            except (OSError, ImportError, ValueError, RuntimeError):
                files, partial = [], True
            if not token.cancelled:
                GLib.idle_add(self.finish_files, token, files, partial)

        self.worker = threading.Thread(target=worker, name="ming-search-files", daemon=True)
        self.worker.start()
        return False

    def finish_files(self, token, files, partial):
        if token is self.job:
            self.job, self.partial = None, partial
            self.render(files if files_allowed() else [])
        return False

    def inform(self, message):
        self.notice = message
        self.status.set_label(message)

    def render(self, files):
        query = self.entry.get_text()
        use_apps = self.scope == "应用" or (self.scope == "全部" and query.strip())
        self.file_results = files
        loading = use_apps and getattr(self.desktop, "loading", False)
        hits = [] if loading else search(query, self.scope, self.desktop.apps if use_apps else (), files,
                                         active_ids=getattr(self.desktop, "active_ids", None))
        if loading:
            self.status.set_label("正在读取本机应用…")
        elif self.notice:
            self.status.set_label(self.notice)
        elif self.job:
            self.status.set_label("正在本机匹配文件名…")
        elif self.partial:
            self.status.set_label("只显示部分文件，可在「文件」中继续查找")
        elif self.scope == "应用":
            self.status.set_label(f"{len(hits)} 项结果" if query.strip() else "按应用名、类别或关键词查找")
        elif self.scope in ("设置", "操作"):
            self.status.set_label(f"{len(hits)} 项结果")
        elif not query.strip():
            self.status.set_label("试试「连不上 Wi-Fi」或「下载微信」")
        else:
            self.status.set_label(f"{len(hits)} 项结果  ·  文件只匹配名称")
        self.empty.set_label("正在读取应用列表…" if loading else "正在本机查找…" if self.job else
                             "输入文件名开始搜索" if self.scope == "文件" and not query.strip()
                             else "没有找到匹配项，请换个关键词或搜索商店")
        if self.hits == hits and (hits or not self.results.get_row_at_index(0)):
            return
        # A file worker often appends results below the already selectable
        # application and settings rows. Preserve their icons and selection.
        prefix = 0
        for old, new in zip(self.hits, hits):
            if old != new:
                break
            prefix += 1
        self.hits = hits
        while (row := self.results.get_row_at_index(prefix)) is not None:
            self.results.remove(row)
        for hit in hits[prefix:]:
            row = Gtk.ListBoxRow()
            row.hit = hit
            line = Gtk.Box(spacing=13)
            icon_key = hit.target + ".desktop" if hit.kind == "tool" else hit.target
            icon = self.desktop.icons.get(icon_key) if hit.kind in ("app", "tool") else None
            picture = Gtk.Image.new_from_gicon(icon) if icon else Gtk.Image(icon_name=hit.icon)
            picture.set_pixel_size(22)
            picture.add_css_class("badge")
            line.append(picture)
            description = column(2)
            description.set_hexpand(True)
            heading = text(hit.title, "heading")
            heading.set_tooltip_text(hit.title)
            description.append(heading)
            detail = text(hit.detail)
            detail.set_tooltip_text(hit.detail)
            description.append(detail)
            line.append(description)
            line.append(text(hit.tag, "tag"))
            row.set_child(line)
            self.results.append(row)
        if hits:
            index = hits.index(self.chosen) if self.chosen in hits else 0
            self.results.select_row(self.results.get_row_at_index(index))

    def preedit_changed(self, _delegate, composing):
        self.preedit = bool(composing)
        # Keep the first result at the same height while the candidate bar
        # occupies the category strip. Do not leave clipped labels beneath it.
        self.tab_bar.set_opacity(0.0 if self.preedit else 1.0)
        self.tab_bar.set_can_target(not self.preedit)

    def submit_query(self, _entry):
        if not self.preedit and not self.ime_confirming:
            self.activate_row(self.results.get_selected_row())

    def release_key(self, _controller, code, _keycode, _state):
        if code in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.ime_confirming = False

    def key(self, _controller, code, _keycode, state):
        main = self.stack.get_visible_child() == self.main
        self.ime_confirming = self.preedit and code in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
        if main and self.preedit:
            # Esc and arrows belong to the input method until it commits or cancels.
            return False
        if code == Gdk.KEY_Escape:
            self.close() if main else self.back()
            return True
        if not main:
            return False
        if state & Gdk.ModifierType.CONTROL_MASK and Gdk.KEY_1 <= code <= Gdk.KEY_5:
            self.tabs[SCOPES[code - Gdk.KEY_1]].set_active(True)
            return True
        if code not in (Gdk.KEY_Up, Gdk.KEY_Down) or not self.hits:
            return False
        row = self.results.get_selected_row()
        step = 1 if code == Gdk.KEY_Down else -1
        index = (row.get_index() + step) % len(self.hits) if row else 0
        row = self.results.get_row_at_index(index)
        self.results.select_row(row)
        self.chosen = row.hit
        self.entry.grab_focus_without_selecting()
        rect = row.get_allocation()
        self.scroll.get_vadjustment().clamp_page(rect.y, rect.y + rect.height)
        return True

    def activate_row(self, row):
        if row is None:
            return
        hit = row.hit
        if hit.kind == "copy":
            self.get_clipboard().set(hit.target)
            self.inform("已复制计算结果")
        elif hit.kind == "preview":
            self.preview_pictures(hit.target)
        elif hit.kind == "summary":
            self.summary()
        elif hit.kind != "hint":
            self.open(hit)

    def open_store(self):
        query = store_query(self.entry.get_text().strip())
        self.open(Hit("", "", "store", query))

    def open(self, hit):
        try:
            if self.desktop.open(hit):
                if self.undo_plan:
                    self.back()
                else:
                    self.close()
                return
        except (OSError, ValueError, GLib.Error, KeyError):
            pass
        self.back()
        self.inform("无法打开，请检查文件位置或应用是否已安装")

    def close_search(self, *_):
        if self.closed:
            return False
        self.closed = True
        private = (self.private or self.preedit or self.cancel_request is not None
                   or self.worker is not None and self.worker.is_alive())
        if self.catalog_tick:
            self.remove_tick_callback(self.catalog_tick)
            self.catalog_tick = None
        if self.catalog_source:
            GLib.source_remove(self.catalog_source)
            self.catalog_source = None
        if self.catalog_watch:
            self.catalog_watch.close()
            self.catalog_watch = None
        self.file_results = []
        self.cancel_files()
        self.cancel_ai()
        for widget, handler in reversed(self.handlers):
            widget.disconnect(handler)
        self.handlers.clear()
        # Destroy this window normally. The runtime never reuses a widget,
        # a query, a result row, a file inventory or an account preview.
        self.entry.set_enable_undo(False)
        self.entry.set_text("")
        self.clear_panel()
        while (row := self.results.get_row_at_index(0)) is not None:
            self.results.remove(row)
        self.hits = []
        self.chosen = self.plan = self.undo_plan = None
        self.notice = ""
        self.desktop = self.worker = None
        catalog_terms.cache_clear()
        app = self.get_application()
        if isinstance(app, SearchApplication):
            app.prepare_exit(private)
        return False

    def cancel_ai(self):
        if self.cancel_request:
            stop, self.cancel_request = self.cancel_request, None
            stop()

    def back(self):
        self.cancel_ai()
        self.stack.set_visible_child(self.main)
        self.entry.grab_focus_without_selecting()
        self.clear_panel()
        self.refresh()

    def clear_panel(self):
        while (child := self.panel.get_first_child()) is not None:
            self.panel.remove(child)

    def detail(self, title, hint, body, *actions):
        self.private = True
        self.cancel_files()
        self.clear_panel()
        header = Gtk.Box(spacing=10, css_classes=["detail-head"])
        back = icon_button("go-previous-symbolic", "返回本机搜索", self.back)
        header.append(back)
        header.append(text(title, "identity"))
        self.panel.append(header)
        interior = column(14, "interior")
        interior.append(text(hint, "explain", True))
        interior.append(body)
        self.panel.append(interior)
        footer = Gtk.Box(spacing=9, css_classes=["foot"])
        footer.append(Gtk.Box(hexpand=True))
        for action in actions:
            footer.append(action)
        self.panel.append(footer)
        self.stack.set_visible_child(self.panel)
        back.grab_focus()

    def summary(self, previous=""):
        area = plain_text(previous, True)
        buf = area.get_buffer()
        state = text("")
        proceed = button("预览发送内容", lambda: self.preview_ai(buf.get_text(*buf.get_bounds(), True)), "primary")

        def changed(*_):
            length = buf.get_char_count()
            state.set_label(f"{length} / 6000 字符")
            proceed.set_sensitive(0 < length <= 6000 and bool(buf.get_text(*buf.get_bounds(), True).strip()))

        buf.connect("changed", changed)
        changed()
        self.detail("总结文档", "从文档中复制想要概括的选段，粘贴到下方。不会自动读取文件或剪贴板。",
                    scroller(area), state, button("取消", self.back), proceed)
        area.grab_focus()

    def preview_ai(self, selection=None):
        if self.cancel_request:
            return
        summary = selection is not None
        question = selection if summary else self.entry.get_text()
        try:
            confirmed = broker.preview(question, summary)
        except ValueError as error:
            self.inform(str(error))
            return
        revise = (lambda: self.summary(selection)) if summary else self.back

        def ready(account):
            revision = account["revision"]
            hint = (f"将使用的账户　{account['username']}\n"
                    "下方是完整请求，不含搜索结果、文件或历史记录。系统会添加请求编号并按账户选择模型。"
                    "本次联网可能消耗额度。")
            self.detail("发送给 Scallion？", hint, scroller(plain_text(confirmed)),
                        button("Ming 账户", lambda: self.open(destination("account"))),
                        button("返回编辑", revise),
                        button("确认联网发送", lambda: self.send_ai(confirmed, revision), "primary"))

        self.detail("正在核对 Ming 账户", "仅检查本机登录和授权状态，尚未发送文字。",
                    Gtk.Spinner(spinning=True, vexpand=True), button("取消", self.back))
        self.run_ai("account", None, ready)

    def send_ai(self, confirmed, revision):
        if self.cancel_request:
            return

        def answered(reply):
            self.detail("AI 回答", "回答仅供参考。搜索不会运行回答中的命令。",
                        scroller(plain_text(reply["answer"])), button("返回本机搜索", self.back, "primary"))

        self.detail("等待 Scallion 回答", "停止等待会断开本机连接，已经发出的内容无法撤回。",
                    Gtk.Spinner(spinning=True, vexpand=True), button("停止等待", self.back))
        self.run_ai("send", {"confirmed": confirmed, "revision": revision}, answered)

    def run_ai(self, mode, packet, ready):
        def done(reply):
            if self.cancel_request is not stop:
                return
            self.cancel_request = None
            if "error" in reply:
                self.ai_error(reply["error"])
                return
            try:
                ready(reply)
            except (KeyError, TypeError):
                self.ai_error(broker.UNAVAILABLE)

        try:
            stop = self.desktop.request_ai(mode, packet, done)
            self.cancel_request = stop
        except (OSError, GLib.Error):
            self.ai_error(broker.UNAVAILABLE)

    def ai_error(self, message):
        self.detail("暂时无法回答", "本机搜索和系统设置仍可使用。", scroller(plain_text(message)),
                    button("Ming 账户", lambda: self.open(destination("account"))),
                    button("返回本机搜索", self.back, "primary"))

    def preview_pictures(self, mode):
        if self.undo_plan:
            def finish():
                self.undo_plan = None
                self.undo.set_visible(False)
                self.preview_pictures(mode)

            self.detail("开始下一次整理？", "继续后将无法在搜索中撤销上次整理。",
                        Gtk.Box(vexpand=True), button("返回", self.back),
                        button("撤销上次整理", self.undo_pictures), button("继续", finish, "primary"))
            return
        prefix = Gtk.Entry(text="照片", placeholder_text="文件名前缀", max_length=40)
        prefix.update_property([Gtk.AccessibleProperty.LABEL], ["文件名前缀"])
        changes = column(8)
        state = text("")
        confirm = button("确认整理", lambda: self.apply_pictures(self.plan), "primary")

        def refresh(*_):
            self.plan = None
            confirm.set_sensitive(False)
            while (child := changes.get_first_child()) is not None:
                changes.remove(child)
            try:
                root = self.desktop.desktop
                if self.desktop.home not in root.parents or root == self.desktop.home:
                    raise ValueError("桌面不在个人目录内，请在文件管理器中手动整理。")
                self.plan = pictures.preview(root, mode, prefix.get_text())
            except (OSError, RuntimeError):
                state.set_label("桌面或目标目录不可用，请检查位置与权限")
                return
            except ValueError as error:
                state.set_label(str(error))
                return
            total = 0
            for change in self.plan.changes:
                target = ("桌面图片/" if mode == "sort" else "") + change.after
                label = text(f"{change.before}   →   {target}" + ("   ·   已存在，跳过" if change.conflict else ""),
                             "skip" if change.conflict else "change", True)
                changes.append(label)
                total += int(not change.conflict)
            state.set_label((f"可处理 {total} 张" + ("   ·   仅显示部分图片" if self.plan.partial else ""))
                            if self.plan.changes else "未找到可处理的桌面图片")
            confirm.set_sensitive(total > 0)

        body = column(12)
        if mode == "rename":
            body.append(prefix)
            prefix.connect("changed", refresh)
        body.append(scroller(changes))
        self.detail(destination(mode).title, "只处理下列图片，跳过重名或已变化的文件。关闭搜索前可以撤销。",
                    body, state, button("取消", self.back), confirm)
        refresh()

    def undo_pictures(self):
        if self.undo_plan:
            self.apply_pictures(self.undo_plan, True)

    def apply_pictures(self, plan, undo=False):
        try:
            completed, skipped = pictures.apply(plan, undo)
        except (OSError, ValueError, RuntimeError):
            self.back()
            self.inform("位置或权限已改变，请重新检查桌面")
            return
        if undo:
            from dataclasses import replace
            remaining = tuple(item for item in plan.changes if item.after in skipped)
            self.undo_plan = replace(plan, changes=remaining) if remaining else None
        else:
            self.undo_plan = completed if completed.changes else None
        self.undo.set_visible(bool(self.undo_plan))
        self.back()
        self.inform(f"{'已撤销' if undo else '已整理'} {len(completed.changes)} 张，跳过 {len(skipped)} 张")
        if skipped:
            self.detail("部分图片已跳过", "以下文件重名、已改变或无法移动，未强制覆盖。",
                        scroller(plain_text("\n".join(skipped))), button("返回搜索", self.back))


class SearchApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id="os.ming.Search", flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.monitor = None
        self.pressure = False

    def low_memory(self, *_):
        self.pressure = True
        self.set_inactivity_timeout(0)
        if not self.get_windows():
            self.quit()

    def prepare_exit(self, private):
        budget = 0
        if not private and not self.pressure and self.get_dbus_connection():
            config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
            budget = reuse_budget(config / "ming/settings.json", Path("/proc/meminfo"))
        if budget and self.monitor is None:
            # Signal-driven, no polling while idle. Never terminate an active window.
            try:
                self.monitor = Gio.MemoryMonitor.dup_default()
                self.monitor.connect("low-memory-warning", self.low_memory)
            except (AttributeError, GLib.Error):
                budget = 0
        self.set_inactivity_timeout(budget)

    def do_startup(self):
        Adw.Application.do_startup(self)
        style()

    def do_command_line(self, line):
        args = line.get_arguments()[1:]
        if args and (len(args) != 2 or args[0] != "--query"):
            return 2
        self.present_search(args[1] if args else None)
        return 0

    def do_activate(self):
        self.present_search()

    def present_search(self, query=None):
        window = self.get_active_window()
        if window is None:
            window = SearchWindow(self, Desktop())
        if query is not None:
            window.private = True
            if window.stack.get_visible_child() == window.main:
                window.entry.set_text(query)
                window.entry.set_position(-1)
        window.present()
        if window.stack.get_visible_child() == window.main:
            window.entry.grab_focus_without_selecting()


if __name__ == "__main__":
    raise SystemExit(SearchApplication().run(sys.argv))
