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
    cli.add_argument("--expect-system-off", action="store_true")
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
            "系统未允许定位，可改用固定城市": "system_location_off",
            "系统定位请求已取消": "cancelled",
            "暂未获取到位置": "no_fix",
            "系统定位已停止": "stopped",
        }.get(message, "unknown")
        loop.quit()

    class DiagnosedLocation(weather.DesktopLocation):
        class InspectConnection:
            def __init__(self, bus, stage):
                self.bus = bus
                self.stage = stage

            def __getattr__(self, name):
                return getattr(self.bus, name)

            def call_finish(self, result):
                try:
                    return self.bus.call_finish(result)
                except GLib.Error as error:
                    name = Gio.DBusError.get_remote_error(error)
                    allowed = {
                        "org.freedesktop.DBus.Error.UnknownMethod": "unknown_method",
                        "org.freedesktop.DBus.Error.ServiceUnknown": "service_unknown",
                        "org.freedesktop.DBus.Error.AccessDenied": "access_denied",
                        "org.freedesktop.portal.Error.NotAllowed": "not_allowed",
                        "org.freedesktop.portal.Error.InvalidArgument": "invalid_argument",
                    }
                    events[self.stage] = allowed.get(name, "other_bus_error")
                    raise

        def created(self, bus, result):
            super().created(self.InspectConnection(bus, "create_session_error"), result)

        def started(self, bus, result):
            super().started(self.InspectConnection(bus, "start_call_error"), result)

        def response(self, *args):
            code, _ = args[-1].unpack()
            events["start_response"] = code if code in (0, 1, 2) else "other"
            super().response(*args)

    location = DiagnosedLocation(got_point, got_error)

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
    native_owners = events.get("portal_owner") and events.get("geoclue_owner")
    if args.expect_system_off:
        return 0 if (native_owners and events.get("error") == "system_location_off"
                     and events.get("create_session_error") == "not_allowed"
                     and "public_fixture_match" not in events) else 1
    return 0 if all(events.get(key) for key in
                    ("public_fixture_match", "portal_owner", "geoclue_owner")) and "error" not in events else 1


if __name__ == "__main__":
    sys.exit(main())
