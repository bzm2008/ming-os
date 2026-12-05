import hashlib
from pathlib import Path
import tempfile
import time
from app import Application, GLib

app = Application()
assert app.register(None)
app.activate()
window = app.get_active_window()

def settled(expected):
    context = GLib.MainContext.default()
    limit = time.monotonic() + 6
    while window.pending is not None:
        assert time.monotonic() < limit, "timeout"
        if context.pending():
            context.iteration(False)
        else:
            time.sleep(.01)
    assert expected in window.status.get_text(), window.status.get_text()

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    file = root / "铭 OS.iso"
    file.write_bytes(b"ming-os-test")
    exact = hashlib.sha256(file.read_bytes()).hexdigest()
    manifest = root / "SHA256SUMS"
    manifest.write_text(f"{exact} *{file.name}\n", encoding="utf-8")
    window.set_path("target", str(file))
    window.set_path("manifest", str(manifest))
    window.run_button.clicked()
    settled("校验通过")
    assert window.actual.get_text() == exact and window.copy_button.get_sensitive()
    window.entry.set_text("0" * 64)
    window.run_button.clicked()
    settled("不一致")
    window.entry.set_text("wrong")
    window.run_button.clicked()
    settled("无法完成")
    window.entry.set_text(exact)
    window.run_button.clicked()
    window.cancel_button.clicked()
    settled("已取消")
    assert window.actual.get_text() == "" and window.run_button.get_sensitive()
window.destroy()
print("GTK: manifest match, pasted mismatch, invalid hash, cancellation and reset passed.")
