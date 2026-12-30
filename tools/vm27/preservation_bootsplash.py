"""Independent, read-only witness of the narrow post-confirmation GRUB migration."""
import hashlib
from pathlib import Path
import re
import stat
import sys
import time

from PIL import Image

QA = Path(__file__).resolve().parents[1] / 'qa/bootsplash27'
sys.path.insert(0, str(QA))
from witness import match_logo, witnessed_pair

BOOT_MENU='/grub/grub.cfg'
ROOT_MENU='/etc/grub.d/09_ming_os'
LEGACY=b'quiet loglevel=3 systemd.show_status=false'
NORMAL=b'quiet splash systemd.show_status=auto'
TEXT=b'nosplash systemd.show_status=true'
LABEL='Ming OS 高级启动'.encode()
TITLE=b'Ming OS slot B'
DIAGNOSTIC=TITLE+b' - Show startup messages'
MARK=Path(__file__).resolve().parents[1]/'iso27/bootsplash/watermark.png'
PHASES=('upgraded','returned','persisted')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def entry(data,title):
    # Match a known, reviewed menu entry, not an arbitrary GRUB program.
    pattern=rb"(?m)^([ \t]*)menuentry '"+re.escape(title)+rb"'[^\n]*\{\n"
    starts=list(re.finditer(pattern,data))
    assert len(starts)==1, 'expected a unique reviewed boot entry'
    start=starts[0]
    end=re.search(rb'(?m)^'+start[1]+rb'}\n',data[start.end():])
    assert end is not None, 'missing known entry terminator'
    return start.start(),start.end()+end.end(),data[start.start():start.end()+end.end()]


def lines(entry_bytes,prefix):
    return [line.strip().split() for line in entry_bytes.splitlines()
            if line.strip().startswith(prefix+b' ')]


def require_paths(body, slot, layout):
    name=slot.encode()
    uuid=layout['slots'][slot]['uuid'].encode()
    boot=layout['boot']['uuid'].encode()
    ker,=lines(body,b'linux')
    img,=lines(body,b'initrd')
    search,=lines(body,b'search')
    assert ker[:4]==[b'linux',b'/ming-slots/'+name+b'/vmlinuz',b'root=UUID='+uuid,b'ro']
    assert img==[b'initrd',b'/ming-slots/'+name+b'/initrd.img']
    assert search==[b'search',b'--no-floppy',b'--fs-uuid',b'--set=root',boot]
    return ker[4:]


def validate_delta(old,new,layout):
    """Reverse ONLY the whitelisted B change; demand exact old byte equality."""
    assert isinstance(old,bytes) and isinstance(new,bytes) and old!=new
    assert old.count(b"submenu '"+LABEL+b"'")==new.count(b"submenu '"+LABEL+b"'")==1
    assert b"menuentry '"+DIAGNOSTIC+b"'" not in old
    _,_,a=entry(old,b'Ming OS slot A')
    _,_,next_a=entry(new,b'Ming OS slot A')
    require_paths(a,'A',layout)
    assert next_a==a,'previous slot changed'
    _,_,b=entry(old,TITLE)
    require_paths(b,'B',layout)
    bstart,bend,bnew=entry(new,TITLE)
    flags=require_paths(bnew,'B',layout)
    assert {b'quiet',b'splash',b'systemd.show_status=auto'}<=set(flags)
    assert b'nosplash' not in flags and b'loglevel=3' not in flags
    assert b.count(LEGACY)==bnew.count(NORMAL)==1 and bnew.replace(NORMAL,LEGACY)==b
    dstart,dend,dnew=entry(new,DIAGNOSTIC)
    submenu=new.index(b"submenu '"+LABEL+b"'")
    terminator=re.search(rb'(?m)^}\n',new[submenu:])
    assert terminator is not None and submenu< bstart<dstart<dend==submenu+terminator.start(), \
        'diagnostic was not appended inside the original advanced menu'
    diag_flags=require_paths(dnew,'B',layout)
    assert {b'nosplash',b'systemd.show_status=true'}<=set(diag_flags)
    assert not {b'quiet',b'splash'}&set(diag_flags)
    # The only allowed additional entry must be the exact B entry clone,
    # with just the diagnostic flag changes. No arbitrary commands or
    # change to path/UUID are permitted.
    expected=bnew.replace(b"menuentry '"+TITLE+b"'",b"menuentry '"+DIAGNOSTIC+b"'")
    expected=expected.replace(NORMAL,TEXT).replace(b' rd.udev.log_level=3',b'').replace(b' vt.global_cursor_default=0',b'')
    assert dnew==expected,'diagnostic is not an exact same-slot clone'
    # Remove the added entry, and undo just the new B flags.
    reverse=new[:dstart]+new[dend:]
    p,q,body=entry(reverse,TITLE)
    reverse=reverse[:p]+body.replace(NORMAL,LEGACY)+reverse[q:]
    # An old TOP entry may point at B (new root's generated template),
    # but the shared historical menu commonly points to A. Permit the
    # same flag-only change on the top entry only if it demonstrably points
    # to exactly the current B root/kernel/initrd and boot UUID.
    _,_,primary=entry(old,b'Ming OS')
    p,q,next_primary=entry(reverse,b'Ming OS')
    if primary!=next_primary:
        require_paths(primary,'B',layout)
        require_paths(next_primary,'B',layout)
        assert primary.count(LEGACY)==next_primary.count(NORMAL)==1
        assert next_primary.replace(NORMAL,LEGACY)==primary
        reverse=reverse[:p]+primary+reverse[q:]
    assert reverse==old,'unrelated bytes/entries/order changed'
    return dict(old_sha256=digest(old),new_sha256=digest(new),previous_slot_exact=True,
                current_slot='B',same_kernel_root_boot_initrd=True,diagnostics=True,
                only_expected_menu_byte_delta=True)


