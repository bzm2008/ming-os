#!/usr/bin/python3 -I
"""Read only the supported Ming state as its owner, never as root.

No imports from /home, the other slot, or a user-selected XDG path. Never
hand SQLite the real path (a read-only connection can still create sidecars).
"""
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import resource
import sqlite3
import stat
import sys


def check(ok):
    if not ok:
        raise ValueError('unsupported shared state')


def read(home, relative, *, journal=False):
    limit = (16 if journal else 4) * 1024 * 1024
    with ExitStack() as stack:
        def descend(name, parent=None):
            fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            check(info.st_uid == os.getuid())
            return fd

        parent = descend(home)
        device = os.fstat(parent).st_dev
        *dirs, filename = relative.split('/')
        for name in dirs:
            parent = descend(name, parent)
            check(os.fstat(parent).st_dev == device)
        if journal:
            check(not os.fstat(parent).st_mode & 0o077)
            for suffix in ('-wal', '-shm', '-journal'):
                try:
                    os.stat(filename + suffix, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise ValueError('database needs recovery or is busy')
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            check(stat.S_ISREG(info.st_mode) and info.st_dev == device and info.st_nlink == 1
                  and info.st_uid == os.getuid() and 0 < info.st_size <= limit)
            if journal:
                check(not info.st_mode & 0o077)
            data = stream.read(limit + 1)
            after = os.fstat(fd)
            check(len(data) == info.st_size and after.st_ctime_ns == info.st_ctime_ns)
            return data


def unique(pairs):
    value = dict(pairs)
    check(len(value) == len(pairs))
    return value


def version_one(value):
    check(type(value) is int and value == 1)


def validate_settings(data):
    # The shipped writers also emit a sparse, unversioned v1 object.
    # Additive preference keys stay intact. Never normalize or rewrite here.
    for key in ('schema_version', 'version', 'schema'):
        if key in data:
            version_one(data[key])
    for key in ('appearance', 'desktop', 'dock', 'care', 'oobe'):
        check(isinstance(data.get(key, {}), dict))
    dock = data.get('dock', {})
    version_one(dock.get('pinned_version', 1))
    pins = dock.get('pinned', [])
    check(isinstance(pins, list))
    seen = set()
    for item in pins:
        if isinstance(item, list):
            check(len(item) == 2 and isinstance(item[1], str))
            item = item[0]
        check(isinstance(item, str) and bool(item) and item.strip() == item and item not in seen)
        seen.add(item)
    check(isinstance(data.get('oobe', {}).get('completed', False), bool))


def validate_grid(data):
    # Mirror desktop_grid._checked without executing application code. Its
    # writer reconstructs each tile, so additional fields would be lost.
    def label(value, limit):
        return (isinstance(value, str) and value.strip() and len(value) <= limit
                and all(c.isprintable() or c == '　' for c in value))

    check(set(data) == {'version', 'tiles'} and isinstance(data['tiles'], list))
    version_one(data['version'])
    seen, slots = set(), set()
    for tile in data['tiles']:
        check(isinstance(tile, dict) and set(tile) == {'slot', 'apps', 'name'})
        slot, apps = tile['slot'], tile['apps']
        check(type(slot) is int and 0 <= slot < 4096 and slot not in slots)
        slots.add(slot)
        check(isinstance(apps, list) and apps)
        check(label(tile['name'], 24) if len(apps) > 1 else tile['name'] == '')
        for app in apps:
            check(label(app, 255) and '/' not in app and app not in seen and len(seen) < 4096)
            seen.add(app)


def validate_journal(raw):
    # apps/ming-tools/journal.py has no migration or PRAGMA user_version.
    # Compare its actual tables, constraints and partial indexes, including
    # the absence of additional writable objects. No note body is exported.
    expected = [
        'CREATE INDEX by_date ON entries(archived, edited DESC)',
        'CREATE INDEX by_due ON entries(due) WHERE due IS NOT NULL',
        'CREATE TABLE entries ( id INTEGER PRIMARY KEY, body TEXT NOT NULL, '
        'task INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0, '
        'due INTEGER, notified INTEGER NOT NULL DEFAULT 0, edited INTEGER NOT NULL, '
        'revision INTEGER NOT NULL DEFAULT 1 )',
    ]
    with closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(raw)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA temp_store=MEMORY')
        check(db.execute('PRAGMA user_version').fetchone() == (0,))
        check(db.execute('PRAGMA application_id').fetchone() == (0,))
        rows = db.execute('SELECT sql FROM sqlite_schema ORDER BY name LIMIT 4')
        check([' '.join(sql.split()) for sql, in rows] == expected)
        check(db.execute('PRAGMA quick_check(1)').fetchone() == ('ok',))


def inspect(home):
    for relative in ('.config/ming/settings.json', '.config/ming/shell.json',
                     '.config/ming/desktop-grid.json', '.local/state/ming/session.json',
                     '.local/share/ming-tools/journal.sqlite3'):
        journal = relative.endswith('.sqlite3')
        try:
            raw = read(home, relative, journal=journal)
        except FileNotFoundError:
            continue
        if journal:
            validate_journal(raw)
            continue
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                          parse_constant=lambda _: check(False))
        check(isinstance(data, dict))
        if relative.endswith('/desktop-grid.json'):
            validate_grid(data)
        elif relative.endswith('/session.json'):
            version_one(data['schema_version'])
        else:
            validate_settings(data)


if __name__ == '__main__':
    try:
        check(os.getuid() == os.geteuid() != 0 and len(sys.argv) == 2)
        home = Path(sys.argv[1])
        check(home.parent == Path('/home') and home.name not in ('.', '..'))
        resource.setrlimit(resource.RLIMIT_AS, (192 << 20, 192 << 20))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        inspect(home)
    except Exception:
        raise SystemExit(1)
