"""Opt-in city-level weather and private last-observation cache."""
import json
import math
import time

MAX_SNAPSHOT = 16 * 1024
STALE_SECONDS = 3 * 3600


def read_snapshot(path, now=None):
    now = time.time() if now is None else now
    with path.open("rb") as handle:
        payload = handle.read(MAX_SNAPSHOT + 1)
    if len(payload) > MAX_SNAPSHOT:
        raise ValueError("天气快照过大")
    raw = json.loads(payload)
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ValueError("不支持的天气快照格式")
    city = clean_text(raw.get("city"), 26)
    conditions = clean_text(raw.get("conditions"), 32)
    source = clean_text(raw.get("source"), 80)
    temp = raw.get("temperature_c")
    stamp = raw.get("observed_at")
    if (not valid_number(temp) or not -120 < temp < 100
            or not valid_number(stamp) or not 0 <= stamp <= now + 300
            or not (city and conditions and source)):
        raise ValueError("地点、天气、来源或观测时间无效")
    return {"version": 1, "city": city, "temperature_c": temp, "conditions": conditions,
            "source": source, "observed_at": stamp}


def valid_number(value):
    return type(value) in (float, int) and -1e15 < value < 1e15 and math.isfinite(value)


def clean_text(value, limit):
    if not isinstance(value, str) or not (1 <= len(value) <= limit):
        return None
    if any(not char.isprintable() for char in value):
        return None
    return value.strip()


def weather_text(snapshot, now=None, status="", cached=False, temperature_first=False):
    now = time.time() if now is None else now
    if not snapshot:
        return status or "启用联网天气"
    old = now - snapshot["observed_at"] >= STALE_SECONDS
    temp = round(snapshot["temperature_c"])
    city, conditions = snapshot["city"], snapshot["conditions"]
    result = (f"{temp}°C · {city} · {conditions}" if temperature_first
              else f"{city} · {temp}°C · {conditions}")
    return ("已过时 · " if old else "缓存 · " if cached else "") + result

# Public machine-to-machine aviation observations. Never send the raw fix,
# account identifiers, Wi-Fi lists, or cookies. No external geocoder.
ENDPOINT = "https://aviationweather.gov/api/site/metar"
SOURCE = "aviationweather.gov · METAR 地面观测"
MAX_REPLY = 256 * 1024
POLL_SECONDS = 60 * 60
RETRY_SECONDS = 20 * 60
STATION_LIMIT_KM = 140
CITIES = {
    "北京": (40, 116.5), "上海": (31, 121.5), "广州": (23, 113.5),
    "深圳": (22.5, 114), "杭州": (30.5, 120), "南京": (32, 119),
    "成都": (30.5, 104), "重庆": (29.5, 106.5), "武汉": (30.5, 114.5),
    "西安": (34.5, 109), "香港": (22.5, 114), "台北": (25, 121.5),
    "新加坡": (1.5, 104), "河内": (21, 106), "胡志明市": (11, 106.5),
}
PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
LOCATION = "org.freedesktop.portal.Location"


def valid_point(lat, lon):
    return (valid_number(lat) and valid_number(lon)
            and -90 <= lat <= 90 and -180 <= lon <= 180)


def coarse_point(lat, lon):
    if not valid_point(lat, lon):
        raise ValueError("定位无效")
    return round(lat * 2) / 2, round(lon * 2) / 2


def query_url(point):
    import urllib.parse

    lat, lon = coarse_point(*point)
    # One small query. The API uses latitude, longitude, latitude, longitude.
    bounds = (max(-90, lat - 1.5), max(-180, lon - 2),
              min(90, lat + 1.5), min(180, lon + 2))
    return ENDPOINT + "?" + urllib.parse.urlencode({
        "format": "json", "bbox": ",".join(format(n, ".1f") for n in bounds)
    })


def distance_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, a + b)
    d = math.sin((lat2 - lat1) / 2)**2 + (
        math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2)**2)
    return 12742 * math.asin(math.sqrt(min(1, d)))


