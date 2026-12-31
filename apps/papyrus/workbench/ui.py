"""GTK workbench: local drafts, Office export, Scallion conversation."""
import csv
from datetime import datetime
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango
from .browser import import_citation, open_source, read_citation
from .core import KINDS, Library, WorkbenchError, as_text, blank, from_text, normalize
from .theme import illustration, install, style
from .sca import (account_state, chat_payload, decide, desktop_ai_target, login_proof,
                  open_settings, request, shared_settings)

HELP = {
    "docx": "每行一个段落。行首加「# 」可标记小标题。",
    "pdf": "每行一个段落。行首加「# 」可标记小标题；保存的是可再次编辑、导出 PDF 的草稿。",
    "pptx": "每页第一行写标题，其余行写要点。页之间用独占一行的 --- 分隔。",
    "xlsx": "首行是列名。用 Tab 分隔列，也可以从现有表格复制后粘贴。导出时自动计算已设置的合计列。",
}
SAMPLES = {"docx": "会议纪要", "pptx": "项目进度汇报", "xlsx": "预算表", "pdf": "活动通知"}


NAMES = {"docx": "文字文档", "xlsx": "电子表格", "pptx": "演示文稿", "pdf": "PDF 文档"}
TEMPLATES = {
    "docx": "# 会议主题\n时间与地点：\n参会人员：\n# 讨论要点\n\n# 决议与分工\n负责人：\n完成时间：",
    "pptx": "项目概况\n目标与范围\n---\n本周进展\n已完成事项\n---\n下一步计划\n负责人和时间节点",
    "xlsx": "项目\t金额（元）\t备注\n场地\t0\t\n物料\t0\t\n交通\t0\t",
    "pdf": "# 活动安排\n活动时间：\n活动地点：\n# 参与方式\n报名截止时间：\n联系方式：",
}


def label(text, wrap=False):
    node = Gtk.Label(label=text, xalign=0)
    node.set_line_wrap(wrap)
    node.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
    return node


def compact_button(box, title, callback, suggested=False):
    btn = Gtk.Button.new_with_label(title)
    if suggested:
        btn.get_style_context().add_class("suggested-action")
    btn.connect("clicked", callback)
    box.pack_start(btn, False, False, 0)
    return btn


def run_async(call, callback):
    def worker():
        try:
            result = call()
        except (WorkbenchError, OSError) as error:
            GLib.idle_add(callback, None, str(error))
        except Exception:
            GLib.idle_add(callback, None, "操作没有完成。未覆盖原文件，请重试。")
        else:
            GLib.idle_add(callback, result, "")
    threading.Thread(target=worker, daemon=True).start()


def get_text(view, limit=None):
    b = view.get_buffer()
    end = b.get_end_iter() if limit is None else b.get_iter_at_offset(min(limit, b.get_char_count()))
    return b.get_text(b.get_start_iter(), end, False)


def popup(parent, title, detail, question=False):
    dialog = Gtk.MessageDialog(transient_for=parent, modal=True,
                               message_type=Gtk.MessageType.QUESTION if question else Gtk.MessageType.INFO,
                               buttons=Gtk.ButtonsType.YES_NO if question else Gtk.ButtonsType.CLOSE, text=title)
    dialog.format_secondary_text(detail)
    try:
        return dialog.run() == Gtk.ResponseType.YES
    finally:
        dialog.destroy()


