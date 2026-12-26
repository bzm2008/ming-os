"""Independently check exported Ming 27 Alpha 4 media and both VM evidence sets."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_boot(folder, name, firmware, iso=None):
    path = folder / (name + "-media.json")
    media = read(path)
    expected = [{"name": "disposable.qcow2", "type": "qcow2", "readonly": False}]
    if iso:
        expected.append({"name": iso.name, "type": "raw", "readonly": True})
    require(media["phase"] == name and media["firmware"] == firmware
            and media["network"] == "none" and media["memory_mib"] == 4096
            and sorted(media["drives"], key=lambda item: item["name"]) == expected, str(path))


def check_action(folder, action):
    reason = {"reboot": "guest-reset", "shutdown": "guest-shutdown"}[action]
    events = read(folder / (action + "-events.json"))
    require(any(event["event"] in ("SHUTDOWN", "RESET")
                and event["data"].get("guest") is True and event["data"]["reason"] == reason
                for event in events), f"{folder}: no {reason}")
    timing = read(folder / (action + "-timing.json"))
    seconds = timing["seconds"]
    require(timing["action"] == action and math.isfinite(seconds) and 0 < seconds <= 175
            and timing["slow"] is (seconds > 30), f"{folder}: bad timing")
    return seconds


def verify(media, evidence):
    receipt = read(media / "build.json")
    iso, = media.glob("ming-os-27.0.0-alpha.4-amd64.iso")
    with iso.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    require(receipt["version"] == "27.0.0-alpha.4" and receipt["profile"] == "vm-test"
            and receipt["release_eligible"] is False and receipt["iso_sha256"] == digest
            and receipt["iso_size"] == iso.stat().st_size, "media identity")
    require((media / "SHA256SUMS").read_text().split() == [digest, iso.name], "checksum file")
    package = read(media / "package-check.json")
    require(package["removed"] and package["installed"]["installed"] and
            package["store_operations"] == ["succeeded"] * 3 and not package["index_refresh"],
            "package transaction or launcher refresh failed")
    result = {"build": receipt, "package": package, "power_seconds": {}}
    for firmware in ("bios", "uefi"):
        folder = evidence / ("ming27-vm-" + firmware)
        require(read(folder / "build.json") == receipt and (folder / "passed.txt").is_file(), firmware)
        require(read(folder / "cycles.json") == {"pairs": 10, "boots": 20}, firmware)
        for name in ("recorder","papyrus","settings","tea","store","files","desktop","greeter"):
            require((folder/(name+".png")).stat().st_size > 10000, name)
        slots = read(folder/"slot-rehearsal.json")
        require(slots["build_id"] == receipt["build_id"] and slots["distinct_filesystems"] == 4 and
                slots["decisions"] == dict(simulated=True, healthy="confirmed", failed="rollback_required",
                                            fallback="rolled_back", mismatched_build_rejected=True), "slot rehearsal")
        check_boot(folder, "live", firmware, iso)
        check_boot(folder, "installed", firmware)
        check_boot(folder, "restarted", firmware)
        for action in ("reboot", "shutdown"):
            times = [check_action(folder, action)]
            for index in range(2, 11):
                name = f"cycle-{index:02d}-{action}"
                check_boot(folder / name, name, firmware)
                times.append(check_action(folder / name, action))
            result["power_seconds"][firmware + "_" + action] = times
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("media", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.media, args.evidence), indent=2))
