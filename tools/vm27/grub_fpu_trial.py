"""Enter one CPU-compatibility argument in the original boot menu on a throwaway Live VM."""
import hashlib
import json
import os
import time

from PIL import Image
from graphics_probe import english
from update_fixture import identity, require

FROZEN='596f7840321e04a463871c62c1b099bab5bf4feff35291be9152a9e26f1cebe2'
# Measured on read-only boots with only the original optical image attached.
# Verify every line of the boot options, ignoring only the blinking cursor.
SAMPLES={
    'bios':((720,400),(16,96,704,142),
            'ddf354ae90779e90a8ea5a17f131d0e2cb35e18561b6144f38b2867edf8bb61d',
            'f2e9e8f863e0e813cfd2ddeecd014060983abcdd2eb4623008c9f674322ef9e8'),
    'uefi':((1280,800),(12,114,1268,151),
            '460d595c2ed870bb7c770c3bf580009af07cefc86082d2a4e864593acd2e7a18',
            '6255f2d119ac42ae148236b388deb2bd45eda835fcf1a09c63abdbc89971f89c')}


def expected(frame,firmware,option):
    size,box,initial,done=SAMPLES[firmware]
    if frame.size!=size:
        return False
    flags=frame.crop(box).convert('L').point([0]*90+[255]*166)
    if hashlib.sha256(flags.tobytes()).hexdigest()==(done if option else initial):
        return True
    if firmware!='uefi':
        return False
    # Some OVMF builds center a legacy GRUB text grid in the same
    # 1280x800 framebuffer. Its unchanged kernel line wraps after zh_C.
    # The whole kernel/initrd region except the insertion and blinking
    # cursor must still match 52207803551. The argument glyphs are the
    # exact same cells captured from the wide UEFI reference.
    mask=frame.convert('L').point([0]*90+[255]*166)
    preserved=((256,218,1024,237),(256,237,312,256),(376,237,1024,256),(256,256,1024,275))
    fixed=hashlib.sha256(b''.join(mask.crop(r).tobytes() for r in preserved)).hexdigest()
    patch=hashlib.sha256(mask.crop((312,237,376,256)).tobytes()).hexdigest()
    # The only permissible extra pixels are the observed eight-pixel
    # cursor on the following initrd line after moving down (52208321836).
    known={'ac4f93fdbb509c3efdb9f8fbcdded117845bb4f8000ac9f4afa2791b1f8dbe6e'}
    if option:
        known.add('55d4742de6deee6e208c4fe5702a9dd80328c09091af69eb897b06c7c79d423d')
    return (fixed in known and
            patch==('4f5e2b04f8115ac9066df057adf141e36a9add6b4d767b3f0bb5552ce13b476e' if option else
                    '97d364e2d3d35f030a038c41bbadc42d0c15fa8d79ba569987e19fddb2e80f9a'))


def stable(vm, changed):
    until=time.monotonic()+16
    count=0
    while time.monotonic()<until:
        time.sleep(.34)
        screen=vm.capture('boot-argument' if changed else 'boot-default')
        with Image.open(screen) as frame:
            count=count+1 if expected(frame,vm.firmware,changed) else 0
        if count>=2:
            return screen
    raise RuntimeError('boot argument display not confirmed')


def once(vm):
    source=identity(vm)
    require(source['iso_sha256']==FROZEN and source['profile']=='vm-test' and
            os.environ.get('MING_CPU_BOOT')=='legacy-fpu' and
            os.environ.get('MING_CPU_LIVE_DISPLAY','std')=='std' and
            vm.compat_check in ('amd-fx','amd-piledriver') and
            vm.proc.args[vm.proc.args.index('-nic')+1]=='none' and not vm.call('query-kvm')['enabled'],
            'unexpected live CPU comparison')
    deadline=time.monotonic()+62
    while time.monotonic()<deadline:
        screen=vm.capture('boot-menu')
        menu=english(screen)
        if 'compatib' in menu and 'install' in menu:
            break
        time.sleep(.08)
    else:
        raise RuntimeError('original firmware menu not observed')
    vm.key('e')
    start=stable(vm,False)
    time.sleep(.6)
    # F10 consumes the in-memory edit. No host shell or installed command
    # line is used. No flag is added to the two subsequent disk boots.
    for item in ('down','down','end','spc','n','o','x','s','a','v','e','down'):
        vm.key(item)
        time.sleep(.22)
    end=stable(vm,True)
    record=dict(boot='original-grub-live-only',option='noxsave',firmware=vm.firmware,
                submitted=True,persistent=False,installed_boot='default',iso_sha256=FROZEN,
                cpu_profile=vm.proc.args[vm.proc.args.index('-cpu')+1],
                frames={path.name:hashlib.sha256(path.read_bytes()).hexdigest() for path in (start,end)})
    vm.key('f10')
    (vm.out/'live-cpu-option.json').write_text(json.dumps(record,indent=2))
