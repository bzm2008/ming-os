"""Resolution-independent artwork for the idle studio. No screen data is read."""
import math

import cairo


def fill(ctx, value, alpha=1):
    ctx.set_source_rgba(*(int(value[i:i+2], 16) / 255 for i in (0, 2, 4)), alpha)


def gradient(ctx, top, bottom, height):
    paint = cairo.LinearGradient(0, 0, 0, height)
    for stop, value in enumerate((top, bottom)):
        paint.add_color_stop_rgb(stop, *(int(value[i:i+2], 16) / 255 for i in (0, 2, 4)))
    ctx.set_source(paint)


def box(ctx, x, y, w, h, r):
    ctx.new_sub_path()
    for step, (cx, cy) in enumerate(((x+w-r, y+r), (x+w-r, y+h-r), (x+r, y+h-r), (x+r, y+r))):
        ctx.arc(cx, cy, r, (step-1)*math.pi/2, step*math.pi/2)
    ctx.close_path()
    ctx.fill()


def disc(ctx, x, y, radius):
    ctx.arc(x, y, radius, 0, math.tau)
    ctx.fill()


def clapper(_area, ctx, width, height):
    ctx.scale(width / 40, height / 40)
    gradient(ctx, 'ff96b7', 'de3973', 40)
    box(ctx, 0, 0, 40, 40, 11)
    fill(ctx, 'ffffff')
    box(ctx, 9, 18, 22, 13, 3)
    fill(ctx, 'ec5487')
    box(ctx, 11.3, 20.3, 17.4, 8.4, 1)
    ctx.translate(9, 18)
    ctx.rotate(-0.29)
    fill(ctx, 'ffffff')
    box(ctx, 0, -6, 22, 6, 2)
    fill(ctx, 'f575a2')
    ctx.set_line_width(2)
    for x in (5, 12):
        ctx.move_to(x, -6)
        ctx.line_to(x+3, 0)
        ctx.stroke()


def landscape(ctx, width, height):
    ctx.save()
    ctx.scale(width / 700, height / 300)
    gradient(ctx, 'd9f2e9', 'a8dfca', 300)
    ctx.paint()
    fill(ctx, 'ffffff', .27)
    disc(ctx, 544, 232, 236)
    fill(ctx, 'ffffff', .35)
    disc(ctx, 544, 232, 176)
    for offset, color in ((0, 'a7dbc7'), (44, '78c7ad'), (78, '47ac96')):
        ctx.save()
        ctx.translate(0, offset)
        fill(ctx, color)
        ctx.move_to(0, 210-offset*.48)
        ctx.curve_to(120, 230-offset*.65, 155, 230, 290, 182+offset*.38)
        ctx.curve_to(430, 126+offset*.3, 515, 220, 700, 92-offset*.6)
        ctx.line_to(700, 300)
        ctx.line_to(0, 300)
        ctx.fill()
        ctx.restore()
    ctx.restore()


def illustration(_area, ctx, width, height, photo=False):
    """A small floating display and a shutter or record key."""
    landscape(ctx, width, height)
    ctx.translate(width * .734, height * .5)
    scale = min(width / 700, height / 265)
    ctx.scale(scale, scale)
    ctx.rotate(-.10)
    for blur in range(18, 0, -2):
        fill(ctx, '114e43', .025)
        box(ctx, -116-blur, -63-blur, 232+blur*2, 152+blur*2, 20+blur)
    fill(ctx, '419987')
    box(ctx, -116, -69, 232, 152, 20)
    fill(ctx, 'ffffff')
    box(ctx, -116, -76, 232, 152, 20)
    gradient(ctx, 'bee9e6', '6ac7ac', 75)
    box(ctx, -106, -66, 212, 132, 13)
    fill(ctx, 'fff3c8')
    disc(ctx, 48, -29, 17)
    for shift, color in ((0, '5ac0a1'), (25, '279e8b'), (44, '087566')):
        fill(ctx, color)
        ctx.move_to(-106, 12+shift*.6)
        ctx.curve_to(-18, -84+shift*1.7, -19, 75, 106, -20+shift)
        ctx.line_to(106, 52)
        ctx.curve_to(106, 61, 100, 66, 93, 66)
        ctx.line_to(-93, 66)
        ctx.curve_to(-100, 66, -106, 61, -106, 52)
        ctx.fill()
    fill(ctx, 'ffffff')
    ctx.set_line_width(3)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    for x in (-1, 1):
        for y in (-1, 1):
            ctx.move_to(74*x, 50*y)
            ctx.line_to(89*x, 50*y)
            ctx.line_to(89*x, 35*y)
            ctx.stroke()
    ctx.translate(82, 51)
    ctx.rotate(.28)
    for radius in range(54, 41, -2):
        fill(ctx, '114e43', .06)
        disc(ctx, 0, 7, radius)
    fill(ctx, 'd7ece6')
    disc(ctx, 0, 5, 42)
    fill(ctx, 'ffffff')
    disc(ctx, 0, 0, 42)
    if photo:
        fill(ctx, '147763')
        box(ctx, -25, -15, 50, 34, 7)
        box(ctx, -11, -21, 22, 12, 4)
        fill(ctx, 'ffffff')
        disc(ctx, 0, 2, 12)
        fill(ctx, '47ac96')
        disc(ctx, 0, 2, 8)
    else:
        ctx.translate(0, -28)
        gradient(ctx, 'ff8881', 'ee4269', 56)
        disc(ctx, 0, 28, 28)
        fill(ctx, 'ffffff', .3)
        disc(ctx, -10, 17, 6)
