#!/usr/bin/python3
import json
from pathlib import Path
import sys
import tempfile
import time

from workbench import ui
from workbench.core import KINDS, Library, as_text, blank
from workbench.sca import decide as decide_sc
import gi
gi.require_version("Gdk", "3.0")
from gi.repository import Gio, GLib, Gtk, Gdk

OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)
ctx = GLib.MainContext.default()
report = []

def pump():
    for _ in range(120):
        if not ctx.pending():
            break
        ctx.iteration(False)

def wait_for(check):
    limit = time.monotonic() + 8
    while time.monotonic() < limit:
        pump()
        if check():
            return
        time.sleep(.025)
    raise AssertionError("Timed out waiting for GTK")

def screenshot(widget, name):
    wait_for(lambda: widget.get_window() and widget.get_mapped() and widget.get_allocated_width() > 400)
    # Wait for GTK layout and paint events to finish before reading its own test window.
    until = time.monotonic() + .3
    while time.monotonic() < until:
        pump()
        time.sleep(.03)
    w = widget.get_window()
    image = Gdk.pixbuf_get_from_window(w, 0, 0, w.get_width(), w.get_height())
    assert image is not None and image.get_width() > 400
    image.savev(str(OUT / name), "png", [], [])
    print(name, image.get_width(), image.get_height())

def all_widgets(widget):
    yield widget
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            yield from all_widgets(child)

def click(win, title):
    matches = [x for x in all_widgets(win) if isinstance(x, Gtk.Button)
               and x.get_label() == title and x.get_sensitive()]
    assert matches, title
    matches[0].clicked()
    pump()

def check_size(w, width, height):
    assert w.get_allocated_width() <= width, (w.get_allocated_width(), width)
    assert w.get_allocated_height() <= height, (w.get_allocated_height(), height)
    items = [w.send_button, w.chat, w.query, *w.new_buttons.values()]
    if w.content.get_child_by_name("edit") is not None:
        items.append(w.editor_title)
    for item in items:
        if item.get_mapped():
            x, y = item.translate_coordinates(w, 0, 0)
            assert 0 <= x < x + item.get_allocated_width() <= width, (item, x)
            assert 0 <= y < y + item.get_allocated_height() <= height, (item, y)


def open_window(app, lib):
    w = ui.Workbench(app, lib)
    w.show_all()
    w.present()
    wait_for(w.get_mapped)
    return w

def transport(method, route, params):
    assert method == "POST" and route == "/v1/chat/completions"
    user = json.loads(params["messages"][-1]["content"])
    prompt = user["request"]
    if "怎么" in prompt:
        decision = {"action":"reply","reply":"可以先列出目的、进度、风险和下一步。我不会为这条提问新建文件。"}
    elif "修改" in prompt:
        deck = user["attached_draft"]["data"]
        deck["slides"][2]["bullets"] = ["周五前发出测试包", "每项验收指定负责人"]
        decision = {"action":"propose","title":"本周项目汇报","data":deck,
                    "reply":"建议调整第 3 页：补上交付时间和验收负责人。"}
    else:
        decision = {"action":"create","kind":"pptx","title":"本周项目汇报","reply":"已整理为 6 页项目汇报。",
                    "data":{"slides":[{"title":t,"bullets":lines} for t,lines in [
                        ("本周项目汇报", ["Ming OS 文档工作台","云端演示资料"]),
                        ("项目目标", ["让新建、历史和对话在同一个窗口完成"]),
                        ("本周进度", ["四类文档已可导出","下周安排目标机检查"]),
                        ("当前风险", ["真实账号链路待验收"]),
                        ("验收分工", ["验证文件、对话和跨应用交接"]),
                        ("下一步", ["收集试装反馈，改进编辑体验"]),
                    ]]}}
    return {"choices":[{"message":{"content":json.dumps(decision,ensure_ascii=False)}}]}

ui.desktop_ai_target = lambda: "模拟服务"
ui.decide = lambda text, context, history: decide_sc(text, context, history, transport=transport)
# The audit never launches an installed Office suite, including desktopeditors.
original_which = ui.shutil.which
ui.shutil.which = lambda name: None if name == "desktopeditors" else original_which(name)

