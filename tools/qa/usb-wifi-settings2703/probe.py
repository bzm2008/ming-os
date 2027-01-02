import importlib.util
import json
import hashlib
import os
import tempfile
import re
import socket
import sys
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, Gdk, GLib, Gio

assert Path("/.dockerenv").exists()
assert [name for _, name in socket.if_nameindex()] == ["lo"]
assert re.search(r"^CapEff:\s+0+$", Path("/proc/self/status").read_text(), re.M)

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

sys.path.insert(0, "/lab/assets")
settings = load("ming_settings", "/lab/assets/ming-settings.py")
device = load("ming_device", "/lab/assets/ming-device-control.py")
Adw.init()
app = Adw.Application(application_id="org.ming.UsbSettingsLab", flags=Gio.ApplicationFlags.NON_UNIQUE)
assert app.register()
fixture = {"usb": "Bus 001 Device 006: ID a69c:5721 aicsemi Aic MSC\n"
                  "Bus 002 Device 003: ID 1234:5678 Ordinary USB SecretSerial",
           "pci": "", "nm": ""}
trace = []
def runner(args, *a, **kw):
    args = list(args)
    if len(args)>=2 and args[0]=="env" and args[1].startswith("LC_ALL="):
        args = args[2:]
    trace.append(args)
    cmd = args[0]
    if cmd == "nmcli":
        return (0, fixture["nm"], "")
    if cmd == "lsusb":
        return (0, fixture["usb"] if "-t" not in args else
                "/:  Bus 001.Port 001: Dev 001, Class=root_hub, Driver=xhci_hcd/4p, 480M\n"
                "    |__ Port 003: Dev 006, If 0, Class=Mass Storage, Driver=usb-storage, 480M", "")
    if cmd == "lspci":
        return (0, fixture["pci"], "")
    return (0, "", "")
settings.load_device_control = lambda: SimpleNamespace(DeviceController=lambda: device.DeviceController(runner=runner))
settings.run = lambda args, **kw: (0, "enabled", "") if "radio" in args else (1, "", "fixture")
settings.wifi_hardware_fingerprint = lambda: ("usb",)
settings.bluetooth_hardware_fingerprint = lambda: ("bluetooth",)
device.current_wifi_usb_aliases = lambda: {}
errors=[]
def exception(t,v,tb):
    traceback.print_exception(t,v,tb)
    errors.append(str(v))
sys.excepthook = exception

class Lab(settings.MingSettings):
    def __init__(self):
        Adw.ApplicationWindow.__init__(self, application=app, title="Ming 设置")
        self.set_default_size(850, 700)
        self.native_shell = False
        self.radio_session = settings.GenerationState()
        self.wifi_probe_state = settings.GenerationState()
        self.wifi_toggle_busy = False
        self.wifi_editor = None
        self.wifi_connect_busy = False
        self.toasts = []
        self.set_content(self.build_network())
    def watch_radio_sleep(self):
        pass
    def poll_radio_hotplug(self):
        return True
    def refresh_ethernet_status(self, **kwargs):
        return False
    def refresh_bluetooth_status(self, **kwargs):
        return False
    def refresh_time_sync_status(self, **kwargs):
        return False
    def toast(self, text, severity=None):
        self.toasts.append((text,severity))

def pump(ms=350):
    loop=GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()
    assert not errors, errors

def dialog():
    tops=Gtk.Window.get_toplevels()
    dialogs=[tops.get_item(i) for i in range(tops.get_n_items())
             if isinstance(tops.get_item(i), Adw.MessageDialog) and tops.get_item(i).get_visible()]
    assert len(dialogs)==1, dialogs
    return dialogs[0]

def clipboard():
    values=[]
    clip=Gdk.Display.get_default().get_clipboard()
    def done(source, result):
        values.append(source.read_text_finish(result))
    clip.read_text_async(None,done)
    pump()
    assert len(values)==1, values
    return values[0]

win=Lab()
win.present()
for _ in range(20):
    pump(100)
    if win.wifi_diagnostic.get("state")=="usb_storage_mode":
        break
