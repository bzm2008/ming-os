"""Design artifact checks and opt-in GTK smoke for the recorder's user entry point."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

APP = Path(__file__).resolve().parents[1] / 'apps' / 'ming-recorder'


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
