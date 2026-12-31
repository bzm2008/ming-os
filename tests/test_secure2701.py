"""No firmware, package lookup, disk tool, VM or network is invoked here."""
import importlib.util
import json
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT/"tools/qa/secure-boot27"
FLOW = ROOT/".github/workflows/ming-2701-secure.yml"
spec = importlib.util.spec_from_file_location("patch_secure", QA/"secure2701.py")
lab = importlib.util.module_from_spec(spec)
original = sys.path[:]
try:
    spec.loader.exec_module(lab)
finally:
    sys.path[:] = original

PIN = ("53110000011", "a"*40, "b"*64, 1860000000, "02")
DENIED = 'BdsDxe: failed to load Boot0001 "UEFI QEMU DVD-ROM QM00001" from PciRoot(0x0)/Sata(0x0): Access Denied'


def test_patch_pin_and_retry_never_alias_first_or_old(tmp_path):
    sample = tmp_path/"witness"
    line = " ".join(map(str, PIN))+"\n"
    sample.write_text(line)
    assert lab.pin2701.request(sample) == PIN
    link = tmp_path/"link"
    link.symlink_to(sample)
    with pytest.raises(ValueError):
        lab.pin2701.request(link)
    for wrong in (line.rstrip(), line+line, line.replace(" 02", " 2"), line.replace(" 02", " 00"),
                  line.replace(" 02", ""), line.replace(" 02", " 001"), line.replace("1860000000", "900000000"),
                  *(line.replace(PIN[n], value) for n, value in enumerate(lab.pin2701.FIRST))):
        sample.write_text(wrong)
        with pytest.raises(ValueError):
            lab.pin2701.request(sample)


def records():
    build = dict(version="27.0.1", profile="release-candidate", source_commit=PIN[1],
                 iso_sha256=PIN[2], iso_size=PIN[3], release_eligible=True)
    profile = dict(source_ref="refs/heads/codex/ming-os-27-0-1", run=int(PIN[0]), compressed_readback=True,
                   production_signed=False, ship_authorized=False, legal_review_complete=False, boot_payloads_sha256="f"*64)
    proof = dict(ship_authorized=False, commit=PIN[1], fat_repeat_match=True, boot_payloads_sha256="f"*64)
    return build, profile, proof


def test_patch_rejects_crossed_origin_and_stale_proof():
    good = records()
    out = lab.bind(PIN, *good, "f"*64)
    assert out["retry"] == "02" and out["publication_authorized"] is False
    for i, changes in enumerate((
        dict(version="27.0.0", profile="vm-test", source_commit="c"*40, iso_sha256="c"*64,
             iso_size=1860000000.0, release_eligible=1),
        dict(source_ref="refs/heads/codex/ming-os-27-release", run=1, compressed_readback=False,
             production_signed=True, ship_authorized=True, legal_review_complete=True, boot_payloads_sha256="e"*64),
        dict(ship_authorized=True, commit="a"*12, fat_repeat_match=False, boot_payloads_sha256="e"*64))):
        for key, value in changes.items():
            bad = records()
            bad[i][key] = value
            with pytest.raises(ValueError):
                lab.bind(PIN, *bad, "f"*64)
    with pytest.raises(ValueError):
        lab.bind(PIN, *good, "d"*64)


def test_unsigned_control_must_execute_only_on_ordinary_uefi():
    probe = lab.measure.evidence
    lab.negative_result((probe(""), True), (probe(DENIED), False))
    for ordinary, ran, secure, accepted in (
        ("", False, DENIED, False), (DENIED, True, DENIED, False), ("", True, DENIED, True),
        ("", True, "", False), ("", True, DENIED+"\nLinux version 6.12", False),
        ("", True, DENIED.replace("DVD-ROM","PXE"), False)):
        with pytest.raises(ValueError):
            lab.negative_result((probe(ordinary), ran), (probe(secure), accepted))


