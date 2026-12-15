import importlib.util
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

source = Path(__file__).resolve().parents[1] / "assets/ming-glance-weather.py"
spec = importlib.util.spec_from_file_location("weather", source)
weather = importlib.util.module_from_spec(spec)
spec.loader.exec_module(weather)

NOW = 1800000000


def row(station="ZBAA", lat=40.08, lon=116.6, age=1200, temp=2.4, **other):
    return dict(icaoId=station, lat=lat, lon=lon, obsTime=NOW-age, temp=temp, **other)


class WeatherNetworkTests(unittest.TestCase):
    def test_no_raw_fix_in_http_request(self):
        out = urlsplit(weather.query_url((39.924239, 116.402144)))
        self.assertEqual((out.scheme, out.netloc, out.path),
                         ("https", "aviationweather.gov", "/api/site/metar"))
        self.assertEqual(parse_qs(out.query), {"format": ["json"], "bbox": ["38.5,114.5,41.5,118.5"]})
        self.assertNotIn("39.924239", out.query)

    def test_nearest_fresh_valid_station(self):
        chosen = weather.select_station([
            row("ZBAD", age=weather.STALE_SECONDS+1), row("ZBTJ", 39.1, 117.35),
            row(temp=True), row(wxString="-RA BCFG"), row("ZSSS", 31.2, 121.3),
        ], (40.0, 116.5), now=NOW)
        self.assertEqual((chosen["city"], chosen["conditions"], chosen["temperature_c"]),
                         ("附近观测站 ZBAA", "雨", 2.4))
        self.assertNotIn("lat", chosen)
        self.assertNotIn("lon", chosen)
        self.assertEqual(weather.select_station([row("ZSSS", 31.2, 121.3)], (40., 116.5), now=NOW), None)

    def test_stale_age_and_worst_cloud_layer(self):
        seen = weather.select_station([row(age=16000, clouds=[{"cover": "FEW"}, {"cover": "BKN"}])],
                                      (40., 116.5), "北京", NOW)
        self.assertEqual(seen["conditions"], "多云")
        self.assertTrue(weather.weather_text(seen, now=NOW, cached=True).startswith("已过时 · "))
        self.assertTrue(weather.weather_text(seen, now=NOW-13000, cached=True).startswith("缓存 · "))

    def test_only_known_modes_and_private_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder) / "weather.json"
            self.assertEqual(weather.load_preferences(f), ("off", None))
            weather.save_json(f, {"mode": "city", "city": "北京"})
            self.assertEqual(weather.load_preferences(f), ("city", "北京"))
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
            weather.save_json(f, {"mode": "city", "city": []})
            self.assertEqual(weather.load_preferences(f), ("off", None))

    def test_successful_fetch_and_bounded_invalid_replies(self):
        from email.message import Message
        from unittest.mock import MagicMock

        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status = 200
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        response.read.return_value = json.dumps([row()]).encode()
        with patch("urllib.request.build_opener", return_value=opener), patch.object(weather.time, "time", return_value=NOW):
            self.assertEqual(weather.fetch_observation((40, 116.5), "北京")["city"], "北京")
            request, = opener.open.call_args.args
            self.assertIn("MingOS-DesktopWeather", request.headers["User-agent"])
            self.assertEqual(opener.open.call_args.kwargs, {"timeout": 8})
            response.read.return_value = b"x" * (weather.MAX_REPLY + 1)
            with self.assertRaises(ValueError):
                weather.fetch_observation((40, 116.5))
            response.status = 204
            self.assertIsNone(weather.fetch_observation((40, 116.5)))

    def test_location_event_is_gated_on_permission_and_session(self):
        try:
            from gi.repository import GLib
        except ImportError:
            self.skipTest("PyGObject not available in this interpreter")
        points, errors = [], []
        loc = weather.DesktopLocation(points.append, errors.append)
        loc.session = "/qa"
        props = {"Latitude": GLib.Variant("d", 39.912), "Longitude": GLib.Variant("d", 116.391),
                 "Accuracy": GLib.Variant("d", 2400)}
        loc.updated(None, None, None, None, None, GLib.Variant("(oa{sv})", ("/wrong", props)))
        self.assertIsNone(loc.pending)
        loc.updated(None, None, None, None, None, GLib.Variant("(oa{sv})", ("/qa", props)))
        self.assertEqual(loc.pending, (40.0, 116.5))
        self.assertEqual(points, [])
        loc.response(None, None, None, None, None, GLib.Variant("(ua{sv})", (0, {})))
        self.assertEqual(points, [(40.0, 116.5)])
        loc.revoked()
        self.assertTrue(loc.ended)
        self.assertEqual(errors, ["系统定位已停止"])


    def test_portal_unsuccessful_responses_do_not_claim_permission_denial(self):
        try:
            from gi.repository import GLib
        except ImportError:
            self.skipTest("PyGObject not available in this interpreter")
        for code, message in (
            (1, "系统定位请求已取消"),
            (2, "系统定位暂不可用"),
            (99, "系统定位暂不可用"),
        ):
            with self.subTest(code=code):
                points, errors = [], []
                loc = weather.DesktopLocation(points.append, errors.append)
                loc.pending = (40.0, 116.5)
                loc.response(None, None, None, None, None, GLib.Variant("(ua{sv})", (code, {})))
                self.assertEqual(errors, [message])
                self.assertFalse(loc.authorized)
                self.assertTrue(loc.ended)
                self.assertEqual(points, [])
                loc.response(None, None, None, None, None, GLib.Variant("(ua{sv})", (0, {})))
                self.assertEqual(points, [])

    def test_system_policy_denial_is_distinct_from_cancel_and_service_error(self):
        try:
            from gi.repository import Gio
        except ImportError:
            self.skipTest("PyGObject not available in this interpreter")

        class BusError:
            def __init__(self, name):
                self.name = name

            def call_finish(self, _result):
                raise Gio.DBusError.new_for_dbus_error(self.name, "fixture")

        for code, message in (
            ("org.freedesktop.portal.Error.NotAllowed", "系统未允许定位，可改用固定城市"),
            ("org.freedesktop.DBus.Error.ServiceUnknown", "系统定位暂不可用"),
        ):
            with self.subTest(code=code):
                points, errors = [], []
                loc = weather.DesktopLocation(points.append, errors.append)
                loc.created(BusError(code), None)
                self.assertEqual(errors, [message])
                self.assertEqual(points, [])
                self.assertTrue(loc.ended)

    def test_location_timeout_after_portal_acceptance_is_not_a_service_denial(self):
        try:
            from gi.repository import GLib
        except ImportError:
            self.skipTest("PyGObject not available in this interpreter")
        points, errors = [], []
        loc = weather.DesktopLocation(points.append, errors.append)
        loc.response(None, None, None, None, None, GLib.Variant("(ua{sv})", (0, {})))
        self.assertTrue(loc.authorized)
        self.assertFalse(loc.timeout())
        self.assertEqual(points, [])
        self.assertEqual(errors, ["暂未获取到位置"])
        self.assertTrue(loc.ended)


if __name__ == "__main__":
    unittest.main()
