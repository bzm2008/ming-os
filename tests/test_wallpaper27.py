"""Exercise file import and screen geometry in private folders only."""
import hashlib
import importlib.util
import os
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ming_wallpaper27", ROOT / "assets/ming_wallpaper27.py")
wall = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wall)


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path.resolve() / "owner"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    return home


def test_import_is_private_and_survives_detachment(home, tmp_path):
    external = tmp_path / "removable"
    external.mkdir()
    image = external / "personal name.png"
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "location must stay private")
    Image.new("RGB", (40, 30), "#126759").save(image, pnginfo=info)
    _, _, dimensions, digest = wall.prepare(image)
    saved = Path(wall.import_image(image, digest))
    assert dimensions == (40, 30) and saved.parent == wall.personal_dir()
    assert saved.name == hashlib.sha256(saved.read_bytes()).hexdigest() + ".png"
    assert saved.stat().st_mode & 0o777 == 0o600
    assert saved.parent.stat().st_mode & 0o777 == 0o700
    external.rename(tmp_path / "unplugged")
    with Image.open(saved) as decoded:
        assert not decoded.info and decoded.getpixel((0, 0)) == (18, 103, 89)


def test_changed_selection_cannot_replace_the_preview(home, tmp_path):
    image = tmp_path / "selection.jpg"
    Image.new("RGB", (12, 8), "#8ab4ff").save(image)
    digest = wall.prepare(image)[-1]
    first = Path(wall.import_image(image, digest))
    Image.new("RGB", (8, 12), "green").save(image)
    with pytest.raises(ValueError):
        wall.import_image(image, digest)
    assert list(first.parent.iterdir()) == [first]


def test_reject_unsafe_inputs(home, tmp_path):
    target = tmp_path / "bad.png"
    target.write_bytes(b"not an image")
    with pytest.raises(ValueError):
        wall.prepare(target)
    pipe = tmp_path / "pipe.jpg"
    os.mkfifo(pipe)
    with pytest.raises(ValueError):
        wall.prepare(pipe)
    Image.new("RGB", (24, 40)).save(target)
    link = tmp_path / "not-a-file.png"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        wall.prepare(link)
    (home / ".local").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        wall.import_image(target)
    assert not (tmp_path / "share").exists()


def test_pixel_limits_and_animation(home, tmp_path):
    path = tmp_path / "not-static.png"
    Image.new("RGB", (8193, 1)).save(path)
    with pytest.raises(ValueError):
        wall.import_image(path)
    Image.new("RGB", (9, 9)).save(
        path, save_all=True, append_images=[Image.new("RGB", (9, 9), "blue")])
    with pytest.raises(ValueError):
        wall.import_image(path)


def test_all_official_sources_and_geometry():
    for stem in wall.COLLECTION:
        source = (ROOT / "assets/wallpaper-ming-2640-abstract.png" if stem == "white-jade"
                  else ROOT / "desktop/design/wallpapers" / (stem + ".png"))
        with Image.open(source) as image:
            image.verify()
        for screen in [(640, 480), (1366, 768), (2560, 1440), (3840, 2160)]:
            for fit in wall.FITS:
                x, y, w, h = wall.placement(image.size, screen, fit)
                assert (2*x + w, 2*y + h) == pytest.approx(screen)
                assert w / h == pytest.approx(image.width / image.height)
                if fit == "cover":
                    assert x <= .01 and y <= .01
                elif fit == "contain":
                    assert x >= -.01 and y >= -.01
                else:
                    assert (w, h) == image.size
