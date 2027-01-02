#!/usr/bin/env python3
"""Fail-closed state contract for Ming OS A/B system updates."""

import argparse
from ming_argparse import add_required_subparsers
import datetime
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile


LAYOUT_PATH = pathlib.Path("/etc/ming-update/slots.json")
PUBLIC_STATUS_PATH = pathlib.Path("/run/ming-ota-ab/status.json")
TRANSACTION_PATH = pathlib.Path("/home/.ming-ota/ab-transaction.json")
UUID_RE = re.compile(r"^[A-Fa-f0-9][A-Fa-f0-9-]{3,127}$")
VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}(?:[A-Za-z0-9._-]*)?$")
BUILD_ID_RE = re.compile(
    r"^[0-9]+(?:\.[0-9]+){0,3}-rc[0-9]+-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z$"
)
GRUB_SUBMENU = "Ming OS 高级启动"


class ContractError(ValueError):
    pass


def canonical_grub_entry(slot):
    """Return the only GRUB entry spelling written by current OTA state."""
    if slot not in ("A", "B"):
        raise ContractError(f"slot {slot} is invalid")
    return f"{GRUB_SUBMENU}>Ming OS slot {slot}"


def _slot(layout, name):
    value = layout.get("slots", {}).get(name)
    if not isinstance(value, dict):
        raise ContractError(f"slot {name} is missing")
    device = value.get("device")
    uuid = value.get("uuid")
    entry = value.get("grub_entry")
    if not isinstance(device, str) or not device.startswith("/dev/"):
        raise ContractError(f"slot {name} device is unsafe")
    if not isinstance(uuid, str) or not UUID_RE.fullmatch(uuid):
        raise ContractError(f"slot {name} UUID is invalid")
    legacy_entry = f"Ming OS slot {name}"
    canonical_entry = canonical_grub_entry(name)
    if entry == legacy_entry:
        # Read legacy receipts for compatibility, but never write them back.
        entry = canonical_entry
    if not isinstance(entry, str) or entry != canonical_entry or "\n" in entry:
        raise ContractError(f"slot {name} GRUB entry is invalid")
    return {"device": device, "uuid": uuid.lower(), "grub_entry": entry}


def _grub_entry_label(entry):
    return str(entry).rsplit(">", 1)[-1]


def validate_layout(layout):
    if not isinstance(layout, dict):
        raise ContractError("layout must be an object")
    if layout.get("schema") != 1 or layout.get("layout") != "ming-ab-v1":
        raise ContractError("unsupported A/B layout schema")
    if not isinstance(layout.get("slots"), dict) or set(layout["slots"]) != {"A", "B"}:
        raise ContractError("layout must contain exactly root slots A and B")
    slots = {name: _slot(layout, name) for name in ("A", "B")}
    if slots["A"]["uuid"] == slots["B"]["uuid"]:
        raise ContractError("root slots must use distinct filesystems")
    volumes = {}
    for name in ("boot", "home"):
        volume = layout.get(name)
        if not isinstance(volume, dict):
            raise ContractError(f"independent {name} filesystem is missing")
        device = volume.get("device")
        uuid = volume.get("uuid")
        if not isinstance(device, str) or not device.startswith("/dev/"):
            raise ContractError(f"{name} device is unsafe")
        if not isinstance(uuid, str) or not UUID_RE.fullmatch(uuid):
            raise ContractError(f"{name} UUID is invalid")
        volumes[name] = {"device": device, "uuid": uuid.lower()}
    all_uuids = {slots["A"]["uuid"], slots["B"]["uuid"],
                 volumes["boot"]["uuid"], volumes["home"]["uuid"]}
    if len(all_uuids) != 4:
        raise ContractError("root, boot and home filesystems must all be distinct")
    return {"schema": 1, "layout": "ming-ab-v1", "slots": slots,
            "boot": volumes["boot"], "home": volumes["home"]}


def layout_status(layout, root_uuid, home_uuid, boot_uuid):
    checked = validate_layout(layout)
    root_uuid = (root_uuid or "").lower()
    home_uuid = (home_uuid or "").lower()
    boot_uuid = (boot_uuid or "").lower()
    active = [name for name, slot in checked["slots"].items() if slot["uuid"] == root_uuid]
    if len(active) != 1:
        raise ContractError("mounted root does not identify exactly one managed slot")
    if home_uuid != checked["home"]["uuid"]:
        raise ContractError("mounted /home does not match the managed home filesystem")
    if boot_uuid != checked["boot"]["uuid"]:
        raise ContractError("mounted /boot does not match the shared boot filesystem")
    active_slot = active[0]
    inactive_slot = "B" if active_slot == "A" else "A"
    return {
        "ready": True,
        "strategy": "ab_slot",
        "active_slot": active_slot,
        "inactive_slot": inactive_slot,
        "active": checked["slots"][active_slot],
        "inactive": checked["slots"][inactive_slot],
        "boot": checked["boot"],
        "home": checked["home"],
    }


