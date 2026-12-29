import base64
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
BROWSER = ROOT / "apps/ming-browser"
HOST = BROWSER / "native-host/ming-browser-host"
SERVICE = ROOT / "system/ming-ai/ming-ai"
MANIFEST = BROWSER / "extension/manifest.json"
IMAGE = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0\xff\xd9").decode()
SYSTEM_XPI = Path("usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/ming-browser@ming-os.xpi")


def load(name, path):
    loader = SourceFileLoader(name, str(path))
    module = module_from_spec(spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def frame(message):
    payload = json.dumps(message, ensure_ascii=False).encode()
    return struct.pack("=I", len(payload)) + payload


def test_native_message_round_trip(monkeypatch):
    host = load("browser_host", HOST)
    message = {"type": "chat", "prompt": "分析这张截图", "image": IMAGE}
    call = Mock(return_value="答复")
    input_stream = SimpleNamespace(buffer=io.BytesIO(frame(message)))
    output_stream = SimpleNamespace(buffer=io.BytesIO())
    monkeypatch.setattr(host, "sys", SimpleNamespace(stdin=input_stream, stdout=output_stream))
    handle = host.handle
    monkeypatch.setattr(host, "handle", lambda request: handle(request, call))
    host.main()
    call.assert_called_once_with("分析这张截图", {"image_data_url": IMAGE})
    response = output_stream.buffer.getvalue()
    assert struct.unpack("=I", response[:4])[0] == len(response[4:])
    assert json.loads(response[4:]) == {"ok": True, "answer": "答复"}
    assert not handle({**message, "image": "https://example.org/"}, call)["ok"]


@pytest.mark.parametrize("payload", [b"\x01", struct.pack("=I", 1024 * 1024 + 1), struct.pack("=I", 99) + b"{}"])
def test_native_process_rejects_invalid_frames(payload):
    result = subprocess.run([sys.executable, HOST], input=payload, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=True, timeout=10)
    assert not result.stderr
    assert struct.unpack("=I", result.stdout[:4])[0] == len(result.stdout[4:])
    assert json.loads(result.stdout[4:])["ok"] is False


def test_dbus_call_uses_session_endpoint_and_maps_failures(monkeypatch):
    host = load("browser_dbus", HOST)

    class DBusError(Exception):
        def __init__(self, name, detail="private diagnostic detail"):
            self.name = name
            self.detail = detail

        def get_dbus_name(self):
            return self.name

        def get_dbus_message(self):
            return self.detail

    session = Mock()
    interface = Mock()
    failures = [
        (DBusError("org.freedesktop.DBus.Error.ServiceUnknown"), "service_unavailable"),
        (DBusError("org.freedesktop.DBus.Error.NoReply"), "network"),
        (DBusError("org.freedesktop.DBus.Error.Timeout"), "network"),
        (DBusError("os.ming.AI1.Error", "网络不可用或 AI 服务暂不可达，请检查网络后重试"), "network"),
        (DBusError("os.ming.AI1.Error"), "request_failed"),
    ]
    interface.Chat.side_effect = ["图片说明"] + [error for error, code in failures]
    dbus = SimpleNamespace(SessionBus=Mock(return_value=session), Interface=Mock(return_value=interface),
                           DBusException=DBusError)
    monkeypatch.setitem(sys.modules, "dbus", dbus)
    assert host.handle({"type": "chat", "prompt": "截图", "image": IMAGE})["answer"] == "图片说明"
    session.get_object.assert_called_once_with("os.ming.AI1", "/os/ming/AI1", introspect=False)
    dbus.Interface.assert_called_once_with(session.get_object.return_value, "os.ming.AI1")
    interface.Chat.assert_called_once_with("截图", {"image_data_url": IMAGE}, signature="sa{sv}", timeout=75)
    for error, code in failures:
        assert host.handle({"type": "chat", "prompt": "请总结"}) == {"ok": False, "error": code}


def test_system_ai_forwards_optional_jpeg_to_vision_model(tmp_path, monkeypatch):
    service = load("browser_system_ai", SERVICE)
    monkeypatch.delenv("MING_AI_VISION_MODEL", raising=False)
    config = tmp_path / "config.json"
    config.write_text('{"siliconflow": "test-key"}', encoding="utf-8")
    requests = []

    def opener(request, timeout):
        requests.append(json.loads(request.data))
        return io.BytesIO(b'{"choices": [{"message": {"content": "OK"}}]}')

    ai = service.MingAI(config_path=config, opener=opener)
    assert ai.chat("Describe the screen", {"image_data_url": IMAGE}) == "OK"
    assert requests[-1]["model"] == service.DEFAULT_VISION_MODEL
    assert requests[-1]["messages"][0]["content"] == [
        {"type": "text", "text": "Describe the screen"}, {"type": "image_url", "image_url": {"url": IMAGE}}
    ]
    assert ai.chat("Text only", {}) == "OK"
    assert requests[-1]["model"] == service.DEFAULT_MODEL
    assert requests[-1]["messages"][0]["content"] == "Text only"
    with pytest.raises(ValueError, match="JPEG"):
        ai.chat("Invalid image", {"image_data_url": "data:image/jpeg;base64,YWJj"})
    assert len(requests) == 2


@pytest.fixture
def browser_source(tmp_path):
    source = tmp_path / "checkout/apps/ming-browser"
    shutil.copytree(BROWSER, source, ignore=shutil.ignore_patterns("*.xpi", "__pycache__"))
    ai_service = source.parents[1] / "system/ming-ai/ming-ai"
    ai_service.parent.mkdir(parents=True)
    shutil.copyfile(SERVICE, ai_service)
    shutil.copyfile(SERVICE.with_name("ming_sca.py"), ai_service.with_name("ming_sca.py"))
    return source


def test_xpi_is_reproducible_and_rejects_wrong_id(tmp_path, browser_source):
    second_xpi = tmp_path / "second.xpi"
    build = ["bash", str(browser_source / "build-xpi.sh")]
    subprocess.run(build, check=True, timeout=15)
    sidebar = browser_source / "extension/sidebar/sidebar.js"
    os.utime(sidebar, (1_700_000_000, 1_700_000_000))
    subprocess.run(build + [str(second_xpi)], check=True, timeout=15)
    assert second_xpi.read_bytes() == (browser_source / "ming-ai.xpi").read_bytes()
    with zipfile.ZipFile(second_xpi) as archive:
        assert archive.testzip() is None
        assert archive.read("sidebar/sidebar.js") == sidebar.read_bytes()
        assert "sidebar/citation.js" in archive.namelist()
        assert "sidebar/playback.js" in archive.namelist()
        assert "content_scripts/playback.js" in archive.namelist()
    manifest = browser_source / "extension/manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("ming-browser@ming-os", "wrong@example.org"),
                        encoding="utf-8")
    bad_xpi = tmp_path / "wrong.xpi"
    result = subprocess.run(build + [str(bad_xpi)], stderr=subprocess.PIPE, timeout=15)
    assert result.returncode != 0
    assert b"Invalid Ming AI extension ID" in result.stderr
    assert not bad_xpi.exists()


