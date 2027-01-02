"""Generate BIOS GRUB choices only from an inspected, detached OSTree target."""
from pathlib import Path
import os
import re

import controller as lab
from ostree_deploy import HEX, KARGS, LINK, OfflineSysroot, parse_bls, require, run, sha256

DIRECTORY = lab.ROOT / "boot/grub"
ENV = DIRECTORY / "grubenv"
VAR = lab.ROOT / "ostree/deploy/ming/var/lib/ming"


def selections(entries, labels):
    """Only interpolate validated BLS paths and a fixed argument list into GRUB."""
    require(1 <= len(entries) == len(labels) <= 2, "unexpected BLS set")
    result = []
    for entry in entries:
        link = entry["link"]
        digest = entry["checksum"]
        require(re.fullmatch(LINK, link) and re.fullmatch(HEX, digest), "bad deployment identity")
        require(link in labels, "missing BLS binding")
        raw = parse_bls(labels[link])
        require(raw["link"] == link and raw["priority"] == entry["priority"], "BLS switch")
        paths = ["/boot/" + re.sub(r"^/boot/", "/", raw[key]).lstrip("/") for key in ("linux", "initrd")]
        result.append((digest, link, *paths))
    require(len({item[0] for item in result}) == len(result), "duplicate deployment")
    return result


def config(rows):
    default = rows[0][0]
    trial = rows[1][0] if len(rows) == 2 else None
    lines = [
        "set timeout=0",
        "set root=hd0",
        f"set default=ming-{default}",
        "set ming_choice=default",
        "set next_entry=missing",
        "if ! load_env -f (hd0)/boot/grub/grubenv next_entry; then echo MING_GRUB_BAD_ENV; halt; fi",
        'if [ -n "$next_entry" ]; then',
    ]
    if trial:
        lines += [
            f'  if [ "$next_entry" != "{trial}" ]; then echo MING_GRUB_UNKNOWN; halt; fi',
            "  set next_entry=",
            "  if ! save_env -f (hd0)/boot/grub/grubenv next_entry; then echo MING_GRUB_WRITE; halt; fi",
            "  set next_entry=missing",
            "  if ! load_env -f (hd0)/boot/grub/grubenv next_entry; then echo MING_GRUB_READ; halt; fi",
            '  if [ -n "$next_entry" ]; then echo MING_GRUB_STALE; halt; fi',
            "  echo MING_GRUB_CONSUMED",
            "  set ming_choice=once",
            f"  set default=ming-{trial}",
        ]
    else:
        lines += ["  echo MING_GRUB_UNKNOWN", "  halt"]
    lines += ["fi", "export ming_choice"]
    for digest, link, kernel, ramdisk in rows:
        lines += [
            f"menuentry 'Ming QA {digest[:12]}' --id 'ming-{digest}' {{",
            f'  echo "MING_GRUB_PICK $ming_choice {digest[:12]}"',
            f"  linux (hd0){kernel} {' '.join(KARGS)} ming.phase=grub ostree={link}",
            f"  initrd (hd0){ramdisk}",
            "  boot",
            "}",
        ]
    return "\n".join(lines) + "\n"


def next_entry():
    value = run("grub-editenv", ENV, "list")
    require(re.fullmatch(rf"next_entry=(?:{HEX})?", value), "invalid or unexpected environment")
    return value.split("=", 1)[1]


def stage_grub(stage):
    sysroot = OfflineSysroot(lab.ROOT)
    entries = sysroot.entries()
    labels = {}
    for path in (lab.ROOT / "boot/loader/entries").glob("*.conf"):
        text = path.read_text()
        labels[parse_bls(text)["link"]] = text
    rows = selections(entries, labels)
    for entry in entries:
        require(entry["linux"] == sha256(lab.LAB / "kernel")
                and entry["initrd"] == sha256(lab.LAB / "initrd"), "unexpected boot assets")
    DIRECTORY.mkdir(mode=0o700, exist_ok=True)
    require(DIRECTORY.resolve() == DIRECTORY, "unsafe synthetic boot directory")
    if stage == "seed":
        require(not ENV.exists() and not ENV.is_symlink(), "environment already exists")
        run("grub-editenv", ENV, "create")
    else:
        require(not next_entry(), "GRUB did not consume one-shot selection")
    candidate = DIRECTORY / ".ming-new"
    with candidate.open("x") as stream:
        stream.write(config(rows))
        stream.flush()
        os.fsync(stream.fileno())
    run("grub-script-check", candidate)
    os.replace(candidate, DIRECTORY / "ming.cfg")
    os.sync()
    selected = "" if stage == "seed" else rows[1][0]
    run("grub-editenv", ENV, "set", "next_entry=" + selected)
    os.sync()
    require(next_entry() == selected, "one-shot write failed")
    lab.event("grub-" + stage, default=rows[0][0], next_entry=selected,
              cfg_sha256=sha256(DIRECTORY / "ming.cfg"), entries=entries)


def check_health(phase, expected):
    require(not next_entry(), "unconsumed trial")
    require((VAR / "grub-step").read_text().strip() == phase
            and (VAR / "grub-health").read_text().strip() == f"{phase} {expected}",
            "no matching guest health receipt")
    lab.event("health-" + phase, commit=expected, next_entry="")


def main(stage):
    import json
    import sys
    from ostree_deploy import require_maintenance_guest
    require_maintenance_guest(lab.ROOT)
    require(Path.cwd() == lab.LAB and len(sys.argv) == 2, "wrong maintenance environment")
    if stage == "seed":
        lab.prepare()
        stage_grub(stage)
        return
    a, b = [entry["checksum"] for entry in json.loads((lab.LAB / "plan.json").read_bytes())]
    expected = {"cut": ("first", a), "capacity": ("first", a), "update": ("recover", a),
                "retry": ("fallback", a),
                "promote": ("trial", b), "audit": ("return", b)}
    check_health(*expected[stage])
    if stage == "capacity":
        from capacity import exercise
        from ostree_deploy import Release
        old, new = [Release(**item) for item in json.loads((lab.LAB / "plan.json").read_bytes())]
        exercise(lab.ROOT, old, new, lab.serve, lab.event)
        return
    if stage in ("cut", "update", "promote"):
        lab.upgrade(stage)
    if stage == "audit":
        sysroot = OfflineSysroot(lab.ROOT)
        sysroot.command("fsck", "--quiet")
        require([e["checksum"] for e in sysroot.entries()] == [b, a], "default changed")
        lab.event("grub-audit", default=b, prior=a, next_entry="", repo_fsck=True)
    else:
        stage_grub(stage)


if __name__ == "__main__":
    import sys
    main(sys.argv[1])
