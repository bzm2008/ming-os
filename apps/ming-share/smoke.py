"""Native UI + real HTTPS on isolated loopback. Run via smoke.sh only."""
import http.client
import ipaddress
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys

source = Path(__file__).resolve().parent
installed = Path("/usr/local/lib/ming-os/ming-share")
sys.path.insert(0, str(installed if (installed / "ui.py").is_file() else source))
import ui
from ui import Adw, Gio, GLib
from ming_share import Network

failures = []


def fail(*error):
    sys.__excepthook__(*error)
    failures.append(str(error[1]))


def pump(milliseconds=180):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()
    assert not failures, failures


def shot(window, name):
    pump(475)
    assert window.get_mapped() and 500 < window.get_width() <= 1024 and 320 < window.get_height() <= 768
    assert window.body.get_width() > 450
    output = os.environ.get("MING_UI_EVIDENCE_DIR")
    if output:
        path = Path(output) / f"share-{name}.png"
        subprocess.run(["import", "-window", "root", str(path)], check=True, timeout=15)
        assert path.stat().st_size > 8000
        if name == "qr" and shutil.which("zbarimg"):
            code = subprocess.check_output(["zbarimg", "-q", "--raw", str(path)], timeout=10)
            assert code.strip() == window.host.url.encode("ascii"), "QR scan mismatch"


def post(host, route, secret, body=b"", key=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=host.certificate)
    client = http.client.HTTPSConnection(*host.server_address, context=ctx, timeout=5)
    try:
        headers = {"Origin": host.origin, "Authorization": "Bearer " + secret}
        if key:
            headers["X-Ming-File"] = key
        client.request("POST", "/" + route, body, headers)
        response = client.getresponse()
        assert response.status == 200, response.status
        data = response.read()
        return data if route == "download" else json.loads(data)
    finally:
        client.close()


def start(window):
    window.enable.emit("clicked")
    for _ in range(160):
        pump(100)
        if not window.starting:
            break
    assert window.host and window.host.server_address[0] == "127.0.0.1"
    return window.host


def main():
    assert len(sys.argv) == 2 and Path.home() == Path(sys.argv[1]) / "home"
    assert Path(sys.argv[1]).name.startswith("ming-share-test.")
    assert os.environ.get("GSETTINGS_BACKEND") == "memory"
    sys.excepthook = fail
    Adw.init()
    app = Adw.Application(application_id="os.ming.ShareLab", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    ui.style()
    fixture = Network("回环测试", ipaddress.ip_interface("127.0.0.1/32"))
    window = ui.Window(app, addresses=lambda: [fixture])
    window.present()
    pump(500)
    assert window.host is None
    shot(window, "home")
    host = start(window)
    shot(window, "qr")
    result = post(host, "pair", host.state.invite)
    secret = result["secret"]
    shot(window, "confirm")
    assert host.state.code == result["code"] and host.state.phase == "pending"
    window.approve_button.emit("clicked")
    assert post(host, "status", secret)["phase"] == "paired"
    shot(window, "connected")
    source, dest = Path.home() / "茶山 手记.txt", Path.home() / "手机 手记.txt"
    source.write_text("只发送这个合成文件。", encoding="utf-8")
    host.state.send(source)
    shot(window, "send")
    assert post(host, "download", secret, key=host.state.transfer.id) == source.read_bytes()
    body = "由回环测试生成。".encode("utf-8")
    meta = json.dumps({"name": "手机手记.txt", "size": len(body)}).encode()
    key = post(host, "offer", secret, meta)["id"]
    Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
    shot(window, "receive-dark")
    assert not dest.exists()
    host.state.accept(key, dest)
    post(host, "upload", secret, body, key)
    assert dest.read_bytes() == body
    window.stop_button.emit("clicked")
    pump(350)
    assert window.host is None and host.socket.fileno() == -1
    second = start(window)
    post(second, "pair", second.state.invite)
    pump(475)
    window.deny_button.emit("clicked")
    assert not second.state.active() and second.socket.fileno() == -1
    third = start(window)
    window.close()
    pump(300)
    assert not third.state.active() and third.socket.fileno() == -1
    print("MING_SHARE_OK loopback HTTPS, native approval, both directions, disconnect, refusal and close")


if __name__ == "__main__":
    main()
