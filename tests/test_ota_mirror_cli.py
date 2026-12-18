"""Exercise the generated OTA CLI with the real multipart download helper."""

import ast
import hashlib
import json
from pathlib import Path

import pytest

from test_ota_domain_migration import cli, manifest, write_source, PAYLOAD, DIGEST


FIRST = b"Ming system "
ISO_URL = (
    "https://github.com/bzm2008/ming-os/releases/download/"
    "ota-2700/ming-os-27.0.0.iso"
)
BACKUP_URL = "https://downloads.sca-hub.cn/backup.iso"
GITEE_URL = "https://gitee.com/bai-sca/ming-os-updates/releases/download/ota-2700/ming-os-27.0.0.iso"
HELPER = Path(__file__).resolve().parents[1] / "assets/ming_ota_mirrors.py"


@pytest.fixture
def mirror_cli(cli, tmp_path):
    source = HELPER.read_text(encoding="utf-8")
    function = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "open_asset"
    )
    # Replace only transport. Validation, hashing, partial-file handling, helper
    # argument parsing, and CLI candidate selection all run as shipped.
    transport = '''def open_asset(url, offset, size):
    import io
    root = Path(os.environ["MING_OTA_FIXTURE"])
    with (root / "asset-requests").open("a") as log:
        log.write(json.dumps(dict(url=url, offset=offset, size=size)) + "\\n")
    number = url.rsplit(".part", 1)[-1]
    if number not in {"001", "002", "003"}:
        raise OSError("fixture has no unsplit GitHub asset")
    if url.startswith("https://gitee.com/") and offset:
        raise ValueError("Gitee byte ranges are unsupported")
    if url in json.loads(os.environ.get("MING_OTA_FAIL_ASSETS", "[]")):
        raise OSError("fixture asset unavailable")
    if url.startswith("https://gitee.com/") and os.environ.get("MING_OTA_FAIL_GITEE") == "1":
        raise OSError("Gitee unavailable")
    if number == "002" and os.environ.get("MING_OTA_FAIL_SECOND") == "1":
        raise OSError("second GitHub part unavailable")
    payload = (root / "payload").read_bytes()
    data = payload[:size] if number == "001" else payload[-size:]
    if (root / "asset-payloads.json").exists():
        data = bytes.fromhex(json.loads((root / "asset-payloads.json").read_text())[url])
    if url.startswith("https://gitee.com/") and os.environ.get("MING_OTA_BAD_GITEE") == "1":
        data = b"X" * size
    assert size == len(data) and 0 <= offset <= size
    return io.BytesIO(data[offset:])
'''
    lines = source.splitlines(keepends=True)
    helper = tmp_path / "ming_ota_mirrors.py"
    helper.write_text(
        "".join(lines[:function.lineno - 1])
        + transport
        + "".join(lines[function.end_lineno:]),
        encoding="utf-8",
    )
    script = tmp_path / "ming-update"
    shell = script.read_text(encoding="utf-8")
    assert str(HELPER) in shell
    script.write_text(shell.replace(str(HELPER), str(helper)), encoding="utf-8")
    return cli


def github_manifest(**extra):
    parts = [
        {"url": ISO_URL + f".part{number:03d}", "size": len(data),
         "sha256": hashlib.sha256(data).hexdigest()}
        for number, data in enumerate((FIRST, PAYLOAD[len(FIRST):]), 1)
    ]
    return manifest(download_url=ISO_URL, github_parts=parts, **extra)


def asset_requests(tmp_path):
    return [json.loads(line) for line in (tmp_path / "asset-requests").read_text().splitlines()]


def assert_downloaded(tmp_path, source, url):
    target = tmp_path / "cache/ming-os-27.0.0.iso"
    assert target.read_bytes() == PAYLOAD
    assert hashlib.sha256(target.read_bytes()).hexdigest() == DIGEST
    state = json.loads((tmp_path / "config/state.json").read_text())
    assert state["status"] == "downloaded"
    assert state["source"] == source
    assert state["download_url"] == url
    assert state["checksum"] == DIGEST
    assert Path(state["iso_path"]) == target


