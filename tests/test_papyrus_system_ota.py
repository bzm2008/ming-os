from hashlib import sha256
import gzip
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "apps/papyrus/stage-system-ota.sh"
BUILD = ROOT / "apps/papyrus/build-workbench-deb.sh"
PACKAGE = "ming-papyrus-workbench"


def stage(version, wheel, output):
    return subprocess.run(
        ["sh", SCRIPT, version, wheel, output],
        env={**os.environ, "SOURCE_DATE_EPOCH": "1764920000"}, capture_output=True, timeout=30,
    )


@pytest.mark.parametrize("version", ["1.0\nDepends: something", "1:2.3", "1.0+", "../outside"])
def test_rejects_version_outside_papyrus_apt_delivery_format(tmp_path, version):
    fake = tmp_path / "fake.whl"
    fake.touch()
    built = subprocess.run(["sh", BUILD, "--version", version, fake, tmp_path / "out"],
                           capture_output=True, timeout=10)
    assert built.returncode == 2
    assert b"Invalid Papyrus Debian version" in built.stderr
    assert not (tmp_path / "out").exists()


def test_staging_does_not_overwrite_or_leave_false_success(tmp_path):
    fake = tmp_path / "fake.whl"
    fake.write_bytes(b"not pinned release input")
    output = tmp_path / "existing"
    output.mkdir()
    keep = output / "keep"
    keep.write_text("unchanged", encoding="utf-8")
    assert stage("0.1.0", fake, output).returncode == 2
    assert keep.read_text(encoding="utf-8") == "unchanged"
    candidate = tmp_path / "new"
    assert stage("0.1.0", fake, candidate).returncode != 0
    assert not candidate.exists()
    assert not list(tmp_path.glob(".papyrus-ota.*"))


@pytest.fixture
def verified_wheel():
    for tool in ("dpkg", "dpkg-deb", "dpkg-scanpackages", "gzip"):
        if not shutil.which(tool):
            pytest.skip(f"{tool} is not installed")
    wheel = os.environ.get("MING_TEST_PPTX_WHEEL")
    if not wheel:
        pytest.skip("set MING_TEST_PPTX_WHEEL to test with the pinned pure-Python wheel")
    return Path(wheel)


def test_candidate_is_an_exact_versioned_system_package_without_updater(tmp_path, verified_wheel):
    version = "0.1.0~preview9"
    output = tmp_path / "repo"
    for destination in (output, tmp_path / "identical"):
        result = stage(version, verified_wheel, destination)
        assert result.returncode == 0, result.stderr.decode()
    pool = Path("pool/main/m") / PACKAGE / f"{PACKAGE}_{version}_all.deb"
    archive = output / pool
    contract = {"apt_packages": [f"{PACKAGE}={version}"]}
    assert json.loads((output / "papyrus-apt-packages.json").read_text()) == contract
    declared_hash = (output / "SHA256SUMS").read_text().split()[0]
    assert declared_hash == sha256(archive.read_bytes()).hexdigest()
    assert archive.read_bytes() == (tmp_path / "identical" / pool).read_bytes()
    index_path = "main/binary-amd64/Packages"
    dist = output / "dists/trixie"
    packages = (dist / index_path).read_bytes()
    assert gzip.decompress((dist / (index_path + ".gz")).read_bytes()) == packages
    for field in (f"Package: {PACKAGE}", f"Version: {version}", "Architecture: all",
                  f"Filename: {pool}", f"SHA256: {declared_hash}"):
        assert field.encode() in packages
    release = (dist / "Release").read_text()
    for name in (index_path, index_path + ".gz"):
        content = (dist / name).read_bytes()
        assert f"{sha256(content).hexdigest()} {len(content):16d} {name}" in release
    assert not (dist / "InRelease").exists() and not (dist / "Release.gpg").exists()
    functions = (ROOT / "modules/06_ota_update.sh").read_text(encoding="utf-8")
    validator = functions.split("\nis_safe_apt_package() {", 1)[1].split("\n}", 1)[0]
    assert subprocess.run(["bash", "-c", f"is_safe_apt_package() {{{validator}\n}}; is_safe_apt_package \"$1\"",
                           "--", contract["apt_packages"][0]], check=False).returncode == 0

    control = subprocess.check_output(["dpkg-deb", "--ctrl-tarfile", archive], timeout=10)
    with tarfile.open(fileobj=io.BytesIO(control)) as stream:
        assert {item.name for item in stream if item.isfile()} == {"./control"}
    files = subprocess.check_output(["dpkg-deb", "--fsys-tarfile", archive], timeout=10)
    with tarfile.open(fileobj=io.BytesIO(files)) as stream:
        paths = {item.name for item in stream if item.isfile()}
    assert "./usr/bin/papyrus-workbench" in paths
    assert "./usr/share/applications/papyrus-workbench.desktop" in paths
    assert "./usr/share/ming-papyrus/workbench/browser.py" in paths
    assert not any(name.startswith("./opt/") or name.endswith((".so", ".AppImage", ".gguf", ".deb"))
                   or "office-host-spike" in name or "bridge-config.json" in name for name in paths)
