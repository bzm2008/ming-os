"""GTK workbench: local drafts, Office export, Scallion conversation."""
import difflib
import os
import shutil
from pathlib import Path
import subprocess
import sys
import threading
import time

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango
from .browser import import_citation, open_source, read_citation
from .core import KINDS, Library, WorkbenchError, as_text, blank, from_text
from .export import save_new
from .office import ENGINES, export_manual, latest_copy, open_manual, open_native, work_copy
from .theme import install, style
from .sca import decide, desktop_ai_target, login_proof, request, system_account_manager

HELP = {
    "docx": "每行一个段落。行首加「# 」可标记小标题。",
    "pdf": "每行一个段落。行首加「# 」可标记小标题；保存的是可再次编辑、导出 PDF 的草稿。",
    "pptx": "每页第一行写标题，其余行写要点。页之间用独占一行的 --- 分隔。",
    "xlsx": "首行是列名。用 Tab 分隔列，也可以从现有表格复制后粘贴。AI 指定的合计列会在导出时计算。",
}
SAMPLES = {"docx": "会议纪要", "pptx": "项目进度汇报", "xlsx": "预算表", "pdf": "活动通知"}


def label(text, wrap=False):
    node = Gtk.Label(label=text, xalign=0)
    node.set_line_wrap(wrap)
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
        self.set_default_size(1120, 800)
        self.motion = install(self)
        self.library = library
        self.record = None
        self.history = []
        self.waiting = False
        self.office_waiting = False
        self.closed = False
        self.connect("destroy", self.on_close)
        self.connect("delete-event", lambda *_: not self.may_leave())

        layout = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(layout)
        header = style(Gtk.Box(spacing=10, margin_top=1), "pap-top")
        header_row = Gtk.Box(spacing=10, margin=13)
        header.pack_start(header_row, True, True, 0)
        header_row.pack_start(style(label("P"), "pap-logo"), False, False, 0)
        name = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        name.pack_start(style(label("Papyrus"), "pap-brand"), False, False, 0)
        name.pack_start(style(label("文档工作台"), "pap-small"), False, False, 0)
        header_row.pack_start(name, True, True, 0)
        style(compact_button(header_row, "首页", self.show_home), "pap-secondary")
        style(compact_button(header_row, "创作工作台…", self.open_studio), "pap-secondary")
        style(compact_button(header_row, "PDF 批注助手…", self.legacy), "pap-secondary")
        style(compact_button(header_row, "Scallion 账户", self.settings), "pap-secondary")
        layout.pack_start(header, False, False, 0)

        self.content = Gtk.Stack()
        self.content.set_transition_type(Gtk.StackTransitionType.CROSSFADE if self.motion else Gtk.StackTransitionType.NONE)
        self.content.set_transition_duration(155)
        layout.pack_start(self.content, True, True, 0)
        home = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=20)
        self.content.add_named(home, "home")
        hero = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "pap-hero")
        hero_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=16)
        hero.pack_start(hero_body, False, False, 0)
        hero_body.pack_start(style(label("PAPYRUS  /  MING OS"), "pap-hero-kicker"), False, False, 0)
        hero_body.pack_start(style(label("今天要做什么？"), "pap-hero-title"), False, False, 0)
        hero_body.pack_start(style(label("从空白新建、继续手头的草稿，或用一句话交给 AI。", wrap=True), "pap-hero-copy"), False, False, 0)
        home.pack_start(hero, False, False, 0)

        create_header = Gtk.Box(spacing=8)
        create_header.pack_start(style(label("新建"), "pap-heading"), True, True, 0)
        create_header.pack_end(style(label("四种格式 · 原生文件"), "pap-small"), False, False, 0)
        style(compact_button(create_header, "导入网页摘录…", self.preview_web_citation), "pap-secondary")
        home.pack_start(create_header, False, False, 0)
        cards = Gtk.FlowBox(column_spacing=10, row_spacing=8, min_children_per_line=2, max_children_per_line=4,
                            selection_mode=Gtk.SelectionMode.NONE, homogeneous=True)
        self.new_buttons = {}
        info = {"docx":("W", "写作 · 纪要"), "pptx":("P", "汇报 · 演示"),
                "xlsx":("X", "预算 · 数据"), "pdf":("PDF", "通知 · 定稿")}
        for kind, display in KINDS.items():
            btn = style(Gtk.Button(), "pap-card")
            btn.get_accessible().set_name("新建" + display)
            btn.set_size_request(148, 75)
            face = Gtk.Box(spacing=9)
            code, desc = info[kind]
            mark = style(label(code), "pap-card-icon", "pap-" + kind)
            mark.set_valign(Gtk.Align.CENTER)
            face.pack_start(mark, False, False, 0)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            words.pack_start(style(label("新建" + display), "pap-card-name"), False, False, 0)
            words.pack_start(style(label(desc), "pap-small"), False, False, 0)
            face.pack_start(words, True, True, 0)
            btn.add(face)
            btn.connect("clicked", lambda _, selected=kind: self.new_document(selected))
            self.new_buttons[kind] = btn
            cards.add(btn)
        home.pack_start(cards, False, False, 0)

        history_shell = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8), "pap-surface")
        home.pack_start(history_shell, True, True, 0)
        row = Gtk.Box(spacing=8, margin=11)
        row.pack_start(style(label("历史文档"), "pap-heading"), False, False, 0)
        self.history_count = style(label(""), "pap-badge")
        row.pack_start(self.history_count, False, False, 0)
        self.query = style(Gtk.SearchEntry(placeholder_text="按标题搜索…"), "pap-input")
        self.query.set_max_length(120)
        self.query.set_width_chars(15)
        self.query.connect("search-changed", lambda *_: self.reload_history())
        row.pack_end(self.query, False, False, 0)
        style(compact_button(row, "刷新", lambda *_: self.reload_history()), "pap-secondary")
        history_shell.pack_start(row, False, False, 0)
        self.documents = style(Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE), "pap-list")
        scroll = Gtk.ScrolledWindow(min_content_height=120, margin_start=11, margin_end=11, margin_bottom=10)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.documents)
        history_shell.pack_start(scroll, True, True, 0)
        self.home_chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        home.pack_end(self.home_chat, False, False, 0)

        editor = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, margin=16)
        editor.set_wide_handle(True)
        self.content.add_named(editor, "edit")
        left = style(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9, margin_end=8), "pap-surface")
        editor.pack1(left, True, False)
        editor.set_position(700)
        header_editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9, margin=14)
        left.pack_start(header_editor, False, False, 0)
        doc_header = Gtk.Box(spacing=8)
        self.kind_label = style(label("草稿"), "pap-badge")
        doc_header.pack_start(self.kind_label, False, False, 0)
        self.revision_label = style(label(""), "pap-small")
        doc_header.pack_start(self.revision_label, True, True, 0)
        header_editor.pack_start(doc_header, False, False, 0)
        self.editor_title = style(Gtk.Entry(max_length=100, placeholder_text="文档标题"), "pap-input", "pap-work-title")
        self.editor_title.get_accessible().set_name("文档标题")
        header_editor.pack_start(self.editor_title, False, False, 0)

        edit_actions = Gtk.Box(spacing=7)
        header_editor.pack_start(edit_actions, False, False, 0)
        self.manual_btn = style(compact_button(edit_actions, "手动排版", self.manual_edit), "pap-primary")
        style(compact_button(edit_actions, "保存草稿", self.save), "pap-secondary")
        style(compact_button(edit_actions, "导出文件…", self.export), "pap-secondary")
        style(compact_button(edit_actions, "审阅修改建议…", self.review), "pap-secondary")
        copies = Gtk.Box(spacing=7)
        self.open_copy_note = style(label("", wrap=True), "pap-small")
        copies.pack_start(self.open_copy_note, True, True, 0)
        self.new_copy_btn = style(compact_button(copies, "另建编辑副本", self.manual_edit_new), "pap-secondary")
        self.export_copy_btn = style(compact_button(copies, "另存编辑副本…", self.export_copy), "pap-secondary")
        header_editor.pack_start(copies, False, False, 0)
        self.hint = style(label("", wrap=True), "pap-inline")
        header_editor.pack_start(self.hint, False, False, 0)
        switcher = style(Gtk.StackSwitcher(halign=Gtk.Align.START, margin_start=13, margin_bottom=7), "pap-view-switch")
        self.draft_views = Gtk.Stack(margin_start=13, margin_end=13, margin_bottom=14)
        self.draft_views.set_transition_type(Gtk.StackTransitionType.CROSSFADE if self.motion else Gtk.StackTransitionType.NONE)
        self.draft_views.set_transition_duration(130)
        switcher.set_stack(self.draft_views)
        left.pack_start(switcher, False, False, 0)
        self.preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.draft_views.add_titled(self.preview, "preview", "文档预览")
        left.pack_start(self.draft_views, True, True, 0)
        self.editor = style(Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=15, right_margin=14, top_margin=12), "pap-editor")
        self.editor.get_accessible().set_name("草稿内容")
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.editor)
        self.draft_views.add_titled(scroll, "draft", "编辑草稿")

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=7)
        right.set_size_request(328, -1)
        self.right_chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        editor.pack2(right, False, False)
        right.pack_start(self.right_chat, True, True, 0)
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
        self.reload_history()
        self.enter_page("home")

    def enter_page(self, target):
        parent = self.chat_panel.get_parent()
        container = self.home_chat if target == "home" else self.right_chat
        if parent != container:
            if parent is not None:
                parent.remove(self.chat_panel)
            container.pack_start(self.chat_panel, True, True, 0)
        self.content.set_visible_child_name(target)
        editing = target == "edit"
        self.attach.set_visible(editing)
        self.transcript_scroll.set_min_content_height(120 if editing else 76)
        self.chat_context.set_text("只辅助草稿；手动排版在独立办公窗口。" if editing else
                                   "问个问题，或给出制作要求。只有明确要求才新建文件。")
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

    def tell(self, role, reply):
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
        self.enter_page("home")
        self.reload_history()

    def reload_history(self):
        for old in self.documents.get_children():
            self.documents.remove(old)
        try:
            docs = self.library.list(self.query.get_text())
        except (OSError, WorkbenchError) as error:
            docs = []
            self.documents.insert(label(str(error), wrap=True), -1)
        self.history_count.set_text(f"{len(docs)} 项")
        if not docs:
            blank = style(label("没有匹配的文档。"), "pap-small")
            blank.set_margin_start(12)
            blank.set_margin_top(8)
            self.documents.insert(blank, -1)
        for doc in docs:
            row = Gtk.Box(spacing=11, margin_top=4, margin_bottom=4, margin_start=8, margin_end=8)
            row.pack_start(style(label(doc["kind"].upper()), "pap-card-icon", "pap-" + doc["kind"]), False, False, 0)
            title = style(label(doc["title"]), "pap-list-title")
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_tooltip_text(doc["title"])
            row.pack_start(title, True, True, 0)
            row.pack_start(style(label(f"r{doc['revision']:02d}  ·  " + doc["updated"][:10]), "pap-small"), False, False, 0)
            style(compact_button(row, "打开", lambda _, key=doc["id"]: self.open(key)), "pap-secondary")
            self.documents.insert(row, -1)
        self.documents.show_all()

    def dirty(self):
        return (self.content.get_visible_child_name() == "edit" and self.record is not None
                and (self.editor_title.get_text() != self.record["title"]
                     or get_text(self.editor) != as_text(self.record["kind"], self.record["data"])))

    def may_leave(self):
        return not self.dirty() or popup(self, "保留当前修改？",
                                         "点「是」先保存并继续；点「否」返回编辑。", True) and self.save()

    def new_document(self, kind):
        if self.may_leave():
            self.show_record(self.library.create(kind, "未命名" + KINDS[kind], blank(kind)))

    def open(self, key):
        if self.may_leave():
            self.show_record(self.library.get(key))

    def show_record(self, record):
        self.record = record
        self.editor_title.set_text(record["title"])
        self.editor.get_buffer().set_text(as_text(record["kind"], record["data"]))
        self.hint.set_text(HELP[record["kind"]])
        self.attach.set_active(False)
        self.kind_label.set_text(KINDS[record["kind"]] + "  /  " + record["kind"].upper())
        self.revision_label.set_text(f"AI 草稿 · 版本 {record['revision']}")
        self.refresh_format_preview(record)
        self.draft_views.set_visible_child_name("preview")
        self.enter_page("edit")
        self.update_office()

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
            split.pack_start(stage, True, True, 0)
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
            self.preview.pack_end(style(label(f"{len(raw['rows'])} 行 · {len(heading)} 列" +
                                               (" · 合计：" + "、".join(totals) if totals else "")), "pap-small"),
                                  False, False, 0)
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
        kind = self.record["kind"]
        try:
            value = get_text(self.editor)
            title = self.editor_title.get_text()
            previous = self.record["data"]
            if value != as_text(kind, previous):
                data = from_text(kind, value, previous.get("totals", []))
            else:
                data = previous
            if title != self.record["title"] or data != previous:
                self.show_record(self.library.revise(self.record["id"], self.record["revision"], title, data))
                self.tell("assistant", "已在本机保存草稿。")
            return True
        except (WorkbenchError, OSError, ValueError) as error:
            popup(self, "未保存草稿", str(error))
            return False

    def export(self, *_):
        if not self.save():
            return
        doc = self.record
        chooser = Gtk.FileChooserNative.new("导出 AI 草稿", self, Gtk.FileChooserAction.SAVE, "导出", "取消")
        chooser.set_current_name(doc["title"].replace("/", "／") + "." + doc["kind"])
        try:
            path = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
        finally:
            chooser.destroy()
        if path:
            if not Path(path).suffix:
                path += "." + doc["kind"]
            def done(new_path, error):
                if not self.closed:
                    popup(self, "导出失败" if error else "导出完成", error or str(new_path))
            run_async(lambda: save_new(doc, path), done)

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
        native = bool(shutil.which("desktopeditors"))
        engine = "办公编辑器" if native else ENGINES[self.record["kind"]][0]
        try:
            path = latest_copy(self.library, self.record)
        except WorkbenchError as error:
            path = None
            self.open_copy_note.set_text(str(error))
        else:
            if path:
                self.open_copy_note.set_text("已有手动副本 · 保存后可重新打开或另存。")
            elif native:
                self.open_copy_note.set_text("用简体中文办公编辑器打开工作副本。")
            elif self.record["kind"] == "pdf":
                self.open_copy_note.set_text("Draw 适合简单排版；改完要导出 PDF，复杂版式可能变化。")
            else:
                self.open_copy_note.set_text(f"在 LibreOffice {engine} 调字体和排版，保留独立工作副本。")
        self.manual_btn.set_label(("继续编辑" if path else "打开办公编辑器") if native else f"{'继续' if path else '用'} {engine} 编辑")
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
        native = bool(shutil.which("desktopeditors"))
        if not native and not shutil.which("libreoffice"):
            popup(self, "需要 LibreOffice",
                  f"请先安装 LibreOffice {ENGINES[record['kind']][0]}。也可以导出文件到已经安装的办公软件手动编辑。")
            return
        self.office_waiting = True
        self.open_copy_note.set_text("正在准备独立的办公副本…")
        self.manual_btn.set_sensitive(False)
        self.new_copy_btn.set_sensitive(False)
        self.export_copy_btn.set_sensitive(False)
        def prepare():
            path = work_copy(self.library, record, new=new)
            if native:
                open_native(path)
            else:
                open_manual(path, record["kind"])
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
        run_async(lambda: export_manual(self.library, doc, path), done)

    def review(self, *_):
        if not self.record or not self.may_leave():
            return
        doc = self.record
        matches = [p for p in self.library.proposals(doc["id"]) if p["revision"] == doc["revision"]]
        if not matches:
            popup(self, "没有可应用的修改建议", "建议必须对应当前文档版本。")
            return
        draft = matches[0]
        dialog = Gtk.Dialog(title="审阅修改建议 · " + draft["title"], transient_for=self, modal=True)
        dialog.add_button("保留原稿", Gtk.ResponseType.CLOSE)
        dialog.add_button("应用到原草稿", Gtk.ResponseType.ACCEPT)
        dialog.set_default_size(860, 480)
        pair = Gtk.Box(spacing=8, margin=10, vexpand=True)
        values = [as_text(doc["kind"], data) for data in (doc["data"], draft["data"])]
        original, proposed = (text.splitlines() for text in values)
        highlight = (set(), set())
        for operation, a, b, c, d in difflib.SequenceMatcher(a=original, b=proposed, autojunk=False).get_opcodes():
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

    def send(self, *_):
        query = self.chat.get_text().strip()
        if self.waiting or not query:
            return
        context = None
        if self.content.get_visible_child_name() == "edit" and self.attach.get_active():
            if not self.save():
                return
            context = self.record
            self.attach.set_active(False)
        before = list(self.history)
        from_doc = self.record["id"] if self.record and self.content.get_visible_child_name() == "edit" else None
        self.tell("user", query)
        self.chat.set_text("")
        self.send_button.set_sensitive(False)
        self.waiting = True

        def done(decision, error):
            if self.closed:
                return
            self.waiting = False
            self.send_button.set_sensitive(True)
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
                    self.tell("assistant", f"已新建草稿「{draft['title']}」，可在历史文档中打开。")
                elif decision["action"] == "propose":
                    self.library.propose(context["id"], context["revision"], decision["title"], decision["data"])
                    self.tell("assistant", "已生成修改建议。打开原草稿的「审阅修改建议」查看，没有覆盖原稿。")
                self.tell("assistant", decision["reply"])
            except (WorkbenchError, OSError) as exc:
                self.tell("assistant", str(exc))

        run_async(lambda: decide(query, context, before), done)

    def settings(self, *_):
        manager = system_account_manager()
        try:
            if manager is not None:
                subprocess.Popen([str(manager)], start_new_session=True)
            else:
                subprocess.Popen(["/usr/local/bin/ming-settings", "--page", "账户"])
        except OSError:
            popup(self, "请在 Ming 设置登录", "打开 Ming 设置 → 账户 → Scallion 账户。")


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


def main(account=False):
    app = Gtk.Application(application_id="cn.scahub.Papyrus" + (".Account" if account else ""))
    def activate(p):
        window = p.get_active_window()
        if window is None:
            window = AccountWindow(p) if account else Workbench(p, Library())
        window.show_all()
        window.present()
    app.connect("activate", activate)
    return app.run([sys.argv[0]])
