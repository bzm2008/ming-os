import hashlib
import io
import json
import pytest

from assets import ming_ota_mirrors as mirror

NAME = 'ming-os-27.0.0.iso'
BASE = 'https://github.com/bzm2008/ming-os/releases/download/ota-2700-test/' + NAME
DATA = [b'Ming system ', b'OTA test image\n']
PARTS = [dict(url=f'{BASE}.part{i:03}', size=len(b), sha256=hashlib.sha256(b).hexdigest())
         for i, b in enumerate(DATA, 1)]
GITEE_BASE = 'https://gitee.com/bai-sca/ming-os-updates/releases/download/ota-2700-test/' + NAME
GITEE_PARTS = [part | {'url': f'{GITEE_BASE}.part{i:03}'} for i, part in enumerate(PARTS, 1)]


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch):
    monkeypatch.setattr(mirror, 'request', lambda *args: pytest.fail('unexpected network request'))


def test_gitee_prefix_validation_and_candidate_order(tmp_path, capsys):
    r2 = mirror.PRODUCTION[0] + NAME
    second_r2 = mirror.PRODUCTION[0] + 'releases/' + NAME
    second_github = BASE.replace('ota-2700-test', 'ota-2700-backup')
    doc = dict(filename=NAME, size=sum(map(len, DATA)), download_url=mirror.PRODUCTION[0] + NAME,
               url=second_r2,
               download_mirrors=[BASE, r2, mirror.PRODUCTION[1] + NAME, second_r2, second_github, BASE],
               gitee_parts=GITEE_PARTS[:1], github_parts=PARTS)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    mirror.main(['list', str(path)])
    assert capsys.readouterr().out.splitlines() == [
        r2, second_r2, 'gitee_parts', 'github_parts', BASE, second_github,
    ]


@pytest.mark.parametrize(('extra', 'expected'), [
    ({}, [mirror.PRODUCTION[1] + NAME]),
    ({'download_mirrors': [mirror.PRODUCTION[1] + NAME, mirror.PRODUCTION[1] + 'old/' + NAME]},
     [mirror.PRODUCTION[1] + NAME, mirror.PRODUCTION[1] + 'old/' + NAME]),
    ({'gitee_parts': GITEE_PARTS[:1]}, ['gitee_parts']),
    ({'github_parts': PARTS}, ['github_parts']),
    ({'download_mirrors': [BASE, BASE]}, [BASE]),
    ({'gitee_parts': GITEE_PARTS[:1], 'github_parts': PARTS, 'download_mirrors': [BASE]},
     ['gitee_parts', 'github_parts', BASE]),
    ({'download_mirrors': [mirror.PRODUCTION[0] + NAME]}, [mirror.PRODUCTION[0] + NAME]),
    ({'download_url': BASE, 'download_mirrors': [mirror.R2_PREFIX + NAME],
      'gitee_parts': GITEE_PARTS[:1], 'github_parts': PARTS},
     [mirror.R2_PREFIX + NAME, 'gitee_parts', 'github_parts', BASE]),
])
def test_legacy_production_only_without_current_sources(tmp_path, capsys, extra, expected):
    doc = dict(filename=NAME, size=sum(map(len, DATA)), download_url=mirror.PRODUCTION[1] + NAME)
    doc.update(extra)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    mirror.main(['list', str(path)])
    assert capsys.readouterr().out.splitlines() == expected


@pytest.mark.parametrize('field', ['download_url', 'url', 'download_mirrors'])
@pytest.mark.parametrize('invalid', [
    'https://downloads.sca-hub.cn.evil.org/file.iso',
    'https://example.org/file.iso',
    mirror.PRODUCTION[1] + NAME + '#fragment',
])
def test_validate_all_declared_urls_even_when_candidate_would_be_skipped(field, invalid):
    doc = dict(filename=NAME, size=sum(map(len, DATA)), download_url=mirror.PRODUCTION[0] + NAME,
               url=mirror.PRODUCTION[1] + NAME, download_mirrors=[BASE])
    doc[field] = [invalid] if field == 'download_mirrors' else invalid
    with pytest.raises(ValueError):
        mirror.validate_manifest(doc)


@pytest.mark.parametrize('field', ['gitee_parts', 'github_parts'])
def test_r2_candidate_still_validates_declared_parts(field):
    parts = GITEE_PARTS if field == 'gitee_parts' else PARTS
    doc = dict(filename=NAME, size=sum(map(len, DATA)), download_url=mirror.PRODUCTION[0] + NAME)
    doc[field] = [parts[0] | {'url': 'https://example.org/file.iso'}, *parts[1:]]
    with pytest.raises(ValueError):
        mirror.validate_manifest(doc)


