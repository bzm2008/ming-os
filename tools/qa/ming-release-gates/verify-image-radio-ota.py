#!/usr/bin/env python3
"""Read-only package and entry-point audit of the exact QA ISO; no network or guest execution."""
import argparse
import hashlib
import json
import re
import subprocess
import tempfile
import shutil
from pathlib import Path

RADIO = frozenset("""
network-manager network-manager-gnome wpasupplicant rfkill wireless-regdb
firmware-mediatek firmware-libertas firmware-misc-nonfree firmware-iwlwifi
firmware-realtek firmware-atheros firmware-brcm80211
""".split())
OTA = frozenset("ca-certificates curl jq minisign rsync squashfs-tools".split())


def run(*args):
    return subprocess.check_output(args, stderr=subprocess.PIPE, timeout=75)


def installed_packages(status):
    packages = set()
    for paragraph in status.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if line and not line[0].isspace() and ": " in line)
        if fields.get("Status") == "install ok installed" and "Package" in fields:
            packages.add(fields["Package"])
    return packages


def verify(iso, receipt, key):
    with iso.open("rb") as src:
        digest = hashlib.file_digest(src, "sha256").hexdigest()
    if receipt.get("iso_sha256") != digest or receipt.get("release_eligible") is not False:
        raise ValueError("ISO receipt does not match internal build")
    if shutil.disk_usage(iso.parent).free < iso.stat().st_size + 512 * 1024 ** 2:
        raise ValueError("insufficient space to inspect SquashFS without affecting VM storage")
    with tempfile.TemporaryDirectory(prefix="rootfs-audit-", dir=iso.parent) as temp:
        image = Path(temp) / "filesystem.squashfs"
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                        "/live/filesystem.squashfs", str(image)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180)
        with image.open("rb") as src:
            if src.read(4) != b"hsqs":
                raise ValueError("image does not contain the expected SquashFS")
        return verify_rootfs(image, digest, key)


def verify_rootfs(image, digest, key):
    def read(path):
        content = run("unsquashfs", "-no-progress", "-cat", str(image), path)
        if not content:
            raise ValueError(f"missing ISO payload: {path}")
        return content

    packages = installed_packages(read("var/lib/dpkg/status").decode("utf-8"))
    if missing := (RADIO | OTA) - packages:
        raise ValueError("missing installed packages: " + ", ".join(sorted(missing)))
    paths = {
        "etc/NetworkManager/conf.d/wifi-backend.conf": b"wifi.backend=wpa_supplicant",
        "etc/polkit-1/rules.d/50-ming-network.rules": b"subject.active && subject.local",
        "usr/local/bin/ming-device-control": b"nmcli",
        "usr/local/bin/ming-update": b"verify_signed_ota_manifest",
        "usr/local/bin/ming-update-gui": b"--page update",
        "usr/local/bin/ming-settings": b"ming-update",
        "etc/systemd/system/ming-update-check.timer": b"OnCalendar=",
    }
    for path, marker in paths.items():
        if marker not in read(path):
            raise ValueError(f"ISO payload contract missing: {path}")
    embedded_key = read("etc/ming-update/ota-release.minisign.pub")
    if embedded_key != key.read_bytes() or not re.search(rb"(?m)^RW[A-Za-z0-9+/=]{40,}$", embedded_key):
        raise ValueError("ISO system OTA public key is missing or differs from build source")
    return {"scope": "internal ISO composition; no WLAN association or OTA apply",
            "iso_sha256": digest, "radio_package_count": len(RADIO), "ota_package_count": len(OTA),
            "wifi_backend": "wpa_supplicant", "ota_public_key_matches_source": True,
            "software_entrypoints_checked": len(paths)}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("iso", type=Path)
    ap.add_argument("receipt", type=Path)
    ap.add_argument("public_key", type=Path)
    args = ap.parse_args()
    evidence = verify(args.iso, json.loads(args.receipt.read_text()), args.public_key)
    print("MING_QA_RADIO_OTA_IMAGE " + json.dumps(evidence, sort_keys=True))


if __name__ == "__main__":
    main()
