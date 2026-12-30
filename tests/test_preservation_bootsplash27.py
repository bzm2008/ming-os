"""Independent byte-diff acceptance fixture; never invokes the product migrator."""
from pathlib import Path
import hashlib
import sys
import stat
import re

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools/vm27'))
import preservation_bootsplash as proof

A='11111111-1111-1111-1111-111111111111'
B='22222222-2222-2222-2222-222222222222'
BOOT='33333333-3333-3333-3333-333333333333'
LAYOUT={'slots':{'A':{'uuid':A},'B':{'uuid':B}},'boot':{'uuid':BOOT}}
OLD=proof.LEGACY
NEW=proof.NORMAL
TEXT=proof.TEXT


def entry(slot,label,flags,indent=b'    '):
    uuid=LAYOUT['slots'][slot]['uuid'].encode()
    path=b'/ming-slots/'+slot.encode()
    return b''.join((
        indent+b"menuentry '"+label+b"' --class ming --class gnu-linux --class os {\n",
        indent+b'    search --no-floppy --fs-uuid --set=root '+BOOT.encode()+b'\n',
        indent+b'    linux '+path+b'/vmlinuz root=UUID='+uuid+b' ro '+flags+b'\n',
        indent+b'    initrd '+path+b'/initrd.img\n',indent+b'}\n'))


def menu(current='A',promoted=False):
    a=entry('A',b'Ming OS slot A',OLD)
    b=entry('B',b'Ming OS slot B',NEW if promoted else OLD)
    recovery=entry('A',b'Ming OS (Safe Graphics)',b'nosplash nomodeset '+OLD)
    diag=entry('B',b'Ming OS slot B - Show startup messages',TEXT) if promoted else b''
    primary=entry(current,b'Ming OS',NEW if promoted and current=='B' else OLD,b'')
    return b"# installed private menu\n"+primary+ b"submenu '"+proof.LABEL+b"' --class ming --class os {\n"+a+b+recovery+diag+b'}\n# Other entries\n'


def test_unchanged_old_root_and_only_authorized_delta():
    for current in ('A','B'):
        result=proof.validate_delta(menu(current),menu(current,True),LAYOUT)
        assert result['only_expected_menu_byte_delta']
        assert result['previous_slot_exact'] and result['diagnostics']
        assert result['old_sha256']==hashlib.sha256(menu(current)).hexdigest()


@pytest.mark.parametrize('mutate',[
    lambda s:s.replace(entry('A',b'Ming OS slot A',OLD),entry('A',b'Ming OS slot A',NEW)),
    lambda s:s.replace(b'nosplash nomodeset',b'nomodeset'),
    lambda s:s.replace(b'# Other entries',b'# an unapproved change'),
    lambda s:s.replace(B.encode(),A.encode(),1),
    lambda s:s.replace(b'/ming-slots/B/initrd.img',b'/ming-slots/A/initrd.img',1),
    lambda s:s.replace(entry('B',b'Ming OS slot B - Show startup messages',TEXT),b''),
    lambda s:s.replace(entry('B',b'Ming OS slot B - Show startup messages',TEXT),entry('B',b'Ming OS slot B - Show startup messages',TEXT)*2),
    lambda s:s.replace(entry('B',b'Ming OS slot B - Show startup messages',TEXT),b'').replace(
        entry('A',b'Ming OS slot A',OLD),entry('A',b'Ming OS slot A',OLD)+entry('B',b'Ming OS slot B - Show startup messages',TEXT)),
])
def test_unrelated_and_wrong_slot_edits_rejected(mutate):
    with pytest.raises(AssertionError):
        proof.validate_delta(menu(),mutate(menu(promoted=True)),LAYOUT)


class ReadonlyGuest:
    def __init__(self, files):
        self.files=files
        self.mounted=[]
    def mount_ro(self,part,mount):
        self.mounted.append((part,mount))
    def umount_all(self):
        self.mounted.clear()
    def realpath(self,key):
        return key
    def is_file(self,key):
        return key in self.files
    def is_symlink(self,key):
        return False
    def lstatns(self,key):
        return {'st_uid':0,'st_mode':stat.S_IFREG | self.files[key][1],
                'st_nlink':1,'st_size':len(self.files[key][0])}
    def read_file(self,key):
        return self.files[key][0]
    def glob_expand(self,glob):
        import fnmatch
        return sorted(k for k in self.files if fnmatch.fnmatch(k,glob))


