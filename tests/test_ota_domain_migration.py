import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

OTA = Path(__file__).resolve().parents[1] / "modules" / "06_ota_update.sh"
PAYLOAD = b"Ming system OTA test image\n"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
SOURCES = ("gitee", "github", "production")


def manifest(**extra):
    return {
        "schema": "ming.update.discovery.v1", "channel": "stable",
        "available": True, "has_update": True, "ready": True, "delivery": "iso",
        "capability": "transactional-slot-v1", "version": "27.0.0",
        "build_id": "2700-final-550d0b83a3a2-20261219T103412Z", "update_type": "major",
        "prerelease": False,
        "download_url": "https://downloads.sca-hub.cn/primary.iso",
        "filename": "ming-os-27.0.0.iso", "size": len(PAYLOAD), "checksum": DIGEST,
        "signature": "signed", "trusted_comment": "Ming OS OTA test",
    } | extra


@pytest.fixture
def cli(tmp_path):
    bash = shutil.which("bash")
    if not bash or not shutil.which("jq") or not shutil.which("sha256sum"):
        pytest.skip("Bash, jq and sha256sum required")
    if subprocess.run([bash, "-c", '(( BASH_VERSINFO[0] >= 4 ))']).returncode != 0:
        pytest.skip("Bash 4+ required")
    shell = OTA.read_text(encoding="utf-8").split(
        "cat > /usr/local/bin/ming-update << 'OTACLI'\n", 1
    )[1].split("\nOTACLI\n", 1)[0]
    shell = shell.replace("/usr/lib/ming-os/ming_ota_mirrors.py", str(OTA.parents[1] / "assets/ming_ota_mirrors.py"))
    shell = shell.replace("/etc/ming-update", str(tmp_path / "config"))
    shell = shell.replace("/var/cache/ming-update", str(tmp_path / "cache"))
    shell = shell.replace("${HOME}/.config/ming-update", str(tmp_path / "config"))
    shell = shell.replace("${HOME}/.cache/ming-update", str(tmp_path / "cache"))
    shell = shell.replace("${EUID:-$(id -u)}", "0")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "ota-release.minisign.pub").write_text("test key")
    (tmp_path / "payload").write_bytes(PAYLOAD)
    (tmp_path / "requests").touch()
    (tmp_path / "downloads").touch()
    stubs = r'''
current_version() { printf '%s\n' 26.4.5; }
current_build_id() { printf '%s\n' installed; }
notify-send() { return 0; }
home_preservation_status_json() { printf '%s\n' '{"ready":true}'; }
curl() {
    local url="${!#}" source
    case "${url}" in
        https://gitee.com/bai-sca/ming-os-updates/raw/main/stable.json) source=gitee ;;
        https://github.com/bzm2008/ming-os/releases/download/ming-os-ota-stable/stable.json) source=github ;;
        'https://ming.sca-hub.cn/api/onion-update/check?version=26.4.5&channel=stable') source=production ;;
        *) return 22 ;;
    esac
    printf '%s\n' "${source}" >> "${MING_OTA_FIXTURE}/requests"
    [[ -f "${MING_OTA_FIXTURE}/${source}.json" ]] || return 22
    cat "${MING_OTA_FIXTURE}/${source}.json"
}
minisign() {
    if [[ "${MING_OTA_REAL_SIGNATURE:-}" == 1 ]]; then
        command minisign "$@"
    else
        [[ "$1" == -V && "$5" == -m && "$7" == -x ]] && grep -q '^signed$' "${8}"
    fi
}
df() { printf '%s\n' Available 9999999999; }
stat() {
    if [[ "$1" == -c && "$2" == '%s' ]]; then wc -c < "${!#}" | tr -d ' '; else command stat "$@"; fi
}
readlink() {
    if [[ "$1" == -f ]]; then printf '%s\n' "${!#}"; else command readlink "$@"; fi
}
wget() {
    local url="${!#}" target
    while [[ "${1:-}" != -O ]]; do shift; done
    target="$2"
    printf '%s\n' "${url##*/}" >> "${MING_OTA_FIXTURE}/downloads"
    if [[ -n "${MING_OTA_TEST_TRANSFER:-}" ]]; then
        if [[ "${url}" == */primary.iso ]]; then
            case "${MING_OTA_TEST_PREFIX:-corrupt}" in
                corrupt) printf '%s' 'Xing system ' >"${target}" ;;
                valid) printf '%s' 'Ming system ' >"${target}" ;;
                empty) : >"${target}" ;;
            esac
            return 4
        fi
        local offset=0 attempt
        [[ ! -f "${target}" ]] || offset=$(stat -c '%s' -- "${target}")
        printf '%s\n' "${offset}" >> "${MING_OTA_FIXTURE}/offsets"
        attempt=$(wc -l < "${MING_OTA_FIXTURE}/offsets")
        [[ "${MING_OTA_TEST_TRANSFER}" != network ]] || return 4
        tail -c "+$((offset + 1))" "${MING_OTA_FIXTURE}/payload" >>"${target}"
        case "${MING_OTA_TEST_TRANSFER}" in
            hash-always) printf 'Xing system OTA test image\n' >"${target}" ;;
            size-once) [[ "${attempt}" -ne 1 ]] || printf extra >>"${target}" ;;
        esac
        return 0
    fi
    if [[ "${url}" == */primary.iso ]]; then
        printf '%s' 'Ming system ' >"${target}"
        return 4
    fi
    [[ "$(cat "${target}")" == 'Ming system ' ]] || return 4
    printf 'OTA test image\n' >>"${target}"
}
'''
    script = tmp_path / "ming-update"
    script.write_text(shell.replace('case "${1:-help}" in', stubs + '\ncase "${1:-help}" in'))

    def run(*args, **extra_env):
        return subprocess.run(
            [bash, script, *args], text=True, capture_output=True, timeout=10,
            env={**os.environ, "MING_OTA_FIXTURE": str(tmp_path), **extra_env},
        )

    return run