def test_cli_downloads_two_github_parts(mirror_cli, tmp_path):
    write_source(tmp_path, "github", github_manifest())
    checked = mirror_cli("check")
    assert checked.returncode == 0, checked.stderr
    result = mirror_cli("download")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "github", ISO_URL + ".part001")
    assert asset_requests(tmp_path) == [
        {"url": ISO_URL + ".part001", "offset": 0, "size": len(FIRST)},
        {"url": ISO_URL + ".part002", "offset": 0, "size": len(PAYLOAD) - len(FIRST)},
    ]
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee", "github"]
    assert (tmp_path / "downloads").read_text() == ""


def test_cli_resumes_on_production_after_second_part_fails(mirror_cli, tmp_path):
    write_source(tmp_path, "github", github_manifest())
    write_source(tmp_path, "production", manifest(download_url=BACKUP_URL))
    checked = mirror_cli("check")
    assert checked.returncode == 0, checked.stderr
    result = mirror_cli("download", MING_OTA_FAIL_SECOND="1")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "production", BACKUP_URL)
    assert asset_requests(tmp_path) == [
        {"url": ISO_URL + ".part001", "offset": 0, "size": len(FIRST)},
        {"url": ISO_URL + ".part002", "offset": 0, "size": len(PAYLOAD) - len(FIRST)},
        {"url": ISO_URL, "offset": len(FIRST), "size": len(PAYLOAD)},
    ]
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee", "github", "production"]
    # The shared wget fixture succeeds only when it sees the preserved FIRST
    # bytes in the partial target before appending the remainder.
    assert (tmp_path / "downloads").read_text().splitlines() == ["backup.iso"]


def test_cli_rejects_bad_whole_iso_sha_without_state(mirror_cli, tmp_path):
    write_source(tmp_path, "github", github_manifest(checksum="0" * 64))
    checked = mirror_cli("check")
    assert checked.returncode == 0, checked.stderr
    state = tmp_path / "config/state.json"
    state.write_text(json.dumps({"status": "downloaded", "checksum": DIGEST}))
    result = mirror_cli("download")
    assert result.returncode != 0
    assert not state.exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()
    requests = asset_requests(tmp_path)
    assert [entry["url"] for entry in requests] == [
        ISO_URL + ".part001", ISO_URL + ".part002", ISO_URL,
    ]
    assert requests[-1]["offset"] == 0  # Invalid assembled bytes were discarded.
    assert (tmp_path / "downloads").read_text() == ""
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee", "github", "production"]


def gitee_manifest(*, prefix=True, **extra):
    doc = github_manifest(**extra)
    doc["gitee_parts"] = [part | {"url": part["url"].replace(ISO_URL, GITEE_URL)}
                          for part in doc["github_parts"][:1 if prefix else 2]]
    return doc


def test_cli_gitee_prefix_then_github(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest())
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL + ".part001")
    assert [entry["url"] for entry in asset_requests(tmp_path)] == [
        GITEE_URL + ".part001", ISO_URL + ".part002",
    ]
    assert (tmp_path / "downloads").read_text() == ""


def test_cli_gitee_complete_image(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest(prefix=False))
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", GITEE_URL + ".part001")
    assert [entry["url"] for entry in asset_requests(tmp_path)] == [
        GITEE_URL + ".part001", GITEE_URL + ".part002",
    ]


@pytest.mark.parametrize("failure", ["MING_OTA_FAIL_GITEE", "MING_OTA_BAD_GITEE"])
def test_cli_gitee_failure_falls_back_to_github(mirror_cli, tmp_path, failure):
    write_source(tmp_path, "gitee", gitee_manifest())
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", **{failure: "1"})
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL + ".part001")
    assert [entry["url"] for entry in asset_requests(tmp_path)] == [
        GITEE_URL + ".part001", ISO_URL + ".part001", ISO_URL + ".part002",
    ]


