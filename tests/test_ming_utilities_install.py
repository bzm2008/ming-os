from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def installer():
    script = (ROOT / "modules/02_apps.sh").read_text()
    body = script.split("install_ming_calculator() {", 1)[1].split("\n}\n", 1)[0]
    return "set -eu\ninstall_ming_calculator() {" + body + "\n}\ninstall_ming_calculator \"$1\" \"$2\"\n"


def test_calculator_stages_only_native_runtime_components(tmp_path):
    source = ROOT / "apps/ming-calculator"
    subprocess.run(["bash", "-c", installer(), "_", str(source), str(tmp_path)],
                   timeout=10, check=True)
    expected = "usr/local/lib/ming-os/ming-calculator"
    paths = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert paths == {
        *(f"{expected}/{name}" for name in ("main.py", "calculator.py", "style.css")),
        "usr/share/applications/ming-calculator.desktop",
        "usr/share/icons/hicolor/scalable/apps/ming-calculator.svg",
    }
    desktop = tmp_path / "usr/share/applications/ming-calculator.desktop"
    assert f"Exec=/usr/bin/python3 /{expected}/main.py" in desktop.read_text()
    if shutil.which("desktop-file-validate"):
        subprocess.run(["desktop-file-validate", str(desktop)], timeout=10, check=True)


def test_missing_calculator_source_stops_before_installation(tmp_path):
    source = tmp_path / "none"
    stage = tmp_path / "stage"
    result = subprocess.run(["bash", "-c", installer(), "_", str(source), str(stage)],
                            timeout=10, capture_output=True)
    assert result.returncode != 0
    assert not stage.exists()


def test_calculator_is_a_hashed_image_input_and_advanced_compatibility_stays():
    source = (ROOT / "build_onion_os.sh").read_text()
    assert source.count("apps/ming-calculator") >= 3  # no-symlink input, fingerprint and chroot copy
    image = (ROOT / "modules/02_apps.sh").read_text()
    assert "run_required_step install_ming_calculator" in image
    assert "gnome-calculator" in image
