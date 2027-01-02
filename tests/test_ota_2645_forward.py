"""Forward routes and verified ISO handoff to the A/B transaction contract."""

import io
import json
import shutil
import subprocess
import unittest
from argparse import Namespace

import pytest

from scripts import publish_system_ota as publisher
import test_ota_2641_compatibility as legacy
from test_ota_ab_contract import layout, load_ab, STAGE_PATH
from test_ota_domain_migration import cli, manifest, write_source, PAYLOAD
from test_ota_mirror_cli import mirror_cli


PREVIEW = "26.4.5-preview.1"
BUILD = "2646-final-550d0b83a3a2-20261219T103412Z"


@pytest.fixture
def bash():
    executable = shutil.which("bash")
    if not executable:
        pytest.skip("Bash required")
    return executable


@pytest.fixture
def route(tmp_path, bash):
    script = tmp_path / "route.sh"
    script.write_text(legacy.generated_cli_prefix() + '\nvalidate_update_route "$@"\n')

    def run(source, target, source_build="", target_build=""):
        return subprocess.run(
            [bash, script, source, target, source_build, target_build],
            capture_output=True, text=True, timeout=10,
        )

    return run


@pytest.mark.parametrize(("source", "target"), [
    (PREVIEW, "26.4.5"),
    (PREVIEW, "26.4.6"),
    (PREVIEW, "26.5"),
    (PREVIEW, "27.0.0"),
    (PREVIEW, "26.4.5-preview.2"),
    ("26.4.5-preview.2", "26.4.5-preview.10"),
    ("26.4.5-preview-2", "26.4.5-preview-10"),
    ("26.4.5-preview.01", "26.4.5"),
    ("26.4.5-rc.2", "26.4.5-rc.10"),
    ("26.4.5-preview.10", "26.4.5-beta.1"),
    ("26.4.5", "26.4.6-preview.1"),
    ("26.4.6", "26.5.0"),
    ("26.4.5", "26.4.5.1"),
])
def test_accepts_strict_forward_routes(route, source, target):
    result = route(source, target)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("source", "target"), [
    (PREVIEW, PREVIEW),
    ("26.4.5-preview.10", "26.4.5-preview.2"),
    ("26.4.5-preview.2", PREVIEW),
    ("26.4.5", PREVIEW),
    ("26.4.6", "26.4.5"),
    (PREVIEW, "26.4.1"),
    (PREVIEW, "26.4.4"),
    (PREVIEW, "26.4.5-mystery.99"),
    (PREVIEW, "26.4.6-mystery"),
    (PREVIEW, "26.4.6-preview.evil"),
    (PREVIEW, "26.4.6-r1"),
    ("26.4.5-unknown", "26.4.6"),
    ("26.4.5-preview.evil", "26.4.6"),
    ("26.4.5-preview.0", "26.4.5"),
    ("26.4.5-alpha.99", "26.4.6"),
    (PREVIEW, "26.4.5-preview.9999999999999999999999999"),
    ("26.4.6", "26.4.6"),
])
def test_rejects_replay_downgrade_and_unknown_suffix(route, source, target):
    result = route(source, target, "old-build", BUILD)
    assert result.returncode != 0


@pytest.mark.parametrize("source", [
    "26.2.99", "26.3.0-r1", "26.4-preview.1", "26.4.0", "26.4.1",
    "26.4.2", "26.4.3", "26.4.4", "26.4.4-rc1",
])
@pytest.mark.parametrize("target", [PREVIEW, "26.4.5", "26.4.6", "26.5.0", "27.0.0"])
def test_old_sources_cannot_enter_forward_line(route, source, target):
    assert route(source, target).returncode != 0


@pytest.mark.parametrize("method", [
    name for name in unittest.defaultTestLoader.getTestCaseNames(legacy.Ota2641CompatibilityTests)
    if not name.startswith("test_check_caches")
])
def test_unchanged_2641_contract_on_native_bash(monkeypatch, bash, method):
    # Run the original Windows-oriented contracts without changing their cases.
    monkeypatch.setattr(legacy, "GIT_BASH", legacy.pathlib.Path(bash))
    monkeypatch.setattr(legacy, "git_path", lambda path: str(path.resolve()))
    suite = unittest.TestSuite([legacy.Ota2641CompatibilityTests(method)])
    output = io.StringIO()
    result = unittest.TextTestRunner(stream=output).run(suite)
    assert result.wasSuccessful(), output.getvalue()
    assert not result.skipped


@pytest.mark.parametrize(("source", "source_build"), [
    ("26.3.0-r1", "installed"),
    ("26.4-preview.1", "installed"),
    ("26.4.0", "installed"),
    ("26.4.1", "2641-rc3-054c2a2355ed-20260824T095743Z"),
])
def test_legacy_check_caches_complete_manifest(cli, tmp_path, source, source_build):
    script = tmp_path / "ming-update"
    shell = script.read_text().replace(
        "current_version() { printf '%s\\n' 26.4.5; }",
        "current_version() { printf '%s\\n' " + source + "; }",
    ).replace("current_build_id() { printf '%s\\n' installed; }",
              "current_build_id() { printf '%s\\n' " + source_build + "; }")
    script.write_text(shell)
    build = "2641-rc4-550d0b83a3a2-20260826T103412Z"
    write_source(tmp_path, "gitee", manifest(version="26.4.1", build_id=build,
                                           filename="ming-os-26.4.1.iso"))
    result = cli("check")
    assert result.returncode == 0, result.stderr
    cached = json.loads((tmp_path / "cache/update_info.json").read_text())
    assert cached["version"] == "26.4.1"
    assert cached["build_id"] == build


