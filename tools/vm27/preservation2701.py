"""Patch-only witnesses. Pixel and GRUB path checks from the QA23 archive e8834f6c."""
import hashlib
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

from PIL import Image, ImageChops

MARK = Path(__file__).resolve().parents[1] / "iso27/bootsplash/watermark.png"
NORMAL = b"quiet splash systemd.show_status=auto"
LEGACY = b"quiet loglevel=3 systemd.show_status=false"
BOOT = ("vmlinuz", "initrd.img")


def candidate_boot(iso):
    """Hash the exact verified ISO payload again, independent of VM slot metadata."""
    sums = iso.parent / "live.sha256"
    assert sums.is_file() and sums.resolve() == sums and sums.stat().st_size < 4096
    rows = sums.read_text(encoding="ascii").splitlines()
    expected = {}
    for row in rows:
        digest_value, name = row.split()
        assert name not in expected and re.fullmatch("[0-9a-f]{64}", digest_value)
        expected[name] = digest_value
    assert set(expected) == {"filesystem.squashfs", "filesystem.size", *BOOT}
    result = {}
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        for name in BOOT:
            target = Path(directory) / name
            subprocess.run(["xorriso", "-osirrox", "on", "-indev", iso,
                            "-extract", "/live/" + name, target], check=True, timeout=90)
            assert target.resolve() == target and target.is_file() and target.stat().st_nlink == 1
            with target.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            assert actual == expected[name]
            result["/ming-slots/B/" + name] = actual
    return result


def verify_menu(g, path, layout, baseline):
    menu = ordinary(g, path)
    assert not g.glob_expand(str(Path(path).parent / (".ming-splash-backup-" + Path(path).name + "-*")))
    assert baseline in ("release23", "preview1", "c04")
    graphical = baseline == "release23"
    for slot in ("A", "B"):
        title = b"Ming OS slot " + slot.encode()
        _, _, body = entry(menu, title)
        flags = require_paths(body, slot, layout)
        assert (NORMAL if graphical else LEGACY) in body
        assert (b"splash" in flags) == graphical and b"nosplash" not in flags
        diagnostic = title + b" - Show startup messages"
        if graphical:
            _, _, body = entry(menu, diagnostic)
            flags = require_paths(body, slot, layout)
            assert b"nosplash" in flags and b"systemd.show_status=true" in flags
            assert not {b"quiet", b"splash"}.intersection(flags)
        else:
            assert diagnostic not in menu
    return digest(menu)


def verify_boot(g, parts, vm):
    g.mount_ro(parts["boot"], "/")
    try:
        actual = {path: g.checksum("sha256", path) for path in vm.expected_boot}
        assert actual == vm.expected_boot
        menu = verify_menu(g, "/grub/grub.cfg", vm.initial_layout, vm.baseline)
        assert menu == vm.boot_files["/grub/grub.cfg"]
    finally:
        g.umount_all()
    g.mount_ro(parts["B"], "/")
    try:
        installed = ordinary(g, "/usr/libexec/ming-boot-splash-migrate")
        assert installed == (MARK.parent / "migrate-menu.py").read_bytes()
        template = verify_menu(g, "/etc/grub.d/09_ming_os", vm.initial_layout, vm.baseline)
        if not hasattr(vm, "template_sha256"):
            vm.template_sha256 = template
        assert vm.template_sha256 == template
    finally:
        g.umount_all()
    return dict(menu_sha256=menu, template_sha256=template,
                graphical_entries=vm.baseline == "release23", slot_B_boot_sha256=actual)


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


def ordinary(g,path):
    assert g.is_file(path) and not g.is_symlink(path) and g.realpath(path)==path
    info=g.lstatns(path)
    assert info['st_uid']==0 and stat.S_ISREG(info['st_mode']) and info['st_nlink']==1
    assert not stat.S_IMODE(info['st_mode'])&0o022 and 0<info['st_size']<=1024**2
    value=g.read_file(path)
    assert len(value)==info['st_size']
    return value


# Plymouth two-step.c: logo aligns in the available rectangle; throbber is
# centered directly on the screen-relative point. KVM can use scale 1 or 2.
def match_logo(frame, watermark):
    w, h = frame.size
    if w < 640 or h < 400:
        return None
    rgb = frame.convert('RGB')
    corners = [rgb.getpixel((x, y)) for x in (10, w-11) for y in (10, h-11)]
    if sum(r < 36 and g < 64 and b < 68 and g > r+3 and b > r+3
           for r, g, b in corners) < 3:
        return None
    for scale in (1, 2, 3):
        ww, wh = watermark.width*scale, watermark.height*scale
        if ww >= w or wh >= h:
            continue
        mark = watermark.resize((ww, wh))
        samples = [(x, y, mark.getpixel((x,y))[:3])
                   for y in range(1, wh, 5*scale)
                   for x in range(1, ww, 5*scale)
                   if mark.getpixel((x,y))[3] > 245]
        if len(samples) < 100:
            raise ValueError('unexpected watermark; insufficient opaque samples')
        dx, dy = int((w-ww)*.5), int((h-wh)*.373)
        for ox in (0, -1, 1, -2, 2):
            for oy in (0, -1, 1, -2, 2):
                x0, y0 = dx+ox, dy+oy
                count = sum(max(abs(int(a)-int(b)) for a,b in
                                zip(rgb.getpixel((x0+x,y0+y)), color)) <= 30
                            for x,y,color in samples)
                if count >= .87*len(samples):
                    return dict(scale=scale, frame=[w,h], logo=[x0,y0,ww,wh],
                                agreement=round(count/len(samples),4))
    return None


def motion_between(first, second, left, right):
    if not left or not right or any(left[k] != right[k] for k in ('scale','frame','logo')):
        return 0
    w,h = first.size
    if second.size != first.size:
        return 0
    radius = 28*left['scale']
    x,y = w//2, int(.60*h)
    region = (x-radius,y-radius,x+radius,y+radius)
    a,b = (im.convert('RGB').crop(region) for im in (first,second))
    diff = ImageChops.difference(a,b)
    return sum(max(pixel)>18 for pixel in diff.getdata())


def witnessed_pair(first, second, markup, elapsed):
    if not .08 <= elapsed <= 6:
        return None
    a,b = match_logo(first,markup),match_logo(second,markup)
    changed = motion_between(first,second,a,b)
    if changed < 8:
        return None
    return dict(first=a,second=b,spinner_changed_pixels=changed,elapsed_s=round(elapsed,3))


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
