"""Check shipped .desktop and artwork sources without requiring a VM or GTK."""
from pathlib import Path
import hashlib
import xml.etree.ElementTree as ET

from tools.qa import entrypoints27 as qa


ROOT = Path(__file__).resolve().parents[1]
ART = ROOT / "desktop/shell/ming_shell/art27"


def test_desktop_icon_ids_are_unique_for_real_apps():
    images = {
        "ming-ime": ROOT / "assets/ming-ime27/ming-ime.svg",
        "ming-tea": ROOT / "apps/ming-agent/app-chat/assets/ming-tea-icon.png",
        "ming-feedback": ART / "ming-feedback.svg",
    }
    for key in ("settings", "files", "terminal", "store"):
        images["ming-" + key] = ART / ("app-" + key + ".svg")
    for desktop in (ROOT / "apps").rglob("*.desktop"):
        if desktop.stem not in qa.APPLICATIONS:
            continue
        entry = qa.entry_at(desktop)
        assert entry["Icon"] == desktop.stem
        assert entry["Categories"] and entry["Exec"] and not entry.getboolean("NoDisplay", False)
        images[desktop.stem] = desktop.parent / ("icons" if desktop.stem == "ming-browser" else "") / (
            desktop.stem + ".svg")
    assert set(images) == set(qa.APPLICATIONS)
    assert len({hashlib.sha256(p.read_bytes()).digest() for p in images.values()}) == len(qa.APPLICATIONS)
    for path in images.values():
        if path.suffix == ".svg":
            assert ET.parse(path).getroot().tag == "{http://www.w3.org/2000/svg}svg"
    assert images["ming-tea"].read_bytes() == (ART / "tea.png").read_bytes()
    assert images["ming-music"].read_bytes() == (ROOT / "assets/ming-store-art27/app-music.svg").read_bytes()
