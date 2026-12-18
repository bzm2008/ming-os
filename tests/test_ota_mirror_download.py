import hashlib
import io
import pytest

from assets import ming_ota_mirrors as mirror

NAME = 'ming-os-27.0.0.iso'
BASE = 'https://github.com/bzm2008/ming-os/releases/download/ota-2700-test/' + NAME
DATA = [b'Ming system ', b'OTA test image\n']
PARTS = [dict(url=f'{BASE}.part{i:03}', size=len(b), sha256=hashlib.sha256(b).hexdigest())
         for i, b in enumerate(DATA, 1)]
GITEE_BASE = 'https://gitee.com/bai-sca/ming-os-updates/releases/download/ota-2700-test/' + NAME
GITEE_PARTS = [part | {'url': f'{GITEE_BASE}.part{i:03}'} for i, part in enumerate(PARTS, 1)]


def test_gitee_prefix_validation_and_candidate_order(tmp_path, capsys):
    import json
    doc = dict(filename=NAME, size=sum(map(len, DATA)), download_url=mirror.PRODUCTION[0] + NAME,
               download_mirrors=[BASE], gitee_parts=GITEE_PARTS[:1], github_parts=PARTS)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    mirror.main(['list', str(path)])
    assert capsys.readouterr().out.splitlines() == ['gitee_parts', 'github_parts', BASE, doc['download_url']]


@pytest.mark.parametrize('change', [
    {'url': GITEE_BASE + '.part002'},
    {'url': GITEE_BASE.replace('bai-sca', 'other') + '.part001'},
    {'url': GITEE_BASE.replace('/ota-2700-test/', '/../') + '.part001'},
    {'url': GITEE_BASE + '.part001?x=1'},
    {'url': GITEE_BASE + '.part001\n'},
    {'url': GITEE_BASE}, {'size': 100000001}, {'size': 0}, {'size': True},
    {'sha256': 'bad'},
])
def test_reject_invalid_gitee_prefix(change):
    with pytest.raises(ValueError):
        mirror.validate_parts([GITEE_PARTS[0] | change], NAME, 100000001, 'gitee')


def test_gitee_size_count_and_tag_boundaries():
    mirror.validate_parts([GITEE_PARTS[0] | {'size': 100000000}], NAME, 100000000, 'gitee')
    parts = [GITEE_PARTS[0] | {'url': f'{GITEE_BASE}.part{i:03}', 'size': 1} for i in range(1, 34)]
    mirror.validate_parts(parts[:32], NAME, 32, 'gitee')
    for invalid in ([], parts, GITEE_PARTS[:1]):
        with pytest.raises(ValueError):
            mirror.validate_parts(invalid, NAME, 1, 'gitee')
    with pytest.raises(ValueError):
        mirror.validate_parts([GITEE_PARTS[0], GITEE_PARTS[1] | {
            'url': GITEE_PARTS[1]['url'].replace('ota-2700-test', 'different'),
        }], NAME, sum(map(len, DATA)), 'gitee')


@pytest.mark.parametrize('existing', [b''.join(DATA), b''.join(DATA) + b'extra'])
def test_gitee_prefix_never_truncates_longer_target(tmp_path, monkeypatch, existing):
    target = tmp_path / 'image.tmp'
    target.write_bytes(existing)
    monkeypatch.setattr(mirror, 'open_asset', lambda *args: pytest.fail('verified prefix needs no network'))
    mirror.download_parts(GITEE_PARTS[:1], target)
    assert target.read_bytes() == existing


def test_bad_gitee_prefix_does_not_truncate_longer_target(tmp_path, monkeypatch):
    target = tmp_path / 'image.tmp'
    data = b'X' + b''.join(DATA)[1:]
    target.write_bytes(data)
    with pytest.raises(ValueError):
        mirror.download_parts(GITEE_PARTS[:1], target)
    assert target.read_bytes() == data


def test_gitee_to_github_preserves_verified_prefix(tmp_path, monkeypatch):
    target = tmp_path / 'image.tmp'
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        data = DATA[0] if url.endswith('001') else DATA[1]
        return io.BytesIO(data[offset:])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    mirror.download_parts(GITEE_PARTS[:1], target)
    assert target.read_bytes() == DATA[0]
    mirror.download_parts(PARTS, target)
    assert target.read_bytes() == b''.join(DATA)
    assert calls == [(GITEE_PARTS[0]['url'], 0), (PARTS[1]['url'], 0)]


@pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
def test_untrusted_gitee_redirects_never_followed(monkeypatch, status):
    response = io.BytesIO()
    response.status = status
    response.headers = {'Location': 'https://release-assets.githubusercontent.com/x'}
    calls = []

    def request(url, offset):
        calls.append(url)
        return response

    monkeypatch.setattr(mirror, 'request', request)
    with pytest.raises(ValueError, match='Gitee redirect'):
        mirror.open_asset(GITEE_PARTS[0]['url'], 0, len(DATA[0]))
    assert calls == [GITEE_PARTS[0]['url']]
    assert response.closed


def test_gitee_nonzero_offset_fails_before_network(monkeypatch):
    monkeypatch.setattr(mirror, 'request', lambda *args: pytest.fail('Gitee cannot resume'))
    with pytest.raises(ValueError, match='byte ranges'):
        mirror.open_asset(GITEE_PARTS[0]['url'], 3, 12)


def response(status, **headers):
    result = io.BytesIO(DATA[0])
    result.status, result.headers = status, headers
    return result


def test_gitee_exported_repositories():
    assert mirror.GITEE_REPOS == (
        'bai-sca/ming-os-updates', 'bai-sca/ming-os-updates-2', 'bai-sca/ming-os-updates-3',
    )
    assert mirror.GITEE_PREFIX == 'https://gitee.com/bai-sca/ming-os-updates/releases/download/'


def test_gitee_global_numbering_through_part032():
    parts = [dict(
        url=f'https://gitee.com/{mirror.GITEE_REPOS[min((i - 1) // 11, 2)]}'
            f'/releases/download/ota-2700-test/{NAME}.part{i:03}',
        size=1, sha256='a' * 64,
    ) for i in range(1, 33)]
    mirror.validate_parts(parts, NAME, 32, 'gitee')
    assert parts[-1]['url'].endswith('.part032')
    with pytest.raises(ValueError):
        mirror.validate_parts(parts, NAME, 31, 'gitee')


@pytest.mark.parametrize('offset', [0, 3])
def test_github_interface_retains_bounded_redirect_and_range(monkeypatch, offset):
    location = 'https://release-assets.githubusercontent.com/github-production-release-asset/test?sig=x'
    headers = {'Content-Length': str(len(DATA[0]) - offset)}
    if offset:
        headers['Content-Range'] = f'bytes {offset}-{len(DATA[0])-1}/{len(DATA[0])}'
    replies = [response(302, Location=location), response(206 if offset else 200, **headers)]
    calls = []

    def request(url, start):
        calls.append((url, start))
        return replies[len(calls) - 1]

    monkeypatch.setattr(mirror, 'request', request)
    with mirror.open_asset(BASE, offset, len(DATA[0])) as opened:
        assert opened is replies[1]
    assert calls == [(BASE, offset), (location, offset)]
    assert all(reply.closed for reply in replies)


@pytest.mark.parametrize('repository', (
    'bai-sca/ming-os-updates', 'bai-sca/ming-os-updates-2', 'bai-sca/ming-os-updates-3',
))
@pytest.mark.parametrize('query', ['', '?download=1&signature=a%2Fb%3D'])
def test_gitee_bounded_redirect_chain(monkeypatch, repository, query):
    name = NAME + '.part001'
    url = f'https://gitee.com/{repository}/releases/download/ota-2700-test/{name}'
    attachment = f'https://gitee.com/{repository}/attach_files/4223720/download/{name}'
    cdn = f'https://foruda.gitee.com/attach_file/1797606354541256653/{name}{query}'
    replies = [response(302, Location=attachment), response(302, Location=cdn),
               response(200, **{'Content-Length': str(len(DATA[0]))})]
    calls = []

    def request(url, offset):
        calls.append((url, offset))
        return replies[len(calls) - 1]

    monkeypatch.setattr(mirror, 'request', request)
    with mirror.open_asset(url, 0, len(DATA[0])) as opened:
        assert opened.read() == DATA[0]
    assert calls == [(url, 0), (attachment, 0), (cdn, 0)]
    assert all(reply.closed for reply in replies)


ATTACHMENT = 'https://gitee.com/bai-sca/ming-os-updates/attach_files/4223720/download/' + NAME + '.part001'
CDN = 'https://foruda.gitee.com/attach_file/1797606354541256653/' + NAME + '.part001'


