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
    if number not in {"001", "002"}:
        raise OSError("fixture has no unsplit GitHub asset")
    if number == "002" and os.environ.get("MING_OTA_FAIL_SECOND") == "1":
        raise OSError("second GitHub part unavailable")
    payload = (root / "payload").read_bytes()
    data = payload[:size] if number == "001" else payload[-size:]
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
