import hashlib
import io
import pytest

from assets import ming_ota_mirrors as mirror

NAME = 'ming-os-27.0.0.iso'
BASE = 'https://github.com/bzm2008/ming-os/releases/download/ota-2700-test/' + NAME
DATA = [b'Ming system ', b'OTA test image\n']
PARTS = [dict(url=f'{BASE}.part{i:03}', size=len(b), sha256=hashlib.sha256(b).hexdigest())
         for i, b in enumerate(DATA, 1)]


def test_resume_across_parts(tmp_path, monkeypatch):
    target = tmp_path / 'image.tmp'
    target.write_bytes(DATA[0] + DATA[1][:3])
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset, size))
        return io.BytesIO(DATA[1][offset:])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    mirror.download_parts(PARTS, target)
    assert calls == [(PARTS[1]['url'], 3, len(DATA[1]))]
    assert target.read_bytes() == b''.join(DATA)


def test_corrupt_part_is_not_resumed_into_production(tmp_path, monkeypatch):
    target = tmp_path / 'image.tmp'
    target.write_bytes(DATA[0])
    monkeypatch.setattr(mirror, 'open_asset', lambda *args: io.BytesIO(b'x' * len(DATA[1])))
    with pytest.raises(ValueError):
        mirror.download_parts(PARTS, target)
    assert target.read_bytes() == DATA[0]


@pytest.mark.parametrize('url', [BASE + '.part002', BASE.replace('bzm2008', 'someone'),
    BASE.replace('ota-2700-test', '..'), BASE + '.part001?x', BASE + '.part001\n'])
def test_reject_wrong_part_url(url):
    with pytest.raises(ValueError):
        mirror.validate_parts([PARTS[0] | {'url': url}, PARTS[1]], NAME, sum(map(len, DATA)))


@pytest.mark.parametrize('location', ['http://release-assets.githubusercontent.com/x',
    'https://release-assets.githubusercontent.com.example.org/x',
    'https://release-assets.githubusercontent.com@evil.org/x', 'https://example.org/x'])
def test_redirect_rejected_before_second_request(location, monkeypatch):
    class Redirect(io.BytesIO):
        status = 302
        headers = {'Location': location}
    calls = []

    def request(url, offset):
        calls.append(url)
        return Redirect()

    monkeypatch.setattr(mirror, 'request', request)
    with pytest.raises(ValueError):
        mirror.open_asset(BASE, 0, 10)
    assert calls == [BASE]