@pytest.mark.parametrize('url', [mirror.R2_PREFIX + NAME, mirror.PRODUCTION[1] + NAME, BASE])
def test_manifest_legacy_url_alias(url):
    assert mirror.validate_manifest(dict(filename=NAME, url=url)) == [url]


@pytest.mark.parametrize('null_field', ['download_url', 'url'])
@pytest.mark.parametrize('url', [mirror.R2_PREFIX + NAME, mirror.PRODUCTION[1] + NAME, BASE])
def test_null_primary_alias_is_absent(tmp_path, capsys, null_field, url):
    doc = dict(filename=NAME, download_url=url, url=url)
    doc[null_field] = None
    assert mirror.validate_manifest(doc) == [url]
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    mirror.main(['list', str(path)])
    assert capsys.readouterr().out.splitlines() == [url]


@pytest.mark.parametrize('primaries', [
    {}, {'download_url': None}, {'url': None}, {'download_url': None, 'url': None},
])
def test_manifest_requires_nonnull_primary_even_with_mirrors(primaries):
    with pytest.raises(ValueError, match='missing ISO URL'):
        mirror.validate_manifest(dict(filename=NAME, download_mirrors=[BASE], **primaries))


@pytest.mark.parametrize('field', ['download_url', 'url', 'download_mirrors'])
@pytest.mark.parametrize('invalid', ['', False, 0, [], {}, 'https://example.org/file.iso'])
def test_nonnull_aliases_and_mirrors_still_strict(field, invalid):
    doc = dict(filename=NAME, download_url=mirror.R2_PREFIX + NAME, url=BASE)
    doc[field] = [invalid] if field == 'download_mirrors' else invalid
    with pytest.raises(ValueError):
        mirror.validate_manifest(doc)


def test_null_mirror_is_rejected():
    with pytest.raises(ValueError):
        mirror.validate_manifest(dict(filename=NAME, download_url=BASE, url=None,
                                      download_mirrors=[None]))


@pytest.mark.parametrize('url', [mirror.PRODUCTION[0] + NAME, mirror.PRODUCTION[1] + NAME])
def test_get_production_url_remains_shell_owned(tmp_path, url):
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(dict(filename=NAME, size=sum(map(len, DATA)), download_url=url)))
    with pytest.raises(ValueError, match='not a release candidate'):
        mirror.main(['get', str(path), url, str(tmp_path / 'image.tmp')])
    assert not (tmp_path / 'image.tmp').exists()


@pytest.mark.parametrize('candidate', ['gitee_parts', 'github_parts', BASE])
def test_get_release_candidates_through_main(tmp_path, monkeypatch, candidate):
    payload = b''.join(DATA)
    doc = dict(filename=NAME, size=len(payload), checksum=hashlib.sha256(payload).hexdigest(),
               download_url=mirror.R2_PREFIX + NAME, download_mirrors=[BASE],
               gitee_parts=GITEE_PARTS, github_parts=PARTS)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        data = DATA[int(url[-3:]) - 1] if '.part' in url else payload
        assert size == len(data)
        return io.BytesIO(data[offset:])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    target = tmp_path / 'image.tmp'
    mirror.main(['get', str(path), candidate, str(target)])
    assert target.read_bytes() == payload
    expected_urls = [BASE] if candidate == BASE else [part['url'] for part in doc[candidate]]
    assert calls == [(url, 0) for url in expected_urls]


def test_r2_prefix_preserves_production_interface():
    assert mirror.R2_PREFIX == 'https://downloads.sca-hub.cn/'
    assert mirror.PRODUCTION == (mirror.R2_PREFIX, 'https://ming.sca-hub.cn/')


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
    assert mirror.download_parts(GITEE_PARTS[:1], target) is False
    assert target.read_bytes() == existing


@pytest.mark.parametrize('parts', [GITEE_PARTS, PARTS])
def test_bad_cached_part_is_repaired_and_later_parts_reused(tmp_path, monkeypatch, parts):
    target = tmp_path / 'image.tmp'
    data = b'X' + b''.join(DATA)[1:]
    target.write_bytes(data)
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset, size))
        return io.BytesIO(DATA[0])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    mirror.download_parts(parts, target)
    assert calls == [(parts[0]['url'], 0, len(DATA[0]))]
    assert target.read_bytes() == b''.join(DATA)


