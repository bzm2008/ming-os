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
    run, sha, digest, size, mode = (VM / "coco-candidate").read_text().splitlines()[0].split()
    no_overlay = tmp_path / "candidate"
    no_overlay.write_text(" ".join((run, sha, digest, size, mode)) + "\n")
    monkeypatch.setattr(probe, "PIN", no_overlay)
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


def test_tone_follows_original_window_despite_title_change_and_lyrics():
    cases = [(1100, 700, "main"), (440, 96, "mini"), (76, 88, "docked")]
    for width, height, role in cases:
        rows = [f"0x0012 0 25 0 0 {width} {height} electron.Electron host stereo-test.wav",
                "0x0013 0 25 0 0 820 150 cocomusic.Cocomusic host CoCo Music 桌面歌词"]
        def read(command, *args):
            return "\n".join(rows) if command == "wmctrl" else "IsViewable"
        with patch.object(guest, "processes", return_value={25: (1, False, False), 26: (2, True, True)}), \
                patch.object(guest, "checked_output", side_effect=read):
            report = {"status": "tone"}
            guest.observe_player(report, "0x0012", 25)
            assert report["audio_role"] == role and report["lyrics_visible"]
            assert "stereo-test.wav" not in json.dumps(probe.check_guest(report))
            with pytest.raises(RuntimeError):
                guest.observe_player(report, "0x0012", 26)
            with pytest.raises(RuntimeError):
                guest.observe_player(report, "0x0013", 25)
            if role != "main":
                assert guest.main_window() is None


def test_independent_acceptance_conditions():
    base = dict(status="passed", offline=True, user=True, package_verified=True, store_started=True,
                store_state="installed", store_installed=True, store_named_coco=True,
                installed=True, desktop=True, renderer_restricted=True, opens=20, exits=20, observations=20,
                window_viewable=True, wm_delete_supported=True, binary_verified=True, desktop_arguments_valid=True,
                first_window_ms=3300, first_pss_kib=120001, cpu_peak_pct=2.1)
    assert probe.passed(probe.check_guest(dict(base, opens=1, exits=1)), "smoke")
    assert not probe.passed(base, "short")
    assert probe.normal_cycles_passed(dict(base, status="audio_window"), "short")
    assert not probe.normal_cycles_passed(dict(base, exits=19), "short")
    complete = dict(base, elapsed_s=3600, signal_hits=350, signal_samples=350, tone_verified=True,
                    audio_main_opened=True, audio_delete_supported=True, audio_forwarded=True,
                    audio_window_viewable=True, audio_main_pid_unchanged=True, audio_renderer_restricted=True,
                    audio_hda=True, audio_closed=True, audio_forward_rc=0, audio_initial_width=1100,
                    audio_initial_height=700, audio_renderer_count=1, audio_width=440, audio_height=96,
                    audio_role="mini",
                    left_peak=2000, right_peak=1950)
    assert probe.passed(probe.check_guest(complete), "hour")
    for changes in (dict(exits=19), dict(elapsed_s=3599), dict(x11_diagnostic_window=True),
                    dict(signal_hits=349), dict(offline=False), dict(installed=False),
                    dict(first_pss_kib=0), dict(left_peak=0), dict(renderer_restricted=False),
                    dict(audio_renderer_restricted=False), dict(audio_main_pid_unchanged=False),
                    dict(audio_window_viewable=False), dict(audio_closed=False), dict(audio_forward_rc=1),
                    dict(audio_role="main"), dict(audio_role="other", lyrics_visible=True),
                    dict(window_viewable=False), dict(wm_delete_supported=False),
                    dict(store_state="install_failed"), dict(store_installed=False)):
        assert not probe.passed(probe.check_guest(dict(complete, **changes)), "hour")


