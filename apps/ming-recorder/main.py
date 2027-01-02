#!/usr/bin/python3
from contextlib import ExitStack
import logging
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import importlib.util
import gi
from gi.repository import GLib

# GDK derives the X11 window class during GTK initialization. The desktop
# entry and the control center both run this file as a script.
if __name__ == '__main__':
    GLib.set_prgname('ming-recorder')

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, Gtk, Pango

from lib.encoder import storage_lease
from lib.capture import AUDIO_ERRORS, LOW_SPACE, Capture
from lib.studio_art import illustration
from lib.portal import CaptureCancelled, explicit_x11
from lib.profiles import PROFILES
from lib.screenshot import save_screenshot
from lib.timeline import FPS, MAX_CLIPS, MltBackend, Timeline

def _sound_feedback_module():
    """Optional native session audio; predecessor/partial installs stay silent."""
    try:
        source = Path(__file__).resolve()
        local = source.parents[2] / "desktop/shell"
        base = local if (local / "ming_shell/sound_events27.py").is_file() else Path("/usr/lib/ming-os")
        if not (base / "ming_shell/sound_events27.py").is_file():
            return None
        if str(base) not in sys.path:
            sys.path.insert(0, str(base))
        from ming_shell import sound_events27
        return sound_events27
    except (ImportError, OSError, RuntimeError, AttributeError):
        return None


