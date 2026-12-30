"""Pure pixel witness for the shipped Plymouth art; not a screenshot generator."""
from pathlib import Path
from PIL import ImageChops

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


def textlike(im):
    """Reject graphical screens before expensive OCR; require several text rows."""
    rgb = im.convert('RGB')
    w,h = rgb.size
    pix = rgb.load()
    dark = [pix[x,y] for x,y in ((10,10),(w-11,10),(10,h-11),(w-11,h-11))]
    if sum(max(c)<65 for c in dark)<3:
        return False
    rows=[]
    for y in range(3,h,2):
        count=sum(max(pix[x,y])>150 for x in range(8,w-8,4))
        if count>=5:
            if rows and y <= rows[-1]+4:
                rows[-1]=y
            else:
                rows.append(y)
    return len(rows)>=4
