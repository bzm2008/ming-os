#!/usr/bin/env python3
"""Fail-closed readback of the actual unpacked ISO27 firmware payload.

Run only on an isolated root. APT signature verification is the provenance
gate; dpkg's recorded file hashes detect unexpected removal/modification
during subsequent image staging and compression. This does not test radios.
"""
import hashlib
import json
from pathlib import Path
import re
import sys


REQUIRED = {
    "wireless-regdb", "bluez-firmware", "firmware-mediatek", "firmware-libertas",
    "firmware-misc-nonfree", "firmware-iwlwifi", "firmware-realtek",
    "firmware-atheros", "firmware-brcm80211",
}
PAYLOADS = {
    "firmware-mediatek": ("usr/lib/firmware/mediatek/mt7601u.bin",
                          "usr/lib/firmware/mediatek/mt7610u.bin"),
    "firmware-libertas": ("usr/lib/firmware/libertas/usb8388_v9.bin",
                          "usr/lib/firmware/mrvl/usb8766_uapsta.bin"),
    "bluez-firmware": ("usr/lib/firmware/BCM2033-FW.bin",
                       "usr/lib/firmware/brcm/BCM43430A1.hcd"),
}
FORBIDDEN = {"firmware-b43-installer", "firmware-b43legacy-installer", "broadcom-sta-dkms"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_at(root, relative):
    """Only nonempty files contained in the isolated root."""
    path = root / relative
    try:
        real = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"missing payload: {relative}") from exc
    require(real.is_relative_to(root) and real.is_file() and
            real.stat().st_size > 0 and not real.stat().st_mode & 0o022,
            f"invalid payload: {relative}")
    return real


def installed(root):
    status = file_at(root, "var/lib/dpkg/status").read_text()
    result = {}
    for paragraph in status.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if not line.startswith((" ", "\t")) and ": " in line)
        name = fields.get("Package")
        if name and fields.get("Status") == "install ok installed":
            require(name not in FORBIDDEN and not re.fullmatch(
                r"(?:rtl|rtw|r8|broadcom|wl|wireless|mt76)[a-z0-9.+-]*-dkms", name),
                f"forbidden radio package installed: {name}")
            if name in REQUIRED or name == "bluez":
                require(name not in result, f"duplicate installed package: {name}")
                require(fields.get("Version") and fields.get("Architecture"),
                        f"invalid package metadata: {name}")
                result[name] = {key: fields[key] for key in ("Version", "Architecture")}
                result[name]["installed_size_kib"] = int(fields.get("Installed-Size", "0"))
    for name in REQUIRED | {"bluez"}:
        require(name in result, f"required radio package not installed: {name}")
    return result


def readback_payload(root, name, samples):
    notice = [f"usr/share/doc/{name}/copyright"]
    if name == "bluez-firmware":
        notice.append("usr/share/doc/bluez-firmware/BCM-LEGAL.txt")
    sumfile = file_at(root, f"var/lib/dpkg/info/{name}.md5sums")
    relevant = {}
    for line in sumfile.read_text().splitlines():
        digest, relative = line.split(None, 1)
        if relative.startswith("usr/lib/firmware/") or relative in notice:
            require(re.fullmatch(r"[0-9a-f]{32}", digest) and relative not in relevant,
                    f"invalid package hash entry: {name} {relative}")
            data = file_at(root, relative).read_bytes()
            require(hashlib.md5(data, usedforsecurity=False).hexdigest() == digest,
                    f"package payload changed: {name} {relative}")
            relevant[relative] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    for relative in list(samples) + notice:
        require(relative in relevant, f"required payload not listed: {name} {relative}")
    # Package MD5 records do not cover symlinks. Verify package-owned firmware
    # links explicitly too, preventing a dangling alias after image slimming.
    listing = file_at(root, f"var/lib/dpkg/info/{name}.list")
    listed = set()
    symlinks = {}
    for line in listing.read_text().splitlines():
        if not line.startswith("/usr/lib/firmware/"):
            continue
        relative = line.removeprefix("/")
        path = root / relative
        require(path.exists(), f"missing package payload: {name} {relative}")
        if path.is_symlink():
            data = file_at(root, relative).read_bytes()
            symlinks[relative] = hashlib.sha256(data).hexdigest()
        elif path.is_dir():
            continue
        else:
            require(relative in relevant, f"firmware payload has no package hash: {name} {relative}")
        listed.add(relative)
    firmware = {relative: value for relative, value in relevant.items()
                if relative.startswith("usr/lib/firmware/")}
    require(set(firmware) <= listed, f"package listing incomplete: {name}")
    return {
        "firmware_files": len(firmware),
        "firmware_file_bytes": sum(item["size"] for item in firmware.values()),
        "firmware_symlinks": symlinks,
        "firmware_sha256": {relative: item["sha256"] for relative, item in firmware.items()},
        "notice_sha256": {relative: relevant[relative]["sha256"] for relative in notice},
    }


def audit(root):
    root = Path(root)
    require(root.is_absolute() and root.is_dir() and root.resolve() == root
            and root != Path("/"), "isolated extracted root required")
    packages = installed(root)
    # BCM203x notice conditions require the BlueZ tools to accompany firmware.
    bluez_info = "var/lib/dpkg/info/bluez.md5sums"
    if not (root / bluez_info).exists():
        bluez_info = f'var/lib/dpkg/info/bluez:{packages["bluez"]["Architecture"]}.md5sums'
    bluez_sums = file_at(root, bluez_info).read_text()
    bluez_files = {}
    required_tools = {"usr/bin/bluetoothctl", "usr/bin/btattach", "usr/bin/btmgmt",
                      "usr/bin/hciattach", "usr/bin/hciconfig", "usr/bin/hcitool",
                      "usr/libexec/bluetooth/bluetoothd", "usr/share/doc/bluez/copyright"}
    for line in bluez_sums.splitlines():
        digest, relative = line.split(None, 1)
        if relative.startswith("usr/bin/") or relative in required_tools:
            tool = file_at(root, relative)
            data = tool.read_bytes()
            require((relative.startswith("usr/share/doc/") or tool.stat().st_mode & 0o111)
                    and hashlib.md5(data, usedforsecurity=False).hexdigest() == digest,
                    f"BlueZ companion tool/notice changed: {relative}")
            bluez_files[relative] = hashlib.sha256(data).hexdigest()
    require(required_tools <= bluez_files.keys(), "BlueZ companion tools/notice missing")
    bluez_tool = {"files_sha256": bluez_files, "version": packages["bluez"]["Version"]}
    # b43 firmware extraction remains an independent, informed on-device
    # option, never a build-time or image payload.
    for firmware_root in (root / "usr/lib/firmware", root / "lib/firmware"):
        require(not firmware_root.exists() or firmware_root.resolve().is_relative_to(root),
                "firmware path escapes extracted root")
        for name in ("b43", "b43legacy", "b43-open"):
            path = firmware_root / name
            require(not path.is_symlink() and
                    (not path.exists() or (path.is_dir() and not any(path.iterdir()))),
                    f"b43 firmware must not be bundled: {path}")
    payloads = {name: readback_payload(root, name, samples)
                for name, samples in PAYLOADS.items()}
    return {
        "ok": True,
        "packages": {name: packages[name] for name in sorted(REQUIRED)},
        "payloads": payloads,
        "bluez_tool": bluez_tool,
        "physical_radio_tested": False,
        "b43_firmware_bundled": False,
        "wireless_dkms_bundled": False,
    }


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: radio_firmware_check.py /absolute/extracted-root")
    print(json.dumps(audit(Path(sys.argv[1])), indent=2, sort_keys=True))