def backup_path(path,raw):
    return str(Path(path).parent/('.ming-splash-backup-'+Path(path).name+'-'+proof.digest(raw)))


def test_baseline_unchanged_before_confirmation_and_exact_backup_after():
    old,new=menu(),menu(promoted=True)
    path=proof.BOOT_MENU
    guest=ReadonlyGuest({path:(old,0o444)})
    assert proof.read_shared(guest,{'boot':'synthetic'})==old
    assert proof.read_shared(guest,{'boot':'synthetic'},old)==old
    guest.files[path]=(new,0o444)
    with pytest.raises(AssertionError):
        proof.read_shared(guest,{'boot':'synthetic'},old)
    with pytest.raises(AssertionError):
        proof.read_shared(guest,{'boot':'synthetic'},old,promoted=True,layout=LAYOUT)
    backup=backup_path(path,old)
    guest.files[backup]=(old,0o600)
    result=proof.read_shared(guest,{'boot':'synthetic'},old,promoted=True,layout=LAYOUT)
    assert result['backup_sha256']==proof.digest(old)
    assert guest.mounted==[]
    guest.files[backup]=(old+b'!',0o600)
    with pytest.raises(AssertionError):
        proof.read_shared(guest,{'boot':'synthetic'},old,promoted=True,layout=LAYOUT)


def test_inactive_root_generated_template_has_independent_backup():
    old,new=menu('B'),menu('B',True)
    path=proof.ROOT_MENU
    guest=ReadonlyGuest({path:(old,0o755)})
    assert proof.read_template(guest)==old
    guest.files[path]=(new,0o755)
    guest.files[backup_path(path,old)]=(old,0o600)
    assert proof.read_template(guest,old,promoted=True,layout=LAYOUT)['backup_sha256']==proof.digest(old)
    with pytest.raises(AssertionError):
        proof.read_template(guest,old)


def test_real_historical_fresh_install_template_after_slot_path_expansion():
    # ISO27 actually extracts this legacy installer menu into layout27.sh.
    # Use its real bytes, not a model of the legacy hardware recovery entries.
    source=(ROOT/'modules/01_base.sh').read_bytes()
    payload,=re.findall(rb"<<'TARGETGRUBENTRY'\n(.*?)^TARGETGRUBENTRY$",source,
                                      re.M|re.S)
    old=payload.split(b"cat <<'EOF'\n",1)[1].rsplit(b'EOF\n',1)[0]
    for token,value in ((b'__MING_ROOT_UUID__',A),(b'__MING_ROOT_A_UUID__',A),
                        (b'__MING_ROOT_B_UUID__',B),(b'__MING_BOOT_UUID__',BOOT)):
        old=old.replace(token,value.encode())
    old=old.replace(b'search --no-floppy --set=root --file /vmlinuz',
                    b'search --no-floppy --fs-uuid --set=root '+BOOT.encode())
    old=old.replace(b'linux /vmlinuz root=UUID='+A.encode(),
                    b'linux /ming-slots/A/vmlinuz root=UUID='+A.encode())
    old=old.replace(b'initrd /initrd.img',b'initrd /ming-slots/A/initrd.img')
    start,end,body=proof.entry(old,b'Ming OS slot B')
    updated=body.replace(OLD,NEW)
    diag=updated.replace(b"menuentry 'Ming OS slot B'",b"menuentry 'Ming OS slot B - Show startup messages'").replace(NEW,TEXT)
    new=old[:start]+updated+old[end:]
    submenu=new.index(b"submenu '"+proof.LABEL+b"'")
    close=re.search(rb'(?m)^}\n',new[submenu:])
    point=submenu+close.start()
    new=new[:point]+diag+new[point:]
    assert proof.validate_delta(old,new,LAYOUT)['previous_slot_exact']
    with pytest.raises(AssertionError):
        proof.validate_delta(old,new.replace(b'nomodeset vga=791',b'nomodeset vga=792'),LAYOUT)