class Workbench(Gtk.ApplicationWindow):
    def __init__(self, app, library):
        super().__init__(application=app, title="Papyrus · 文档工作台")
        self.set_icon_name("papyrus-workbench")
        display = self.get_display()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        self.set_default_size(min(1120, area.width - 48), min(710, area.height - 80))
        self.motion = install(self)
        self.library = library
        self.record = None
        self.history = []
        self.shared_cloud = desktop_ai_target() == "Scallion"
        self.account_revision = None
        self.account_ready = False
        self.checking_account = False
        self.waiting = False
        self.office_waiting = False
        self.closed = False
        self.desk = None
        self.connect("destroy", self.on_close)
        self.connect("delete-event", lambda *_: not self.may_leave())

        self.content = Gtk.Stack()
        self.content.set_transition_type(Gtk.StackTransitionType.CROSSFADE if self.motion else Gtk.StackTransitionType.NONE)
        self.content.set_transition_duration(150)
        self.add(self.content)
        self.kind_filter = None
        self._history_generation = 0
        self._history_source = None
        self._history_next = None
        self._history_busy = False
        self._history_enter = None
        self._history_shown = []
        self._history_filter = None
        self.build_library()
        self.build_assistant()
        self.content.show_all()
        self.reload_history()
        self.enter_page("home")
        if self.shared_cloud:
            self.check_account()
            self.connect("notify::is-active", lambda *_: self.check_account() if self.is_active() else None)
            GLib.timeout_add_seconds(5, self.check_account)
        keys = Gtk.AccelGroup()
        self.add_accel_group(keys)
        key, mods = Gtk.accelerator_parse("<Control>o")
        keys.connect(key, mods, Gtk.AccelFlags.VISIBLE, lambda *_: self.file_desk(prompt=True))
        for chord, action in (("<Control>k", self.focus_search), ("<Control>f", self.focus_search),
                              ("<Control>s", self.save), ("<Control>e", self.export)):
            key, mods = Gtk.accelerator_parse(chord)
            keys.connect(key, mods, Gtk.AccelFlags.VISIBLE, lambda *_, act=action: self.shortcut(act))

    def shortcut(self, action):
        if (self.content.get_visible_child_name() == "home") != (action == self.focus_search):
            return False
        action()
        return True

    def focus_search(self):
        self.query.grab_focus()
        self.query.select_region(0, -1)

    def build_library(self):
        home = Gtk.Box()
        self.content.add_named(home, "home")
        rail = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=182), "pap-rail")
        home.pack_start(rail, False, False, 0)
        nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=12, spacing=4)
        rail.pack_start(nav, True, True, 0)
        brand = Gtk.Box(spacing=10, margin_start=10, margin_top=10, margin_bottom=20)
        brand.pack_start(illustration("papyrus", 36), False, False, 0)
        brand.pack_start(style(label("Papyrus"), "pap-brand"), False, False, 0)
        nav.pack_start(brand, False, False, 0)

        def item(name, icon, callback):
            button = style(Gtk.Button(), "pap-nav")
            button.get_accessible().set_name(name)
            row = Gtk.Box(spacing=11)
            row.pack_start(icon, False, False, 0)
            row.pack_start(label(name), True, True, 0)
            button.add(row)
            button.connect("clicked", callback)
            nav.pack_start(button, False, False, 0)
            return button

        def symbol(name):
            return Gtk.Image.new_from_icon_name(name + "-symbolic", Gtk.IconSize.MENU)

        self.filters = {None: item("全部草稿", symbol("folder"), lambda _: self.filter_by(None))}
        for kind in NAMES:
            self.filters[kind] = item(NAMES[kind], illustration(kind, 19), lambda _, k=kind: self.filter_by(k))
        tools = style(label("工具"), "pap-small")
        tools.set_margin_start(12)
        tools.set_margin_top(22)
        tools.set_margin_bottom(6)
        nav.pack_start(tools, False, False, 0)
        item("创作工作台", symbol("applications-graphics"), self.open_studio)
        self.files_btn = item("本地办公文件", symbol("document-open"), self.file_desk)
        self.files_btn.set_tooltip_text("原格式编辑、最近副本、恢复、PDF 工具和选区助手    Ctrl + O")
        self.import_btn = item("提取文字草稿", symbol("document-new"), self.import_document)
        item("导入网页摘录", symbol("insert-link"), self.preview_web_citation)
        if shutil.which("okular") and Path("/usr/lib/python3/dist-packages/PyQt5").is_dir():
            item("旧版 PDF 助手", symbol("document-edit"), self.legacy)
        nav.pack_start(Gtk.Box(), True, True, 0)
        self.account_button = item("Ming 账户", symbol("avatar-default"), self.settings)
        if self.shared_cloud:
            self.account_label = style(label("正在检查…"), "pap-small")
            self.account_label.set_ellipsize(Pango.EllipsizeMode.END)
            self.account_label.set_max_width_chars(14)
            self.account_label.set_margin_start(12)
            nav.pack_start(self.account_label, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin=22, spacing=16)
        home.pack_start(body, True, True, 0)
        header = Gtk.Box(spacing=8)
        header.pack_start(style(label("文档工作台"), "pap-heading"), True, True, 0)
        self.query = style(Gtk.SearchEntry(placeholder_text="搜索草稿标题       Ctrl + K"), "pap-input")
        self.query.set_max_length(120)
        self.query.set_width_chars(28)
        self.query.get_accessible().set_name("搜索草稿标题")
        self.query.connect("changed", self._cancel_history_enter)
        self.query.connect("search-changed", self._search_history)
        self.query.connect("activate", self.open_first)
        header.pack_start(self.query, False, False, 0)
        refresh = style(Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.MENU), "pap-quiet")
        refresh.set_tooltip_text("刷新草稿列表")
        refresh.connect("clicked", lambda *_: self.reload_history())
        header.pack_start(refresh, False, False, 0)
        body.pack_start(header, False, False, 0)

        hero = style(Gtk.Box(spacing=8), "pap-hero")
        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin_start=24, valign=Gtk.Align.CENTER)
        intro.pack_start(style(label("新建文档"), "pap-hero-title"), False, False, 0)
        intro.pack_start(style(label("选择格式开始写作，草稿保存在这台电脑上。"), "pap-hero-copy"), False, False, 0)
        hero.pack_start(intro, True, True, 0)
        hero.pack_end(illustration("desk", 112), False, False, 16)
        open_button = compact_button(hero, "打开文件…", lambda _: self.file_desk(prompt=True))
        style(open_button, "pap-primary").set_valign(Gtk.Align.CENTER)
        body.pack_start(hero, False, False, 0)

        self.new_buttons = {}
        cards = Gtk.Box(homogeneous=True, spacing=12)
        for kind, title in NAMES.items():
            btn = style(Gtk.Button(), "pap-card")
            btn.get_accessible().set_name("新建" + title)
            btn.set_tooltip_text("新建" + title + "草稿")
            face = Gtk.Box(spacing=11)
            face.pack_start(illustration(kind, 39), False, False, 0)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            words.pack_start(style(label(title), "pap-card-name"), False, False, 0)
            words.pack_start(style(label(kind.upper()), "pap-small"), False, False, 0)
            face.pack_start(words, True, True, 0)
            btn.add(face)
            btn.connect("clicked", lambda _, k=kind: self.new_document(k))
            self.new_buttons[kind] = btn
            cards.pack_start(btn, True, True, 0)
        body.pack_start(cards, False, False, 0)

        row = Gtk.Box(spacing=8)
        self.history_heading = style(label("最近编辑"), "pap-section")
        row.pack_start(self.history_heading, False, False, 0)
        self.history_count = style(label(""), "pap-badge")
        row.pack_start(self.history_count, False, False, 0)
        row.pack_end(style(label("按修改时间排序"), "pap-small"), False, False, 0)
        body.pack_start(row, False, False, 0)
        self.documents = style(Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE), "pap-list")
        self.documents.connect("row-activated", lambda _, row: self.open(row.doc_id))
        self.library_views = Gtk.Stack()
        scroll = Gtk.ScrolledWindow(min_content_height=108)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.documents)
        self.library_views.add_named(scroll, "list")
        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, valign=Gtk.Align.CENTER,
                        halign=Gtk.Align.CENTER)
        empty.pack_start(illustration("empty", 38), False, False, 0)
        self.empty_title = style(label(""), "pap-card-name")
        self.empty_note = style(label(""), "pap-small")
        for node in (self.empty_title, self.empty_note):
            node.set_halign(Gtk.Align.CENTER)
            empty.pack_start(node, False, False, 0)
        self.library_views.add_named(empty, "empty")
        body.pack_start(self.library_views, True, True, 0)
        self.home_chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.pack_end(self.home_chat, False, False, 0)

    def filter_by(self, kind):
        self.kind_filter = kind
        self.reload_history()

    def _cancel_history_enter(self, *_):
        self._history_enter = None

    def _search_history(self, *_):
        # SearchEntry can debounce this signal until after Return.
        if self._history_enter is None and self.content.get_visible_child_name() == "home":
            self.reload_history()

    def open_first(self, *_):
        # Never activate a row left over from a previous query.
        self.reload_history(open_first=True)

    def build_editor(self):
        page = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, margin=18), "pap-paper")
        self.content.add_named(page, "edit")
        bar = Gtk.Box(spacing=10)
        style(compact_button(bar, "首页", self.show_home), "pap-secondary")
        self.kind_label = style(label(""), "pap-badge")
        bar.pack_start(self.kind_label, False, False, 0)
        self.revision_label = style(label(""), "pap-small")
        bar.pack_start(self.revision_label, True, True, 0)
        style(compact_button(bar, "保存草稿", self.save), "pap-secondary").set_tooltip_text("保存草稿  Ctrl + S")
        style(compact_button(bar, "导出文件…", self.export), "pap-primary").set_tooltip_text("导出文件  Ctrl + E")
        page.pack_start(bar, False, False, 0)
        page.pack_start(style(Gtk.Separator(), "pap-divider"), False, False, 0)
        workspace = Gtk.Box(spacing=18)
        page.pack_start(workspace, True, True, 0)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        workspace.pack_start(left, True, True, 0)
        self.editor_title = style(Gtk.Entry(max_length=100, width_chars=12, placeholder_text="文档标题"),
                                  "pap-input", "pap-work-title")
        self.editor_title.get_accessible().set_name("文档标题")
        self.editor_title.connect("activate", self.focus_body)
        left.pack_start(self.editor_title, False, False, 0)
        actions = Gtk.Box(spacing=6)
        switcher = style(Gtk.StackSwitcher(), "pap-view-switch")
        self.draft_views = Gtk.Stack()
        switcher.set_stack(self.draft_views)
        actions.pack_start(switcher, True, True, 0)
        self.template_button = style(compact_button(actions, "套用模板", self.apply_template), "pap-secondary")
        style(compact_button(actions, "审阅修改建议…", self.review), "pap-secondary")
        left.pack_start(actions, False, False, 0)
        self.hint = style(label("", wrap=True), "pap-inline")
        self.hint.set_no_show_all(True)
        left.pack_start(self.hint, False, False, 0)
        self.editor = style(Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=12, right_margin=14,
                                         top_margin=12, pixels_below_lines=6), "pap-editor")
        self.editor.get_accessible().set_name("草稿内容")
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.editor)
        self.draft_views.add_titled(scroll, "draft", "编辑草稿")
        self.preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.draft_views.add_titled(self.preview, "preview", "文档预览")
        left.pack_start(self.draft_views, True, True, 0)
        self.draft_views.connect("notify::visible-child-name", self.view_changed)
        self.editor.get_buffer().connect("changed", self.mark_changed)
        self.editor_title.connect("changed", self.mark_changed)
        left.pack_start(style(Gtk.Separator(), "pap-divider"), False, False, 0)
        copies = Gtk.Box(spacing=6)
        self.manual_btn = style(compact_button(copies, "手动排版", self.manual_edit), "pap-secondary")
        self.new_copy_btn = style(compact_button(copies, "另建编辑副本", self.manual_edit_new), "pap-quiet")
        self.export_copy_btn = style(compact_button(copies, "另存编辑副本…", self.export_copy), "pap-quiet")
        left.pack_start(copies, False, False, 0)
        self.open_copy_note = style(label("", wrap=True), "pap-small")
        left.pack_start(self.open_copy_note, False, False, 0)
        self.right_chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=312)
        workspace.pack_end(self.right_chat, False, False, 0)

    def build_assistant(self):
        self.chat_panel = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7), "pap-surface")
        self.chat_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, margin=10)
        self.chat_panel.pack_start(self.chat_body, True, True, 0)
        panel_head = Gtk.Box(spacing=8)
        panel_head.pack_start(style(label("AI 文档助手"), "pap-chat-head"), True, True, 0)
        panel_head.pack_end(style(label(desktop_ai_target()), "pap-badge"), False, False, 0)
        self.chat_body.pack_start(panel_head, False, False, 0)
        self.chat_context = style(label("", wrap=True), "pap-small")
        self.chat_context.set_max_width_chars(26)
        self.chat_body.pack_start(self.chat_context, False, False, 0)
        self.action_reveal = Gtk.Revealer()
        self.action_reveal.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN if self.motion else Gtk.RevealerTransitionType.NONE)
        self.action_reveal.set_transition_duration(145)
        self.action_box = Gtk.Box(spacing=5)
        self.action_reveal.add(self.action_box)
        self.chat_body.pack_start(self.action_reveal, False, False, 0)
        self.transcript = style(Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                              left_margin=9, right_margin=9, top_margin=5), "pap-chat")
        self.transcript.get_accessible().set_name("对话记录")
        self.transcript_scroll = Gtk.ScrolledWindow(min_content_height=78)
        self.transcript_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.transcript_scroll.add(self.transcript)
        self.welcome = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER,
                               halign=Gtk.Align.CENTER)
        self.welcome.pack_start(illustration("papyrus", 38), False, False, 0)
        for text, css in (("一起完善这份草稿", "pap-card-name"), ("选择上方提示，或在下方输入问题", "pap-small")):
            line = style(label(text), css)
            line.set_halign(Gtk.Align.CENTER)
            self.welcome.pack_start(line, False, False, 0)
        self.welcome.show_all()
        self.welcome.set_no_show_all(True)
        self.chat_body.pack_start(self.welcome, True, True, 0)
        self.transcript_scroll.set_no_show_all(True)
        self.transcript.show()
        self.chat_body.pack_start(self.transcript_scroll, True, True, 0)
        self.attach = Gtk.CheckButton.new_with_label("附上已保存草稿（仅本次）")
        self.attach.set_no_show_all(True)
        self.chat_body.pack_start(self.attach, False, False, 0)
        chat = Gtk.Box(spacing=7)
        self.chat = style(Gtk.Entry(max_length=6000, width_chars=9, max_width_chars=20, placeholder_text="说说你想做的文档…"), "pap-input")
        self.chat.get_accessible().set_name(f"给 {desktop_ai_target()} 发送消息")
        self.chat.connect("activate", self.send)
        chat.pack_start(self.chat, True, True, 0)
        self.send_button = style(compact_button(chat, "发送", self.send), "pap-primary")
        self.chat_body.pack_start(chat, False, False, 0)

    def enter_page(self, target):
        if target != "home":
            self._cancel_history()
        parent = self.chat_panel.get_parent()
        container = self.home_chat if target == "home" else self.right_chat
        if parent != container:
            if parent is not None:
                parent.remove(self.chat_panel)
            container.pack_start(self.chat_panel, True, True, 0)
        self.content.set_visible_child_name(target)
        editing = target == "edit"
        self.attach.set_visible(editing)
        self.transcript_scroll.set_min_content_height(120 if editing else 64)
        self.transcript_scroll.set_visible(bool(self.history))
        self.welcome.set_visible(editing and not self.history)
        self.chat_context.set_text("仅在勾选后随本次消息发送草稿。" if editing else
                                   "明确要求生成文档时才会新建草稿。")
        self.chat.set_placeholder_text("例如：把开场页改短…" if editing else "例如：生成一份带合计的活动预算表")
        for child in self.action_box.get_children():
            self.action_box.remove(child)
        if editing and self.record:
            suggestions = {
                "docx": [("提纲","帮我梳理当前文档提纲"),("润色","帮我润色当前文档")],
                "pptx": [("精简要点","帮我精简这份演示的要点"),("修改一页","帮我修改第 3 页，")],
                "xlsx": [("检查表格","帮我检查字段和合计"),("调整列","帮我调整表格列，")],
                "pdf": [("摘要","请总结这份草稿"),("改写","帮我改写开头，")],
            }
            for caption, prompt in suggestions[self.record["kind"]]:
                style(compact_button(self.action_box, caption,
                                     lambda _, v=prompt: (self.chat.set_text(v), self.chat.grab_focus())),
                      "pap-secondary")
        self.chat_panel.show_all()
        self.action_reveal.set_reveal_child(editing)
        self.attach.set_visible(editing)

    def on_close(self, *_):
        self.closed = True
        self._cancel_history()

    def tell(self, role, reply):
        self.welcome.hide()
        self.transcript_scroll.show()
        self.history.append((role, reply))
        self.history = self.history[-12:]
        text = "\n\n".join(("你：" if who == "user" else "Papyrus：") + value for who, value in self.history)
        buffer = self.transcript.get_buffer()
        buffer.set_text(text)
        mark = buffer.get_mark("latest-message")
        if mark is None:
            mark = buffer.create_mark("latest-message", buffer.get_end_iter(), False)
        else:
            buffer.move_mark(mark, buffer.get_end_iter())
        self.transcript.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
        def scroll_after_layout():
            if not self.closed:
                self.transcript.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)
                adjustment = self.transcript_scroll.get_vadjustment()
                adjustment.set_value(max(adjustment.get_lower(),
                                         adjustment.get_upper() - adjustment.get_page_size()))
            return GLib.SOURCE_REMOVE
        GLib.idle_add(scroll_after_layout, priority=GLib.PRIORITY_LOW)

    def show_home(self, *_):
        if not self.may_leave():
            return
        self.attach.set_active(False)
        self.enter_page("home")
        self.reload_history()

    def _cancel_history(self):
        self._history_generation += 1
        self._history_enter = None
        self._history_next = None
        if self._history_source is not None:
            GLib.source_remove(self._history_source)
            self._history_source = None

    def reload_history(self, *, open_first=False):
        if self.closed:
            return
        self._cancel_history()
        for kind, item in self.filters.items():
            context = item.get_style_context()
            if kind == self.kind_filter:
                context.add_class("pap-current")
            else:
                context.remove_class("pap-current")
        query = self.query.get_text()
        heading = NAMES.get(self.kind_filter, "最近编辑")
        self.history_heading.set_text("搜索结果" if query else heading)
        if open_first:
            self._history_enter = self._history_generation
        if self._history_filter != (query, self.kind_filter):
            # Retire old results before allowing a click on a new search.
            self._clear_history()
            self.history_count.set_text("")
            self.library_views.set_visible_child_name("list")
        self._history_next = (self._history_generation, query, self.kind_filter)
        if not self._history_busy:
            self._read_history()

    def _clear_history(self):
        for old in self.documents.get_children():
            self.documents.remove(old)
        self._history_shown.clear()

    def _read_history(self):
        # Library.list creates and closes its own SQLite connection. Only one
        # worker can be blocked on a writer; retain just the latest request.
        generation, query, kind = self._history_next
        self._history_next = None
        self._history_busy = True

        def loaded(docs, error):
            self._history_busy = False
            if self.closed:
                return
            if self._history_next is not None:
                self._read_history()
                return
            if (generation != self._history_generation or query != self.query.get_text()
                    or kind != self.kind_filter):
                return
            activate = self._history_enter == generation
            self._history_enter = None
            if activate and docs and self.content.get_visible_child_name() == "home":
                self.open(docs[0]["id"])
                return
            self._display_history(docs or [], error, query, kind, generation)

        run_async(lambda: self.library.list(query, kind=kind), loaded)

    def _display_history(self, docs, error, query, kind, generation):
        self._history_filter = (query, kind)
        if error:
            self.empty_title.set_text("暂时无法读取草稿")
            self.empty_note.set_text(error)
        elif query:
            self.empty_title.set_text("未找到匹配的草稿")
            self.empty_note.set_text("换个标题关键词，或清空搜索后查看全部。")
        else:
            self.empty_title.set_text("还没有" + NAMES.get(kind, "") + "草稿")
            self.empty_note.set_text("在上方选择格式，新建后就能在这里继续编辑。")
        self.history_count.set_text(str(len(docs)) + ("+" if len(docs) == 250 else ""))
        self.library_views.set_visible_child_name("list" if docs else "empty")
        # Reuse already displayed rows when refreshing the very same list.
        # This also preserves focus, scroll position and accessible objects.
        restore = None
        if self._history_shown != docs[:len(self._history_shown)]:
            focus = self.get_focus()
            if focus and focus.is_ancestor(self.documents):
                row = focus if isinstance(focus, Gtk.ListBoxRow) else focus.get_ancestor(Gtk.ListBoxRow)
                if row:
                    restore = (row.doc_id, isinstance(focus, Gtk.Button))
                    self.query.grab_focus()
            self._clear_history()
        if len(self._history_shown) == len(docs):
            return

        def append_batch():
            if self.closed or generation != self._history_generation:
                return False
            deadline = time.monotonic() + .004
            for doc in docs[len(self._history_shown):len(self._history_shown)+12]:
                item, button = self._history_row(doc)
                self._history_shown.append(doc)
                if restore and doc["id"] == restore[0] and self.query.is_focus():
                    (button if restore[1] else item).grab_focus()
                if time.monotonic() >= deadline:
                    break
            if len(self._history_shown) < len(docs):
                return True
            self._history_source = None
            return False

        # Paint the first visible rows immediately; yield between further
        # batches so keypresses, drawing and cancellation stay responsive.
        if append_batch():
            self._history_source = GLib.idle_add(append_batch)

    def _history_row(self, doc):
        row = Gtk.Box(spacing=13, margin_top=5, margin_bottom=5)
        row.pack_start(illustration(doc["kind"], 29), False, False, 0)
        title = style(label(doc["title"]), "pap-list-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_tooltip_text(doc["title"])
        row.pack_start(title, True, True, 0)
        changed = datetime.fromisoformat(doc["updated"]).astimezone()
        stamp = changed.strftime("今天 %H:%M" if changed.date() == datetime.now().date() else "%Y-%m-%d %H:%M")
        row.pack_start(style(label(f"版本 {doc['revision']}"), "pap-small"), False, False, 0)
        row.pack_start(style(label(stamp), "pap-small"), False, False, 0)
        button = style(compact_button(row, "打开", lambda _, key=doc["id"]: self.open(key)), "pap-secondary")
        item = Gtk.ListBoxRow()
        item.doc_id = doc["id"]
        item.add(row)
        self.documents.insert(item, -1)
        item.show_all()
        return item, button

    def dirty(self):
        return (self.content.get_visible_child_name() == "edit" and self.record is not None
                and (self.editor_title.get_text() != self.record["title"]
                     or get_text(self.editor) != as_text(self.record["kind"], self.record["data"])))

    def may_leave(self):
        return not self.dirty() or popup(self, "保留当前修改？",
                                         "点「是」先保存并继续，点「否」返回编辑。", True) and self.save()

    def new_document(self, kind):
        if self.may_leave():
            try:
                self.show_record(self.library.create(kind, "未命名" + KINDS[kind], blank(kind)), editing=True)
                self.editor_title.grab_focus()
                self.editor_title.select_region(0, -1)
            except (OSError, WorkbenchError, sqlite3.Error) as error:
                popup(self, "新建失败", str(error))

    def open(self, key):
        if self.may_leave():
            try:
                self.show_record(self.library.get(key))
            except (OSError, WorkbenchError, sqlite3.Error) as error:
                popup(self, "无法打开草稿", str(error))
                self.reload_history()

    def show_record(self, record, editing=False):
        # Home has its own complete assistant and navigation. Build the editor
        # only when a local or generated draft is first opened, then retain its
        # objects across home/edit navigation as before.
        if self.content.get_child_by_name("edit") is None:
            self.build_editor()
            self.content.get_child_by_name("edit").show_all()
        self.record = record
        self.template_button.set_tooltip_text("在空白草稿中填入" + SAMPLES[record["kind"]] + "模板")
        self.editor_title.set_text(record["title"])
        self.editor.get_buffer().set_text(as_text(record["kind"], record["data"]))
        self.hint.set_text(HELP[record["kind"]])
        self.attach.set_active(False)
        self.kind_label.set_text(NAMES[record["kind"]] + "  ·  " + record["kind"].upper())
        self.enter_page("edit")
        target = "draft" if editing else "preview"
        if self.draft_views.get_visible_child_name() == target:
            self.view_changed()
        else:
            self.draft_views.set_visible_child_name(target)
        self.mark_changed()
        self.update_office()

    def focus_body(self, *_):
        self.draft_views.set_visible_child_name("draft")
        self.editor.grab_focus()

    def apply_template(self, *_):
        kind = self.record["kind"]
        if get_text(self.editor) != as_text(kind, blank(kind)):
            return
        if self.editor_title.get_text() == "未命名" + KINDS[kind]:
            self.editor_title.set_text(SAMPLES[kind])
        self.editor.get_buffer().set_text(TEMPLATES[kind])
        self.focus_body()

    def mark_changed(self, *_):
        if self.record is None:
            return
        kind = self.record["kind"]
        state = "尚未保存" if self.dirty() else "已保存到本机"
        self.revision_label.set_text(f"{state}   ·   版本 {self.record['revision']}")
        initial = as_text(kind, blank(kind))
        self.template_button.set_sensitive(get_text(self.editor, len(initial) + 1) == initial)
        if self.editor_title.has_focus() and self.draft_views.get_visible_child_name() == "preview":
            self.draft_views.set_visible_child_name("draft")

    def current_draft(self):
        kind = self.record["kind"]
        previous = self.record["data"]
        value = get_text(self.editor)
        data = previous if value == as_text(kind, previous) else from_text(
            kind, value, previous.get("totals", []), previous=previous)
        return normalize(kind, self.editor_title.get_text(), data)

    def view_changed(self, *_):
        if self.record is None:
            return
        preview = self.draft_views.get_visible_child_name() == "preview"
        self.hint.set_visible(not preview)
        if preview:
            try:
                title, data = self.current_draft()
                self.refresh_format_preview(dict(self.record, title=title, data=data))
            except (ValueError, csv.Error) as error:
                for child in self.preview.get_children():
                    self.preview.remove(child)
                self.preview.pack_start(style(label("暂时无法预览，请检查草稿。\n" + str(error), True),
                                              "pap-inline"), False, False, 0)
                self.preview.show_all()

    def refresh_format_preview(self, record):
        for child in self.preview.get_children():
            self.preview.remove(child)
        kind, raw = record["kind"], record["data"]
        if kind == "pptx":
            pages = raw["slides"] or [{"title": record["title"], "bullets": []}]
            split = Gtk.Box(spacing=10)
            rail = style(Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE), "pap-list")
            rail_scroll = Gtk.ScrolledWindow(min_content_width=106, max_content_width=132, width_request=106)
            rail_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            rail_scroll.add(rail)
            for i, page in enumerate(pages, 1):
                row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, margin=7)
                row.pack_start(style(label(f"第 {i:02d} 页"), "pap-small"), False, False, 0)
                heading = style(label(page["title"] or "空白页"), "pap-list-title")
                heading.set_ellipsize(Pango.EllipsizeMode.END)
                heading.set_max_width_chars(11)
                row.pack_start(heading, False, False, 0)
                rail.insert(row, -1)
            stage = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=11, vexpand=True), "pap-slide")
            slide = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=11, margin=18)
            stage.pack_start(slide, True, True, 0)
            tag = style(label(""), "pap-hero-kicker")
            heading = style(label("", wrap=True), "pap-hero-title")
            body = style(label("", wrap=True), "pap-hero-copy")
            body.set_yalign(0)
            slide.pack_start(tag, False, False, 0)
            slide.pack_start(heading, False, False, 0)
            slide.pack_start(body, True, True, 0)
            def selected(_, row):
                if row is not None:
                    i = row.get_index()
                    p = pages[i]
                    tag.set_text(f"演示预览  /  {i+1:02d} / {len(pages):02d}")
                    heading.set_text(p["title"] or record["title"])
                    body.set_text("\n\n".join("•  " + item for item in p["bullets"]) or "这一页还没有要点。")
            rail.connect("row-selected", selected)
            split.pack_start(rail_scroll, False, False, 0)
            canvas = Gtk.ScrolledWindow()
            canvas.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            canvas.add(stage)
            split.pack_start(canvas, True, True, 0)
            self.preview.pack_start(split, True, True, 0)
            rail.select_row(rail.get_row_at_index(0))
        elif kind == "xlsx":
            heading = raw["columns"] or ["列 A"]
            dataset = Gtk.ListStore(*[str] * len(heading))
            for row in raw["rows"]:
                values = ["" if cell is None else str(cell) for cell in row]
                dataset.append(values + [""] * (len(heading) - len(values)))
            grid = Gtk.TreeView(model=dataset, headers_visible=True)
            grid.set_grid_lines(Gtk.TreeViewGridLines.BOTH)
            grid.set_enable_search(False)
            grid.get_accessible().set_name("表格预览")
            for index, title in enumerate(heading):
                c = Gtk.TreeViewColumn(title or f"列 {index+1}", Gtk.CellRendererText(), text=index)
                c.set_min_width(90)
                c.set_resizable(True)
                grid.append_column(c)
            table = Gtk.ScrolledWindow()
            table.add(grid)
            self.preview.pack_start(table, True, True, 0)
            totals = [heading[i] for i in raw["totals"] if i < len(heading)]
            footer = style(label(f"{len(raw['rows'])} 行 · {len(heading)} 列" +
                                 (" · 合计：" + "、".join(totals) if totals else "")), "pap-small")
            footer.set_ellipsize(Pango.EllipsizeMode.END)
            self.preview.pack_end(footer, False, False, 0)
        else:
            scroll = Gtk.ScrolledWindow()
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=11, margin=17)
            title = style(label(record["title"], wrap=True), "pap-heading")
            page.pack_start(title, False, False, 0)
            for block in raw["blocks"][:160]:
                row = label(block["text"], wrap=True)
                row.set_selectable(True)
                if block["style"] == "heading":
                    style(row, "pap-card-name")
                page.pack_start(row, False, False, 0)
            if not raw["blocks"]:
                page.pack_start(style(label("这是空白草稿，可以先写正文，或在 AI 栏说明需求。", wrap=True),
                                       "pap-small"), False, False, 0)
            if len(raw["blocks"]) > 160:
                page.pack_start(style(label("预览显示前 160 段；其余可在草稿和导出文件中查看。"), "pap-small"),
                                False, False, 0)
            scroll.add(page)
            self.preview.pack_start(scroll, True, True, 0)
        self.preview.show_all()

    def save(self, *_):
        if not self.record:
            return False
        try:
            title, data = self.current_draft()
            if title != self.record["title"] or data != self.record["data"]:
                self.record = self.library.revise(self.record["id"], self.record["revision"], title, data)
            self.editor_title.set_text(title)
            canonical = as_text(self.record["kind"], data)
            if canonical != get_text(self.editor):
                self.editor.get_buffer().set_text(canonical)
            self.mark_changed()
            self.view_changed()
            return True
        except (OSError, ValueError, csv.Error, sqlite3.Error) as error:
            popup(self, "未保存草稿", str(error))
            return False

    def export(self, *_):
        if not self.save():
            return
        doc = self.record
        chooser = Gtk.FileChooserNative.new("导出草稿", self, Gtk.FileChooserAction.SAVE, "导出", "取消")
        chooser.set_current_name(doc["title"].replace("/", "／") + "." + doc["kind"])
        try:
            path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
        if path:
            if not Path(path).suffix:
                path += "." + doc["kind"]
            def write_draft():
                from .export import save_new

                return save_new(doc, path)

            def done(new_path, error):
                if not self.closed:
                    popup(self, "导出失败" if error else "导出完成", error or str(new_path))
            run_async(write_draft, done)

    def file_desk(self, *_, source=None, prompt=False):
        from .documents_ui import FileDesk
        if self.desk is None or self.desk.closed:
            self.desk = FileDesk(self)
        self.desk.present()
        if source is not None or prompt:
            self.desk.open_file(source=source)
        return True

    def import_document(self, *_):
        chooser = Gtk.FileChooserNative.new(
            "导入本地文档", self, Gtk.FileChooserAction.OPEN, "预览", "取消")
        supported = Gtk.FileFilter()
        supported.set_name("DOCX、XLSX、PPTX、PDF")
        for kind in KINDS:
            supported.add_pattern("*." + kind)
            supported.add_pattern("*." + kind.upper())
        chooser.add_filter(supported)
        chooser.set_local_only(True)
        try:
            path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
        if not path:
            return
        self.import_btn.set_sensitive(False)

        def ready(record, error):
            if self.closed:
                return
            self.import_btn.set_sensitive(True)
            if error:
                popup(self, "无法导入文档", error)
                return
            self.review_document(record)
        def read_preview():
            from .readback import read_document

            return read_document(path)

        run_async(read_preview, ready)

    def review_document(self, record):
        kind, data = record["kind"], record["data"]
        notes = {
            "docx": "提取正文和标题，表格按行转为文字。",
            "xlsx": "首行作为列名。仅识别末行标准 SUM 合计，其他公式转为文本，日期按文本保留。",
            "pptx": "提取每页标题和文本框中的要点，不含分组对象和备注。",
            "pdf": "按阅读顺序提取文字，换行和分页可能变化。不识别扫描图片。",
        }
        dialog = Gtk.Dialog(title="预览导入内容", transient_for=self, modal=True)
        dialog.set_default_size(620, 440)
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        dialog.add_button("新建本地草稿", Gtk.ResponseType.ACCEPT)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        body = dialog.get_content_area()
        body.set_spacing(10)
        body.set_border_width(14)
        body.pack_start(label(record["title"], wrap=True), False, False, 0)
        scroll = Gtk.ScrolledWindow()
        view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(as_text(kind, data))
        scroll.add(view)
        body.pack_start(scroll, True, True, 0)
        body.pack_start(label(notes[kind] + "不保留图片和原排版。仅在本机新建草稿，原文件保持不变。",
                              wrap=True), False, False, 0)
        dialog.show_all()
        try:
            answer = dialog.run()
        finally:
            dialog.destroy()
        if answer == Gtk.ResponseType.ACCEPT and self.may_leave():
            try:
                self.show_record(self.library.create(kind, record["title"], data))
            except (OSError, ValueError, sqlite3.Error) as exc:
                popup(self, "未创建草稿", str(exc))

    def preview_web_citation(self, *_):
        chooser = Gtk.FileChooserNative.new(
            "选择 Ming 浏览器导出的网页摘录", self, Gtk.FileChooserAction.OPEN, "预览", "取消")
        only_json = Gtk.FileFilter()
        only_json.set_name("网页摘录 JSON")
        only_json.add_pattern("*.json")
        chooser.add_filter(only_json)
        chooser.set_local_only(True)
        try:
            path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
        if not path:
            return
        def ready(record, error):
            if self.closed:
                return
            if error:
                popup(self, "无法预览网页摘录", error)
                return
            self.review_web_citation(record)
        run_async(lambda: read_citation(path), ready)

    def review_web_citation(self, record):
        source, quote = record["source"], record["quote"]
        dialog = Gtk.Dialog(title="预览网页摘录", transient_for=self, modal=True)
        dialog.set_default_size(590, 365)
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        dialog.add_button("在 Ming 浏览器打开来源…", Gtk.ResponseType.HELP)
        dialog.add_button("新建文字草稿", Gtk.ResponseType.ACCEPT)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        body = dialog.get_content_area()
        body.set_spacing(10)
        body.set_border_width(14)
        body.pack_start(label(source["title"], wrap=True), False, False, 0)
        body.pack_start(Gtk.Label(label=source["url"], wrap=True, selectable=True, xalign=0), False, False, 0)
        box = Gtk.ScrolledWindow()
        view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(quote["text"])
        box.add(view)
        body.pack_start(box, True, True, 0)
        warning = "摘录已截断。" if quote["truncated"] else ""
        body.pack_start(label(warning + "只在本机预览，不发送给 AI，不修改已有文档。", wrap=True), False, False, 0)
        dialog.show_all()
        try:
            answer = dialog.run()
        finally:
            dialog.destroy()
        if answer == Gtk.ResponseType.ACCEPT and self.may_leave():
            try:
                self.show_record(import_citation(self.library, record))
            except (WorkbenchError, OSError) as exc:
                popup(self, "摘录没有导入", str(exc))
        elif answer == Gtk.ResponseType.HELP:
            def finished(_, error):
                if not self.closed and error:
                    popup(self, "未打开来源", error)
            run_async(lambda: open_source(record), finished)

    def open_studio(self, *_):
        launcher = Path(__file__).resolve().parents[1] / "design-studio" / "serve.py"
        try:
            if not launcher.is_file():
                raise OSError
            process = getattr(self, "_studio_process", None)
            if process is not None and process.poll() is None:
                popup(self, "创作工作台已打开", "请切换到已打开的本地创作工作台。")
                return
            self._studio_process = subprocess.Popen([sys.executable, str(launcher)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            popup(self, "未能打开创作工作台", "请先安装 Papyrus 创作工作台验证版。")

    def update_office(self):
        if not self.record:
            return
        from .documents import FORMATS
        from .office import latest_copy

        engine = FORMATS[self.record["kind"]][0]
        try:
            path = latest_copy(self.library, self.record)
        except WorkbenchError as error:
            path = None
            self.open_copy_note.set_text(str(error))
        else:
            if path:
                self.open_copy_note.set_text("已有手动副本 · 保存后可重新打开或另存。")
            elif self.record["kind"] == "pdf":
                self.open_copy_note.set_text("在 Okular 中阅读、标注或填写表单，请保存独立副本。")
            else:
                self.open_copy_note.set_text(f"在 LibreOffice {engine} 调字体和排版，保留独立工作副本。")
        self.manual_btn.set_label(f"{'继续' if path else '用'} {engine} 编辑")
        self.manual_btn.set_sensitive(not self.office_waiting)
        self.new_copy_btn.set_sensitive(bool(path and not self.office_waiting))
        self.export_copy_btn.set_sensitive(bool(path and not self.office_waiting))
        self.office_path = path

    def manual_edit(self, *_):
        self.start_manual(False)

    def manual_edit_new(self, *_):
        if popup(self, "从当前草稿另建办公副本？", "旧的手动副本会保留，不会被覆盖。", True):
            self.start_manual(True)

    def start_manual(self, new):
        if self.office_waiting or not self.save():
            return
        record = self.record
        self.office_waiting = True
        self.open_copy_note.set_text("正在准备独立的办公副本…")
        self.manual_btn.set_sensitive(False)
        self.new_copy_btn.set_sensitive(False)
        self.export_copy_btn.set_sensitive(False)
        def prepare():
            from .documents import launch
            from .office import work_copy

            path = work_copy(self.library, record, new=new)
            launch(self.library, path)
            return path
        def done(path, error):
            if not self.closed:
                self.office_waiting = False
                self.update_office()
                if error:
                    popup(self, "没有打开编辑器", error)
                else:
                    self.tell("assistant", "已请求打开独立办公窗口。手动排版请在该窗口保存；不会覆盖 AI 草稿。")
        run_async(prepare, done)

    def export_copy(self, *_):
        if not self.record:
            return
        doc = self.record
        chooser = Gtk.FileChooserNative.new("另存手动编辑副本", self, Gtk.FileChooserAction.SAVE, "另存", "取消")
        chooser.set_current_name(doc["title"].replace("/", "／") + "（手动编辑）." + doc["kind"])
        try:
            path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
        if not path:
            return
        if not Path(path).suffix:
            path += "." + doc["kind"]
        def done(value, error):
            if not self.closed:
                popup(self, "另存失败" if error else "已另存手动编辑副本", error or str(value))
        def write_copy():
            from .office import export_manual

            return export_manual(self.library, doc, path)

        run_async(write_copy, done)

    def review(self, *_):
        if not self.record or not self.may_leave():
            return
        doc = self.record
        matches = [p for p in self.library.proposals(doc["id"]) if p["revision"] == doc["revision"]]
        if not matches:
            popup(self, "没有可应用的修改建议", "建议必须对应当前文档版本。")
            return
        from difflib import SequenceMatcher

        draft = matches[0]
        dialog = Gtk.Dialog(title="审阅修改建议 · " + draft["title"], transient_for=self, modal=True)
        dialog.add_button("保留原稿", Gtk.ResponseType.CLOSE)
        dialog.add_button("应用到原草稿", Gtk.ResponseType.ACCEPT)
        dialog.set_default_size(860, 480)
        pair = Gtk.Box(spacing=8, margin=10, vexpand=True)
        values = [as_text(doc["kind"], data) for data in (doc["data"], draft["data"])]
        original, proposed = (text.splitlines() for text in values)
        highlight = (set(), set())
        for operation, a, b, c, d in SequenceMatcher(a=original, b=proposed, autojunk=False).get_opcodes():
            if operation != "equal":
                highlight[0].update(range(a, b))
                highlight[1].update(range(c, d))
        for index, title in enumerate(("当前版本", "建议版本")):
            group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, vexpand=True)
            area = Gtk.ScrolledWindow(vexpand=True)
            view = Gtk.TextView(editable=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                left_margin=8, right_margin=8, top_margin=8)
            buffer = view.get_buffer()
            buffer.set_text(values[index])
            tag = buffer.create_tag(None, paragraph_background=("#FCE5E3" if index == 0 else "#DDF4E8"))
            for line in sorted(highlight[index]):
                start = buffer.get_iter_at_line(line)
                end = start.copy()
                end.forward_to_line_end()
                buffer.apply_tag(tag, start, end)
            area.add(view)
            group.pack_start(label(title), False, False, 0)
            group.pack_start(area, True, True, 0)
            pair.pack_start(group, True, True, 0)
        dialog.get_content_area().pack_start(pair, True, True, 0)
        dialog.show_all()
        try:
            accepted = dialog.run() == Gtk.ResponseType.ACCEPT
        finally:
            dialog.destroy()
        if accepted:
            try:
                self.show_record(self.library.apply_proposal(doc["id"], draft["id"]))
                self.tell("assistant", "已应用修改并保留同一文档编号。")
            except WorkbenchError as error:
                popup(self, "没有修改原稿", str(error))

    def check_account(self):
        if self.closed:
            return False
        if self.checking_account:
            return True
        self.checking_account = True

        def done(result, error):
            self.checking_account = False
            if self.closed:
                return
            self.account_ready = not error
            if error:
                # An unavailable keyring is not proof of a sign-out.
                self.account_label.set_text("账户暂不可用")
                self.account_button.set_tooltip_text(error)
                return
            revision, caption = result
            if self.account_revision is not None and revision != self.account_revision:
                self.history.clear()
                self.transcript.get_buffer().set_text("")
                self.transcript_scroll.hide()
                self.attach.set_active(False)
                self.welcome.set_visible(self.content.get_visible_child_name() == "edit")
            self.account_revision = revision
            self.account_label.set_text(caption)
            self.account_button.set_tooltip_text("Ming 账户 · " + caption)

        run_async(account_state, done)
        return True

    def confirm_cloud(self, payload):
        dialog = Gtk.Dialog(title="发送给 Scallion？", transient_for=self, modal=True)
        dialog.add_button("取消", Gtk.ResponseType.CANCEL)
        dialog.add_button("确认发送", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        box = dialog.get_content_area()
        box.set_border_width(14)
        box.set_spacing(10)
        box.pack_start(label(f"将使用 {self.account_label.get_text()} 的共享额度。"
                             "请核对本次问题、最近对话和附上的内容。", wrap=True), False, False, 0)
        view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(json.dumps(payload, ensure_ascii=False, indent=2))
        pane = Gtk.ScrolledWindow(min_content_height=260, min_content_width=460)
        pane.add(view)
        box.pack_start(pane, True, True, 0)
        box.show_all()
        try:
            return dialog.run() == Gtk.ResponseType.OK
        finally:
            dialog.destroy()

    def send(self, *_):
        query = self.chat.get_text().strip()
        if self.waiting or not query:
            return
        revision = self.account_revision
        if self.shared_cloud and (not revision or not self.account_ready):
            if popup(self, "请检查 Ming 账户", "打开设置登录或检查账户？你仍可继续编辑本机草稿。", True):
                self.settings()
            return
        context = None
        if self.content.get_visible_child_name() == "edit" and self.attach.get_active():
            if not self.save():
                return
            context = self.record
        before = list(self.history)
        if self.shared_cloud:
            try:
                preview = chat_payload(query, context, before)
            except WorkbenchError as error:
                popup(self, "未发送", str(error))
                return
            if not self.confirm_cloud(preview) or not self.account_ready or revision != self.account_revision:
                return
        self.attach.set_active(False)
        from_doc = self.record["id"] if self.record and self.content.get_visible_child_name() == "edit" else None
        self.tell("user", query)
        self.chat.set_text("")
        self.send_button.set_sensitive(False)
        self.send_button.set_label("等待中")
        self.waiting = True

        def done(decision, error):
            if self.closed:
                return
            self.waiting = False
            self.send_button.set_sensitive(True)
            self.send_button.set_label("发送")
            if self.shared_cloud and self.account_revision != revision:
                return
            if error:
                self.tell("assistant", error)
                return
            try:
                if decision["action"] == "create":
                    draft = self.library.create(decision["kind"], decision["title"], decision["data"])
                    self.reload_history()
                    visible = self.record["id"] if self.record and self.content.get_visible_child_name() == "edit" else None
                    if visible == from_doc and not self.dirty():
                        self.show_record(draft)
                    self.tell("assistant", f"已新建草稿「{draft['title']}」，可在全部草稿中打开。")
                elif decision["action"] == "propose":
                    self.library.propose(context["id"], context["revision"], decision["title"], decision["data"])
                    self.tell("assistant", "已生成修改建议。打开原草稿的「审阅修改建议」查看，没有覆盖原稿。")
                self.tell("assistant", decision["reply"])
            except (WorkbenchError, OSError) as exc:
                self.tell("assistant", str(exc))

        def confirmed(method, route, payload):
            if payload != preview:
                raise WorkbenchError("内容已变化，请重新确认。")
            response = request(method, route, payload, revision=revision)
            if account_state()[0] != revision:
                raise WorkbenchError("登录状态已变化，本次结果未写入。")
            return response

        if self.shared_cloud:
            run_async(lambda: decide(query, context, before, transport=confirmed), done)
        else:
            run_async(lambda: decide(query, context, before), done)

    def settings(self, *_):
        try:
            if shared_settings():
                open_settings()
            else:
                subprocess.Popen([sys.executable, "-P", "-m", "workbench", "account"])
        except OSError:
            popup(self, "无法打开账户页面", "请在设置 → Ming 账户中登录。")

    def legacy(self, *_):
        try:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve().parents[1] / "papyrus-main.py")])
        except OSError:
            popup(self, "PDF 助手未安装", "独立的旧 PDF 助手以及 Okular 依赖需随附安装。")


class AccountWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Ming 设置 · Scallion 账户")
        self.set_default_size(465, 245)
        self.cancelled = threading.Event()
        self.busy = False
        self.connect("destroy", lambda *_: self.cancelled.set())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=20)
        self.add(box)
        box.pack_start(label("同一个 Scallion 登录供本机 Ming 应用使用。", wrap=True), False, False, 0)
        self.status = label("正在检查登录状态…", wrap=True)
        box.pack_start(self.status, True, True, 0)
        row = Gtk.Box(spacing=8)
        box.pack_start(row, False, False, 0)
        self.login = compact_button(row, "浏览器登录", self.start, True)
        self.logout = compact_button(row, "退出登录", self.end)
        self.logout.set_sensitive(False)
        self.update()

    def switches(self, busy, logged=False):
        self.busy = busy
        self.login.set_sensitive(not busy and not logged)
        self.logout.set_sensitive(not busy and logged)

    def update(self):
        self.switches(True)
        def done(data, error):
            if self.cancelled.is_set():
                return
            logged = bool(data and data.get("loggedIn") is True)
            message = ("已登录：" + str(data.get("username") or "Scallion 账户")) if logged else "尚未登录。"
            self.status.set_text(error or (str(data.get("error")) if data and data.get("error") else message))
            self.switches(False, logged)
        run_async(lambda: request("GET", "/account", timeout=12), done)

    def start(self, *_):
        if self.busy:
            return
        self.switches(True)
        self.status.set_text("正在请求 Scallion 授权链接…")
        def prepared(proof, error):
            if self.cancelled.is_set():
                return
            if error:
                self.status.set_text(error)
                self.switches(False)
                return
            url, code, user_code, delay, alive = proof
            try:
                Gio.AppInfo.launch_default_for_uri(url, None)
            except GLib.Error:
                self.status.set_text("无法打开浏览器。请检查系统的默认浏览器后重试。")
                self.switches(False)
                return
            self.status.set_text("请在 Scallion 网页确认授权。若网页需要验证码，请输入：" + user_code)
            def poll():
                deadline = time.monotonic() + alive
                interval = delay
                while time.monotonic() < deadline and not self.cancelled.wait(interval):
                    result = request("POST", "/login/poll", {"deviceCode": code}, timeout=30)
                    status = result.get("status")
                    if status in {"approved", "denied", "expired"}:
                        return status
                    if status == "slow_down":
                        interval = min(60, interval + 2)
                    elif status != "pending":
                        raise WorkbenchError("无法识别登录状态。")
                return "expired"
            def completed(status, error):
                if self.cancelled.is_set():
                    return
                if status == "approved":
                    self.update()
                else:
                    self.status.set_text(error or ("授权被拒绝。" if status == "denied" else "授权已过期。"))
                    self.switches(False)
            run_async(poll, completed)
        run_async(lambda: login_proof(request("POST", "/login/start", timeout=12)), prepared)

    def end(self, *_):
        if self.busy or not popup(self, "退出 Scallion 账户？",
                                  "本机共用该登录的应用将停止发起新的云端请求。本地文件不受影响。", True):
            return
        self.switches(True)
        def removed(data, error):
            if not self.cancelled.is_set():
                if error:
                    self.status.set_text(error)
                    self.switches(False, True)
                else:
                    self.update()
        run_async(lambda: request("POST", "/logout", timeout=65), removed)


def main(account=False, source=None):
    if account and shared_settings():
        try:
            open_settings()
        except OSError:
            print("无法打开设置 → Ming 账户。", file=sys.stderr)
            return 1
        return 0
    app = Gtk.Application(application_id="cn.scahub.Papyrus" + (".Account" if account else ""),
                          flags=Gio.ApplicationFlags.FLAGS_NONE if account else Gio.ApplicationFlags.HANDLES_OPEN)
    def activate(p):
        window = p.get_active_window()
        if window is None:
            window = AccountWindow(p) if account else Workbench(p, Library())
        window.show_all()
        window.present()
        return window

    def open_local(app, files, count, hint):
        window = activate(app)
        if count != 1 or not files[0].get_path():
            popup(window, "无法打开", "请选择单个本机文件。")
            return
        window.file_desk(source=Path(files[0].get_path()))

    app.connect("activate", activate)
    if not account:
        app.connect("open", open_local)
    return app.run([sys.argv[0]] + ([str(source.absolute())] if source else []))
