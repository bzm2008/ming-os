"""Local notes, tasks and optional selection-only writing assistance."""
from datetime import datetime
import json
import sqlite3
import sys

import assistant
from journal import Conflict
from widgets import HERE, Gtk, GLib, Gio, box, column, button, clear, label, scroll, read_only


class Notebook:
    def __init__(self, window):
        self.window = window
        self.db = window.db
        self.current = None
        self.timer = self.child = None
        self.loading = True
        self.limit = 100
        self.search = Gtk.SearchEntry(placeholder_text="搜索便签和待办")
        self.search.connect("search-changed", self.filter_changed)
        self.filter = Gtk.DropDown.new_from_strings(["全部便签", "待办", "回收站"])
        self.filter.set_hexpand(True)
        self.filter.connect("notify::selected", self.filter_changed)
        self.results = column(gap=4)
        self.add = button("新建", self.new, "primary", tooltip_text="新建便签  Ctrl+N")
        left = column(self.search, box(self.filter, self.add), scroll(self.results), width_request=206)

        self.status = label("", "sub", hexpand=True)
        self.task = Gtk.CheckButton(label="待办")
        self.done = Gtk.CheckButton(label="已完成")
        self.task.connect("toggled", lambda node: self.toggle("task", node))
        self.done.connect("toggled", lambda node: self.toggle("done", node))
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, pixels_below_lines=5,
                                 left_margin=8, right_margin=8, top_margin=8, bottom_margin=8)
        self.buffer = self.text.get_buffer()
        self.buffer.set_enable_undo(True)
        self.buffer.connect("changed", self.edited)
        self.undo = button("撤销", self.revert, tooltip_text="撤销编辑  Ctrl+Z")
        self.ai = button("AI 整理", self.preview, tooltip_text="只整理选中的文字，发送前需确认")
        self.trash = button("移入回收站", self.archive)
        self.alarm = label("", "accent", visible=False, hexpand=True)
        self.schedule = button("设置提醒", self.set_reminder, visible=False)
        self.fork = button("另存副本", self.fork_copy, visible=False)
        self.hint = label("写下第一条便签，或勾选「待办」记录任务。", "sub", wrap=True)
        self.paper = column(box(self.task, self.done, self.status, self.fork), box(self.alarm, self.schedule),
                            Gtk.Separator(), self.hint, scroll(self.text), Gtk.Separator(),
                            box(self.undo, self.ai, Gtk.Box(hexpand=True), self.trash), css="paper")
        self.panel = column(visible=False)
        self.widget = box(left, self.paper, self.panel, gap=17)
        self.paper.set_hexpand(True)
        self.panel.set_hexpand(True)
        rows = self.db.search(limit=1)
        self.load(rows[0]["id"] if rows else None)

    def body(self):
        return self.buffer.get_text(*self.buffer.get_bounds(), True)

    def edited(self, *_):
        if self.loading:
            return
        self.hint.set_visible(not self.body())
        self.status.set_text("等待保存…")
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(500, self.autosave)

    def autosave(self):
        self.timer = None
        self.flush()
        return False

    def flush(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        text = self.body()
        if self.current is None and not text.strip():
            self.status.set_text("新便签")
            return True
        if self.current is not None and self.current["body"] == text:
            self.status.set_text("保存在本机")
            return True
        try:
            if self.current is None:
                self.current = self.db.create(text, task=self.task.get_active())
            else:
                self.current = self.db.change(self.current, body=text)
            self.status.set_text("已保存到本机")
            self.trash.set_sensitive(True)
            self.done.set_visible(bool(self.current["task"]))
            self.schedule.set_visible(True)
            self.refresh()
            return True
        except (sqlite3.Error, Conflict):
            self.save_error()
            return False

    def save_error(self):
        self.status.set_text("保存失败")
        self.fork.set_visible(True)
        self.window.notify("存储不可用或便签已更改。请另存副本或复制文字后重试。")

    def fork_copy(self):
        if self.body().strip():
            self.copy_note(self.body(), self.task.get_active())

    def copy_note(self, body, task=False):
        try:
            row = self.db.create(body, task=task)
        except (sqlite3.Error, ValueError):
            self.save_error()
            return
        self.cancel_ai()
        self.search.set_text("")
        self.filter.set_selected(0)
        self.load(row["id"])
        self.window.notify("已另存为新便签。可移入回收站，原文仍保留。")

    def revert(self):
        if self.buffer.get_can_undo():
            self.buffer.undo()
        else:
            self.window.notify("当前便签没有可撤销的编辑。")

    def load(self, key=None, task=False):
        self.loading = True
        self.current = row = self.db.fetch(key) if key is not None else None
        archived = bool(row and row["archived"])
        dated = bool(row and row["due"] is not None)
        self.task.set_active(bool(row["task"]) if row else task)
        self.done.set_active(bool(row and row["done"]))
        self.done.set_visible(self.task.get_active() and row is not None)
        self.task.set_sensitive(not archived and not dated)
        self.done.set_sensitive(not archived)
        self.status.set_text("回收站" if archived else "保存在本机" if row else "新便签")
        self.schedule.set_visible(row is not None and not archived)
        self.schedule.set_label("更改提醒" if dated else "设置提醒")
        self.alarm.set_visible(dated)
        if dated:
            self.alarm.set_text("日历提醒   " + datetime.fromtimestamp(row["due"]).strftime("%Y 年 %m 月 %d 日   %H:%M"))
        self.trash.set_label("恢复" if archived else "移入回收站")
        self.trash.set_sensitive(row is not None)
        self.text.set_editable(not archived)
        self.undo.set_sensitive(not archived)
        self.ai.set_sensitive(not archived)
        self.fork.set_visible(False)
        self.buffer.set_enable_undo(False)
        self.buffer.set_text(row["body"] if row else "")
        self.buffer.set_enable_undo(not archived)
        self.hint.set_visible(not self.body() and not archived)
        self.loading = False
        self.refresh()

    def open(self, key):
        if not self.panel.get_visible() and self.flush():
            self.load(key)

    def new(self):
        if self.panel.get_visible() or not self.flush():
            return
        self.search.set_text("")
        if self.filter.get_selected() == 2:
            self.filter.set_selected(0)
        self.load(task=self.filter.get_selected() == 1)
        self.text.grab_focus()

    def toggle(self, field, node):
        if self.loading:
            return
        if self.flush() and self.current:
            try:
                self.current = self.db.change(self.current, **{field: node.get_active()})
                self.done.set_visible(bool(self.current["task"]))
                self.refresh()
                return
            except (sqlite3.Error, Conflict):
                self.save_error()
        if self.current:
            self.loading = True
            node.set_active(bool(self.current[field]))
            self.loading = False

    def set_reminder(self):
        if self.flush() and self.current:
            self.window.navigate("calendar")
            self.window.pages["calendar"].schedule(self.current)

    def archive(self):
        if not self.flush() or not self.current:
            return
        try:
            row = self.db.change(self.current, archived=not self.current["archived"])
            self.load(row["id"])
            self.window.notify("已移入回收站，可随时恢复。" if row["archived"] else "已恢复。")
        except (sqlite3.Error, Conflict):
            self.save_error()

    def filter_changed(self, *_):
        self.limit = 100
        self.refresh()

    def refresh(self):
        group = ("all", "tasks", "trash")[self.filter.get_selected()]
        rows = self.db.search(group, self.search.get_text(), self.limit + 1)
        clear(self.results)
        if not rows:
            self.results.append(label("暂无匹配内容" if self.search.get_text() else "这里还没有内容", "sub"))
        for row in rows[:self.limit]:
            title = row["body"].strip().split("\n", 1)[0] or "空白便签"
            date = datetime.fromtimestamp(row["edited"] / 1e9).strftime("%m 月 %d 日")
            tag = ("已完成" if row["done"] else "待办") if row["task"] else "便签"
            if row["due"] is not None:
                date = datetime.fromtimestamp(row["due"]).strftime("%m/%d  %H:%M")
            entry = button("", lambda key=row["id"]: self.open(key), "entry")
            entry.set_child(column(label(title, "name", max_width_chars=15),
                                   label(f"{tag}   ·   {date}", "sub", max_width_chars=16), gap=3))
            if self.current and self.current["id"] == row["id"]:
                entry.add_css_class("selected")
            self.results.append(entry)
        if len(rows) > self.limit:
            self.results.append(button("显示更多", self.more))

    def more(self):
        self.limit += 100
        self.refresh()

    def cancel_ai(self):
        if self.child:
            child, self.child = self.child, None
            child.force_exit()
        self.panel.set_visible(False)
        self.paper.set_visible(True)
        self.results.set_sensitive(True)
        self.add.set_sensitive(True)
        clear(self.panel)

    def show(self, title, detail, content, action=None, back="取消"):
        clear(self.panel)
        self.paper.set_visible(False)
        self.panel.set_visible(True)
        self.results.set_sensitive(False)
        self.add.set_sensitive(False)
        for item in (label(title, "heading"), label(detail, "sub", wrap=True), content):
            self.panel.append(item)
        buttons = box(button(back, self.cancel_ai))
        if action:
            buttons.append(action)
        self.panel.append(buttons)

    def ai_error(self, message):
        self.show("暂时无法整理", message, label("便签仍可在本机编辑。", "sub", vexpand=True),
                  button("Ming 账户", lambda: self.window.run(["/usr/local/bin/ming-settings", "--page", "account"],
                                                              "设置")), "返回便签")

    def broker(self, mode, data, ready):
        flags = Gio.SubprocessFlags
        try:
            process = Gio.Subprocess.new([sys.executable, "-I", str(HERE / "assistant.py"), mode],
                                         flags.STDIN_PIPE | flags.STDOUT_PIPE | flags.STDERR_SILENCE)
        except GLib.Error:
            self.ai_error("无法启动 Ming 账户服务。")
            return
        self.child = process

        def finished(child, result):
            if self.child is not child:
                return
            self.child = None
            try:
                _, message, _ = child.communicate_utf8_finish(result)
                reply = json.loads(message)
                if "error" in reply:
                    self.ai_error(reply["error"])
                else:
                    ready(reply)
            except (GLib.Error, KeyError, TypeError, ValueError):
                self.ai_error("无法获取整理结果。")

        process.communicate_utf8_async(json.dumps(data, ensure_ascii=False), None, finished)

    def preview(self):
        bounds = self.buffer.get_selection_bounds()
        selection = self.buffer.get_text(*bounds, True) if bounds else ""
        try:
            confirmed = assistant.preview(selection)
        except ValueError as error:
            self.window.notify(str(error))
            return
        if not self.flush():
            return

        def ready(account):
            detail = (f"当前账户为 {account['username']}。只发送下方请求，可能消耗账户额度。"
                      "系统会添加请求编号并选择模型。")
            self.show("发送给 Scallion？", detail, read_only(confirmed),
                      button("确认联网发送", lambda: self.send(selection, confirmed, account["revision"]), "primary"))

        self.show("检查本机登录状态", "尚未发送便签。", Gtk.Spinner(spinning=True, vexpand=True))
        self.broker("account", {}, ready)

    def send(self, selection, confirmed, revision):
        def done(reply):
            answer = reply["answer"]
            compare = column(label("原文选段", "name"), read_only(selection),
                             label("整理结果", "name"), read_only(answer))
            self.show("核对整理结果", "保存后会新增一条便签，原文保持不变。", compare,
                      button("另存为新便签", lambda: self.copy_note(answer), "primary"), "放弃")

        self.show("正在整理", "停止等待会断开本机连接，已发送内容无法撤回。",
                  Gtk.Spinner(spinning=True, vexpand=True), back="停止等待")
        self.broker("send", {"confirmed": confirmed, "revision": revision}, done)