app = Gtk.Application(application_id="cn.scahub.Papyrus.GuiAudit", flags=Gio.ApplicationFlags.NON_UNIQUE)
assert app.register(None)
with tempfile.TemporaryDirectory(prefix="papyrus-samples-") as root:
    lib = Library(Path(root) / "buttons")
    w = open_window(app, lib)
    w.resize(960, 670)
    assert w.library_views.get_visible_child_name() == "empty"
    screenshot(w, "papyrus-empty-compact.png")
    check_size(w, 1024, 768)
    for kind, display in KINDS.items():
        w.new_buttons[kind].clicked()
        pump()
        assert w.record["kind"] == kind and w.content.get_visible_child_name() == "edit"
        assert w.draft_views.get_visible_child_name() == "draft" and not w.attach.get_active()
        assert ui.get_text(w.editor) == as_text(kind, blank(kind))
        w.template_button.clicked()
        assert w.dirty() and not w.template_button.get_sensitive()
        assert ui.get_text(w.editor) == ui.TEMPLATES[kind]
        w.draft_views.set_visible_child_name("preview")
        assert lib.get(w.record["id"])["revision"] == 1
        assert w.preview.get_children()
        if kind == "docx":
            screenshot(w, "papyrus-preview-compact.png")
            check_size(w, 1024, 768)
        w.draft_views.set_visible_child_name("draft")
        click(w, "保存草稿")
        assert w.draft_views.get_visible_child_name() == "draft" and not w.dirty()
        assert lib.get(w.record["id"])["revision"] == 2
        assert not w.history and not w.attach.get_active()
        click(w, "首页")
    assert len(lib.list()) == 4
    screenshot(w, "papyrus-compact.png")
    check_size(w, 1024, 768)
    report.append("四个新建按钮分别创建正确类型")
    w.destroy()
    pump()

    lib = Library(Path(root) / "visual")
    for kind, title, draft in [
        ("docx","初次体验会议纪要",{"blocks":[{"style":"heading","text":"本周任务"},{"style":"paragraph","text":"完成工作台试装并收集体验反馈。"}]}),
        ("pptx","Ming OS 体验分享",{"slides":[{"title":"体验分享","bullets":["界面设计","演示脚本"]}]}),
        ("pdf","工作坊活动通知",{"blocks":[{"style":"paragraph","text":"预计周五举办体验活动。"}]}),
    ]:
        lib.create(kind,title,draft)
    xlsx = lib.create("xlsx","工作坊预算表",{"columns":["项目","金额（元）","备注"],
        "rows":[["场地",480,"半天"],["资料",72,"24 份"],["茶水",120,"预估"]],"totals":[1]})
    w = open_window(app, lib)
    assert w.chat_panel.get_parent() == w.home_chat
    assert len(w.documents.get_children()) == 4
    screenshot(w, "papyrus-home.png")
    check_size(w, 1280, 800)
    w.filters["docx"].clicked()
    assert len(w.documents.get_children()) == 1
    w.query.set_text("预算")
    w.reload_history()
    assert w.library_views.get_visible_child_name() == "empty"
    w.filters[None].clicked()
    assert len(w.documents.get_children()) == 1
    w.query.set_text("")
    w.reload_history()
    report.append("历史按标题筛选并可恢复全量")
    w.chat.set_text("怎么规划一个项目汇报 PPT？")
    click(w, "发送")
    wait_for(lambda: not w.waiting)
    assert len(lib.list()) == 4 and "不会" in ui.get_text(w.transcript)
    screenshot(w,"01-首页和历史.png")

    w.chat.set_text("帮我生成一份 6 页的项目汇报 PPT")
    click(w,"发送")
    wait_for(lambda: not w.waiting)
    assert w.record["kind"] == "pptx" and len(w.record["data"]["slides"]) == 6
    assert w.chat_panel.get_parent() == w.right_chat
    assert w.manual_btn.get_label() == "用 Impress 编辑"
    assert len(lib.list()) == 5
    deck_id = w.record["id"]
    screenshot(w,"02-对话生成PPT.png")
    adjustment = w.transcript_scroll.get_vadjustment()
    assert abs(adjustment.get_value() - (adjustment.get_upper() - adjustment.get_page_size())) < 1
    report.append("普通问题不建文件；明确指令新建且自动打开六页演示草稿")

    w.attach.set_active(True)
    w.chat.set_text("修改第 3 页，补充交付时间和负责人")
    click(w, "发送")
    wait_for(lambda: not w.waiting)
    assert not w.attach.get_active()
    assert lib.get(deck_id)["revision"] == 1
    assert len(lib.proposals(deck_id)) == 1
    nested = []
    def respond_to_review():
        d = next((x for x in Gtk.Window.list_toplevels()
                  if x.get_mapped() and (x.get_title() or "").startswith("审阅修改建议")),None)
        if d is None:
            return GLib.SOURCE_CONTINUE
        try:
            screenshot(d,"03-原稿与修改建议.png")
            panes = [x for x in all_widgets(d) if isinstance(x, Gtk.ScrolledWindow)]
            assert len(panes) == 2 and all(x.get_allocated_height() > 260 for x in panes)
            nested.append("captured")
        finally:
            d.response(Gtk.ResponseType.ACCEPT)
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(300,respond_to_review)
    click(w,"审阅修改建议…")
    assert nested and lib.get(deck_id)["revision"] == 2
    assert "交付" in ui.get_text(w.transcript)
    report.append("修改先产生待审批建议并保持原稿；GUI 确认后更新到版本 2")

    click(w,"首页")
    w.query.set_text("预算")
    w.reload_history()
    click(w,"打开")
    assert w.record["id"] == xlsx["id"]
    assert w.manual_btn.get_label() == "用 Calc 编辑"
    screenshot(w,"04-编辑Excel草稿.png")
    w.editor_title.set_text("更新后的预算表")
    click(w,"保存草稿")
    assert lib.get(xlsx["id"])["title"] == "更新后的预算表"
    from openpyxl import load_workbook
    handoffs = []
    audit_which, original_open = ui.shutil.which, ui.launch
    ui.shutil.which = lambda name: "/usr/bin/libreoffice" if name == "libreoffice" else audit_which(name)
    ui.launch = lambda library, path: handoffs.append((path, path.suffix[1:]))
    try:
        click(w, "用 Calc 编辑")
        wait_for(lambda: not w.office_waiting)
        assert len(handoffs) == 1 and handoffs[0][1] == "xlsx"
        office_file = handoffs[0][0]
        book = load_workbook(office_file)
        book.active["B2"] = 730
        book.save(office_file)
        click(w, "继续 Calc 编辑")
        wait_for(lambda: not w.office_waiting)
        assert len(handoffs) == 2 and handoffs[1][0] == office_file
        assert load_workbook(office_file).active["B2"].value == 730
        assert lib.get(xlsx["id"])["data"]["rows"][0][1] == 480
        screenshot(w,"06-编辑副本和AI草稿.png")
    finally:
        ui.shutil.which, ui.launch = audit_which, original_open
    report.append("GTK 按钮通过：创建真实 XLSX 办公副本、重新打开同一份；副本改动不覆盖 AI 草稿（应用启动替身）")
    # Exercise the GUI export button with a scripted file dialog, never touch user's files.
    class SaveDialog:
        def set_current_name(self, name): assert name.endswith(".xlsx")
        def run(self): return Gtk.ResponseType.ACCEPT
        def get_filename(self): return str(Path(root) / "预算测试.xlsx")
        def destroy(self): pass
    original_new, original_popup = Gtk.FileChooserNative.new, ui.popup
    export_seen = []
    Gtk.FileChooserNative.new = lambda *_: SaveDialog()
    ui.popup = lambda parent,title,detail,question=False: export_seen.append(title)
    try:
        click(w,"导出文件…")
        wait_for(lambda: export_seen == ["导出完成"])
        from openpyxl import load_workbook
        sheet = load_workbook(Path(root) / "预算测试.xlsx").active
        assert sheet["B5"].value == "=SUM(B2:B4)"
    finally:
        Gtk.FileChooserNative.new, ui.popup = original_new, original_popup
    report.append("Excel 草稿可以改名并保存；点击导出生成真实 XLSX，回读合计公式通过（仅文件选择器用测试替身）")
    click(w, "首页")
    exported = Path(root) / "预算测试.xlsx"
    before, count = exported.read_bytes(), len(lib.list())

    class OpenDialog:
        def set_local_only(self, value): assert value
        def add_filter(self, value): assert value.get_name().startswith("DOCX")
        def run(self): return Gtk.ResponseType.ACCEPT
        def get_filename(self): return str(exported)
        def destroy(self): pass

    answers = []
    def review_import():
        dialog = next((x for x in Gtk.Window.list_toplevels()
                       if x.get_mapped() and x.get_title() == "预览导入内容"), None)
        if dialog is None:
            return GLib.SOURCE_CONTINUE
        try:
            preview = next(x for x in all_widgets(dialog) if isinstance(x, Gtk.TextView))
            answers.append(ui.get_text(preview))
        finally:
            dialog.response(response)
        return GLib.SOURCE_REMOVE

    Gtk.FileChooserNative.new = lambda *_: OpenDialog()
    ui.popup = lambda parent, title, detail, question=False: answers.append(f"{title} {detail}")
    try:
        for response in (Gtk.ResponseType.CANCEL, Gtk.ResponseType.ACCEPT):
            assert len(lib.list()) == count
            previous = len(answers)
            GLib.timeout_add(100, review_import)
            w.import_btn.clicked()
            wait_for(lambda: len(answers) > previous)
            assert "场地" in answers[-1] and "480" in answers[-1]
        assert len(lib.list()) == count + 1 and w.record["id"] != xlsx["id"]
        assert w.record["data"] == xlsx["data"] and not w.attach.get_active()
        assert exported.read_bytes() == before
    finally:
        Gtk.FileChooserNative.new, ui.popup = original_new, original_popup
    report.append("Excel 导入预览取消后不写入，确认后只新建本地草稿，原文件不变")
    w.destroy()
    pump()

    ui.request = lambda method,route,**kwargs: {"loggedIn": True, "username": "云端测试账号"}
    account = ui.AccountWindow(app)
    account.show_all()
    account.present()
    wait_for(lambda: "云端测试账号" in account.status.get_text())
    assert not account.login.get_sensitive() and account.logout.get_sensitive()
    screenshot(account,"05-Scallion账户（模拟）.png")
    account.destroy()
    report.append("Scallion 登录状态显示正确（模拟账号响应，无真实登录）")
for result in report:
    print("PASS:",result)
