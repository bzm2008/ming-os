"""Exercise the generated OTA CLI with the real multipart download helper."""

import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from test_ota_domain_migration import cli, manifest, write_source, PAYLOAD, DIGEST


FIRST = b"Ming system "
ISO_URL = (
    "https://github.com/bzm2008/ming-os/releases/download/"
    "ota-2700/ming-os-27.0.0.iso"
)
BACKUP_URL = "https://downloads.sca-hub.cn/backup.iso"
LEGACY_URL = "https://ming.sca-hub.cn/legacy.iso"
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
    with (root / "transfer-order").open("a") as log:
        log.write(url + "\\n")
    if url == "https://github.com/bzm2008/ming-os/releases/download/ota-2700/ming-os-27.0.0.iso" and os.environ.get("MING_OTA_FULL_GITHUB") == "1":
        return io.BytesIO((root / "payload").read_bytes()[offset:])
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
    # Preserve the shared fixture's default wget behavior. Only explicit R2
    # scenarios use this override, with every transfer recorded across paths.
    r2_transport = r'''
wget() {
    if [[ -z "${MING_OTA_R2_MODE:-}" ]]; then
        fixture_original_wget "$@"
        return $?
    fi
    local url="${!#}" target arg
    for arg in "$@"; do
        case "${arg}" in
            --tries=*) printf '%s\n' "${arg}" >> "${MING_OTA_FIXTURE}/wget-tries" ;;
        esac
    done
    while [[ "${1:-}" != -O ]]; do shift; done
    target="$2"
    printf '%s\n' "${target}" >> "${MING_OTA_FIXTURE}/wget-targets"
    printf '%s\n' "${url}" >> "${MING_OTA_FIXTURE}/transfer-order"
    printf '%s\n' "${url##*/}" >> "${MING_OTA_FIXTURE}/downloads"
    case "${url}" in
        https://downloads.sca-hub.cn/*)
            case "${MING_OTA_R2_MODE}" in
                success) cat "${MING_OTA_FIXTURE}/payload" > "${target}" ;;
                completed-error) cat "${MING_OTA_FIXTURE}/payload" > "${target}"; return 4 ;;
                timeout) return 4 ;;
                interrupted) printf '%s' 'Ming system ' > "${target}"; return 4 ;;
                interrupted-short) printf '%s' 'Ming' > "${target}"; return 4 ;;
                checksum) printf 'Xing system OTA test image\n' > "${target}" ;;
                size) printf '%s' 'Ming system ' > "${target}" ;;
                *) return 99 ;;
            esac
            ;;
        https://ming.sca-hub.cn/*)
            cat "${MING_OTA_FIXTURE}/payload" > "${target}"
            ;;
        *) return 99 ;;
    esac
}
'''
    script.write_text(
        shell.replace(str(HELPER), str(helper)).replace(
            '\nwget() {', '\nfixture_original_wget() {', 1,
        ).replace(
            'case "${1:-help}" in', r2_transport + '\ncase "${1:-help}" in',
        ), encoding="utf-8",
    )
    return cli


def github_manifest(**extra):
    parts = [
        {"url": ISO_URL + f".part{number:03d}", "size": len(data),
         "sha256": hashlib.sha256(data).hexdigest()}
        for number, data in enumerate((FIRST, PAYLOAD[len(FIRST):]), 1)
    ]
    return manifest(download_url=ISO_URL, github_parts=parts, **extra)


def asset_requests(tmp_path):
    log = tmp_path / "asset-requests"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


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


