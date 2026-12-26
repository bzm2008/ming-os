"""Calendar backed by the same tasks as the notebook."""
from datetime import date, datetime, timedelta
import sqlite3
import time

from journal import Conflict, local_time
from widgets import Gtk, GLib, box, column, button, label, clear, scroll


class Agenda:
    def __init__(self, window):
        self.window = window
        self.db = window.db
        self.calendar = Gtk.Calendar()
        self.clock = label("", "clock", hexpand=True)
        self.heading = label("", "heading", hexpand=True)
        self.entries = column()
        self.title = Gtk.Entry(placeholder_text="需要提醒的事", max_length=200)
        self.hour = Gtk.SpinButton.new_with_range(0, 23, 1)
        self.minute = Gtk.SpinButton.new_with_range(0, 59, 1)
        self.hour.set_numeric(True)
        self.minute.set_numeric(True)
        future = datetime.now() + timedelta(minutes=15)
        self.hour.set_value(future.hour)
        self.minute.set_value(future.minute)
        if future.date() != date.today():
            self.calendar.select_day(GLib.DateTime.new_from_unix_local(int(future.timestamp())))
        self.add = button("添加提醒", self.create, "primary")
        self.title.connect("activate", lambda *_: self.create())
        today = button("今天", lambda: self.calendar.select_day(GLib.DateTime.new_now_local()))
        self.widget = box(
            column(box(self.clock, today), self.calendar,
                   label("应用打开时会提醒你，关闭期间错过的提醒将在下次打开时补发。", "sub",
                         wrap=True, max_width_chars=23), css="paper", width_request=284),
            column(self.heading, self.title, box(self.hour, label("时"), self.minute, label("分"),
                                                 Gtk.Box(hexpand=True), self.add, gap=6),
                   Gtk.Separator(), scroll(self.entries), css="paper", hexpand=True), gap=14)
        for signal in ("day-selected", "next-month", "prev-month", "next-year", "prev-year"):
            self.calendar.connect(signal, self.refresh)
        self.refresh()

    def day(self):
        value = self.calendar.get_date()
        return date(value.get_year(), value.get_month(), value.get_day_of_month())

    def tick(self):
        self.clock.set_text(datetime.now().strftime("%H:%M:%S"))

    def refresh(self, *_):
        self.tick()
        day = self.day()
        self.heading.set_text(f"{day.month} 月 {day.day} 日    星期{'一二三四五六日'[day.weekday()]}")
        self.calendar.clear_marks()
        clear(self.entries)
        for row in self.db.month(day):
            when = datetime.fromtimestamp(row["due"])
            self.calendar.mark_day(when.day)
            if when.date() == day:
                check = Gtk.CheckButton(active=bool(row["done"]), tooltip_text="标记完成")
                check.connect("toggled", lambda node, item=row: self.change(item, done=node.get_active()))
                title = label(row["body"].strip().split("\n", 1)[0] or "空白提醒", "name", max_width_chars=19)
                state = "已完成" if row["done"] else "已到时间" if row["due"] <= time.time() else "待提醒"
                detail = label(f"{when:%H:%M}   ·   {state}", "sub")
                edit = button("", lambda key=row["id"]: self.window.open_note(key), "entry", hexpand=True)
                edit.set_child(column(title, detail, gap=2))
                remove = button("移除", lambda item=row: self.change(item, archived=True),
                                tooltip_text="移至便签回收站")
                self.entries.append(box(check, edit, remove, gap=5))
        if not self.entries.get_first_child():
            self.entries.append(label("这一天还没有提醒。", "sub"))

    def create(self):
        try:
            due = local_time(self.day(), self.hour.get_value_as_int(), self.minute.get_value_as_int())
            if due <= time.time():
                raise ValueError("请选择将来的日期和时间。")
            self.db.create(self.title.get_text().strip(), due=due)
        except ValueError as error:
            self.window.notify(str(error))
            return
        except sqlite3.Error:
            self.window.notify("无法保存，请检查本机存储空间。")
            return
        self.title.set_text("")
        self.refresh()
        self.window.notify("已添加到日历和便签待办。")

    def change(self, row, **values):
        try:
            self.db.change(row, **values)
            if values.get("archived"):
                self.window.notify("已移入便签回收站，可在那里恢复。")
        except (Conflict, sqlite3.Error):
            self.window.notify("未能修改这条提醒，请刷新后重试。")
        self.refresh()
