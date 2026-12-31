"""Runs only under the unprivileged test login, via its XDG autostart."""
import json
import os
from pathlib import Path
import pwd
import runpy
import sys
import time

HOME = Path("/home/mingtester")
LAB = HOME / ".tree-upgrade"
STEPS = (("baseline", "A", "seed"), ("fallback", "A", "recovered"), ("trial", "B", "upgraded"),
         ("rollback", "A", "returned"), ("return", "B", "persisted"), ("restored", "A", "returned"))


def main():
    assert (__debug__ and sys.platform == "linux" and os.getuid() == os.geteuid() == HOME.stat().st_uid
            and 1000 <= os.getuid() < 60000 and pwd.getpwuid(os.getuid()).pw_name == "mingtester"
            and Path.home() == HOME.resolve(strict=True) == HOME and LAB.resolve(strict=True) == LAB
            and os.environ.get("DISPLAY") and set(os.listdir("/sys/class/net")) == {"lo"}
            and not Path("/run/live/medium").exists() and not Path("/home/.ming-ota/ab-transaction.json").exists())
    os.umask(0o027)
    existing = {p.stem for p in LAB.glob("*.ok")}
    assert existing == {row[0] for row in STEPS[:len(existing)]}
    stage, slot, action = STEPS[len(existing)]
    # Never replay a failed user edit, and never infer a successful boot from
    # the host's planned order. Bind the actual version and slot after PAM.
    with (LAB / (stage + ".started")).open("x") as f:
        f.write(stage)
    time.sleep(2)
    actual = Path("/etc/ming-ota-slot").read_text().strip()
    version = Path("/etc/ming-version").read_text().strip()
    assert actual == slot and version == {"A": "27.0.0", "B": "27.0.1"}[slot]
    sys.path[:0] = ["/usr/local/lib/ming-os/ming-tools", "/usr/lib/ming-os"]
    runpy.run_path(str(LAB / "continuity.py"))["exercise"](HOME, action)
    receipt = dict(stage=stage, slot=slot, action=action, version=version, uid=os.getuid())
    if Path("/sys/firmware/efi").is_dir():
        efi = Path("/sys/firmware/efi/efivars")
        boot, = efi.glob("SecureBoot-*")
        setup, = efi.glob("SetupMode-*")
        value, mode = boot.read_bytes(), setup.read_bytes()
        assert value in (b"\x07\x00\x00\x00\x01", b"\x06\x00\x00\x00\x01")
        assert mode in (b"\x07\x00\x00\x00\x00", b"\x06\x00\x00\x00\x00")
        lockdown = Path("/sys/kernel/security/lockdown").read_text().strip()
        assert lockdown in ("none [integrity] confidentiality", "none integrity [confidentiality]")
        receipt["secure"] = dict(SecureBoot=1, SetupMode=0, lockdown=lockdown)
    with (LAB / (stage + ".ok")).open("x") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(receipt, f)
        f.flush()
        os.fsync(f.fileno())


if __name__ == "__main__":
    main()