def ordinary(g,path):
    assert g.is_file(path) and not g.is_symlink(path) and g.realpath(path)==path
    info=g.lstatns(path)
    assert info['st_uid']==0 and stat.S_ISREG(info['st_mode']) and info['st_nlink']==1
    assert not stat.S_IMODE(info['st_mode'])&0o022 and 0<info['st_size']<=1024**2
    value=g.read_file(path)
    assert len(value)==info['st_size']
    return value


def backups(g,path):
    return g.glob_expand(str(Path(path).parent/('.ming-splash-backup-'+Path(path).name+'-*')))


def verify_backup(g,path,old):
    expected=str(Path(path).parent/('.ming-splash-backup-'+Path(path).name+'-'+digest(old)))
    assert backups(g,path)==[expected],'missing or unexpected pre-migration backups'
    backup=ordinary(g,expected)
    assert stat.S_IMODE(g.lstatns(expected)['st_mode'])==0o600 and backup==old
    return digest(backup)


def read_shared(g,parts,old=None,*,promoted=False,layout=None):
    g.mount_ro(parts['boot'],'/')
    try:
        value=ordinary(g,BOOT_MENU)
        if old is not None:
            if promoted:
                result=validate_delta(old,value,layout)
                result['backup_sha256']=verify_backup(g,BOOT_MENU,old)
                return result
            assert value==old and not backups(g,BOOT_MENU),'shared menu changed before successful login'
        else:
            assert not backups(g,BOOT_MENU),'unexpected prior migration in old baseline'
        return value
    finally:
        g.umount_all()


def read_template(g,old=None,*,promoted=False,layout=None):
    value=ordinary(g,ROOT_MENU)
    if old is None:
        assert not backups(g,ROOT_MENU)
        return value
    if promoted:
        proof=validate_delta(old,value,layout)
        proof['backup_sha256']=verify_backup(g,ROOT_MENU,old)
        return proof
    assert value==old and not backups(g,ROOT_MENU),'unconfirmed slot template changed'


def observe_qmp(vm, timeout=45):
    """Sample before login; publish only authentic matching boot art, never an auth form."""
    mark=Image.open(MARK).convert('RGBA')
    raw=vm.work/'preservation-splash.ppm'
    before=time.monotonic()
    saved=None
    count=0
    while time.monotonic()-before<timeout:
        vm.alive()
        vm.call('screendump',filename=str(raw))
        with Image.open(raw) as im:
            frame=im.convert('RGB')
        now=time.monotonic()
        count+=1
        if match_logo(frame,mark):
            if saved:
                facts=witnessed_pair(saved[1],frame,mark,now-saved[0])
                if facts:
                    hashes=[]
                    for i,img in enumerate((saved[1],frame),start=1):
                        path=vm.evidence/f'ota-B-boot-frame-{i}.png'
                        img.save(path)
                        hashes.append(digest(path.read_bytes()))
                    return dict(facts,observed=True,samples=count,image_sha256=hashes,
                                phase='persisted',before_login=True)
                if now-saved[0]>6:
                    saved=(now,frame)
            else:
                saved=(now,frame)
        # The systemd watcher is before the greeter and no longer part of
        # animation startup. Do not await the full timeout at an auth form.
        if vm.serial.is_file() and b'PREVIOUS_WATCH_READY' in vm.serial.read_bytes():
            break
        time.sleep(.13)
    return dict(observed=False,samples=count,phase='persisted',before_login=True,
                matching_logo=saved is not None,reason='no-two-frame-witness')
