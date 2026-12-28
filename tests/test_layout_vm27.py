"""Offline host-side fixtures. No guest, external process, credentials or private captures."""
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools/vm27"))
    monkeypatch.setenv("OMP_THREAD_LIMIT", "1")
    import layout_probe
    return layout_probe


def sketch(mode, first_run=False):
    """Synthetic controller geometry for the detector; never exported as acceptance evidence."""
    image = Image.new("RGB", (1280, 800), "white")
    pen = ImageDraw.Draw(image)
    x, y = (724, 411) if first_run else (590, 178)
    offset, mark = {"split": (94, 10), "classic": (48, 5), "unified": (91, 48)}[mode]
    pen.rectangle((x, y, x+311, y+47), "#aad3c3")
    pen.rounded_rectangle((x+mark, y+16, x+mark+15, y+31), 5, "#067563")
    for index, fill in enumerate(("#328ee2", "#066fc7", "#078469", "#8160bf", "#dd7357", "#526978")):
        left = x+offset+18*index
        pen.rounded_rectangle((left, y+17, left+13, y+30), 4, fill)
    xs = (688, 827, 967) if first_run else (344, 630, 916)
    for left in xs:
        pen.ellipse((left, y+70, left+16, y+86), outline="#287c63")
        pen.rectangle((left+26, y+69, left+70, y+86), fill="#252525")
    return image, (x, y, 312, 48), xs


@pytest.mark.parametrize("mode", ("split", "classic", "unified"))
@pytest.mark.parametrize("first_run", (True, False))
def test_picker_requires_correct_thumbnail_and_rows(probe, mode, first_run):
    image, origin, xs = sketch(mode, first_run)
    assert probe.picker(image, mode) == origin
    assert not any(probe.picker(image, other) for other in set(probe.MODES)-{mode})
    points = probe.radio_points(image, origin, first_run)
    for label, x in zip(probe.MODES, xs):
        px, py = points[label]
        assert x < px < x+70 and origin[1]+65 < py < origin[1]+90
    assert not probe.actions(image, origin)
    x, y = origin[:2]
    ImageDraw.Draw(image).rectangle((x, y, x+311, y+47), "white")
    assert not probe.picker(image, mode)
    ImageDraw.Draw(image).rectangle((xs[1], y+68, xs[1]+80, y+88), "white")
    with pytest.raises(RuntimeError):
        probe.radio_points(image, origin, first_run)


def test_save_cancel_geometry_and_context(probe):
    image, origin, _ = sketch("classic")
    ImageDraw.Draw(image).rounded_rectangle((1072, 282, 1141, 329), 10, "#2f8a7d")
    assert probe.actions(image, origin) is None
    ImageDraw.Draw(image).rectangle((1015, 299, 1042, 312), "#1b2320")
    cancel, save = probe.actions(image, origin)
    assert cancel == (1029, 306) and save == (1107, 306)
    with pytest.raises(RuntimeError):
        probe.footer(image)
    ImageDraw.Draw(image).rounded_rectangle((956, 619, 1088, 666), 10, "#087358")
    assert probe.footer(image) == (1022, 643)
    # RC 1 old crop included six matching pixels from the confirmation
    # label at y=585, above the footer. Do not merge the two controls.
    ImageDraw.Draw(image).rectangle((1055, 585, 1060, 585), "#087358")
    assert probe.footer(image) == (1022, 643)


def test_continuous_layout_rejects_missing_anchors_and_wrong_positions(probe):
    plans = probe.plans(SimpleNamespace(size=(1280, 800)))
    for mode, plan in plans.items():
        image = Image.new("RGB", (1280, 800), "#315144")
        pen = ImageDraw.Draw(image)
        for x, y, w, h in plan.rectangles:
            pen.rectangle((x, y, x+w-1, y+h-1), "#e8fffa")
        for point, fill in ((plan.start, "#82d6d4"), (plan.center(0), "#328ee2"),
                            (plan.control, "#172a29"), (plan.center(8), "#17a9aa")):
            pen.rectangle(probe.around(point, 12), fill)
        assert probe.dock_visible(image, plan)
        assert not any(probe.dock_visible(image, other) for other in plans.values() if plan != other)
        if mode != "split":
            x, y, w, h = plan.surface
            pen.rectangle((x+90, y+1, x+w-90, y+8), "#315144")
            assert not probe.dock_visible(image, plan)
        pen.rectangle(probe.around(plan.start, 16), "white")
        assert not probe.dock_visible(image, plan)


