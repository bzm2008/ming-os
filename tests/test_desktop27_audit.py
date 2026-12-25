import json
from pathlib import Path
import subprocess
import sys


SCRIPT = Path(__file__).resolve().parents[1] / "tools/qa/audit-desktop27.py"


def write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def run_audit(repo, *args, format="json"):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), "--format", format, *args],
        capture_output=True, text=True, check=False,
    )


def test_references_are_scoped_and_classified(tmp_path):
    write(tmp_path, "build_onion_os.sh", "apt-get install xfce4-session\n")
    write(tmp_path, "modules/desktop.sh", "apt-get purge \\\n    xfwm4\n# Xfce note\nrm -f xfce.desktop\n")
    write(tmp_path, "assets/compat.py", "legacy_fallback = 'thunar'\n")
    write(tmp_path, "desktop/README.md", "Optional xfce4-terminal comparison\n")
    write(tmp_path, "desktop/wm/tests/test-x11.c", 'assert("xfwm4");\n')
    write(tmp_path, "tests/test_outside.py", "startxfce4\n")
    write(tmp_path, "docs/outside.md", "startxfce4\n")
    binary = tmp_path / "assets/image.bin"
    binary.write_bytes(b"\0xfwm4")

    result = run_audit(tmp_path)

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["ok"] and report["rootfs"] is None
    refs = report["references"]
    assert [(item["path"], item["line"]) for item in refs["source"]] == [("build_onion_os.sh", 1)]
    assert [(item["path"], item["line"]) for item in refs["cleanup_or_compatibility"]] == [
        ("modules/desktop.sh", 2), ("modules/desktop.sh", 4), ("assets/compat.py", 1),
    ]
    assert len(refs["documentation"]) == 2
    assert [item["path"] for item in refs["tests"]] == ["desktop/wm/tests/test-x11.c"]
    assert "outside" not in result.stdout

    markdown = run_audit(tmp_path, format="markdown")
    assert markdown.returncode == 0
    assert "## Cleanup or compatibility (3)" in markdown.stdout
    assert "`modules/desktop.sh:2`" in markdown.stdout


def test_rootfs_fails_on_retired_packages_and_session_targets(tmp_path):
    write(tmp_path, "build_onion_os.sh", "true\n")
    rootfs = tmp_path / "image"
    packages = ("xfce4-session", "xfce4-terminal", "xfconf", "thunar", "plank", "libgtk-4-1")
    write(rootfs, "var/lib/dpkg/status", "\n".join(
        f"Package: {package}\nStatus: install ok installed\n" for package in packages
    ) + "\nPackage: xfwm4\nStatus: deinstall ok config-files\n")
    write(rootfs, "usr/share/xsessions/ming.desktop",
          "[Desktop Entry]\nName=Ming\nExec=/usr/bin/ming-session\n")
    write(rootfs, "usr/share/wayland-sessions/fallback.desktop",
          "[Desktop Entry]\nExec=/usr/bin/startxfce4\n")
    write(rootfs, "usr/share/xsessions/xfce.desktop",
          "[Desktop Entry]\nExec=/usr/bin/ming-session\n")

    result = run_audit(tmp_path, "--rootfs", str(rootfs))

    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert not report["ok"]
    assert {item["package"] for item in report["rootfs"]["packages"]} == set(packages[:-1])
    assert {item["path"] for item in report["rootfs"]["sessions"]} == {
        "usr/share/xsessions/xfce.desktop", "usr/share/wayland-sessions/fallback.desktop",
    }


def test_rootfs_passes_clean_fixture_and_fails_missing_status(tmp_path):
    write(tmp_path, "build_onion_os.sh", "true\n")
    rootfs = tmp_path / "image"
    write(rootfs, "usr/share/xsessions/ming.desktop", "[Desktop Entry]\nExec=ming-session\n")
    missing = run_audit(tmp_path, "--rootfs", str(rootfs))
    assert missing.returncode == 1
    assert "Cannot inspect dpkg status" in missing.stdout

    write(rootfs, "var/lib/dpkg/status", "Package: libgtk-4-1\nStatus: install ok installed\n")
    clean = run_audit(tmp_path, "--rootfs", str(rootfs))
    assert clean.returncode == 0, clean.stdout
    assert json.loads(clean.stdout)["ok"]


def test_rootfs_refuses_session_target_outside_image(tmp_path):
    write(tmp_path, "build_onion_os.sh", "true\n")
    rootfs = tmp_path / "image"
    write(rootfs, "var/lib/dpkg/status", "")
    outside = write(tmp_path, "outside.desktop", "[Desktop Entry]\nExec=startxfce4\n")
    launcher = rootfs / "usr/share/xsessions/link.desktop"
    launcher.parent.mkdir(parents=True)
    launcher.symlink_to(outside)

    result = run_audit(tmp_path, "--rootfs", str(rootfs))

    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert not report["rootfs"]["sessions"]
    assert any("Path escapes rootfs" in error for error in report["rootfs"]["errors"])
