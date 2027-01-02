"""Cross-module assertions on the integrated candidate, no real installs."""
import importlib.util
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('integrated_store2702', ROOT / 'assets/ming-store.py')
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)
sys.path.insert(0, str(ROOT/'desktop/shell'))
from ming_shell import install_layout27 as desktop_grid, install_shortcuts


def test_receipt_drives_independent_shortcut_and_sound_lifecycles(tmp_path):
    inbox = install_shortcuts.Inbox(home=tmp_path, config=tmp_path/'.config')
    grid = desktop_grid.Layout(('existing',), tmp_path/'layout.json')
    grid.before_manual = inbox.invalidate_manual
    catalog = {'app': SimpleNamespace(app_id='app',desktop_file='/usr/share/applications/app.desktop')}
    item = {'source_id': 'debian-apt', 'app_id': 'example', 'package_name': 'example'}
    absent = (False, None, None)
    installed = (True, '1.0', 'all')

    def run(action='install', *, before=absent, receipt_ok=True, sound=True):
        result = {'provider': item['source_id'], 'app_id': item['app_id'], 'action': action,
                  'ok': receipt_ok, 'state': 'succeeded' if receipt_ok else 'authorization_cancelled',
                  'installed_state': {'installed': True, 'version': installed[1], 'architecture': installed[2]}}
        queued = install_shortcuts.complete_deb('example', action, before, result,
            state=lambda _: installed, desktop=lambda *_: 'app.desktop', inbox=inbox)
        inbox.consume(grid, catalog, validate=lambda app, event: app.desktop_file.endswith('/'+event['desktop_id']))
        cue = Mock()
        jobs = store.StoreJobs(None, None, Mock(), completed_sound=cue)
        jobs._advance = Mock()
        job = {'item': item, 'action': action, 'key': 'example', 'notify': None,
               'state': 'active', 'sound_started_at': time.monotonic() - 8}
        jobs.active = job
        jobs.jobs.append(job)
        jobs._finish(job,result)
        if sound:
            cue.assert_called_once_with('task-complete')
        else:
            cue.assert_not_called()
        return queued

    assert not run(receipt_ok=False, sound=False)
    assert grid.containing('app') is None
    inbox.set_enabled(False)
    assert not run()
    assert grid.containing('app') is None
    inbox.set_enabled(True)
    assert run()
    assert grid.containing('app') is not None
    grid.unpin(('app',))
    # A verified update can complete audibly but must not re-pin a desktop
    # entry that the user deliberately removed.
    assert run('update', before=installed)
    assert grid.containing('app') is None
    assert grid.containing('existing') is not None
