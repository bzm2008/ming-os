"""Beta 2 and Qinglan geometry in the fixed 1280 x 800 CI screen.

Independently check the expected normal density; never detect buttons by a
destructive label alone. Pixel comparisons use only synthetic guest displays.
"""
from PIL import Image
from pathlib import Path
import sys


def layout(vm, count=10):
    if vm.size!=(1280,800):
        raise ValueError('unsupported QA desktop')
    shell = str(Path(__file__).resolve().parents[2]/'desktop/shell')
    if shell not in sys.path:
        sys.path.insert(0,shell)
    from ming_shell.layout27 import layout as geometry
    plan=geometry((0,0,*vm.size),count)
    if plan.left!=(20,724,160,60) or plan.right!=(1008,724,252,60) or plan.reserve!=76:
        raise ValueError('unexpected normal three-panel design')
    return plan


def box(origin, rect):
    return tuple(value+origin[i%2] for i,value in enumerate(rect))


def settings_origin(image, *, require_gear=False):
    from update_gui import color
    from qinglan_pixels import settings_header
    if image.size != (1280, 800):
        raise ValueError('unexpected Settings geometry')
    origin = settings_header(image)
    if origin is None and require_gear:
        raise ValueError('missing Qinglan Settings identity')
    if origin is None:
        # Beta 1/2: the original slider badge, not an arbitrary grey patch.
        logo,n=color(image,(0,0,220,140),(83,108,124),tolerance=0)
        if not (675<=n<=920 and 31<=logo[2]-logo[0]<=35 and 31<=logo[3]-logo[1]<=35):
            raise ValueError('unrecognized Settings mark')
        origin = logo[0]-22, logo[1]-21
    if origin[0] + 1100 > image.width or origin[1] + 610 > image.height:
        raise ValueError('Settings action area outside verified viewport')
    # A valid header is also present when the selected page builder failed.
    warning, n = color(image, box(origin, (420, 145, 910, 422)), (130,144,143), 2)
    if n > 6000 and warning[2]-warning[0] >= 110 and warning[3]-warning[1] >= 100:
        raise ValueError('Settings error placeholder is visible')
    return origin


def app_origin(path, expected_width):
    # A light CSD window placed by the window manager. Restrict sampling to
    # its interior, well below the curved corner and clear of wallpaper text.
    with Image.open(path) as source:
        image=source.convert('RGB')
    assert image.size==(1280,800)
    def paper(x,y):
        r,g,b=image.getpixel((x,y))
        return min(r,g,b)>212 and max(r,g,b)-min(r,g,b)<33
    def consistent(items):
        return sum(items)>=6
    mid=640
    top=next((y for y in range(152) if consistent([paper(mid+q*16,y) for q in range(-4,5)])),None)
    if top is None:
        raise ValueError('unrecognized window header')
    probes=[top+q for q in (21,24,30,37,45,55,58,62,64)]
    left=next((x for x in range(320) if consistent([paper(x,y) for y in probes])),None)
    right=next((x for x in range(1279,917,-1) if consistent([paper(x,y) for y in probes])),None)
    if left is None or right is None or not expected_width-28<=right-left+1<=expected_width+28:
        raise ValueError('unrecognized window dimensions '+str((left,right,top)))
    return left,top


def power_tiles(image):
    """Use the actually painted active labels and shutdown orb, never a guessed tile.

    CI also opens retained pre-RC2 systems on the other slot. Those menus had
    a logout tile, and the OS may omit sleep when logind does not offer it.
    """
    w, h = image.size
    cx, cy = w//2, h//2
    box_image = image.crop((cx-364, cy-41, cx+364, cy+120)).convert("RGB")
    pixel = box_image.load()
    groups = []
    for x in range(box_image.width):
        matches = 0
        for y in range(110, 158):
            r,g,b = pixel[x,y]
            if abs(r-28)<19 and abs(g-53)<19 and abs(b-51)<19:
                matches += 1
        if matches >= 2:
            if not groups or x - groups[-1][-1] > 11:
                groups.append([])
            groups[-1].append(x)
    groups = [g for g in groups if len(g) >= 10 and 20 <= g[-1]-g[0] <= 60]
    count = len(groups)
    if count not in (3,4,5):
        return {}
    xs = [(g[0]+g[-1])//2 for g in groups]
    spacing = [(b-a) for a,b in zip(xs,xs[1:])]
    if not (100 <= min(spacing) <= max(spacing) <= 260 and
            max(spacing)-min(spacing) <= 10 and abs(xs[-1]+xs[0]-728) <= 12):
        return {}
    x = xs[-1]
    if x < 430 or x+43 >= box_image.width:
        return {}
    active = sum(1 for r,g,b in box_image.crop((x-43,5,x+43,109)).getdata()
                 if r<55 and 76<g<189 and g-r>64 and g-b>9)
    if active <= 2800:
        return {}
    names = {3:("lock","reboot","shutdown"),4:("lock","suspend","reboot","shutdown"),
             5:("lock","logout","suspend","reboot","shutdown")}[count]
    return {name:(x+cx-364,cy+26) for name,x in zip(names,xs)}