@pytest.fixture
def mocked_signature(monkeypatch):
    real_run = publisher.run
    verified = []

    def run(*args, **kwargs):
        if args[0] == "minisign":
            assert args[1:4] == ("-V", "-q", "-p")
            verified.append(args)
            return b""
        return real_run(*args, **kwargs)

    monkeypatch.setattr(publisher, "run", run)
    return verified


def release_manifest(tmp_path, version="26.4.6", build=BUILD):
    image = tmp_path / ("ming-os-" + version + ".iso")
    image.write_bytes(PAYLOAD)
    data = manifest(version=version, build_id=build)
    data.update(publisher.release_fields(image, build, gitee_parts=0))
    return data, image


@pytest.mark.parametrize(("version", "build"), [
    ("26.4.5", "2645-final-550d0b83a3a2-20261219T103412Z"),
    ("26.4.6", BUILD),
    ("26.5", "265-release1-550d0b83a3a2-20261219T103412Z"),
    ("26.4.1", "2641-rc4-550d0b83a3a2-20261219T103412Z"),
])
def test_publisher_signed_mock_accepts_supported_stable(
    tmp_path, mocked_signature, monkeypatch, version, build,
):
    data, image = release_manifest(tmp_path, version, build)
    monkeypatch.setattr(publisher, "publish", lambda *args: pytest.fail("unexpected publish"))
    publisher.deliver(data, image, False)
    assert len(mocked_signature) == 1


@pytest.mark.parametrize(("version", "build", "prerelease"), [
    (PREVIEW, "2645-preview1-550d0b83a3a2-20261219T103412Z", False),
    ("26.4.6", BUILD, True),
    ("26.4.6", BUILD, "false"),
    ("26.4.6", BUILD, None),
    ("26.4.6", BUILD, 0),
    ("26.4.6", "2646-final", False),
    ("26.4.6", "2645-final-550d0b83a3a2-20261219T103412Z", False),
    ("26.4.6", "2646-final-notasha-20261219T103412Z", False),
    ("26.4.6", "2646-final-550d0b83a3a2-yesterday", False),
    ("26.4.1", "2641-final-550d0b83a3a2-20261219T103412Z", False),
    ("26.4.2", "2642-rc1-550d0b83a3a2-20261219T103412Z", False),
    ("26.4.3", "2643-final-550d0b83a3a2-20261219T103412Z", False),
    ("26.4.4", "2644-final-550d0b83a3a2-20261219T103412Z", False),
    ("26.4.04", "26404-final-550d0b83a3a2-20261219T103412Z", False),
])
def test_publisher_rejects_unsupported_stable(
    tmp_path, mocked_signature, version, build, prerelease,
):
    data, image = release_manifest(tmp_path, version, build)
    data["prerelease"] = prerelease
    with pytest.raises(ValueError, match="incompatible stable"):
        publisher.deliver(data, image, False)
    assert len(mocked_signature) == 1


@pytest.fixture(params=["26.4.5", "26.4.6"])
def signed_forward_release(tmp_path, monkeypatch, request):
    if not shutil.which("minisign"):
        pytest.skip("minisign required")
    version = request.param
    build = version.replace(".", "") + "-final-550d0b83a3a2-20261219T103412Z"
    data, image = release_manifest(tmp_path, version, build)
    # Disposable fixture keys. Production signing material is never loaded.
    secret, public = tmp_path / "fixture.key", tmp_path / "fixture.pub"
    subprocess.run(["minisign", "-G", "-W", "-s", secret, "-p", public], check=True,
                   capture_output=True)
    monkeypatch.setattr(publisher, "PUBLIC_KEY", public)
    message, signature = tmp_path / "message", tmp_path / "message.minisig"
    unsigned = {key: value for key, value in data.items() if key != "signature"}
    message.write_bytes(subprocess.check_output(
        ["jq", "del(.signature, .minisign_signature)"], input=json.dumps(unsigned).encode()))
    subprocess.run(["minisign", "-S", "-s", secret, "-m", message, "-x", signature,
                    "-t", data["trusted_comment"]], check=True, capture_output=True)
    data["signature"] = signature.read_text()
    return data, image, public


