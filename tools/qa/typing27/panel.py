"""Recognize only the installed 1280×800 Ming clipboard overlay.

The two binary glyph masks were measured from the verified D04 synthetic
clipboard screenshot. They cover the purple app-note icon and the Chinese
header, never the clipboard records or the underlying application.
"""
import base64

ICON_MASK = 'AAAAAAAAAAAAAAAAAAAAAADA//8DgP//PwD///8B/P//B/D//x/A//93AP//BwH8/x8E8P//AMD/f0YA//+wAfz/gQfw/wMewP8HfAD/D/gB/B/wB/A/4B/Af8B/AP+B/wH8B/8H8B//H8D//38A////AfwHwAfwDwAfwP//fwD///8B/P//B+D//w8A//8fAAAAAAAAAAAAAAAAAAAAAAAA'
TITLE_MASK = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAABAIACAAAMQAAAABgAABAN+CDD+4f8PYAAA/P/zhwDjAf7/AAYAAAAAYwgwAmAAgP8fAPiDMIbPLwAGA/j/AYCxCWv4/P5hMIBhGAD4m7CGAOMfBgMYhgGAsQlrCHCeYf+HYRgA+JuwhoCnGfZ/+P8BgDEIa//4kmEQhv8fAJjhsPaPIw2GYQAGAAAAAGvBNPNgGAZjAAD4/6EQTDMGgmBgAwAAOBwMwTRjIAwGPgAAgIFAEwwTD2NgwAMAABwMJv+w3THDA/4BAHzwMPYP2zgTPHz8A4AAAwDBMAAAAIAAPAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=='


def purple(pixel):
    r,g,b = pixel
    return b > r+20 and b > g+35 and r < 160


def dark_glyph(pixel):
    r,g,b = pixel
    return r < 80 and g < 110 and b < 110


def light_panel(pixel):
    r,g,b = pixel
    return r > 160 and g > 195 and b > 190


def similarity(image, box, encoded, predicate):
    mask = base64.b64decode(encoded)
    inter = union = 0
    pixels = image.crop(box).tobytes()
    for index,offset in enumerate(range(0,len(pixels),3)):
        expected = bool(mask[index//8] & (1 << (index % 8)))
        seen = predicate(pixels[offset:offset+3])
        inter += expected and seen
        union += expected or seen
    return inter/union if union else 0


def panel_bounds(image):
    if image.mode != 'RGB' or image.size != (540,800):
        raise ValueError('unexpected clipboard proof geometry')
    # The real card is 450 px wide and vertically centered; its height
    # changes with the count of history records. Text is not used to find
    # its bounds, and anything outside this verified card is discarded.
    rows = [y for y in range(800) if sum(light_panel(image.getpixel((x,y))) for x in (245,270,295)) >= 2]
    if not rows:
        raise ValueError('clipboard card missing')
    top,bottom = rows[0],rows[-1]+1
    if not (240 <= bottom-top <= 720 and abs(top+bottom-800) <= 5):
        raise ValueError('unexpected clipboard vertical extent')
    if not all(light_panel(image.getpixel((x,y))) for x in (47,492)
               for y in (top+40,bottom-40)):
        raise ValueError('unexpected clipboard card edges')
    # Both templates must match, within the fixed header region. Allow a
    # few pixels of subpixel/layout placement variation between boots.
    icon = max(similarity(image,(89+dx,top+33+dy,123+dx,top+71+dy),ICON_MASK,purple)
               for dx in range(-2,3) for dy in range(-3,4))
    title = max(similarity(image,(130+dx,top+40+dy,230+dx,top+65+dy),TITLE_MASK,dark_glyph)
                for dx in range(-2,3) for dy in range(-3,4))
    if icon < .76 or title < .66:
        raise ValueError('clipboard header not independently recognized')
    return 45,top,495,bottom