def test_cli_r2_precedes_parts_with_existing_prefix(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest(download_mirrors=[BACKUP_URL]))
    assert mirror_cli("check").returncode == 0
    (tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp").write_bytes(FIRST)
    result = mirror_cli("download", MING_OTA_R2_MODE="success")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", BACKUP_URL)
    assert asset_requests(tmp_path) == []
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


def test_cli_gitee_nonzero_offset_restarts_part_before_github(mirror_cli, tmp_path):
    write_source(tmp_path, "gitee", gitee_manifest())
    assert mirror_cli("check").returncode == 0
    (tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp").write_bytes(FIRST[:3])
    result = mirror_cli("download")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL + ".part001")
    assert [(entry["url"], entry["offset"]) for entry in asset_requests(tmp_path)] == [
        (GITEE_URL + ".part001", 0), (ISO_URL + ".part002", 0),
    ]


@pytest.mark.parametrize('fallback', ['none', 'github', 'bad-part'])
def test_cli_stitches_three_gitee_repositories(mirror_cli, tmp_path, fallback):
    chunks = [b'Ming ', b'system ', PAYLOAD[len(FIRST):]]
    repos = ('bai-sca/ming-os-updates', 'bai-sca/ming-os-updates-2', 'bai-sca/ming-os-updates-3')
    parts = [dict(url=f'https://gitee.com/{repo}/releases/download/ota-2700/ming-os-27.0.0.iso.part{i:03}',
                  size=len(data), sha256=hashlib.sha256(data).hexdigest())
             for i, (repo, data) in enumerate(zip(repos, chunks), 1)]
    doc = github_manifest()
    doc['gitee_parts'] = parts
    payloads = {part['url']: data.hex() for part, data in zip(parts, chunks)}
    payloads.update({ISO_URL + '.part001': FIRST.hex(), ISO_URL + '.part002': chunks[2].hex()})
    (tmp_path / 'asset-payloads.json').write_text(json.dumps(payloads))
    failures = []
    if fallback == 'github':
        failures.append(parts[2]['url'])
    if fallback == 'bad-part':
        parts[2]['sha256'] = '0' * 64
    write_source(tmp_path, 'gitee', doc)
    assert mirror_cli('check').returncode == 0
    result = mirror_cli('download', MING_OTA_FAIL_ASSETS=json.dumps(failures))
    assert result.returncode == 0, result.stderr
    expected_url = parts[0]['url'] if fallback == 'none' else ISO_URL + '.part001'
    assert_downloaded(tmp_path, 'gitee', expected_url)
    expected = [(part['url'], 0) for part in parts]
    if fallback != 'none':
        expected.append((ISO_URL + '.part002', 0))
    assert [(entry['url'], entry['offset']) for entry in asset_requests(tmp_path)] == expected
    assert (tmp_path / 'downloads').read_text().splitlines() == []


@pytest.fixture
def signed_source(mirror_cli, tmp_path, monkeypatch):
    """Sign local metadata with a fresh test key and run real verification."""
    if not shutil.which("minisign"):
        pytest.skip("minisign required")
    secret = tmp_path / "fixture-signing.key"
    public = tmp_path / "fixture-signing.pub"
    subprocess.run(
        ["minisign", "-G", "-W", "-s", str(secret), "-p", str(public)],
        check=True, capture_output=True,
    )
    (tmp_path / "config/ota-release.minisign.pub").write_bytes(public.read_bytes())
    monkeypatch.setenv("MING_OTA_REAL_SIGNATURE", "1")

    def write_signed(source, doc):
        canonical = subprocess.run(
            ["jq", "del(.signature, .minisign_signature)"],
            input=json.dumps(doc).encode(), capture_output=True, check=True,
        )
        message = tmp_path / "fixture-message.json"
        signature = tmp_path / "fixture-message.minisig"
        message.write_bytes(canonical.stdout)
        subprocess.run(
            ["minisign", "-S", "-s", str(secret), "-m", str(message),
             "-x", str(signature), "-t", doc["trusted_comment"]],
            check=True, capture_output=True,
        )
        signed = doc | {"signature": signature.read_text()}
        write_source(tmp_path, source, signed)
        return signed

    return write_signed


def r2_manifest():
    return gitee_manifest(prefix=False, download_mirrors=[BACKUP_URL])


def transfer_order(tmp_path):
    path = tmp_path / "transfer-order"
    return path.read_text().splitlines() if path.exists() else []


def assert_download_source(tmp_path, expected):
    state = json.loads((tmp_path / "config/state.json").read_text())
    assert state["download_source"] == expected


@pytest.mark.parametrize("placement", ["mirror", "primary", "legacy-primary"])
def test_cli_signed_r2_success_never_requests_parts(
    mirror_cli, signed_source, tmp_path, placement,
):
    doc = r2_manifest()
    if placement == "primary":
        doc.update(download_url=BACKUP_URL, download_mirrors=[ISO_URL])
    elif placement == "legacy-primary":
        doc.update(download_url=LEGACY_URL, download_mirrors=[ISO_URL, BACKUP_URL])
    signed_source("gitee", doc)
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE="success")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", BACKUP_URL)
    assert_download_source(tmp_path, "r2")
    assert transfer_order(tmp_path) == [BACKUP_URL]
    assert asset_requests(tmp_path) == []
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee"]


