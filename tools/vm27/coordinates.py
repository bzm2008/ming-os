"""Beta 2 geometry in the fixed 1280 x 800 CI screen.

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


def settings_origin(image):
    from update_gui import color
    logo,n=color(image,(0,0,220,140),(83,108,124),tolerance=0)
    if image.size!=(1280,800) or not (675<=n<=920 and 31<=logo[2]-logo[0]<=35 and 31<=logo[3]-logo[1]<=35):
        raise ValueError('unrecognized Settings mark')
    return logo[0]-22,logo[1]-21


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
