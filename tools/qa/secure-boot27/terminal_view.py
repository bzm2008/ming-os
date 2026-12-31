"""Read only the Ming terminal in the post-login or optical disposable desktop."""
import hashlib
import io
import re
import subprocess
import time

from PIL import Image, ImageOps

# Reviewed 05 Live (52537807181) and cold desktop (52537807267). Ignore
# translucent borders; the icon centre is identical at both Dock positions.
# One antialiased row at y=763 differs by a single RGB level between
# optical runs 52537807181 and 52539952550. The remaining 28x21 glyph
# matches exactly in both as well as installed run 52537807267.
GLYPH = '3a0b7f5f218e261be8e841757493348234bf3d235143e5496c0c8be0b3c0321f'


def frame(vm):
    private = vm.work/'observation.ppm'
    vm.call('screendump',filename=str(private))
    with Image.open(private) as src:
        return src.convert('RGB')


def point(image):
    if image.size != (1280, 800):
        return None
    found = [x for x in (734,759) if hashlib.sha256(
        image.crop((x-14,742,x+14,763)).convert('RGB').tobytes()).hexdigest() == GLYPH]
    return (found[0],754) if len(found) == 1 else None


def body(image):
    """Find an 80x24 dark VTE panel. No global OCR on the desktop."""
    if image.size != (1280,800):
        return None
    pix = image.convert('L').load()
    left = right = 640
    while left > 0 and pix[left-1,520] < 40:
        left -= 1
    while right < 1280 and pix[right,520] < 40:
        right += 1
    if not 620 <= right-left <= 750 or abs(left+right-1280) > 66:
        return None
    # Right margin stays empty at an idle prompt. Skip antialiased text.
    top = bottom = 520
    while top > 0 and pix[right-10,top-1] < 40:
        top -= 1
    while bottom < 800 and pix[right-10,bottom] < 40:
        bottom += 1
    if not 418 <= bottom-top <= 510 or top < 65 or bottom > 720:
        return None
    return left,top,right,bottom


def recognize(crop, language='eng', scale=4, digits=False):
    pic = crop.convert('L')
    if pic.getpixel((1,1)) < 100:
        pic = ImageOps.invert(pic)
    pic = ImageOps.autocontrast(pic)
    pic = pic.resize((pic.width*scale,pic.height*scale))
    data = io.BytesIO()
    ImageOps.expand(pic, border=14, fill=255).save(data,format='PNG')
    cmd = ['tesseract','stdin','stdout','-l',language,'--psm','7']
    if digits:
        cmd += ['-c', 'tessedit_char_whitelist=0123456789']
    raw = subprocess.check_output(cmd,input=data.getvalue(),stderr=subprocess.DEVNULL,timeout=5)
    return re.sub(r'\s+', '', raw.decode(errors='replace')).lower()


def title_box(image, bounds):
    x, y, right, _ = bounds
    center = (x+right)//2
    return image.crop((center-64,y-40,center+64,y-3))


def header(image, bounds):
    return hashlib.sha256(title_box(image,bounds).tobytes()).hexdigest()


def ready(image, owner):
    bounds = body(image)
    state = dict(terminal_geometry=bool(bounds), title=False, prompt=False)
    if not bounds:
        return state
    x,y,right,bottom = bounds
    # A new empty terminal must have just one populated line, never an
    # authentication dialog or previous terminal session.
    tail = image.crop((x+3,y+30,right-3,bottom-4)).convert('L')
    if tail.getextrema()[1] > 70:
        return state
    title = title_box(image,bounds)
    prompt = image.crop((x,y,x+320,y+24))
    for lang in ('chi_sim+eng','eng'):
        text = recognize(title,lang)
        if 'ming' in text or '终端' in text:
            state['title'] = True
            break
    for scale in (4,3,5):
        text = recognize(prompt,scale=scale)
        matched = (re.search(r'(?<![a-z0-9_])ming@ming[-a-z0-9]*',text)
                   if owner == 'ming' else owner in text)
        if matched and 'password' not in text:
            state['prompt'] = True
            break
    return state


def open_terminal(vm, owner, save):
    if owner not in ('mingtester','minglive','ming'):
        raise ValueError('invalid test login')
    start = point(frame(vm))
    save('terminal-status',dict(icon_verified=bool(start)))
    if not start:
        raise RuntimeError('unknown terminal pin')
    vm.click(*start)
    deadline = time.monotonic()+28
    while time.monotonic() < deadline:
        time.sleep(.9)
        image = frame(vm)
        state = ready(image,owner)
        save('terminal-status',dict(state,icon_verified=True,position=start))
        if all(state.values()):
            bounds = body(image)
            signature = header(image,bounds)
            guard(vm,bounds,signature)
            return bounds, signature
    raise RuntimeError('terminal identity or empty prompt unconfirmed')


def guard(vm,bounds,signature):
    # Keep the same title and dark working area even if output wraps.
    image = frame(vm)
    x,y,right,bottom = bounds
    if (header(image,bounds) != signature or image.size != (1280,800)
            or image.crop((x+4,bottom-60,right-4,bottom-8)).convert('L').getextrema()[1] > 70):
        raise RuntimeError('terminal no longer in foreground')
    return image


def keycode(c):
    if c.isascii() and c.isalnum():
        return 'shift+'+c.lower() if c.isupper() else c
    return {' ': 'spc', '/': 'slash', '-': 'minus', '*': 'shift+8', '>': 'shift+dot',
            '<': 'shift+comma'}[c]
