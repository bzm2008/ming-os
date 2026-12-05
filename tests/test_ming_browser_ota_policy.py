"""Only browser binary/self-addon delivery is system-managed; preserve security updates."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
BROWSER = ROOT / "apps" / "ming-browser"
EXTENSION_ID = "ming-browser@ming-os"
POLICY_PATHS = ("etc/firefox-esr/policies/policies.json",
                "usr/lib/firefox-esr/distribution/policies.json")
FORBIDDEN_PREFERENCES = {
    "xpinstall.signatures.required",
    "extensions.update.enabled",
    "extensions.blocklist.enabled",
    "services.settings.server",
    "services.settings.server.default",
    "browser.safebrowsing.malware.enabled",
    "browser.safebrowsing.phishing.enabled",
}


def staged_install(root, *arguments):
    return subprocess.run(
        ["bash", BROWSER / "install.sh", *arguments],
        env={**os.environ, "DESTDIR": str(root)},
        capture_output=True, check=False, timeout=20,
    )


def fixture_xpi(path, block=None):
    manifest = json.loads((BROWSER / "extension/manifest.json").read_text(encoding="utf-8"))
    if block == "manifest":
        manifest["update_url"] = "https://not-used.example.test/update.json"
    elif block is not None:
        gecko = manifest.setdefault(block, {}).setdefault("gecko", {})
        gecko["update_url"] = "https://not-used.example.test/update.json"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        # These are only test marker files; Firefox itself still verifies signatures.
        archive.writestr("META-INF/mozilla.rsa", "test")
        archive.writestr("META-INF/mozilla.sf", "test")
    return manifest


@pytest.mark.parametrize("signed_fixture", [False, True])
def test_installed_policies_only_disable_own_browser_and_own_extension_updates(tmp_path, signed_fixture):
    root = tmp_path / "root"
    args = ()
    if signed_fixture:
        archive = tmp_path / "test-markers.xpi"
        fixture_xpi(archive)
        args = (archive,)
    result = staged_install(root, *args)
    assert result.returncode == 0, result.stderr
    policies, other_copy = (json.loads((root / path).read_text())["policies"] for path in POLICY_PATHS)
    assert policies == other_copy
    assert policies["DisableAppUpdate"] is True
    assert "AppUpdateURL" not in policies and "ExtensionUpdate" not in policies
    assert not FORBIDDEN_PREFERENCES & set(policies["Preferences"])
    settings = policies["ExtensionSettings"]
    assert "*" not in settings
    assert set(settings) == {EXTENSION_ID}
    expected = {"installation_mode": "allowed", "updates_disabled": True}
    if signed_fixture:
        expected.update(installation_mode="normal_installed",
                        install_url="file:///usr/share/ming-os/ming-browser/ming-ai.xpi")
    assert settings[EXTENSION_ID] == expected


@pytest.mark.parametrize("block", ["manifest", "browser_specific_settings", "applications"])
def test_build_and_signed_install_refuse_every_separate_xpi_update_url(tmp_path, block):
    archive = tmp_path / "unexpected-update-channel.xpi"
    manifest = fixture_xpi(archive, block)
    root = tmp_path / "root"
    installed = staged_install(root, archive)
    assert installed.returncode != 0
    assert b"must not advertise a separate update URL" in installed.stderr
    assert not root.exists()

    copy = tmp_path / "source"
    shutil.copytree(BROWSER, copy)
    (copy / "extension/manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    output = tmp_path / "should-not-build.xpi"
    built = subprocess.run(["bash", copy / "build-xpi.sh", output],
                           capture_output=True, timeout=20, check=False)
    assert built.returncode != 0
    assert b"must not advertise a separate update URL" in built.stderr
    assert not output.exists()