@pytest.mark.parametrize("mode", ["timeout", "checksum", "size"])
def test_cli_signed_r2_failure_then_gitee_succeeds(
    mirror_cli, signed_source, tmp_path, mode,
):
    signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE=mode)
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", GITEE_URL + ".part001")
    assert_download_source(tmp_path, "gitee")
    assert transfer_order(tmp_path) == [
        BACKUP_URL, GITEE_URL + ".part001", GITEE_URL + ".part002",
    ]
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee"]


@pytest.mark.parametrize("gitee_failure", ["MING_OTA_FAIL_GITEE", "MING_OTA_BAD_GITEE"])
def test_cli_signed_r2_and_gitee_fail_then_github_succeeds(
    mirror_cli, signed_source, tmp_path, gitee_failure,
):
    signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE="timeout", **{gitee_failure: "1"})
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL + ".part001")
    assert_download_source(tmp_path, "github")
    assert transfer_order(tmp_path) == [
        BACKUP_URL, GITEE_URL + ".part001", ISO_URL + ".part001", ISO_URL + ".part002",
    ]
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee"]


def test_cli_signed_github_full_iso_is_last_candidate(mirror_cli, signed_source, tmp_path):
    signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    result = mirror_cli(
        "download", MING_OTA_R2_MODE="timeout", MING_OTA_FAIL_GITEE="1",
        MING_OTA_FAIL_ASSETS=json.dumps([ISO_URL + ".part001"]), MING_OTA_FULL_GITHUB="1",
    )
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL)
    assert_download_source(tmp_path, "github")
    assert transfer_order(tmp_path) == [
        BACKUP_URL, GITEE_URL + ".part001", ISO_URL + ".part001", ISO_URL,
    ]


def test_cli_signed_all_candidates_fail_without_downloaded_state(
    mirror_cli, signed_source, tmp_path,
):
    # Legacy production must remain suppressed even when all preferred paths fail.
    doc = r2_manifest()
    doc["download_mirrors"].append(LEGACY_URL)
    signed_source("gitee", doc)
    assert mirror_cli("check").returncode == 0
    state = tmp_path / "config/state.json"
    state.write_text(json.dumps({"status": "downloaded", "checksum": DIGEST}))
    result = mirror_cli(
        "download", MING_OTA_R2_MODE="timeout", MING_OTA_FAIL_GITEE="1",
        MING_OTA_FAIL_ASSETS=json.dumps([ISO_URL + ".part001"]),
    )
    assert result.returncode != 0
    assert not state.exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()
    assert transfer_order(tmp_path) == [
        BACKUP_URL, GITEE_URL + ".part001", ISO_URL + ".part001", ISO_URL,
    ]


@pytest.mark.parametrize(("mode", "parts"), [
    ("interrupted", [2]), ("interrupted-short", [1, 2]),
])
def test_cli_signed_r2_interruption_preserves_verified_prefix_for_gitee(
    mirror_cli, signed_source, tmp_path, mode, parts,
):
    signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE=mode)
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", GITEE_URL + ".part001")
    assert_download_source(tmp_path, "gitee")
    # A complete first part is reused. An incomplete Gitee part restarts from
    # zero because that source cannot serve a nonzero Range.
    assert asset_requests(tmp_path) == [
        {"url": GITEE_URL + f".part{part:03d}", "offset": 0,
         "size": len(FIRST) if part == 1 else len(PAYLOAD) - len(FIRST)}
        for part in parts
    ]
    assert transfer_order(tmp_path) == [BACKUP_URL] + [
        GITEE_URL + f".part{part:03d}" for part in parts
    ]


