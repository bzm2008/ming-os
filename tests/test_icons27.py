"""Offline checks for the approved Qinglan vectors and their package copies."""
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


icons = load("icons27", "tools/qa/icons27.py")
store = load("icons27_store", "assets/ming-store.py")


def test_approved_second_draft_and_all_package_sources():
    hashes = icons.inspect()
    assert len(hashes) == 10
    # Hash of the name -> SHA256 map exported from the approved icons.js.
    assert hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest() == (
        "37e5898bb73f747976bc897c0bc657ddcb8df270e755a1c724d926828f6a6e82")
    assert icons.SIZES == (16, 24, 32, 48, 96)
    inputs = (ROOT / "tools/iso27-apps/inputs.list").read_text().splitlines()
    assert "apps/papyrus/papyrus-workbench.svg" in inputs


@pytest.mark.parametrize("package,theme", [
    ("ming-browser", "ming-browser"),
    ("ming-recorder", "ming-recorder"),
    ("ming-calculator", "ming-calculator"),
    ("ming-photos", "ming-photos"),
    ("ming-papyrus-workbench", "papyrus-workbench"),
    ("papyrus", "papyrus-workbench"),
])
def test_store_and_launcher_identity(package, theme):
    assert store.app_icon_name({"app_id": package}) == theme
    assert store.app_icon_name({"package_name": package}) == theme
    desktop, = (ROOT / "apps").glob(f"*/{theme}.desktop")
    assert f"Icon={theme}" in desktop.read_text().splitlines()
    if package in store.MING_APP_ICONS:
        art_name = store.MING_APP_ICONS[package][1]
        assert (store.STORE_ART / (art_name + ".svg")).read_bytes() == (
            desktop.parent / ("icons/" if package == "ming-browser" else "") / (theme + ".svg")
        ).read_bytes()


def test_browser_icon_swap_preserves_browser_and_assistant_roles():
    browser = ROOT / "apps/ming-browser"
    launcher = (browser / "ming-browser.desktop").read_text().splitlines()
    assert "Exec=firefox-esr --class ming-browser %U" in launcher
    assert "StartupWMClass=ming-browser" in launcher
    start = (browser / "extension/start/index.html").read_text()
    assert 'href="mark.svg" type="image/svg+xml"' in start
    assert 'src="mark.svg"' in start and 'src="../icons/ruoheng-assistant.png"' in start
    assert "ruoheng-browser.png" not in start


def test_store_third_party_fallbacks_do_not_use_ming_logos():
    for app in ("firefox-esr", "libreoffice", "inkscape", "obs-studio", "ming-tea"):
        assert app not in store.MING_APP_ICONS
        fallback = store.STORE_COPY[app][0]
        assert fallback not in icons.STORE_NAMES.values()
    assert store.app_icon_name({"app_id": "vlc"}) == "vlc"


def test_stale_theme_or_wrong_launcher_fails_readback(tmp_path):
    def place(relative, source):
        dest = tmp_path / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / source, dest)

    for key, (name, _) in icons.ICONS.items():
        filename = f"app-{key}.svg"
        original = icons.ART / filename
        place("usr/lib/ming-os/ming_shell/art27/" + filename, original)
        place(icons.HICOLOR / (name + ".svg"), original)
        if key != "bin":
            entry = tmp_path / "usr/share/applications" / (name + ".desktop")
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text(f"[Desktop Entry]\nIcon={name}\n")
        if key in icons.STORE_NAMES:
            path = icons.STORE_NAMES[key] + ".svg"
            place("usr/local/lib/ming-os/ming-store-art27/" + path, icons.STORE / path)
    place(icons.HICOLOR / "ruoheng-browser.svg", "apps/ming-browser/icons/ming-browser.svg")
    place("usr/share/ming-os/homepage/mark.svg", "apps/ming-browser/extension/start/mark.svg")
    for page in ("ming-tools/ming-photos.svg", "ming-recorder/ming-recorder.svg"):
        place("usr/local/lib/ming-os/" + page, "apps/" + page)
    assert icons.inspect(root=tmp_path) == icons.inspect()
    entry = tmp_path / "usr/share/applications/ming-browser.desktop"
    entry.write_text("Icon=firefox-esr\n")
    with pytest.raises(ValueError, match="wrong icon"):
        icons.inspect(root=tmp_path)
    place("usr/share/applications/ming-browser.desktop", "apps/ming-browser/ming-browser.desktop")
    place(icons.HICOLOR / "ming-store.svg", icons.ART / "app-world.svg")
    with pytest.raises(ValueError, match="inconsistent icon"):
        icons.inspect(root=tmp_path)
