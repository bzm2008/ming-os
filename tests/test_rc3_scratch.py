"""Interruption controls for the fixed, root-private beta copy. All inputs are synthetic."""
import os
import inspect
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys

import pytest


TREE=Path(__file__).resolve().parents[1]
BROKER=TREE/'system/ming-ai'
CONFIG=TREE/'tools/iso27/ming-beta-scratch.conf'
RELATIVE=Path('var/lib/ming-update/ab-staging')
NAME='ming-beta-transfer-v1.inflight.iso'


@pytest.fixture
def scratch(tmp_path,monkeypatch):
    monkeypatch.setattr(sys,'path',[str(BROKER)]+sys.path)
    ctx=runpy.run_path(str(BROKER/'ming-beta-stage'))
    assert ctx['INFLIGHT']==NAME and ctx['ROOT']==Path('/')/RELATIVE
    function=ctx['staging_image']
    folder=tmp_path/RELATIVE
    folder.mkdir(mode=0o700,parents=True)
    module = inspect.unwrap(function).__globals__
    monkeypatch.setitem(module,'ROOT',folder)
    def open_fixture(path,*args,**kwargs):
        assert Path(path)==folder/NAME and Path(path).parent.resolve()==folder.resolve()
        return open(path,*args,**kwargs)
    monkeypatch.setitem(module,'open',open_fixture)
    assert module['ROOT']==folder
    return function,folder


def test_exclusive_and_normal_failure_cleanup(scratch):
    stage,root=scratch
    neighbor=root/'public.iso'
    neighbor.write_bytes(b'not a beta scratch copy')
    with pytest.raises(ValueError):
        with stage() as stream:
            assert Path(stream.name)==root/NAME
            assert stat.S_IMODE(os.fstat(stream.fileno()).st_mode)==0o600
            stream.write(b'temporary')
            with pytest.raises(FileExistsError):
                with stage():
                    pytest.fail('second writer started')
            raise ValueError('synthetic failure')
    assert not (root/NAME).exists() and neighbor.read_bytes()==b'not a beta scratch copy'


def test_replacement_cannot_be_unlinked_by_context(scratch):
    stage,root=scratch
    with stage() as stream:
        original=Path(stream.name)
        original.rename(root/'moved')
        original.write_bytes(b'replaced')
    assert original.read_bytes()==b'replaced' and (root/'moved').is_file()


def test_links_and_preexisting_copies_not_overwritten(scratch):
    stage,root=scratch
    other=root/'source.iso'
    other.write_bytes(b'unchanged')
    (root/NAME).symlink_to(other)
    with pytest.raises(FileExistsError):
        with stage():
            pytest.fail('link accepted')
    assert other.read_bytes()==b'unchanged' and (root/NAME).is_symlink()


def test_cleanup_rule_is_one_literal_boot_only_name():
    lines=[r.split() for r in CONFIG.read_text().splitlines() if r and not r.startswith('#')]
    assert lines==[['r!',str(Path('/')/RELATIVE/NAME),'-','-','-','-','-']]
    assert 'ming-beta-scratch.conf' in (TREE/'tools/iso27/configure').read_text()


@pytest.mark.skipif(not sys.platform.startswith('linux') or not shutil.which('systemd-tmpfiles'),
                    reason='requires the Linux tmpfiles reader')
def test_only_a_new_boot_reclaims_our_exact_scratch(tmp_path,scratch):
    unused,folder=scratch
    rule=tmp_path/'usr/lib/tmpfiles.d'/CONFIG.name
    rule.parent.mkdir(parents=True)
    rule.write_bytes(CONFIG.read_bytes())
    names=(NAME,'original.iso','beta-12345678.iso','ming-beta-transfer-v1.inflight.iso.extra')
    for item in names:
        (folder/item).write_bytes(item.encode())
    for boot in (False,True):
        subprocess.run(['systemd-tmpfiles','--root='+str(tmp_path),'--remove',
                        *(['--boot'] if boot else []),CONFIG.name],check=True,timeout=12)
        assert (folder/NAME).exists() == (not boot)
        assert all((folder/name).read_bytes()==name.encode() for name in names[1:])
