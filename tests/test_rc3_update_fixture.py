"""The signed local update must retain the exact new DEB notice."""
from pathlib import Path
from types import SimpleNamespace
import io
import runpy
import tarfile

import pytest


fixture = SimpleNamespace(**runpy.run_path(str(Path(__file__).resolve().parents[1]/'tools/vm27/update_fixture.py')))
NOTICE_BYTES = (Path(__file__).resolve().parents[1]/'tools/iso27-apps/copyright').read_bytes()
allowed = ['usr/bin/ming-checksum', 'usr/share/ming-checksum/app.py', 'usr/share/ming-checksum/core.py',
           'usr/share/applications/ming-checksum.desktop', 'usr/share/icons/hicolor/scalable/apps/ming-checksum.svg',
           'usr/share/doc/ming-checksum/README.md', fixture.NOTICE]


def inputs(case):
    records = list(allowed)
    if case == 'missing':
        records.pop()
    if case == 'extra':
        records.append('usr/share/doc/ming-checksum/postinst')
    if case == 'duplicate':
        records.append(fixture.NOTICE)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w') as tar:
        for name in records:
            member = tarfile.TarInfo('./'+name)
            data = b'fixture'
            if name == fixture.NOTICE:
                data = NOTICE_BYTES if case != 'altered' else b'new text'
                if case == 'execute':
                    member.mode = 0o755
                if case == 'link':
                    member.type = tarfile.SYMTYPE
                    member.linkname = 'README.md'
                    data = b''
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return raw.getvalue()


@pytest.mark.parametrize('case', ['missing', 'extra', 'duplicate', 'altered', 'link', 'execute'])
def test_unexpected_payload_is_still_blocked(tmp_path, case):
    with pytest.raises(RuntimeError):
        fixture.copy_approved_payload(inputs(case), tmp_path)


def test_exact_payload_and_notice_copied(tmp_path):
    fixture.copy_approved_payload(inputs('exact'), tmp_path)
    assert (tmp_path/fixture.NOTICE).read_bytes() == NOTICE_BYTES
    assert sorted(str(f.relative_to(tmp_path)) for f in tmp_path.rglob('*') if f.is_file()) == sorted(allowed)