@pytest.mark.parametrize("install_mode", ["standalone", "system", "signed-policy"])
def test_browser_install_layout_and_policy(tmp_path, browser_source, install_mode):
    root = tmp_path / "root"
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    extension_id = manifest["browser_specific_settings"]["gecko"]["id"]
    args = ["bash", str(browser_source / "install.sh")]
    if install_mode != "standalone":
        args += ["--image"]
    if install_mode == "signed-policy":
        package = tmp_path / "test-extension.xpi"
        subprocess.run(["bash", str(browser_source / "build-xpi.sh"), str(package)], check=True, timeout=15)
        args += [str(package)]
        unsigned_result = subprocess.run(args, env={**os.environ, "DESTDIR": str(root)},
                                         stderr=subprocess.PIPE, timeout=15)
        assert unsigned_result.returncode != 0
        assert b"expected a Mozilla-signed XPI" in unsigned_result.stderr
        with zipfile.ZipFile(package, "a") as archive:
            archive.writestr("META-INF/mozilla.rsa", "test fixture, not a valid signature")
            archive.writestr("META-INF/mozilla.sf", "test fixture, not a valid signature")
    subprocess.run(args, env={**os.environ, "DESTDIR": str(root)}, check=True, timeout=15)
    policy = (root / "etc/firefox-esr/policies/policies.json").read_text(encoding="utf-8")
    assert policy == (root / "usr/lib/firefox-esr/distribution/policies.json").read_text(encoding="utf-8")
    policies = json.loads(policy)["policies"]
    assert policies["RequestedLocales"] == ["zh-CN", "en-US"]
    assert "extensions.autoDisableScopes" not in policies["Preferences"]
    assert policies["DisablePocket"] and policies["DisableTelemetry"]
    assert policies["DisableAppUpdate"] is True
    assert policies["FirefoxHome"]["Stories"] is False
    assert policies["FirefoxHome"]["SponsoredStories"] is False
    assert policies["DisableSetDesktopBackground"] is False
    assert policies["NoDefaultBookmarks"] is False
    if install_mode == "standalone":
        assert policies["PromptForDownloadLocation"] is False
    else:
        assert "PromptForDownloadLocation" not in policies
    assert "xpinstall.signatures.required" not in policies["Preferences"]
    search = policies["SearchEngines"]
    assert search["Default"] == search["Add"][0]["Name"] == "必应中国"
    assert search["Add"][0]["URLTemplate"] == "https://cn.bing.com/search?q={searchTerms}"
    assert search["Add"][1]["Name"] == "百度"
    assert (root / "usr/lib/ming-os/ming_sca.py").is_file()
    assert {engine["Alias"] for engine in search["Add"]} == {"@baidu", "@bing-cn"}
    native = json.loads((root / "usr/lib/mozilla/native-messaging-hosts/os.ming.browser.json").read_text())
    assert native["allowed_extensions"] == [extension_id]
    assert os.access(root / native["path"].lstrip("/"), os.X_OK)
    assert os.access(root / "usr/lib/ming-os/ming-ai", os.X_OK)
    assert "Name=os.ming.AI1" in (root / "usr/share/dbus-1/services/os.ming.AI1.service").read_text()
    assert (root / "usr/share/icons/hicolor/scalable/apps/ming-browser.svg").is_file()
    assert os.access(root / "usr/bin/ming-browserctl", os.X_OK)
    launcher, command = (("ming-browser.desktop", "firefox-esr") if install_mode == "standalone"
                         else ("ming-firefox.desktop", "/usr/local/bin/ming-firefox"))
    desktop = (root / "usr/share/applications" / launcher).read_text().splitlines()
    assert f"Exec={command} --class ming-browser %U" in desktop
    assert "StartupWMClass=ming-browser" in desktop
    if install_mode != "standalone":
        defaults = policies["Preferences"]
        for key, value in {
            "media.ffmpeg.enabled": True,
            "media.mediasource.enabled": True,
            "media.mediasource.mp4.enabled": True,
            "dom.ipc.processPrelaunch.fission.number": 1,
            "network.prefetch-next": False,
            "browser.newtab.preload": False,
        }.items():
            assert defaults[key] == {"Value": value, "Status": "default"}
        assert not any(key.startswith(("media.autoplay.", "media.eme.", "security.sandbox.")) for key in defaults)
        assert policies["3rdparty"]["Extensions"][extension_id]["showRuohengOnFirstInstall"] is False
        assert policies["Homepage"] == {"Locked": False, "StartPage": "homepage",
                                        "URL": "file:///usr/share/ming-os/homepage/index.html"}
        assert policies["OverrideFirstRunPage"] == ""
        for name in ("index.html", "start.css", "start.js", "mark.svg", "ruoheng-browser.png", "favorites.js"):
            assert (root / "usr/share/ming-os/homepage" / name).read_bytes() == (BROWSER / "extension/start" / name).read_bytes()
        assert policies["ExtensionSettings"]["uBlock0@raymondhill.net"]["installation_mode"] == "force_installed"
    if install_mode == "signed-policy":
        assert policies["ExtensionSettings"][extension_id]["installation_mode"] == "normal_installed"
        assert policies["ExtensionSettings"][extension_id]["updates_disabled"] is True
        assert (root / "usr/share/ming-os/ming-browser/ming-ai.xpi").read_bytes() == package.read_bytes()
        assert not (root / SYSTEM_XPI).exists()
    elif install_mode == "system":
        assert policies["ExtensionSettings"][extension_id] == {"installation_mode": "allowed", "updates_disabled": True}
        prefs = policies["Preferences"]
        for scope in (4, 8):  # Debian application language pack and system extension
            assert prefs["extensions.enabledScopes"]["Value"] & scope
            assert prefs["extensions.startupScanScopes"]["Value"] & scope
        assert (root / SYSTEM_XPI).read_bytes() == (browser_source / "ming-ai.xpi").read_bytes()
        verify = [sys.executable, str(BROWSER / "verify-image.py"), str(root)]
        fallback_css = root / "usr/share/ming-os/homepage/start.css"
        original_css = fallback_css.read_bytes()
        fallback_css.write_bytes(original_css + b"\n/* mismatched copy */\n")
        result = subprocess.run(verify, stderr=subprocess.PIPE, timeout=15)
        assert result.returncode != 0
        assert b"Ruoheng first-launch fallback differs" in result.stderr
        fallback_css.write_bytes(original_css)
        for policy_path in (root / "etc/firefox-esr/policies/policies.json",
                            root / "usr/lib/firefox-esr/distribution/policies.json"):
            policy_path.write_text(policy.replace('file:///usr/share/ming-os/homepage/index.html', 'about:home'))
        result = subprocess.run(verify, stderr=subprocess.PIPE, timeout=15)
        assert result.returncode != 0
        assert b"first launch, home, and post-update defaults" in result.stderr
        for policy_path in (root / "etc/firefox-esr/policies/policies.json",
                            root / "usr/lib/firefox-esr/distribution/policies.json"):
            policy_path.write_text(policy)
        (root / SYSTEM_XPI).unlink()
        result = subprocess.run(verify, stderr=subprocess.PIPE, timeout=15)
        assert result.returncode != 0
        assert b"Ming AI image gate failed" in result.stderr
        with zipfile.ZipFile(root / SYSTEM_XPI, "w") as archive:
            archive.writestr("manifest.json", MANIFEST.read_text(encoding="utf-8").replace(extension_id, "wrong@example.org"))
        result = subprocess.run(verify, stderr=subprocess.PIPE, timeout=15)
        assert result.returncode != 0
        assert b"XPI extension ID must be ming-browser@ming-os" in result.stderr
    else:
        assert "Homepage" not in policies
        assert policies["ExtensionSettings"][extension_id] == {"installation_mode": "allowed", "updates_disabled": True}