def conditions_text(row):
    code = row.get("wxString")
    code = code if isinstance(code, str) else ""
    for token, name in (
        ("TS", "雷暴"), ("FZRA", "冻雨"), ("GR", "冰雹"), ("SN", "雪"),
        ("RA", "雨"), ("DZ", "毛毛雨"), ("FG", "雾"), ("BR", "薄雾"),
        ("HZ", "霾"), ("DU", "浮尘"), ("FU", "烟"),
    ):
        if any(token in part for part in code.split()):
            return name
    cover = row.get("cover")
    if not isinstance(cover, str):
        cover = ""
    if not cover and isinstance(row.get("clouds"), list):
        layers = {"SKC": 0, "CLR": 0, "FEW": 1, "SCT": 2, "BKN": 3, "OVC": 4, "VV": 5}
        cover = max((c["cover"] for c in row["clouds"]
                     if isinstance(c, dict) and isinstance(c.get("cover"), str)
                     and c["cover"] in layers), default="", key=lambda item: layers.get(item, -1))
    return {"CLR": "晴", "SKC": "晴", "CAVOK": "晴间少云", "FEW": "少云",
            "SCT": "多云", "BKN": "多云", "OVC": "阴", "VV": "低能见度"}.get(cover, "天气状况未报告")


def select_station(rows, point, city=None, now=None):
    import re

    now = time.time() if now is None else now
    if not isinstance(rows, list):
        raise ValueError("天气响应无效")
    candidates = []
    for row in rows[:400]:
        if not isinstance(row, dict):
            continue
        station = row.get("icaoId")
        lat, lon, temp, stamp = (row.get(key) for key in ("lat", "lon", "temp", "obsTime"))
        if (not isinstance(station, str) or not re.fullmatch("[A-Z0-9]{4}", station)
                or not valid_point(lat, lon) or not valid_number(temp) or not -120 < temp < 100
                or not valid_number(stamp) or not now - 86400 <= stamp <= now + 300):
            continue
        distance = distance_km(point, (lat, lon))
        if distance <= STATION_LIMIT_KM:
            candidates.append((stamp < now - STALE_SECONDS, distance, -stamp, station, row))
    if not candidates:
        return None
    _, _, _, station, row = min(candidates, key=lambda item: item[:4])
    return {"version": 1, "city": city or f"附近观测站 {station}",
            "temperature_c": row["temp"], "conditions": conditions_text(row),
            "source": SOURCE + " " + station, "observed_at": row["obsTime"]}


def fetch_observation(point, city=None):
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    req = urllib.request.Request(query_url(point), headers={
        "User-Agent": "MingOS-DesktopWeather/1.0 (github.com/bzm2008/ming-os)",
        "Accept": "application/json", "Accept-Encoding": "identity",
    })
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=8) as response:
        if response.status == 204:
            return None
        if response.headers.get_content_type() != "application/json":
            raise ValueError("天气响应不是 JSON")
        payload = response.read(MAX_REPLY + 1)
    if len(payload) > MAX_REPLY:
        raise ValueError("天气响应过大")
    return select_station(json.loads(payload), point, city)


def save_json(path, value):
    from pathlib import Path
    import os
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, raw_path = tempfile.mkstemp(dir=path.parent, prefix=".weather-")
    tmp = Path(raw_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, allow_nan=False)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def load_preferences(path):
    try:
        with path.open("rb") as handle:
            data = json.loads(handle.read(1024))
        if not isinstance(data, dict):
            return "off", None
        mode, city = data.get("mode"), data.get("city")
        if mode == "auto":
            return mode, None
        if mode == "city" and isinstance(city, str) and city in CITIES:
            return mode, city
    except (ValueError, OSError):
        pass
    return "off", None


