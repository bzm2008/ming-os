"""Personal membership using only disposable folders; never touch user disks."""
from dataclasses import replace
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest

spec = importlib.util.spec_from_file_location('ming_personal', Path(__file__).resolve().parents[1]/'assets/ming-storage27.py')
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
ID = 'e0b48873-605a-46ce-9218-839c4ed330b4'


def test_private_folder_membership_roundtrip(tmp_path):
    home, folder = tmp_path.resolve()/'home', tmp_path.resolve()/'mount'/'资料'
    home.mkdir()
    folder.mkdir(mode=0o700, parents=True)
    sample = folder/'原稿'
    sample.write_text('保留')
    real = s.inspect_root
    def inspect(path, point, table, uuid=None):
        root = real(path,point,{})
        return replace(root,device=7 if uuid else 8,eligible=True,fast=not uuid)
    with patch.object(s, 'inspect_root', inspect), patch.object(s, 'mounts',return_value={}), \
            patch.object(s, '_mounted_data',return_value={ID:folder.parent}) as mapping:
        s.join_folder(home,folder)
        assert s.personal_roots(home) == ((ID,'资料'),)
        assert s._preferences(home).stat().st_mode & 0o077 == 0
        assert len(s.discover(home).eligible)==2
        with pytest.raises(ValueError):
            s.join_folder(home,folder)
        mapping.return_value={}
        assert s.discover(home).offline==1
        with pytest.raises(ValueError):
            s.leave_folder(home,ID,'其他')
        s.leave_folder(home,ID,'资料')
        assert s.discover(home).offline==0
        assert sample.read_text()=='保留'


def test_no_auto_join_and_no_shared_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "mounts", lambda: {})
    base=tmp_path.resolve()
    with patch.object(s, '_mounted_data',return_value={}):
        with pytest.raises(ValueError):
            s.join_folder(base,base)
    with patch.object(s, '_mounted_data',return_value={ID:base.parent}), \
            patch.object(s,'inspect_root',return_value=None):
        base.chmod(0o755)
        with pytest.raises(ValueError,match='仅自己'):
            s.join_folder(base,base)
    assert not s._preferences(base).exists()
    with pytest.raises(ValueError):
        s.join_folder(base,Path('../disk'))


def test_external_or_ambiguous_origin_never_joins(tmp_path):
    point = Path('/mnt/portable')
    with patch.object(s,'fixed_disk',return_value=None):
        assert s._mounted_data({point:('8:1','/','ext4',['rw'])}) == {}
    for value in ('..','../other','/tmp','a/b','.private'):
        s._write_preferences(tmp_path,{ID:value})
        with pytest.raises(ValueError):
            s.personal_roots(tmp_path)


class Token:
    cancelled = False

    def raise_if_cancelled(self):
        if self.cancelled:
            raise InterruptedError("cancelled")