def test_bad_gitee_prefix_repair_preserves_longer_target(tmp_path, monkeypatch):
    target = tmp_path / 'image.tmp'
    tail = DATA[1] + b'extra'
    target.write_bytes(b'X' * len(DATA[0]) + tail)
    monkeypatch.setattr(mirror, 'open_asset', lambda *args: io.BytesIO(DATA[0]))
    assert mirror.download_parts(GITEE_PARTS[:1], target) is True
    assert target.read_bytes() == DATA[0] + tail


@pytest.mark.parametrize('damaged', [False, True])
@pytest.mark.parametrize('whole', [False, True])
def test_github_overlong_cache_truncated_after_all_parts_verified(tmp_path, monkeypatch, damaged, whole):
    payload = b''.join(DATA)
    parts = [dict(url=BASE, size=len(payload), sha256=hashlib.sha256(payload).hexdigest())] if whole else PARTS
    target = tmp_path / 'image.tmp'
    target.write_bytes((b'X' + payload[1:] if damaged else payload) + b'x')
    calls = []

    def fetch(url, offset, size):
        # Keep the tail until every signed part has passed validation.
        assert target.read_bytes().endswith(b'x')
        calls.append((url, offset))
        return io.BytesIO(payload if whole else DATA[0])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    transferred = mirror.download_parts(parts, target)
    assert target.read_bytes() == payload
    assert transferred is damaged
    assert calls == ([(parts[0]['url'], 0)] if damaged else [])


@pytest.mark.parametrize('candidate', ['gitee_parts', 'github_parts', BASE])
@pytest.mark.parametrize('state', ['cached', 'overlong', 'missing', 'corrupt'])
def test_get_reports_cache_only_for_pure_local_reuse(tmp_path, monkeypatch, capsys, candidate, state):
    payload = b''.join(DATA)
    doc = dict(filename=NAME, download_url=BASE, size=len(payload),
               checksum=hashlib.sha256(payload).hexdigest(),
               gitee_parts=GITEE_PARTS, github_parts=PARTS)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    target = tmp_path / 'image.tmp'
    existing = {'cached': payload, 'overlong': payload + b'x',
                'corrupt': b'X' + payload[1:] + b'x'}
    if state in existing:
        target.write_bytes(existing[state])
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        data = payload if url == BASE else DATA[int(url[-3:]) - 1]
        return io.BytesIO(data[offset:])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    mirror.main(['get', str(path), candidate, str(target)])
    assert capsys.readouterr().out == ('cache\n' if state in ('cached', 'overlong') else '')
    assert bool(calls) is (state in ('missing', 'corrupt'))
    assert target.read_bytes() == payload


@pytest.mark.parametrize('parts', [GITEE_PARTS, PARTS])
@pytest.mark.parametrize('count', [1, 2])
@pytest.mark.parametrize('extra_size', [0, 1])
def test_explicit_iso_size_controls_cache_truncation(tmp_path, parts, count, extra_size):
    payload = b''.join(DATA)
    iso_size = len(payload) + extra_size
    target = tmp_path / 'image.tmp'
    existing = payload + b'x'
    target.write_bytes(existing)
    assert mirror.download_parts(parts[:count], target, iso_size=iso_size) is False
    assert target.read_bytes() == (payload if count == 2 and extra_size == 0 else existing)


@pytest.mark.parametrize('damaged', [False, True])
def test_main_partial_gitee_keeps_later_cache(tmp_path, monkeypatch, capsys, damaged):
    payload = b''.join(DATA)
    doc = dict(filename=NAME, download_url=mirror.R2_PREFIX + NAME,
               size=len(payload), gitee_parts=GITEE_PARTS[:1])
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    target = tmp_path / 'image.tmp'
    target.write_bytes((b'X' + payload[1:] if damaged else payload) + b'x')
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        return io.BytesIO(DATA[0])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    mirror.main(['get', str(path), 'gitee_parts', str(target)])
    assert target.read_bytes() == payload + b'x'
    assert calls == ([(GITEE_PARTS[0]['url'], 0)] if damaged else [])
    assert capsys.readouterr().out == ('' if damaged else 'cache\n')


