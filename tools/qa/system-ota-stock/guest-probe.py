#!/usr/bin/env python3
"""Guest probe for a disposable stock Ming OS installation; no production endpoints."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import ssl
import subprocess
import time
import urllib.request

LAB = Path("/opt/ming-ota-qa-fixture")
SOURCE = "26.4.0.1"
TARGET = "26.4.0.2-qa"
STATE = Path("/var/lib/ming-update")
MARKER = Path("/usr/share/ming-os/ota-qa-marker.txt")
CANARY = Path("/home/.ming-ota-qa-preserved")
BASE = "https://10.0.2.4:4444/"
CLIENT_HASH = "3bf60a6d337e2b5f8482767adb7d9b83582d5129bef5f649a9ff52340c3d66b3"

def sh(*argv):
    return subprocess.check_output(argv, text=True, timeout=20).strip()

def read(path):
    return Path(path).read_text().strip()

def emit(event, **evidence):
    with open("/dev/ttyS0", "w", buffering=1) as serial:
        serial.write("MING_OTA_QA " + json.dumps({"event": event, **evidence}, sort_keys=True) + "\n")

def snapshot():
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
    return dict(version=read("/etc/ming-version"), boot=read("/proc/sys/kernel/random/boot_id"),
                root=sh("findmnt", "-n", "-o", "SOURCE", "/"), grub=sh("grub-editenv", "/boot/grub/grubenv", "list"),
                canary=digest(CANARY), marker=digest(MARKER),
                states=sorted(json.loads(f.read_text())["state"] for f in (STATE/"transactions").glob("*/state.json")))

def require(ok, gate):
    if not ok:
        raise AssertionError("guest_gate:"+gate)

def guest_block_layout(rows, sysfs=Path("/sys")):
    disks=[line.split()[0] for line in rows.splitlines() if line.split() and line.split()[-1]=="disk"]
    allowed=list(disks)
    if "zram0" in allowed:
        zram=(sysfs/"block/zram0").resolve(strict=True)
        require(zram==(sysfs/"devices/virtual/block/zram0").resolve(strict=True), "zram_virtual_kernel_device")
        require((zram/"disksize").is_file() and (zram/"comp_algorithm").is_file(), "zram_kernel_attributes")
        back=zram/"backing_dev"
        require(not back.exists() or read(back)=="none", "zram_has_no_disk_backing")
        allowed.remove("zram0")
    require(allowed==["vda"], "sole_virtio_disk")
    driver=(sysfs/"block/vda/device/driver").resolve(strict=True)
    require(driver==(sysfs/"bus/virtio/drivers/virtio_blk").resolve(strict=True), "vda_virtio_driver")
    return "zram0" in disks

def baseline_requirements(first):
    require(bool(first["canary"]), "canary_present")
    require(first["version"]==SOURCE, "stock_version_exact")
    require("saved_entry=ming-legacy" in first["grub"], "legacy_saved_entry")
    require(first["marker"] is None, "candidate_marker_absent")
    require(not first["states"], "no_previous_transaction")

def main():
    require(os.getuid()==0, "root_service")
    require(sh("systemd-detect-virt") in {"qemu","kvm"}, "qemu_virtualization")
    zram=guest_block_layout(sh("lsblk","-dn","-o","KNAME,TYPE"))
    emit("SOLE_DISK_VERIFIED", storage_disks=1, unbacked_zram=zram)
    mode=read("/etc/ming-ota-qa-case")
    require(mode in {"boot_probe","normal","bad_signature","network_loss","power_loss"}, "test_case_valid")
    emit("GUEST_SCOPE_VERIFIED")
    first=snapshot()
    emit("INSTALLED_STATE_READ")
    if Path("/home/.ming-ota-qa-attempted").exists():
        require(bool(first["canary"]), "reboot_canary_present")
        for _ in range(180):
            result=snapshot()
            if mode not in {"normal","power_loss"} or set(result["states"]) & {"committed","aborted","rolled_back","failed"}: break
            time.sleep(2)
        emit("AFTER_REBOOT", **result)
        return
    baseline_requirements(first)
    emit("BASELINE", **first)
    client=Path("/usr/local/lib/ming-update/ming-update-cli.py")
    require(hashlib.sha256(client.read_bytes()).hexdigest()==CLIENT_HASH, "stock_client_hash")
    spec=importlib.util.spec_from_file_location("stock_ming_update",client)
    cli=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    trust=ssl.create_default_context(cafile=str(LAB/"tls.pem"))
    original=urllib.request.urlopen
    def open_local(url, timeout=30, **kwargs):
        address=url.full_url if isinstance(url,urllib.request.Request) else url
        require(address.startswith(BASE), "test_origin_only")
        return original(url,timeout=timeout,context=trust)
    cli.DEFAULT_DISCOVERY_URL=BASE+"check"
    cli.urllib.request.urlopen=open_local
    ctl=cli.UpdateController(keyring=LAB/"qa-keyring.gpg",key_policy=LAB/"key-policy.json",discovery_fallback_enabled=False)
    discovery=json.loads((LAB/"discovery.json").read_text())
    for _ in range(12):
        check=ctl.check()
        if check["state"]=="available": break
        time.sleep(4)
    emit("DISCOVERY_CHECK", state=check["state"], error=check["error_code"])
    require(check["ok"] and check["state"]=="available", "https_discovery_available")
    if mode=="boot_probe":
        emit("BOOT_PROBE_READY", **snapshot())
        return
    # QA-only version marker: after verified apply and protected-state comparison,
    # immediately before directory-slot seal; constrained to the sole inactive B root.
    original_digest=cli.engine_module.apply_module.slot_module.tree_digest
    slot_b=STATE/"slots/B/root"
    signed = {}
    stage = cli.engine_module.stage_release
    prepare = cli.engine_module.apply_module.prepare_candidate
    def applicator(**kw):
        signed["version"] = kw["plan"]["version"]
        assert signed["version"] == TARGET
        return prepare(**kw)
    def stage_with_verified_version(**kw):
        return stage(**kw, applicator=applicator)
    cli.engine_module.stage_release=stage_with_verified_version
    def digest_with_version(candidate):
        p=Path(candidate).resolve(strict=True)
        if p==slot_b and (p / MARKER.relative_to("/")).is_file() and read(p / MARKER.relative_to("/")) == "Ming OTA QA updated marker":
            version=p/"etc/ming-version"
            assert version.is_file() and not version.is_symlink() and read(version)==SOURCE
            tmp=version.with_name(".ota-qa-version")
            with tmp.open("x") as f:
                f.write(signed["version"]+"\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp,version)
        return original_digest(candidate)
    cli.engine_module.apply_module.slot_module.tree_digest=digest_with_version
    if mode=="power_loss":
        original_apply=cli.engine_module.apply_module.apply_payload
        def with_checkpoint(**kw):
            def stop(stage, *args):
                if stage=="after-first-mutation":
                    os.sync()
                    emit("AFTER_FIRST_MUTATION")
                    os.kill(os.getpid(),signal.SIGSTOP)
            return original_apply(**{**kw,"fault_hook":stop})
        cli.engine_module.apply_module.apply_payload=with_checkpoint
    Path("/home/.ming-ota-qa-attempted").touch(exist_ok=False)
    os.sync()
    result=ctl.apply(discovery["release_id"], discovery["manifest_sha256"])
    emit("APPLY_RETURN", ok=result["ok"], state=result["state"], error=result["error_code"],
         requires_reboot=result["requires_reboot"], **snapshot())
    os.sync()
    subprocess.run(["systemctl","reboot","--no-block"],check=True)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        emit("PROBE_ERROR", error=type(exc).__name__, detail=str(exc)[:300])
        raise
