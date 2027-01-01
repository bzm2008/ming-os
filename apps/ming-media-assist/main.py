#!/usr/bin/python3 -I
"""Native local SRT editor and explicit, one-shot Ming account actions."""
import importlib.util
import argparse
import json
from pathlib import Path
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cloud
import media_assist as media


def box(*widgets, gap=10, vertical=False, **kwargs):
    widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                     spacing=gap, **kwargs)
    for child in widgets:
        widget.append(child)
    return widget


def label(text, css=None, **kwargs):
    widget = Gtk.Label(label=text, xalign=0, **kwargs)
    if css:
        widget.add_css_class(css)
    return widget


def button(title, action, css=None):
    widget = Gtk.Button(label=title)
    widget.connect("clicked", lambda *_: action())
    if css:
        widget.add_css_class(css)
    return widget


def contents(buffer):
    return buffer.get_text(*buffer.get_bounds(), True)


def preview_text(text, height=120):
    view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                        left_margin=10, right_margin=10, top_margin=8, bottom_margin=8)
    view.get_buffer().set_text(text)
    return Gtk.ScrolledWindow(child=view, min_content_height=height, has_frame=True,
                              hscrollbar_policy=Gtk.PolicyType.NEVER)


def broker(kind, cancel, data=None):
    response = media.run([sys.executable, "-I", str(HERE / "cloud.py"), kind], cancel, data=data, timeout=105)
    result = json.loads(response)
    if "error" in result:
        raise media.MediaError(result["error"])
    return result


def play(audio, cancel):
    media.run(["/usr/bin/ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-f", "wav",
               "-i", "pipe:0"], cancel, data=audio, timeout=40)


def task(work, done):
    stop = threading.Event()

    def worker():
        try:
            result = work(stop)
        except media.MediaError as error:
            GLib.idle_add(done, None, str(error))
        except FileExistsError:
            GLib.idle_add(done, None, "同名文件已存在，请换一个文件名。")
        except Exception:
            GLib.idle_add(done, None, "操作未完成，请检查本地文件、媒体格式及系统组件。")
        else:
            GLib.idle_add(done, result, None)

    # Closing the last window still lets the worker reap any cancelled child.
    threading.Thread(target=worker, daemon=False).start()
    return stop


