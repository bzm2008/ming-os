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


def test_no_live_input_without_bound_optical_provenance(tmp_path):
    import json
    path = tmp_path/'live-efi.json'
    digest = 'a'*64
    receipt = dict(source_commit='a'*40)
    profile = dict(embedded=receipt, boot_payloads_sha256=digest)
    pe = {name:dict(listed=True,sha256=digest)
          for name in ('BOOTX64.EFI','grubx64.efi','mmx64.efi','kernel')}
    payload = dict(commit=receipt['source_commit'],boot_payloads_sha256=digest,
                   schema=1,files=pe,fat_repeat_match=True,ship_authorized=False)
    check = lab.measure.approved_readback
    assert not check(profile,path,receipt,pe)
    path.write_text(json.dumps(payload))
    profile.update(live_efi_sha256=lab.measure.digest(path))
    assert check(profile,path,receipt,pe)
    assert not check(profile,path,receipt,dict(pe,kernel=dict(listed=False,sha256=digest)))
    assert not check(profile,path,receipt,dict(pe,kernel=dict(listed=True,sha256='b'*64)))
    assert not check(profile,path,dict(source_commit='b'*40),pe)
    path.write_text('{}')
    assert not check(profile,path,receipt,pe)


def test_direct_live_measurement_requires_each_guest_witness(monkeypatch):
    import subprocess
    monkeypatch.syspath_prepend(str(LAB))
    import live_state as state
    facts = lab.measure.evidence('UEFI prompt only')
    classify = lab.measure.classify
    for name, command in state.READS:
        assert command.startswith(('od -An -tu8 < /sys/', 'cat /sys/', 'cksum < /sys/'))
        for c in command:
            lab.keycode(c)
    for mode, raw in [('integrity', b'none [integrity] confidentiality\n'),
                      ('confidentiality',b'none integrity [confidentiality]\n')]:
        check = ''.join(subprocess.check_output(['cksum'],input=raw).decode().split())
        data = dict(SecureBoot='4294967302',SecureBoot_check='16244721525',
                    SetupMode='6',SetupMode_check='29996307245',lockdown=mode,lockdown_check=check)
        record = state.result(data)
        assert record['efivar_hex'] == ['0600000001','0600000000']
        assert record['efivar_observations']['SecureBoot'] == dict(unsigned_le='4294967302',
                                                                    cksum='1624472152',length=5)
        assert state.verified_record(record)
        verified = dict(facts,guest_runtime=record)
        assert classify(verified,True,True)=='secure-live'
        assert classify(verified,True,False)=='live-unverified'
        assert classify(verified,False,True)=='inconclusive'
        assert classify(dict(verified,optical_denial=['denied']),True,True)=='conflicting-evidence'
        assert classify(dict(facts,guest_runtime=dict(record,SetupMode=1)),True,True)=='live-unverified'
        for bad in (dict(SecureBoot='6',SecureBoot_check='29996307245'),
                    dict(SetupMode='4294967302',SetupMode_check='16244721525'),
                    dict(SecureBoot=None),dict(SetupMode=None),dict(SecureBoot_check=None),
                    dict(SetupMode_check=None),dict(SecureBoot_check='16244721526'),
                    dict(SecureBoot_check='29996307245'),dict(SecureBoot=str(2**40)),
                    dict(SetupMode='06'),dict(SecureBoot='4294967302extra'),dict(lockdown='none'),
                    dict(lockdown_check='invalid'),dict(lockdown_check=''),dict(lockdown=None)):
            assert state.result(dict(data,**bad)) is None


def test_only_read_one_output_row(monkeypatch):
    from PIL import Image,ImageDraw
    monkeypatch.syspath_prepend(str(LAB))
    import live_state as state
    image=Image.new('RGB',(640,432),'black')
    bounds=(0,0,640,432)
    paint=ImageDraw.Draw(image)
    paint.rectangle((1,4,540,16),fill='white')
    assert state.output_row(image,bounds) is None
    paint.rectangle((9,22,118,34),fill='white')
    paint.rectangle((1,40,210,52),fill='white')
    assert state.output_row(image,bounds).size==(110,13)
    monkeypatch.setattr(state,'recognize',lambda *a,**kw:'4294967302')
    assert state.parse('SecureBoot',image)=='4294967302'
    assert state.parse('lockdown',image) is None
    monkeypatch.setattr(state,'recognize',lambda *a,**kw:'4294967302extra')
    assert state.parse('SecureBoot',image) is None


def test_efivar_word_and_fresh_checksum_must_agree(monkeypatch):
    import subprocess
    monkeypatch.syspath_prepend(str(LAB))
    import live_state as state
    for attr in (6,7):
        for flag in (0,1):
            raw = bytes([attr,0,0,0,flag])
            word = subprocess.check_output(['od','-An','-tu8'],input=raw).decode().strip()
            check = ''.join(subprocess.check_output(['cksum'],input=raw).decode().split())
            data = dict(SecureBoot=word,SecureBoot_check=check)
            assert state.variable(data,'SecureBoot') == raw
            for altered in (raw[:-1],raw+b'\0',bytes([attr,0,0,0,1-flag])):
                other = ''.join(subprocess.check_output(['cksum'],input=altered).decode().split())
                assert state.variable(dict(data,SecureBoot_check=other),'SecureBoot') is None
    assert not state.verified_record(None)
    assert not state.verified_record(dict(SecureBoot=1,SetupMode=0,lockdown='integrity'))


def test_efivar_right_aligned_word_crop(monkeypatch):
    from PIL import Image,ImageDraw
    monkeypatch.syspath_prepend(str(LAB))
    import live_state as state
    image = Image.new('RGB',(640,432),'black')
    bounds = (0,0,640,432)
    paint = ImageDraw.Draw(image)
    for rect in [(1,4,540,16),(187,22,193,34),(1,40,210,52)]:
        paint.rectangle(rect,fill='white')
    assert state.output_row(image,bounds) is None
    assert state.output_row(image,bounds,word=True).size == (7,13)
    assert state.parse('SetupMode',None) is None
    monkeypatch.setattr(state,'recognize',lambda *a,**kw:'6')
    assert state.parse('SetupMode',image)=='6'
    assert state.parse('SetupMode_check',image) is None