def test_image_gate_rejects_duplicate_startup_and_disabled_language_pack(tmp_path, browser_source):
    root = tmp_path / "root"
    subprocess.run(["bash", browser_source / "install.sh", "--image"],
                   env={**os.environ, "DESTDIR": str(root)}, check=True, timeout=15)
    paths = [root / "etc/firefox-esr/policies/policies.json",
             root / "usr/lib/firefox-esr/distribution/policies.json"]
    original = paths[0].read_text()
    verify = [sys.executable, BROWSER / "verify-image.py", root]
    for key, expected in (
        ("first_run", b"first launch, home, and post-update"),
        ("second_tab", b"must not open a second tab"),
        ("disable_locale", b"default extension scopes"),
        ("wrong_locale", b"request Simplified Chinese first"),
    ):
        config = json.loads(original)
        policies = config["policies"]
        if key == "first_run":
            policies["OverrideFirstRunPage"] = policies["Homepage"]["URL"]
        elif key == "second_tab":
            policies["3rdparty"]["Extensions"]["ming-browser@ming-os"]["showRuohengOnFirstInstall"] = True
        elif key == "disable_locale":
            policies["Preferences"]["extensions.autoDisableScopes"] = {"Value": 7, "Status": "default"}
        else:
            policies["RequestedLocales"].reverse()
        for policy_path in paths:
            policy_path.write_text(json.dumps(config))
        result = subprocess.run(verify, stderr=subprocess.PIPE, timeout=15)
        assert result.returncode and expected in result.stderr

    for policy_path in paths:
        policy_path.write_text(original)
    firefox = root / "usr/lib/firefox-esr"
    (firefox / "firefox-esr").touch()
    result = subprocess.run(verify, stderr=subprocess.PIPE, timeout=15)
    assert result.returncode and b"firefox-esr-l10n-zh-cn" in result.stderr