def test_playback_failure_cannot_erase_twenty_verified_plain_starts(tmp_path, monkeypatch):
    launches = []
    active = []
    report = {}

    def start(argv, **options):
        assert not active
        launches.append(argv)
        active.append(True)
        return object()

    def audio(*args):
        assert not active and len(launches) == 20
        raise RuntimeError("audio session failed")

    monkeypatch.setattr(guest, "launcher", lambda report: "cocomusic")
    monkeypatch.setattr(guest, "processes", lambda: {2: (1, True, True)} if active else {})
    monkeypatch.setattr(guest.subprocess, "Popen", start)
    monkeypatch.setattr(guest.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(guest, "checked_output", lambda *args: "IsViewable WM_DELETE_WINDOW")
    monkeypatch.setattr(guest, "main_window", lambda: "0x0012")
    monkeypatch.setattr(guest, "metrics", lambda report: None)
    monkeypatch.setattr(guest, "close", lambda window, proc: active.pop())
    monkeypatch.setattr(guest, "audio_session", audio)
    with pytest.raises(RuntimeError, match="audio session failed"):
        guest.cycles(report, "short", tmp_path)
    assert launches == [["cocomusic"]] * 20
    assert report["opens"] == report["exits"] == 20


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
            subprocess.run(["bash", "-n"], input=step["run"], universal_newlines=True, check=True, timeout=3)
    for path in (VM / "coco_guest.py", VM / "coco_probe.py"):
        src = path.read_text()
        assert "no-" + "sandbox" not in src and "chmod 4755" not in src
        assert "sudo " not in src and "shell=True" not in src


def test_only_new_local_transaction_is_classified(tmp_path, monkeypatch):
    journal = tmp_path / "events"
    monkeypatch.setattr(guest, "JOURNAL", journal)
    previous = dict(action="install", provider="local-deb", app_id="cocomusic", state="installed")
    journal.write_text(json.dumps(previous) + "\n")
    pos = journal.stat().st_size
    assert guest.journal_update(pos) is None
    with journal.open("a") as handle:
        handle.write(json.dumps(dict(previous, app_id="another")) + "\n")
        handle.write(json.dumps(dict(previous, provider="remote")) + "\n")
        handle.write(json.dumps(dict(previous, state="install_failed", message="private")) + "\n")
    assert guest.journal_update(pos) == ("install_failed", True)
    journal.write_text(json.dumps(dict(previous, state="private")))
    assert guest.journal_update(0) == ("unknown", True)
    for injected in ({"store_state": "private"}, {"apt_plan_libraries": ["private"]},
                     {"minimal_plan": "private"}, {"debian_result": "private"}):
        with pytest.raises(RuntimeError):
            probe.check_guest(dict(status="install", **injected))


def test_apt_plan_requires_only_pinned_version():
    plan = "Inst cocomusic (0.1.8 local-deb [amd64])\nConf cocomusic (0.1.8 local-deb [amd64])\n"
    def check(code, text):
        return guest.plan_summary(subprocess.CompletedProcess([], code, text, ""))
    assert check(0, plan) == ("ok", 0, 1, True)
    for body in (plan + "Inst extra (1.0)\n", "Remv other\n"+plan, plan.replace("0.1.8", "1.0"),
                 plan + "Conf other\n", "", "Conf cocomusic (0.1.8 local-deb [amd64])\n"):
        assert not check(0, body)[3]
    assert not check(100, plan)[3]
    assert check(100, "Depends: libnotify4")[0] == "dependency"


def test_diagnostics_never_emit_freeform_content():
    assert probe.feedback("空间不足，请检查 private") == "space"
    assert probe.feedback("授权被取消 private") == "authorization"
    assert probe.feedback("任意内容") == "unrecognized"
    assert guest.apt_reason("Failed to fetch https://invalid.example/private") == "repository"
    assert guest.apt_reason("dpkg: post-installation script returned 1") == "maintainer_script"
    assert guest.apt_reason("No space left on device") == "disk"
    assert guest.apt_reason("Could not get lock /private") == "lock"
    assert guest.apt_reason("Permission denied: /private") == "permission"
    assert guest.apt_reason("private") == "other"


def test_beta3_overlay_is_explicit_and_never_an_iso_acceptance(tmp_path, monkeypatch):
    run, sha, digest, size = probe.BASE
    pin = tmp_path / "pin"
    first = " ".join((run, sha, digest, size, "short"))
    pin.write_text(first + "\ncomponent_overlay=ming-package-installer@" + probe.PATCH_COMMIT + "\n")
    monkeypatch.setattr(probe, "PIN", pin)
    monkeypatch.setenv("GITHUB_SHA", "a"*40)
    monkeypatch.setenv("CANDIDATE_SHA", sha)
    build = dict(profile="vm-test", release_eligible=False, architecture="amd64", version="27.0.0-beta.3",
                 source_commit=sha, iso_sha256=digest, iso_size=int(size))
    path = tmp_path / "build.json"
    path.write_text(json.dumps(build))
    report = probe.candidate(tmp_path, 4096, "short")
    assert report["component_overlay"] and not report["component_applied"]
    with pytest.raises(RuntimeError):
        probe.record_outcome(report, True)
    report["component_applied"] = True
    probe.record_outcome(report, True)
    assert report["component_test_passed"] and not report["passed"]
    path.write_text(json.dumps(dict(build, version="27.0.0-rc.1")))
    with pytest.raises(RuntimeError):
        probe.candidate(tmp_path, 4096, "short")
    pin.write_text(first + "\ncomponent_overlay=unapproved\n")
    with pytest.raises(RuntimeError):
        probe.candidate(tmp_path, 4096, "short")
    pin.write_text(first + "\n")
    original = probe.candidate(tmp_path, 4096, "short")
    probe.component(None, original)
    probe.record_outcome(original, True)
    assert original["passed"] and not original["component_overlay"] and not original["component_test_passed"]


def test_component_rejects_mismatched_source_guest_and_permissions(tmp_path, monkeypatch):
    from unittest.mock import Mock
    disk = Mock()
    disk.realpath.return_value = probe.INSTALLER
    disk.is_file.return_value = True
    disk.statns.return_value = dict(st_uid=0, st_gid=0, st_nlink=1, st_mode=0o100755)
    report = dict(component_overlay=True)
    sample = tmp_path / "test.py"
    sample.write_bytes(b"test component")
    monkeypatch.setattr(probe, "SOURCE", sample)
    with pytest.raises(RuntimeError):
        probe.component(disk, report)
    monkeypatch.setattr(probe, "NEW_DIGEST", hashlib.sha256(sample.read_bytes()).hexdigest())
    disk.checksum.return_value = "bad"
    with pytest.raises(RuntimeError):
        probe.component(disk, report)
    disk.checksum.return_value = probe.OLD_DIGEST
    disk.statns.return_value["st_nlink"] = 2
    with pytest.raises(RuntimeError):
        probe.component(disk, report)
    disk.write.assert_not_called()
    disk.statns.return_value["st_nlink"] = 1
    disk.checksum.side_effect = [probe.OLD_DIGEST, probe.NEW_DIGEST]
    probe.component(disk, report)
    disk.write.assert_called_once_with("/usr/local/sbin/ming-package-installer", sample.read_bytes())
    assert report["component_applied"]


def test_process_arguments_use_exact_binary_even_for_zygote_titles():
    assert guest.electron_args(b"/opt/CoCo Music/cocomusic\0--type=renderer\0") == [b"--type=renderer"]
    assert guest.electron_args(b"/opt/CoCo Music/cocomusic --type=renderer --lang=zh-CN\0\0")[0] == b"--type=renderer"
    assert guest.electron_args(b"/tmp/cocomusic\0--type=renderer") is None
    assert guest.electron_args(b"/opt/CoCo Music/cocomusic-helper\0") is None
