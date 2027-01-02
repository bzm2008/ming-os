"""Quiet optical boots: use the unmodified guest's read-only runtime interface."""
import re
import subprocess
import time

from PIL import ImageOps

from terminal_view import guard, keycode, open_terminal, recognize

# GNU od renders each short efivarfs record as a single unsigned word on
# amd64. A separate fresh open with cksum must show the same data *and*
# exactly five bytes. Only fixed read-only commands, never expected values.
VARIABLES = ('SecureBoot', 'SetupMode')
READS = (
    ('SecureBoot', 'od -An -tu8 < /sys/firmware/efi/efivars/SecureBoot-*'),
    ('SecureBoot_check', 'cksum < /sys/firmware/efi/efivars/SecureBoot-*'),
    ('SetupMode', 'od -An -tu8 < /sys/firmware/efi/efivars/SetupMode-*'),
    ('SetupMode_check', 'cksum < /sys/firmware/efi/efivars/SetupMode-*'),
    ('lockdown', 'cat /sys/kernel/security/lockdown'),
    ('lockdown_check', 'cksum < /sys/kernel/security/lockdown'),
)
CHECKS = {'361287442233': 'integrity', '393862462533': 'confidentiality'}


def variable(values, name):
    """Decode the actual decimal observation. A checksum alone cannot recover a field."""
    observed = values.get(name)
    check = values.get(name+'_check')
    if not (isinstance(observed,str) and re.fullmatch('[1-9][0-9]{0,12}',observed)
            and int(observed) < 2**40 and isinstance(check,str)):
        return None
    raw = int(observed).to_bytes(5, 'little')
    crc, size = subprocess.check_output(['cksum'], input=raw, timeout=5).decode('ascii').split()
    if size != '5' or check != crc+size or int.from_bytes(raw[:4], 'little') not in (6,7):
        return None
    return raw


def result(values):
    variables = [variable(values,name) for name in VARIABLES]
    if None in variables or [v[4] for v in variables] != [1,0]:
        return None
    mode = CHECKS.get(values.get('lockdown_check'))
    if not mode or values.get('lockdown') != mode:
        return None
    return dict(SecureBoot=variables[0][4], SetupMode=variables[1][4], lockdown=mode,
                efivar_hex=[v.hex() for v in variables],
                efivar_observations={name:dict(unsigned_le=values[name],cksum=values[name+'_check'][:-1],
                                               length=int(values[name+'_check'][-1])) for name in VARIABLES},
                lockdown_cksum=values['lockdown_check'][:-2], lockdown_bytes=33)


def verified_record(record):
    """Revalidate the original observed fields, independently of the claimed status."""
    try:
        values = dict(lockdown=record['lockdown'],
                      lockdown_check=record['lockdown_cksum'] + str(record['lockdown_bytes']))
        for name in VARIABLES:
            fields = record['efivar_observations'][name]
            values[name] = fields['unsigned_le']
            values[name+'_check'] = fields['cksum'] + str(fields['length'])
        return result(values) == record
    except (TypeError, KeyError, ValueError):
        return False


def output_row(image, bounds, *, word=False):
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
    # GNU od -tu8 right-aligns the number in a 21-column field. In
    # particular a single digit can begin ~180 px into a VTE line.
    if box[0] > (235 if word else 54) or not 6 <= crop.height <= 22 or box[2] > 380:
        return None
    return crop.crop(box)


def parse(name, row):
    if row is None:
        return None
    if name in VARIABLES or name in ('SecureBoot_check','SetupMode_check'):
        # Keep the actual black background around isolated digit glyphs
        # so the common OCR helper does not sample the interior of a digit.
        row = ImageOps.expand(row,border=3,fill=0)
    for scale in (4, 3, 5):
        text = recognize(row,scale=scale,digits=name != 'lockdown')
        if name in VARIABLES and re.fullmatch('[1-9][0-9]{0,12}',text) and int(text)<2**40:
            return text
        if name in ('SecureBoot_check','SetupMode_check') and re.fullmatch('[0-9]{1,10}5',text):
            return text
        if name == 'lockdown' and text in ('none[integrity]confidentiality','noneintegrity[confidentiality]'):
            return 'integrity' if '[integrity]' in text else 'confidentiality'
        if name == 'lockdown_check' and text in CHECKS:
            return text
    return None


def observe(vm, save):
    view = open_terminal(vm,'minglive',save)
    values, rows = {}, {}
    for name,command in READS:
        guard(vm,*view)
        vm.key('ctrl+l')
        time.sleep(.4)
        guard(vm,*view)
        for c in command:
            vm.key(keycode(c))
        vm.key('ret')
        time.sleep(.9)
        row = output_row(guard(vm,*view),view[0],word=name in VARIABLES)
        rows[name] = row is not None
        values[name] = parse(name,row)
        # No session text, raw console dumps or unexpected values are exported.
        save('state-progress',dict(row_detected=rows,readable={k:v is not None for k,v in values.items()},
                                   five_byte_match={key:variable(values,key) is not None
                                                    for key in VARIABLES if key+'_check' in values}))
    return result(values)
