"""Quiet optical boots: use the unmodified guest's read-only runtime interface."""
import re
import time

from terminal_view import guard, keycode, open_terminal, recognize

# od reads all five bytes, including the four EFI variable attributes.
# The checksum is a second machine-readable representation of the *same*
# lockdown file, never a signature or a firmware trust decision.
READS = (
    ('SecureBoot', 'od -An -tx1 /sys/firmware/efi/efivars/SecureBoot-*'),
    ('SetupMode', 'od -An -tx1 /sys/firmware/efi/efivars/SetupMode-*'),
    ('lockdown', 'cat /sys/kernel/security/lockdown'),
    ('lockdown_check', 'cksum < /sys/kernel/security/lockdown'),
)
CHECKS = {'361287442233': 'integrity', '393862462533': 'confidentiality'}


def result(values):
    if not (values.get('SecureBoot') in ('0600000001','0700000001')
            and values.get('SetupMode') in ('0600000000','0700000000')):
        return None
    mode = CHECKS.get(values.get('lockdown_check'))
    if not mode or values.get('lockdown') != mode:
        return None
    return dict(SecureBoot=1, SetupMode=0, lockdown=mode,
                efivar_hex=[values['SecureBoot'],values['SetupMode']],
                lockdown_cksum=values['lockdown_check'][:-2], lockdown_bytes=33)


def output_row(image, bounds):
    # The screen was cleared before this single inspection. The last line
    # is the new prompt, the preceding line is the read-only utility output.
    x,y,right,bottom = bounds
    text = image.crop((x+1,y,right-1,bottom-1)).convert('L')
    mask = text.point(lambda n: 255 if n>65 else 0)
    spans = []
    for row in range(text.height):
        if mask.crop((0,row,text.width,row+1)).getbbox():
            if spans and row <= spans[-1][1]+1:
                spans[-1][1] = row+1
            else:
                spans.append([row,row+1])
    if not 3 <= len(spans) <= 5:
        return None
    top, end = spans[-2]
    crop = text.crop((0,top,text.width,end))
    box = mask.crop((0,top,text.width,end)).getbbox()
    if box[0] > 54 or not 6 <= crop.height <= 22 or box[2] > 380:
        return None
    return crop.crop(box)


def parse(name, row):
    if row is None:
        return None
    for scale in (4, 3, 5):
        text = recognize(row,scale=scale,digits=name != 'lockdown')
        if name in ('SecureBoot','SetupMode') and re.fullmatch('0[67]0000000[01]',text):
            return text
        if name == 'lockdown' and text in ('none[integrity]confidentiality','noneintegrity[confidentiality]'):
            return 'integrity' if '[integrity]' in text else 'confidentiality'
        if name == 'lockdown_check' and text in CHECKS:
            return text
    return None


def observe(vm, save):
    view = open_terminal(vm,'minglive',save)
    values = {}
    for name,command in READS:
        guard(vm,*view)
        vm.key('ctrl+l')
        time.sleep(.4)
        guard(vm,*view)
        for c in command:
            vm.key(keycode(c))
        vm.key('ret')
        time.sleep(.9)
        row = output_row(guard(vm,*view),view[0])
        values[name] = parse(name,row)
        # No session text, raw console dumps or unexpected values are exported.
        save('state-progress',dict(readable={k:v is not None for k,v in values.items()}))
    return result(values)