@pytest.mark.parametrize(('stage', 'location'), [
    (0, ATTACHMENT.replace('ming-os-updates/', 'ming-os-updates-2/')),
    (0, ATTACHMENT.replace('bai-sca', 'other')),
    (0, ATTACHMENT.replace('https:', 'http:')),
    (0, ATTACHMENT.replace('gitee.com/', 'gitee.com.evil.org/')),
    (0, ATTACHMENT.replace('gitee.com/', 'gitee.com@evil.org/')),
    (0, ATTACHMENT.replace('/4223720/', '/not-a-number/')),
    (0, ATTACHMENT.replace('.part001', '.part002')),
    (0, ATTACHMENT + '?download=1'), (0, ATTACHMENT + '#fragment'),
    (0, CDN), (0, '/relative'),
    (1, CDN.replace('https:', 'http:')),
    (1, CDN.replace('foruda.gitee.com/', 'foruda.gitee.com.evil.org/')),
    (1, CDN.replace('foruda.gitee.com/', 'foruda.gitee.com@evil.org/')),
    (1, CDN.replace('foruda.gitee.com/', 'foruda.gitee.com:443/')),
    (1, CDN.replace('/attach_file/', '/other/')),
    (1, CDN.replace('/1797606354541256653/', '/bad-id/')),
    (1, CDN.replace('.part001', '.part002')),
    (1, CDN + '#fragment'), (1, CDN + '?a=1\n'), (1, CDN + '?a=\\evil'),
    (1, ATTACHMENT), (1, 'https://example.org/file'),
])
def test_gitee_rejects_redirect_before_untrusted_request(monkeypatch, stage, location):
    replies = [response(302, Location=ATTACHMENT), response(302, Location=CDN)]
    replies[stage].headers['Location'] = location
    calls = []

    def request(url, offset):
        calls.append(url)
        return replies[len(calls) - 1]

    monkeypatch.setattr(mirror, 'request', request)
    with pytest.raises(ValueError, match='Gitee redirect'):
        mirror.open_asset(GITEE_PARTS[0]['url'], 0, len(DATA[0]))
    assert calls == [GITEE_PARTS[0]['url'], ATTACHMENT][:stage + 1]
    assert replies[stage].closed


@pytest.mark.parametrize(('stage', 'status', 'headers'), [
    (0, 301, {'Location': ATTACHMENT}),
    (1, 307, {'Location': CDN}),
    (1, 200, {'Content-Length': str(len(DATA[0]))}),
    (2, 302, {'Location': CDN + '?third-hop'}),
    (2, 206, {'Content-Length': str(len(DATA[0]))}),
    (2, 200, {'Content-Length': '1'}),
    (2, 200, {}),
])
def test_gitee_rejects_extra_hops_and_bad_response(monkeypatch, stage, status, headers):
    replies = [response(302, Location=ATTACHMENT), response(302, Location=CDN),
               response(200, **{'Content-Length': str(len(DATA[0]))})]
    replies[stage].status, replies[stage].headers = status, headers
    calls = []

    def request(url, offset):
        calls.append(url)
        return replies[len(calls) - 1]

    monkeypatch.setattr(mirror, 'request', request)
    with pytest.raises(ValueError):
        mirror.open_asset(GITEE_PARTS[0]['url'], 0, len(DATA[0]))
    assert len(calls) == stage + 1
    assert replies[stage].closed


def test_three_gitee_repositories_stitch_global_parts(tmp_path, monkeypatch):
    chunks = [b'Ming ', b'system ', b'OTA test image\n']
    parts = [dict(url=f'https://gitee.com/{repo}/releases/download/ota-2700-test/{NAME}.part{i:03}',
                  size=len(data), sha256=hashlib.sha256(data).hexdigest())
             for i, (repo, data) in enumerate(zip(mirror.GITEE_REPOS, chunks), 1)]
    mirror.validate_parts(parts, NAME, sum(map(len, chunks)), 'gitee')
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        return io.BytesIO(chunks[int(url[-3:]) - 1])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    target = tmp_path / 'image.tmp'
    mirror.download_parts(parts, target)
    assert target.read_bytes() == b''.join(chunks)
    assert calls == [(part['url'], 0) for part in parts]
    # Numbering and tag remain global, even when a repository changes.
    for changed in (parts[1]['url'].replace('.part002', '.part001'),
                    parts[1]['url'].replace('ota-2700-test', 'other-tag'),
                    parts[1]['url'].replace('ming-os-updates-2', 'ming-os-updates-4')):
        with pytest.raises(ValueError):
            mirror.validate_parts([parts[0], parts[1] | {'url': changed}, parts[2]],
                                  NAME, sum(map(len, chunks)), 'gitee')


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
