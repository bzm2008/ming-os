"""Guest-side only. Observe actual mount usage and pending state around the shipped CLI."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time
import traceback

CLI = "/usr/local/bin/ming-update"
STAGE = Path("/var/lib/ming-update/ab-staging")
CACHE = Path("/var/lib/ming-update/offline")
TX = Path("/home/.ming-ota/ab-transaction.json")
MiB = 1024**2
# Only fixed protocol identifiers cross the serial boundary. Never forward
# stderr, an exception message, an arbitrary "reason", or the command line.
REASONS = frozenset("""
    build_version_mismatch bundle_changed incompatible_base_version insufficient_space
    invalid_manifest media_removed missing_bundle missing_confirmation missing_manifest
    missing_payload not_bundle payload_sha256_mismatch payload_size_mismatch scan_failed
    signature_invalid signature_missing unsafe_archive unsafe_staging unsupported_update_type
    version_not_forward unknown
""".split())


def command_event(operation, rc, raw):
    assert operation in ("SCAN","STAGE","STATUS") and type(rc) is int and -127 <= rc <= 255
    reason = "unknown"
    if len(raw)<=16384:
        try:
            doc = json.loads(raw)
            value = doc.get("reason") if isinstance(doc,dict) else None
            if isinstance(value,str) and value in REASONS:
                reason = value
        except (ValueError,RecursionError):
            pass
    code = str(rc) if rc>=0 else "SIG"+str(-rc)
    return "CLI_"+operation+"_RC_"+code+"_REASON_"+reason.upper()


def read(path):
    return json.loads(Path(path).read_bytes())


def output(*args):
    return subprocess.check_output(args,timeout=15).decode().strip()


def available(path):
    st = os.statvfs(path)
    return st.f_frsize*st.f_bavail, st.f_frsize*st.f_bfree


def usage(path):
    # Resolve the containing mount even before the CLI creates a directory.
    point = Path(path)
    while not point.exists():
        point = point.parent
    device, mount, kind = output("findmnt","-nro","SOURCE,TARGET,FSTYPE","-T",point).split()
    user, root = available(point)
    return dict(path=str(path), probe=str(point), device=device, mount=mount, filesystem=kind,
                st_dev=point.stat().st_dev, available=user, free_root=root, min_available=user, min_free_root=root)


def guard(node):
    # Kernel partition counters include overwrites even if the bytes are later restored.
    idle = int((Path("/sys/class/block")/node/"stat").read_text().split()[6])
    active = [hashlib.sha256(Path(f).read_bytes()).digest() for f in
              ("/etc/ming-version","/etc/ming-os-build.json","/etc/ming-update/slots.json",
               "/etc/ming-ota-slot",CLI,"/boot/grub/grubenv")]
    return idle, active, TX.read_bytes() if TX.exists() else None


def clean():
    assert not list(STAGE.glob("*")) and not list(CACHE.glob(".bundle.*"))
    assert not list(CACHE.glob(".staging.*")) and not (CACHE/"staging.json").exists()


def event(name):
    print("PRESERVE_"+name, flush=True)


def main(bundle, attempt):
    assert sys.flags.isolated and os.getuid()==0 and Path.cwd()==Path("/var/lib/ming-previous")
    assert Path("/sys/class/dmi/id/product_name").read_text().strip()=="MingQAPrevious"
    assert os.listdir("/sys/class/net")==["lo"] and not Path("/run/live/medium").exists()
    spec = read("spec.json")
    legacy = spec["base"]=="27.0.2"
    status = json.loads(output("/usr/local/sbin/ming-ota-ab","status"))
    active, target = status["active_slot"], status["inactive_slot"]
    assert (active,target)==(("A","B") if attempt=="first" else ("B","A"))
    dev = Path(status["inactive"]["device"]).resolve(strict=True)
    assert re.fullmatch("/dev/vda[0-9]+",str(dev)) and dev.is_block_device()
    assert subprocess.run(["findmnt","-n","-S",dev],stdout=subprocess.DEVNULL).returncode==1
    assert Path("/etc/ming-version").read_text().strip()==spec["base"]
    assert not legacy or attempt=="first"
    assert not TX.exists() if attempt=="first" else read(TX)["status"]=="confirmed"
    metrics = {"source":usage(bundle),"cache":usage("/var/cache/ming-update"),"temp":usage("/tmp"),
               "offline":usage(CACHE),"staging":usage(STAGE),"system":usage("/"),"boot":usage("/boot"),
               "home":usage("/home"),"runtime":usage("/run")}
    assert metrics["staging"]["device"]==metrics["system"]["device"]
    before = guard(dev.name)
    clean()
    result = dict(bundle_sha256=spec["fingerprint"], payload_sha256=spec["iso_sha256"], base=spec["base"],
                  version=spec["version"], active=active, target=target, readonly_usb=attempt!="first",
                  user_interface="installed CLI", samples=0, peak_partial_bytes=0, mounts=metrics)
    scan = ["offline-scan","--json",bundle]
    stage = ["offline-stage","--json",bundle,"--sha256",spec["fingerprint"]]

    owner = pwd.getpwnam("ming")
    assert owner.pw_uid==1000 and owner.pw_dir=="/home/ming"
    user_opts = dict(user=owner.pw_uid, group=owner.pw_gid, extra_groups=(), cwd=owner.pw_dir,
                     env=dict(PATH=os.environ["PATH"], HOME=owner.pw_dir, LANG="C.UTF-8"))

    def invoke(args, success=True, detach=False, user=False):
        deadline = time.monotonic()+680
        notified = False
        with open("output.json","wb") as stream, open("diag","wb") as err:
            with subprocess.Popen([CLI,*args],stdin=subprocess.DEVNULL,stdout=stream,stderr=err,
                                  **(user_opts if user else {})) as child:
                while child.poll() is None:
                    if time.monotonic() > deadline:
                        child.kill()
                        raise TimeoutError()
                    result["samples"] += 1
                    for key,row in metrics.items():
                        if key=="source" and notified:
                            continue
                        usable,root = available(row["probe"])
                        row["min_available"] = min(row["min_available"],usable)
                        row["min_free_root"] = min(row["min_free_root"],root)
                    for file in STAGE.glob(".offline-*.iso"):
                        try:
                            size = file.stat().st_size
                        except FileNotFoundError:
                            continue
                        result["peak_partial_bytes"] = max(result["peak_partial_bytes"],size)
                        if detach and not notified and 4*MiB <= size < spec["iso_size"]//2:
                            notified = True
                            result["unplug_requested_at_bytes"] = size
                            event("REMOVE_USB")
                    time.sleep(.04 if detach and not notified else .18)
                if (child.returncode==0)!=success:
                    operation = "STAGE" if args is stage else "SCAN" if args is scan else "STATUS"
                    with open("output.json","rb") as reply:
                        event(command_event(operation,child.returncode,reply.read(16385)))
                    with open("diag","rb") as diagnostic:
                        diagnostic.seek(max(0,os.fstat(diagnostic.fileno()).st_size-4096))
                        text = diagnostic.read(4096).decode(errors="replace")
                    for token,key in (("空间不足","SPACE"),("账户","ACCOUNT"),("签名","SIGNATURE"),
                                      ("容量","CAPACITY"),("too small","TOO_SMALL"),("grub","GRUB")):
                        if token in text:
                            event("DIAG_"+key)
                    raise RuntimeError("unexpected exit")
        if detach:
            assert notified
            for _ in range(100):
                if not Path("/sys/class/block/sda").exists():
                    break
                time.sleep(.05)
            assert not Path("/sys/class/block/sda").exists()
            return
        if legacy and args is stage:
            # .2 writes unsquashfs progress and the final staged object to stdout.
            raw = Path("output.json").read_text()
            return json.loads(raw[raw.rfind("\n{")+1:])
        return read("output.json")

    # No confirmation after scan. Prove the user can stop here without staging anything.
    valid = invoke(scan,user=not legacy)
    result["scan_uid"] = 0 if legacy else owner.pw_uid
    assert valid["ok"] and valid["payload_sha256"]==spec["iso_sha256"] and valid["build_id"]==spec["build_id"]
    if not legacy:
        assert valid["bundle_sha256"]==spec["fingerprint"] and valid["space_ok"] is True
        assert valid["signature_verified"] and valid["source_device"]==metrics["source"]["st_dev"]
        assert valid["staging_device"]==metrics["staging"]["st_dev"]
    assert guard(dev.name)==before
    clean()
    result["scan_only_no_writes_to_inactive"] = True
    event("VERIFIED")
    if attempt=="first" and not legacy:
        filler = Path("space-pressure.bin")
        reserve = 192*MiB
        assert available(".")[0] > spec["iso_size"] and os.stat(".").st_dev==STAGE.parent.parent.stat().st_dev
        with filler.open("xb") as stream:
            os.posix_fallocate(stream.fileno(),0,available(".")[0]-reserve)
            try:
                blocked = invoke(scan,user=True)
                assert blocked["ok"] and blocked["space_ok"] is False
                low = invoke(stage,success=False)
                assert low["ok"] is False and low["reason"]=="insufficient_space"
                assert low["staging_required_bytes"] > low["staging_available_bytes"]
                assert not result["peak_partial_bytes"] and guard(dev.name)==before
                clean()
                result["near_full_rejected"] = True
                result["pressure_available"] = low["staging_available_bytes"]
                result["pressure_required"] = low["staging_required_bytes"]
                event("PRESSURE_REJECTED")
            finally:
                filler.unlink()
        os.sync()
        assert not filler.exists()
        result["after_pressure_available"] = available(".")[0]
        assert result["after_pressure_available"]>=result["pressure_required"]
        # Start successful peak accounting after releasing the deliberate allocation.
        metrics.update({name:usage(value["path"]) for name,value in metrics.items()})
    if attempt=="unplug":
        invoke(stage,success=False,detach=True)
        clean()
        assert guard(dev.name)==before and result["peak_partial_bytes"]>0
        result.update(partial_cleaned=True,no_inactive_write=True,transaction_unchanged=True)
    else:
        staged = invoke(stage)
        assert staged["status"]=="staged" and staged["ok"]
        report = invoke(["offline-status"])
        assert report["status"]=="staged" and report["ok"] and report["build_id"]==spec["build_id"]
        tx = read(TX)
        assert tx["status"]=="pending" and (tx["target_slot"],tx["previous_slot"])==(target,active)
        assert tx["checksum"]==spec["iso_sha256"] and tx["build_id"]==spec["build_id"]
        assert tx["version"]==spec["version"]
        assert guard(dev.name)[0] > before[0]
        if not legacy:
            visible = invoke(["offline-status"],user=True)
            assert visible["ok"] and visible["status"]=="staged" and visible["build_id"]==spec["build_id"]
            assert not set(visible).intersection({"source_bundle","iso_path","payload_path","path"})
            result["user_status_readback"] = True
            assert not list(STAGE.glob("*")) and not list(CACHE.glob(".bundle.*"))
            assert result["peak_partial_bytes"] > 0
        result.update(staged=True,status_readback=True,staging_reclaimed=not legacy)
    for name,row in metrics.items():
        row["peak_delta_bytes"] = row["free_root"]-row["min_free_root"]
        if not (name=="source" and attempt=="unplug"):
            row["after_available"],row["after_free_root"] = available(row["probe"])
    with open(attempt+".metrics","x") as stream:
        json.dump(result,stream)


if __name__=="__main__":
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        for frame in traceback.extract_tb(exc.__traceback__):
            if frame.filename.endswith("meter.py"):
                event("METER_LINE_"+str(frame.lineno))
        raise
