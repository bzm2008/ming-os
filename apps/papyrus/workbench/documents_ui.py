"""Papyrus native file desk. Full-format edits belong to the visible desktop engine."""
from pathlib import Path
import datetime
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Pango

from . import documents as files
from . import sca
from .core import WorkbenchError
from .theme import style
from .ui import compact_button, get_text, label, popup, run_async


def choose(window, title, filename=None, pdf_only=False):
    action = Gtk.FileChooserAction.SAVE if filename else Gtk.FileChooserAction.OPEN
    chooser = Gtk.FileChooserNative.new(title, window, action, "另存" if filename else "选择", "取消")
    chooser.set_local_only(True)
    if filename:
        chooser.set_current_name(filename)
    else:
        kinds = ["pdf"] if pdf_only else list(files.FORMATS)
        supported = Gtk.FileFilter()
        supported.set_name("、".join(k.upper() for k in kinds))
        for kind in kinds:
            supported.add_pattern("*." + kind)
            supported.add_pattern("*." + kind.upper())
        chooser.add_filter(supported)
    try:
        name = chooser.get_filename() if chooser.run() == Gtk.ResponseType.ACCEPT else None
    finally:
        chooser.destroy()
    if name:
        path = Path(name)
        return path.with_suffix(Path(filename).suffix) if filename and not path.suffix else path


def preview(parent, title, description, text, *, button, editable=False):
    dialog = Gtk.Dialog(title=title, transient_for=parent, modal=True)
    dialog.add_button("取消", Gtk.ResponseType.CANCEL)
    dialog.add_button(button, Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.CANCEL)
    box = dialog.get_content_area()
    box.set_border_width(16)
    box.set_spacing(12)
    note = label(description, wrap=True)
    note.set_max_width_chars(50)
    box.pack_start(note, False, False, 0)
    pane = Gtk.ScrolledWindow(min_content_width=340, min_content_height=180)
    view = Gtk.TextView(editable=editable, wrap_mode=Gtk.WrapMode.WORD_CHAR, margin=8)
    view.get_accessible().set_name("引用文字" if editable else "预览内容")
    view.get_buffer().set_text(text)
    pane.add(view)
    box.pack_start(pane, True, True, 0)
    dialog.set_default_size(520, 360)
    dialog.show_all()
    view.grab_focus()
    try:
        if dialog.run() == Gtk.ResponseType.OK:
            return get_text(view, 4001) if editable else text
    finally:
        dialog.destroy()


