"""Personal membership using only disposable folders; never touch user disks."""
from dataclasses import replace
import importlib.util
from pathlib import Path
from unittest.mock import patch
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
