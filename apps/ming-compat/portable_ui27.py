"""Personal AppImage pane for the existing GTK 4 Store scroller."""
import re
import threading

import portable_store27 as channel

__all__ = ("widget",)
_VERBS = {"install": "安装", "update": "更新", "rollback": "回退", "remove": "卸载"}
# Main-context only. Keep the slot until completion even when a page is replaced.
_ACTIVE = {}


def widget(app_id, on_shortcut=None):
    """Return a Gtk.Box. Opening this pane performs no network or disk operations."""
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk, Pango
    return _Pane(app_id, Gtk, Adw, Gio, GLib, Pango, on_shortcut=on_shortcut).box


class _Pane:
    def __init__(self, app_id, gtk, adw, gio, glib, pango, on_shortcut=None):
        self.app_id = app_id
        self.on_shortcut = on_shortcut
        self.gtk, self.adw, self.gio, self.glib, self.pango = gtk, adw, gio, glib, pango
        self.box = gtk.Box(orientation=gtk.Orientation.VERTICAL, hexpand=True, spacing=12,
                           margin_top=12, margin_bottom=12)
        self.epoch = 0
        self.closed = False
        self.pending = None
        self.box.connect("notify::parent", self._parent_changed)
        self.box.connect("unrealize", self._detach)
        try:
            self.item = channel._entry(app_id)
        except channel.Problem as exc:
            self._text(str(exc))
            return
        self._heading("个人应用 · AppImage", focus=False)
        self._text(f"{self.item.name}  {self.item.current.version} · amd64 · "
                   f"{glib.format_size(self.item.current.size)}")
        notice = channel.compatibility_notice(self.item)
        self._text(notice or "先检查本机版本和可用安装位置。确认安装或更新后才会联网下载。")
        self._button(self._actions(), "查看本机状态", self._refresh, "suggested-action")

    def _parent_changed(self, box, _pspec):
        if box.get_parent() is None:
            self._detach(box)

    def _detach(self, _box):
        self.closed = True
        if self.pending:
            # The backend samples this before the commit point. It never kills a
            # copy, interrupts the pointer switch or undoes a successful commit.
            self.pending.set()
        self.box = None

    def _text(self, text, style=None, *, copy=False):
        label = self.gtk.Label(label=text, wrap=True, xalign=0, selectable=copy,
                               wrap_mode=self.pango.WrapMode.WORD_CHAR, max_width_chars=68)
        if style:
            label.add_css_class(style)
        self.box.append(label)
        return label

    def _heading(self, text, *, focus=True):
        self.epoch += 1
        while self.box.get_first_child():
            self.box.remove(self.box.get_first_child())
        heading = self._text(text, "title-4")
        if focus:
            # Move the reading position to the beginning, never to a consent button.
            heading.set_focusable(True)
            heading.grab_focus()

    def _actions(self):
        if hasattr(self.adw, "WrapBox"):
            actions = self.adw.WrapBox(child_spacing=8, line_spacing=8)
        else:
            actions = self.gtk.Box(orientation=self.gtk.Orientation.VERTICAL, spacing=8)
        self.box.append(actions)
        return actions

    def _button(self, actions, title, callback, style=None):
        button = self.gtk.Button(label=title, halign=self.gtk.Align.START)
        if style:
            button.add_css_class(style)
        epoch = self.epoch

        def clicked(_):
            if not self.closed and epoch == self.epoch:
                callback()

        button.connect("clicked", clicked)
        actions.append(button)
        return button

    def _error(self, message):
        self._heading("请重新检查")
        self._text(message)
        self._button(self._actions(), "重试检查", self._refresh)

    def _background(self, title, work, done, *, download=False, notice=""):
        if self.pending:
            return
        if self.app_id in _ACTIVE:
            self._error("此应用的上一项操作还在处理，请稍后重试。")
            return
        self._heading(title)
        stop = threading.Event()
        root = self.box.get_root()
        application = root.get_application() if root else None
        if download:
            bar = self.gtk.ProgressBar(hexpand=True)
            self.box.append(bar)
            detail = self._text("正在核对发布记录…")
            self._text("离开此页将取消尚未提交的下载。已开始的安装会安全完成。", "dim-label")

            def cancel():
                stop.set()
                button.set_sensitive(False)
                detail.set_label("正在请求取消，请等待当前步骤结束。")

            button = self._button(self._actions(), "取消下载", cancel)
        else:
            self._text(notice + "正在核对本机信息，请稍候。", "dim-label")

        def report(received, total):
            if not self.closed and self.pending is stop and not stop.is_set():
                bar.set_fraction(min(1.0, received / total))
                if received == total:
                    button.set_sensitive(False)
                    detail.set_label("下载摘要已核对。正在检查安装位置并提交…")
                else:
                    detail.set_label(f"{received * 100 // total}% · {self.glib.format_size(received)}"
                                     f" / {self.glib.format_size(total)}")
            return False

        def finish(result, error):
            try:
                if _ACTIVE.get(self.app_id) is stop:
                    del _ACTIVE[self.app_id]
                self.pending = None
                if not self.closed:
                    if error:
                        self._error(notice + error)
                    else:
                        done(result)
            finally:
                if application:
                    application.release()
            return False

        def run():
            try:
                progress = (lambda n, total: self.glib.idle_add(report, n, total)) if download else None
                result = work(stop, progress)
            except channel.Problem as exc:
                self.glib.idle_add(finish, None, str(exc) or "本次操作未完成。")
            except Exception:
                # Never surface exceptions containing transport URLs or environment details.
                self.glib.idle_add(finish, None, "无法确认结果，请检查网络、安装盘和兼容中心。")
            else:
                self.glib.idle_add(finish, result, None)

        _ACTIVE[self.app_id] = self.pending = stop
        if application:
            application.hold()
        try:
            threading.Thread(target=run, name="ming-store-portable", daemon=False).start()
        except RuntimeError:
            finish(None, "暂时无法启动后台任务。")

    def _refresh(self, message=""):
        self._background("检查本机状态", lambda *_: channel.review(self.app_id),
                         lambda plan: self._status(plan, message), notice=message)

    def _status(self, plan, message=""):
        old, target = plan["installed"], plan["target"]
        action = plan["action"]
        title = {"install": "尚未安装", "update": "可更新", "current": "已是商店当前版本",
                 "unavailable": "已安装" if old else "尚未安装"}[action]
        self._heading(title)
        if message:
            self._text(message)
        if old:
            self._text(f"已安装 {old['version']} · {self.glib.format_size(old['size'])}")
            self._text(old["installed_file"], copy=True)
        if action == "unavailable":
            self._text(plan["description"])
            actions = self._actions()
            self._button(actions, "刷新状态", self._refresh)
            if old:
                self._button(actions, "卸载…", lambda: self._preview("remove"))
            return
        if action != "current":
            self._text(f"商店版本 {target.version} · {self.glib.format_size(target.size)}")
        self._text("GitHub · " + self.item.repo, "dim-label", copy=True)
        self._text("应用以你的账户权限运行，可访问个人文件和网络。商店不额外提供沙盒隔离。")
        actions = self._actions()
        if old:
            self._button(actions, "打开", lambda: self._open(old), "suggested-action")
        if action != "current":
            self._button(actions, "预览" + _VERBS[action], lambda: self._preview(action),
                         None if old else "suggested-action")
        self._button(actions, "刷新状态", self._refresh)
        if plan["can_rollback"]:
            self._button(actions, "回退…", lambda: self._preview("rollback"))
        if old:
            self._button(actions, "卸载…", lambda: self._preview("remove"))

    def _preview(self, action):
        self._background("检查" + _VERBS[action] + "计划", lambda *_: channel.review(self.app_id, action),
                         self._confirm)

    def _confirm(self, plan):
        action = plan["action"]
        verb = _VERBS[action]
        self._heading(f"{verb} {self.item.name}？")
        self._text(plan["description"], copy=True)
        if action != "install":
            self._text("请先保存工作并关闭正在使用的应用。")
        actions = self._actions()
        self._button(actions, "取消", self._refresh)
        self._button(actions, "确认" + verb, lambda: self._apply(plan),
                     "destructive-action" if action in ("remove", "rollback") else "suggested-action")

    def _apply(self, plan):
        action = plan["action"]
        download = action in ("install", "update")

        def work(stop, progress):
            result = channel.apply(plan, confirmed=True, cancel=stop, progress=progress)
            if result.get("ok") is not True or result["action"] != action or result["app_id"] != self.app_id:
                raise channel.Problem("操作结果不一致，请重新检查本机状态。")
            if self.on_shortcut and action in ("install","update","remove"):
                try:
                    self.on_shortcut(action,plan["managed_id"])
                except (OSError,ValueError,RuntimeError,TypeError,KeyError):
                    pass
            return result

        def applied(result):
            message = "已" + _VERBS[action] + "。" + " ".join(result.get("warnings", []))
            self._refresh(message)

        self._background("正在下载" if download else "正在" + _VERBS[action], work, applied, download=download)

    def _open(self, expected):
        def launch(stop, _progress):
            fresh = channel.review(self.app_id)
            if fresh["action"] == "unavailable":
                raise channel.Problem(fresh["description"])
            record = fresh["installed"]
            if (not record or record != expected or not re.fullmatch("[a-f0-9]{64}", record["managed_id"])
                    or stop.is_set()):
                raise channel.Problem("安装状态已变化，请重新检查后打开。")
            flags = self.gio.SubprocessFlags
            self.gio.Subprocess.new([channel.APPIMAGE, "run", record["managed_id"]],
                                    flags.STDOUT_SILENCE | flags.STDERR_SILENCE)
            return fresh

        self._background("核对应用文件", launch, lambda plan: self._status(plan, "已发送打开请求。"))
