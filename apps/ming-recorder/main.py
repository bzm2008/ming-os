#!/usr/bin/python3
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from lib.capture import Capture
from lib.portal import CaptureCancelled, explicit_x11
from lib.profiles import PROFILES
from lib.screenshot import save_screenshot
from lib.timeline import FPS, MltBackend, Timeline

APP_ID = 'org.mingos.Recorder'
RECORD_DIR = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_VIDEOS) or Path.home() / 'Videos') / 'Ming Recorder'
SCREENSHOT_DIR = Path(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES) or Path.home() / 'Pictures') / 'Ming Recorder'


class Recorder(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.timeline = Timeline()
        self.backend = None
        self.capture = None
        self.exporting = False
        self.screenshot_cancel = None
        self.importing = False
        self.last_result = None
        self.started_at = None
        self.elapsed_seconds = 0.0
        self.capture_state = None
        self.stop_requested = False
        self.mlt_lock = threading.Lock()
        self.window = None

    def do_activate(self):
        if self.window is not None:
            self.window.present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title='铭录工作台')
        self.window.set_default_size(730, 700)
        self.window.connect('close-request', self.on_close)
        self.build_ui()
        self.window.present()

    def build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.add_css_class('recorder-root')
        self.window.set_child(root)

        toolbar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        toolbar.add_css_class('toolbar')
        mark = self.label('MING OS  /  本地工作台', 'brand')
        toolbar.append(mark)
        toolbar.append(self.label('铭录工作台', 'brand-title'))
        toolbar.append(self.label('截图、录屏和轻量剪辑都在这里。', 'subtle'))
        root.append(toolbar)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_vexpand(True)
        # The hidden timeline page must not increase the Capture tab's minimum width.
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)
        switch = Gtk.StackSwitcher(stack=self.stack)
        switch.add_css_class('mode-switch')
        switch.set_halign(Gtk.Align.START)
        root.append(switch)
        self.stack.add_titled(self.scroll_page(self.build_capture_page()), 'capture', '截取屏幕')
        self.stack.add_titled(self.scroll_page(self.build_timeline_page()), 'timeline', '时间线剪辑')
        root.append(self.stack)

        self.message = self.label('等待操作。应用启动时不会捕获屏幕或声音。', 'statusbar')
        self.message.set_selectable(True)
        self.message.set_wrap(True)
        root.append(self.message)
        self.window.set_focus(self.record_mode)
        self.load_style()
        self.refresh_actions()

    @staticmethod
    def label(text, css=None):
        label = Gtk.Label(label=text, xalign=0)
        if css:
            label.add_css_class(css)
        return label

    @staticmethod
    def scroll_page(box):
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(box)
        return scroller

    @staticmethod
    def card():
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class('card')
        return box

    def build_capture_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.add_css_class('capture-page')

        choices = self.card()
        choices.append(self.label('01  选择截取方式', 'section-title'))
        modes = Gtk.Box(spacing=6)
        self.record_mode = Gtk.ToggleButton(label='录屏', active=True)
        self.screenshot_mode = Gtk.ToggleButton(label='截图')
        self.screenshot_mode.set_group(self.record_mode)
        for button in (self.record_mode, self.screenshot_mode):
            button.connect('toggled', self.update_mode)
            modes.append(button)
        choices.append(modes)
        self.record_options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        audio_row = Gtk.Box(spacing=8)
        audio_label = self.label('声音')
        audio_row.append(audio_label)
        self.audio = Gtk.DropDown.new_from_strings(['不录声音（默认）', '系统播放声音', '默认麦克风'])
        self.audio.update_property([Gtk.AccessibleProperty.LABEL], ['录屏声音输入'])
        audio_row.append(self.audio)
        self.record_options.append(audio_row)
        quality_row = Gtk.Box(spacing=8)
        quality_row.append(self.label('画质'))
        self.quality = Gtk.DropDown.new_from_strings([profile.label for profile in PROFILES])
        self.quality.update_property([Gtk.AccessibleProperty.LABEL], ['录屏画质'])
        quality_row.append(self.quality)
        self.record_options.append(quality_row)
        self.record_note = self.label(
            '可在系统窗口选择显示器或窗口。声音仅在你选择后录制；文件只保存到本机。', 'subtle')
        self.record_note.set_wrap(True)
        self.record_options.append(self.record_note)
        choices.append(self.record_options)
        self.screenshot_options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        screenshot_row = Gtk.Box(spacing=8)
        screenshot_row.append(self.label('范围'))
        self.screenshot_scope = Gtk.DropDown.new_from_strings(['全屏', '选取区域'])
        self.screenshot_scope.update_property([Gtk.AccessibleProperty.LABEL], ['截图范围'])
        screenshot_row.append(self.screenshot_scope)
        self.screenshot_options.append(screenshot_row)
        shot_note = self.label('按「开始截图」后才截取。优先使用系统截图；区域选择视桌面支持情况而定。', 'subtle')
        shot_note.set_wrap(True)
        self.screenshot_options.append(shot_note)
        self.screenshot_options.set_visible(False)
        choices.append(self.screenshot_options)
        self.x11_fallback = Gtk.ToggleButton()
        self.x11_fallback.set_halign(Gtk.Align.START)
        self.x11_fallback.add_css_class('x11-fallback')
        self.x11_fallback.connect('toggled', self.update_x11_fallback)
        self.x11_fallback.set_tooltip_text('仅在系统授权服务不可用时生效。拒绝授权或取消不会触发。录屏备用方式会录下整个桌面。')
        self.x11_fallback.set_visible(explicit_x11())
        self.update_x11_fallback(self.x11_fallback)
        choices.append(self.x11_fallback)
        page.append(choices)

        preview = self.card()
        header = Gtk.Box(spacing=8)
        self.status = self.label('就绪', 'state')
        self.status.set_hexpand(True)
        header.append(self.label('02  取景与结果', 'section-title'))
        header.append(self.status)
        self.elapsed = self.label('00:00', 'elapsed')
        header.append(self.elapsed)
        preview.append(header)
        self.preview = Gtk.Stack()
        self.preview.add_css_class('preview-frame')
        self.preview.set_size_request(-1, 134)
        self.preview.set_hhomogeneous(False)
        self.preview.set_vhomogeneous(False)
        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                        valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        empty.append(Gtk.Image.new_from_icon_name('camera-photo-symbolic'))
        empty.append(self.label('这里会显示截图或录屏预览', 'preview-placeholder'))
        self.preview.add_named(empty, 'empty')
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN)
        self.picture.set_alternative_text('最近截取的画面预览')
        self.preview.add_named(self.picture, 'media')

        controls = Gtk.FlowBox(column_spacing=6, row_spacing=6,
                               selection_mode=Gtk.SelectionMode.NONE,
                               max_children_per_line=4)
        self.start_button = self.button(controls, '开始录屏', self.start_capture)
        self.start_button.add_css_class('primary')
        self.pause_button = self.button(controls, '暂停', self.pause_recording)
        self.stop_button = self.button(controls, '停止并保存', self.stop_capture)
        self.open_result_button = self.button(controls, '打开已保存文件', self.open_result)
        preview.append(controls)
        preview.append(self.preview)
        page.append(preview)
        return page

    def build_timeline_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page.add_css_class('capture-page')
        editor = self.card()
        timeline_header = Gtk.Box(spacing=8)
        timeline_header.append(self.label('片段与项目', 'section-title'))
        self.time_label = self.label('00:00.000', 'elapsed')
        self.time_label.set_hexpand(True)
        self.time_label.set_xalign(1)
        timeline_header.append(self.time_label)
        editor.append(timeline_header)
        note = self.label('导入本地视频，或停止录屏后自动添加。剪辑不会改写原始文件。', 'subtle')
        note.set_wrap(True)
        editor.append(note)
        self.timeline_actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=6,
                                            row_spacing=6, max_children_per_line=4)
        self.import_button = self.button(self.timeline_actions, '导入视频', self.open_video)
        self.load_project_button = self.button(self.timeline_actions, '打开项目', self.open_project)
        self.save_project_button = self.button(self.timeline_actions, '另存项目', self.save_project)
        self.export_button = self.button(self.timeline_actions, '导出视频', self.export)
        self.export_button.add_css_class('primary')
        editor.append(self.timeline_actions)
        controls = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=6,
                               row_spacing=6, max_children_per_line=6)
        self.edit_buttons = []
        for title, action in [('拆分中点', self.split_clip), ('移除', self.remove_clip),
                              ('上移', lambda *_: self.move_clip(-1)), ('下移', lambda *_: self.move_clip(1))]:
            self.edit_buttons.append(self.button(controls, title, action))
        self.undo_button = self.button(controls, '撤销', lambda *_: self.history('undo'))
        self.redo_button = self.button(controls, '重做', lambda *_: self.history('redo'))
        editor.append(controls)
        trim = Gtk.Box(spacing=6)
        trim.append(self.label('起始帧'))
        self.trim_in = Gtk.SpinButton.new_with_range(0, 1, 1)
        self.trim_in.update_property([Gtk.AccessibleProperty.LABEL], ['片段起始帧'])
        trim.append(self.trim_in)
        trim.append(self.label('结束帧'))
        self.trim_out = Gtk.SpinButton.new_with_range(1, 1, 1)
        self.trim_out.update_property([Gtk.AccessibleProperty.LABEL], ['片段结束帧'])
        trim.append(self.trim_out)
        self.edit_buttons.append(self.button(trim, '应用裁剪', self.trim_clip))
        editor.append(trim)
        self.clip_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.clip_list.set_placeholder(self.label('暂无片段。请录屏或导入一个本地视频。', 'empty-timeline'))
        self.clip_list.connect('row-selected', self.clip_selected)
        self.clip_list.add_css_class('clip-list')
        editor.append(self.clip_list)
        page.append(editor)
        return page

    @staticmethod
    def update_x11_fallback(button):
        state = '本次已允许' if button.get_active() else '本次未允许'
        button.set_label(f'X11 备用截取（录屏为整个桌面）：{state}')

    def update_mode(self, *_):
        recording = self.record_mode.get_active()
        self.record_options.set_visible(recording)
        self.screenshot_options.set_visible(not recording)
        self.start_button.set_label('开始录屏' if recording else '开始截图')
        self.elapsed.set_visible(recording)
        self.x11_fallback.set_active(False)
        self.refresh_actions()

    @staticmethod
    def button(parent, label, callback):
        button = Gtk.Button(label=label)
        button.connect('clicked', callback)
        parent.append(button)
        return button

    def load_style(self):
        provider = Gtk.CssProvider()
        provider.load_from_path(str(Path(__file__).with_name('style.css')))
        Gtk.StyleContext.add_provider_for_display(
            self.window.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def select_path(self, title, callback):
        chooser = Gtk.FileChooserNative(title=title, transient_for=self.window, modal=True,
                                        action=Gtk.FileChooserAction.OPEN)
        chooser.add_filter(self.video_filter())
        chooser.connect('response', lambda dialog, response: self.file_response(dialog, response, callback))
        chooser.show()

    @staticmethod
    def video_filter():
        file_filter = Gtk.FileFilter()
        file_filter.set_name('视频文件')
        for mime in ('video/mp4', 'video/webm', 'video/x-matroska', 'video/quicktime'):
            file_filter.add_mime_type(mime)
        for pattern in ('*.mp4', '*.webm', '*.mkv', '*.mov'):
            file_filter.add_pattern(pattern)
        return file_filter

    def file_response(self, dialog, response, callback):
        if response == Gtk.ResponseType.ACCEPT:
            file = dialog.get_file()
            if file and file.get_path():
                callback(Path(file.get_path()))
        dialog.destroy()

    def start_capture(self, *_):
        if self.is_busy():
            return
        if self.screenshot_mode.get_active():
            self.start_screenshot()
        else:
            self.start_recording()

    def clear_preview(self):
        self.picture.set_paintable(None)
        self.preview.set_visible_child_name('empty')

    def show_preview(self, paintable):
        self.picture.set_paintable(paintable)
        self.preview.set_visible_child_name('media')

    def record_state(self):
        return self.capture.state if self.capture else 'idle'

    def is_busy(self):
        return (self.screenshot_cancel is not None or self.importing or self.exporting
                or (self.capture is not None and (self.record_state() in
                    ('starting', 'recording', 'paused', 'finishing')
                    or (self.capture.thread and self.capture.thread.is_alive()))))

    def refresh_actions(self):
        state = self.record_state()
        busy = self.is_busy()
        self.start_button.set_sensitive(not busy)
        self.record_mode.set_sensitive(not busy)
        self.screenshot_mode.set_sensitive(not busy)
        self.audio.set_sensitive(not busy)
        self.quality.set_sensitive(not busy)
        self.x11_fallback.set_sensitive(not busy)
        self.screenshot_scope.set_sensitive(not busy)
        recording_mode = self.record_mode.get_active()
        self.pause_button.set_visible(recording_mode)
        self.pause_button.get_parent().set_visible(recording_mode)
        self.stop_button.get_parent().set_visible(recording_mode or self.screenshot_cancel is not None)
        self.stop_button.set_sensitive(
            (self.screenshot_cancel is not None and not self.screenshot_cancel.is_set())
            or (state in ('recording', 'paused', 'starting') and not self.stop_requested))
        self.pause_button.set_sensitive(state in ('recording', 'paused') and not self.stop_requested)
        self.pause_button.set_label('继续' if state == 'paused' else '暂停')
        if self.screenshot_cancel is not None:
            stop_text = '取消截图'
        elif state == 'starting':
            stop_text = '取消授权'
        else:
            stop_text = '停止并保存'
        self.stop_button.set_label(stop_text)
        self.open_result_button.set_sensitive(self.last_result is not None and not busy)
        self.import_button.set_sensitive(not busy)
        self.load_project_button.set_sensitive(not busy)
        self.save_project_button.set_sensitive(not busy and bool(self.timeline.clips))
        self.export_button.set_sensitive(not busy and bool(self.timeline.clips))
        selected = self.clip_list.get_selected_row() is not None
        for item in self.edit_buttons + [self.trim_in, self.trim_out]:
            item.set_sensitive(not busy and selected)
        self.undo_button.set_sensitive(not busy and self.timeline.can_undo)
        self.redo_button.set_sensitive(not busy and self.timeline.can_redo)

    def start_recording(self):
        try:
            RECORD_DIR.mkdir(parents=True, exist_ok=True)
            name = datetime.now().strftime('录屏 %Y-%m-%d %H-%M-%S-%f.mp4')
            audio = ('none', 'system', 'mic')[self.audio.get_selected()]
            self.stop_requested = False
            self.capture_state = None
            self.started_at = None
            self.elapsed_seconds = 0.0
            self.last_result = None
            self.elapsed.set_text('00:00')
            self.clear_preview()
            fallback = self.x11_fallback.get_active()
            self.x11_fallback.set_active(False)
            self.capture = Capture(RECORD_DIR / name,
                                   lambda error: GLib.idle_add(self.record_error, error),
                                   audio=audio, allow_x11_fallback=fallback,
                                   quality=PROFILES[self.quality.get_selected()].key)
            self.capture.start()
        except Exception as error:
            self.record_error(str(error))
            self.refresh_actions()
            return
        self.status.set_text('等待确认')
        self.message.set_text('请在系统授权窗口选择显示器或窗口。可取消；取消不会留下录屏文件。')
        self.refresh_actions()
        GLib.timeout_add(100, self.poll_capture)

    def poll_capture(self):
        if not self.capture:
            return GLib.SOURCE_REMOVE
        state = self.capture.state
        now = time.monotonic()
        if state != self.capture_state:
            if self.started_at is not None:
                self.elapsed_seconds += now - self.started_at
                self.started_at = None
            if state == 'recording':
                self.started_at = now
                if not self.stop_requested:
                    self.message.set_text('正在录屏，仅写入本机。可随时暂停或停止。')
            elif state == 'paused' and not self.stop_requested:
                self.message.set_text('录屏已暂停。继续后才会录入新的画面。')
            self.capture_state = state
        elapsed = int(self.elapsed_seconds + (now - self.started_at if self.started_at is not None else 0))
        self.elapsed.set_text(f'{elapsed // 60:02d}:{elapsed % 60:02d}')
        try:
            frame = self.capture.preview_frame()
            if frame:
                width, height = self.capture.profile.preview_size
                self.show_preview(Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8A8,
                                                        frame, width * 4))
        except (TypeError, ValueError, GLib.Error):
            logging.exception('Unable to display recording preview')
        labels = {'starting': '等待确认', 'recording': '● 录屏中', 'paused': '已暂停',
                  'finishing': '正在保存', 'finished': '已保存', 'idle': '已取消', 'error': '录屏失败'}
        stopping = self.stop_requested and state in ('starting', 'recording', 'paused')
        self.status.set_text(('正在取消' if state == 'starting' else '正在保存') if stopping else labels[state])
        if state in ('recording', 'paused', 'finishing', 'starting') or (
                self.capture.thread is not None and self.capture.thread.is_alive()):
            self.refresh_actions()
            return GLib.SOURCE_CONTINUE
        self.stop_requested = False
        if state == 'finished':
            self.last_result = self.capture.destination
            warning = getattr(self.capture, 'warning', None)
            if warning:
                logging.warning('Partial recording saved: %s', warning)
            self.append_clip(self.last_result, automatic=True, partial=bool(warning))
        elif state == 'idle':
            self.message.set_text('已取消，未保存录屏文件。')
        self.refresh_actions()
        return GLib.SOURCE_REMOVE

    def record_error(self, error):
        self.status.set_text('录屏失败')
        self.show_error('无法完成录屏。请检查系统截取授权、声音输入及保存位置。', error)
        return GLib.SOURCE_REMOVE

    def pause_recording(self, *_):
        if self.capture and not self.stop_requested:
            try:
                self.capture.pause()
            except Exception as error:
                self.show_error('无法切换录屏的暂停状态。', str(error))

    def stop_capture(self, *_):
        if self.screenshot_cancel:
            self.screenshot_cancel.set()
            self.status.set_text('正在取消')
        elif self.record_state() in ('recording', 'paused', 'starting') and not self.stop_requested:
            self.stop_requested = True
            state = self.record_state()
            self.capture.stop()
            self.status.set_text('正在取消' if state == 'starting' else '正在保存')
            self.message.set_text('正在结束本次授权。' if state == 'starting' else '正在完成文件，请稍候。')
        self.refresh_actions()

    def start_screenshot(self):
        try:
            SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.show_error('无法创建截图保存目录。', str(error))
            return
        mode = ('screen', 'area')[self.screenshot_scope.get_selected()]
        fallback = self.x11_fallback.get_active()
        self.x11_fallback.set_active(False)
        name = datetime.now().strftime('截图 %Y-%m-%d %H-%M-%S-%f.png')
        path = SCREENSHOT_DIR / name
        self.last_result = None
        self.clear_preview()
        cancel = threading.Event()
        self.screenshot_cancel = cancel
        self.status.set_text('等待截图')
        self.message.set_text('请按系统提示继续。成功后将图片保存到本机。')
        self.refresh_actions()

        def work():
            try:
                final = save_screenshot(path, mode, cancelled=cancel.is_set, allow_x11_fallback=fallback)
                GLib.idle_add(self.screenshot_finished, final)
            except CaptureCancelled:
                GLib.idle_add(self.screenshot_finished, None)
            except Exception as error:
                GLib.idle_add(self.screenshot_finished, None, str(error))

        threading.Thread(target=work, daemon=True).start()

    def screenshot_finished(self, path, error=None):
        self.screenshot_cancel = None
        if error:
            self.status.set_text('截图失败')
            self.show_error('未能完成截图。请检查系统授权或改用全屏范围。', error)
        elif path:
            self.last_result = path
            try:
                self.show_preview(Gdk.Texture.new_from_filename(str(path)))
                self.status.set_text('已保存')
                self.message.set_text(f'已保存截图：{path}')
            except GLib.Error as error:
                self.status.set_text('已保存')
                self.show_error(f'截图已保存，但无法显示预览：{path}', str(error))
        else:
            self.status.set_text('已取消')
            self.message.set_text('已取消，未保存截图。')
        self.refresh_actions()
        return GLib.SOURCE_REMOVE

    def open_result(self, *_):
        if self.last_result:
            file = Gio.File.new_for_path(str(self.last_result))
            launcher = Gtk.FileLauncher(file=file)

            def opened(source, result):
                try:
                    source.launch_finish(result)
                except GLib.Error as error:
                    self.show_error('打开文件失败。', str(error))

            launcher.launch(self.window, None, opened)

    def append_clip(self, path, automatic=False, partial=False):
        if not automatic and self.is_busy():
            return
        self.importing = True
        self.message.set_text(f'已保存，正在添加到时间线：{path}' if automatic else '正在读取视频…')
        self.refresh_actions()

        def work():
            try:
                with self.mlt_lock:
                    if self.backend is None:
                        self.backend = MltBackend()
                    clip = self.backend.import_clip(path)
                GLib.idle_add(self.import_complete, clip, path, automatic, partial)
            except Exception as error:
                GLib.idle_add(self.import_complete, None, path, automatic, partial, str(error))
        threading.Thread(target=work, daemon=True).start()

    def import_complete(self, clip, path, automatic, partial, error=None):
        self.importing = False
        if clip:
            self.timeline.append(clip)
            self.refresh_list(len(self.timeline.clips) - 1)
            if automatic:
                prefix = '录屏中断，已保留可播放的片段' if partial else '已保存录屏并添加到时间线'
                self.message.set_text(f'{prefix}：{path}')
            else:
                self.message.set_text(f'已导入：{path.name}')
        else:
            label = f'录屏文件已保存，但无法添加到时间线：{path}' if automatic else '无法导入这个视频。'
            self.show_error(label, error)
        self.refresh_actions()
        return GLib.SOURCE_REMOVE

    def append_row(self, clip):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        label = self.label(f'{clip.path.name}　{clip.duration / FPS:.2f} 秒')
        label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        label.set_tooltip_text(clip.path.name)
        label.set_hexpand(True)
        label.set_xalign(0)
        box.append(label)
        row.set_child(box)
        self.clip_list.append(row)

    def clip_selected(self, _list, row):
        if row is None:
            self.refresh_actions()
            return
        clip = self.timeline.clips[row.get_index()]
        self.trim_in.set_range(0, max(0, clip.length - 1))
        self.trim_out.set_range(1, clip.length)
        self.trim_in.set_value(clip.start)
        self.trim_out.set_value(clip.end)
        self.refresh_actions()

    def selected(self):
        row = self.clip_list.get_selected_row()
        if not row:
            self.show_error('请先选择时间线上的片段。')
            return None
        return row.get_index()

    def open_video(self, *_):
        self.select_path('导入视频片段', self.append_clip)

    def split_clip(self, *_):
        index = self.selected()
        if index is None:
            return
        clip = self.timeline.clips[index]
        frame = clip.start + clip.duration // 2
        if frame <= clip.start or frame >= clip.end:
            self.show_error('片段至少要有两帧才能拆分。')
            return
        self.timeline.split(index, frame)
        self.refresh_list(min(index, len(self.timeline.clips) - 1))

    def remove_clip(self, *_):
        index = self.selected()
        if index is not None:
            self.timeline.remove(index)
            self.refresh_list(min(index, len(self.timeline.clips) - 1))

    def move_clip(self, delta):
        index = self.selected()
        if index is not None and 0 <= index + delta < len(self.timeline.clips):
            self.timeline.move(index, index + delta)
            self.refresh_list(index + delta)

    def trim_clip(self, *_):
        index = self.selected()
        if index is None:
            return
        start, end = self.trim_in.get_value_as_int(), self.trim_out.get_value_as_int()
        if end <= start:
            self.show_error('结束帧必须晚于起始帧。')
            return
        self.timeline.trim(index, start, end)
        self.refresh_list(index)

    def refresh_list(self, selected):
        while child := self.clip_list.get_row_at_index(0):
            self.clip_list.remove(child)
        for clip in self.timeline.clips:
            self.append_row(clip)
        if self.timeline.clips:
            self.clip_list.select_row(self.clip_list.get_row_at_index(max(0, min(selected, len(self.timeline.clips) - 1))))
        self.update_duration()
        self.refresh_actions()

    def update_duration(self):
        frames = self.timeline.duration
        self.time_label.set_text(f'{frames // 1800:02d}:{frames // 30 % 60:02d}.{frames % 30 * 1000 // 30:03d}')

    def history(self, direction):
        if self.is_busy():
            return
        if (self.timeline.undo() if direction == 'undo' else self.timeline.redo()):
            index = self.clip_list.get_selected_row()
            self.refresh_list(index.get_index() if index else 0)

    def choose_project(self, saving, callback):
        chooser = Gtk.FileChooserNative(
            title='另存剪辑项目' if saving else '打开剪辑项目',
            transient_for=self.window,
            modal=True,
            action=Gtk.FileChooserAction.SAVE if saving else Gtk.FileChooserAction.OPEN,
        )
        file_filter = Gtk.FileFilter()
        file_filter.set_name('铭录项目（.mingrec）')
        file_filter.add_pattern('*.mingrec')
        chooser.add_filter(file_filter)
        if saving:
            chooser.set_current_name('剪辑项目.mingrec')
        chooser.connect('response', lambda dialog, response: self.file_response(dialog, response, callback))
        chooser.show()

    def open_project(self, *_):
        if self.timeline.clips:
            dialog = Gtk.AlertDialog(
                message='打开项目将替换当前时间线。',
                detail='如需保留当前剪辑，请取消并先另存项目。原始视频不会被删改。',
                buttons=['取消', '打开项目'], cancel_button=0, default_button=0,
            )

            def decision(source, result):
                try:
                    if source.choose_finish(result) == 1 and not self.is_busy():
                        self.choose_project(False, self.load_project_from)
                except GLib.Error:
                    pass

            dialog.choose(self.window, None, decision)
            return
        self.choose_project(False, self.load_project_from)

    def load_project_from(self, path):
        if self.is_busy():
            return
        try:
            timeline = Timeline.load_project(path)
        except Exception as error:
            self.show_error('无法打开项目，请确认原始媒体仍在原来的位置。', str(error))
            return
        self.timeline = timeline
        self.refresh_list(0)
        self.message.set_text(f'已打开项目：{path.name}')

    def save_project(self, *_):
        if not self.is_busy():
            self.choose_project(True, self.save_project_to)

    def save_project_to(self, path):
        if self.is_busy() or not self.timeline.clips:
            return
        if not path.suffix:
            path = path.with_suffix('.mingrec')
        try:
            self.timeline.save_project(path)
        except Exception as error:
            self.show_error('无法保存项目。请使用新的 .mingrec 文件名。', str(error))
            return
        self.message.set_text(f'已保存项目：{path}')

    def export(self, *_):
        if not self.timeline.clips:
            self.show_error('请先在时间线中添加至少一个片段。')
            return
        chooser = Gtk.FileChooserNative(title='导出视频', transient_for=self.window, modal=True,
                                        action=Gtk.FileChooserAction.SAVE)
        chooser.set_current_name('剪辑视频.mp4')
        chooser.connect('response', self.export_response)
        chooser.show()

    def export_response(self, dialog, response):
        if response == Gtk.ResponseType.ACCEPT:
            file = dialog.get_file()
            if file and file.get_path():
                self.export_to(Path(file.get_path()))
        dialog.destroy()

    def export_to(self, path):
        if self.is_busy():
            self.show_error('请等待当前任务完成。')
            return
        if not path.suffix:
            path = path.with_suffix('.mp4')
        if path.suffix.lower() not in ('.mp4', '.webm'):
            self.show_error('请使用 .mp4 或 .webm 文件名。')
            return
        self.exporting = True
        self.refresh_actions()
        self.message.set_text('正在导出视频，请稍候…')
        clips = tuple(self.timeline.clips)

        def work():
            try:
                with self.mlt_lock:
                    if self.backend is None:
                        self.backend = MltBackend()
                    self.backend.export(clips, path)
                GLib.idle_add(self.export_complete, path)
            except Exception as error:
                GLib.idle_add(self.export_complete, path, str(error))
        threading.Thread(target=work, daemon=True).start()

    def export_complete(self, path, error=None):
        self.exporting = False
        if error:
            self.show_error('视频导出失败。请检查输出位置与源文件。', error)
        else:
            self.message.set_text(f'已导出视频：{path}')
        self.refresh_actions()
        return GLib.SOURCE_REMOVE

    def show_error(self, message, detail=None):
        if detail:
            logging.warning('%s %s', message, detail)
        self.message.set_text(message)
        Gtk.AlertDialog(message=message).show(self.window)
        return GLib.SOURCE_REMOVE

    def on_close(self, *_):
        if self.is_busy():
            if self.screenshot_cancel is not None or self.record_state() in ('starting', 'recording', 'paused'):
                self.stop_capture()
            else:
                self.message.set_text('任务还在收尾，请完成后再关闭窗口。')
            return True
        self.window = None
        return False


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(Recorder().run())