@pytest.mark.parametrize('source', ['gitee_parts', 'github_parts'])
@pytest.mark.parametrize('failure', ['unavailable', 'short', 'hash', 'overlong-header'])
def test_failed_asset_keeps_later_cache_and_emits_no_success(tmp_path, monkeypatch, capsys, failure, source):
    payload = b''.join(DATA)
    doc = dict(filename=NAME, download_url=BASE, size=len(payload),
               gitee_parts=GITEE_PARTS, github_parts=PARTS)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    target = tmp_path / 'image.tmp'
    target.write_bytes(DATA[0] + b'X' * len(DATA[1]) + b'x')
    replies = []
    calls = []

    def request(url, offset):
        calls.append((url, offset))
        if failure == 'unavailable':
            raise OSError('unavailable fixture')
        size = len(DATA[1])
        body = DATA[1][:2] if failure == 'short' else b'X' * size
        result = io.BytesIO(body)
        result.status = 200
        result.headers = {'Content-Length': str(size + 1 if failure == 'overlong-header' else size)}
        replies.append(result)
        return result

    monkeypatch.setattr(mirror, 'request', request)
    with pytest.raises((OSError, ValueError)):
        mirror.main(['get', str(path), source, str(target)])
    assert capsys.readouterr().out == ''
    assert calls == [(doc[source][1]['url'], 0)]
    assert target.read_bytes().startswith(DATA[0])
    assert target.read_bytes()[len(payload):] == b'x'
    assert target.read_bytes() != payload
    assert all(reply.closed for reply in replies)


@pytest.mark.parametrize('failure', ['unavailable', 'bad-response'])
def test_bad_gitee_cache_repair_failure_keeps_tail_and_is_bounded(tmp_path, monkeypatch, failure):
    target = tmp_path / 'image.tmp'
    data = DATA[0] + b'X' * len(DATA[1]) + b'later cached data'
    target.write_bytes(data)
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        if failure == 'unavailable':
            raise OSError('offline fixture')
        return io.BytesIO(b'X' * size)

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    with pytest.raises((OSError, ValueError)):
        mirror.download_parts(GITEE_PARTS, target)
    assert calls == [(GITEE_PARTS[1]['url'], 0)]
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


@pytest.mark.parametrize('completed', [0, 1])
def test_bad_r2_prefix_gitee_failure_github_resume_restarts_once(tmp_path, monkeypatch, completed):
    target = tmp_path / 'image.tmp'
    prefix = b''.join(DATA[:completed])
    existing = prefix + b'X' + DATA[completed][1:2]
    target.write_bytes(existing)
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        if url.startswith(mirror.GITEE_PREFIX):
            raise OSError('Gitee unavailable fixture')
        return io.BytesIO(DATA[int(url[-3:]) - 1][offset:])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    with pytest.raises(OSError):
        mirror.download_parts(GITEE_PARTS, target)
    assert target.read_bytes() == existing
    mirror.download_parts(PARTS, target)
    assert target.read_bytes() == b''.join(DATA)
    assert calls[:3] == [
        (GITEE_PARTS[completed]['url'], 0),
        (PARTS[completed]['url'], 2),
        (PARTS[completed]['url'], 0),
    ]
    assert [offset for url, offset in calls if url == PARTS[completed]['url']] == [2, 0]


@pytest.mark.parametrize('outcome', ['valid', 'bad-hash', 'short', 'unavailable'])
def test_github_resume_restart_preserves_prefix_and_later_cache(tmp_path, monkeypatch, outcome):
    target = tmp_path / 'image.tmp'
    target.write_bytes(DATA[0] + b'X' + DATA[1][1:2])
    tail = b'later cached bytes'
    calls = []

    def fetch(url, offset, size):
        assert url == PARTS[1]['url']
        calls.append(offset)
        if offset:
            # Later bytes may appear before the retry. Rewinding the part must
            # preserve them even if the repair fails.
            with target.open('r+b') as cached:
                cached.seek(len(b''.join(DATA)))
                cached.write(tail)
            return io.BytesIO(DATA[1][offset:])
        if outcome == 'unavailable':
            raise OSError('unavailable fixture')
        if outcome == 'short':
            return io.BytesIO(DATA[1][:3])
        return io.BytesIO(b'X' * size if outcome == 'bad-hash' else DATA[1])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    if outcome == 'valid':
        mirror.download_parts(PARTS, target)
        assert target.read_bytes() == b''.join(DATA)
    else:
        with pytest.raises(ValueError if outcome == 'bad-hash' else OSError):
            mirror.download_parts(PARTS, target)
    assert calls == [2, 0]
    assert target.read_bytes().startswith(DATA[0])
    assert target.read_bytes()[len(b''.join(DATA)):] == (b'' if outcome == 'valid' else tail)