def test_install_requires_real_first_login_and_exact_disk_grub(tmp_path, monkeypatch):
    import tempfile
    vm = Mock()
    result = {}
    monkeypatch.setattr(lab, "tempfile", SimpleNamespace(
        TemporaryDirectory=lambda **_: tempfile.TemporaryDirectory(dir=tmp_path)))
    monkeypatch.setattr(lab, "shutil", SimpleNamespace(disk_usage=lambda _: SimpleNamespace(free=36*1024**3)))
    monkeypatch.setattr(lab.installed,"EnrolledVM",lambda *_: vm)
    monkeypatch.setattr(lab.measure,"save",lambda name, data: result.update(data))
    monkeypatch.setattr(lab.installed,"observe",Mock())
    monkeypatch.setattr(lab.installed,"inspect_disk",lambda *_: {"SecureBoot": 1})
    monkeypatch.setattr(lab.run,"exercise",Mock())
    with pytest.raises(RuntimeError, match="authenticated"):
        lab.install(dict(candidate={}), "test", {})
    assert not result["passed"]
    lab.installed.observe.assert_not_called()
    lab.run.exercise.side_effect = lab.installed.FirstLogin
    monkeypatch.setattr(lab,"read",lambda _: {"sha256":{"grubx64.efi":"a"*64},"fallback_matches":True})
    monkeypatch.setattr(lab.signed_live,"digest",lambda _: "c"*64)
    with pytest.raises(ValueError, match="disk GRUB"):
        lab.install(dict(candidate={}), "test", {})
    assert not result["passed"]
    monkeypatch.setattr(lab.signed_live,"digest",lambda _: "a"*64)
    lab.install(dict(candidate={}), "test", {})
    assert result["passed"] and result["disk_grub_exact_package"]
    assert vm.stop.call_count == 3


def test_independent_scope_no_writes_or_credential_exports():
    workflow = FLOW.read_text()
    runner = (QA/"offline2701").read_text()
    assert workflow.split("on:\n",1)[1].split("permissions:",1)[0].splitlines() == [
        "  push:", "    branches: [codex/ming-os-27-0-1]", "    paths: ['tools/qa/secure-boot27/request-2701']"]
    for term in ("ming-2701-iso.yml", ".head_sha==$sha", '.event=="push"', '.name=="image"',
                 'gh run download "$run" --repo', "ming27-release-$sha", "persist-credentials: false",
                 "offline2701 negative", "offline2701 live", "offline2701 install"):
        assert term in workflow
    assert "--network=none --read-only --cap-drop=ALL" in runner and ":/media:ro" in runner
    for term in ("--privileged","sbsign ","mokutil ","efibootmgr ","--disable-shim-lock","secrets.", "contents: write"):
        assert term not in workflow+runner+(QA/"secure2701.py").read_text()
    upload = workflow.split("path: |")[-1]
    assert all(term not in upload for term in ("*", ".serial", "private", ".fd", ".qcow2", "account", "terminal.png"))
    assert "/install/desktop.png" in upload and "/negative/control-result.json" in upload
    subprocess.run(["bash", "-n", QA/"offline2701"], check=True)
    for block in workflow.split("run: |\n")[1:]:
        subprocess.run(["bash", "-n"], input=textwrap.dedent(block.split("\n      - ",1)[0]), universal_newlines=True, check=True)


@pytest.mark.skipif(not shutil.which("jq"), reason="jq required")
def test_job_gate_requires_consistent_observations(tmp_path):
    # Exercise only the fixed final local jq expressions with synthetic records.
    block = FLOW.read_text().split("Require all three independent observations",1)[1]
    script = textwrap.dedent(block.split('cd "$RUNNER_TEMP/report"\n')[1].split('      - uses:',1)[0])
    commands = [shlex.split("jq "+part.replace("\\\n", " ")) for part in ("\n"+script).split("\njq ")[1:]]
    assert len(commands) == 4
    base = lab.bind(PIN, *records(), "f"*64)
    files = {
        "packages.json":base, "live/optical-chain.json":base, "install/optical-chain.json":base,
        "negative/control-result.json":dict(passed=True, ordinary_marker=True, enrolled_optical_denial=True,
                                            candidate_tested=False),
        "live/live-result.json":dict(base, passed=True, ordinary_uefi_live=True, secure_boot_live_verified=True),
        "install/installed-result.json":dict(base, passed=True, disk_only_login=True,
            secure_boot_installed_verified=True, disk_grub_exact_package=True,
            runtime=dict(SecureBoot=1, SetupMode=0, lockdown="integrity"))}
    for name, item in files.items():
        dest = tmp_path/name
        dest.parent.mkdir(exist_ok=True)
        dest.write_text(json.dumps(item))
    def gate():
        return max(subprocess.run(command, cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5).returncode
                   for command in commands)
    assert gate() == 0
    for name, wrong in (("negative/control-result.json",dict(ordinary_marker=False)),
                        ("install/installed-result.json",dict(runtime=dict(SecureBoot=0))),
                        ("live/live-result.json",dict(secure_boot_live_verified=False)),
                        ("install/optical-chain.json",dict(candidate={"version":"27.0.0"})),
                        ("live/optical-chain.json",dict(retry="01"))):
        dest = tmp_path/name
        dest.write_text(json.dumps(files[name] | wrong))
        assert gate() != 0
        dest.write_text(json.dumps(files[name]))