@pytest.mark.parametrize("failure", [None, "signature", "checksum", "layout", "build"])
def test_verified_forward_iso_creates_ab_transaction(
    signed_forward_release, mirror_cli, tmp_path, monkeypatch, failure,
):
    data, image, public = signed_forward_release
    publisher.deliver(data, image, False)
    shutil.copyfile(public, tmp_path / "config/ota-release.minisign.pub")
    script = tmp_path / "ming-update"
    shell = script.read_text().replace(
        "current_version() { printf '%s\\n' 26.4.5; }",
        "current_version() { printf '%s\\n' " + PREVIEW + "; }",
    ).replace("?version=26.4.5&channel=stable", "?version=" + PREVIEW + "&channel=stable")
    staging = tmp_path / "private"
    entry = '''install() {
    if [[ "$1" == -d ]]; then mkdir -p "${!#}"; else cp "${@: -2}"; fi
}
sync() { :; }
if [[ "$1" == verify-private-copy ]]; then
    prepare_authoritative_ab_iso "${MING_OTA_FIXTURE}/config/state.json"
    exit $?
fi
'''
    script.write_text(shell.replace("/var/lib/ming-update/ab-staging", str(staging)).replace(
        'case "${1:-help}" in', entry + '\ncase "${1:-help}" in'))
    write_source(tmp_path, "gitee", data)
    env = {"MING_OTA_REAL_SIGNATURE": "1", "MING_OTA_R2_MODE": "success"}
    for command in ("check", "download"):
        result = mirror_cli(command, **env)
        assert result.returncode == 0, result.stderr
    assert (tmp_path / "cache" / image.name).read_bytes() == PAYLOAD
    assert json.loads((tmp_path / "config/config.json").read_text())["channel"] == "stable"

    if failure == "signature":
        write_source(tmp_path, "gitee", data | {"release_notes": "tampered"})
    if failure == "checksum":
        (tmp_path / "cache" / image.name).write_bytes(b"X" + PAYLOAD[1:])
    result = mirror_cli("verify-private-copy", **env)
    if failure in ("signature", "checksum"):
        assert result.returncode != 0
        assert not list(staging.iterdir())
        return
    assert result.returncode == 0, result.stderr
    trusted = json.loads(result.stdout)
    assert trusted["build_id"] == data["build_id"]
    assert trusted["version"] == data["version"]
    assert (staging / image.name).read_bytes() == PAYLOAD

    ab = load_ab()
    slots = layout()
    if failure == "layout":
        slots["home"] = dict(slots["boot"])
    layout_file, transaction_file = tmp_path / "slots.json", tmp_path / "transaction.json"
    layout_file.write_text(json.dumps(slots))
    # Mount discovery is the fixture boundary. Real layout validation still runs.
    mount_uuids = {"/": slots["slots"]["A"]["uuid"],
                   "/home": slots["home"]["uuid"], "/boot": slots["boot"]["uuid"]}
    monkeypatch.setattr(ab, "_mount_uuid", mount_uuids.get)
    args = Namespace(layout=layout_file, transaction=transaction_file, target="B",
                     version=trusted["version"], checksum=trusted["checksum"],
                     build_id=trusted["build_id"])
    if failure == "build":
        args.build_id = "2644-final-550d0b83a3a2-20261219T103412Z"
    if failure in ("layout", "build"):
        with pytest.raises(ab.ContractError):
            ab.command_begin(args)
        assert not transaction_file.exists()
        return
    ab.command_begin(args)
    transaction = json.loads(transaction_file.read_text())
    assert transaction["status"] == "pending"
    assert transaction["target_slot"] == "B"
    assert transaction["build_id"] == data["build_id"]
    with pytest.raises(ab.ContractError):
        ab.observe_boot(transaction, "B", True, "wrong-build")
    assert ab.observe_boot(transaction, "B", True, data["build_id"])["status"] == "confirmed"
    assert ab.observe_boot(transaction, "B", False, data["build_id"])["status"] == "rollback_required"
    assert ab.observe_boot(transaction, "A", False)["status"] == "rolled_back"


@pytest.mark.parametrize(("version", "build"), [
    (PREVIEW, "2645-preview1-550d0b83a3a2-20261219T103412Z"),
    ("26.4.6", BUILD),
    ("26.4.1", "2641-rc4-550d0b83a3a2-20261219T103412Z"),
])
def test_stage_uses_controller_identity_validation(version, build):
    ab = load_ab()
    args = ab.build_parser().parse_args([
        "validate-identity", "--version", version, "--build-id", build,
    ])
    args.handler(args)
    stage = STAGE_PATH.read_text()
    assert stage.index("ming-ota-ab validate-identity") < stage.index("mount -o loop,ro")
    assert stage.index("ming-ota-ab validate-identity") < stage.index('find "${MOUNT_ROOT}"')


@pytest.mark.parametrize(("version", "build"), [
    ("26.4.6", ""),
    ("26.4.6", "2646-final"),
    ("26.4.6", "2645-final-550d0b83a3a2-20261219T103412Z"),
    ("26.4.6", "2646-final-notasha-20261219T103412Z"),
    ("26.4.6-unknown", BUILD),
    ("26.4.1", "2641-final-550d0b83a3a2-20261219T103412Z"),
])
def test_stage_identity_rejects_untraceable_or_unknown_build(version, build):
    ab = load_ab()
    with pytest.raises(ab.ContractError):
        ab.validate_identity(version, build)
