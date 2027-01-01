"""Right-side notification history. Shares the daemon's model and session gate."""

from html import unescape
import re
import time

from gi.repository import Gtk

from . import notify_model as model


PAGE = 10  # bound GTK allocations, even with 200 stored notifications


def _label(value, style=None, lines=1):
    label = Gtk.Label(label=value, xalign=0, hexpand=True, max_width_chars=1)
    label.set_ellipsize(3)  # Pango.EllipsizeMode.END
    if lines == 1:
        label.set_single_line_mode(True)
    else:
        label.set_wrap(True)
        label.set_wrap_mode(2)  # Pango.WrapMode.WORD_CHAR
        label.set_lines(lines)
    if style:
        label.add_css_class(style)
    return label


def _icon(name):
    # A notification is untrusted. Never open arbitrary paths/URIs from saved history.
    image = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,180}", name):
        theme = Gtk.IconTheme.get_for_display(image.get_display())
        if theme.has_icon(name):
            image.set_from_icon_name(name)
    image.set_pixel_size(22)
    return image


class NotificationCenter:
    def __init__(self, status, service):
        self.status = status
        self.popover = status.history
        self.service = service
        self.page = 0
        self.pending = None
        self.dirty = None
        self.popover.connect("closed", self._closed)
        if self.service:
            self.service.center = self
            self.changed()
        else:
            self.status.bell.set_sensitive(False)
            self.status.bell.set_tooltip_text("通知服务未启用")

    @property
    def visible(self):
        return self.popover.get_visible()

    def _closed(self, *_):
        self.pending = self.dirty = None
        self.popover.set_child(None)

    def reset(self):
        # Clear the content immediately, before any popdown animation.
        self._closed()
        if self.visible:
            self.popover.popdown()

    def stop(self):
        self.reset()
        if self.service and self.service.center is self:
            self.service.center = None
        self.service = None

    def _blocked(self):
        return (not self.service or not getattr(self.service, "_session", None)
                or self.service._locked or self.status.owner.application.shell_state.locked)

    def changed(self):
        count = self.service.model.unread_count()
        self.status.unread.set_text(str(count) if count < 10 else "9+")
        self.status.unread.set_visible(count > 0)
        self.status.bell.set_tooltip_text("通知 · %d 条未读" % count if count else "通知")
        if self.visible:
            self.dirty = time.monotonic()
            self.service._check_session()

    def open(self):
        self.page = 0
        self._request(None, "open")

    def _request(self, button, command, ident=0, revision=0, key=None):
        if self._blocked():
            self.reset()
            return
        if command != "open" and (not self.visible or not button.get_mapped()):
            return
        if self.pending is None:
            self.pending = (time.monotonic(), command, ident, revision, key)
            self.service._check_session()

    def checked(self, started, allowed):
        # The daemon coalesces probes. Never reuse approval predating this click
        # or the latest notification. A denial drops all pending interactions.
        if not allowed or self._blocked():
            self.reset()
            return
        if ((self.pending and self.pending[0] > started)
                or (self.dirty is not None and self.dirty > started)):
            self.service._check_session()
            return
        if self.pending:
            _, command, ident, revision, key = self.pending
            self.pending = None
            if command == "open":
                self._render()
                self.status._show_popover(self.popover)
                return
            if not self.visible:
                return
            if command == "page":
                self.page = ident
                self._render()
                return
            if self.service.history_command(ident, revision, command, key) and command == "action":
                self.reset()
            return
        if self.visible and self.dirty is not None:
            self._render()

    def _render(self):
        self.dirty = None
        source = self.service.model
        plan = self.status.owner.plan
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        header = Gtk.Box(spacing=6)
        unread = source.unread_count()
        header.append(_label("通知 · %d 条未读" % unread if unread else "通知", "heading"))
        read_all = Gtk.Button(label="全部已读", sensitive=bool(unread))
        read_all.connect("clicked", self._request, "read-all")
        header.append(read_all)
        content.append(header)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if source.is_dnd_active():
            rows.append(_label("勿扰已开启，普通通知仅保留在此处", "detail", 2))
        records = [item for group in source.grouped_by_app().values() for item in group]
        if not records:
            rows.append(Gtk.Label(label="暂无通知", margin_top=18, margin_bottom=18))
        last = max(0, (len(records) - 1) // PAGE)
        self.page = min(self.page, last)
        offset = self.page * PAGE
        previous = None
        for item in records[offset:offset + PAGE]:
            if previous != item.app_name:
                previous = item.app_name
                group = Gtk.Box(spacing=8, margin_top=4)
                group.append(_icon(item.app_icon))
                group.append(_label(item.app_name, "section"))
                try:
                    stamp = time.strftime("%m-%d %H:%M", time.localtime(item.updated_at))
                except (OverflowError, ValueError, OSError):
                    stamp = ""
                when = Gtk.Label(label=stamp)
                when.add_css_class("detail")
                group.append(when)
                rows.append(group)
            rows.append(self._row(item))
        if last:
            pager = Gtk.Box(spacing=4, homogeneous=True)
            for label, target in (("上一页", self.page - 1), ("下一页", self.page + 1)):
                button = Gtk.Button(label=label, sensitive=0 <= target <= last)
                button.connect("clicked", self._request, "page", target)
                pager.append(button)
            pager.insert_child_after(Gtk.Label(label=f"{self.page + 1} / {last + 1}"),
                                     pager.get_first_child())
            rows.append(pager)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(plan.center_width - 42, -1)
        scroll.set_max_content_height(max(96, plan.monitor[3] - plan.panel_bottom - 142))
        scroll.set_propagate_natural_height(True)
        scroll.set_child(rows)
        content.append(scroll)
        self.popover.set_child(content)

    def _row(self, item):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        card.add_css_class("bubble")
        line = Gtk.Box(spacing=4)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = ("● " if item.unread else "") + item.summary
        body.append(_label(title, "section" if item.unread else None, 2))
        if item.body:
            # Plain text only. No markup or live links from persisted history.
            body.append(_label(unescape(model._TAG_RE.sub("", item.body)), "detail", 4))
        live = item.actions if item.state != model.STATE_CLOSED else ()
        default = any(key == "default" for key, _ in live)
        main = Gtk.Button(hexpand=True)
        main.set_child(body)
        main.set_tooltip_text("打开通知" if default else "标为已读" if item.unread else "已读")
        main.connect("clicked", self._request, "action" if default else "read",
                     item.id, item.count, "default")
        line.append(main)
        close = Gtk.Button(icon_name="window-close-symbolic", valign=Gtk.Align.START)
        close.set_tooltip_text("移除此通知")
        close.connect("clicked", self._request, "remove", item.id, item.count)
        line.append(close)
        card.append(line)
        actions = [(key, label) for key, label in live if key != "default"]
        if actions:
            row = Gtk.Box(homogeneous=True, spacing=4)
            for key, label in actions[:2]:
                button = Gtk.Button()
                text = _label(label or key)
                text.set_xalign(.5)
                button.set_child(text)
                button.connect("clicked", self._request, "action", item.id, item.count, key)
                row.append(button)
            card.append(row)
            if len(actions) > 2:
                more = Gtk.Expander(label="更多操作")
                choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                for key, label in actions[2:]:
                    button = Gtk.Button()
                    button.set_child(_label(label or key))
                    button.connect("clicked", self._request, "action", item.id, item.count, key)
                    choices.append(button)
                more.set_child(choices)
                card.append(more)
        return card