def _optional_feedback(event):
    try:
        module = _sound_feedback_module()
        if module is not None:
            module.request(event)
    except Exception:
        # Feedback is deliberately not a prerequisite for the user's task.
        pass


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
        self.privacy_pending = False
        self.privacy_grant = None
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
        self.window.set_icon_name('ming-recorder')
        self.window.set_default_size(924, 614)
        self.window.connect('close-request', self.on_close)
        self.build_ui()
        self.window.present()

    def build_ui(self):
        root = Gtk.Box()
        root.add_css_class('recorder-root')
        root.add_css_class('recorder-content')
        self.window.set_child(root)
        # Both title regions are draggable and share the width of the navigation rail.
        titlebar = Gtk.Box()
        titlebar.add_css_class('recorder-root')
        self.window.set_titlebar(titlebar)
        rail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        rail.add_css_class('rail')
        root.append(rail)
        brand = Gtk.Box(spacing=10)
        brand.add_css_class('brand')
        mark = Path(__file__).resolve().with_name('ming-recorder.svg')
        icon = (Gtk.Image.new_from_file(str(mark)) if mark.is_file()
                else Gtk.Image.new_from_icon_name('ming-recorder'))
        icon.set_pixel_size(32)
        icon.set_valign(Gtk.Align.CENTER)
        brand.append(icon)
        brand.append(self.label('铭录', 'heading'))
        self.widths = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        for region in (rail, brand):
            self.widths.add_widget(region)
        titlebar.append(Gtk.WindowHandle(child=brand))
        bar = Gtk.Box(spacing=12, hexpand=True)
        bar.add_css_class('topbar')
        self.title = self.label('屏幕录制', 'heading')
        self.title.set_hexpand(True)
        bar.append(self.title)
        self.folder = self.button(bar, '录屏文件夹', self.open_folder)
        self.folder.set_valign(Gtk.Align.CENTER)
        bar.append(Gtk.WindowControls(side=Gtk.PackType.END, valign=Gtk.Align.CENTER,
                                      decoration_layout=':minimize,maximize,close'))
        titlebar.append(Gtk.WindowHandle(child=bar, hexpand=True))
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self.window, titlebar, light_header=True, gtk_only=True)
        except (ImportError, OSError, AttributeError, TypeError):
            pass

        self.record_mode = self.nav(rail, '屏幕录制', 'media-record-symbolic')
        self.record_mode.set_active(True)
        self.screenshot_mode = self.nav(rail, '截图', 'camera-photo-symbolic')
        self.timeline_mode = self.nav(rail, '视频剪辑', 'edit-cut-symbolic')
        rail.append(Gtk.Box(vexpand=True))
        rail.append(self.label('MING OS   /   27', 'edition'))
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        root.append(main)
        self.stack = Gtk.Stack(vexpand=True, hhomogeneous=False, vhomogeneous=False)
        self.stack.add_named(self.scroll_page(self.build_capture_page()), 'capture')
        self.stack.add_named(self.scroll_page(self.build_timeline_page()), 'timeline')
        main.append(self.stack)
        self.message = self.label('开始录屏后，请在系统窗口选择要共享的屏幕或窗口。', 'statusbar')
        self.message.set_selectable(True)
        self.message.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.message.connect('notify::label', lambda label, *_: label.set_tooltip_text(label.get_text()))
        main.append(self.message)
        for item in (self.record_mode, self.screenshot_mode, self.timeline_mode):
            item.connect('toggled', self.update_mode)
        self.load_style()
        self.refresh_actions()
        self.window.set_focus(self.start_button)

    def nav(self, parent, title, icon):
        button = Gtk.ToggleButton()
        if hasattr(self, 'record_mode'):
            button.set_group(self.record_mode)
        button.add_css_class('nav')
        row = Gtk.Box(spacing=11)
        row.append(Gtk.Image.new_from_icon_name(icon))
        row.append(self.label(title))
        button.set_child(row)
        parent.append(button)
        return button

    def open_folder(self, *_):
        path = RECORD_DIR if self.record_mode.get_active() else SCREENSHOT_DIR
        try:
            with ExitStack() as stack:
                item = storage_lease(stack, 'videos' if self.record_mode.get_active() else 'pictures')
                if item:
                    path = item.path
                else:
                    path.mkdir(parents=True, exist_ok=True)
        except (ValueError, OSError) as error:
            self.show_error('无法打开保存文件夹。', str(error))
            return
        self.launch(path)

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

    def setting(self, parent, title, values):
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        column.append(self.label(title, 'section-title'))
        menu = Gtk.DropDown.new_from_strings(values)
        menu.update_property([Gtk.AccessibleProperty.LABEL], [title])
        column.append(menu)
        parent.append(column)
        return menu

    def build_capture_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        page.add_css_class('page')
        self.preview = Gtk.Stack(vexpand=True, hhomogeneous=False, vhomogeneous=False)
        self.preview.set_overflow(Gtk.Overflow.HIDDEN)
        self.preview.add_css_class('preview-frame')
        self.preview.set_size_request(-1, 218)
        empty = Gtk.Overlay()
        self.art = Gtk.DrawingArea()
        self.art.set_draw_func(lambda *args: illustration(*args, photo=self.screenshot_mode.get_active()))
        empty.set_child(self.art)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER,
                       halign=Gtk.Align.START)
        text.add_css_class('intro')
        self.format = self.label('MP4   /   H.264', 'format')
        text.append(self.format)
        self.prompt = self.label('准备录制', 'hero')
        text.append(self.prompt)
        self.hint = self.label('可选择屏幕或窗口', 'hint')
        text.append(self.hint)
        empty.add_overlay(text)
        self.preview.add_named(empty, 'empty')
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN)
        self.picture.set_alternative_text('最近截取的画面预览')
        # A full-size screenshot must never enlarge the scrolling page or
        # push the active recording controls below the fold.
        media = Gtk.Overlay()
        media.set_child(Gtk.Box())
        media.add_overlay(self.picture)
        self.preview.add_named(media, 'media')
        page.append(self.preview)

        controls = Gtk.Box(spacing=10)
        self.status = self.label('就绪', 'state')
        self.status.set_valign(Gtk.Align.CENTER)
        controls.append(self.status)
        self.elapsed = self.label('00:00', 'elapsed')
        controls.append(self.elapsed)
        controls.append(Gtk.Box(hexpand=True))
        self.open_result_button = self.button(controls, '打开文件', self.open_result)
        self.edit_result = self.button(controls, '前往剪辑', lambda *_: self.timeline_mode.set_active(True))
        self.pause_button = self.button(controls, '暂停', self.pause_recording)
        self.stop_button = self.button(controls, '停止并保存', self.stop_capture)
        self.stop_button.add_css_class('stop')
        self.start_button = self.button(controls, '开始录屏', self.start_capture)
        self.start_button.add_css_class('primary')
        page.append(controls)
        page.append(Gtk.Separator())
        self.record_options = Gtk.Box(spacing=16, homogeneous=True)
        self.audio = self.setting(self.record_options, '录制声音', ['不录声音', '系统播放声音', '默认麦克风'])
        self.quality = self.setting(self.record_options, '录制画质', [profile.label for profile in PROFILES])
        page.append(self.record_options)
        self.screenshot_options = Gtk.Box(spacing=16, visible=False)
        self.screenshot_scope = self.setting(self.screenshot_options, '截图范围', ['全屏', '选取区域'])
        self.screenshot_options.append(self.label('选区功能取决于桌面支持', 'subtle'))
        page.append(self.screenshot_options)
        self.x11_fallback = Gtk.CheckButton()
        self.x11_fallback.set_halign(Gtk.Align.START)
        self.x11_fallback.connect('toggled', self.update_x11_fallback)
        self.x11_fallback.set_tooltip_text('仅在系统授权服务不可用时生效。拒绝授权或取消不会触发。')
        self.x11_fallback.set_visible(explicit_x11())
        self.update_x11_fallback(self.x11_fallback)
        page.append(self.x11_fallback)
        return page

    def build_timeline_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        page.add_css_class('page')
        actions = Gtk.Box(spacing=8)
        self.import_button = self.button(actions, '导入视频', self.open_video)
        self.load_project_button = self.button(actions, '打开项目', self.open_project)
        self.save_project_button = self.button(actions, '另存项目', self.save_project)
        actions.append(Gtk.Box(hexpand=True))
        self.caption_button = self.button(actions, '字幕与摘要', self.open_captions)
        self.caption_button.set_tooltip_text('用媒体助手打开选中片段，不会自动上传')
        self.export_button = self.button(actions, '导出视频', self.export)
        self.export_button.add_css_class('primary')
        page.append(actions)
        header = Gtk.Box(spacing=10)
        self.count = self.label('片段  ·  0', 'section-title')
        self.count.set_hexpand(True)
        header.append(self.count)
        header.append(self.label('总时长', 'subtle'))
        self.time_label = self.label('00:00.000', 'time')
        header.append(self.time_label)
        page.append(header)
        self.clip_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.clip_list.set_placeholder(self.label('录屏结束后会自动添加片段，也可导入本地视频。', 'empty-timeline'))
        self.clip_list.connect('row-selected', self.clip_selected)
        self.clip_list.add_css_class('clip-list')
        clips = self.scroll_page(self.clip_list)
        clips.set_min_content_height(120)
        clips.set_vexpand(True)
        clips.add_css_class('clips')
        page.append(clips)
        self.cut_row = Gtk.Box(spacing=10, visible=False)
        self.cut_row.append(self.label('拆分点', 'section-title'))
        self.cut_point = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.cut_point.set_hexpand(True)
        self.cut_point.set_draw_value(False)
        self.cut_point.update_property([Gtk.AccessibleProperty.LABEL], ['拆分位置（源文件帧号）'])
        self.cut_row.append(self.cut_point)
        self.cut_label = self.label('0 帧', 'time')
        self.cut_label.set_width_chars(10)
        self.cut_label.set_xalign(1)
        self.cut_row.append(self.cut_label)
        self.cut_point.connect('value-changed', self.cut_changed)
        page.append(self.cut_row)
        controls = Gtk.Box(spacing=6)
        self.edit_buttons = []
        for title, action in [('拆分片段', self.split_clip), ('移除', self.remove_clip),
                              ('上移', lambda *_: self.move_clip(-1)), ('下移', lambda *_: self.move_clip(1))]:
            self.edit_buttons.append(self.button(controls, title, action))
        controls.append(Gtk.Box(hexpand=True))
        self.undo_button = self.button(controls, '撤销', lambda *_: self.history('undo'))
        self.redo_button = self.button(controls, '重做', lambda *_: self.history('redo'))
        page.append(controls)
        trim = Gtk.Box(spacing=8)
        trim.append(self.label('起始帧'))
        self.trim_in = Gtk.SpinButton.new_with_range(0, 1, 1)
        self.trim_in.update_property([Gtk.AccessibleProperty.LABEL], ['片段起始帧'])
        trim.append(self.trim_in)
        trim.append(self.label('结束帧'))
        self.trim_out = Gtk.SpinButton.new_with_range(1, 1, 1)
        self.trim_out.update_property([Gtk.AccessibleProperty.LABEL], ['片段结束帧'])
        trim.append(self.trim_out)
        trim.append(Gtk.Box(hexpand=True))
        self.edit_buttons.append(self.button(trim, '应用裁剪', self.trim_clip))
        page.append(trim)
        page.append(self.label('结束帧不计入片段。导出为 720p / 30 帧，原视频保持不变。', 'subtle'))
        return page

    def update_x11_fallback(self, button):
        scope = '录制整个桌面' if self.record_mode.get_active() else '按所选范围截图'
        state = '本次已允许' if button.get_active() else '本次未允许'
        button.set_label(f'系统服务不可用时，使用 X11 {scope}（{state}）')

    def update_mode(self, button):
        if not button.get_active():
            return
        editing = self.timeline_mode.get_active()
        recording = self.record_mode.get_active()
        self.stack.set_visible_child_name('timeline' if editing else 'capture')
        self.title.set_text('视频剪辑' if editing else '屏幕录制' if recording else '截图')
        self.folder.set_visible(not editing)
        self.folder.set_label('录屏文件夹' if recording else '截图文件夹')
        self.x11_fallback.set_active(False)
        self.update_x11_fallback(self.x11_fallback)
        if editing:
            self.message.set_text('项目只保存剪辑信息，请保留原始视频。')
            return
        if recording != self.record_options.get_visible():
            self.clear_preview()
            self.last_result = None
            self.elapsed.set_text('00:00')
            self.status.set_text('就绪')
        self.record_options.set_visible(recording)
        self.screenshot_options.set_visible(not recording)
        self.start_button.set_label('开始录屏' if recording else '开始截图')
        self.format.set_text('MP4   /   H.264' if recording else 'PNG   /   无损')
        self.hint.set_text('可选择屏幕或窗口' if recording else '全屏或自由选区')
        self.message.set_text('开始录屏后，请在系统窗口选择要共享的屏幕或窗口。' if recording
                              else '开始截图后，请按系统提示操作。图片只保存到本机。')
        self.elapsed.set_visible(recording)
        self.art.queue_draw()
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
        if self.is_busy() or self.privacy_pending:
            return
        try:
            import ming_permissions27 as permissions
        except ImportError:
            self.message.set_text("缺少屏幕授权组件，请在应用商店修复铭录。")
            return
        screenshot = self.screenshot_mode.get_active()
        resources = ["screen"]
        if not screenshot and self.audio.get_selected() == 2:
            resources.append("microphone")
        self.privacy_pending = True

        def granted(grant, message):
            self.privacy_pending = False
            if message:
                self.message.set_text(message)
                return
            if (self.is_busy() or not self.window.get_visible() or not grant or not grant.active()
                    or screenshot != self.screenshot_mode.get_active()
                    or (not screenshot and self.audio.get_selected() == 2 and "microphone" not in resources)):
                self.message.set_text("录制选项或权限已改变，请重试。")
                return
            self.privacy_grant = grant
            if screenshot:
                self.start_screenshot()
            else:
                self.start_recording()
            GLib.timeout_add(300, self.watch_permission, grant)

        permissions.request(self.window, "ming-recorder", resources, granted)

    def watch_permission(self, grant):
        if self.privacy_grant is not grant:
            return GLib.SOURCE_REMOVE
        if self.screenshot_cancel is None and self.record_state() not in ("starting", "paused", "recording"):
            self.privacy_grant = None
            return GLib.SOURCE_REMOVE
        if not grant.active():
            self.stop_capture()
            self.privacy_grant = None
            self.message.set_text("录制权限已撤回，已请求停止。")
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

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
        self.timeline_mode.set_sensitive(not busy)
        running = state in ('starting', 'recording', 'paused', 'finishing')
        taking = self.screenshot_cancel is not None
        self.start_button.set_visible(not running and not taking)
        self.pause_button.set_visible(state in ('recording', 'paused'))
        self.stop_button.set_visible(running or taking)
        self.open_result_button.set_visible(self.last_result is not None)
        self.edit_result.set_visible(self.last_result is not None and self.record_mode.get_active()
                                     and not busy and any(c.path == self.last_result for c in self.timeline.clips))
        self.prompt.set_text(self.status.get_text() if running or taking else
                             '准备录制' if self.record_mode.get_active() else '准备截图')
        if state == 'recording':
            self.status.add_css_class('live')
        else:
            self.status.remove_css_class('live')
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
        self.caption_button.set_sensitive(not busy and selected)
        for item in self.edit_buttons + [self.trim_in, self.trim_out]:
            item.set_sensitive(not busy and selected)
        self.cut_row.set_visible(selected)
        if not selected or busy:
            self.cut_point.set_sensitive(False)
        if selected and not busy:
            index = self.clip_list.get_selected_row().get_index()
            clips = self.timeline.clips
            can_split = len(clips) < MAX_CLIPS and clips[index].duration > 1
            self.cut_point.set_sensitive(can_split)
            self.edit_buttons[0].set_sensitive(can_split)
            self.edit_buttons[2].set_sensitive(index > 0)
            self.edit_buttons[3].set_sensitive(index + 1 < len(clips))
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
                                   quality=PROFILES[self.quality.get_selected()].key, automatic=True)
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
        known = error in AUDIO_ERRORS.values() or error == LOW_SPACE or str(error).startswith('授权盘离线')
        self.show_error(error if known else '无法完成录屏。请检查系统截取授权、声音输入及保存位置。', error)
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
                final = save_screenshot(path, mode, cancelled=cancel.is_set, allow_x11_fallback=fallback, automatic=True)
                GLib.idle_add(self.screenshot_finished, final)
            except CaptureCancelled:
                GLib.idle_add(self.screenshot_finished, None)
            except Exception as error:
                GLib.idle_add(self.screenshot_finished, None, str(error))

        threading.Thread(target=work, daemon=True).start()

    def screenshot_finished(self, path, error=None):
        # Only this user-initiated capture worker can provide a published path.
        # A repeated callback, cancellation or error cannot announce success.
        capture = self.screenshot_cancel
        self.screenshot_cancel = None
        if error:
            self.status.set_text('截图失败')
            self.show_error(error if error.startswith('授权盘离线') else
                            '未能完成截图。请检查系统授权或改用全屏范围。', error)
        elif path:
            self.last_result = path
            try:
                self.show_preview(Gdk.Texture.new_from_filename(str(path)))
                self.status.set_text('已保存')
                self.message.set_text(f'已保存截图：{path}')
            except GLib.Error as error:
                self.status.set_text('已保存')
                self.show_error(f'截图已保存，但无法显示预览：{path}', str(error))
            if capture is not None and not capture.is_set():
                try:
                    if Path(path).is_file():
                        _optional_feedback('screenshot')
                except OSError:
                    pass
        else:
            self.status.set_text('已取消')
            self.message.set_text('已取消，未保存截图。')
        self.refresh_actions()
        return GLib.SOURCE_REMOVE

    def open_result(self, *_):
        if self.last_result:
            self.launch(self.last_result)

    def launch(self, path):
        file = Gio.File.new_for_path(str(path))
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
        if clip and len(self.timeline.clips) >= MAX_CLIPS:
            self.show_error(f'时间线已满（{MAX_CLIPS} 个片段），无法添加视频。')
        elif clip:
            self.timeline.append(clip)
            self.refresh_list(len(self.timeline.clips) - 1)
            if automatic:
                prefix = '录屏中断，已保留可播放的片段' if partial else '已保存录屏并添加到时间线'
                if partial and self.capture and self.capture.notice:
                    prefix = self.capture.notice
                self.message.set_text(f'{prefix}：{path}')
            else:
                self.message.set_text(f'已导入：{path.name}')
        else:
            label = f'录屏文件已保存，但无法添加到时间线：{path}' if automatic else '无法导入这个视频。'
            self.show_error(label, error)
        self.refresh_actions()
        return GLib.SOURCE_REMOVE

    def append_row(self, index, clip):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.append(self.label(f'{index + 1:02d}', 'index'))
        label = self.label(clip.path.name)
        label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        label.set_tooltip_text(clip.path.name)
        label.set_hexpand(True)
        label.set_xalign(0)
        box.append(label)
        box.append(self.label(f'{clip.start} – {clip.end} 帧', 'subtle'))
        box.append(self.label(f'{clip.duration / FPS:.2f} 秒', 'time'))
        row.set_child(box)
        self.clip_list.append(row)

    def clip_selected(self, _list, row):
        if row is None:
            self.refresh_actions()
            return
        clip = self.timeline.clips[row.get_index()]
        self.cut_point.set_range(clip.start, clip.end)
        self.cut_point.set_value(clip.start + clip.duration // 2)
        self.cut_changed(self.cut_point)
        self.trim_in.set_range(0, max(0, clip.length - 1))
        self.trim_out.set_range(1, clip.length)
        self.trim_in.set_value(clip.start)
        self.trim_out.set_value(clip.end)
        self.refresh_actions()

    def cut_changed(self, slider):
        bounds = slider.get_adjustment()
        lo, hi = int(bounds.get_lower()), int(bounds.get_upper())
        if hi - lo < 2:
            self.cut_label.set_text('不可拆分')
            return
        frame = min(hi - 1, max(lo + 1, round(slider.get_value())))
        if slider.get_value() != frame:
            slider.set_value(frame)
        self.cut_label.set_text(f'{frame} 帧')

    def selected(self):
        row = self.clip_list.get_selected_row()
        if not row:
            self.show_error('请先选择时间线上的片段。')
            return None
        return row.get_index()

    def open_video(self, *_):
        self.select_path('导入视频片段', self.append_clip)

    def open_captions(self, *_):
        index = self.selected()
        if index is None or self.is_busy():
            return
        clip = self.timeline.clips[index]
        # Round inwards. The end frame is exclusive, even for a one-frame selection.
        start = (clip.start * 1000 + FPS - 1) // FPS
        end = clip.end * 1000 // FPS
        try:
            Gio.Subprocess.new(['/usr/local/bin/ming-media-assist', str(clip.path.absolute()),
                                '--start-ms', str(start), '--end-ms', str(end)], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.show_error('无法打开字幕与摘要，请检查媒体助手是否已安装。')

    def split_clip(self, *_):
        index = self.selected()
        if index is None:
            return
        clip = self.timeline.clips[index]
        frame = round(self.cut_point.get_value())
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
        self.count.set_text(f'片段  ·  {len(self.timeline.clips)}')
        for index, clip in enumerate(self.timeline.clips):
            self.append_row(index, clip)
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
