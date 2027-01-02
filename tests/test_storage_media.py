"""Structural guards only. Partition tools are CI-only in a private workspace."""
from pathlib import Path
import sys
import tempfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/vm27"))
import storage_media as media
sys.path.pop(0)


def test_integer_sized_private_new_files_only(tmp_path):
    subject = tmp_path.resolve() / "fixture.part"
    media._new(subject, 512)
    assert subject.is_file()
    with pytest.raises(FileExistsError):
        media._new(subject, 256)
    with pytest.raises(ValueError):
        media._regular(subject, 513)
    other = tmp_path.resolve() / "different"
    other.symlink_to(subject)
    with pytest.raises(ValueError):
        media._regular(other, 512)
    assert subject.stat().st_size == 512


def test_ci_only_no_writable_windows_volumes(tmp_path, monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(media, "_run", lambda *_: pytest.fail("external invocation"))
    with pytest.raises(ValueError):
        media.create(tmp_path.resolve())
    args = media.devices(tmp_path)
    backends = [args[n + 1] for n, word in enumerate(args) if word == "-drive"]
    assert len(backends) == len(media.SIZES) == 3
    assert all("readonly=on" in backend and "format=raw" in backend for backend in backends)
    assert all(any(name + ".raw" in entry for entry in backends) for name in media.SIZES)


def test_whole_image_hash_detection(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    monkeypatch.setattr(media, "MIB", 256)
    for name, count in media.SIZES.items():
        media._new(root / (name + ".raw"), count*media.MIB)
    before = media.digests(root)
    with (root/"legacy.raw").open("r+b") as stream:
        stream.seek(777)
        stream.write(b"changed")
    after = media.digests(root)
    assert {k for k in before if before[k] != after[k]} == {"legacy"}


def test_only_exact_integration_01_image_can_skip_new_acceptance():
    assert not media.features(media.INTEGRATION_01, False)
    assert media.features("f"*40, True)
    with pytest.raises(ValueError):
        media.features("f"*40, False)
    with pytest.raises(ValueError):
        media.features(media.INTEGRATION_01, True)
    with pytest.raises(ValueError):
        media.features("wrong", True)


def test_windows_variants_only_for_new_release():
    base = dict(profile="release-candidate", version="27.0.0", source_commit="f" * 40)
    assert media.extended_diagnostics(base)
    assert not media.extended_diagnostics(dict(base, source_commit=media.INTEGRATION_01))
    assert not media.extended_diagnostics(dict(base, profile="beta-candidate", version="27.0.0-rc.3"))
    assert media.SIZES == {"windows": 128, "legacy": 80, "blank": 48}
    assert media.EXTENDED_MIB == 216 and len(media.LOCKED_SIGNATURE) == 11


def test_synthetic_ntfs_fields_only_accept_expected_test_layout():
    import io
    data = bytearray(16384)
    data[3:11] = b"NTFS    "
    data[11:14] = b"\x00\x02\x08"
    data[64] = 246
    for index in range(2):
        cluster = index + 1
        slot = 48 + index*8
        data[slot:slot + 8] = cluster.to_bytes(8, "little")
        record = cluster*4096 + 3*1024
        data[record:record+4] = b"FILE"
        data[record+20] = 56
        attr = record + 56
        data[attr] = 0x70
        data[attr+4] = 40
        data[attr+20] = 24
        data[attr+32:attr+34] = b"\x03\x01"
        data[attr+34] = index
    assert media._flag_values(io.BytesIO(data), 64*media.MIB) == [0, 1]
    for changed in (3, 13, 64, attr, attr+4, attr+20, attr+33):
        modified = bytearray(data)
        modified[changed] = 0
        with pytest.raises(ValueError):
            media._flag_values(io.BytesIO(modified), 64*media.MIB)


def test_new_parts_cannot_be_assembled_outside_ci(tmp_path, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(media, "_run", lambda *_: pytest.fail("formatter must not be reached"))
    with pytest.raises(ValueError):
        media._extra_parts(tmp_path.resolve())
    assert not list(tmp_path.iterdir())