def test_legacy_first_install_does_not_touch_existing_tabs_or_read_their_addresses():
    node = shutil.which("node") or pytest.skip("Node.js is required for browser script tests")
    subprocess.run([node, "-e", r"""
const assert = require("node:assert/strict");
const {registerFirstLaunch} = require(process.argv[1]);
(async () => {
  for (const managed of [false, true]) {
    let install;
    let windows = 0;
    let created = 0;
    let reads = 0;
    const tab = {get url() { reads++; return "about:blank"; }};
    const api = {
      runtime: {onInstalled: {addListener(fn) {install = fn;}}, getURL: path => path},
      storage: {
        managed: {get: async () => ({showRuohengOnFirstInstall: managed})},
        local: {get: async () => ({})},
      },
      windows: {async getLastFocused(opts) {
        windows++;
        return {type: "normal", id: 7, tabs: opts.populate ? [tab] : undefined};
      }},
      tabs: {create() {created++;}},
    };
    registerFirstLaunch(api);
    await install({reason: "install"});
    assert.equal(windows, managed ? 1 : 0);
    assert.equal(created, 0);
    assert.equal(reads, 0);
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
""", BROWSER / "extension/first-launch.js"], check=True, timeout=10)


def test_extension_behaviors():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 2
    assert manifest["browser_action"]["default_area"] == "navbar"
    assert set(manifest["permissions"]) == {"activeTab", "nativeMessaging", "search", "storage"}
    assert manifest["chrome_url_overrides"] == {"newtab": "start/index.html"}
    assert manifest["chrome_settings_overrides"] == {"homepage": "start/index.html"}
    assert manifest["optional_permissions"] == ["bookmarks"]
    start = (BROWSER / "extension/start/index.html").read_text(encoding="utf-8")
    assert "Firefox" not in start and 'for="query"' in start
    assert start.index("常用网站") < start.index("个人收藏")
    assert "content_scripts" not in manifest
    assert manifest["incognito"] == "not_allowed"
    node = shutil.which("node") or pytest.skip("Node.js is required for browser script tests")
    subprocess.run([node, "--check", BROWSER / "extension/sidebar/sidebar.js"], check=True, timeout=10)
    run_extension_suite("extension")
    subprocess.run([node, "--check", BROWSER / "extension/sidebar/citation.js"], check=True, timeout=10)