def write_source(root, source, value):
    (root / (source + ".json")).write_text(json.dumps(value), encoding="utf-8")


@pytest.mark.parametrize(
    ("sources", "attempts"),
    [
        ({"gitee": manifest()}, ["gitee"]),
        ({"github": manifest()}, ["gitee", "github"]),
        ({"github": manifest(signature="bad"), "production": manifest()}, list(SOURCES)),
        ({"gitee": manifest(ready=False), "github": manifest(version="27.0.0-preview"),
          "production": manifest()}, list(SOURCES)),
    ],
)
def test_ota_source_priority(cli, tmp_path, sources, attempts):
    for source, value in sources.items():
        write_source(tmp_path, source, value)
    result = cli("check", MING_UPDATE_BACKGROUND_CHECK="1")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "requests").read_text().splitlines() == attempts
    status = cli("status", "--json")
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["source"] == attempts[-1]
    assert json.loads(status.stdout)["action"] == "apply"


def test_trusted_up_to_date_stops_and_clears_cache(cli, tmp_path):
    write_source(tmp_path, "gitee", manifest(
        available=False, has_update=False, delivery="none", version="26.4.5", build_id="installed",
    ))
    write_source(tmp_path, "github", manifest())
    result = cli("check")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee"]
    assert not (tmp_path / "cache" / "update_info.json").exists()
    assert json.loads(cli("status", "--json").stdout)["source"] == "gitee"


@pytest.mark.parametrize("mismatch", [{}, {"size": len(PAYLOAD) + 1}, {"checksum": "0" * 64},
                                       {"build_id": "different"}, {"version": "27.0.1"}])
def test_interrupted_download_retries_only_identical_release(cli, tmp_path, mismatch):
    write_source(tmp_path, "gitee", manifest())
    write_source(tmp_path, "github", manifest(
        download_url="https://downloads.sca-hub.cn/backup.iso", **mismatch,
    ))
    result = cli("check")
    assert result.returncode == 0, result.stderr
    result = cli("download")
    state = tmp_path / "config" / "state.json"
    if mismatch:
        assert result.returncode != 0
        assert "更新内容已变化" in result.stderr
        assert not state.exists()
        assert (tmp_path / "downloads").read_text().splitlines() == ["primary.iso"]
    else:
        assert result.returncode == 0, result.stderr
        assert json.loads(state.read_text())["source"] == "github"
        assert (tmp_path / "cache" / "ming-os-27.0.0.iso").read_bytes() == PAYLOAD
        assert (tmp_path / "downloads").read_text().splitlines() == ["primary.iso", "backup.iso"]


@pytest.mark.parametrize("mismatch", [
    {"version": "27.0.1"}, {"build_id": "different"},
    {"size": len(PAYLOAD) + 1}, {"checksum": "0" * 64},
])
def test_download_skips_mismatched_source_and_reaches_production(cli, tmp_path, mismatch):
    write_source(tmp_path, "gitee", manifest())
    write_source(tmp_path, "github", manifest(
        download_url="https://downloads.sca-hub.cn/wrong-release.iso", **mismatch,
    ))
    write_source(tmp_path, "production", manifest(
        download_url="https://downloads.sca-hub.cn/backup.iso",
    ))
    assert cli("check").returncode == 0
    result = cli("download")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "requests").read_text().splitlines() == list(SOURCES)
    assert (tmp_path / "downloads").read_text().splitlines() == ["primary.iso", "backup.iso"]
    state = json.loads((tmp_path / "config/state.json").read_text())
    assert state["source"] == "production"
    assert state["checksum"] == DIGEST
    assert state["download_url"] == "https://downloads.sca-hub.cn/backup.iso"
    assert (tmp_path / "cache/ming-os-27.0.0.iso").read_bytes() == PAYLOAD


