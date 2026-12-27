"""No VM, package, network, account, audio device or graphical session required."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import wave

import pytest

ROOT = Path(__file__).resolve().parents[1]
VM = ROOT / "tools/vm27"
sys.path.insert(0, str(VM))
try:
    import coco_guest as guest
    import coco_probe as probe
finally:
    sys.path.pop(0)


def test_pinned_candidate_and_identity_rejection(tmp_path, monkeypatch):
    run, sha, digest, size, mode = (VM / "coco-candidate").read_text().split()
    build = dict(profile="vm-test", release_eligible=False, architecture="amd64", version="27.0.0-beta.2",
                 source_commit=sha, iso_sha256=digest, iso_size=int(size))
    monkeypatch.setenv("CANDIDATE_SHA", sha)
    path = tmp_path / "build.json"
    for version in ("27.0.0-beta.2", "27.0.0-beta.3", "27.0.0-rc.1"):
        path.write_text(json.dumps(dict(build, version=version)))
        for ram in (2048, 4096):
            data = probe.candidate(tmp_path, ram, mode)
            assert data["run_id"] == run and data["memory_mib"] == ram and not data["passed"]
    for key, value in (("profile", "release"), ("release_eligible", True), ("iso_sha256", "d"*63),
                       ("iso_size", int(size) - 1), ("source_commit", "bad"), ("architecture", "arm64"),
                       ("version", "27.0.0")):
        path.write_text(json.dumps(dict(build, **{key: value})))
        with pytest.raises(RuntimeError):
            probe.candidate(tmp_path, 4096, mode)


def test_fail_closed_outside_ci(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", "fork/ming-os")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/codex/ming-os-27-dev")
    with patch.object(Path, "is_char_device", return_value=True):
        assert not probe.ci_only()
        monkeypatch.setenv("GITHUB_REPOSITORY", "bzm2008/ming-os")
        assert probe.ci_only()
        monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
        assert not probe.ci_only()


def test_deb_integrity_and_symlink_rejection(tmp_path, monkeypatch):
    sample = tmp_path / "fixture"
    sample.write_bytes(b"unit")
    monkeypatch.setattr(guest, "SIZE", 4)
    monkeypatch.setattr(guest, "DIGEST", hashlib.sha256(b"unit").hexdigest())
    guest.verify_deb(sample)
    link = tmp_path / "alias"
    link.symlink_to(sample)
    with pytest.raises(RuntimeError):
        guest.verify_deb(link)
    for data in (b"edit", b"smaller"):
        sample.write_bytes(data)
        with pytest.raises(RuntimeError):
            guest.verify_deb(sample)


def test_synthetic_stereo_rejects_silence_swapped_and_crosstalk(tmp_path):
    path = tmp_path / "test.wav"
    guest.test_wave(path, 1)
    with wave.open(str(path)) as source:
        assert source.getnchannels() == 2 and source.getframerate() == source.getnframes() == 8000
        pcm = source.readframes(source.getnframes())
    assert min(guest.peaks(pcm)) > 4900
    frames = [pcm[i:i+4] for i in range(0, len(pcm), 4)]
    for bad in (pcm[:640], bytes(len(pcm)), b"".join(f[2:]+f[:2] for f in frames),
                b"".join(f[:2]*2 for f in frames), b"".join(f[:2]+bytes(2) for f in frames)):
        assert guest.peaks(bad) == (0, 0)
    with pytest.raises(RuntimeError):
        guest.sink_peaks("auto_null")


def test_windows_must_be_owned_by_running_coco_and_large_enough():
    rows = ["0x0123  0 17 0 0 1000 550 other.Other host CoCo Music",
            "0x0223  0 25 0 0 35 35 cocomusic.Cocomusic host CoCo Music"]
    with patch.object(guest, "processes", return_value={25: (10, False)}):
        with patch.object(guest, "checked_output", return_value="\n".join(rows)):
            assert guest.main_window() is None
        rows.append("0x0323  0 25 0 0 1024 625 cocomusic.Cocomusic host CoCo Music")
        with patch.object(guest, "checked_output", return_value="\n".join(rows)):
            assert guest.main_window() == "0x0323"


def test_report_rejects_raw_text_injected_fields_and_nonfinite_values():
    for data in ({"status": "a string"}, {"status": "exit", "stderr": "unexpected"},
                 {"status": "window", "opens": "file:///tmp"}, {"status": "passed", "opens": True},
                 {"status": "exit", "cpu_peak_pct": float("nan")}, {"status": "exit", "user": 1}):
        with pytest.raises(RuntimeError):
            probe.check_guest(data)


def test_independent_acceptance_conditions():
    base = dict(status="passed", offline=True, user=True, package_verified=True, store_started=True,
                installed=True, desktop=True, renderer_restricted=True, opens=20, exits=20, observations=20,
                first_window_ms=3300, first_pss_kib=120001, cpu_peak_pct=2.1)
    assert probe.passed(probe.check_guest(dict(base, opens=1, exits=1)), "smoke")
    assert not probe.passed(base, "short")
    complete = dict(base, elapsed_s=3600, signal_hits=350, signal_samples=350, tone_verified=True,
                    left_peak=2000, right_peak=1950)
    assert probe.passed(probe.check_guest(complete), "hour")
    for changes in (dict(exits=19), dict(elapsed_s=3599), dict(x11_diagnostic_window=True),
                    dict(signal_hits=349), dict(offline=False), dict(installed=False),
                    dict(first_pss_kib=0), dict(left_peak=0), dict(renderer_restricted=False)):
        assert not probe.passed(probe.check_guest(dict(complete, **changes)), "hour")


def test_workflow_limits_network_artifacts_and_authentication():
    yaml = pytest.importorskip("yaml")
    text = (ROOT / ".github/workflows/ming-27-coco.yml").read_text()
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    job = workflow["jobs"]["offline"]
    assert job["strategy"]["matrix"]["memory"] == [2048, 4096]
    assert "bzm2008/ming-os" in job["if"] and "codex/ming-os-27-dev" in job["if"]
    assert guest.DIGEST in text and str(guest.SIZE) in text
    artifacts = [s for s in job["steps"] if "upload-artifact" in s.get("uses", "")]
    assert len(artifacts) == 1 and artifacts[0]["with"]["path"].endswith("/report/report.json")
    for step in job["steps"]:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True, timeout=3)
    for path in (VM / "coco_guest.py", VM / "coco_probe.py"):
        src = path.read_text()
        assert "no-" + "sandbox" not in src and "chmod 4755" not in src
        assert "sudo " not in src and "shell=True" not in src
