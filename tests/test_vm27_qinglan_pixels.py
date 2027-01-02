"""Small synthetic feature probes. No VM, login input or saved desktop image."""
from pathlib import Path

import pytest

Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")


@pytest.fixture
def vision(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools/vm27"))
    import coordinates
    import qinglan_pixels

    return coordinates, qinglan_pixels


def settings_frame(x, y, dark):
    image = Image.new("RGB", (1280, 800), "#244737")
    draw = ImageDraw.Draw(image)
    bg = "#1a3530" if dark else "#f1f5f4"
    ink = "#e7eee9" if dark else "#303134"
    draw.rectangle((x, y, x+1098, y+648), "#1c211f" if dark else "#ebf8f2")
    # Simulated 34px gear. Independent of the locator's sample coordinates.
    cx, cy = x+39, y+37
    draw.ellipse((cx-15, cy-15, cx+15, cy+15), "#586f84")
    draw.rectangle((cx-11, cy-11, cx+10, cy-8), "#667f91")
    draw.rectangle((cx-10, cy+8, cx+10, cy+11), "#476076")
    draw.ellipse((cx-5, cy-5, cx+4, cy+4), "#17a9aa")
    for i in range(4):
        draw.rectangle((x+69+20*i, y+28, x+86+20*i, y+46), outline=ink)
    draw.rounded_rectangle((x+328, y+17, x+637, y+56), radius=14, fill=bg)
    return image


@pytest.mark.parametrize("offset", [(5, 5), (72, 16), (72, 54)])
@pytest.mark.parametrize("dark", [False, True])
def test_settings_needs_gear_title_and_wide_field(vision, offset, dark):
    coordinates, _ = vision
    frame = settings_frame(*offset, dark)
    assert coordinates.settings_origin(frame, require_gear=True) == offset
    for rect in ((18, 17, 61, 57), (66, 21, 150, 54), (319, 11, 658, 61)):
        damaged = frame.copy()
        ImageDraw.Draw(damaged).rectangle(coordinates.box(offset, rect), fill="red")
        with pytest.raises(ValueError):
            coordinates.settings_origin(damaged)
    # The failed home-page placeholder retains an otherwise valid header.
    ImageDraw.Draw(frame).rectangle(coordinates.box(offset, (588, 195, 715, 314)), "#82908f")
    with pytest.raises(ValueError, match="placeholder"):
        coordinates.settings_origin(frame)


def test_gl_gear_requires_full_outline_title_and_search(vision):
    coordinates, ql = vision
    image = settings_frame(72, 16, False)
    draw = ImageDraw.Draw(image)
    draw.rectangle((106, 48, 115, 57), fill='#586f84')
    for y, width in enumerate((4, 6, 8, 8, 8, 8, 6, 4)):
        draw.line((111-width//2, 49+y, 110+width//2, 49+y), fill='#17a9aa')
    assert coordinates.settings_origin(image, require_gear=True) == (72, 16)
    assert ql.compact_gear_core(image, (107,49,115,57), 52)
    shifted = image.copy()
    # Same count and same bounds, but a different contour is rejected.
    shifted.putpixel((109,49), (88,111,132))
    shifted.putpixel((107,49), (23,169,170))
    assert ql.settings_header(shifted) is None
    for box in ((98,38,123,45),(139,42,221,67),(398,30,711,75)):
        damaged = image.copy()
        ImageDraw.Draw(damaged).rectangle(box, fill='red')
        assert ql.settings_header(damaged) is None


def test_legacy_badge_is_not_an_rc_gear(vision):
    coordinates, _ = vision
    image = Image.new("RGB", (1280, 800))
    draw = ImageDraw.Draw(image)
    draw.rectangle((94, 37, 126, 69), "#536c7c")
    draw.rectangle((101, 45, 119, 59), "white")
    assert coordinates.settings_origin(image) == (72, 16)
    with pytest.raises(ValueError):
        coordinates.settings_origin(image, require_gear=True)
    with pytest.raises(ValueError):
        coordinates.settings_origin(image.crop((0, 0, 510, 545)))


def test_jade_light_strip_requires_the_gradient(vision):
    _, ql = vision
    image = Image.new("RGB", (1280, 800), "#e2f0eb")
    assert not ql.light_lite(image)
    for x, rgb in ((45, (212, 238, 226)), (100, (190, 233, 222)), (145, (193, 228, 228))):
        ImageDraw.Draw(image).rectangle((x-1, 729, x+1, 731), rgb)
    assert ql.light_lite(image)
    assert not ql.light_lite(Image.new("RGB", (1280, 800), "#c6f7eb"))


def test_uniform_tiles_and_swapped_ink_cannot_stand_in_for_icons(vision):
    _, ql = vision
    image = Image.new("RGB", (1280, 800), "#ecfbf5")
    draw = ImageDraw.Draw(image)
    for x, name, colour in ((409, "files", "#196ec9"), (459, "browser", "#2b90e4"),
                            (509, "store", "#00896f"), (821, "gear", "#17a9aa")):
        draw.rectangle((x-19, 735, x+18, 772), colour)
        assert not ql.glyph(image, name, (x, 754), 38)
    # A blue tab with the exact width, height and area alone is insufficient.
    draw.rectangle((390, 735, 427, 772), "#4aa8f4")
    draw.rectangle((392, 740, 424, 742), "#196ec9")
    draw.rectangle((392, 743, 393, 750), "#196ec9")
    assert ql.dock_tab(image) == 0


@pytest.mark.parametrize("mode", ["split", "classic", "unified"])
def test_browser_marker_is_under_the_sail_without_an_extra_task(vision, mode, monkeypatch):
    _, ql = vision
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "desktop/shell"))
    from ming_shell.layout27 import layout
    plan = layout((0, 0, 1280, 800), 10, {"layout": mode})
    im = Image.new("RGB", (1280, 800), "#dbf5ed")
    for index, name in ((0, "files"), (1, "browser"), (2, "store"), (8, "gear")):
        x, y = plan.center(index)
        for u, v, rgb, _ in ql.FEATURES[name]:
            im.putpixel((x+round((u-50)*.38), y+round((v-50)*.38)), tuple(bytes.fromhex(rgb)))
    assert ql.dock_icons(im, plan.center(0), plan.center(8), 38)
    assert not ql.pinned_browser(im, plan)
    def mark(image, slot):
        x, y = plan.center(slot)
        ImageDraw.Draw(image).rounded_rectangle((x-7, y+21, x+6, y+24), 2, "#007d65")
    wrong = im.copy()
    mark(wrong, 9)
    assert not ql.pinned_browser(wrong, plan)
    mark(im, 1)
    assert ql.pinned_browser(im, plan)
    mark(im, 9)
    assert not ql.pinned_browser(im, plan)
