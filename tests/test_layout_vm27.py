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
    return image, (x, y), xs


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
    x, y = origin
    ImageDraw.Draw(image).rectangle((x, y, x+311, y+47), "white")
    assert not probe.picker(image, mode)
    ImageDraw.Draw(image).rectangle((xs[1], y+68, xs[1]+80, y+88), "white")
    with pytest.raises(RuntimeError):
        probe.radio_points(image, origin, first_run)


def test_save_cancel_geometry_and_context(probe):
    image, origin, _ = sketch("classic")
    ImageDraw.Draw(image).rounded_rectangle((1072, 282, 1141, 329), 10, "#2f8a7d")
    cancel, save = probe.actions(image, origin)
    assert cancel == (1029, 306) and save == (1107, 306)
    with pytest.raises(RuntimeError):
        probe.footer(image)
    ImageDraw.Draw(image).rounded_rectangle((956, 619, 1088, 666), 10, "#087358")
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
    assert probe.readback(None) == {"layout": "unified", "oobe_completed": True, "durable_completion": True}
    for group, key, bad in (("dock", "layout", "classic"), ("oobe", "completed", False),
                            ("oobe", "account_created", True)):
        with monkeypatch.context() as context:
            context.setitem(value[group], key, bad)
            with pytest.raises(RuntimeError):
                probe.readback(None)
    for completion in (b"S", b"P"):
        with pytest.raises(RuntimeError):
            probe.readback(None)


def test_workflow_exports_only_audited_artifacts():
    workflow = (ROOT / ".github/workflows/ming-27-layout.yml").read_text()
    assert "paths: ['tools/vm27/layout-candidate']" in workflow
    assert "bios --memory 2048 --layout-check" in workflow
    assert ".iso_sha256==$hash" in workflow and ".source_commit==$sha" in workflow
    assert 'and .profile=="vm-test"' in workflow
    artifacts = workflow.split("actions/upload-artifact@v4")[1]
    assert "layout-verified-*.png" in artifacts
    assert not any(term in artifacts for term in ("frames/*.png", "serial", "greeter", "account",
                                                "settings.json", "private", "qcow2"))