def test_reboot_readback_is_readonly_minimal_and_fails_closed(probe, monkeypatch):
    value = {"dock": {"layout": "unified", "pinned": ["private-fixture"]},
             "oobe": {"completed": True, "care_choice": False, "language": "zh-CN",
                      "timezone": "Asia/Shanghai", "private": "ignored sentinel"}}
    file = "/home/mingtester/.config/ming/settings.json"

    answer = "/home/.ming-first-run/answer"
    completion = b"D"

    def pread(path, count, offset):
        assert (path, count, offset) == (answer, 1, 0)
        return completion

    @contextmanager
    def appliance(vm, readonly):
        assert readonly is True
        yield SimpleNamespace(is_file=lambda p: p in (file, answer), realpath=lambda p: p,
                              filesize=lambda p: 35 if p == answer else 512, pread=pread,
                              read_file=lambda p: json.dumps(value).encode() if p == file else b""), {}

    monkeypatch.setattr(probe, "appliance", appliance)
    assert probe.readback(SimpleNamespace()) == {"layout": "unified", "oobe_completed": True, "durable_completion": True}
    for group, key, bad in (("dock", "layout", "classic"), ("oobe", "completed", False),
                            ("oobe", "account_created", True)):
        with monkeypatch.context() as context:
            context.setitem(value[group], key, bad)
            with pytest.raises(RuntimeError):
                probe.readback(SimpleNamespace())
    vm = SimpleNamespace()
    probe.readback(vm)
    assert probe.readback(vm)["layout"] == "unified"
    for key, new in (("icon_size", 42), ("opacity", 80), ("pinned", []), ("size_mode", "large")):
        with monkeypatch.context() as context:
            context.setitem(value["dock"], key, new)
            with pytest.raises(RuntimeError, match="sliders or pin order"):
                probe.readback(vm)
    for completion in (b"S", b"P"):
        with pytest.raises(RuntimeError):
            probe.readback(SimpleNamespace())


def test_workflow_exports_only_audited_artifacts():
    workflow = (ROOT / ".github/workflows/ming-27-layout.yml").read_text()
    assert "paths: ['tools/vm27/layout-candidate', 'tools/vm27/layout-checkpoint']" in workflow
    assert "bios --memory 2048 --layout-check" in workflow
    assert ".iso_sha256==$hash" in workflow and ".source_commit==$sha" in workflow
    assert 'and .profile=="beta-candidate"' in workflow
    artifacts = workflow.split("actions/upload-artifact@v4")[1]
    assert "layout-verified-*.png" in artifacts
    assert not any(term in artifacts for term in ("frames/*.png", "serial", "greeter", "account",
                                                "settings.json", "private", "qcow2"))


