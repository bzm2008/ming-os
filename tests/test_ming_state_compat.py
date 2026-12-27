"""Exercise the actual shipped writers with disposable, synthetic state."""
import json
import os
from pathlib import Path
import runpy
import sqlite3

import pytest


guard = runpy.run_path('assets/ming-state-compat.py')
Journal = runpy.run_path('apps/ming-tools/journal.py')['Journal']
grid = runpy.run_path('desktop/shell/ming_shell/desktop_grid.py')


@pytest.fixture()
def tree(tmp_path):
    config = tmp_path / '.config/ming'
    config.mkdir(parents=True)
    (config/'settings.json').write_text(json.dumps({
        'appearance': {'theme': 'dark'}, 'dock': {'pinned': ['first', 'second']},
        'oobe': {'completed': True}, 'extension': {'keep': 42}}))
    grid['_write'](config/'desktop-grid.json', [grid['Tile'](3, ('first', 'second'), '工具')])
    db = Journal(tmp_path/'.local/share/ming-tools/journal.sqlite3')
    db.create('升级前的便签', task=True)
    db.db.close()
    return tmp_path


def snapshot(home):
    return {p.relative_to(home): (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
            for p in home.rglob('*') if p.is_file() and not p.is_symlink()}


def test_preflight_reads_both_revisions_without_writing(tree):
    for revision in (1, 2):
        before = snapshot(tree)
        guard['inspect'](tree)
        assert before == snapshot(tree)
        db = Journal(tree/'.local/share/ming-tools/journal.sqlite3')
        assert db.fetch(1)['revision'] == revision
        if revision == 1:
            db.change(db.fetch(1), body='新版增加的内容', done=True)
        db.db.close()


@pytest.mark.parametrize('filename, body', [
    ('settings.json', '{"schema_version":2}'),
    ('settings.json', '{"schema_version":true}'),
    ('settings.json', '{"schema_version":2,"schema_version":1}'),
    ('settings.json', '{"dock":{"pinned_version":2}}'),
    ('settings.json', '{"dock":{"pinned":[["x","y","extra"]]}}'),
    ('settings.json', '{"dock":{"pinned":["x","x"]}}'),
    ('settings.json', '{"dock":{"pinned":[{"name":"new"}]}}'),
    ('settings.json', '{"oobe":{"completed":"true"}}'),
    ('settings.json', '{"dock":'),
    ('shell.json', '{"schema_version":3}'),
    ('desktop-grid.json', '{"version":2,"tiles":[]}'),
    ('desktop-grid.json', '{"version":1,"tiles":[{"slot":7,"name":"","apps":["x"],"future":4}]}'),
    ('desktop-grid.json', '{"version":1,"tiles":[{"slot":7,"name":"","apps":["x","x"]}]}'),
    ('desktop-grid.json', '{"version":1,"tiles":[],"future":4}'),
])
def test_incompatible_state_is_preserved(tree, filename, body):
    (tree/'.config/ming'/filename).write_text(body)
    before = snapshot(tree)
    with pytest.raises(ValueError):
        guard['inspect'](tree)
    assert snapshot(tree) == before


@pytest.mark.parametrize('fault', ['version', 'column', 'index', 'busy', 'permissions', 'corrupt'])
def test_rejects_changed_or_incomplete_journals(tree, fault):
    path = tree/'.local/share/ming-tools/journal.sqlite3'
    if fault in ('column', 'version', 'index'):
        db = sqlite3.connect(path)
        db.execute({'column': 'ALTER TABLE entries ADD COLUMN future BLOB',
                    'version': 'PRAGMA user_version=2', 'index': 'DROP INDEX by_due'}[fault])
        db.close()
    elif fault == 'busy':
        Path(str(path) + '-wal').touch()
    elif fault == 'permissions':
        path.chmod(0o644)
    else:
        path.write_bytes(b'not a database')
    before = snapshot(tree)
    with pytest.raises((ValueError, sqlite3.Error)):
        guard['inspect'](tree)
    assert snapshot(tree) == before


@pytest.mark.parametrize('kind', ['linked-folder', 'linked-file', 'fifo', 'oversize', 'session'])
def test_untrusted_paths_and_future_session(tmp_path, kind):
    config = tmp_path/'.config/ming'
    config.mkdir(parents=True)
    path = config/'settings.json'
    if kind == 'linked-folder':
        config.rename(tmp_path/'elsewhere')
        config.symlink_to(tmp_path/'elsewhere')
    elif kind == 'linked-file':
        path.symlink_to('missing')
    elif kind == 'fifo':
        os.mkfifo(path)
    elif kind == 'oversize':
        with path.open('wb') as stream:
            stream.truncate(4 * 1024 * 1024 + 1)
    else:
        session = tmp_path/'.local/state/ming/session.json'
        session.parent.mkdir(parents=True)
        session.write_text('{"schema_version":2}')
    with pytest.raises((ValueError, OSError)):
        guard['inspect'](tmp_path)