@pytest.mark.parametrize(("prefix", "transfer", "offsets", "success"), [
    ("corrupt", "hash-once", [12, 0], True),
    ("valid", "size-once", [12, 0], True),
    ("corrupt", "hash-always", [12, 0], False),
    ("empty", "hash-always", [0], False),
    ("valid", "network", [12], False),
    ("valid", "hash-once", [12], True),
])
def test_production_retries_validation_failure_only_with_resume_prefix(
    cli, tmp_path, prefix, transfer, offsets, success,
):
    write_source(tmp_path, "gitee", manifest())
    write_source(tmp_path, "production", manifest(
        download_url="https://downloads.sca-hub.cn/backup.iso",
    ))
    assert cli("check").returncode == 0
    result = cli("download", MING_OTA_TEST_PREFIX=prefix, MING_OTA_TEST_TRANSFER=transfer)
    assert [int(value) for value in (tmp_path / "offsets").read_text().splitlines()] == offsets
    assert (tmp_path / "requests").read_text().splitlines() == list(SOURCES)
    assert (tmp_path / "downloads").read_text().splitlines() == ["primary.iso"] + ["backup.iso"] * len(offsets)
    state_path = tmp_path / "config/state.json"
    iso_path = tmp_path / "cache/ming-os-27.0.0.iso"
    if success:
        assert result.returncode == 0, result.stderr
        state = json.loads(state_path.read_text())
        assert state["source"] == "production"
        assert state["checksum"] == DIGEST
        assert state["download_url"] == "https://downloads.sca-hub.cn/backup.iso"
        assert iso_path.read_bytes() == PAYLOAD
    else:
        assert result.returncode != 0
        assert not state_path.exists()
        assert not iso_path.exists()
        if transfer != "network":
            assert not list((tmp_path / "cache").glob("*.tmp"))


def test_mirror_priority_uses_real_minisign_verification(cli, tmp_path):
    if not shutil.which("minisign"):
        pytest.skip("minisign required")
    manuscript = tmp_path / "message.json"
    signature = tmp_path / "message.minisig"
    secret_key = tmp_path / "test.key"
    public_key = tmp_path / "config" / "ota-release.minisign.pub"
    public_key.unlink()
    subprocess.run(
        ["minisign", "-G", "-W", "-s", secret_key, "-p", public_key],
        check=True, capture_output=True,
    )
    release = manifest()
    canonical = subprocess.run(
        ["jq", "del(.signature, .minisign_signature)"],
        input=json.dumps(release).encode(), capture_output=True, check=True,
    )
    manuscript.write_bytes(canonical.stdout)
    subprocess.run(
        ["minisign", "-S", "-s", secret_key, "-m", manuscript, "-x", signature,
         "-t", release["trusted_comment"]],
        check=True, capture_output=True,
    )
    release["signature"] = signature.read_text()
    write_source(tmp_path, "gitee", release | {"size": len(PAYLOAD) + 1})
    write_source(tmp_path, "github", release)
    result = cli("check", MING_OTA_REAL_SIGNATURE="1")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "requests").read_text().splitlines() == ["gitee", "github"]
    assert "签名验证失败" in result.stderr
    assert json.loads(cli("status", "--json").stdout)["source"] == "github"


def test_signed_mirror_resumes_without_another_manifest(cli, tmp_path):
    write_source(tmp_path, 'gitee', manifest(download_mirrors=['https://downloads.sca-hub.cn/backup.iso']))
    assert cli('check').returncode == 0
    result = cli('download')
    assert result.returncode == 0, result.stderr
    assert (tmp_path / 'requests').read_text().splitlines() == ['gitee']
    assert (tmp_path / 'downloads').read_text().splitlines() == ['primary.iso', 'backup.iso']
    assert json.loads((tmp_path / 'config/state.json').read_text())['download_url'].endswith('/backup.iso')


def test_github_iso_is_accepted_only_for_official_release(cli, tmp_path):
    url = 'https://github.com/bzm2008/ming-os/releases/download/ota-2700/ming-os-27.0.0.iso'
    write_source(tmp_path, 'gitee', manifest(download_url=url.replace('bzm2008', 'other')))
    write_source(tmp_path, 'github', manifest(download_url=url))
    result = cli('check')
    assert result.returncode == 0, result.stderr
    assert (tmp_path / 'requests').read_text().splitlines() == ['gitee', 'github']