@pytest.mark.parametrize("size,origin,width", [
    ((1024, 768), (527, 399), 431),
    ((1280, 800), (670, 430), 418),
])
@pytest.mark.parametrize("font", (15, 22, 30))
@pytest.mark.parametrize("mode", ("split", "classic", "unified"))
def test_first_run_scaled_artwork_and_font_sizes(probe, size, origin, width, font, mode):
    thumb = sketch(mode)[0].crop((590, 178, 902, 226))
    height = round(width*48/312)
    image = Image.new("RGB", size, "white")
    image.paste(thumb.resize((width, height), Image.Resampling.BILINEAR), origin)
    pen = ImageDraw.Draw(image)
    x, y = origin
    row = y + height + 29
    labels = []
    for i in range(3):
        left = x + round(i*width/3) + 7
        pen.ellipse((left, row-8, left+16, row+8), outline="#1c3533")
        box = (left+22, row-font//2, left+22+font*3, row+font//2)
        pen.rectangle(box, "#1c3533")
        labels.append(box)
    result = probe.picker(image, mode)
    assert result and max(abs(a-b) for a, b in zip(result, (x, y, width, height))) < 6
    assert not any(probe.picker(image, other) for other in set(probe.MODES)-{mode})
    points = probe.radio_points(image, result, True)
    for name, (x0, y0, x1, y1) in zip(probe.MODES, labels):
        px, py = points[name]
        assert x0 < px < x1 and y0 < py < y1


@pytest.mark.parametrize("rgb", ("#087358", "#065e49"))
@pytest.mark.parametrize("size,area", [
    ((1024, 768), (825, 612, 957, 657)),
    ((1280, 800), (956, 619, 1087, 665)),
])
def test_primary_next_button_is_detected_even_when_hovered(probe, size, area, rgb):
    image = Image.new("RGB", size, "white")
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle(area, 12, rgb)
    assert probe.footer(image) == probe.center(tuple(n+(i>1) for i, n in enumerate(area)))
    pen.rectangle((area[0]-65, area[1], area[0]-45, area[3]), rgb)
    with pytest.raises(RuntimeError):
        probe.footer(image)


def test_optional_report_requires_a_readable_button_and_conclusive_device_labels(probe, monkeypatch):
    im = Image.new("RGB", probe.SIZE, "white")
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle((700, 365, 852, 410), 12, "#e1f4ec")
    monkeypatch.setattr(probe, "ocr", lambda _, box, **kw: "存储" if kw["mode"] == 6 else "查看本机兼容性")
    assert probe.report_button(im) == (776, 388)
    monkeypatch.setattr(probe, "ocr", lambda *_a, **kw: "存储")
    with pytest.raises(RuntimeError):
        probe.report_button(im)
    for text in ("检查本机", "虚拟环境 1 项受限", "进入云端应用", "处理器 内存"):
        monkeypatch.setattr(probe, "ocr", lambda *_a, **kw: text)
        assert not probe.report_visible(im)
    monkeypatch.setattr(probe, "ocr", lambda *_a, **kw: "虚拟环境 处理器 已识别 磁盘")
    assert probe.report_visible(im)


def test_storage_report_uses_unfilled_text_action_and_requires_the_caption(probe, monkeypatch):
    im = Image.new("RGB", probe.SIZE, "white")
    draw = ImageDraw.Draw(im)
    for x in range(683, 780, 16):
        draw.line((x, 411, x, 424), "#087358")
    def label(_im, box, **kw):
        if kw["mode"] == 6:
            return "认识我的存储"
        assert box[0] < 683 and box[1] < 411 and box[2] > 780 and box[3] > 424
        return "查看本机兼容性"
    monkeypatch.setattr(probe, "ocr", label)
    assert probe.report_button(im) == (731, 418)
    monkeypatch.setattr(probe, "ocr", lambda *_a, **kw: "认识我的存储" if kw["mode"] == 6 else "打开账户设置")
    with pytest.raises(RuntimeError):
        probe.report_button(im)
    monkeypatch.setattr(probe, "ocr", label)
    draw.line((924, 345, 924, 366), "#087358")
    with pytest.raises(RuntimeError):
        probe.report_button(im)


def test_noncentered_report_must_show_the_whole_evidence_set(probe, monkeypatch):
    image = Image.new("RGB", probe.SIZE, "white")
    def simulated(_image, box, **kw):
        return "本机检测 计算与存储 内存 已识别" if box[0] == 0 else "查看本机兼容性"
    monkeypatch.setattr(probe, "ocr", simulated)
    assert probe.report_visible(image)
    monkeypatch.setattr(probe, "ocr", lambda *_a, **kw: "未能完成检测，请稍后重测。重测复制")
    assert not probe.report_visible(image)
    assert "error" in probe.report_markers(image)


def test_skip_login_requires_real_four_glyph_caption(probe, monkeypatch):
    image = Image.new("RGB", probe.SIZE, "white")
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((940, 622, 1087, 667), 12, "#065e49")
    monkeypatch.setattr(probe, "ocr", lambda *_a, **_kw: "跳过登录")
    with pytest.raises(RuntimeError, match="empty skip"):
        probe.skip_login_target(image)
    pen.rectangle((970,641,1026,651),"white")
    assert probe.skip_login_target(image) == (1014,645)
    for other in ("打开账户设置", "稍后设置", "登录", "跳过", "下一步"):
        monkeypatch.setattr(probe, "ocr", lambda *_a, **_kw: other)
        with pytest.raises(RuntimeError, match="missing offline"):
            probe.skip_login_target(image)


@pytest.mark.parametrize("size", [(1024, 768), (1280, 800)])
def test_report_requires_centered_card_with_visible_content(probe, size):
    x, y = size[0]//2-330, size[1]//2-320
    for offset, expected in ((0, True), (-60, False)):
        im = Image.new("RGB", size, "#335447")
        draw = ImageDraw.Draw(im)
        box = (x+offset, y, x+659+offset, y+639)
        draw.rounded_rectangle(box, 22, "white")
        assert probe.report_centered(im) is expected
        draw.rectangle(box, "#335447")
        draw.rounded_rectangle(box, 22, outline="white", width=3)
        assert not probe.report_centered(im)


def test_mid_setup_requires_pending_ticket_choices_and_correct_page(probe):
    answer = "/home/.ming-first-run/answer"
    root = "/home/mingtester/"
    prefs = root+".config/ming/settings.json"
    progress = root+".local/state/ming/oobe-progress.json"
    config = {"oobe":{"language":"zh-CN", "timezone":"Asia/Shanghai", "care_choice":False},
              "dock":{"layout":"classic"}}
    files = {answer:b"P "+b"x"*32+b"\n", prefs:json.dumps(config).encode(),
             progress:b'{"page":"account","shortcut":false}'}
    def read_json(name):
        assert name != answer
        return files[name]
    g = SimpleNamespace(is_file=lambda path:path in files, realpath=lambda path:path,
                        filesize=lambda path:len(files[path]), read_file=read_json,
                        pread=lambda path,n,offset:files[path][offset:offset+n])
    assert probe.pending_setup(g)==dict(pending=True,page="storage",layout="classic",prior_answers=True)
    for changed in (
            {answer:b"S"+files[answer][1:]}, {answer:b"D"+files[answer][1:]}, {answer:b"P"},
            {prefs:json.dumps(dict(config,dock={"layout":"split"})).encode()},
            {prefs:json.dumps(dict(config,oobe=dict(config["oobe"], completed=True))).encode()},
            {progress:b'{"page":"account","shortcut":true}'},
            {progress:b'{"page":"welcome","shortcut":false}'}):
        saved = files.copy()
        files.update(changed)
        with pytest.raises(RuntimeError):
            probe.pending_setup(g)
        files.update(saved)


def test_power_buttons_use_visible_actions_instead_of_old_fixed_coordinates():
    import runpy
    from pathlib import Path
    import pytest
    Image = pytest.importorskip("PIL.Image")
    ImageDraw = pytest.importorskip("PIL.ImageDraw")
    source = Path(__file__).resolve().parents[1]/"tools/vm27/coordinates.py"
    read = runpy.run_path(str(source))["power_tiles"]
    for count in (3,4,5):
        image = Image.new("RGB",(1280,800),"white")
        pen = ImageDraw.Draw(image)
        centers = [round(640+(k-(count-1)/2)*(692/count)) for k in range(count)]
        for x in centers:
            pen.rectangle((x-17,485,x+17,491),(28,53,51))
        assert read(image) == {}  # grey/absent power affordance is not actionable
        pen.rounded_rectangle((x-40,386,x+40,466),27,fill=(19,134,101))
        buttons = read(image)
        assert buttons["lock"]==(centers[0],426)
        assert buttons["reboot"]==(centers[-2],426)
        assert buttons["shutdown"]==(centers[-1],426)
        assert ("suspend" in buttons) == (count != 3)
        assert ("logout" in buttons) == (count == 5)
        pen.rectangle((centers[-2]-25,480,centers[-2]+25,510),"white")
        assert not read(image)