assert win.wifi_diagnostic["state"]=="usb_storage_mode", win.wifi_diagnostic
assert win.wifi_scan_btn.get_label()=="查看兼容说明"
assert win.wifi_scan_btn.get_sensitive()
assert not win.wifi_repair_btn.get_visible()
assert not win.wifi_usb_help_btn.get_visible()
assert not win.wifi_switch.get_sensitive()
win.wifi_scan_btn.emit("clicked")
pump()
d=dialog()
assert "USB 无线网卡兼容说明"==d.get_heading()
assert "a69c:5721" in d.get_body() and "水星 UX3" in d.get_body()
d.response("copy")
pump()
if d.get_visible():
    d.close()
    pump()
clip=clipboard()
assert "a69c:5721" in clip and "未建立" in clip
assert "1234:5678" not in clip and "SecretSerial" not in clip
assert win.toasts[-1][0]=="已复制 USB 无线诊断"
# Unknown files, FIFO, symlink, device file and directory are rejected by
# actual Linux O_PATH logic. A synthetic hash record exercises success while
# vendor files themselves are never uploaded.
with tempfile.TemporaryDirectory() as temp:
    path=Path(temp)/"sample.zip"
    contents=b"synthetic fixture only"
    path.write_bytes(contents)
    original=settings.UX3_OFFICIAL_LOCAL_FILES.copy()
    assert not settings.identify_local_ux3_driver(str(path))["identified"]
    settings.UX3_OFFICIAL_LOCAL_FILES[(len(contents),hashlib.sha256(contents).hexdigest())]="fixture only"
    assert settings.identify_local_ux3_driver(str(path))["identified"]
    assert not settings.identify_local_ux3_driver(str(path))["installation_enabled"]
    (Path(temp)/"link.zip").symlink_to(path)
    os.mkfifo(Path(temp)/"fifo.zip")
    for invalid in (Path(temp)/"link.zip", Path(temp)/"fifo.zip", Path(temp),Path("/dev/null")):
        assert not settings.identify_local_ux3_driver(str(invalid))["identified"]
    actual_factory=Gtk.FileChooserNative.new
    captured=[]
    def capture(*args):
        obj=actual_factory(*args)
        captured.append(obj)
        return obj
    Gtk.FileChooserNative.new=staticmethod(capture)
    try:
        win.wifi_scan_btn.emit("clicked")
        pump()
        d=dialog()
        assert d.get_response_label("identify") == "检查本地官方驱动包"
        d.response("identify")
        pump()
        assert len(captured)==1
        chooser=captured[0]
        chooser.set_file(Gio.File.new_for_path(str(path)))
        pump(500)
        chooser.emit("response", Gtk.ResponseType.ACCEPT)
        for _ in range(20):
            pump(100)
            if "已识别" in win.toasts[-1][0]:
                break
        assert "fixture only" in win.toasts[-1][0] and "尚不能安装" in win.toasts[-1][0], win.toasts
        if d.get_visible():
            d.close()
            pump()
    finally:
        Gtk.FileChooserNative.new=actual_factory
        settings.UX3_OFFICIAL_LOCAL_FILES=original

assert all(not any(s in " ".join(call) for s in ("eject", "usb_modeswitch", "modprobe", "pkexec")) for call in trace)
fixture["pci"] = "03:00.0 Network controller: Broadcom Inc. BCM43228 [14e4:4359]\n\tKernel driver in use: bcma-pci-bridge"
win.on_wifi_status_refresh(None)
for _ in range(10):
    pump(100)
    if win.wifi_diagnostic.get("action")=="show_b43_help":
        break
assert win.wifi_diagnostic["action"]=="show_b43_help"
assert "a69c:5721" in win.wifi_diagnostic_row.get_subtitle()
assert win.wifi_usb_help_btn.get_visible()
win.wifi_scan_btn.emit("clicked")
pump()
d=dialog()
assert d.get_heading()=="Broadcom 无线兼容说明"
d.response("cancel")
pump()
if d.get_visible():
    d.close()
    pump()
win.wifi_usb_help_btn.emit("clicked")
pump()
d=dialog()
assert d.get_heading()=="USB 无线网卡兼容说明"
d.response("cancel")
pump()
if d.get_visible():
    d.close()
    pump()
print(json.dumps({"settings_actual_gtk":True,"network_page":True,"compatibility_dialog":True,
                  "clipboard_sanitized":True,"local_file_checked_without_install":True,"b43_independent":True,"no_privileged_commands":True,
                  "synthetic_device_inputs":True,"physical_radio_tested":False,
                  "source_kernel":win.wifi_diagnostic.get("kernel_release")},ensure_ascii=False))
win.destroy()
