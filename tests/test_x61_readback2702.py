"""Reference alias matching is metadata only, never an activation or physical verdict."""
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[1]
SCOPE = runpy.run_path(str(ROOT / "tools/iso27/x61_readback.py"))


def test_model_anchors_are_specific():
    match = SCOPE["match"]
    card = "pci:v00008086d00004229sv*sd*bc*sc*i*"
    radio = card.replace("4229", "4230")
    lan = card.replace("4229", "1049")
    gfx = card.replace("4229", "2A02")
    codec = "hdaudio:v11D41984r*a01*"
    samples = [card,radio,lan,gfx,codec,card.replace("8086","1234"),codec.replace("1984","1983")]
    assert match("i915", samples) == [gfx]
    assert match("iwl4965", samples) == [card,radio]
    assert match("e1000e", samples) == [lan]
    assert match("snd_hda_codec_analog", samples) == [codec]
    assert not match("snd_hda_intel", samples)


def test_missing_modules_are_not_passes(monkeypatch):
    monkeypatch.setitem(SCOPE["module"].__globals__, "info", lambda *args: [])
    assert not SCOPE["module"]("example", "iwlegacy")["present"]


def test_image_only_reader_is_not_part_of_the_installed_product():
    src = (ROOT / "tools/iso27/package-check").read_text()
    assert 'chroot "$root" /usr/bin/python3 -IB - < tools/iso27/x61_readback.py > /out/x61-readback.json' in src
    assert SCOPE["FW"] == "iwlwifi-4965-2.ucode"
    assert not any(op in (ROOT / "tools/iso27/x61_readback.py").read_text()
                   for op in ("modprobe", "insmod", "lspci", "lsusb", "systemctl", "/sys/"))