class DesktopLocation:
    """One session-bus Location portal session; all callbacks on the GTK loop."""

    def __init__(self, on_point, on_error):
        from gi.repository import Gio, GLib

        self.Gio, self.GLib = Gio, GLib
        self.on_point, self.on_error = on_point, on_error
        self.bus = None
        self.session = self.request = None
        self.subs = []
        self.ended = False
        self.wait_id = None
        self.authorized = False
        self.pending = None

    def start(self, parent):
        Gio, GLib = self.Gio, self.GLib
        self.parent = parent
        self.wait_id = GLib.timeout_add_seconds(45, self.timeout)
        Gio.bus_get(Gio.BusType.SESSION, None, self.connected)

    def connected(self, _source, result):
        import uuid

        if self.ended:
            return
        Gio, GLib = self.Gio, self.GLib
        try:
            self.bus = Gio.bus_get_finish(result)
            self.bus.call(PORTAL, PORTAL_PATH, LOCATION, "CreateSession",
                          GLib.Variant("(a{sv})", ({
                              "session_handle_token": GLib.Variant("s", "ming_" + uuid.uuid4().hex),
                              "accuracy": GLib.Variant("u", 2),
                              "distance-threshold": GLib.Variant("u", 25000),
                              "time-threshold": GLib.Variant("u", 900),
                          },)), GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE,
                          3000, None, self.created)
        except GLib.Error:
            self.fail("系统定位暂不可用")

    def created(self, bus, result):
        import uuid

        Gio, GLib = self.Gio, self.GLib
        try:
            session, = bus.call_finish(result).unpack()
            if self.ended:
                bus.call(PORTAL, session, "org.freedesktop.portal.Session", "Close", None,
                         None, Gio.DBusCallFlags.NONE, 3000, None, None)
                return
            self.session = session
            prefix = bus.get_unique_name().lstrip(":").replace(".", "_")
            if not self.session.startswith("/org/freedesktop/portal/desktop/session/"):
                raise ValueError("无效的定位会话")
            token = "ming_" + uuid.uuid4().hex
            self.request = f"{PORTAL_PATH}/request/{prefix}/{token}"
            self.subs.extend([
                self.subscribe("org.freedesktop.portal.Request", "Response", self.request, self.response),
                self.subscribe("org.freedesktop.portal.Session", "Closed", self.session, self.revoked),
                self.subscribe(LOCATION, "LocationUpdated", PORTAL_PATH, self.updated),
            ])
            self.bus.call(PORTAL, PORTAL_PATH, LOCATION, "Start",
                          GLib.Variant("(osa{sv})", (
                              self.session, self.parent, {"handle_token": GLib.Variant("s", token)},
                          )), GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE, 5000,
                          None, self.started)
        except GLib.Error as error:
            code = Gio.DBusError.get_remote_error(error)
            if code == "org.freedesktop.portal.Error.NotAllowed":
                self.fail("系统未允许定位，可改用固定城市")
            else:
                self.fail("系统定位暂不可用")
        except ValueError:
            self.fail("系统定位暂不可用")

    def subscribe(self, interface, signal, path, callback):
        return self.bus.signal_subscribe(PORTAL, interface, signal, path, None,
                                         self.Gio.DBusSignalFlags.NONE, callback)

    def started(self, bus, result):
        if self.ended:
            return
        try:
            returned, = bus.call_finish(result).unpack()
            if self.request and returned != self.request:
                self.fail("系统定位暂不可用")
        except self.GLib.Error:
            self.fail("系统定位暂不可用")

    def response(self, _bus, _sender, _obj, _iface, _sig, params):
        if self.ended:
            return
        code, _ = params.unpack()
        self.request = None
        # XDG Request: 1 is cancelled; 2 covers both backend failures and
        # other endings, so it cannot prove that anybody refused permission.
        if code == 1:
            self.fail("系统定位请求已取消")
            return
        if code != 0:
            self.fail("系统定位暂不可用")
            return
        self.authorized = True
        if self.pending:
            self.deliver(self.pending)
            self.pending = None

    def updated(self, _bus, _sender, _obj, _iface, _sig, params):
        if self.ended:
            return
        handle, props = params.unpack()
        if handle != self.session:
            return
        lat, lon = props.get("Latitude"), props.get("Longitude")
        accuracy = props.get("Accuracy")
        if not valid_point(lat, lon) or not valid_number(accuracy) or not 0 <= accuracy <= 100000:
            return
        point = coarse_point(lat, lon)
        if not self.authorized:
            self.pending = point
            return
        self.deliver(point)

    def deliver(self, point):
        if self.wait_id:
            self.GLib.source_remove(self.wait_id)
            self.wait_id = None
        self.on_point(point)

    def revoked(self, *_):
        self.fail("系统定位已停止")

    def timeout(self):
        self.wait_id = None
        self.fail("暂未获取到位置")
        return False

    def fail(self, message):
        if not self.ended:
            self.close()
            self.on_error(message)

    def close(self):
        self.ended = True
        if self.wait_id:
            self.GLib.source_remove(self.wait_id)
            self.wait_id = None
        if self.bus:
            for sub in self.subs:
                self.bus.signal_unsubscribe(sub)
            self.subs.clear()
            for path, iface in ((self.request, "org.freedesktop.portal.Request"),
                                (self.session, "org.freedesktop.portal.Session")):
                if path:
                    self.bus.call(PORTAL, path, iface, "Close", None, None,
                                  self.Gio.DBusCallFlags.NONE, 3000, None, None)
        self.request = self.session = None
