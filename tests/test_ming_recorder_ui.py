"""Design artifact checks and opt-in GTK smoke for the recorder's user entry point."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parents[1] / 'apps' / 'ming-recorder'


def test_recorder_script_sets_its_name_before_gtk(monkeypatch):
    names = []

    class GtkImport(Exception):
        pass

    class Repository:
        GLib = SimpleNamespace(set_prgname=names.append)

        @property
        def Gtk(self):
            raise GtkImport

        Gdk = Gio = Pango = None

    monkeypatch.setitem(sys.modules, 'gi', SimpleNamespace(require_version=lambda *_: None))
    monkeypatch.setitem(sys.modules, 'gi.repository', Repository())
    with pytest.raises(GtkImport):
        runpy.run_path(str(APP / 'main.py'), run_name='__main__')
    assert names == ['ming-recorder']


def test_open_design_manifest_and_offline_export():
    design = APP / 'design'
    manifest = json.loads((design / 'manifest.json').read_text())
    assert manifest['schemaVersion'] == 'od-design-system-project/v1'
    assert all((design / filename).is_file() for filename in manifest['files'].values())
    export = (design / 'recorder-preview.html').read_text()
    for filename in ('tokens.css', 'preview.css'):
        assert f'<style data-od-inline-asset="{filename}">' in export
    assert '<link ' not in export and '<script ' not in export
    assert '省资源（最高 720p / 15 帧）' in export
    assert '本次未允许' in export
    assert '设计组件示意：控件不连接截取设备。' in export


def test_gtk_recorder_controls_are_mapped_and_safe_at_launch():
    if os.getenv('MING_RECORDER_TEST_GTK') != '1':
        pytest.skip('Run in an isolated GTK4 test display to exercise the native interface.')
    smoke = r"""
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import GLib
from main import Recorder
app=Recorder()
app.register()
app.activate()
errors=[]
def check():
    try:
        assert app.stack.get_mapped() and app.preview.get_mapped()
        controls = app.folder.get_next_sibling()
        assert controls.get_mapped() and controls.get_css_name() == "windowcontrols"
        # The content button padding previously expanded three window controls
        # to almost 200 pixels and the full 64-pixel height of the titlebar.
        assert 0 < controls.get_width() < 160
        assert 0 < controls.get_height() < app.window.get_titlebar().get_height()
        assert app.capture is None and app.screenshot_cancel is None
        assert app.audio.get_selected() == 0 and not app.x11_fallback.get_active()
        assert app.start_button.get_label() == '开始录屏'
        assert app.quality.get_selected() == 0
        assert '本次未允许' in app.x11_fallback.get_label()
        assert not app.pause_button.get_sensitive() and not app.stop_button.get_sensitive()
        app.quality.set_selected(1)
        app.x11_fallback.set_active(True)
        assert '本次已允许' in app.x11_fallback.get_label()
        assert app.capture is None
        app.screenshot_mode.set_active(True)
        assert not app.x11_fallback.get_active()
        assert '本次未允许' in app.x11_fallback.get_label()
        assert app.start_button.get_label() == '开始截图'
        assert app.screenshot_options.get_visible() and not app.pause_button.get_visible()
        app.stack.set_visible_child_name('timeline')
        assert not app.export_button.get_sensitive() and not app.undo_button.get_sensitive()
        assert app.capture is None and app.last_result is None
    except BaseException as e:
        errors.append(e)
    finally:
        app.quit()
    return GLib.SOURCE_REMOVE
GLib.timeout_add(150,check)
app.run()
if errors:
    raise errors[0]
"""
    subprocess.run([sys.executable, '-B', '-c', smoke], cwd=APP, check=True, timeout=15)


@pytest.mark.skipif(os.getenv('MING_RECORDER_TEST_GTK') != '1', reason='Requires isolated Debian GTK4 display')
def test_studio_synthetic_recording_screenshot_and_edit(tmp_path):
    """Run real GTK controls, capture, PNG validation, timeline and export on synthetic input only."""
    smoke = r"""
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from unittest.mock import Mock

import cairo
import main
from gi.repository import GLib
from lib import screenshot
from lib.encoder import video_stats

out = Path(sys.argv[1])
main.RECORD_DIR = out / 'video'
main.SCREENSHOT_DIR = out / 'images'
main.Capture.source_description = staticmethod(lambda: (
    'videotestsrc is-live=true pattern=ball ! video/x-raw,width=320,height=180,framerate=30/1 ! '))