@pytest.mark.parametrize("candidate", ["r2", "gitee", "github-parts", "github-full", "none"])
def test_cli_signed_legacy_url_only_used_without_preferred_candidates(
    mirror_cli, signed_source, tmp_path, candidate,
):
    doc = r2_manifest()
    doc.update(download_url=LEGACY_URL, download_mirrors=[])
    if candidate == "r2":
        doc["download_mirrors"] = [BACKUP_URL]
    if candidate != "gitee":
        doc.pop("gitee_parts")
    if candidate != "github-parts":
        doc.pop("github_parts")
    if candidate == "github-full":
        doc["download_mirrors"] = [ISO_URL]
    signed_source("gitee", doc)
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE="success", MING_OTA_FULL_GITHUB="1")
    assert result.returncode == 0, result.stderr
    expected_url = {
        "r2": BACKUP_URL, "gitee": GITEE_URL + ".part001",
        "github-parts": ISO_URL + ".part001", "github-full": ISO_URL, "none": LEGACY_URL,
    }[candidate]
    assert_downloaded(tmp_path, "gitee", expected_url)
    expected_source = {"github-parts": "github", "github-full": "github", "none": "production"}
    assert_download_source(tmp_path, expected_source.get(candidate, candidate))
    assert (LEGACY_URL in transfer_order(tmp_path)) == (candidate == "none")


def test_cli_signed_r2_bad_whole_iso_hash_never_creates_state(
    mirror_cli, signed_source, tmp_path,
):
    signed_source("gitee", r2_manifest() | {"checksum": "0" * 64})
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE="success")
    assert result.returncode != 0
    assert transfer_order(tmp_path)[0] == BACKUP_URL
    assert not (tmp_path / "config/state.json").exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()


def test_cli_signed_r2_cached_signature_tampering_prevents_transfer(
    mirror_cli, signed_source, tmp_path,
):
    signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    cached = tmp_path / "cache/update_info.json"
    doc = json.loads(cached.read_text())
    doc["download_mirrors"] = ["https://downloads.sca-hub.cn/unsigned.iso"]
    cached.write_text(json.dumps(doc))
    result = mirror_cli("download", MING_OTA_R2_MODE="success")
    assert result.returncode != 0
    assert transfer_order(tmp_path) == []
    assert not (tmp_path / "config/state.json").exists()


@pytest.mark.parametrize("mismatch", [
    {"version": "27.0.1"}, {"build_id": "different"},
    {"size": len(PAYLOAD) + 1}, {"checksum": "0" * 64},
])
def test_cli_signed_r2_fallback_rejects_different_release_identity(
    mirror_cli, signed_source, tmp_path, mismatch,
):
    signed_source("gitee", manifest(download_url=BACKUP_URL))
    signed_source("github", manifest(
        download_url="https://downloads.sca-hub.cn/different.iso", **mismatch,
    ))
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE="timeout")
    assert result.returncode != 0
    assert transfer_order(tmp_path) == [BACKUP_URL]
    assert not (tmp_path / "config/state.json").exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()


def test_cli_zero_download_retries_is_bounded(mirror_cli, signed_source, tmp_path):
    signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    config = tmp_path / "config/config.json"
    config.write_text(json.dumps(json.loads(config.read_text()) | {"download_retries": 0}))
    result = mirror_cli("download", MING_OTA_R2_MODE="timeout")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "wget-tries").read_text().splitlines() == ["--tries=3"]
    assert_downloaded(tmp_path, "gitee", GITEE_URL + ".part001")
    assert_download_source(tmp_path, "gitee")


def test_cli_signed_complete_cache_has_no_mirror_source(mirror_cli, signed_source, tmp_path):
    signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    target.write_bytes(PAYLOAD)
    result = mirror_cli("download", MING_OTA_R2_MODE="success")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", "")
    assert_download_source(tmp_path, "cache")
    assert transfer_order(tmp_path) == []
    assert asset_requests(tmp_path) == []
    assert (tmp_path / "downloads").read_text() == ""


@pytest.mark.parametrize("has_parts", [True, False])
def test_cli_signed_r2_completes_before_failure_is_recognized_as_cache(
    mirror_cli, signed_source, tmp_path, has_parts,
):
    doc = r2_manifest() if has_parts else manifest(download_url=BACKUP_URL)
    signed_source("gitee", doc)
    assert mirror_cli("check").returncode == 0
    result = mirror_cli("download", MING_OTA_R2_MODE="completed-error")
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", "")
    assert_download_source(tmp_path, "cache")
    assert transfer_order(tmp_path) == [BACKUP_URL]
    assert asset_requests(tmp_path) == []
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee"]


