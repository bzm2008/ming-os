#!/usr/bin/python3
"""Smoke test to run only in a disposable, offline Debian desktop fixture.

The guest must have a preconfigured GeoClue static fix for public Beijing,
other location sources disabled, and real distro portal and GeoClue packages
running on the guest session/system buses. Never run on a personal machine.
This probe never sends HTTP or emits raw location data.
"""
import argparse
import importlib.util
import json
import sys

from gi.repository import Gio, GLib


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("module", help="Candidate ming-glance-weather.py")
    cli.add_argument("--disposable-offline-static-fixture", action="store_true", required=True)
    args = cli.parse_args()
    spec = importlib.util.spec_from_file_location("weather", args.module)
    weather = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(weather)
    loop = GLib.MainLoop()
    events = {}

    def got_point(point):
        events["public_fixture_match"] = point == (40.0, 116.5)
        loop.quit()

    def got_error(message):
        events["error"] = {
            "系统定位暂不可用": "service_unavailable",
            "系统定位请求已取消": "cancelled",
            "暂未获取到位置": "no_fix",
            "系统定位已停止": "stopped",
        }.get(message, "unknown")
        loop.quit()

    location = weather.DesktopLocation(got_point, got_error)

    def watchdog():
        events["error"] = "watchdog"
        loop.quit()
        return GLib.SOURCE_REMOVE

    def has_owner(kind, name):
        bus = Gio.bus_get_sync(kind, None)
        out = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus",
                            "org.freedesktop.DBus", "NameHasOwner",
                            GLib.Variant("(s)", (name,)), GLib.VariantType("(b)"),
                            Gio.DBusCallFlags.NONE, 2000, None)
        return out.unpack()[0]

    guard = GLib.timeout_add_seconds(55, watchdog)
    try:
        location.start("")
        loop.run()
        events["portal_owner"] = has_owner(Gio.BusType.SESSION, weather.PORTAL)
        events["geoclue_owner"] = has_owner(Gio.BusType.SYSTEM, "org.freedesktop.GeoClue2")
    except GLib.Error:
        events["error"] = "native_bus_unavailable"
    finally:
        if events.get("error") != "watchdog":
            GLib.source_remove(guard)
        location.close()
    print("MING_QA_NATIVE_LOCATION " + json.dumps(events, sort_keys=True))
    return 0 if all(events.get(key) for key in
                    ("public_fixture_match", "portal_owner", "geoclue_owner")) and "error" not in events else 1


if __name__ == "__main__":
    sys.exit(main())