def run_extension_suite(suite):
    node = shutil.which("node") or pytest.skip("Node.js is required for browser script tests")
    subprocess.run([node, ROOT / "tests/ming_browser_extension.cjs", BROWSER / "extension", suite],
                   check=True, timeout=10)


def test_rewrite_only_uses_a_confirmed_non_sensitive_native_field_selection():
    run_extension_suite("rewrite")


def test_sidebar_request_stages_and_cancel():
    run_extension_suite("stages")


def test_sidebar_error_mapping():
    run_extension_suite("errors")


def simulate_stream(host, scenario):
    events = io.BytesIO()
    bus = Mock()
    callbacks = {}
    glib = Mock(IO_IN=1, IO_HUP=2, IO_ERR=4)
    glib.io_add_watch.return_value = 11
    glib.timeout_add.return_value = 12
    pending = []

    def run():
        while pending:
            pending.pop(0)()

    glib.MainLoop.return_value.run.side_effect = run

    def subscribe(callback, *, signal_name, dbus_interface, bus_name, path):
        assert (dbus_interface, bus_name, path) == (host.BUS_NAME, ":1.42", host.OBJECT_PATH)
        callbacks[signal_name] = callback
        return Mock()

    def call(destination, path, interface, method, signature, args, reply, error, *, timeout):
        assert timeout == 120
        if method == "StartServiceByName":
            assert args == (host.BUS_NAME, 0)
            pending.append(lambda: reply(1))
        elif method == "GetNameOwner":
            assert args == (host.BUS_NAME,)
            reply(":1.42")
        else:
            assert (destination, path, interface, signature, args) == (
                ":1.42", host.OBJECT_PATH, host.BUS_NAME, "sa{sv}", ("总结", {"image_data_url": IMAGE}))
            if method == "Stream":
                assert list(callbacks) == ["StreamDelta", "StreamDone", "StreamError"]
                if scenario == "fallback":
                    error(Mock(get_dbus_name=lambda: "org.freedesktop.DBus.Error.UnknownMethod"))
                elif scenario.startswith("error:"):
                    callbacks["StreamError"]("ours", scenario.split(":", 1)[1], "private details")
                    reply("ours")
                else:
                    callbacks["StreamDelta"]("other", 1, "foreign")
                    if scenario == "legacy":
                        callbacks["StreamDelta"]("ours", "第")
                        reply("ours")
                        callbacks["StreamDelta"]("ours", "二")
                        callbacks["StreamDone"]("ours")
                        return
                    callbacks["StreamDelta"]("ours", 2, "二")
                    reply("ours")
                    callbacks["StreamDone"]("other", 1, 7)
                    callbacks["StreamDelta"]("ours", 1, "第")
                    if scenario == "timeout":
                        glib.timeout_add.call_args.args[1]()
                    elif scenario == "cancel":
                        glib.io_add_watch.call_args.args[-1](None, glib.IO_HUP)
                    elif scenario == "offline":
                        callbacks["StreamError"]("ours", "offline", "private details")
                    else:
                        callbacks["StreamDone"]("ours", 2, 2)
                    callbacks["StreamDelta"]("ours", 3, "late")
                    callbacks["StreamDone"]("ours", 3, 6)
            else:
                assert method == "Chat" and scenario == "fallback"
                reply("完整回答")

    bus.add_signal_receiver.side_effect = subscribe
    bus.call_async.side_effect = call
    host.stream_request(bus, glib, 0, ("总结", {"image_data_url": IMAGE}),
                        lambda event: host.write_message(events, event, ndjson=True))
    assert glib.timeout_add.call_args.args[0] == 120_000
    glib.MainLoop.return_value.run.assert_called_once()
    glib.MainLoop.return_value.quit.assert_called_once()
    assert [call.args[0] for call in glib.source_remove.call_args_list] == [11, 12]
    return [json.loads(line) for line in events.getvalue().splitlines()]


