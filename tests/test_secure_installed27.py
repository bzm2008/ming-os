"""Synthetic records only. Never invoke a VM, firmware manager or disk utility."""
import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT/'tools/qa/secure-boot27'
spec = importlib.util.spec_from_file_location('secure_installed', LAB/'installed.py')
lab = importlib.util.module_from_spec(spec)
saved = sys.path[:]
try:
    spec.loader.exec_module(lab)
finally:
    sys.path[:] = saved


def record():
    return dict(sbflag=bytes.fromhex('0600000001'), sbmode=bytes.fromhex('0600000000'),
                sblock=b'none [integrity] confidentiality\n', sbboot=bytes.fromhex('060000001200'),
                sbuser=b'1000\n', sbkernel=b'6.12.1\n', sbline=b'root=UUID=abc ro quiet\n')


def test_guest_evidence_observed_not_supplied_by_command():
    data = record()
    assert set(data) == set(lab.OBSERVATIONS)
    for command in lab.OBSERVATIONS.values():
        assert command.startswith(('cat /sys/', 'cat /proc/', 'id -u', 'uname -r'))
        assert not set(command) & set(';|$<>')
        for ch in command:
            lab.keycode(ch)
    summary = lab.runtime(data, 'abc', '6.12.1')
    assert summary['SecureBoot'] == 1 and summary['SetupMode'] == 0
    assert summary['BootCurrent'] == 'Boot0012' and summary['lockdown'] == 'integrity'
    assert not set(summary) & set(data)
    data['sblock'] = b'none integrity [confidentiality]\n'
    assert lab.runtime(data, 'abc', '6.12.1')['lockdown'] == 'confidentiality'


@pytest.mark.parametrize('field,wrong', [
    ('sbflag', b''), ('sbflag', b'1\n'), ('sbmode', bytes.fromhex('0600000001')),
    ('sbflag', bytes.fromhex('0600000000')), ('sbmode', bytes.fromhex('060000000000')),
    ('sbboot', b''), ('sbkernel', b'6.12.2'), ('sbuser', b'0'),
    ('sblock', b'[none] integrity confidentiality'), ('sblock', b'integrity'),
    ('sbline', b'root=UUID=abc root=UUID=abc'), ('sbline', b'root=UUID=def'),
    ('sbline', b'root=UUID=abc boot=live')])
def test_runtime_rejects_unproven_or_wrong_system(field, wrong):
    with pytest.raises(ValueError):
        lab.runtime(dict(record(), **{field:wrong}), 'abc', '6.12.1')


def test_machine_is_disconnected_and_reuses_enrolled_storage():
    for iso in ('/media/file.iso',None):
        args = lab.machine('disk','vars','monitor','serial',iso)
        assert 'q35,accel=kvm,smm=on' in args and 'driver=cfi.pflash01,property=secure,value=on' in args
        assert '-S' in args and args[args.index('-nic')+1] == 'none'
        assert not set(args) & {'-kernel','-append','-initrd','-bios','-net','-snapshot'}
        assert 'if=pflash,unit=1,format=raw,file=vars' in args
        assert args.count('-drive') == 3 + bool(iso)
        assert any('media=cdrom,format=raw,readonly=on' in a for a in args) == bool(iso)


def test_media_must_be_exactly_the_disposable_set():
    def drive(path,kind,ro,depth=0):
        return dict(inserted=dict(file=path,drv=kind,ro=ro,backing_file_depth=depth,image={'virtual-size':48*1024**3}))
    disk=drive('/disk','qcow2',False)
    iso=drive('/media','raw',True)
    fw=[drive(str(lab.CODE),'raw',True),drive('/vars','raw',False)]
    assert len(lab.validate_media(fw+[iso,disk],'/disk','/vars','/media')) == 2
    assert len(lab.validate_media([disk],'/disk','/vars',None)) == 1
    for invalid in ([], [disk,disk], [disk,iso], [drive('/other','qcow2',False)],
                    [disk,drive(str(lab.CODE),'raw',False)], [drive('/disk','qcow2',False,1)]):
        with pytest.raises(ValueError):
            lab.validate_media(invalid,'/disk','/vars',None)
    with pytest.raises(ValueError):
        lab.validate_media([disk,drive('/media','raw',False)],'/disk','/vars','/media')


