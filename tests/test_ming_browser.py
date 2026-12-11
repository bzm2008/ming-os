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


@pytest.mark.parametrize("payload", [b"\x01", struct.pack("=I", 1024 * 1024 + 1), struct.pack("=I", 99) + b"{}"])
def test_native_process_rejects_invalid_frames(payload):
    result = subprocess.run([sys.executable, HOST], input=payload, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=True, timeout=10)
    assert not result.stderr
    assert struct.unpack("=I", result.stdout[:4])[0] == len(result.stdout[4:])
    assert json.loads(result.stdout[4:])["ok"] is False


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
    assert policies["RequestedLocales"][0] == "zh-CN"
    assert policies["DisablePocket"] and policies["DisableTelemetry"]
    assert policies["DisableAppUpdate"] is True
    assert policies["FirefoxHome"]["Stories"] is False
    assert policies["FirefoxHome"]["SponsoredStories"] is False
    assert policies["DisableSetDesktopBackground"] is False
    assert policies["NoDefaultBookmarks"] is False
    assert policies["PromptForDownloadLocation"] is False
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
    if install_mode != "standalone":
        assert policies["3rdparty"]["Extensions"][extension_id]["showRuohengOnFirstInstall"] is True
        assert policies["Homepage"] == {"Locked": False, "StartPage": "homepage",
                                        "URL": "file:///usr/share/ming-os/homepage/index.html"}
        assert policies["OverrideFirstRunPage"] == policies["Homepage"]["URL"]
        for name in ("index.html", "start.css", "start.js", "mark.svg", "ruoheng-browser.png", "favorites.js"):
            assert (root / "usr/share/ming-os/homepage" / name).read_bytes() == (BROWSER / "extension/start" / name).read_bytes()
        assert policies["ExtensionSettings"]["uBlock0@raymondhill.net"]["installation_mode"] == "force_installed"
        assert "Exec=/usr/local/bin/ming-firefox %U" in (root / "usr/share/applications/ming-firefox.desktop").read_text()
    if install_mode == "signed-policy":
        assert policies["ExtensionSettings"][extension_id]["installation_mode"] == "normal_installed"
        assert policies["ExtensionSettings"][extension_id]["updates_disabled"] is True
        assert (root / "usr/share/ming-os/ming-browser/ming-ai.xpi").read_bytes() == package.read_bytes()
        assert not (root / SYSTEM_XPI).exists()
    elif install_mode == "system":
        assert policies["ExtensionSettings"][extension_id] == {"installation_mode": "allowed", "updates_disabled": True}
        prefs = policies["Preferences"]
        system_scope = 8
        assert prefs["extensions.enabledScopes"]["Value"] & system_scope
        assert not (prefs["extensions.autoDisableScopes"]["Value"] & system_scope)
        assert prefs["extensions.startupScanScopes"]["Value"] & system_scope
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
        assert "Exec=firefox-esr %U" in (root / "usr/share/applications/ming-browser.desktop").read_text()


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


@pytest.mark.parametrize("scenario", ["duplicate", "reorder", "gap", "large_gap", "window", "stats"])
def test_extension_stream_sequence(scenario):
    run_extension_suite(scenario)


def test_extension_selection_preview_truncation_and_explicit_send():
    run_extension_suite("selection")


def test_sidebar_appends_stream_deltas_and_completes():
    run_extension_suite("streaming")


def test_legacy_native_fallback_message_is_ignored():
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
