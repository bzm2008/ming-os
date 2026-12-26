"""Write and read through Ming Files across two disposable Linux filesystems."""
from pathlib import Path
import importlib.util
import os
import tempfile
from unittest.mock import patch
import sys

spec = importlib.util.spec_from_file_location('storage', 'assets/ming-storage27.py')
storage = importlib.util.module_from_spec(spec)
sys.modules['storage'] = storage
spec.loader.exec_module(storage)


class Token:
    def raise_if_cancelled(self):
        pass


def space(path, fast):
    info = path.stat()
    fs = os.statvfs(path)
    return storage.Root(path, info.st_dev, info.st_ino, fs.f_blocks*fs.f_frsize,
                        fs.f_bavail*fs.f_frsize, fast, True)


def check():
    assert Path('/.dockerenv').is_file() and os.environ.get('GITHUB_ACTIONS') == 'true'
    with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory(dir='/mnt/ming-qa') as extra:
        source = Path(temp) / '测试文件.bin'
        source.write_bytes(os.urandom(2*storage.MIB + 13))
        fast = Path(extra)
        general = Path(temp) / 'storage'
        general.mkdir()
        roots = (space(general, False), space(fast, True))
        assert roots[0].device != roots[1].device
        # No real disks or configuration. Mock physical eligibility only.
        with patch.object(storage, 'discover', return_value=storage.Inventory(roots, frozenset())):
            uri = storage.copy_file(source.as_uri(), Token())
            dest = fast / source.name
            assert dest.as_uri() == uri and dest.read_bytes() == source.read_bytes()
            try:
                storage.copy_file(source.as_uri(), Token())
            except FileExistsError:
                pass
            else:
                raise AssertionError('duplicate was accepted')
            assert list(fast.iterdir()) == [dest] and dest.read_bytes() == source.read_bytes()
        with patch.object(storage, 'discover', return_value=storage.Inventory(roots[:1], frozenset(), 1)):
            try:
                storage.copy_file(source.as_uri(), Token())
            except ValueError:
                pass
            else:
                raise AssertionError('offline volume not detected')
        assert not list(general.iterdir())
        print('PASS: two filesystems, exact bytes, name collision, offline refusal')


if __name__ == '__main__':
    check()