main.Capture.audio_description = lambda self: ''
fixture = out / 'synthetic.png'
surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 640, 360)
from lib.studio_art import illustration
illustration(None, cairo.Context(surface), 640, 360, photo=True)
surface.write_to_png(str(fixture))
portal = Mock()
portal.screenshot.return_value = fixture.as_uri()
screenshot.ScreenshotPortal = Mock(return_value=portal)
screenshot.capture_x11 = Mock(side_effect=AssertionError('No direct screen input in this test'))

def snapshot(name):
    directory = os.environ.get('MING_RECORDER_SHOTS')
    if not directory:
        return
    # Never capture a real desktop even if the opt-in variable leaked to the host.
    display = re.fullmatch(r':([0-9]+)(?:\.0)?', os.environ.get('DISPLAY', ''))
    assert display
    pid = int(Path(f'/tmp/.X{display[1]}-lock').read_text().strip())
    assert Path(f'/proc/{pid}/comm').read_text().strip() == 'Xvfb'
    dest = Path(directory)
    dest.mkdir(exist_ok=True, parents=True)
    subprocess.run(['scrot', '-o', str(dest / f'recorder-{name}.png')], timeout=5, check=True)

app = main.Recorder()
errors = []
sys.excepthook = lambda kind, error, tb: errors.append(error.with_traceback(tb))
app.show_error = lambda message, detail=None: errors.append(AssertionError((message, detail)))
app.register()
app.activate()

def check_size():
    assert 0 < app.window.get_width() <= 1024, app.window.get_width()
    assert 0 < app.window.get_height() <= 768, app.window.get_height()
    adjust = app.stack.get_visible_child().get_vadjustment()
    assert adjust.get_upper() <= adjust.get_page_size() + 1, (adjust.get_upper(), adjust.get_page_size())

def wait_until(condition):
    end = time.monotonic() + 18
    while not condition():
        assert time.monotonic() < end, (app.record_state(), app.message.get_text())
        yield
    yield

def exercise():
    yield
    check_size()
    assert not app.is_busy() and not app.timeline.clips
    snapshot('home')
    app.start_button.emit('clicked')
    yield from wait_until(lambda: app.preview.get_visible_child_name() == 'media')
    assert app.stop_button.get_sensitive() and not app.timeline_mode.get_sensitive()
    yield from wait_until(lambda: app.elapsed.get_text() != '00:00')
    app.pause_button.emit('clicked')
    yield from wait_until(lambda: app.pause_button.get_label() == '继续')
    assert app.record_state() == 'paused'
    app.pause_button.emit('clicked')
    yield from wait_until(lambda: app.record_state() == 'recording')
    check_size()
    snapshot('recording')
    app.stop_button.emit('clicked')
    yield from wait_until(lambda: not app.is_busy() and len(app.timeline.clips) == 1)
    assert int(video_stats(app.last_result)['nb_frames']) > 0
    assert app.edit_result.get_sensitive()
    app.edit_result.emit('clicked')
    yield
    assert app.stack.get_visible_child_name() == 'timeline'
    app.cut_point.set_value(4)
    app.edit_buttons[0].emit('clicked')
    assert len(app.timeline.clips) == 2 and app.timeline.clips[0].end == 4
    app.undo_button.emit('clicked')
    assert len(app.timeline.clips) == 1
    app.redo_button.emit('clicked')
    app.trim_in.set_value(1)
    app.edit_buttons[-1].emit('clicked')
    assert app.timeline.clips[0].start == 1
    yield
    check_size()
    snapshot('edit')
    exported = out / 'export.mp4'
    app.export_to(exported)
    yield from wait_until(lambda: not app.exporting)
    assert int(video_stats(exported)['nb_frames']) == app.timeline.duration
    app.screenshot_mode.set_active(True)
    yield
    check_size()
    assert app.preview.get_visible_child_name() == 'empty'
    app.screenshot_scope.set_selected(1)
    app.start_button.emit('clicked')
    yield from wait_until(lambda: not app.is_busy())
    portal.screenshot.assert_called_once_with('area')
    screenshot.capture_x11.assert_not_called()
    assert app.last_result.read_bytes() == fixture.read_bytes()
    assert app.preview.get_visible_child_name() == 'media'
    check_size()
    snapshot('screenshot')

steps = exercise()
def tick():
    if not errors:
        try:
            next(steps)
            return GLib.SOURCE_CONTINUE
        except StopIteration:
            pass
        except BaseException as error:
            errors.append(error)
    app.quit()
    return GLib.SOURCE_REMOVE
GLib.timeout_add(150, tick)
app.run([])
if errors:
    raise errors[0]
"""
    subprocess.run([sys.executable, '-B', '-c', smoke, str(tmp_path)], cwd=APP, check=True, timeout=75)
