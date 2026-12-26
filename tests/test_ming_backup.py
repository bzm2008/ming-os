"""Synthetic files only. No real home, mounts, browser state or executable programs."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1] / "apps/ming-backup"
sys.path.insert(0, str(ROOT))
try:
    import backup_engine as backup
    import windows_import as windows
finally:
    sys.path.pop(0)


@pytest.fixture
def places(tmp_path):
    src, dst = tmp_path / "文 档", tmp_path / "移动硬盘"
    src.mkdir()
    dst.mkdir()
    return src, dst


def put(base, name, content=b"example"):
    file = base / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content if isinstance(content, bytes) else content.encode())
    return file


def snapshot(folder):
    return {str(f.relative_to(folder)): (f.stat().st_mtime_ns, f.read_bytes())
            for f in folder.rglob("*") if f.is_file() and not f.is_symlink()}


def test_roundtrip_only_after_confirmation_no_overwrite(places):
    src, dst = places
    files = {"空白.txt": b"", "旅行/计划 1.txt": "出发".encode(), ".草稿": os.urandom(backup.BLOCK + 31)}
    for name, content in files.items():
        put(src, name, content).chmod(0o755)
    (src / "别名").symlink_to(src / "旅行")
    os.mkfifo(src / "管道")
    plan = backup.preview("backup", src, dst)
    assert plan.skipped == 2 and plan.total == sum(map(len, files.values()))
    assert not list(dst.iterdir())
    archive = backup.execute(plan)
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    with zipfile.ZipFile(archive) as reader:
        manifest = json.loads(reader.read("manifest.json"))
        assert manifest["format"] == backup.VERSION
        for row in manifest["files"]:
            data = files[row["path"]]
            assert reader.read("files/" + row["path"]) == data
            assert row["size"] == len(data) and row["sha256"] == hashlib.sha256(data).hexdigest()
    prior = put(dst, "恢复的文件/空白.txt", "保留")
    restore = backup.preview("restore", archive, dst)
    assert restore.collision and restore.name == "恢复的文件（2）"
    assert all(len(i.digest) == 64 for i in restore.entries)
    assert not restore.output.exists()
    output = backup.execute(restore)
    assert prior.read_text() == "保留"
    for name, content in files.items():
        assert (output / name).read_bytes() == (src / name).read_bytes() == content
        assert stat.S_IMODE((output / name).stat().st_mode) == 0o600
        assert (src / name).stat().st_mtime_ns == (output / name).stat().st_mtime_ns
    assert not (output / "别名").exists()


def test_no_publication_when_source_mutates_or_swaps(places):
    src, dst = places
    item = put(src, "folder/readme.txt")
    plan = backup.preview("backup", src, dst)
    item.write_bytes(b"changed")
    with pytest.raises(backup.BackupError, match="变化"):
        backup.execute(plan)
    plan = backup.preview("backup", src, dst)
    item.parent.rename(src / "original")
    item.parent.symlink_to(src / "original")
    with pytest.raises(OSError):
        backup.execute(plan)
    assert not list(dst.iterdir())


def test_preflight_space_and_destination_change(places, monkeypatch):
    src, dst = places
    put(src, "readme")
    plan = backup.preview("backup", src, dst)
    monkeypatch.setattr(backup, "free_bytes", lambda _: 0)
    with pytest.raises(backup.BackupError, match="空间"):
        backup.execute(plan)
    dst.rename(dst.parent / "old")
    dst.mkdir()
    with pytest.raises(backup.BackupError, match="变化"):
        backup.execute(plan)
    assert not list(dst.iterdir())


def test_new_name_race_cannot_replace_an_existing_file_or_empty_directory(places):
    src, dst = places
    put(src, "数据.txt")
    plan = backup.preview("backup", src, dst)
    plan.output.write_text("保留")
    with pytest.raises(backup.BackupError, match="同名"):
        backup.execute(plan)
    assert plan.output.read_text() == "保留"
    archive = backup.execute(backup.preview("backup", src, dst))
    restore = backup.preview("restore", archive, dst)
    restore.output.mkdir()
    with pytest.raises(backup.BackupError, match="同名"):
        backup.execute(restore)
    assert not list(restore.output.iterdir()) and not list(dst.glob("*.partial"))


@pytest.mark.parametrize("phase", ["正在备份", "正在逐个校验备份", "正在回读副本", "正在完成校验"])
def test_cancellation_cleans_own_staging(places, phase):
    src, dst = places
    item = put(src, "a", os.urandom(170000))
    plan = backup.preview("backup", src, dst)
    if phase == "正在回读副本":
        archive = backup.execute(plan)
        plan = backup.preview("restore", archive, dst)

    def cancel(status, *args):
        if status == phase:
            raise backup.BackupError("取消")

    with pytest.raises(backup.BackupError, match="取消"):
        backup.execute(plan, cancel)
    assert not list(dst.glob("*.partial")) and not plan.output.exists()
    assert item.stat().st_size == 170000


def test_invalid_source_or_nested_destination(places):
    src, dst = places
    nested = src / "目标"
    nested.mkdir()
    alias = dst / "alias"
    alias.symlink_to(src)
    with pytest.raises(backup.BackupError, match="符号链接"):
        backup.preview("backup", alias, dst)
    with pytest.raises(backup.BackupError, match="之外"):
        backup.preview("backup", src, nested)
    with pytest.raises(backup.BackupError, match="没有找到"):
        backup.preview("backup", src, dst)


@pytest.mark.parametrize("path", ["../outside", "/abs", "a/../../escape", "a//file", ".", "a\\b", "C:/data", "\x00", "a\nb"])
def test_untrusted_manifest_paths(places, path):
    src, dst = places
    package = src / "foreign.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("files/" + path, b"ok")
        archive.writestr("manifest.json", backup.manifest([backup.Entry(path, 2, hashlib.sha256(b"ok").hexdigest())]))
    with pytest.raises(backup.BackupError):
        backup.preview("restore", package, dst)
    assert not list(dst.iterdir())


@pytest.mark.parametrize("change", ["hash", "length", "link", "compressed", "extra", "truncated", "schema"])
def test_reject_invalid_archives_before_restoring(places, change):
    src, dst = places
    package = src / "bad.zip"
    payload = b"data"
    entry = backup.Entry("a", len(payload), hashlib.sha256(payload).hexdigest())
    member = zipfile.ZipInfo("files/a")
    if change == "link":
        member.external_attr = (stat.S_IFLNK | 0o777) << 16
    elif change == "compressed":
        member.compress_type = zipfile.ZIP_DEFLATED
    elif change == "hash":
        entry = replace(entry, digest="a" * 64)
    elif change == "length":
        entry = replace(entry, size=3)
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(member, payload)
        if change == "extra":
            archive.writestr("unlisted", b"extra")
        archive.writestr("manifest.json", b"[]" if change == "schema" else backup.manifest([entry]))
    if change == "truncated":
        package.write_bytes(package.read_bytes()[:-25])
    with pytest.raises(backup.BackupError):
        backup.preview("restore", package, dst)
    assert not list(dst.iterdir())


def test_backup_mutated_after_restore_preview(places):
    src, dst = places
    put(src, "a")
    package = backup.execute(backup.preview("backup", src, dst))
    plan = backup.preview("restore", package, dst)
    package.write_bytes(b"changed")
    with pytest.raises(backup.BackupError, match="变化"):
        backup.execute(plan)
    assert not plan.output.exists()


def test_windows_import_categories_read_only_and_inert(places):
    profile, dst = places
    put(profile, "Desktop/日程.txt")
    put(profile, "Documents/示例.docx")
    put(profile, "Pictures/合照.jpg")
    put(profile, "OneDrive/Documents/报告.pdf")
    put(profile, "Desktop/微信.lnk")
    put(profile, "Desktop/desktop.ini")
    put(profile, "Desktop/hidden.desktop")
    put(profile, "Desktop/恶意.cmd")
    put(profile, "Desktop/.hidden")
    put(profile, "Downloads/Photoshop-setup.ExE", b"not executable")
    put(profile, windows.INVENTORY[-1] + "/Game.msi")
    put(profile, "AppData/Local/Microsoft/Windows/Fonts/用户字体.ttf")
    put(profile, "Favorites/中文.url", "[InternetShortcut]\nURL=https://example.invalid/中文\n")
    put(profile, "Favorites/本地.url", "URL=file:///dev/null")
    put(profile, "AppData/Local/Google/Chrome/User Data/Default/Login Data", "DO NOT COPY")
    put(profile, "AppData/Local/Google/Chrome/User Data/Default/Bookmarks", json.dumps({
        "roots": {"a": {"children": [
            {"type": "url", "name": "<script>title</script>", "url": "https://example.invalid/?a=1&b=2"},
            {"type": "url", "name": "blocked", "url": "javascript:alert(1)"},
            {"type": "url", "name": "blocked", "url": "https://me:private@example.invalid/"},
        ]}}}))
    put(profile, "AppData/Local/Microsoft/Edge/User Data/Profile 2/Bookmarks", json.dumps({
        "roots": {"b": {"type": "url", "name": "Edge", "url": "https://edge.invalid"}}}))
    (profile / "Documents/alias").symlink_to(profile / "Downloads")
    before = snapshot(profile)
    plan = backup.preview("migrate", profile, dst, windows.GROUPS)
    assert plan.skipped >= 4 and not list(dst.iterdir())
    output = backup.execute(plan)
    assert snapshot(profile) == before
    assert {str(f.relative_to(output)) for f in output.rglob("*") if f.is_file()} == {
        "Desktop/日程.txt", "Documents/示例.docx", "Pictures/合照.jpg", "OneDrive/Documents/报告.pdf",
        "网页书签.html", "软件建议.txt", "字体/用户字体.ttf"}
    html = (output / "网页书签.html").read_text()
    assert "https://edge.invalid" in html and "https://example.invalid/中文" in html
    assert "&lt;script&gt;" in html and "&amp;" in html
    assert not any(s in html for s in ("<script>", "javascript:", "file:", "private"))
    suggestions = (output / "软件建议.txt").read_text()
    assert "微信 Linux 版" in suggestions and "GIMP" in suggestions
    assert "Wine" in suggestions and "不保证" in suggestions


def test_windows_read_only_selected_profile_categories(places):
    profile, dst = places
    put(profile, "Documents/单独的文件")
    put(profile, "Desktop/忽略")
    put(profile, windows.FONTS + "/忽略.otf")
    (profile / "Favorites").symlink_to(dst)
    with pytest.raises(backup.BackupError, match="勾选"):
        backup.preview("migrate", profile, dst, [])
    plan = backup.preview("migrate", profile, dst, ["Documents"])
    assert [i.path for i in plan.entries] == ["Documents/单独的文件"]
    assert not plan.notes and not plan.skipped


def test_entry_points_and_smoke_scripts():
    subprocess.run(["bash", "-n", str(ROOT / "smoke.sh")], check=True)
    result = subprocess.run([sys.executable, "-B", "-I", str(ROOT / "main.py"), "--help"],
                            check=True, text=True, capture_output=True)
    assert "--migrate" in result.stdout and "--restore" in result.stdout
    for name in ("ming-backup", "ming-migrate"):
        assert (ROOT / (name + ".svg")).is_file()
        desktop = (ROOT / (name + ".desktop")).read_text()
        assert "Exec=/usr/local/bin/ming-backup" in desktop and "Terminal=false" in desktop


def test_disconnect_during_write_does_not_publish_into_replacement(places):
    src, dst = places
    put(src, "example")
    plan = backup.preview("backup", src, dst)
    old = dst.with_name("original volume")

    def disconnect(phase, *args):
        if phase == "正在完成校验":
            dst.rename(old)
            dst.mkdir()
            put(dst, plan.name, "保留新磁盘的文件")

    with pytest.raises(backup.BackupError, match="变化"):
        backup.execute(plan, disconnect)
    assert plan.output.read_text() == "保留新磁盘的文件"
    assert not list(old.iterdir())


def test_interrupted_cleanup_keeps_a_replacement(places):
    src, dst = places
    put(src, "example")
    plan = backup.preview("backup", src, dst)

    def replace_partial(phase, *args):
        if phase == "正在完成校验":
            partial, = dst.glob("*.partial")
            partial.rename(dst / "saved")
            partial.write_text("other writer")

    with pytest.raises(backup.BackupError, match="变化"):
        backup.execute(plan, replace_partial)
    assert not plan.output.exists()
    assert next(dst.glob("*.partial")).read_text() == "other writer"


def test_zip_metadata_memory_limit_and_scope(places, monkeypatch):
    src, dst = places
    put(src, "file", "12345")
    monkeypatch.setattr(backup, "MAX_MANIFEST", 100)
    with pytest.raises(backup.BackupError, match="过大"):
        backup.preview("backup", src, dst)
    with (src / "file").open("rb") as f:
        with pytest.raises(backup.BackupError, match="损坏"):
            backup.BoundedReader(f).read(1 << 31)
    assert not list(dst.iterdir())


def test_missing_and_excluded_windows_profile_items(places):
    src, dst = places
    put(src, "Documents/available")
    put(src, "Favorites/unsafe.url", "URL=javascript:bad")
    put(src, windows.BROWSERS[0] + "/Default/Bookmarks", "{")
    (src / "Desktop").symlink_to(dst)
    notes = backup.preview("migrate", src, dst, windows.GROUPS)
    assert notes.skipped >= 2
    assert [i.path for i in notes.entries] == ["Documents/available"]
    assert any("未找到" in note for note in notes.notes)


def test_software_inventory_only_uses_names(places, monkeypatch):
    src, dst = places
    put(src, "Downloads/Office.msi")
    put(src, "Downloads/Chrome.exe")
    put(src, "Desktop/不运行.lnk")

    def reject_read(*args, **kwargs):
        pytest.fail("Inventory must only read names, not file content.")

    monkeypatch.setattr(backup, "read_file", reject_read)
    monkeypatch.setattr(windows, "read_file", reject_read)
    plan = backup.preview("migrate", src, dst, ["software"])
    output = backup.execute(plan)
    data = (output / "软件建议.txt").read_text()
    assert "LibreOffice" in data and "Firefox" in data
    assert len(list(output.rglob("*"))) == 1


def test_large_batch_stops_before_any_write(places, monkeypatch):
    src, dst = places
    for idx in range(4):
        put(src, f"{idx}.txt")
    monkeypatch.setattr(backup, "MAX_FILES", 3)
    with pytest.raises(backup.BackupError, match="分批"):
        backup.preview("backup", src, dst)
    assert not list(dst.iterdir())