def validate_identity(version, build_id):
    if not VERSION_RE.fullmatch(version or ""):
        raise ContractError("target version is invalid")
    numeric = re.match(r"[0-9]+(?:\.[0-9]+){1,3}", version).group()
    numbers = tuple(int(part) for part in numeric.split('.'))
    numbers += (0,) * (4 - len(numbers))
    if numbers >= (26, 4, 5, 0):
        if not re.fullmatch(
                r"[0-9]+(?:\.[0-9]+){1,3}(?:-?(?:alpha|preview|pre|beta|rc)(?:[.-]?[0-9]+)?)?",
                version):
            raise ContractError("target version is invalid")
        pattern = (re.escape(numeric.replace('.', ''))
                   + r"-[A-Za-z0-9][A-Za-z0-9._-]*-[A-Fa-f0-9]{7,40}-[0-9]{8}T[0-9]{6}Z")
        if not re.fullmatch(pattern, build_id or ""):
            raise ContractError("target build id is invalid")
    elif build_id and not BUILD_ID_RE.fullmatch(build_id):
        raise ContractError("target build id is invalid")


def begin_transaction(layout, active_slot, target_slot, version, checksum, build_id=""):
    checked = validate_layout(layout)
    if active_slot not in ("A", "B") or target_slot not in ("A", "B"):
        raise ContractError("transaction slot is invalid")
    if active_slot == target_slot:
        raise ContractError("target must be the inactive slot")
    validate_identity(version, build_id)
    if not re.fullmatch(r"[A-Fa-f0-9]{64}", checksum or ""):
        raise ContractError("target checksum is invalid")
    return {
        "schema": 1,
        "status": "pending",
        "previous_slot": active_slot,
        "target_slot": target_slot,
        "previous_entry": checked["slots"][active_slot]["grub_entry"],
        "target_entry": checked["slots"][target_slot]["grub_entry"],
        "version": version,
        "build_id": build_id or "",
        "checksum": checksum.lower(),
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def observe_boot(transaction, current_slot, healthy, current_build_id=""):
    if not isinstance(transaction, dict) or transaction.get("status") not in ("pending", "rollback_required"):
        raise ContractError("no pending A/B transaction")
    previous = transaction.get("previous_slot")
    target = transaction.get("target_slot")
    if current_slot == previous:
        result = {**transaction, "status": "rolled_back", "boot_target": previous}
    elif current_slot != target:
        raise ContractError("current slot is outside the pending transaction")
    elif transaction.get("status") == "rollback_required":
        result = {**transaction, "status": "rollback_required", "boot_target": previous}
    else:
        if not transaction.get("build_id"):
            raise ContractError("target transaction build id is missing")
        if not current_build_id:
            raise ContractError("current build id is missing")
        if current_build_id != transaction["build_id"]:
            raise ContractError("current build id does not match target transaction")
        if healthy:
            result = {**transaction, "status": "confirmed", "boot_target": target}
        else:
            result = {**transaction, "status": "rollback_required", "boot_target": previous}
    result["observed_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return result


def force_rollback(transaction, reason):
    if not isinstance(transaction, dict) or transaction.get("status") not in (
            "pending", "rollback_required"):
        raise ContractError("no rollback-capable A/B transaction")
    previous = transaction.get("previous_slot")
    previous_entry = transaction.get("previous_entry")
    if previous not in ("A", "B"):
        raise ContractError("previous slot identity is invalid")
    canonical_entry = canonical_grub_entry(previous)
    if previous_entry not in (canonical_entry, f"Ming OS slot {previous}"):
        raise ContractError("previous slot identity is invalid")
    return {
        **transaction,
        # Legacy receipts are accepted for reading but never propagated.
        "previous_entry": canonical_entry,
        "status": "rollback_required",
        "boot_target": previous,
        "failure_reason": str(reason or "health check failed")[:512],
        "observed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def _write_text_atomic(path, text, mode):
    path = pathlib.Path(path)
    if path.is_symlink():
        raise ContractError(f"unsafe target path: {path}")
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prepare_slot_root(root, layout, target_slot):
    checked = validate_layout(layout)
    if target_slot not in ("A", "B"):
        raise ContractError("target slot is invalid")
    root = pathlib.Path(root)
    etc = root / "etc"
    fstab = etc / "fstab"
    if root.is_symlink() or etc.is_symlink() or fstab.is_symlink() or not etc.is_dir():
        raise ContractError("inactive root has an unsafe etc/fstab path")
    existing = fstab.read_text(encoding="utf-8") if fstab.exists() else ""
    kept = []
    for line in existing.splitlines():
        fields = line.split()
        if line.lstrip().startswith("#") or len(fields) < 2 or fields[1] not in ("/", "/boot", "/home"):
            kept.append(line)
    kept.extend([
        f'UUID={checked["slots"][target_slot]["uuid"]} / ext4 defaults 0 1',
        f'UUID={checked["boot"]["uuid"]} /boot ext4 defaults 0 2',
        f'UUID={checked["home"]["uuid"]} /home ext4 defaults 0 2',
    ])
    temporary = etc / f".fstab.ming-ab.{os.getpid()}"
    temporary.write_text("\n".join(kept).rstrip() + "\n", encoding="utf-8")
    os.chmod(temporary, 0o644)
    os.replace(temporary, fstab)
    marker = etc / "ming-ota-slot"
    if marker.is_symlink():
        raise ContractError("inactive root slot marker is unsafe")
    marker.write_text(target_slot + "\n", encoding="ascii")
    os.chmod(marker, 0o644)
    update_config = etc / "ming-update"
    if update_config.is_symlink():
        raise ContractError("inactive root OTA config directory is unsafe")
    update_config.mkdir(mode=0o755, exist_ok=True)
    _write_atomic(update_config / "slots.json", checked)
    os.chmod(update_config / "slots.json", 0o600)
    ready = update_config / "ota-ready"
    if ready.is_symlink():
        raise ContractError("inactive root OTA-ready marker is unsafe")
    descriptor, temporary = tempfile.mkstemp(prefix=".ota-ready.", dir=update_config)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write("ming-ab-v1\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, ready)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

    grub_dir = etc / "grub.d"
    defaults_dir = etc / "default" / "grub.d"
    for directory in (grub_dir, defaults_dir):
        if directory.is_symlink():
            raise ContractError("inactive root GRUB directory is unsafe")
        directory.mkdir(mode=0o755, parents=True, exist_ok=True)

    def entry(label, name, arguments):
        slot = checked["slots"][name]
        return [
            f"menuentry '{label}' --class ming --class gnu-linux --class os {{",
            f"    search --no-floppy --fs-uuid --set=root {checked['boot']['uuid']}",
            f"    linux /ming-slots/{name}/vmlinuz root=UUID={slot['uuid']} ro {arguments}",
            f"    initrd /ming-slots/{name}/initrd.img",
            "}",
        ]

    graphical = "quiet splash systemd.show_status=auto"
    text = "nosplash systemd.show_status=true"
    grub_lines = entry("Ming OS", target_slot, graphical)
    grub_lines.append("submenu 'Ming OS 高级启动' --class ming --class gnu-linux --class os {")
    # Preserve the original slot labels/order used by grub-reboot and rollback.
    # Text diagnostics are extra entries, never automatic rollback targets.
    for arguments, suffix in ((graphical, ""), (text, " - Show startup messages")):
        for name in ("A", "B"):
            label = _grub_entry_label(checked["slots"][name]["grub_entry"])
            grub_lines.extend("    " + line for line in entry(label + suffix, name, arguments))
    grub_lines.append("}")
    grub_script = "#!/bin/sh\nset -e\ncat <<'EOF'\n" + "\n".join(grub_lines) + "\nEOF\n"
    _write_text_atomic(grub_dir / "09_ming_os", grub_script, 0o755)

    defaults_path = defaults_dir / "10-ming-os.cfg"
    existing_defaults = defaults_path.read_text(encoding="utf-8") if defaults_path.exists() else ""
    kept_defaults = [
        line for line in existing_defaults.splitlines()
        if not line.startswith("GRUB_DEFAULT=") and not line.startswith("GRUB_SAVEDEFAULT=")
    ]
    kept_defaults = [line for line in kept_defaults if not line.startswith("GRUB_DISABLE_SUBMENU=")]
    kept_defaults.extend(["GRUB_DEFAULT=saved", "GRUB_SAVEDEFAULT=false", "GRUB_DISABLE_SUBMENU=false"])
    _write_text_atomic(defaults_path, "\n".join(kept_defaults).rstrip() + "\n", 0o644)


def _load_regular(path):
    path = pathlib.Path(path)
    if path.is_symlink() or not path.is_file():
        raise ContractError(f"contract file is missing or unsafe: {path}")
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _write_atomic(path, value):
    path = pathlib.Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _mount_uuid(path):
    result = subprocess.run(
        ["findmnt", "-nro", "UUID", "-T", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=5, check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def current_status(layout_path=LAYOUT_PATH):
    return layout_status(
        _load_regular(layout_path), _mount_uuid("/"), _mount_uuid("/home"),
        _mount_uuid("/boot"),
    )


def command_status(args):
    print(json.dumps(current_status(args.layout), ensure_ascii=True))


def current_boot_id():
    value = pathlib.Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    if not re.fullmatch("[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", value):
        raise ContractError("invalid boot identity")
    return value


def _public_mounts():
    # UUIDs of mounted filesystems are already visible through findmnt.
    return {name: _mount_uuid(path).lower() for name, path in
            (("root", "/"), ("home", "/home"), ("boot", "/boot"))}


def _trusted_directory(path, owner_uid, owner_gid):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid
            or info.st_gid != owner_gid or stat.S_IMODE(info.st_mode) & 0o022):
        raise ContractError("A/B status directory is unsafe")


def _trusted_file(path, mode, owner_uid, owner_gid):
    path = pathlib.Path(path)
    _trusted_directory(path.parent, owner_uid, owner_gid)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid
            or info.st_gid != owner_gid or stat.S_IMODE(info.st_mode) != mode):
        raise ContractError("A/B status file is unsafe")
    return info


def _layout_fingerprint(path, owner_uid, owner_gid):
    # Normal users may stat, but cannot read, the root-only layout.
    info = _trusted_file(path, 0o600, owner_uid, owner_gid)
    return {key: getattr(info, "st_" + key) for key in
            ("dev", "ino", "size", "mtime_ns", "ctime_ns")}


def _publish_status(layout, summary, *, owner_uid=0, owner_gid=0):
    """Root-only boot service; publish a bounded projection, never the layout."""
    layout, summary = pathlib.Path(layout), pathlib.Path(summary)
    _trusted_directory(summary.parent, owner_uid, owner_gid)
    # A failed refresh must not leave an old positive witness behind.
    summary.unlink(missing_ok=True)
    fingerprint = _layout_fingerprint(layout, owner_uid, owner_gid)
    mounts = _public_mounts()
    checked = layout_status(_load_regular(layout), mounts["root"], mounts["home"], mounts["boot"])
    if fingerprint != _layout_fingerprint(layout, owner_uid, owner_gid) or mounts != _public_mounts():
        raise ContractError("A/B layout changed during verification")
    payload = {"schema": 1, "boot_id": current_boot_id(), "layout_stat": fingerprint,
               "mount_uuids": mounts, "active_slot": checked["active_slot"],
               "inactive_slot": checked["inactive_slot"]}
    _write_text_atomic(summary, json.dumps(payload, ensure_ascii=True) + "\n", 0o644)


def _read_public_status(layout, summary, *, owner_uid=0, owner_gid=0):
    """Unprivileged status only; never used by the privileged staging engine."""
    layout, summary = pathlib.Path(layout), pathlib.Path(summary)
    try:
        fingerprint = _layout_fingerprint(layout, owner_uid, owner_gid)
        file_info = _trusted_file(summary, 0o644, owner_uid, owner_gid)
        descriptor = os.open(summary, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, encoding="utf-8") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino, opened.st_mode, opened.st_uid, opened.st_gid) != (
                    file_info.st_dev, file_info.st_ino, file_info.st_mode, file_info.st_uid, file_info.st_gid):
                raise ContractError("A/B status changed while opening")
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ContractError("A/B status is too large")
        payload = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise ContractError("A/B status unavailable or invalid") from exc
    if (not isinstance(payload, dict)
            or set(payload) != {"schema", "boot_id", "layout_stat", "mount_uuids", "active_slot", "inactive_slot"}
            or type(payload["schema"]) is not int or payload["schema"] != 1
            or payload["boot_id"] != current_boot_id()
            or payload["layout_stat"] != fingerprint
            or payload["layout_stat"] != _layout_fingerprint(layout, owner_uid, owner_gid)
            or payload["mount_uuids"] != _public_mounts()
            or not isinstance(payload["mount_uuids"], dict)
            or set(payload["mount_uuids"]) != {"root", "home", "boot"}
            or any(not isinstance(v, str) or not UUID_RE.fullmatch(v)
                   for v in payload["mount_uuids"].values())
            or len(set(payload["mount_uuids"].values())) != 3
            or (payload["active_slot"], payload["inactive_slot"]) not in (("A", "B"), ("B", "A"))):
        raise ContractError("A/B status is stale or invalid")
    return {"ready": True, "strategy": "ab_slot", "active_slot": payload["active_slot"],
            "inactive_slot": payload["inactive_slot"]}


def command_publish_status(args):
    if os.geteuid() != 0 or pathlib.Path(args.layout) != LAYOUT_PATH:
        raise ContractError("fixed root A/B status publisher only")
    _publish_status(LAYOUT_PATH, PUBLIC_STATUS_PATH)


def command_public_status(args):
    if pathlib.Path(args.layout) != LAYOUT_PATH:
        raise ContractError("fixed A/B status reader only")
    print(json.dumps(_read_public_status(LAYOUT_PATH, PUBLIC_STATUS_PATH), ensure_ascii=True))


def command_begin(args):
    status = current_status(args.layout)
    if args.target != status["inactive_slot"]:
        raise ContractError("requested target is not the detected inactive slot")
    transaction = begin_transaction(
        _load_regular(args.layout), status["active_slot"], args.target,
        args.version, args.checksum, args.build_id,
    )
    # During later upgrades the health timer is already running on A.
    # Preserve the pending transaction until the machine actually reboots.
    transaction["staged_boot_id"] = current_boot_id()
    _write_atomic(args.transaction, transaction)
    print(json.dumps(transaction, ensure_ascii=True))


def command_observe(args):
    status = current_status(args.layout)
    transaction = _load_regular(args.transaction)
    if (transaction.get("status") == "pending"
            and status["active_slot"] == transaction.get("previous_slot")
            and transaction.get("staged_boot_id") and transaction["staged_boot_id"] == current_boot_id()):
        # A timer tick in the staging session is not a return from GRUB.
        print(json.dumps(transaction, ensure_ascii=True))
        return
    current_build_id = args.build_id
    if not current_build_id:
        try:
            payload = _load_regular("/etc/ming-os-build.json")
            current_build_id = str(payload.get("build_id") or "")
        except (ContractError, OSError, json.JSONDecodeError):
            current_build_id = ""
    result = observe_boot(
        transaction, status["active_slot"], args.health == "healthy", current_build_id
    )
    _write_atomic(args.transaction, result)
    print(json.dumps(result, ensure_ascii=True))


def command_prepare_root(args):
    prepare_slot_root(args.root, _load_regular(args.layout), args.target)


def command_force_rollback(args):
    transaction = _load_regular(args.transaction)
    result = force_rollback(transaction, args.reason)
    _write_atomic(args.transaction, result)
    print(json.dumps(result, ensure_ascii=True))


def build_parser():
    parser = argparse.ArgumentParser(description="Ming OS A/B OTA contract")
    parser.add_argument("--layout", default=str(LAYOUT_PATH))
    parser.add_argument("--transaction", default=str(TRANSACTION_PATH))
    commands = add_required_subparsers(parser, "command")
    identity = commands.add_parser("validate-identity")
    identity.add_argument("--version", required=True)
    identity.add_argument("--build-id", required=True)
    identity.set_defaults(handler=lambda args: validate_identity(args.version, args.build_id))
    status = commands.add_parser("status")
    status.set_defaults(handler=command_status)
    public_status = commands.add_parser("public-status")
    public_status.set_defaults(handler=command_public_status)
    publish_status = commands.add_parser("publish-status")
    publish_status.set_defaults(handler=command_publish_status)
    begin = commands.add_parser("begin")
    begin.add_argument("--target", required=True, choices=("A", "B"))
    begin.add_argument("--version", required=True)
    begin.add_argument("--checksum", required=True)
    begin.add_argument("--build-id", default="")
    begin.set_defaults(handler=command_begin)
    observe = commands.add_parser("observe-boot")
    observe.add_argument("--health", required=True, choices=("healthy", "failed"))
    observe.add_argument("--build-id", default="")
    observe.set_defaults(handler=command_observe)
    prepare = commands.add_parser("prepare-root")
    prepare.add_argument("--root", required=True)
    prepare.add_argument("--target", required=True, choices=("A", "B"))
    prepare.set_defaults(handler=command_prepare_root)
    rollback = commands.add_parser("force-rollback")
    rollback.add_argument("--reason", default="health check failed")
    rollback.set_defaults(handler=command_force_rollback)
    return parser


def main():
    args = build_parser().parse_args()
    try:
        args.handler(args)
    except (ContractError, OSError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print(f"ming-ota-ab: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
