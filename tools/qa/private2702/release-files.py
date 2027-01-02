"""Retain the audit inputs from this exact build, without changing the ISO."""
from pathlib import Path
import hashlib
import json
import re
import sys

if not (__debug__ and sys.flags.isolated and Path('/.dockerenv').is_file()):
    raise SystemExit('Only inside the isolated Debian image builder')
out = Path('/out')
src = out / 'sources'
root = Path('/package-check')
sha = lambda data: hashlib.sha256(data).hexdigest()
profile = json.loads((out / 'profile.json').read_bytes())
assert profile['embedded']['version'] in ('27.0.2','27.0.3') and profile['compressed_readback']
assert not profile['ship_authorized'] and not profile['production_signed']
assert sha((src / 'notices.tar.gz').read_bytes()) == profile['notice_archive_sha256']
assert (out / 'build-tools.txt').stat().st_size and (out / 'partition/SHA256SUMS').is_file()
assert len(list(src.glob('*_InRelease'))) == 3
radio = json.loads((out / 'radio-firmware-readback.json').read_bytes())
extra = {}
for package in ('bluez-firmware', 'firmware-libertas', 'firmware-mediatek'):
    known = radio['payloads'][package]['notice_sha256']
    names = set(known)
    for entry in (root / ('var/lib/dpkg/info/' + package + '.list')).read_text().splitlines():
        if entry.startswith(('/usr/lib/firmware/', '/usr/share/doc/' + package + '/')):
            if re.fullmatch(r'(?i)(?:licen[cs]e|copying|copyright|notice|legal|whence|bc[m]-legal|eula)[._a-z0-9+-]*',
                            Path(entry).name) and (root / entry[1:]).is_file():
                names.add(entry[1:])
    for name in sorted(names):
        assert name.startswith(('usr/lib/firmware/', 'usr/share/doc/' + package + '/'))
        assert re.fullmatch(r'[A-Za-z0-9/._+-]+', name) and '..' not in name
        f = root / name
        assert f.resolve().is_relative_to(root) and f.is_file() and 0 < f.stat().st_size <= 4 * 1024**2
        data = f.read_bytes()
        assert b'\0' not in data or name.endswith('.gz') and data.startswith(b'\x1f\x8b')
        if name in known:
            assert known[name] == sha(data)
        if name.endswith('/copyright'):
            continue  # already in the per-package notices archive
        key = 'BCM-LEGAL.txt' if name == 'usr/share/doc/bluez-firmware/BCM-LEGAL.txt' else 'radio-notices/' + name
        if key in extra:
            assert extra[key]['sha256'] == sha(data)
            continue
        target = src / key
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(data)
        extra[key] = dict(path=name, sha256=sha(data), package=package)
assert 'BCM-LEGAL.txt' in extra
with (src / 'radio-notices.json').open('x') as stream:
    json.dump(extra, stream, sort_keys=True, indent=2)
