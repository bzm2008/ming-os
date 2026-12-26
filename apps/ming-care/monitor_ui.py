"""Short-lived sampling, application recovery and process details for Ming Monitor."""
from collections import deque
import os
import time

from gi.repository import Adw, GLib, Gio, Gtk, Gdk

import clients
import metrics
from storage import CareError
from ui import box, button, clear, column, icon, label, line, size


def percent(value):
    return "—" if value is None else f"{value}%"


class Monitor:
    def __init__(self, owner):
        self.owner = owner
        self.data = None
        self.usage = {}
        self.clients = []
        self.history = deque(maxlen=60)
        self.timer = None
        self.offset = 0
        self.waiting = {}
        self.network = (None, None)

    def pause(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def show(self, page):
        self.pause()
        self.offset = 0
        self.page = page
        ui = self.owner
        ui.metric_row()
        self.list = column(gap=0)
        self.stamp = label("", "secondary", hexpand=True)
        self.freeze = button("暂停", self.toggle)
        self.search = Gtk.SearchEntry(placeholder_text="进程名或 PID", width_request=180)
        self.search.connect("search-changed", self.filter)
        self.sort = Gtk.DropDown.new_from_strings(["内存优先", "CPU 优先", "PID 顺序"])
        self.sort.connect("notify::selected", self.filter)
        tools = box(self.stamp)
        if page == "processes":
            tools.append(self.search)
            tools.append(self.sort)
        tools.append(self.freeze)
        ui.body.append(tools)
        ui.body.append(self.list)
        self.sample()
        self.start()

    def running(self):
        surface = self.owner.get_surface()
        return self.owner.get_mapped() and not (surface and surface.get_state() & Gdk.ToplevelState.MINIMIZED)

    def start(self):
        self.pause()
        self.freeze.set_label("暂停")
        self.timer = GLib.timeout_add_seconds(5 if self.owner.light else 2, self.tick)

    def toggle(self):
        if self.timer:
            self.pause()
            self.freeze.set_label("继续")
        else:
            self.start()
            self.sample()

    def tick(self):
        if self.running() and not self.owner.get_visible_dialog():
            self.sample()
        return True

    def sample(self):
        fresh = metrics.sample(self.owner.home, self.page != "resources")
        cpu, down, up, self.usage = metrics.load(self.data, fresh)
        self.network = (down, up)
        self.data = fresh
        self.owner.readings(fresh, cpu)
        if cpu is not None:
            self.history.append((fresh.timestamp, cpu,
                metrics.percentage(fresh.memory - fresh.available, fresh.memory) or 0))
        self.clients = clients.windows() if self.page != "resources" else []
        self.render()

    def filter(self, *_):
        self.offset = 0
        self.render()

    def render(self):
        clear(self.list)
        if self.page == "windows":
            self.show_windows()
        elif self.page == "processes":
            self.show_processes()
        else:
            self.show_resources()

    def show_windows(self):
        visible = [(item, self.data.processes.get(item.pid)) for item in self.clients or []]
        visible = [(item, task) for item, task in visible if task and task.uid == os.getuid()]
        self.stamp.set_text(f"{len(visible)} 个其他窗口 · 每 {5 if self.owner.light else 2} 秒刷新")
        if not visible:
            title = "暂时无法读取桌面窗口" if self.clients is None else "没有发现其他可管理的窗口"
            self.list.append(line(title, "可在全部进程中查看当前运行的程序。",
                                  button("查看进程", lambda: self.owner.navigate("processes")),
                                  symbol="view-list-symbolic"))
        for item, task in sorted(visible, key=lambda pair: not pair[0].hung):
            title = (item.app or task.name)[:64]
            status = "窗口无响应" if item.hung else task.status
            if self.waiting.get(item.xid, 0) > time.monotonic():
                status = "继续等待"
            detail = f"{status} · PID {task.pid} · CPU {percent(self.usage.get(task.pid))} · {size(task.rss)}"
            self.list.append(line(title, detail, button("详情", lambda t=task, c=item: self.detail(t, c)),
                                  symbol="dialog-information-symbolic" if item.hung else "application-x-executable-symbolic"))
        self.list.append(label("仅当窗口管理器报告超时，才标记为无响应。进程忙碌或等待磁盘时，可以继续等待。", "secondary",
                               wrap=True, margin_top=17))

    def show_processes(self):
        query = self.search.get_text().casefold().strip()
        tasks = [task for task in self.data.processes.values() if not query or
                 query in task.name.casefold() or query in str(task.pid)]
        keys = (lambda t: (-t.rss, t.pid), lambda t: (-self.usage.get(t.pid, -1), -t.rss), lambda t: t.pid)
        tasks.sort(key=keys[self.sort.get_selected()])
        self.stamp.set_text(f"{len(tasks)} 个进程 · CPU 按整机计")
        def row(name, pid, state, cpu, ram, action=None):
            extra = action if action else Gtk.Box(width_request=68)
            cols = [label(name, "name" if action else None, hexpand=True)]
            for value, width in ((pid, 63), (state, 80), (cpu, 59), (ram, 96)):
                cols.append(label(value, "number", width_request=width))
            return box(*cols, extra, css="tableline" if action else "gridhead", gap=8)
        self.list.append(row("进程名称", "PID", "状态", "CPU", "常驻内存"))
        self.offset = min(self.offset, max(0, (len(tasks)-1) // 12 * 12))
        for task in tasks[self.offset:self.offset+12]:
            action = button("详情", lambda t=task: self.detail(t))
            action.set_size_request(68, -1)
            self.list.append(row(task.name, str(task.pid), task.status, percent(self.usage.get(task.pid)),
                                 size(task.rss), action))
        if not tasks:
            self.list.append(label("没有匹配的进程", "secondary", margin_top=18))
        if len(tasks) > 12:
            def change(count):
                self.offset += count
                self.render()
                self.owner.scroll.get_vadjustment().set_value(0)
            back, next_page = button("上一页", lambda: change(-12)), button("下一页", lambda: change(12))
            back.set_sensitive(self.offset > 0)
            next_page.set_sensitive(self.offset + 12 < len(tasks))
            self.list.append(box(back, label(f"第 {self.offset//12+1} 页，共 {(len(tasks)+11)//12} 页", "secondary",
                                            hexpand=True), next_page, margin_top=12))

    def detail(self, task, client=None):
        share = self.usage.get(task.pid)
        own = task.uid == os.getuid()
        if not client and own:
            matches = [c for c in self.clients or [] if c.pid == task.pid]
            if len(matches) == 1:
                client = matches[0]
        body = (f"PID {task.pid} · {task.status} · {'当前用户' if own else '其他账户或系统'}\n"
                f"CPU {percent(share)} · 常驻内存 {size(task.rss)}")
        allowed = client and client.closable and own and task.pid not in (1, os.getpid(), os.getppid())
        if client and client.hung:
            body += "\n\n窗口未及时响应桌面请求。应用可能正在处理大量数据，可以先等待 30 秒。"
        if not allowed:
            body += "\n\n仅可关闭当前用户支持正常退出的单个应用窗口。多个窗口请到应用窗口页选择。"
        dialog = Adw.AlertDialog(heading=task.name, body=body)
        dialog.add_response("wait", "继续等待" if client else "返回")
        dialog.add_response("ai", "AI 解释")
        if allowed:
            dialog.add_response("close", "请求关闭")
            if clients.desktop_file(client):
                dialog.add_response("reopen", "关闭后重开")
        dialog.set_default_response("wait")
        dialog.set_close_response("wait")
        def response(_, answer):
            if answer == "ai":
                self.owner.explain(task, share)
            elif answer == "wait" and client and client.hung:
                self.waiting[client.xid] = time.monotonic() + 30
                self.owner.notify("继续等待 30 秒，不会自动关闭应用。")
            elif answer in ("close", "reopen") and allowed:
                again = answer == "reopen"
                self.owner.confirm("关闭此窗口后重新打开应用？" if again else "请求关闭此窗口？",
                    f"{client.app or task.name} · PID {task.pid}\n\n请先保存工作。应用可以提示保存或取消关闭。"
                    + ("仅在窗口关闭后重新启动应用，不会恢复未保存的内容。" if again else "不会强制终止进程。"),
                    "关闭后重开" if again else "请求关闭", lambda: self.close(client, task, again), True)
        dialog.connect("response", response)
        dialog.present(self.owner)

    def close(self, item, task, again):
        try:
            clients.request_close(item, task)
        except CareError as error:
            self.owner.notify(str(error))
            return
        self.owner.notify("已请求正常关闭，请留意应用的保存提示。")
        end = time.monotonic() + 15
        def verify():
            if self.owner.closed:
                return False
            current = clients.windows()
            if current is None:
                self.owner.notify("无法确认关闭结果，已停止等待。")
            elif any(c.xid == item.xid for c in current):
                if time.monotonic() < end:
                    return True
                self.owner.notify("窗口仍在运行，未强制退出。")
            elif again:
                path = clients.desktop_file(item)
                try:
                    info = Gio.DesktopAppInfo.new_from_filename(path) if path else None
                    if not info or not info.launch([], None):
                        raise CareError("应用入口不可用。")
                    self.owner.notify("已发送重新打开应用的请求。")
                except (CareError, GLib.Error):
                    self.owner.notify("原窗口已关闭，无法重新打开应用。")
            else:
                self.owner.notify("已确认窗口关闭。")
            return False
        GLib.timeout_add(750, verify)

    def show_resources(self):
        elapsed = int(self.history[-1][0] - self.history[0][0]) if self.history else 0
        self.stamp.set_text(f"最近 {elapsed} 秒 · 最多保留 60 次采样，退出即清除")
        self.list.append(box(label("CPU", "accent"), label("内存", "warning"),
                             label("0 – 100%", "secondary"), gap=18))
        graph = Gtk.DrawingArea(content_height=145, hexpand=True, margin_top=6, margin_bottom=8)
        graph.set_draw_func(self.draw)
        self.list.append(graph)
        self.list.append(line("网络速率", f"下载 {size(self.network[0])}/s · 上传 {size(self.network[1])}/s",
                              symbol="network-wired-symbolic"))
        self.list.append(line("物理内存", f"可用 {size(self.data.available)} / {size(self.data.memory)}"
                              f" · 交换空间已用 {size(self.data.swap)}", symbol="computer-symbolic"))
        self.list.append(line("个人磁盘", f"可用 {size(self.data.free)} / {size(self.data.disk)}",
                              self.owner.link("查看缓存", "ming-care", "--page", "cleanup"),
                              symbol="drive-harddisk-symbolic"))

    def draw(self, _, context, width, height):
        context.set_source_rgb(0.94, 0.97, 0.96)
        context.paint()
        context.set_line_width(1)
        context.set_source_rgb(0.85, 0.92, 0.89)
        for i in range(1, 5):
            context.move_to(0, height * i / 5)
            context.line_to(width, height * i / 5)
        context.stroke()
        if len(self.history) < 2:
            return
        start, end = self.history[0][0], self.history[-1][0]
        for index, color in ((1, (0.02, 0.55, 0.42)), (2, (0.78, 0.47, 0.12))):
            context.set_source_rgb(*color)
            context.set_line_width(2.5)
            for entry in self.history:
                x = (entry[0] - start) * width / max(end-start, 0.01)
                y = height - 3 - entry[index] * (height - 6) / 100
                context.line_to(x, y)
            context.stroke()