@pytest.fixture
def copies(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    first, second, source = base / "工作", base / "资料", base / "原稿.txt"
    first.mkdir()
    second.mkdir()
    source.write_text("只复制，不移动。")

    def root(path, fast):
        info = path.stat()
        return s.Root(path, info.st_dev, info.st_ino, 4096 * s.MIB, 2048 * s.MIB, fast, True)

    inventory = s.Inventory((root(first, True), root(second, False)), frozenset())
    monkeypatch.setattr(s, "discover", lambda _: inventory)
    return source, first, second, base / "data"


def test_preview_keeps_both_and_undo_only_trashes_verified_copy(copies):
    source, first, second, data = copies
    original = source.read_bytes()
    collision = second / source.name
    collision.write_text("同名原件")
    link = first / "原稿 (副本).txt"
    link.symlink_to(first / "不存在")
    plan = s.preview_copy(source.as_uri())
    assert plan.target == first / "原稿 (副本 2).txt"
    assert not plan.target.exists() and not data.exists()
    record = s.commit_copy(plan, data, Token())
    assert record == s.read_copy_record(data) and not record.pending
    assert record.target.read_bytes() == original
    assert (data / "ming-os/storage-copy.json").stat().st_mode & 0o077 == 0
    assert record.target.stat().st_mode & 0o077 == 0
    assert s.check_copy_location(record) == first

    def trash(uri, token):
        assert uri == record.target.as_uri()
        token.raise_if_cancelled()
        record.target.rename(data / "模拟回收站")

    s.undo_copy(record, data, Token(), trash)
    assert s.read_copy_record(data) is None
    assert (data / "模拟回收站").read_bytes() == original and not record.target.exists()
    assert source.read_bytes() == original and collision.read_text() == "同名原件"
    assert link.is_symlink()
    with pytest.raises(ValueError, match="可撤销"):
        s.undo_copy(record, data, Token(), trash)


@pytest.mark.parametrize("when", ["before", "during"])
def test_detect_same_size_same_mtime_source_replacement(copies, when):
    source, first, _, data = copies
    plan = s.preview_copy(source.as_uri())
    initial = source.stat()
    other = source.with_name("同样大小")
    other.write_bytes(b"x" * initial.st_size)
    os.utime(other, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    if when == "before":
        other.replace(source)
    with pytest.raises(ValueError, match="替换"):
        s.commit_copy(plan, data, Token(), lambda *_: other.replace(source))
    assert source.read_bytes() == b"x" * initial.st_size and not list(first.iterdir())
    assert s.read_copy_record(data) is None


@pytest.mark.parametrize("change", ["offline", "capacity", "replaced", "collision"])
def test_copy_never_changes_the_previewed_destination(copies, change):
    source, first, second, data = copies
    plan = s.preview_copy(source.as_uri())
    inventory = s.discover(None)

    def disrupt(*_):
        if change == "offline":
            inventory_mock.return_value = replace(inventory, offline=1)
        elif change == "replaced":
            first.rename(first.with_name("原空间"))
            first.mkdir()
        elif change == "collision":
            (second / plan.name).write_text("稍后创建")
    with patch.object(s, "discover", return_value=inventory) as inventory_mock:
        if change == "capacity":
            low = replace(inventory.eligible[0], available=1)
            inventory_mock.return_value = replace(inventory, roots=(low, inventory.eligible[1]))
        with pytest.raises(FileExistsError if change == "collision" else ValueError):
            s.commit_copy(plan, data, Token(), disrupt)
    assert not list(first.iterdir()) and source.exists()
    if change == "collision":
        assert (second / plan.name).read_text() == "稍后创建"
    else:
        assert not list(second.iterdir())
    assert not list(first.parent.rglob(".ming-copy-*"))
    if change == "offline":
        interrupted = s.read_copy_record(data)
        assert interrupted.pending
        resumed = s.commit_copy(s.preview_copy(source.as_uri()), data, Token(), recover=interrupted)
        assert resumed.target.read_text() == source.read_text() and not resumed.pending


@pytest.mark.parametrize("change", ["edited", "replaced", "linked", "source-gone", "offline", "trash-failed"])
def test_refuse_unsafe_undo_and_retain_record(copies, change):
    source, first, second, data = copies
    record = s.commit_copy(s.preview_copy(source.as_uri()), data, Token())
    target = record.target
    inventory = s.discover(None)
    if change == "edited":
        target.write_text("副本有了新内容")
    elif change == "replaced":
        replacement = second / "替换"
        replacement.write_bytes(target.read_bytes())
        replacement.replace(target)
    elif change == "linked":
        target.rename(first / "原副本")
        target.symlink_to(source)
    elif change == "source-gone":
        source.rename(second / "已移走")
    elif change == "offline":
        inventory = replace(inventory, roots=(), offline=1)
    before = target.read_bytes()
    trash = Mock(side_effect=PermissionError)
    with patch.object(s, "discover", return_value=inventory):
        with pytest.raises((ValueError, OSError)):
            s.undo_copy(record, data, Token(), trash)
        assert trash.call_count == int(change == "trash-failed")
    assert target.read_bytes() == before
    assert s.read_copy_record(data) == record
    s.clear_copy_record(record, data)
    assert target.read_bytes() == before and s.read_copy_record(data) is None


def test_failed_or_cancelled_copy_does_not_discard_last_undo(copies):
    source, _, _, data = copies
    previous = s.commit_copy(s.preview_copy(source.as_uri()), data, Token())
    plan = s.preview_copy(source.as_uri())
    token = Token()

    def cancel(*_):
        with pytest.raises(ValueError, match="其他窗口"):
            s.clear_copy_record(previous, data)
        token.cancelled = True
    with pytest.raises(InterruptedError):
        s.commit_copy(plan, data, token, cancel)
    with patch.object(s, "_digest", return_value="0" * 64), pytest.raises(ValueError, match="校验"):
        s.commit_copy(plan, data, Token())
    assert s.read_copy_record(data) == previous and not plan.target.exists()
    current = s.commit_copy(plan, data, Token())
    with pytest.raises(ValueError, match="可撤销"):
        s.undo_copy(previous, data, Token(), lambda *_: pytest.fail("stale undo"))
    assert previous.target.exists() and current.target.exists()


@pytest.mark.parametrize("after_link", [False, True])
def test_restart_prompt_requires_explicit_review_and_fresh_preview(copies, after_link):
    source, first, _, data = copies
    plan = s.preview_copy(source.as_uri())

    class SimulatedShutdown(BaseException):
        pass

    def crash(*_):
        raise SimulatedShutdown()

    real_sync = os.fsync

    def sync(fd):
        if os.path.samestat(first.stat(), os.fstat(fd)):
            raise OSError("disk detached")
        real_sync(fd)

    if after_link:
        with patch.object(s.os, "fsync", sync), pytest.raises(s.CopyUncertain):
            s.commit_copy(plan, data, Token())
        assert plan.target.read_text() == source.read_text()
    else:
        with pytest.raises(SimulatedShutdown):
            s.commit_copy(plan, data, Token(), crash)
        assert not list(first.iterdir())
    interrupted = s.read_copy_record(data)
    assert interrupted.pending
    request = SimpleNamespace(uri=s.HOME, search_text="", show_hidden=False)
    _, snapshot = s.query(request, Token(), lambda *args: args, first, data)
    assert snapshot.interrupted
    with pytest.raises(ValueError, match="可撤销"):
        s.undo_copy(interrupted, data, Token(), lambda *_: pytest.fail("uncertain undo"))
    with pytest.raises(s.CopyUncertain):
        s.commit_copy(plan, data, Token())
    new_plan = s.preview_copy(source.as_uri())
    assert (new_plan.target != plan.target) == after_link
    recovered = s.commit_copy(new_plan, data, Token(), recover=interrupted)
    assert recovered.target.read_text() == source.read_text()
    assert s.read_copy_record(data) == recovered and not recovered.pending
    _, snapshot = s.query(request, Token(), lambda *args: args, first, data)
    assert not snapshot.interrupted
    if after_link:
        assert plan.target.read_text() == source.read_text()


def test_original_and_copy_rechecked_after_undo_hashing(copies, monkeypatch):
    source, _, _, data = copies
    record = s.commit_copy(s.preview_copy(source.as_uri()), data, Token())
    digest = s._digest

    def modify(reader, token):
        value = digest(reader, token)
        if os.fstat(reader.fileno()).st_ino == record.copied[1]:
            source.write_text("来自编辑器的新内容")
        return value

    monkeypatch.setattr(s, "_digest", modify)
    with pytest.raises(ValueError, match="修改"):
        s.undo_copy(record, data, Token(), lambda *_: pytest.fail("source changed during undo"))
    assert source.read_text() == "来自编辑器的新内容" and record.target.exists()


def test_damaged_or_redirected_record_never_authorizes_undo(copies):
    source, _, _, data = copies
    previous = s.commit_copy(s.preview_copy(source.as_uri()), data, Token())
    path = data / "ming-os/storage-copy.json"
    intact = path.read_bytes()
    path.write_text('{"target": "../')
    with pytest.raises(s.InvalidCopyRecord) as invalid:
        s.read_copy_record(data)
    with pytest.raises(s.InvalidCopyRecord):
        s.undo_copy(previous, data, Token(), lambda *_: pytest.fail("corrupt record"))
    path.write_bytes(intact)
    with pytest.raises(ValueError, match="已更新"):
        s.clear_copy_record(invalid.value, data)
    path.write_text("broken")
    with pytest.raises(s.InvalidCopyRecord) as fresh:
        s.read_copy_record(data)
    s.clear_copy_record(fresh.value, data)
    assert s.read_copy_record(data) is None
    path.rename(path.with_name("old"))
    path.symlink_to(source)
    with pytest.raises(OSError):
        s.commit_copy(s.preview_copy(source.as_uri()), data, Token())
    assert source.read_text() == previous.target.read_text() and path.is_symlink()


def test_reject_source_link_or_invalid_encoding_and_copy_zero_bytes(copies):
    source, first, _, data = copies
    link = source.with_name("链接")
    link.symlink_to(source)
    for uri in (link.as_uri(), first.as_uri(), "file://remote/test", source.parent.as_uri() + "/%ff"):
        with pytest.raises(ValueError):
            s.preview_copy(uri)
    empty = source.with_name("空白")
    empty.touch()
    record = s.commit_copy(s.preview_copy(empty.as_uri()), data, Token())
    assert record.target.read_bytes() == b"" and not record.pending
