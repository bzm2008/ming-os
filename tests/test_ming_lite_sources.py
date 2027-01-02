"""Corresponding source selection follows the installed binary/source versions."""

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
from unittest.mock import patch

import pytest


MODULE = Path(__file__).resolve().parents[1] / "apps/ming-agent/android/runtime/collect_sources.py"
SPEC = importlib.util.spec_from_file_location("ming_lite_sources", MODULE)
sources = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sources)
DIST_SPEC = importlib.util.spec_from_file_location("lite_distribution", MODULE.with_name("prepare_distribution.py"))
distribution = importlib.util.module_from_spec(DIST_SPEC)
DIST_SPEC.loader.exec_module(distribution)


def test_source_identity_preserves_epoch_and_explicit_source_version(tmp_path):
    layer = tmp_path / "rootfs.tar"
    status = ("Package: libthing\nVersion: 1:2.0-3+b1\nSource: thing (1:2.0-3)\n\n"
              "Package: thing-common\nVersion: 1:2.0-3\nSource: thing\n\n"
              "Package: native\nVersion: 7.2\n")
    with tarfile.open(layer, "w") as tree:
        member = tarfile.TarInfo("var/lib/dpkg/status")
        member.size = len(status.encode())
        tree.addfile(member, io.BytesIO(status.encode()))
    assert sources.installed_sources(layer) == {
        ("thing", "1:2.0-3"): ["libthing", "thing-common"], ("native", "7.2"): ["native"]}


def test_source_bundle_requires_every_dsc_archive_and_checks_sha256(tmp_path):
    payload = b"source payload"
    sha = hashlib.sha256(payload).hexdigest()
    descriptor = f"Format: 3.0 (native)\nChecksums-Sha256:\n {sha} {len(payload)} thing.tar.xz\n"
    contents = {"descriptor": ("thing.dsc", descriptor.encode()), "archive": ("thing.tar.xz", payload),
                "git": ("thing.git.tar.xz", b"optional dgit source")}

    def api(path):
        if path.startswith("package/"):
            assert "1%3A2.0-3" in path
            return {"result": [{"hash": key} for key in contents]}
        return {"result": [{"name": contents[path.split('/')[1]][0]}]}

    def download(digest, target):
        target.write_bytes(contents[digest][1])

    with patch.object(sources, "api", side_effect=api), patch.object(sources, "snapshot_file", side_effect=download):
        result = sources.collect_debian(("thing", "1:2.0-3"), ["libthing"], tmp_path)
        assert result["binaries"] == ["libthing"]
        assert len(result["files"]) == 3
        contents["archive"] = ("thing.tar.xz", b"damaged source")
        with pytest.raises(ValueError, match="SHA-256"):
            sources.collect_debian(("thing", "1:2.0-3"), ["libthing"], tmp_path)


def test_snapshot_filename_cannot_escape_source_directory(tmp_path):
    with patch.object(sources, "api", side_effect=[{"result": [{"hash": "x"}]},
            {"result": [{"name": "../../escape"}]}]):
        with pytest.raises(ValueError, match="Unsafe"):
            sources.collect_debian(("thing", "1.0"), [], tmp_path)
    assert not (tmp_path.parent / "escape").exists()


def test_distribution_rejects_missing_changed_and_foreign_build_sources(tmp_path):
    root = tmp_path / "sources"
    root.mkdir()
    payload = root / "thing.tar.xz"
    payload.write_bytes(b"source")
    file = {"path": payload.name, "size": 6, "sha256": hashlib.sha256(b"source").hexdigest()}
    report = {"version": "0.1.0-preview", "platforms": {"arm64-v8a": {"sha256": "a" * 64}}}
    index = {"schema": 1, "version": report["version"], "runtime": report["platforms"],
             "debian": [{"files": [file]}], "upstream": [file]}
    (root / "sources.json").write_text(json.dumps(index))
    assert distribution.verify_sources(tmp_path, report) == root
    with pytest.raises(ValueError, match="different runtime"):
        distribution.verify_sources(tmp_path, {**report, "version": "0.2.0-preview"})
    payload.write_bytes(b"damage")
    with pytest.raises(ValueError, match="checksum"):
        distribution.verify_sources(tmp_path, report)
    payload.unlink()
    with pytest.raises(ValueError, match="path"):
        distribution.verify_sources(tmp_path, report)