@pytest.mark.parametrize('existing', [b'', b'X' * len(DATA[1])])
def test_github_zero_offset_bad_response_has_single_attempt(tmp_path, monkeypatch, existing):
    target = tmp_path / 'image.tmp'
    target.write_bytes(DATA[0] + existing)
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        return io.BytesIO(b'X' * size)

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    with pytest.raises(ValueError, match='part checksum mismatch'):
        mirror.download_parts(PARTS, target)
    assert calls == [(PARTS[1]['url'], 0)]
    assert target.read_bytes() == DATA[0]


@pytest.mark.parametrize('failure', ['short', 'unavailable'])
def test_github_resume_incomplete_response_does_not_restart(tmp_path, monkeypatch, failure):
    target = tmp_path / 'image.tmp'
    existing = DATA[0] + b'X' + DATA[1][1:2]
    target.write_bytes(existing)
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        if failure == 'unavailable':
            raise OSError('unavailable fixture')
        return io.BytesIO(DATA[1][offset:offset + 1])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    with pytest.raises(OSError):
        mirror.download_parts(PARTS, target)
    assert calls == [(PARTS[1]['url'], 2)]
    assert target.read_bytes().startswith(existing)


def test_github_whole_asset_bad_prefix_restarts_through_main(tmp_path, monkeypatch):
    payload = b''.join(DATA)
    doc = dict(filename=NAME, download_url=BASE, url=None, size=len(payload),
               checksum=hashlib.sha256(payload).hexdigest())
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(doc))
    target = tmp_path / 'image.tmp'
    target.write_bytes(b'X' + payload[1:2])
    calls = []

    def fetch(url, offset, size):
        assert url == BASE and size == len(payload)
        calls.append(offset)
        return io.BytesIO(payload[offset:])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    mirror.main(['get', str(path), BASE, str(target)])
    assert calls == [2, 0]
    assert target.read_bytes() == payload


@pytest.mark.parametrize('completed', [0, 1])
def test_gitee_incomplete_part_restarts_without_range(tmp_path, monkeypatch, completed):
    target = tmp_path / 'image.tmp'
    prefix = b''.join(DATA[:completed])
    target.write_bytes(prefix + DATA[completed][:3])
    calls = []

    def fetch(url, offset, size):
        assert target.read_bytes().startswith(prefix)
        calls.append((url, offset, size))
        return io.BytesIO(DATA[int(url[-3:]) - 1])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    mirror.download_parts(GITEE_PARTS, target)
    assert target.read_bytes() == b''.join(DATA)
    assert calls == [(part['url'], 0, part['size']) for part in GITEE_PARTS[completed:]]


@pytest.mark.parametrize('failure', ['short', 'interrupted'])
def test_gitee_interrupted_part_restarts_on_next_call(tmp_path, monkeypatch, failure):
    target = tmp_path / 'image.tmp'
    target.write_bytes(DATA[0])
    calls = []

    class Interrupted(io.BytesIO):
        def read(self, size):
            if self.tell():
                raise OSError('interrupted fixture')
            return super().read(size)

    def fetch(url, offset, size):
        calls.append((url, offset))
        if len(calls) == 1:
            stream = Interrupted if failure == 'interrupted' else io.BytesIO
            return stream(DATA[1][:3])
        return io.BytesIO(DATA[1])

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    with pytest.raises(OSError):
        mirror.download_parts(GITEE_PARTS, target)
    assert target.read_bytes() == DATA[0] + DATA[1][:3]
    mirror.download_parts(GITEE_PARTS, target)
    assert target.read_bytes() == b''.join(DATA)
    assert calls == [(GITEE_PARTS[1]['url'], 0)] * 2


def test_gitee_partial_restart_failure_preserves_verified_prefix(tmp_path, monkeypatch):
    target = tmp_path / 'image.tmp'
    existing = DATA[0] + DATA[1][:3]
    target.write_bytes(existing)
    calls = []

    def fetch(url, offset, size):
        calls.append((url, offset))
        raise OSError('unavailable fixture')

    monkeypatch.setattr(mirror, 'open_asset', fetch)
    with pytest.raises(OSError):
        mirror.download_parts(GITEE_PARTS, target)
    assert calls == [(GITEE_PARTS[1]['url'], 0)]
    assert target.read_bytes() == existing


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
