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


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify(root):
    config = read_json(root / POLICY_PATH)
    if config != read_json(root / DISTRIBUTION_POLICY):
        raise ValueError("Firefox ESR policy copies differ")
    policies = config["policies"]
    preferences = policies["Preferences"]
    if "xpinstall.signatures.required" in preferences:
        raise ValueError("Ming Browser must preserve Firefox ESR signature checks")
    settings = policies["ExtensionSettings"].get(EXTENSION_ID)
    if settings is None:
        system_preferences = {"enabledScopes": 13, "autoDisableScopes": 7, "startupScanScopes": 8}
        for name, value in system_preferences.items():
            if preferences.get("extensions." + name) != {"Value": value, "Status": "default"}:
                raise ValueError(f"Firefox ESR has the wrong extensions.{name} for system add-ons")
        xpi = SYSTEM_XPI
    else:
        if settings != {"installation_mode": "normal_installed", "install_url": "file:///" + str(POLICY_XPI)}:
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
        if settings is not None:
            for member in ("META-INF/mozilla.rsa", "META-INF/mozilla.sf"):
                archive.getinfo(member)
        manifest = json.loads(archive.read("manifest.json"))
        if manifest["browser_specific_settings"]["gecko"]["id"] != EXTENSION_ID:
            raise ValueError(f"XPI extension ID must be {EXTENSION_ID}")
        for member in (manifest["sidebar_action"]["default_panel"], *manifest["background"]["scripts"]):
            archive.getinfo(member)

    print(f"Ming AI image gate: {EXTENSION_ID} present at /{xpi}")


if __name__ == "__main__":
    try:
        verify(Path(sys.argv[1]))
    except (IndexError, KeyError, OSError, ValueError, zipfile.BadZipFile) as error:
        sys.exit(f"Ming AI image gate failed: {error}")
