"""Inspect a compressed Debian root only, never probe host hardware or load modules."""
from pathlib import Path
import hashlib
import json
import subprocess
import sys

# Reference IDs identify device families, not a particular user's unit.
PCI = {"i915": ("2a02",), "iwl4965": ("4229", "4230"), "e1000e": ("1049",)}
MODULES = (*PCI, "iwlegacy", "snd_hda_intel", "snd_hda_codec_analog",
           "psmouse", "thinkpad_acpi", "battery", "ahci")
FW = "iwlwifi-4965-2.ucode"


def match(name, aliases):
    if name in PCI:
        return [a for a in aliases if any("v00008086d0000" + i in a.lower() for i in PCI[name])]
    if name == "snd_hda_codec_analog":
        return [a for a in aliases if "11d41984" in a.lower()]
    return []


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def info(kernel, name, key):
    proc = subprocess.run(["/usr/sbin/modinfo", "-k", kernel, "-F", key, name],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
    return proc.stdout.decode().splitlines() if proc.returncode == 0 else []


def module(kernel, name):
    paths = info(kernel, name, "filename")
    record = dict(present=False, reference_aliases=[])
    if len(paths) != 1:
        return record
    filename, = paths
    base = Path("/usr/lib/modules", kernel)
    if filename == "(builtin)":
        builtin = base / "modules.builtin"
        record.update(present=any(Path(line).stem.replace("-", "_") == name
                                  for line in builtin.read_text().splitlines()),
                      builtin=True, metadata_sha256=digest(builtin))
    else:
        path = Path(filename).resolve(strict=True)
        if not path.is_file() or base not in path.parents:
            raise ValueError("unexpected module path")
        record.update(present=path.stat().st_size > 0, path=str(path), sha256=digest(path), builtin=False)
    record["reference_aliases"] = match(name, info(kernel, name, "alias"))
    if name == "iwl4965":
        record["firmware_requested"] = FW in info(kernel, name, "firmware")
        record["uses_iwlegacy"] = "iwlegacy" in ",".join(info(kernel, name, "depends")).split(",")
    return record


def main():
    if not __debug__ or not sys.flags.isolated:
        raise SystemExit("isolated compressed root evaluation only")
    identity = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    if identity["version"] not in ("27.0.2","27.0.3") or identity["profile"] != "release-candidate":
        raise SystemExit("unexpected candidate")
    kernel, = [p.name for p in Path("/usr/lib/modules").iterdir() if (p/"modules.dep").is_file()]
    mods = {name: module(kernel, name) for name in MODULES}
    tools = {}
    for name in ("upower", "brightnessctl", "aplay", "wpctl"):
        path = Path("/usr/bin", name)
        tools[name] = {"present": path.is_file() and bool(path.stat().st_mode & 0o111)}
        if tools[name]["present"]:
            tools[name]["sha256"] = digest(path)
    firmware = Path("/usr/lib/firmware") / FW
    fw = dict(present=firmware.is_file() and firmware.stat().st_size > 0, filename=FW)
    if fw["present"]:
        fw.update(sha256=digest(firmware), bytes=firmware.stat().st_size)
    versions = {}
    for package in ("firmware-iwlwifi", "brightnessctl", "upower", "xserver-xorg-input-libinput",
                    "pipewire", "wireplumber", "alsa-utils"):
        row = subprocess.run(["/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", package],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
        versions[package] = row.stdout.decode().strip() if not row.returncode else None
    print(json.dumps(dict(scope="X61 7673 component inventory only", source=identity["source_commit"],
        build_id=identity["build_id"], kernel=kernel, modules=mods, firmware=fw,
        programs=tools, packages=versions, physical_device=False, cpuid_tested=False,
        driver_loaded=False, suspend_tested=False, brightness_tested=False, rf_connected=False,
        audio_tested=False, trackpoint_tested=False), indent=2))


if __name__ == "__main__":
    main()
