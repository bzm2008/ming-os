"""Offline tests for the Ming Tools notebook, media files, launchers and account flow."""
from datetime import date
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from xml.etree import ElementTree

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "apps/ming-tools"


def module(name):
    spec = importlib.util.spec_from_file_location("ming_tools_" + name, SOURCE / (name + ".py"))
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


journal, assistant, media = map(module, ("journal", "assistant", "media"))


@pytest.fixture
def book(tmp_path):
    notebook = journal.Journal(tmp_path / "本机 数据" / "journal.sqlite3")
    yield notebook
    notebook.db.close()


def test_storage_and_restore_on_reopen(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    path = journal.data_path()
    first = journal.Journal(path)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    note = first.create("清晨看日出\n准备 Camera %_")
    item = first.create("爬山", task=True)
    item = first.change(item, done=True)
    assert first.search(group="tasks")[0]["done"]
    assert len(first.search(term="camera %_")) == 1
    assert len(first.search(term="%")) == 1
    assert not first.search(term="' OR 1=1 --")
    removed = first.change(note, archived=True)
    assert len(first.search()) == 1
    first.db.close()
    other = journal.Journal(path)
    assert other.fetch(item["id"])["done"]
    assert other.search("trash")[0]["id"] == removed["id"]
    other.change(removed, archived=False)
    assert other.fetch(note["id"])["body"] == note["body"]
    other.db.close()


def test_private_data_rejects_aliases_and_open_permissions(tmp_path):
    directory = tmp_path / "private"
    directory.mkdir(mode=0o700)
    other = tmp_path / "other"
    other.write_text("不要覆盖")
    (directory / "file").symlink_to(other)
    with pytest.raises(PermissionError):
        journal.Journal(directory / "file")
    assert other.read_text() == "不要覆盖"
    directory.chmod(0o755)
    with pytest.raises(PermissionError):
        journal.Journal(directory / "new")
    assert not (directory / "new").exists()


def test_conflict_and_failed_write_leave_previous_content(book):
    old = book.create("旧版")
    row = book.change(old, body="保留这个版本")
    with pytest.raises(journal.Conflict):
        book.change(old, archived=True)
    book.db.execute("PRAGMA query_only=ON")
    with pytest.raises(sqlite3.OperationalError):
        book.change(row, body="保存失败")
    assert book.fetch(old["id"])["body"] == "保留这个版本"
    with pytest.raises(ValueError):
        book.create("  ")
    with pytest.raises(ValueError):
        book.change(row, revision=0)


def test_calendar_year_boundary_task_reminders_and_no_repeated_delivery(book):
    last = date(2027, 12, 31)
    new = date(2028, 1, 1)
    now = journal.local_time(last, 23, 59)
    next_month = journal.local_time(new, 0, 1)
    event = book.create("日历待办", due=now)
    later = book.create("元旦", due=next_month)
    book.change(book.create("已完成", due=now), done=True)
    trash = book.change(book.create("回收站", due=now), archived=True)
    assert event["task"] and not event["done"]
    assert len(book.month(last)) == 2 and book.month(new) == [later]
    assert not book.collect_due(now - 1)
    assert dict(book.overdue(now)) == {"total": 1, "first_due": now}
    assert book.collect_due(now) == [event["id"]]
    assert not book.collect_due(now + 1)
    book.change(trash, archived=False)
    assert book.collect_due(now + 1) == [trash["id"]]
    assert book.collect_due(next_month) == [later["id"]]
    assert not book.collect_due(next_month)
    reduced = book.change(event, task=False)
    assert not reduced["task"] and reduced["due"] is None


def test_reschedule_rearms_and_clear_keeps_text(book):
    event = book.create("保留文字", due=100)
    assert book.collect_due(100) == [event["id"]]
    changed = book.change(event, due=200)
    assert not book.collect_due(199)
    assert book.collect_due(200) == [event["id"]]
    cleared = book.change(changed, due=None)
    assert cleared["task"] and cleared["body"] == "保留文字"
    assert not book.overdue(200)["total"]
    assert not book.collect_due(400)


class Broker:
    class AccountError(Exception):
        pass

    def __init__(self):
        self.sent = []
        self.revision = "a" * 64
        self.change_during_request = False
        self.answer = "整理后的样例"

    def session(self):
        return {"loggedIn": True, "username": "测试", "revision": self.revision}

    def _request(self, *args, **kwargs):
        self.sent.append((args, kwargs))
        if self.change_during_request:
            self.revision = "c" * 64
        return {"choices": [{"message": {"content": self.answer}}]}


def test_ai_only_sends_confirmed_selection_with_bound_account():
    broker = Broker()
    account = assistant.account(broker)
    selected = "取相机\n拍照\u202e"
    confirmation = assistant.preview(selected)
    assert not broker.sent and "\u202e" not in confirmation
    assert assistant.request(confirmation, account["revision"], broker) == "整理后的样例"
    (method, route, payload), meta = broker.sent[0]
    assert (method, route) == ("POST", "/v1/chat/completions")
    assert payload == json.loads(confirmation)
    assert payload["messages"][-1] == {"role": "user", "content": selected}
    assert meta["app"] == "ming-tools" and meta["revision"] == account["revision"]


def test_changed_or_stale_ai_confirmation_is_rejected():
    broker = Broker()
    value = assistant.preview("出发")
    for confirmed, revision in [(value + " ", broker.revision), (value, "b" * 64)]:
        with pytest.raises(Broker.AccountError):
            assistant.request(confirmed, revision, broker)
    assert not broker.sent
    broker.change_during_request = True
    with pytest.raises(Broker.AccountError):
        assistant.request(value, broker.revision, broker)
    broker.revision = None
    with pytest.raises(Broker.AccountError):
        assistant.account(broker)


@pytest.mark.parametrize("selection", [" ", "", "x" * 6001, "a\0b", None])
def test_invalid_ai_selection_rejected(selection):
    with pytest.raises(ValueError):
        assistant.preview(selection)


def test_gallery_preview_crop_rotation_and_exclusive_save(tmp_path):
    image = pytest.importorskip("PIL.Image")
    item = tmp_path / "清晨 风景.PNG"
    sample = image.new("RGBA", (8, 4), "red")
    sample.putpixel((0, 0), (1, 2, 3, 4))
    sample.save(item)
    original = item.read_bytes()
    (tmp_path / "unrelated.txt").touch()
    (tmp_path / ".hidden.png").touch()
    (tmp_path / "alias.png").symlink_to(item)
    assert media.gallery([tmp_path, item]) == [item]
    rotated = media.render(item, media.Edit(1))
    assert rotated.size == (4, 8) and rotated.getpixel((3, 0)) == (1, 2, 3, 4)
    assert media.Edit(1, "正方形").box(4, 8) == (0, 2, 4, 6)
    edit = media.Edit(1, "正方形")
    assert media.preview(item, edit)[0] == (4, 4)
    result = media.export(item, edit, tmp_path / "另存")
    assert result.name == "另存.png"
    assert stat.S_IMODE(result.stat().st_mode) == 0o600
    with image.open(result) as content:
        assert content.size == (4, 4)
    for target in (item, result, tmp_path / "alias.png"):
        with pytest.raises(FileExistsError):
            media.export(item, edit, target)
    assert item.read_bytes() == original


def test_bad_image_and_failed_export_leave_no_partial_file(tmp_path, monkeypatch):
    image = pytest.importorskip("PIL.Image")
    source = tmp_path / "input.jpg"
    target = tmp_path / "output.png"
    source.write_bytes(b"not an image")
    with pytest.raises(OSError):
        media.export(source, media.Edit(), target)
    image.new("RGB", (30, 20)).save(source)

    def full(*_args, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr(media.os, "fsync", full)
    with pytest.raises(OSError):
        media.export(source, media.Edit(), target)
    assert source.is_file() and not target.exists()


def test_animation_preview_preserves_original(tmp_path):
    image = pytest.importorskip("PIL.Image")
    source = tmp_path / "活动.gif"
    image.new("RGB", (12, 9), "red").save(source, save_all=True,
                                         append_images=[image.new("RGB", (12, 9), "blue")])
    assert media.preview(source, media.Edit())[0] == (12, 9)
    with pytest.raises(ValueError):
        media.export(source, media.Edit(), tmp_path / "new.png")
    assert not (tmp_path / "new.png").exists()


def test_media_commands_are_local_and_unambiguous(tmp_path):
    video = tmp_path / "- 电影 $(demo).Mp4"
    subtitles = tmp_path / "字幕 与空格.srt"
    video.touch()
    subtitles.touch()
    play = media.play(video, subtitles)
    assert play[0] == "/usr/bin/mpv" and play[-2:] == ["--", str(video)]
    assert "--sub-file=" + str(subtitles) in play
    assert "--ytdl=no" in play and "--access-references=no" in play
    assert media.assist(video) == ["/usr/local/bin/ming-media-assist", str(video)]
    assert media.archive([video, subtitles], True) == ["/usr/bin/file-roller", "--add", str(video), str(subtitles)]
    assert media.archive([tmp_path], True)[-1] == str(tmp_path)
    with pytest.raises(ValueError):
        media.play("https://example.invalid/test.mp4")
    with pytest.raises(ValueError):
        media.play(video, video)
    with pytest.raises(ValueError):
        media.archive([], True)


def test_desktop_entries_are_executable_and_icons_parse(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    main = module("main")
    monkeypatch.setitem(sys.modules, "media", media)
    image = tmp_path / "example picture.png"
    assert main.parse([str(image)]) == ("photos", [image])
    assert main.parse(["movie.mp4"])[0] == "video"
    assert main.parse([]) == ("notes", [])
    assert os.access(SOURCE / "main.py", os.X_OK) and os.access(SOURCE / "smoke.sh", os.X_OK)
    for page in ("notes", "calendar", "photos", "video", "archive", "print"):
        assert main.parse(["--page", page, "--"])[0] == page
        text = (SOURCE / f"ming-{page}.desktop").read_text()
        assert f"Exec=/usr/local/bin/ming-tools --page {page}" in text
        icon = "ming-photos" if page == "photos" else f"/usr/local/lib/ming-os/ming-tools/ming-{page}.svg"
        assert f"Icon={icon}" in text.splitlines()
        ElementTree.parse(SOURCE / f"ming-{page}.svg")
    ElementTree.parse(SOURCE / "landscape.svg")


def test_photo_changed_after_preview_must_be_reviewed_again(tmp_path):
    image = pytest.importorskip("PIL.Image")
    source = tmp_path / "选取.png"
    target = tmp_path / "结果.png"
    image.new("RGB", (8, 12), "red").save(source)
    snap = media.preview(source, media.Edit())[2]
    image.new("RGB", (32, 16), "blue").save(source)
    with pytest.raises(ValueError, match="原图已更改"):
        media.export(source, media.Edit(), target, snap)
    assert not target.exists()