def test_firmware_policy_keeps_revocations(monkeypatch):
    raw = dict(SecureBootEnable='01', unexpected_overrides=[], sha256=dict(PK='pk',KEK='kek',db='db',dbx='dbx'),
               certificates=dict(PK=['platform'],KEK=['Microsoft KEK'],db=['Microsoft UEFI']))
    monkeypatch.setattr(lab.measure,'enrollment',lambda path:path)
    assert lab.check_store(raw,raw) == raw['sha256']
    for change in (dict(SecureBootEnable='00'),dict(unexpected_overrides=['MokList']),
                   dict(sha256=dict(raw['sha256'],dbx='changed')),dict(sha256={})):
        with pytest.raises(ValueError):
            lab.check_store(dict(raw,**change),raw)


def test_readback_rejects_bad_ranges():
    parts=[dict(name='MING-'+n,start=i*20,size=18) for i,n in enumerate(('HOME','ESP','ROOT-A','BOOT'),1)]
    table = dict(label='gpt',unit='sectors',sectorsize=512,partitions=parts)
    assert lab.volume_ranges(table,51200)['MING-ESP'] == (20480,9216)
    for wrong in (parts[:-1], parts*2, parts[:-1]+[dict(parts[-1],size=32)],
                  parts[:-1]+[dict(parts[-1],start=48)]):
        with pytest.raises(ValueError):
            lab.volume_ranges(dict(table,partitions=wrong),51200)


def test_no_channel_for_private_artifacts_or_unpinned_images():
    text = (ROOT/'.github/workflows/ming-27-secure-installed.yml').read_text()
    assert "paths: ['tools/qa/secure-boot27/installed-request', 'tools/qa/secure-boot27/installed-checkpoint']" in text
    assert 'ming27-release-$sha' in text and 'ming-27-iso.yml' in text
    assert '--network=none --read-only --cap-drop=ALL' in text and '--privileged' not in text
    assert 'guest-private:/tmp' in text and '32212254720' in text and '--tmpfs /tmp' not in text
    paths = text.split('path: |')[-1]
    assert '/report/installed-chain.json' in paths and '/report/desktop.png' in paths
    assert not any(s in paths for s in ('/tmp', 'private', 'terminal.png', '.serial', '*', '.fd', 'account', '.qcow2'))


def test_terminal_commands_only_follow_verified_blank_prompt(monkeypatch):
    from PIL import Image, ImageDraw
    view = sys.modules['terminal_view']
    picture = Image.new('RGB',(1280,800),'white')
    paint = ImageDraw.Draw(picture)
    paint.rectangle((320,180,959,611),fill='black')
    assert view.body(picture) == (320,180,960,612)
    assert view.point(picture) is None
    monkeypatch.setattr(view,'recognize',lambda *a,**k: 'ming终端 mingtester@host')
    assert all(view.ready(picture,'mingtester').values())
    assert not all(view.ready(picture,'minglive').values())
    monkeypatch.setattr(view,'recognize',lambda *a,**k: 'ming终端 mingtester password')
    assert not all(view.ready(picture,'mingtester').values())
    paint.rectangle((320,234,534,242),fill='white')
    assert not all(view.ready(picture,'mingtester').values())
    monkeypatch.setattr(view,'frame',lambda vm: picture)
    with pytest.raises(RuntimeError):
        view.open_terminal(None,'minglive',lambda *a:None)
    with pytest.raises(RuntimeError):
        view.guard(None,(320,180,960,612),'unverified')
