"""Upgrade from XFCE and pre-import Ming 27 under an isolated personal profile."""
import hashlib
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from test_settings_beta27 import load_module


@pytest.fixture
def owner(tmp_path, monkeypatch):
    if os.getuid() == 0:
        pytest.skip("the migration must run under the desktop user's UID")
    module = load_module(tmp_path.resolve(), monkeypatch)
    monkeypatch.delenv("XDG_CONFIG_HOME")
    home = Path.home()
    old = home / ".local/share/backgrounds/ming-os/custom-wallpaper.png"
    old.parent.mkdir(parents=True)
    Image.new("RGB", (64, 32), "#116d43").save(old)
    prefs = module.native_config("settings.json")
    prefs.parent.mkdir(parents=True)
    legacy = prefs.with_name("appearance.json")
    legacy.write_text(json.dumps({"version": 2, "wallpaper": str(old), "theme": "dark"}))
    for path in (old, legacy):
        path.chmod(0o600)
    return module, prefs, old


@pytest.mark.parametrize("existing", [False, True])
def test_xfce_does_not_have_to_reselect_a_personal_background(owner, existing):
    m, prefs, old = owner
    legacy = prefs.with_name("appearance.json")
    preserved = (old.read_bytes(), legacy.read_bytes())
    data = {"dock": {"layout": "classic"}, "untouched": ["旧设置"]} if existing else {}
    if existing:
        prefs.write_text(json.dumps(data))
    assert m.migrate_previous_wallpaper()
    path = Path(m.native_appearance()["wallpaper"])
    assert path.parent == Path.home() / ".local/share/ming/wallpapers"
    assert path.stem == hashlib.sha256(path.read_bytes()).hexdigest()
    assert path.stat().st_mode & 0o777 == 0o600
    with Image.open(path) as image:
        assert image.getpixel((8, 3)) == (17, 109, 67)
    data["appearance"] = {"wallpaper": str(path)}
    assert json.loads(prefs.read_bytes()) == data
    assert (old.read_bytes(), legacy.read_bytes()) == preserved
    assert not m.migrate_previous_wallpaper()


@pytest.mark.parametrize("flat", [False, True])
def test_rc3_selection_overrides_legacy_and_keeps_layout(owner, flat):
    m, prefs, old = owner
    file = Path.home() / "另选图片.jpg"
    Image.new("RGB", (81, 14), "#325a9a").save(file)
    file.chmod(0o600)
    config = {"appearance": {"wallpaper_fit": "center"}, "dock": {"pinned": ["notes"]}}
    if flat:
        config["appearance.wallpaper"] = str(file)
    else:
        config["appearance"]["wallpaper"] = str(file)
    prefs.write_text(json.dumps(config))
    assert m.migrate_previous_wallpaper()
    file.rename(Path.home() / "detached.jpg")
    result = json.loads(prefs.read_text())
    assert m.native_appearance()["wallpaper_fit"] == "center"
    assert result["dock"] == config["dock"] and "appearance.wallpaper" not in result
    with Image.open(result["appearance"]["wallpaper"]) as image:
        assert image.size == (81, 14)
    assert not m.migrate_previous_wallpaper()


@pytest.mark.parametrize("kind", ["official", "offline", "unsafe-link", "invalid", "wrong-root", "root"])
def test_unavailable_or_unsafe_source_never_overwrites(owner, monkeypatch, kind):
    m, prefs, old = owner
    if kind == "root":
        monkeypatch.setattr(m.os, "geteuid", lambda: 0)
    elif kind == "unsafe-link":
        other = old.with_name("other.png")
        old.rename(other)
        old.symlink_to(other)
    elif kind == "invalid":
        old.write_bytes(b"incomplete")
    elif kind == "wrong-root":
        prefs.with_name("appearance.json").write_text(json.dumps({"version": 2, "wallpaper": "/tmp/custom-wallpaper.png"}))
    elif kind == "official":
        prefs.write_text(json.dumps({"appearance": {"wallpaper": "/usr/share/backgrounds/ming/terrace.png"}}))
    elif kind == "offline":
        prefs.write_text(json.dumps({"appearance.wallpaper": str(Path.home() / "missing.png")}))
    before = prefs.read_bytes() if prefs.exists() else None
    if kind in ("offline", "invalid"):
        with pytest.raises((OSError, ValueError)):
            m.migrate_previous_wallpaper()
    else:
        assert not m.migrate_previous_wallpaper()
    assert (prefs.read_bytes() if prefs.exists() else None) == before


def test_concurrent_user_choice_wins(owner, monkeypatch):
    m, prefs, old = owner
    real = m.save_preference
    newer = "/usr/share/backgrounds/ming/evening-silk.png"

    def racing_write(*args, **kwargs):
        real(prefs, "appearance.wallpaper", newer)
        return real(*args, **kwargs)

    monkeypatch.setattr(m, "save_preference", racing_write)
    with pytest.raises(ValueError, match="设置已变更"):
        m.migrate_previous_wallpaper()
    assert m.native_appearance()["wallpaper"] == newer
