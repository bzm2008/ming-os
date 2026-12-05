#!/usr/bin/python3
import logging
import threading
from datetime import datetime
from pathlib import Path

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gdk, Gio, GLib, Gtk

from lib.capture import Capture
from lib.timeline import FPS, MltBackend, Timeline

APP_ID = 'org.mingos.Recorder'
OUTPUT_DIR = Path.home() / 'Videos' / 'Ming Recorder'


class Recorder(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.timeline = Timeline()
        self.backend = None
        self.capture = None
        self.exporting = False
        self.mlt_lock = threading.Lock()
        self.window = None

    def do_activate(self):
        if self.window is not None:
            self.window.present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title='Ming Recorder')
        self.window.set_default_size(1040, 720)
        self.window.connect('close-request', self.on_close)
        self.build_ui()
        self.window.present()

    def build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        root.add_css_class('recorder-root')
        self.window.set_child(root)

        toolbar = Gtk.Box(spacing=8)
        toolbar.add_css_class('toolbar')
        root.append(toolbar)
        brand = Gtk.Label(label='Ming Recorder')
        brand.add_css_class('brand')
        toolbar.append(brand)
        toolbar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.status = Gtk.Label(label='Ready')
        self.status.set_hexpand(True)
        self.status.set_xalign(0)
        toolbar.append(self.status)
        self.start_button = self.button(toolbar, 'Record', self.start_recording)
        self.pause_button = self.button(toolbar, 'Pause', self.pause_recording)
        self.pause_button.set_sensitive(False)
        self.stop_button = self.button(toolbar, 'Stop', self.stop_recording)
        self.stop_button.set_sensitive(False)
        self.button(toolbar, 'Open video', self.open_video)
        self.export_button = self.button(toolbar, 'Export', self.export)

        content = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        content.set_vexpand(True)
        content.set_position(440)
        root.append(content)
        preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preview_box.add_css_class('preview-area')
        preview_header = Gtk.Box(spacing=8)
        preview_header.append(Gtk.Label(label='PREVIEW'))
        self.record_indicator = Gtk.Label(label='● REC')
        self.record_indicator.add_css_class('record-indicator')
        self.record_indicator.set_visible(False)
        preview_header.append(self.record_indicator)
        preview_box.append(preview_header)
        self.picture = Gtk.Picture()
        self.picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.picture.set_hexpand(True)
        self.picture.set_vexpand(True)
        self.picture.add_css_class('preview-picture')
        preview_box.append(self.picture)
        content.set_start_child(preview_box)

        editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        editor.add_css_class('timeline-area')
        timeline_header = Gtk.Box(spacing=8)
        timeline_header.append(Gtk.Label(label='TIMELINE'))
        self.time_label = Gtk.Label(label='00:00.000')
        self.time_label.set_hexpand(True)
        self.time_label.set_xalign(1)
        timeline_header.append(self.time_label)
        editor.append(timeline_header)
        controls = Gtk.Box(spacing=6)
        for title, action in [('Split', self.split_clip), ('Remove', self.remove_clip),
                              ('Move up', lambda *_: self.move_clip(-1)),
                              ('Move down', lambda *_: self.move_clip(1))]:
            self.button(controls, title, action)
        controls.append(Gtk.Label(label='In frame'))
        self.trim_in = Gtk.SpinButton.new_with_range(0, 1, 1)
        controls.append(self.trim_in)
        controls.append(Gtk.Label(label='Out frame'))
        self.trim_out = Gtk.SpinButton.new_with_range(1, 1, 1)
        controls.append(self.trim_out)
        self.button(controls, 'Apply trim', self.trim_clip)
        editor.append(controls)
        self.clip_list = Gtk.ListBox()
        self.clip_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.clip_list.connect('row-selected', self.clip_selected)
        self.clip_list.add_css_class('clip-list')
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_child(self.clip_list)
        editor.append(scroll)
        content.set_end_child(editor)
        content.set_resize_start_child(True)
        content.set_shrink_end_child(False)

        bottom = Gtk.Box(spacing=8)
        bottom.add_css_class('statusbar')
        self.message = Gtk.Label(label='Screen capture uses the desktop screen-sharing prompt.')
        self.message.set_hexpand(True)
        self.message.set_xalign(0)
        bottom.append(self.message)
        root.append(bottom)
        self.load_style()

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
        chooser = Gtk.FileChooserNative(title=title, transient_for=self.window,
                                        action=Gtk.FileChooserAction.OPEN)
        chooser.add_filter(self.video_filter())
        chooser.connect('response', lambda dialog, response: self.file_response(dialog, response, callback))
        chooser.show()

    @staticmethod
    def video_filter():
        file_filter = Gtk.FileFilter()
        file_filter.set_name('Video files')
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

    def start_recording(self, *_):
        try:
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            self.show_error(str(error))
            return
        name = datetime.now().strftime('Recording %Y-%m-%d %H-%M-%S-%f.mp4')
        self.capture = Capture(
            OUTPUT_DIR / name,
            lambda error: GLib.idle_add(self.record_error, error),
        )
        self.start_button.set_sensitive(False)
        self.status.set_text('Waiting for screen permission…')
        self.message.set_text('Choose a screen or window in the system dialog.')
        self.capture.start()
        GLib.timeout_add(100, self.poll_capture)

    def poll_capture(self):
        if not self.capture:
            return GLib.SOURCE_REMOVE
        state = self.capture.state
        active = state in ('starting', 'recording', 'paused', 'finishing')
        frame = self.capture.preview_frame()
        if frame:
            self.picture.set_paintable(Gdk.MemoryTexture.new(480, 270, Gdk.MemoryFormat.R8G8B8A8, frame, 480 * 4))
        self.start_button.set_sensitive(not active and not self.exporting)
        self.export_button.set_sensitive(not active and not self.exporting)
        self.pause_button.set_sensitive(state in ('recording', 'paused'))
        self.pause_button.set_label('Resume' if state == 'paused' else 'Pause')
        self.stop_button.set_sensitive(state in ('recording', 'paused', 'starting'))
        self.record_indicator.set_visible(state in ('recording', 'paused'))
        labels = {'starting': 'Authorizing capture…', 'recording': 'Recording',
                  'paused': 'Paused', 'finishing': 'Saving MP4…', 'finished': 'Recording saved',
                  'idle': 'Ready', 'error': 'Recording failed'}
        self.status.set_text(labels.get(state, state))
        if state == 'finished':
            self.message.set_text(f'Saved to {self.capture.destination}')
            self.append_clip(self.capture.destination)
        elif state == 'idle':
            self.message.set_text('Recording cancelled.')
        if state in ('finished', 'error', 'idle'):
            self.pause_button.set_sensitive(False)
            self.stop_button.set_sensitive(False)
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def record_error(self, error):
        self.message.set_text(f'Recording failed: {error}')
        return GLib.SOURCE_REMOVE

    def pause_recording(self, *_):
        if not self.capture:
            return
        try:
            self.capture.pause()
        except Exception as error:
            self.record_error(str(error))

    def stop_recording(self, *_):
        if self.capture:
            self.stop_button.set_sensitive(False)
            self.status.set_text('Finishing MP4…')
            self.capture.stop()

    def append_clip(self, path):
        if not self.backend:
            try:
                self.backend = MltBackend()
            except Exception as error:
                self.show_error(str(error))
                return
        self.message.set_text('Inspecting video…')

        def work():
            try:
                with self.mlt_lock:
                    clip = self.backend.import_clip(path)
                GLib.idle_add(self.add_clip, clip)
            except Exception as error:
                GLib.idle_add(self.show_error, str(error))
        threading.Thread(target=work, daemon=True).start()

    def add_clip(self, clip):
        self.timeline.append(clip)
        self.refresh_list(len(self.timeline.clips) - 1)
        self.message.set_text(f'Loaded {clip.path.name}')
        return GLib.SOURCE_REMOVE

    def append_row(self, clip):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(spacing=12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        label = Gtk.Label(label=f'{clip.path.name}    {clip.duration / FPS:.2f}s')
        label.set_hexpand(True)
        label.set_xalign(0)
        box.append(label)
        row.set_child(box)
        self.clip_list.append(row)

    def clip_selected(self, _list, row):
        if row is None:
            return
        clip = self.timeline.clips[row.get_index()]
        self.trim_in.set_range(0, max(0, clip.length - 1))
        self.trim_out.set_range(1, clip.length)
        self.trim_in.set_value(clip.start)
        self.trim_out.set_value(clip.end)

    def selected(self):
        row = self.clip_list.get_selected_row()
        if not row:
            self.show_error('Select a timeline clip first.')
            return None
        return row.get_index()

    def open_video(self, *_):
        self.select_path('Add video clip', self.append_clip)

    def split_clip(self, *_):
        index = self.selected()
        if index is None:
            return
        clip = self.timeline.clips[index]
        frame = clip.start + clip.duration // 2
        if frame <= clip.start or frame >= clip.end:
            self.show_error('Clip must be at least two frames long to split.')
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
            self.show_error('Out frame must be greater than In frame.')
            return
        self.timeline.trim(index, start, end)
        self.refresh_list(index)

    def refresh_list(self, selected):
        while child := self.clip_list.get_first_child():
            self.clip_list.remove(child)
        for clip in self.timeline.clips:
            self.append_row(clip)
        if self.timeline.clips:
            self.clip_list.select_row(self.clip_list.get_row_at_index(max(0, selected)))
        self.update_duration()

    def update_duration(self):
        frames = self.timeline.duration
        self.time_label.set_text(f'{frames // 1800:02d}:{frames // 30 % 60:02d}.{frames % 30 * 1000 // 30:03d}')

    def export(self, *_):
        if not self.timeline.clips:
            self.show_error('Add at least one clip to the timeline first.')
            return
        chooser = Gtk.FileChooserNative(title='Export video', transient_for=self.window,
                                        action=Gtk.FileChooserAction.SAVE)
        chooser.set_current_name('Edited video.mp4')
        chooser.connect('response', self.export_response)
        chooser.show()

    def export_response(self, dialog, response):
        if response == Gtk.ResponseType.ACCEPT:
            file = dialog.get_file()
            if file and file.get_path():
                self.export_to(Path(file.get_path()))
        dialog.destroy()

    def export_to(self, path):
        if self.exporting or (self.capture and self.capture.thread.is_alive()):
            self.show_error('Wait for the current recording or export to finish.')
            return
        self.set_exporting(True)
        self.message.set_text('Exporting MLT timeline…')
        clips = tuple(self.timeline.clips)

        def work():
            try:
                with self.mlt_lock:
                    self.backend.export(clips, path)
                GLib.idle_add(self.export_complete, f'Exported {path}')
            except Exception as error:
                GLib.idle_add(self.export_complete, f'Export failed: {error}')
        threading.Thread(target=work, daemon=True).start()

    def export_complete(self, message):
        self.message.set_text(message)
        self.set_exporting(False)
        return GLib.SOURCE_REMOVE

    def set_exporting(self, exporting):
        self.exporting = exporting
        self.start_button.set_sensitive(not exporting)
        self.export_button.set_sensitive(not exporting)

    def show_error(self, message):
        dialog = Gtk.AlertDialog(message=message)
        dialog.show(self.window)
        self.message.set_text(message)

    def on_close(self, *_):
        if self.exporting:
            self.show_error('Wait for the export to finish before closing.')
            return True
        if self.capture and self.capture.thread.is_alive():
            self.capture.stop()
            return True
        self.window = None
        return False


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(Recorder().run())
