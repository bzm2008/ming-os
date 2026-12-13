"""Exercise runtime packaging and interrupted downloads without real network calls."""

import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile
from unittest.mock import patch
import zipfile

import pytest


MODULE = Path(__file__).resolve().parents[1] / "apps/ming-agent/android/runtime/build_runtime.py"
SPEC = importlib.util.spec_from_file_location("ming_lite_builder", MODULE)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def test_failed_download_keeps_cache_and_retry_promotes_only_verified_file(tmp_path):
    target = tmp_path / "component.tar"
    target.write_bytes(b"old interrupted cache")
    content = b"verified payload"
    digest = hashlib.sha256(content).hexdigest()
    with patch.object(builder.urllib.request, "urlopen", return_value=io.BytesIO(b"damaged")):
        with pytest.raises(ValueError, match="SHA-256"):
            builder.download("https://example.invalid/component", target, digest)
    assert target.read_bytes() == b"old interrupted cache"
    assert not list(tmp_path.glob("*.part"))
    with patch.object(builder.urllib.request, "urlopen", return_value=io.BytesIO(content)):
        builder.download("https://example.invalid/component", target, digest)
    assert target.read_bytes() == content
    with patch.object(builder.urllib.request, "urlopen", side_effect=AssertionError("cache should be used")):
        builder.download("https://example.invalid/component", target, digest)


def test_network_interruption_never_leaves_a_valid_cache_name(tmp_path):
    class Interrupted(io.BytesIO):
        def read(self, *_args):
            raise OSError("connection interrupted")

    target = tmp_path / "component.tar"
    with patch.object(builder.urllib.request, "urlopen", return_value=Interrupted()):
        with pytest.raises(OSError):
            builder.download("https://example.invalid/component", target, "a" * 64)
    assert not target.exists()
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("name", ["../escape", "/absolute", "dir/../../escape"])
def test_archive_rejects_tar_path_traversal(tmp_path, name):
    source = tmp_path / "input.tar"
    with tarfile.open(source, "w") as tar:
        entry = tarfile.TarInfo(name)
        entry.size = 1
        tar.addfile(entry, io.BytesIO(b"x"))
    with zipfile.ZipFile(tmp_path / "runtime.zip", "w") as target:
        with pytest.raises(ValueError, match="guest path"):
            builder.RootfsArchive(target).add_tar(source)


def test_version_is_validated_before_build_mutates_output(tmp_path):
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="version"):
        builder.build(output, tmp_path / "cache", tmp_path, "../../escape")
    assert not output.exists()
