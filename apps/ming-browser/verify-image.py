#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import zipfile


EXTENSION_ID = "ming-browser@ming-os"
SYSTEM_XPI = Path("usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}") / (EXTENSION_ID + ".xpi")
POLICY_XPI = Path("usr/share/ming-os/ming-browser/ming-ai.xpi")
POLICY_PATH = Path("etc/firefox-esr/policies/policies.json")
DISTRIBUTION_POLICY = Path("usr/lib/firefox-esr/distribution/policies.json")
START_FALLBACK = Path("usr/share/ming-os/homepage")
START_ASSETS = ("index.html", "start.js", "favorites.js", "start.css", "mark.svg", "ruoheng-browser.png")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify(root):
    config = read_json(root / POLICY_PATH)
    if config != read_json(root / DISTRIBUTION_POLICY):
        raise ValueError("Firefox ESR policy copies differ")
    policies = config["policies"]
    fallback_url = f"file:///{START_FALLBACK}/index.html"
    if (policies.get("Homepage") != {"URL": fallback_url, "Locked": False, "StartPage": "homepage"}
            or policies.get("OverrideFirstRunPage") != "" or policies.get("OverridePostUpdatePage") != ""):
        raise ValueError("first launch, home, and post-update defaults must preserve the Ruoheng start page")
    managed = policies.get("3rdparty", {}).get("Extensions", {}).get(EXTENSION_ID, {})
    if managed.get("showRuohengOnFirstInstall") is not False:
        raise ValueError("Ruoheng must not open a second tab on first launch")
    if policies.get("RequestedLocales") != ["zh-CN", "en-US"]:
        raise ValueError("Firefox ESR must request Simplified Chinese first")
    # A DESTDIR used only to stage the extension may not include Firefox yet.
    firefox = root / "usr/lib/firefox-esr"
    if (firefox / "firefox-esr").is_file():
        language_pack = firefox / "browser/extensions/langpack-zh-CN@firefox-esr.mozilla.org.xpi"
        if not zipfile.is_zipfile(language_pack):
            raise ValueError("missing or invalid Debian firefox-esr-l10n-zh-cn package")
    if policies.get("DisableAppUpdate") is not True:
        raise ValueError("browser application updates must be delivered through system packages")
    preferences = policies["Preferences"]
    if "extensions.autoDisableScopes" in preferences:
        raise ValueError("Keep Debian's default extension scopes for the zh-CN language pack")
    if "xpinstall.signatures.required" in preferences:
        raise ValueError("Ming Browser must preserve Firefox ESR signature checks")
    settings = policies["ExtensionSettings"].get(EXTENSION_ID)
    if not isinstance(settings, dict) or settings.get("updates_disabled") is not True:
        raise ValueError("Ruoheng's preinstalled component must be updated with the system")
    signed = settings.get("installation_mode") == "normal_installed"
    if not signed:
        if settings != {"installation_mode": "allowed", "updates_disabled": True}:
            raise ValueError("unexpected browser system add-on policy")
        system_preferences = {"enabledScopes": 13, "startupScanScopes": 12}
        for name, value in system_preferences.items():
            if preferences.get("extensions." + name) != {"Value": value, "Status": "default"}:
                raise ValueError(f"Firefox ESR has the wrong extensions.{name} for system add-ons")
        xpi = SYSTEM_XPI
    else:
        if settings != {"installation_mode": "normal_installed", "install_url": "file:///" + str(POLICY_XPI),
                        "updates_disabled": True}:
            raise ValueError("signed Ming AI XPI policy does not match the installed path")
        if (root / SYSTEM_XPI).exists():
            raise ValueError("signed policy and system copies of Ming AI conflict")
        xpi = POLICY_XPI

    installed_xpi = root / xpi
    if installed_xpi.is_symlink() or not installed_xpi.is_file() or installed_xpi.stat().st_mode & 0o022:
        raise ValueError(f"XPI must be a regular file protected against non-owner writes: /{xpi}")
    with zipfile.ZipFile(installed_xpi) as archive:
        damaged = archive.testzip()
        if damaged:
            raise ValueError(f"damaged XPI member: {damaged}")
        if signed:
            for member in ("META-INF/mozilla.rsa", "META-INF/mozilla.sf"):
                archive.getinfo(member)
        manifest = json.loads(archive.read("manifest.json"))
        if manifest["browser_specific_settings"]["gecko"]["id"] != EXTENSION_ID:
            raise ValueError(f"XPI extension ID must be {EXTENSION_ID}")
        start_page = manifest["chrome_url_overrides"]["newtab"]
        if (start_page != "start/index.html" or manifest["chrome_settings_overrides"]["homepage"] != start_page
                or not {"search", "storage"}.issubset(manifest["permissions"])
                or "first-launch.js" not in manifest["background"]["scripts"]):
            raise ValueError("XPI must provide the Ming new tab and native browser search")
        for asset in START_ASSETS:
            offline = root / START_FALLBACK / asset
            if (offline.is_symlink() or not offline.is_file() or offline.stat().st_mode & 0o022
                    or offline.read_bytes() != archive.read(f"start/{asset}")):
                raise ValueError(f"Ruoheng first-launch fallback differs from the shipped start page: {asset}")
        for member in ("icons/ruoheng-assistant.png", manifest["sidebar_action"]["default_panel"],
                       *manifest["background"]["scripts"]):
            archive.getinfo(member)

    print(f"Ming AI image gate: {EXTENSION_ID} present at /{xpi}")


if __name__ == "__main__":
    try:
        verify(Path(sys.argv[1]))
    except (IndexError, KeyError, OSError, ValueError, zipfile.BadZipFile) as error:
        sys.exit(f"Ming AI image gate failed: {error}")