@pytest.mark.parametrize("mode", ["timeout", "checksum", "size"])
def test_cli_signed_r2_failure_preserves_valid_cached_tail_for_gitee_repair(
    mirror_cli, signed_source, tmp_path, mode,
):
    signed_source("gitee", gitee_manifest(download_mirrors=[BACKUP_URL]))
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    target.write_bytes(b"X" * len(FIRST) + PAYLOAD[len(FIRST):])
    scratch = tmp_path / "shell-scratch"
    scratch.mkdir()
    result = mirror_cli("download", MING_OTA_R2_MODE=mode, TMPDIR=str(scratch))
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", GITEE_URL + ".part001")
    assert_download_source(tmp_path, "gitee")
    assert asset_requests(tmp_path) == [
        {"url": GITEE_URL + ".part001", "offset": 0, "size": len(FIRST)},
    ]
    assert transfer_order(tmp_path) == [BACKUP_URL, GITEE_URL + ".part001"]
    direct = Path((tmp_path / "wget-targets").read_text().splitlines()[0])
    assert direct != target and direct.parent == target.parent
    assert not direct.exists()
    assert list(target.parent.glob(target.name + ".direct.*")) == []
    assert list(scratch.iterdir()) == []  # The outer snapshot EXIT trap still runs.


@pytest.mark.parametrize("mode", ["success", "completed-error", "checksum", "size", "timeout"])
def test_cli_signed_r2_isolated_attempt_replaces_cache_only_after_validation(
    mirror_cli, signed_source, tmp_path, mode,
):
    signed_source("gitee", manifest(download_url=BACKUP_URL))
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    damaged = b"X" + PAYLOAD[1:] + b"extra"
    target.write_bytes(damaged)
    scratch = tmp_path / "shell-scratch"
    scratch.mkdir()
    result = mirror_cli("download", MING_OTA_R2_MODE=mode, TMPDIR=str(scratch))
    if mode in ("success", "completed-error"):
        assert result.returncode == 0, result.stderr
        assert_downloaded(tmp_path, "gitee", BACKUP_URL)
        assert_download_source(tmp_path, "r2")
    else:
        assert result.returncode != 0
        assert target.read_bytes() == damaged
        assert not (tmp_path / "config/state.json").exists()
        assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()
    direct = Path((tmp_path / "wget-targets").read_text().splitlines()[0])
    assert direct != target and direct.parent == target.parent
    assert not direct.exists()
    assert list(target.parent.glob(target.name + ".direct.*")) == []
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("invalid", ["signature", "mirror"])
def test_cli_complete_cache_still_requires_signature_and_trusted_candidates(
    mirror_cli, signed_source, tmp_path, invalid,
):
    doc = signed_source("gitee", r2_manifest())
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    target.write_bytes(PAYLOAD)
    if invalid == "signature":
        doc["signature"] = "invalid"
    else:
        doc = signed_source("gitee", r2_manifest() | {
            "download_mirrors": ["https://untrusted.example/image.iso"],
        })
    (tmp_path / "cache/update_info.json").write_text(json.dumps(doc))
    result = mirror_cli("download", MING_OTA_R2_MODE="success")
    assert result.returncode != 0
    assert transfer_order(tmp_path) == []
    assert target.read_bytes() == PAYLOAD
    assert not (tmp_path / "config/state.json").exists()


def test_cli_signed_gitee_cached_prefix_preserves_bad_tail_for_github(
    mirror_cli, signed_source, tmp_path,
):
    signed_source("gitee", gitee_manifest(download_mirrors=[BACKUP_URL]))
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    target.write_bytes(FIRST + b"X" * (len(PAYLOAD) - len(FIRST)))
    result = mirror_cli(
        "download", MING_OTA_R2_MODE="timeout",
        MING_OTA_FAIL_ASSETS=json.dumps([ISO_URL + ".part001"]),
    )
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", ISO_URL + ".part001")
    assert_download_source(tmp_path, "github")
    assert asset_requests(tmp_path) == [
        {"url": ISO_URL + ".part002", "offset": 0, "size": len(PAYLOAD) - len(FIRST)},
    ]
    assert transfer_order(tmp_path) == [BACKUP_URL, ISO_URL + ".part002"]


