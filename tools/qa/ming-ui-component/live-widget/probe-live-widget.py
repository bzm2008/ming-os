#!/usr/bin/python3
"""Exercise real Weather UI + Debian portal + a public observation in QA only."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from urllib.error import HTTPError, URLError

import pyatspi as atspi

ASSETS = Path("/candidate")
ROOT = Path(os.environ["XDG_CONFIG_HOME"]) / "ming-os"
PREFS = ROOT / "weather.json"
SNAPSHOT = ROOT / "weather-snapshot.json"
REMOTE_SOURCE = "aviationweather.gov · METAR 地面观测 "


def emit_diagnostic(**flags):
    """Only explicit phase booleans/codes, never location or snapshot data."""
    print("MING_QA_LIVE_WIDGET_DIAG " + json.dumps(flags, sort_keys=True), flush=True)


def rendered_state(label):
    for prefix, code in (
        ("正在获取大致位置", "locating"),
        ("正在更新附近天气", "fetching"),
        ("附近暂无观测数据", "no_observation"),
        ("天气暂时无法联网更新", "network_failure"),
        ("系统定位暂不可用", "location_unavailable"),
        ("系统未允许定位", "location_denied"),
        ("系统定位请求已取消", "location_cancelled"),
        ("暂未获取到位置", "location_no_fix"),
        ("系统定位已停止", "location_stopped"),
        ("启用联网天气", "inactive"),
        ("已过时", "stale"),
        ("缓存", "cached"),
        ("附近观测站", "station_label"),
    ):
        if label.startswith(prefix):
            return code
    return "other"


def wait(check, phase, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(.1)
    raise AssertionError(phase)


def nodes(parent):
    yield parent
    for node in parent:
        if node is not None:
            yield from nodes(node)


def matching(process, label, roles=(), prefix=False):
    matches = []
    for app in atspi.Registry.getDesktop(0):
        if not app or app.get_process_id() != process.pid:
            continue
        for node in nodes(app):
            n = node.name or ""
            if (node.getState().contains(atspi.STATE_SHOWING)
                    and (not roles or node.getRoleName() in roles)
                    and (n.startswith(label) if prefix else n == label)):
                matches.append(node)
    if len(matches) > 1:
        raise AssertionError("ambiguous UI control: " + label)
    return matches[0] if matches else None


def button(process, label, *, prefix=False):
    return matching(process, label, ("push button", "button"), prefix)


def click(node):
    r = node.queryComponent().getExtents(atspi.DESKTOP_COORDS)
    assert 0 <= r.x < r.x + r.width <= 1280
    assert 0 <= r.y < r.y + r.height <= 800
    subprocess.run(["xdotool", "mousemove", str(r.x + r.width//2), str(r.y + r.height//2),
                    "mousedown", "1", "sleep", ".12", "mouseup", "1"], check=True)


def weather_glyphs(recognized, station, temperature):
    normalized = unicodedata.normalize("NFKC", recognized).upper()
    normalized = normalized.translate(str.maketrans({"−": "-", "–": "-", "—": "-"}))
    station_visible = bool(re.search(r"(?<![A-Z0-9])" + re.escape(station) + r"(?![A-Z0-9])", normalized))
    # OCR sometimes drops the degree glyph. Still require the adjacent C
    # unit and the exact signed integer, not an unrelated clock value.
    matches = re.findall(r"(?<![A-Z0-9.+-])([+-]?[0-9]{1,3})\s*[°O]?\s*C(?![A-Z])", normalized)
    temperature_visible = any(int(value) == temperature for value in matches)
    return station_visible, temperature_visible


def visually_check_weather(process, label, record, *, narrow_stale=False):
    station = record["city"].removeprefix("附近观测站 ")
    assert re.fullmatch(r"[A-Z0-9]{4}", station)
    temperature = round(record["temperature_c"])
    stale_prefix = "已过时 · " if narrow_stale else ""
    expected_name = f"{label}：{stale_prefix}{record['city']} · {temperature}°C · {record['conditions']}"
    target = button(process, expected_name)
    assert target is not None, "speaker-visible observation changed during capture"
    rect = target.queryComponent().getExtents(atspi.DESKTOP_COORDS)
    width, height = (320, 480) if narrow_stale else (1280, 800)
    assert 0 <= rect.x < rect.x + rect.width <= width
    assert 0 <= rect.y < rect.y + rect.height <= height
    crop = f"{rect.width}x{rect.height}+{rect.x}+{rect.y}"
    with tempfile.TemporaryDirectory() as tmp:
        frame = Path(tmp) / "widget.png"
        enlarged = Path(tmp) / "enlarged.png"
        subprocess.run(["import", "-window", "root", str(frame)], check=True, timeout=15)
        subprocess.run(["convert", str(frame), "-crop", crop, "+repage", "-colorspace", "Gray",
                        "-resize", "350%", "-contrast-stretch", "1%x1%", str(enlarged)], check=True, timeout=15)
        station_visible, temperature_visible, stale_visible = False, False, False
        for mode in ("7", "6", "11"):
            candidate = subprocess.run(["tesseract", str(enlarged), "stdout", "--psm", mode,
                                        "-l", "chi_sim+eng"], check=True, capture_output=True, text=True,
                                       timeout=15, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
            tokens = weather_glyphs(candidate.stdout, station, temperature)
            station_visible |= tokens[0]
            temperature_visible |= tokens[1]
            stale = "已过时" in re.sub(r"\s+", "", candidate.stdout)
            stale_visible |= stale
            if tokens[1] and (stale if narrow_stale else tokens[0]):
                return hashlib.sha256(frame.read_bytes()).hexdigest()
        emit_diagnostic(stage="visual", station_glyph_visible=station_visible,
                        temperature_glyph_visible=temperature_visible, stale_glyph_visible=stale_visible,
                        narrow=narrow_stale)
        raise AssertionError("required signed temperature and weather markers were not rendered together")



def system_location():
    return subprocess.check_output(
        ["gsettings", "get", "org.gnome.system.location", "enabled"], text=True).strip()


def check_container():
    assert Path("/.dockerenv").is_file() and os.getuid() != 0
    assert Path("/sys/fs/cgroup/memory.max").read_text().strip() == "4294967296"
    assert os.environ["HOME"] == "/run/ming-glance-live/home"
    assert os.environ["GSETTINGS_BACKEND"] == "keyfile"
    assert not PREFS.exists() and not SNAPSHOT.exists()


def guarded_widget_child():
    # Fail closed before any actual weather request if the native portal
    # returns anything other than the intended coarse public fixture.
    spec = importlib.util.spec_from_file_location("ming_qa_desktop", ASSETS / "ming-phone-desktop.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    weather = module.load_glance_weather()
    assert weather.ENDPOINT == "https://aviationweather.gov/api/site/metar"
    real_fetch = weather.fetch_observation

    def only_public_fixture(point, city=None):
        if point != (40.0, 116.5) or city is not None:
            emit_diagnostic(stage="native_fix", matches_public_fixture=False)
            raise ValueError("Refusing unintended test location")
        emit_diagnostic(stage="native_fix", matches_public_fixture=True)
        try:
            record = real_fetch(point, city)
        except HTTPError as e:
            emit_diagnostic(stage="provider", outcome="http_error", http_status=e.code)
            raise
        except URLError as e:
            reason = type(e.reason).__name__
            known = {"gaierror", "SSLCertVerificationError", "SSLError", "TimeoutError",
                     "ConnectionRefusedError", "ConnectionResetError"}
            emit_diagnostic(stage="provider", outcome="transport_error",
                            reason=reason if reason in known else "other")
            raise
        except (OSError, TypeError, ValueError) as e:
            emit_diagnostic(stage="provider",
                            outcome="payload_rejected" if isinstance(e, (TypeError, ValueError)) else "read_error")
            raise
        emit_diagnostic(stage="provider", outcome="observation" if record else "no_observation")
        return record

    weather.fetch_observation = only_public_fixture
    module.load_glance_weather = lambda: weather
    sys.argv[1:] = []
    module.main()


def verify_narrow_offline_cache():
    # Public-looking, wholly synthetic record. This run cannot contact
    # the network, does not use live location, and does not relax policy.
    assert sorted(p.name for p in Path("/sys/class/net").iterdir()) == ["lo"]
    assert system_location() == "false"
    data = {"version": 1, "city": "附近观测站 ZBAA", "temperature_c": -30,
            "conditions": "大风 · 降雪 · 能见度较低", "source": "合成 QA 观测",
            "observed_at": int(time.time()) - 12600}
    ROOT.mkdir(mode=0o700, parents=True)
    PREFS.write_text('{"mode":"city","city":"北京"}')
    SNAPSHOT.write_text(json.dumps(data, ensure_ascii=False))
    SNAPSHOT.chmod(0o600)
    previous = SNAPSHOT.read_bytes()
    desktop = subprocess.Popen([sys.executable, str(ASSETS / "ming-phone-desktop.py")])
    try:
        label = "天气设置与更新"
        wait(lambda: button(desktop, label + "：已过时", prefix=True), "stale cached observation at narrow width")
        digest = visually_check_weather(desktop, label, data, narrow_stale=True)
        assert SNAPSHOT.read_bytes() == previous
        assert system_location() == "false"
        print("MING_QA_NARROW_WIDGET_STALE " + json.dumps({
            "resolution": "320x480", "stale_and_signed_temperature_screen_ocr": True,
            "snapshot_unchanged": True, "network": "none", "frame_sha256": digest,
        }, sort_keys=True), flush=True)
    finally:
        desktop.terminate()
        desktop.wait(timeout=10)


def main():
    check_container()
    if sys.argv[1:] == ["--disposable-narrow-cache"]:
        verify_narrow_offline_cache()
        return
    if sys.argv[1:] == ["--disposable-public-location", "--guarded-widget"]:
        guarded_widget_child()
        return
    assert sys.argv[1:] == ["--disposable-public-location"]
    assert system_location() == "false", "fresh session's system location defaults off"
    desktop = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),
                                "--disposable-public-location", "--guarded-widget"])
    try:
        glance = "天气设置与更新"
        initial = wait(lambda: button(desktop, glance, prefix=True), "weather widget")
        assert "启用联网天气" in initial.name
        click(initial)
        mode = wait(lambda: matching(desktop, "天气定位方式", ("combo box",)), "location mode")
        click(mode)
        subprocess.run(["xdotool", "key", "Home", "Down", "Return"], check=True)
        opt_in = wait(lambda: button(desktop, "开启系统定位…"), "system opt-in is shown")
        assert system_location() == "false" and not PREFS.exists() and not SNAPSHOT.exists()
        click(opt_in)
        wait(lambda: button(desktop, "开启系统定位"), "separate confirmation")
        subprocess.run(["xdotool", "key", "Escape"], check=True)
        wait(lambda: button(desktop, "开启系统定位") is None, "confirmation dismissed")
        assert system_location() == "false" and not PREFS.exists() and not SNAPSHOT.exists()
        click(wait(lambda: button(desktop, "开启系统定位…"), "opt-in still available"))
        click(wait(lambda: button(desktop, "开启系统定位"), "affirmative confirmation"))
        wait(lambda: system_location() == "true", "standard system switch")
        assert not PREFS.exists() and not SNAPSHOT.exists()
        click(wait(lambda: button(desktop, "保存并更新"), "weather save button"))

        def visible_report():
            if not SNAPSHOT.is_file():
                return None
            record = json.loads(SNAPSHOT.read_text())
            target = button(desktop, glance, prefix=True)
            if target is None or not target.getState().contains(atspi.STATE_VISIBLE):
                return None
            label = target.name
            expected = f"{record['city']} · {round(record['temperature_c'])}°C · {record['conditions']}"
            return record if label == glance + "：" + expected else None

        def final_diagnostic():
            data = None
            try:
                data = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.is_file() else None
                expected = (f"{data['city']} · {round(data['temperature_c'])}°C · {data['conditions']}"
                            if data else None)
                fresh = bool(data and -300 <= time.time() - data["observed_at"] < 10800)
            except (OSError, ValueError, KeyError, TypeError):
                expected, fresh = None, False
            target = button(desktop, glance, prefix=True)
            label = (target.name or "").partition("：")[2] if target else ""
            emit_diagnostic(
                stage="render", prefs_saved=PREFS.is_file(), snapshot_exists=SNAPSHOT.is_file(),
                fresh=fresh, observation_button_matches=bool(expected and label == expected),
                visible_label_matches=bool(expected and matching(desktop, expected, ("label",))),
                status=rendered_state(label),
            )

        try:
            record = wait(visible_report, "fresh public observation in the actual widget", 75)
        except AssertionError:
            final_diagnostic()
            raise
        assert json.loads(PREFS.read_text()) == {"mode": "auto", "city": None}
        assert record["source"].startswith(REMOTE_SOURCE)
        assert record["city"] == "附近观测站 " + record["source"].removeprefix(REMOTE_SOURCE)
        assert -300 <= time.time() - record["observed_at"] < 10800
        assert set(record) == {"version", "city", "temperature_c", "conditions", "source", "observed_at"}
        assert stat.S_IMODE(SNAPSHOT.stat().st_mode) == 0o600
        # GTK may flatten a label inside a button in AT-SPI. Require
        # both the exact accessible name and independent screen pixels.
        digest = visually_check_weather(desktop, glance, record)
        print("MING_QA_NATIVE_WIDGET_WEATHER " + json.dumps({
            "location_opt_in_ui": True, "cancel_kept_location_off": True, "save_required": True,
            "real_provider_observation_visible": True, "station_and_temperature_screen_ocr": True,
            "private_cache": True, "public_fixture_only": True, "frame_sha256": digest,
        }, sort_keys=True), flush=True)
    finally:
        desktop.terminate()
        desktop.wait(timeout=10)


if __name__ == "__main__":
    main()
