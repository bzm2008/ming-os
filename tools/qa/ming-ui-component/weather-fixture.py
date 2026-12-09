"""Isolated public-station fixture at the HTTPS boundary plus a private D-Bus portal."""
from email.message import Message
from pathlib import Path
import io
import json
import os
import runpy
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


if sys.argv[1] == "desktop":
    targets = Path.home() / "weather-requests"
    mode, desktop = sys.argv[2:4]

    class Response(io.BytesIO):
        status = 200
        headers = Message()
        headers["Content-Type"] = "application/json"

    class Opener:
        def open(self, request, timeout):
            url = urllib.parse.urlsplit(request.full_url)
            assert url.scheme == "https" and url.hostname == "aviationweather.gov"
            assert url.path == "/api/site/metar" and timeout == 8
            bbox = urllib.parse.parse_qs(url.query)["bbox"]
            assert bbox == ["38.5,114.5,41.5,118.5"]
            with targets.open("a", encoding="utf-8") as log:
                log.write("coarse_station_query\n")
            if mode == "offline":
                raise urllib.error.URLError("fixture offline")
            return Response(json.dumps([{"icaoId": "ZBAA", "temp": 18.1,
                                         "lat": 40.08, "lon": 116.6,
                                         "cover": "SCT", "obsTime": int(time.time())-120}]).encode())

    urllib.request.build_opener = lambda *args: Opener()
    sys.argv = [desktop]
    sys.path.insert(0, str(Path(desktop).parent))
    runpy.run_path(desktop, run_name="__main__")
    raise SystemExit(0)

from gi.repository import Gio, GLib

BASE = "/org/freedesktop/portal/desktop"
NAME = "org.freedesktop.portal.Desktop"
LOCATION = "org.freedesktop.portal.Location"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
status, = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                        "RequestName", GLib.Variant("(su)", (NAME, 4)),
                        GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NONE, 2000, None).unpack()
assert status == 1
info = Gio.DBusNodeInfo.new_for_xml("""
<node><interface name="org.freedesktop.portal.Location">
<method name="CreateSession"><arg type="a{sv}" direction="in"/><arg type="o" direction="out"/></method>
<method name="Start"><arg type="o" direction="in"/><arg type="s" direction="in"/><arg type="a{sv}" direction="in"/><arg type="o" direction="out"/></method>
<signal name="LocationUpdated"><arg type="o"/><arg type="a{sv}"/></signal>
</interface></node>
""")
session = None


def invoke(_connection, sender, _path, _interface, method, parameters, invocation):
    global session
    key = sender.lstrip(":").replace(".", "_")
    if method == "CreateSession":
        options, = parameters.unpack()
        assert options["accuracy"] == 2
        session = f"{BASE}/session/{key}/{options['session_handle_token']}"
        invocation.return_value(GLib.Variant("(o)", (session,)))
        return
    active_session, _parent, options = parameters.unpack()
    assert active_session == session
    request = f"{BASE}/request/{key}/{options['handle_token']}"
    invocation.return_value(GLib.Variant("(o)", (request,)))
    props = {"Latitude": GLib.Variant("d", 39.924239),
             "Longitude": GLib.Variant("d", 116.402144),
             "Accuracy": GLib.Variant("d", 7200.)}
    bus.emit_signal(sender, BASE, LOCATION, "LocationUpdated",
                    GLib.Variant("(oa{sv})", (session, props)))
    bus.emit_signal(sender, request, REQUEST, "Response",
                    GLib.Variant("(ua{sv})", (0, {})))


registration = bus.register_object(BASE, info.interfaces[0], invoke, None, None)
assert registration
(Path.home() / "weather-portal-ready").touch()
GLib.MainLoop().run()