STYLE = """
.media-body { padding: 4px 22px 14px; }
.clip { border-radius: 16px; padding: 18px 20px 15px;
        background-image: linear-gradient(120deg, #143848, #185251 74%, #206457); color: #f4fffc; }
.clip .range { color: #a5f4d7; font-variant-numeric: tabular-nums; font-weight: bold; }
.clip .overline { color: #c1e1df; }
.media-editor { font-size: 15px; }
.media-status { font-size: 13px; }
button.transcribe { background: #14745d; color: white; font-weight: bold; }
button.transcribe:hover { background: #0e654f; }
"""


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="字幕与摘要", icon_name="ming-media-assist", default_width=900, default_height=635)
        self.source = self.job = self.poll = None
        self.closed = False
        self.saved = {"srt": "", "notes": ""}
        provider = Gtk.CssProvider()
        provider.load_from_data(STYLE.encode())
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        header = Adw.HeaderBar(title_widget=Adw.WindowTitle(title="字幕与摘要", subtitle="媒体助手"))
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        self.open_button = button("打开文件…", lambda: self.chooser(False))
        header.pack_start(self.open_button)
        self.user = label("Ming 账户", max_width_chars=12, ellipsize=Pango.EllipsizeMode.END)
        account = Gtk.Button(child=box(Gtk.Image(icon_name="avatar-default-symbolic"), self.user, gap=6))
        account.set_tooltip_text("在系统设置中管理 Ming 账户、额度和授权")
        account.connect("clicked", self.settings)
        header.pack_end(account)

        self.filename = label("打开音视频，选择要转写的片段", "title-3", hexpand=True,
                              ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.bounds = label("也可以直接编辑 SRT 字幕", "overline")
        self.range = label("", "range")
        self.track = Gtk.DrawingArea(content_height=32, hexpand=True)
        self.track.set_draw_func(self.timeline)
        click = Gtk.GestureClick()
        click.connect("pressed", self.jump)
        self.track.add_controller(click)
        self.track.set_tooltip_text("点击时间轴选择起点")
        banner = box(box(self.filename, self.range), self.track, self.bounds, vertical=True, gap=6)
        banner.add_css_class("clip")
        self.start, self.end = self.seconds("起点", 0), self.seconds("终点", 5)
        self.forward = button("下一段", self.advance)
        self.audition = button("本地试听", lambda: self.audio(False))
        self.transcribe = button("云端转写…", lambda: self.audio(True), "transcribe")
        controls = box(label("起点（秒）"), self.start, label("至"), self.end, self.forward,
                       Gtk.Box(hexpand=True), self.audition, self.transcribe, gap=8)
        self.pages = Gtk.Stack(hexpand=True, vexpand=True)
        self.views = {}
        for name, title in [("srt", "字幕  ·  SRT"), ("notes", "章节与摘要")]:
            view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=16, right_margin=16,
                                top_margin=14, bottom_margin=14, pixels_below_lines=4)
            view.add_css_class("media-editor")
            view.update_property([Gtk.AccessibleProperty.LABEL], [title])
            view.get_buffer().set_enable_undo(True)
            view.get_buffer().set_max_undo_levels(80)
            view.get_buffer().connect("changed", self.refresh_editor)
            view.get_buffer().connect("notify::can-undo", self.refresh_editor)
            self.views[name] = view
            scrolled = Gtk.ScrolledWindow(child=view, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                          min_content_height=120)
            scrolled.add_css_class("card")
            self.pages.add_titled(scrolled, name, title)
        self.insert = button("插入时间码", self.insert_cue)
        self.summarize = button("云端整理选中字幕…", self.summary)
        self.summarize.set_tooltip_text("根据选中的时间码和字幕生成章节与摘要")
        switch = Gtk.StackSwitcher(stack=self.pages)
        toolbar = box(switch, Gtk.Box(hexpand=True), self.insert, self.summarize, gap=8)
        self.undo = button("撤销", lambda: self.buffer().undo())
        self.save = button("另存字幕…", lambda: self.chooser(True), "suggested-action")
        self.count = label("", "dim-label", hexpand=True)
        actions = box(self.count, self.undo, self.save)
        self.editor = box(controls, toolbar, self.pages, actions, vertical=True, gap=13, vexpand=True)
        self.spinner = Gtk.Spinner()
        self.status = label("本地编辑无需登录。云端处理前会显示发送内容并请求确认。", "media-status",
                            hexpand=True, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        self.cancel_button = button("取消", self.cancel)
        self.cancel_button.set_visible(False)
        footer = box(self.spinner, self.status, self.cancel_button, height_request=36, gap=6)
        body = box(banner, self.editor, footer, vertical=True, gap=13)
        body.add_css_class("media-body")
        layout = Adw.ToolbarView()
        layout.add_top_bar(header)
        layout.set_content(body)
        self.set_content(layout)
        self.pages.connect("notify::visible-child-name", self.refresh_editor)
        self.connect("close-request", self.closing)
        self.connect("notify::is-active", lambda *_: self.refresh_account() if self.is_active() else None)
        self.timer = GLib.timeout_add_seconds(15, self.refresh_account)
        self.changed()
        self.refresh_editor()

    def settings(self, *_):
        try:
            Gio.Subprocess.new(["/usr/local/bin/ming-settings", "--page", "account"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.status.set_text("请从系统设置打开 Ming 账户。")

    def refresh_account(self):
        if self.closed:
            return GLib.SOURCE_REMOVE
        if self.poll is None and self.is_active() and not self.job:
            def done(result, error):
                self.poll = None
                if not self.closed:
                    self.user.set_text("Ming 账户" if error else result["username"])
            self.poll = task(lambda stop: broker("account", stop), done)
        return GLib.SOURCE_CONTINUE

    def seconds(self, name, initial):
        spin = Gtk.SpinButton.new_with_range(0, media.MAX_DURATION / 1000, .1)
        spin.set_digits(3)
        spin.set_value(initial)
        spin.set_numeric(True)
        spin.set_width_chars(9)
        spin.update_property([Gtk.AccessibleProperty.LABEL], [name + "（秒）"])
        spin.connect("value-changed", self.changed)
        return spin

    def interval(self):
        return round(self.start.get_value() * 1000), round(self.end.get_value() * 1000)

    def changed(self, *_):
        start, end = self.interval()
        valid = 0 < end - start <= media.MAX_CLIP and self.source is not None
        self.range.set_text(f"{(end-start)/1000:.3f} 秒" if end > start else "请调整时间")
        self.audition.set_sensitive(valid)
        self.transcribe.set_sensitive(valid)
        self.forward.set_sensitive(self.source is not None and start < end < self.source.end)
        self.insert.set_sensitive(start < end)
        self.track.queue_draw()

    def timeline(self, _, ctx, width, height):
        start, end = self.interval()
        lo, hi = (self.source.start, self.source.end) if self.source else (0, max(end, start, 30_000))
        def xpos(ms):
            return 4 + (width - 8) * (ms - lo) / (hi - lo)
        x, y = xpos(start), xpos(end)
        ctx.set_source_rgba(.89, .99, .97, .16)
        ctx.rectangle(4, 5, width - 8, height - 10)
        ctx.fill()
        if x < y:
            ctx.set_source_rgba(.43, .98, .79, .44)
            ctx.rectangle(x, 5, y - x, height - 10)
            ctx.fill()
        for i in range(101):
            h = 13 if i % 10 == 0 else 7 if i % 5 == 0 else 3
            ctx.set_source_rgba(.91, 1, .98, .55)
            ctx.rectangle(round(4 + (width - 8) * i / 100), height / 2 - h / 2, 1, h)
            ctx.fill()
        ctx.set_source_rgb(.66, 1, .86)
        for pos in (x, y):
            ctx.rectangle(pos - 2, 1, 4, height - 2)
            ctx.fill()

    def set_segment(self, start):
        start = min(start, self.source.end - 1)
        self.start.set_value(start / 1000)
        self.end.set_value(min(start + media.MAX_CLIP, self.source.end) / 1000)

    def jump(self, _, __, x, y):
        if self.source:
            pct = min(1, max(0, (x - 4) / max(1, self.track.get_width() - 8)))
            self.set_segment(self.source.start + round(pct * (self.source.end - self.source.start)))

    def advance(self):
        self.set_segment(self.interval()[1])

    def page(self):
        return self.pages.get_visible_child_name()

    def buffer(self, page=None):
        return self.views[page or self.page()].get_buffer()

    def refresh_editor(self, *_):
        buf = self.buffer()
        captions = self.page() == "srt"
        self.insert.set_visible(captions)
        self.summarize.set_visible(captions)
        self.save.set_label("另存字幕…" if captions else "另存文本…")
        self.undo.set_sensitive(buf.get_can_undo())
        count = buf.get_char_count()
        self.save.set_sensitive(count > 0)
        self.summarize.set_sensitive(count > 0)
        self.count.set_text(f"{count} 字符  ·  UTF-8" if count else
                            "插入时间码后输入字幕，或打开本地 SRT 文件。" if captions else "可手写笔记，或回到字幕页选取文字生成。")

    def work(self, message, operation, ready, cancellable=True):
        if self.job or self.closed:
            return
        self.editor.set_sensitive(False)
        self.open_button.set_sensitive(False)
        self.spinner.start()
        self.cancel_button.set_visible(cancellable)
        self.status.set_text(message)

        def done(result, error):
            if stop.is_set() or self.closed:
                return
            self.idle()
            if error:
                self.status.set_text(error)
            else:
                self.status.set_text("操作已完成。")
                ready(result)

        stop = self.job = task(operation, done)

    def idle(self):
        self.job = None
        self.editor.set_sensitive(True)
        self.open_button.set_sensitive(True)
        self.spinner.stop()
        self.cancel_button.set_visible(False)

    def cancel(self):
        if self.job:
            self.job.set()
            self.idle()
            self.status.set_text("已取消。已发出的请求无法撤回，结果将被忽略。")

    def dialog(self, title, body, action, accept, child=None, cleanup=None, destructive=False):
        dialog = Adw.AlertDialog(heading=title, body=body)
        dialog.set_body_use_markup(False)
        if child:
            dialog.set_extra_child(child)
        dialog.add_response("cancel", "取消")
        dialog.add_response("accept", action)
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        dialog.set_response_appearance("accept", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                       else Adw.ResponseAppearance.SUGGESTED)

        def response(_, choice):
            if cleanup:
                cleanup()
            if choice == "accept" and not self.closed:
                accept()

        dialog.connect("response", response)
        dialog.present(self)

    def dirty(self):
        return any(contents(self.buffer(name)) != self.saved[name] for name in self.views)

    def finish(self):
        self.closed = True
        for event in (self.job, self.poll):
            if event:
                event.set()
        GLib.source_remove(self.timer)
        self.destroy()

    def closing(self, *_):
        if self.dirty():
            self.dialog("放弃未保存的编辑？", "可先取消，分别另存字幕和章节摘要。", "放弃并关闭",
                        self.finish, destructive=True)
        else:
            self.finish()
        return True

    def chooser(self, saving):
        page = self.page()
        suffix = ".srt" if page == "srt" else ".txt"
        chooser = Gtk.FileChooserNative.new("另存新文件" if saving else "打开本地音视频或 SRT", self,
                                            Gtk.FileChooserAction.SAVE if saving else Gtk.FileChooserAction.OPEN,
                                            "保存" if saving else "打开", "取消")
        if saving:
            name = self.source.path.stem if self.source else "字幕" if page == "srt" else "章节与摘要"
            chooser.set_current_name(name + suffix)

        def chosen(dialog, response):
            file = dialog.get_file()
            dialog.destroy()
            if response != Gtk.ResponseType.ACCEPT or not file:
                return
            if not file.get_path():
                self.status.set_text("请选择本机的普通文件。")
                return
            path = Path(file.get_path())
            if saving:
                text = contents(self.buffer(page))

                def saved(output):
                    self.saved[page] = text
                    self.status.set_text("已另存为 " + output.name)

                self.work("正在保存本地副本…", lambda _: media.export(path, text, suffix), saved, cancellable=False)
            elif self.dirty():
                self.dialog("打开文件并放弃未保存的编辑？", "当前字幕和摘要都会被清空。", "放弃并打开",
                            lambda: self.load(path), destructive=True)
            else:
                self.load(path)

        chooser.connect("response", chosen)
        chooser.show()

    def load(self, path, start=0, end=None):
        def opened(result):
            self.source = result if isinstance(result, media.Source) else None
            self.saved = {"srt": "" if self.source else result, "notes": ""}
            for name, text in self.saved.items():
                self.buffer(name).set_text(text)
            self.pages.set_visible_child_name("srt")
            self.filename.set_text(path.name)
            lo, hi = (self.source.start, self.source.end) if self.source else (0, media.MAX_DURATION)
            self.bounds.set_text(f"{media.stamp(lo)}  –  {media.stamp(hi)}    ·    点击时间轴定位，每次最多转写 30 秒"
                                 if self.source else "本地字幕  ·  可编辑时间码和正文")
            for field in (self.start, self.end):
                field.set_range(lo / 1000, hi / 1000)
            self.start.set_value(lo / 1000)
            self.end.set_value(min(hi, lo + (media.MAX_CLIP if self.source else 5000)) / 1000)
            self.changed()
            self.status.set_text("仅在本机打开。原文件保持不变。")

        self.work("正在本机读取…", lambda stop: media.read_srt(path) if path.suffix.lower() == ".srt"
                  else media.probe(path, stop, start, end), opened)

    def edit(self, page, text):
        self.pages.set_visible_child_name(page)
        buf = self.buffer(page)
        buf.begin_user_action()
        buf.delete(*buf.get_bounds())
        buf.insert_at_cursor(text)
        buf.end_user_action()
        self.views[page].grab_focus()
        self.views[page].scroll_mark_onscreen(buf.get_insert())

    def insert_cue(self):
        before = contents(self.buffer("srt"))
        self.edit("srt", before + media.cue(before, *self.interval(), ""))
        self.status.set_text("在时间码下方输入字幕。可以直接编辑起止时间。")

    def audio(self, transcribe):
        source = self.source
        start, end = self.interval()

        def prepare(stop):
            audio = media.extract(source, start, end, stop)
            if transcribe:
                return audio, broker("account", stop)
            play(audio, stop)

        def ready(result):
            if transcribe:
                audio, account = result
                self.confirm("speech", audio, account, (start, end))
            else:
                self.status.set_text("本地试听结束。")

        self.work("正在本机提取音频…" if transcribe else "正在本机试听…", prepare, ready)

    def summary(self):
        buf = self.buffer("srt")
        selection = buf.get_selection_bounds()
        if not selection:
            self.status.set_text("请先选中要整理的字幕和时间码。可按 Ctrl+A 全选。")
            self.views["srt"].grab_focus()
            return
        text = buf.get_text(*selection, True)
        try:
            cloud.summary(text)
        except media.MediaError as error:
            self.status.set_text(str(error))
            return
        self.work("正在读取 Ming 账户…", lambda stop: broker("account", stop),
                  lambda account: self.confirm("summary", text.encode("utf-8"), account))

    def confirm(self, kind, data, account, span=None):
        self.status.set_text("尚未发送。请核对本次内容与 Ming 账户。")
        description = f"使用 {account['username']} 的 Ming 账户，可能消耗额度。\n"
        cleanup = None
        if kind == "speech":
            seconds = (len(data) - 44) / (2 * media.RATE)
            description += (f"{media.stamp(span[0])} – {media.stamp(span[1])}\n"
                            f"1 次转写  ·  {seconds:.3f} 秒  ·  {len(data):,} 字节\n"
                            "只发送这段单声道 WAV，不含文件名和画面。")
            listen = Gtk.ToggleButton(label="试听待发送的音频")
            playback = None

            def toggle(widget):
                nonlocal playback
                if not widget.get_active():
                    if playback:
                        playback.set()
                    return

                def stopped(_, error):
                    if not event.is_set():
                        widget.set_active(False)
                        if error:
                            widget.set_label("试听失败，点击重试")

                event = playback = task(lambda stop: play(data, stop), stopped)

            listen.connect("toggled", toggle)
            cleanup = lambda: listen.set_active(False)
            child = listen
            title = "发送音频到云端转写？"
        else:
            text = data.decode("utf-8")
            payload = cloud.summary(text)
            description += (f"1 次请求  ·  选中 {len(text)} 字符  ·  请求体 {len(json.dumps(payload).encode()):,} 字节\n"
                            "只发送下方指令与选段，不上传音视频。")
            child = box(label(cloud.PROMPT, "caption", wrap=True), preview_text(text, 140), vertical=True)
            title = "发送选中字幕到云端整理？"

        def send():
            packet = account["revision"].encode("ascii") + data
            self.work("正在等待云端结果…", lambda stop: broker(kind, stop, packet),
                      lambda result: self.compare(kind, result["answer"], span))

        self.dialog(title, description, "确认发送", send, child, cleanup)

    def compare(self, kind, answer, span):
        speech = kind == "speech"
        page = "srt" if speech else "notes"
        before = contents(self.buffer(page))
        change = media.cue(before, *span, answer) if speech else answer
        after = before + change if speech else answer
        body = ("只提供片段时间码，请核对文字和时间。" if speech else "请核对内容，接受后可撤销。")
        child = box(label("当前内容", "heading"), preview_text(before or "（空）", 82),
                    label("将在末尾追加" if speech else "接受后", "heading"),
                    preview_text(change.lstrip("\n"), 128), vertical=True, gap=6)
        self.status.set_text("结果尚未写入，请核对后再接受。")

        def apply():
            self.edit(page, after)
            self.status.set_text("已应用到本地草稿。可撤销或另存为新文件。")

        self.dialog("核对字幕" if speech else "核对章节与摘要", body, "追加字幕" if speech else "使用结果",
                    apply, child)


def main():
    parser = argparse.ArgumentParser(description="本地编辑字幕，按次确认云端转写与摘要。")
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--start-ms", type=int, default=0)
    parser.add_argument("--end-ms", type=int)
    args = parser.parse_args()
    if args.file and not args.file.is_absolute():
        parser.error("请使用本地绝对路径。")
    app = Adw.Application(application_id="os.ming.MediaAssist", flags=Gio.ApplicationFlags.NON_UNIQUE)

    def activate(application):
        window = Window(application)
        window.present()
        if args.file:
            window.load(args.file, args.start_ms, args.end_ms)

    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