@pytest.mark.parametrize("damaged", [False, True])
@pytest.mark.parametrize("source", ["github", "gitee"])
def test_cli_signed_oversized_cache_repairs_only_bad_parts(
    mirror_cli, signed_source, tmp_path, damaged, source,
):
    doc = gitee_manifest(prefix=False) if source == "gitee" else github_manifest()
    doc["download_mirrors"] = [BACKUP_URL]
    signed_source("gitee", doc)
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    prefix = b"X" * len(FIRST) if damaged else FIRST
    target.write_bytes(prefix + PAYLOAD[len(FIRST):] + b"extra")
    asset_url = GITEE_URL if source == "gitee" else ISO_URL
    unavailable = [asset_url + ".part002"]
    if not damaged:
        unavailable.append(asset_url + ".part001")
    result = mirror_cli(
        "download", MING_OTA_R2_MODE="timeout",
        MING_OTA_FAIL_ASSETS=json.dumps(unavailable),
    )
    assert result.returncode == 0, result.stderr
    assert_downloaded(tmp_path, "gitee", asset_url + ".part001" if damaged else "")
    assert_download_source(tmp_path, source if damaged else "cache")
    expected = [
        {"url": asset_url + ".part001", "offset": 0, "size": len(FIRST)},
    ] if damaged else []
    assert asset_requests(tmp_path) == expected
    assert transfer_order(tmp_path) == [BACKUP_URL] + [item["url"] for item in expected]


@pytest.mark.parametrize("failure", ["unavailable", "checksum"])
@pytest.mark.parametrize("source", ["github", "gitee"])
def test_cli_signed_oversized_cache_bad_network_never_creates_state(
    mirror_cli, signed_source, tmp_path, failure, source,
):
    doc = gitee_manifest(prefix=False) if source == "gitee" else github_manifest()
    doc["download_mirrors"] = [BACKUP_URL]
    signed_source("gitee", doc)
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / f"ming-os-27.0.0.iso.{DIGEST}.tmp"
    target.write_bytes(b"X" * len(FIRST) + PAYLOAD[len(FIRST):] + b"extra")
    asset_url = GITEE_URL if source == "gitee" else ISO_URL
    # Disable GitHub fallback so a failed Gitee repair cannot be masked.
    unavailable = [ISO_URL + ".part001"] if source == "gitee" else []
    if failure == "unavailable":
        unavailable.append(asset_url + ".part001")
    else:
        (tmp_path / "asset-payloads.json").write_text(json.dumps({
            asset_url + ".part001": (b"X" * len(FIRST)).hex(),
        }))
    result = mirror_cli(
        "download", MING_OTA_R2_MODE="timeout",
        MING_OTA_FAIL_ASSETS=json.dumps(unavailable),
    )
    assert result.returncode != 0
    assert not (tmp_path / "config/state.json").exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()
    assert asset_requests(tmp_path)[0] == {
        "url": asset_url + ".part001", "offset": 0, "size": len(FIRST),
    }


@pytest.mark.parametrize("source", ["gitee", "github"])
def test_cli_signed_helper_cache_marker_cannot_bypass_whole_hash(
    mirror_cli, signed_source, tmp_path, source,
):
    doc = gitee_manifest(prefix=False) if source == "gitee" else github_manifest()
    doc.update(download_mirrors=[BACKUP_URL], checksum="0" * 64)
    signed_source("gitee", doc)
    assert mirror_cli("check").returncode == 0
    target = tmp_path / "cache" / ("ming-os-27.0.0.iso." + "0" * 64 + ".tmp")
    target.write_bytes(PAYLOAD + b"extra")
    result = mirror_cli("download", MING_OTA_R2_MODE="timeout")
    assert result.returncode != 0
    # Whole-hash failure removes the bad image; a later failed full-URL
    # candidate may create a new, empty partial file.
    assert not target.exists() or target.read_bytes() == b""
    assert not (tmp_path / "config/state.json").exists()
    assert not (tmp_path / "cache/ming-os-27.0.0.iso").exists()
    # The first helper invocation reused every part, returning its cache marker.
    assert not any(item["url"].startswith(GITEE_URL) for item in asset_requests(tmp_path))
