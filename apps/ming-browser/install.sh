#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="${DESTDIR:-}"
mode=standalone
if [[ "${1:-}" == --image ]]; then
    mode=image
    shift
fi
if (( $# > 1 )); then
    echo "Usage: $0 [--image] [signed-ming-ai.xpi]" >&2
    exit 2
fi
xpi="${1:-}"
system_xpi="${root}/usr/share/mozilla/extensions/{ec8030f7-c20a-464f-9b0e-13a3a9e97384}/ming-browser@ming-os.xpi"
policy_xpi="${root}/usr/share/ming-os/ming-browser/ming-ai.xpi"
if [[ -z "${root}" && "${EUID}" != 0 ]]; then
    echo 'Run this installer as root, or set DESTDIR to stage the files.' >&2
    exit 1
fi
if [[ "${mode}" == image && -z "${xpi}" ]]; then
    bash "${source_dir}/build-xpi.sh" || exit 1
fi
if [[ -n "${xpi}" ]]; then
    python3 - "${xpi}" <<'PY'
import json
import sys
import zipfile

try:
    with zipfile.ZipFile(sys.argv[1]) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        settings = manifest.get("browser_specific_settings", manifest.get("applications", {}))
        if settings["gecko"]["id"] != "ming-browser@ming-os":
            raise ValueError("extension ID must be ming-browser@ming-os")
        # The branded add-on is distributed by Ming OS, not an XPI update server.
        channels = (manifest, *(manifest.get(key, {}).get("gecko", {})
                               for key in ("browser_specific_settings", "applications")))
        if any("update_url" in channel for channel in channels):
            raise ValueError("Ming Browser XPI must not advertise a separate update URL")
        if not {"META-INF/mozilla.rsa", "META-INF/mozilla.sf"}.issubset(archive.namelist()):
            raise ValueError("expected a Mozilla-signed XPI")
except (OSError, zipfile.BadZipFile, ValueError, KeyError, AttributeError, TypeError) as error:
    sys.exit(f"Invalid Ming AI XPI: {error}")
PY
fi

install -d -m 0755 "${root}/usr/lib/ming-os" "${root}/usr/bin" \
    "${root}/usr/lib/mozilla/native-messaging-hosts" "${root}/usr/share/dbus-1/services" \
    "${root}/usr/share/applications" "${root}/usr/share/icons/hicolor/scalable/apps" \
    "${root}/usr/share/ming-os/ming-browser" "${root}/etc/firefox-esr/policies" \
    "${root}/usr/lib/firefox-esr/distribution"
install -m 0755 "${source_dir}/ming-browserctl" "${root}/usr/bin/ming-browserctl"
install -m 0755 "${source_dir}/native-host/ming-browser-host" "${root}/usr/lib/ming-os/ming-browser-host"
install -m 0755 "${source_dir}/../../system/ming-ai/ming-ai" "${root}/usr/lib/ming-os/ming-ai"
install -m 0644 "${source_dir}/../../system/ming-ai/ming_sca.py" "${root}/usr/lib/ming-os/ming_sca.py"
install -m 0644 "${source_dir}/native-host/os.ming.browser.json" "${root}/usr/lib/mozilla/native-messaging-hosts/"
install -m 0644 "${source_dir}/native-host/os.ming.AI1.service" "${root}/usr/share/dbus-1/services/"
install -m 0644 "${source_dir}/icons/ming-browser.svg" "${root}/usr/share/icons/hicolor/scalable/apps/"
# Keep the old theme lookup available for pinned launchers from earlier installations.
install -m 0644 "${source_dir}/icons/ming-browser.svg" "${root}/usr/share/icons/hicolor/scalable/apps/ruoheng-browser.svg"
install -m 0644 "${source_dir}/user.js" "${root}/usr/share/ming-os/ming-browser/"
if [[ -n "${xpi}" ]]; then
    install -m 0644 "${xpi}" "${policy_xpi}"
    if [[ "${mode}" == image ]]; then
        rm -f -- "${system_xpi}"
    fi
elif [[ "${mode}" == image ]]; then
    install -d -m 0755 "$(dirname -- "${system_xpi}")"
    install -m 0644 "${source_dir}/ming-ai.xpi" "${system_xpi}"
    rm -f -- "${policy_xpi}"
fi

if [[ "${mode}" == image ]]; then
    install -d -m 0755 "${root}/usr/share/ming-os/homepage"
    for file in index.html start.css start.js mark.svg ruoheng-browser.png favorites.js; do
        install -m 0644 "${source_dir}/extension/start/${file}" "${root}/usr/share/ming-os/homepage/${file}"
    done
    sed 's|^Exec=firefox-esr |Exec=/usr/local/bin/ming-firefox |' "${source_dir}/ming-browser.desktop" \
        > "${root}/usr/share/applications/ming-firefox.desktop"
else
    install -m 0644 "${source_dir}/ming-browser.desktop" "${root}/usr/share/applications/"
fi

python3 - "${source_dir}/firefox-policy.json" "${root}" "${mode}" <<'PY'
import json
from pathlib import Path
import sys

source, root, mode = sys.argv[1:]
root = Path(root or "/")
config = json.loads(Path(source).read_text(encoding="utf-8"))
policies = config["policies"]
# Do not disable add-on updates globally: only Ming OS's own bundled add-on
# follows the OS delivery channel. Firefox security data remains untouched.
extensions = {
    "ming-browser@ming-os": {"installation_mode": "allowed", "updates_disabled": True},
}
if mode == "image":
    # Do not lock the save dialog off. On an unmanaged single disk Firefox
    # still defaults to direct downloads, just like the previous image.
    policies.pop("PromptForDownloadLocation", None)
    # Defaults only. Keep acceleration decisions with Firefox and the driver.
    for key, value in {
        "media.ffmpeg.enabled": True,
        "media.mediasource.enabled": True,
        "media.mediasource.mp4.enabled": True,
        "dom.ipc.processPrelaunch.fission.number": 1,
        "network.prefetch-next": False,
        "browser.newtab.preload": False,
    }.items():
        policies["Preferences"][key] = {"Value": value, "Status": "default"}
    policies.setdefault("3rdparty", {}).setdefault("Extensions", {})["ming-browser@ming-os"] = {
        # Firefox opens the homepage. Older extension builds must not add a tab.
        "showRuohengOnFirstInstall": False,
    }
    extensions["uBlock0@raymondhill.net"] = {
        "installation_mode": "force_installed",
        "install_url": "https://addons.mozilla.org/firefox/downloads/latest/ublock-origin/latest.xpi",
    }
else:
    policies.pop("Homepage")
if (root / "usr/share/ming-os/ming-browser/ming-ai.xpi").is_file():
    extensions["ming-browser@ming-os"] = {
        "installation_mode": "normal_installed",
        "install_url": "file:///usr/share/ming-os/ming-browser/ming-ai.xpi",
        "updates_disabled": True,
    }
elif mode == "image":
    policies["Preferences"]["extensions.enabledScopes"] = {"Value": 13, "Status": "default"}
    # Leave autoDisableScopes to Debian. The zh-CN pack lives in APPLICATION
    # (4), while the Ming extension is in SYSTEM (8). Rescan both on updates.
    policies["Preferences"]["extensions.startupScanScopes"] = {"Value": 12, "Status": "default"}
policies["ExtensionSettings"] = extensions
for directory in ("etc/firefox-esr/policies", "usr/lib/firefox-esr/distribution"):
    (root / directory / "policies.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
PY

if [[ "${mode}" == image ]]; then
    python3 "${source_dir}/verify-image.py" "${root:-/}"
elif [[ -z "${root}" ]]; then
    update-desktop-database /usr/share/applications
fi