def test_cli_gitee_github_production_preserve_prefix(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest(download_mirrors=[BACKUP_URL]))
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_FAIL_SECOND="1")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", BACKUP_URL)
    assert asset_requests(tmp_path) == [
        {"url": GITEE_URL + ".part001", "offset": 0, "size": len(FIRST)},
        {"url": ISO_URL + ".part002", "offset": 0, "size": len(PAYLOAD) - len(FIRST)},
        {"url": ISO_URL, "offset": len(FIRST), "size": len(PAYLOAD)},
    ]
    assert (tmp_path / "downloads").read_text().splitlines() == ["backup.iso"]
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee"]


def test_cli_gitee_prefix_keeps_longer_partial(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest())
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    existing = FIRST + PAYLOAD[len(FIRST):len(FIRST) + 3]
    target.write_bytes(existing)
    result = mirror_cli("download")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL + ".part001")
    assert asset_requests(tmp_path) == [
        {"url": ISO_URL + ".part002", "offset": 3, "size": len(PAYLOAD) - len(FIRST)},
    ]


def test_cli_bad_gitee_whole_sha_never_creates_state(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest(prefix=False, checksum="0" * 64))
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download")
    assert result.returncode != 0
    assert not (tmp_path / "config/state.json").exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()


def test_cli_gitee_prefix_alone_never_marks_downloaded(mirror_cli, tmp_path):
    doc = gitee_manifest()
    del doc["github_parts"]
    write_source(tmp_path, "gitee", doc)
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download")
    assert result.returncode != 0
    assert not (tmp_path / "config/state.json").exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()
    assert (tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp").read_bytes() == FIRST


def test_cli_gitee_nonzero_offset_falls_back_without_losing_bytes(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest())
    assert mirror_cli("check").returncode == 0
    (tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp").write_bytes(FIRST[:3])
    result = mirror_cli("download")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL + ".part001")
    assert [(entry["url"], entry["offset"]) for entry in asset_requests(tmp_path)] == [
        (GITEE_URL + ".part001", 3), (ISO_URL + ".part001", 3), (ISO_URL + ".part002", 0),
    ]


@pytest.mark.parametrize('fallback', ['none', 'github', 'production', 'bad-part'])
def test_cli_stitches_three_gitee_repositories(mirror_cli, tmp_path, fallback):
    chunks = [b'Ming ', b'system ', PAYLOAD[len(FIRST):]]
    repos = ('bai-sca/ming-os-updates', 'bai-sca/ming-os-updates-2', 'bai-sca/ming-os-updates-3')
    parts = [dict(url=f'https://gitee.com/{repo}/releases/download/ota-2700/ming-os-27.0.0.iso.part{i:03}',
                  size=len(data), sha256=hashlib.sha256(data).hexdigest())
             for i, (repo, data) in enumerate(zip(repos, chunks), 1)]
    doc = github_manifest(download_mirrors=[BACKUP_URL])
    doc['gitee_parts'] = parts
    payloads = {part['url']: data.hex() for part, data in zip(parts, chunks)}
    payloads.update({ISO_URL + '.part001': FIRST.hex(), ISO_URL + '.part002': chunks[2].hex()})
    (tmp_path / 'asset-payloads.json').write_text(json.dumps(payloads))
    failures = []
    if fallback in ('github', 'production'):
        failures.append(parts[2]['url'])
    if fallback == 'production':
        failures.append(ISO_URL + '.part002')
    if fallback == 'bad-part':
        parts[2]['sha256'] = '0' * 64
    write_source(tmp_path, 'gitee', doc)
    assert mirror_cli('check').returncode == 0
    result = mirror_cli('download', MING_OTA_FAIL_ASSETS=json.dumps(failures))
    assert result.returncode == 0, result.stderr
    expected_url = (parts[0]['url'] if fallback == 'none' else
                    BACKUP_URL if fallback == 'production' else ISO_URL + '.part001')
    assert_downloaded(tmp_path, 'gitee', expected_url)
    expected = [(part['url'], 0) for part in parts]
    if fallback != 'none':
        expected.append((ISO_URL + '.part002', 0))
    if fallback == 'production':
        expected.append((ISO_URL, len(FIRST)))
    assert [(entry['url'], entry['offset']) for entry in asset_requests(tmp_path)] == expected
    assert (tmp_path / 'downloads').read_text().splitlines() == (
        ['backup.iso'] if fallback == 'production' else []
    )
