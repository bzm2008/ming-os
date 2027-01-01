"""Test the private rehearsal's evidence and refusal boundaries without opening any disk."""
import importlib.util
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/signedab2702"


@pytest.fixture
def qa(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    # A combined test session may already have imported ostree2701/run.py.
    # The isolated VM entry point always resolves tools/vm27/run.py.
    monkeypatch.delitem(sys.modules, "run", raising=False)
    spec = importlib.util.spec_from_file_location("signedab2702_probe", HERE / "probe.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe


def test_local_execution_and_other_refs_refused(qa, monkeypatch):
    monkeypatch.setenv("GITHUB_REF", "refs/heads/codex/ming-os-27-0-1")
    with pytest.raises(SystemExit):
        qa.main()
    for name in ("fetch-old.sh", "check.sh", "stage.sh"):
        subprocess.run(["bash", "-n", HERE / name], check=True, timeout=5)
    assert qa.BASE[1] in (HERE / "fetch-old.sh").read_text()


@pytest.mark.parametrize("slot", ["A", "B"])
def test_guest_scripts_bound_to_real_ming_owner_and_offline_cli(qa, slot):
    old = dict(source_commit=qa.BASE[1], version="27.0.1")
    new = dict(source_commit="a"*40, version="27.0.2", iso_sha256="f"*64,
               build_id="2702-release-aaaaaaaaaaaa-20270101T112233Z")
    vm = SimpleNamespace(old=old, new=new, fresh_owner=True)
    fs = MagicMock()
    fs.exists.return_value = fs.is_symlink.return_value = False
    qa.observe(vm, fs, slot)
    files = {p: raw for _, (p, raw), _ in fs.write.mock_calls}
    assert all(p.startswith(("/var/lib/ming-previous/", "/etc/systemd/system/ming-preserve-")) for p in files)
    assert all(b"mingtester" not in raw for raw in files.values())
    for p, raw in files.items():
        if p.endswith(".py"):
            compile(raw, p, "exec")
        elif not p.endswith(".service"):
            subprocess.run(["bash", "-n"], input=raw, check=True, timeout=5)
    watch = files[qa.guest.ROOT + "/observe"]
    assert b"passwd -S ming" in watch and b"PREVIOUS_DESKTOP_" in watch and b"grub-reboot" in watch
    assert b"read_media" not in watch
    if slot == "A":
        stage = files[qa.guest.ROOT + "/stage"]
        assert b"minisign -G -W" in stage and b"minisign -S " in stage and b"minisign -V " in stage
        assert b"unshare --mount --propagation private" in stage and b"remount,bind,ro" in stage
        assert b"isolated offline-stage --json" in stage and new["iso_sha256"].encode() in stage
        assert b"ming-ota-ab-stage --" not in stage and b"ming-update/ota-release.minisign.pub" in stage
        assert stage.index(b"PRESERVE_WRONG_KEY_REJECTED") < stage.index(b"isolated offline-stage")
    else:
        assert qa.guest.ROOT + "/stage" not in files


def test_recovery_proof_requires_same_signed_bundle_each_time(qa):
    first = b"PRESERVE_LAB_SIGNED PRESERVE_WRONG_KEY_REJECTED PRESERVE_PAYLOAD_REJECTED "
    serial = b"PRESERVE_VALID_SIGNATURE PRESERVE_STAGED " + b"a"*64 + b"\r\nPRESERVE_STATUS_EMPTY_RECORD"
    previous = qa.stage_result(first + serial)
    assert previous["real_offline_stage"] and not previous["offline_status_passed"]
    assert qa.stage_result(serial, previous)["bundle_sha256"] == previous["bundle_sha256"]
    for bad in (serial, first+serial+b" PRESERVE_ERROR_33", first+serial.split(b"PRESERVE_STATUS")[0],
                first+serial.replace(b"PRESERVE_VALID_SIGNATURE", b""), first+serial+serial):
        with pytest.raises((ValueError, AssertionError)):
            qa.stage_result(bad)
    with pytest.raises(AssertionError):
        qa.stage_result(serial.replace(b"a"*64, b"b"*64), previous)


def test_strict_migration_writer_set(qa):
    approved = runpy.run_path(str(ROOT / "assets/ming-slot-users.py"))["WRITERS"]
    assert set(approved) == {p[1:] for p in qa.WRITERS}
    for name, digest in qa.WRITERS.items():
        assert digest in approved[name[1:]]
    fs = MagicMock()
    fs.realpath.side_effect = lambda path: path
    fs.lstatns.return_value = dict(st_uid=0)
    expected = {**qa.ENGINE, **qa.WRITERS, qa.beta_stage_pin.KEY: qa.beta_stage_pin.KEY_SHA}
    info = dict(version="27.0.1", source_commit=qa.BASE[1], profile="release-candidate", release_eligible=True,
                xiahai_included=False, architecture="amd64", build_id="2701-release-5669ed59e2f3-20261231T000000Z")
    fs.read_file.side_effect = {"/etc/ming-version": b"27.0.1\n", "/etc/ming-ota-slot": b"A\n",
                                "/etc/ming-os-build.json": json.dumps(info).encode()}.__getitem__
    fs.checksum.side_effect = lambda method, path: expected[path]
    qa.check_slot(fs, info, "A")
    for name in expected:
        saved = expected[name]
        expected[name] = "0"*64
        with pytest.raises(AssertionError):
            qa.check_slot(fs, info, "A")
        expected[name] = saved


def test_owner_home_scopes_only_fixture_reads(qa):
    fs = MagicMock()
    fs.realpath.side_effect = lambda path: path
    view = qa.OwnerHome(fs)
    assert view.realpath("/mingtester/previous.txt") == "/mingtester/previous.txt"
    fs.realpath.assert_called_once_with("/ming/previous.txt")
    for path in ("/mingtester/../other", "/mingtester2", "/etc/passwd"):
        with pytest.raises(AssertionError):
            view.read_file(path)
    with pytest.raises(AttributeError):
        view.write("/mingtester/previous.txt", b"")
    fs.realpath.side_effect = lambda path: "/other"
    with pytest.raises(AssertionError):
        view.realpath("/mingtester/previous.txt")


def test_real_local_document_and_application_round_trip(qa, tmp_path, monkeypatch):
    """Use a disposable synthetic profile. This exercises no login, signature or VM."""
    monkeypatch.syspath_prepend(str(ROOT / "desktop/shell"))
    monkeypatch.syspath_prepend(str(ROOT / "apps/ming-tools"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    fixture = qa.continuity_checks.fixture
    for name, content in ((fixture.SETTINGS, '{"oobe":{"completed":true}}'), (fixture.ACCOUNT, "configured\n")):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    for phase in ("seed", "recovered", "upgraded", "returned", "persisted"):
        fixture.exercise(tmp_path, phase)
        assert (tmp_path / "previous.txt").read_bytes() == fixture.DOC
    assert (tmp_path / fixture.SECOND).read_bytes() == fixture.AFTER
    (tmp_path / fixture.SECOND).write_bytes(b"lost")
    with pytest.raises(AssertionError):
        fixture.exercise(tmp_path, "persisted")


@pytest.mark.skipif(not shutil.which("jq"), reason="jq unavailable")
def test_evidence_gate_does_not_accept_repeated_first_run(qa):
    gate = (HERE / "check.sh").read_text().split('--arg id "$GITHUB_RUN_ID" ', 1)[1].split("'")[1]
    doc = dict(passed=True, candidate=dict(source_commit="x", run="1", version="27.0.2"),
               baseline=dict(iso_sha256=qa.BASE[2]), first=dict(real_offline_stage=True, wrong_key_rejected=True,
               payload_corruption_rejected=True), retry=dict(real_offline_stage=True),
               rejected=dict(transaction="rollback_required"), recovered=dict(transaction="rolled_back"),
               upgraded=dict(home={}), returned=dict(home={}), persisted=dict(transaction="confirmed", home={}),
               sessions={k:dict(pam_login=True, oobe_opened=k=="seed") for k in
                         ("seed","recovered","upgraded","returned","persisted")})
    def evaluate():
        return subprocess.run(["jq", "-e", "--arg", "id", "1", "--arg", "sha", "x", gate],
                              input=json.dumps(doc), capture_output=True, text=True, timeout=5).returncode
    assert evaluate() == 0
    doc["sessions"]["returned"]["oobe_opened"] = True
    assert evaluate() == 1


def test_source_preflight_refuses_unreviewed_writer(qa, tmp_path, monkeypatch):
    monkeypatch.setattr(qa, "WRITERS", {"/usr/lib/ming-os/ming_shell/desktop_grid.py":
                                        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"})
    path = tmp_path / "desktop/shell/ming_shell/desktop_grid.py"
    path.parent.mkdir(parents=True)
    path.touch()
    qa.writer_preflight(tmp_path)
    path.write_text("# changed")
    with pytest.raises(AssertionError):
        qa.writer_preflight(tmp_path)