class FileDesk(Gtk.Window):
    def __init__(self, parent):
        super().__init__(title="Papyrus · 本地办公文件", transient_for=parent, destroy_with_parent=True)
        self.set_icon_name("papyrus-workbench")
        self.set_default_size(720, 540)
        self.parent_window = parent
        self.library = parent.library
        self.busy = self.closed = False
        self.connect("destroy", lambda *_: setattr(self, "closed", True))
        style(self, "papyrus")
        pane = Gtk.ScrolledWindow()
        self.add(pane)
        self.content = box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=20)
        pane.add(box)
        header = Gtk.Box(spacing=12)
        header.pack_start(style(label("办公文件"), "pap-heading"), True, True, 0)
        self.open_button = style(compact_button(header, "打开文件…", self.open_file), "pap-primary")
        box.pack_start(header, False, False, 0)
        note = label("本机保留原始备份与工作副本。请在独立编辑窗口保存、撤销、打印或导出 PDF。"
                     "与其他软件交换文件时，请核对字体、图表、公式和排版。", wrap=True)
        note.set_max_width_chars(52)
        box.pack_start(note, False, False, 0)
        box.pack_start(style(label("最近副本"), "pap-section"), False, False, 0)
        scroll = Gtk.ScrolledWindow(min_content_height=108)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listing = style(Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE), "pap-list")
        self.listing.connect("row-activated", lambda _, row: self.edit(row.doc))
        self.listing.connect("row-selected", self.selected)
        scroll.add(self.listing)
        box.pack_start(scroll, True, True, 0)
        self.status = style(label("", wrap=True), "pap-inline")
        self.status.set_max_width_chars(52)
        box.pack_start(self.status, False, False, 0)
        self.actions = Gtk.Box(spacing=8)
        self.edit_button = style(compact_button(self.actions, "继续编辑", lambda _: self.edit(self.doc)),
                                 "pap-primary")
        style(compact_button(self.actions, "另存副本…", self.save), "pap-secondary")
        style(compact_button(self.actions, "从备份恢复", self.restore), "pap-secondary")
        box.pack_start(self.actions, False, False, 0)
        self.pdf = Gtk.Box(spacing=8)
        self.range = Gtk.Entry(placeholder_text="如 2-5", width_chars=8)
        self.range.get_accessible().set_name("PDF 页码或范围")
        self.pdf.pack_start(self.range, True, True, 0)
        for title, mode in (("提取页面…", "pages"), ("追加 PDF…", "merge"), ("识别文字…", "ocr")):
            style(compact_button(self.pdf, title, lambda _, op=mode: self.pdf_action(op)), "pap-secondary")
        style(compact_button(self.pdf, "加便签…", self.note), "pap-secondary")
        box.pack_start(self.pdf, False, False, 0)
        box.pack_start(style(Gtk.Separator(), "pap-divider"), False, False, 0)
        row = Gtk.Box(spacing=8)
        row.pack_start(label("选区助手"), False, False, 0)
        self.operation = Gtk.ComboBoxText()
        for task in files.ACTIONS:
            self.operation.append_text(task)
        self.operation.set_active(0)
        self.operation.get_accessible().set_name("选区操作")
        row.pack_start(self.operation, True, True, 0)
        style(compact_button(row, "粘贴选区并预览…", self.assist), "pap-secondary")
        box.pack_start(row, False, False, 0)
        self.show_all()
        self.refresh()

    def refresh(self, active=None):
        for row in self.listing.get_children():
            self.listing.remove(row)
        rows = files.recent(self.library)
        choice = None
        for doc in rows:
            row = Gtk.ListBoxRow()
            row.doc = doc
            line = Gtk.Box(spacing=8, margin=8)
            name = label(doc.file.name)
            name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            name.set_max_width_chars(32)
            name.set_tooltip_text(doc.file.name)
            line.pack_start(name, True, True, 0)
            source = doc.file if doc.file.exists() else doc.original
            time = datetime.datetime.fromtimestamp(source.stat().st_mtime).strftime("%m-%d %H:%M")
            line.pack_end(style(label(time), "pap-small"), False, False, 0)
            row.add(line)
            self.listing.add(row)
            if doc == active or choice is None:
                choice = row
        self.listing.show_all()
        if choice:
            self.listing.select_row(choice)
        else:
            self.selected(None, None)

    def selected(self, _, row):
        self.doc = row.doc if row else None
        self.actions.set_sensitive(bool(row))
        is_pdf = bool(row and self.doc.kind == "pdf")
        self.pdf.set_visible(is_pdf)
        self.range.set_text("")
        if not row:
            self.status.set_text("打开现有的 Office、OpenDocument 或 PDF 文件以保留原格式。")
            return
        engine = files.FORMATS[self.doc.kind][0]
        self.edit_button.set_label("用 " + engine + " 打开")
        self.status.set_text("在 Okular 里阅读、批注、高亮、填写表单并保存。OCR 仅在本机运行。"
                             if is_pdf else "在 LibreOffice 中编辑。另存副本前，请先在编辑器内保存。")

    def run(self, operation, finish, message):
        if self.busy:
            return
        self.busy = True
        self.content.set_sensitive(False)
        self.status.set_text(message)

        def done(value, error):
            self.busy = False
            if self.closed:
                return
            self.content.set_sensitive(True)
            if error:
                self.status.set_text(error)
            else:
                finish(value)
        run_async(operation, done)

    def edit(self, doc):
        self.run(lambda: files.launch(self.library, doc.file),
                 lambda _: self.status.set_text("已请求启动独立编辑器。请在该窗口保存工作副本。"),
                 "正在检查副本并打开编辑器…")

    def open_file(self, *_, source=None):
        if self.busy:
            popup(self, "正在处理文件", "请在本次操作完成后再打开。")
            return
        source = source or choose(self, "打开原格式副本")
        if not source:
            return

        def opened(doc):
            self.refresh(doc)
            self.edit(doc)
        self.run(lambda: files.acquire(self.library, source), opened, "正在核对格式并创建备份…")

    def save(self, *_):
        src = self.doc.file
        try:
            expected = files.version(src)
        except OSError:
            self.status.set_text("当前副本不可用，请先从备份恢复。")
            return
        dest = choose(self, "另存已保存的工作副本", src.name)
        if dest:
            self.run(lambda: files.save_as(src, dest, expected=expected), self.saved, "正在另存…")

    def saved(self, path):
        self.status.set_text("已另存为 " + str(path))

    def restore(self, *_):
        doc = self.doc
        if popup(self, "从首次打开时的备份恢复？", "将生成新的工作副本，当前改动保留。", True):
            self.run(lambda: doc.restore(self.library), self.refresh, "正在核对备份…")

    def pdf_action(self, mode):
        src = self.doc.file
        try:
            expected = files.version(src)
        except OSError:
            self.status.set_text("当前 PDF 副本不可用，请先从备份恢复。")
            return
        pages = self.range.get_text().strip()
        append = None
        if mode == "merge":
            append = choose(self, "选择要追加到末尾的 PDF", pdf_only=True)
            if not append:
                return
            pages = ""
        elif not pages:
            self.status.set_text("请输入页码或连续页码范围。每次 OCR 最多 10 页。")
            self.range.grab_focus()
            return
        if mode != "ocr" and not popup(self, "仅保留所选页面？",
                                         "按页重组可能丢失目录、链接和文档属性。请检查另存结果。"
                                         "无法安全重组的签名或表单文件会被拒绝。", True):
            return
        suffix = {"merge": "合并.pdf", "pages": "选页.pdf", "ocr": "识别.txt"}[mode]
        dest = choose(self, "另存处理结果", src.stem + " · " + suffix)
        if dest:
            self.run(lambda: files.pdf_task(src, dest, pages=pages, append=append, ocr=mode == "ocr",
                                            expected=expected),
                     self.saved, "正在本机处理 PDF…")

    def note(self, *_, suggestion="", expected=None):
        value = self.range.get_text().strip()
        try:
            lo, hi = files.page_range(value, files.MAX_PAGES)
            if lo != hi:
                raise WorkbenchError("请指定要添加便签的单页。")
            src = self.doc.file
            original = expected or files.version(src)
        except (OSError, WorkbenchError) as error:
            self.status.set_text(str(error))
            return
        text = preview(self, "核对便签", f"将在「{src.name}」第 {lo} 页左上角添加便签。"
                       "请检查文字并另存新文件。", suggestion, button="选择另存位置", editable=True)
        if text is None:
            return
        dest = choose(self, "另存批注文件", src.stem + " · 批注.pdf")
        if dest:
            self.run(lambda: files.annotate(src, dest, lo, text, original), self.saved, "正在写入并回读便签…")

    def assist(self, *_):
        task = self.operation.get_active_text()
        prepare_note = (task == "审阅批注" and self.doc and self.doc.kind == "pdf"
                        and self.range.get_text().strip())
        try:
            expected = files.version(self.doc.file) if prepare_note else None
        except OSError:
            self.status.set_text("找不到 PDF 副本，请先恢复。")
            return
        selection = preview(self, "粘贴选区 · " + task, "只粘贴允许处理的文字，至多 4000 字。"
                            "不会读取文件、剪贴板历史或其他对话。", "", button="检查发送内容", editable=True)
        if selection is None:
            return
        try:
            files.selection_payload(task, selection)
        except WorkbenchError as error:
            self.status.set_text(str(error))
            return
        target = sca.desktop_ai_target()
        cloud = target == "Scallion"
        owner = self.parent_window
        revision = owner.account_revision
        if cloud and (not revision or not owner.account_ready):
            self.status.set_text("请先在设置中连接 Scallion 账户。未发送文字。")
            return
        description = f"仅本次向{target}发送选区以完成「{task}」。"
        if cloud:
            description += "使用 " + owner.account_label.get_text() + " 的共享额度。请移除隐私信息。"
        if preview(self, "确认发送？", description, selection, button="确认发送") is None:
            return

        if cloud and (not owner.account_ready or owner.account_revision != revision):
            self.status.set_text("账户已改变，请重新核对后发送。")
            return

        def query():
            return files.request_selection(task, selection, approved=True, target=target, revision=revision)

        def review(answer):
            self.status.set_text("已收到建议，原文件未改动。")
            if cloud and owner.account_revision != revision:
                self.status.set_text("账户已改变，未保存结果。")
                return
            if expected and len(answer) <= 4000:
                self.note(suggestion=answer, expected=expected)
                return
            if preview(self, "核对建议 · " + task, "仅作为文字新建草稿，不会执行公式、宏或代签。",
                       answer, button="另建文字草稿") is not None:
                blocks = [{"style": "paragraph", "text": answer[n:n+2400]} for n in range(0, len(answer), 2400)]
                draft = self.library.create("docx", task + " · 选区建议", {"blocks": blocks})
                owner.reload_history()
                self.status.set_text("已在工作台创建「" + draft["title"] + "」。")
        self.run(query, review, "正在等待选区建议，关闭窗口可放弃接收结果。")