@pytest.mark.parametrize("scenario", ["done", "offline", "timeout", "cancel", "legacy"])
def test_native_stream_event_order(scenario):
    host = load("browser_stream", HOST)
    deltas = [{"type": "delta", "seq": 2, "text": "二"}, {"type": "delta", "seq": 1, "text": "第"}]
    done = {"type": "done", "delta_count": 2, "char_count": 2}
    expected = {
        "done": deltas + [done],
        "offline": deltas + [host.error_event("offline")],
        "timeout": deltas + [host.error_event("timeout")],
        "cancel": deltas,
        "legacy": deltas[::-1] + [done],
    }
    assert simulate_stream(host, scenario) == expected[scenario]


@pytest.mark.parametrize("code", ["offline", "timeout", "auth", "quota", "server", "bad_request",
                                  "text_only", "billing_blocked", "denied", "chat_unavailable", "conflict"])
def test_native_stream_error_uses_code_and_hides_diagnostics(code):
    host = load("browser_stream_error", HOST)
    assert simulate_stream(host, f"error:{code}") == [
        {"type": "error", "code": code, "message": host.ERROR_TEXT[code]}
    ]
    error = Mock(get_dbus_name=lambda: "os.ming.AI1.Error", get_dbus_message=lambda: f"code:{code}: private")
    assert host.stream_dbus_error_code(error) == code


@pytest.mark.parametrize("scenario", ["duplicate", "reorder", "gap", "large_gap", "window", "stats"])
def test_extension_stream_sequence(scenario):
    run_extension_suite(scenario)


def test_extension_selection_preview_truncation_and_explicit_send():
    run_extension_suite("selection")


def test_sidebar_appends_stream_deltas_and_completes():
    run_extension_suite("streaming")


def test_unknown_stream_method_falls_back_to_chat_and_sidebar_state():
    host = load("browser_stream_fallback", HOST)
    assert simulate_stream(host, "fallback") == [{"type": "fallback"}, {"type": "done", "answer": "完整回答"}]
    run_extension_suite("fallback")


def test_open_ming_tea_is_fixed_and_does_not_accept_page_content(monkeypatch):
    host = load("browser_open_tea", HOST)
    launch = Mock()
    monkeypatch.setattr(host.os.path, "isfile", lambda path: path == "/usr/local/bin/ming-assistant")
    monkeypatch.setattr(host.os, "access", lambda path, mode: mode == os.X_OK)
    assert host.open_ming_tea({"type": "open-ming-tea", "text": "网页内容"}, launch)["error"] == "bad_request"
    launch.assert_not_called()
    assert host.open_ming_tea({"type": "open-ming-tea"}, launch) == {"ok": True}
    assert launch.call_args.args == (["/usr/local/bin/ming-assistant"],)
    assert launch.call_args.kwargs["start_new_session"] is True
    launch.side_effect = OSError
    assert host.open_ming_tea({"type": "open-ming-tea"}, launch)["error"] == "launch_failed"
    monkeypatch.setattr(host.os.path, "isfile", lambda path: False)
    assert host.open_ming_tea({"type": "open-ming-tea"}, launch)["error"] == "not_installed"
