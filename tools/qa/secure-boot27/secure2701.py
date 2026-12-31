"""Patch-specific lab. No product image, enrolled template or signing key is writable."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import installed
import pin2701
import source_receipt
from installed import MEDIA, REPORT, require, measure, run, signed_live

VERIFIED = Path("/verified")
MARKER = "MING2701_UNSIGNED_TEST_LOADER"
DISK_GRUB = "usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed"
CA = "usr/share/shim/debian-uefi-ca.der"


def read(path):
    require(path.resolve(strict=True) == path and path.is_file(), "unexpected receipt path")
    return json.loads(path.read_bytes())


def bind(pin, build, profile, proof, boot_digest):
    number, commit, digest, size, retry = pin
    require((build["version"], build["profile"], build["source_commit"], build["iso_sha256"], build["iso_size"])
            == ("27.0.1", "release-candidate", commit, digest, size)
            and type(build["iso_size"]) is int and build["release_eligible"] is True
            and profile["source_ref"] == "refs/heads/codex/ming-os-27-0-1"
            and profile["run"] == int(number) and profile["compressed_readback"] is True
            and profile["production_signed"] is False and profile["ship_authorized"] is False
            and profile["legal_review_complete"] is False and proof["ship_authorized"] is False
            and proof["commit"] == commit and proof["fat_repeat_match"] is True
            and proof["boot_payloads_sha256"] == profile["boot_payloads_sha256"] == boot_digest,
            "wrong patch or boot inventory")
    return dict(run=number, retry=retry, candidate=build, publication_authorized=False, physical_hardware=False)


def pin():
    requested = pin2701.request()
    require(os.environ["CANDIDATE_SHA"] == requested[1], "unbound workflow commit")
    iso = run.verified_iso(MEDIA)
    build = read(MEDIA/"build.json")
    profile = read(MEDIA/"profile.json")
    proof = read(MEDIA/"live-efi.json")
    boot = MEDIA/"sources/boot-payloads.json"
    report = bind(requested, build, profile, proof, signed_live.digest(boot))
    require(source_receipt.source_plan(MEDIA)["commit"] == requested[1], "missing source records")
    versions, files = signed_live.plan(read(boot), requested[1])
    return report, iso, profile, proof, versions, files


def packages():
    # This isolated APT fetch runs before the networkless VM containers. Use
    # only the five approved Debian binaries from the reviewed builder plan.
    report, _, _, proof, versions, _ = pin()
    require(not any(VERIFIED.iterdir()), "new package directory required")
    records = signed_live.fetch(VERIFIED, versions)
    require(records == proof["packages"], "builder and fresh authenticated Debian packages differ")
    indices = sorted(Path("/var/lib/apt/lists").glob("*_InRelease"))
    require(len(indices) >= 3, "missing signed Debian indexes")
    report.update(packages=records, index_sha256=[signed_live.digest(path) for path in indices],
                  verified=True, source_archives_verified=False)
    (VERIFIED/"authenticated.json").write_text(json.dumps(report, indent=2))


def archive(work, iso, profile, proof, files, report):
    verified = read(VERIFIED/"authenticated.json")
    require(verified["verified"] is True and verified["packages"] == proof["packages"]
            and all(verified[field] == report[field] for field in ("candidate", "run", "retry")),
            "unbound Debian readback")
    pe = measure.inspect(iso, work)
    require(measure.approved_readback(profile, MEDIA/"live-efi.json", report["candidate"], pe)
            and signed_live.digest(work/"efi") == proof["efi_sha256"], "wrong optical chain")
    inputs = {}
    for name, (package, relative) in files.items():
        require(proof["files"][name] == dict(binary=package, path=relative,
                                              sha256=signed_live.digest(VERIFIED/package/relative))
                and pe[name]["sha256"] == proof["files"][name]["sha256"], "optical payload differs")
        inputs[name] = work/name
    ca = work/"shim-unsigned"/CA
    ca.parent.mkdir(parents=True)
    shutil.copyfile(VERIFIED/"shim-unsigned"/CA, ca)
    certs = signed_live.verify_certificates(work, inputs)
    require(certs["debian"] == proof["certificates"]["debian"], "different Debian signer")
    measure.save("optical-chain", dict(report, files=proof["files"], signer_authorities=certs,
                                       efi_sha256=proof["efi_sha256"], verified=True))


def optical(report, iso):
    report.update(passed=False, secure_boot_live_verified=False, ordinary_uefi_live=False)
    measure.save("live-result", report)
    for name in ("enrolled", "ordinary"):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            facts, live = measure.measure(measure.optical_vm(work), name, iso, work,
                                          guest_readback=name == "enrolled")
        if name == "enrolled":
            status = measure.classify(facts, live, True)
            report.update(secure_boot_live_verified=status == "secure-live", secure_boot_result=status,
                          guest_runtime=facts.get("guest_runtime"), secure_kernel=facts["secure_enabled"],
                          lockdown_log=facts["lockdown"])
        else:
            report["ordinary_uefi_live"] = live and not facts["optical_denial"] and not facts["secure_enabled"]
        measure.save("live-result", report)
    require(report["ordinary_uefi_live"] and report["secure_boot_live_verified"], "unverified Live boot")
    measure.save("live-result", dict(report, passed=True))


def install(report, iso, proof):
    free = shutil.disk_usage("/tmp").free
    report.update(passed=False, installed_system_tested=False, efi_ab_tested=False, scratch_free=free)
    measure.save("installed-result", report)
    require(free >= 30 * 1024**3, "private sparse disk space unavailable")
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="ming27-secure-") as temp:
        vm = installed.EnrolledVM(Path(temp), REPORT, iso)
        try:
            try:
                run.exercise(vm, iso, 1)
            except installed.FirstLogin:
                report.update(installed_system_tested=True, disk_only_login=True)
                measure.save("installed-result", report)
                installed.observe(vm)
            else:
                raise RuntimeError("missing authenticated desktop")
            result = installed.inspect_disk(vm, report["candidate"], proof)
            chain = read(REPORT/"installed-chain.json")
            require(chain["sha256"]["grubx64.efi"] ==
                    signed_live.digest(VERIFIED/"grub-efi-amd64-signed"/DISK_GRUB)
                    and chain["fallback_matches"] is True, "wrong Debian disk GRUB")
            measure.save("installed-result", dict(report, passed=True, runtime=result,
                         secure_boot_installed_verified=True, disk_grub_exact_package=True))
        finally:
            vm.stop()


def unsigned_image(work):
    # Build a separate, harmless standalone GRUB control, with no kernel,
    # system disk, signed payload, boot policy edits or candidate bytes.
    config = work/"marker.cfg"
    config.write_text("serial --unit=0 --speed=115200\nterminal_output serial\necho " + MARKER + "\nsleep 90\n")
    binary = work/"control.efi"
    signed_live.run("grub-mkstandalone", "-O", "x86_64-efi", "--locales=", "--fonts=", "--themes=",
                    "-o", binary, "boot/grub/grub.cfg=" + str(config))
    probe = subprocess.run(["sbverify", "--list", binary], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
    output = probe.stdout + probe.stderr
    require(b"No signature table present" in output and b"signature 1" not in output, "not unsigned")
    disc = work/"disc"
    disc.mkdir()
    fat = disc/"control.img"
    sectors = 49152
    with fat.open("xb") as handle:
        handle.truncate(512*sectors)
    signed_live.run("mformat", "-i", fat, "-T", sectors, "::")
    for folder in ("EFI", "EFI/BOOT"):
        signed_live.run("mmd", "-i", fat, "::/"+folder)
    signed_live.run("mcopy", "-i", fat, binary, "::/EFI/BOOT/BOOTX64.EFI")
    iso = work/"unsigned-control.iso"
    signed_live.run("xorriso", "-as", "mkisofs", "-o", iso, "-e", "control.img", "-no-emul-boot",
                    "-boot-load-size", sectors, disc)
    return iso


def control_observer(vm, name, serial):
    end = time.monotonic()+55
    while time.monotonic() < end:
        vm.alive()
        time.sleep(.5)
        log = serial.read_text(errors="replace")
        facts = measure.evidence(log)
        if MARKER in log or facts["optical_denial"]:
            time.sleep(1)
            log = serial.read_text(errors="replace")
            return measure.evidence(log), MARKER in log
    raise TimeoutError("missing explicit control witness")


def negative_result(normal, enrolled):
    ordinary, ran = normal
    secure, accepted = enrolled
    require(ran and not any(ordinary.values()) and not accepted
            and measure.classify(secure, accepted, False) == "firmware-rejected",
            "expected explicit denial and independent unsigned positive control")


def negative():
    with tempfile.TemporaryDirectory() as temp:
        iso = unsigned_image(Path(temp))
        report = dict(candidate_tested=False, passed=False, control_sha256=signed_live.digest(iso))
        measure.save("control-result", report)
        results = []
        for name in ("ordinary", "enrolled"):
            with tempfile.TemporaryDirectory() as scratch:
                work = Path(scratch)
                results.append(measure.measure(measure.optical_vm(work), name, iso, work, observer=control_observer))
        negative_result(*results)
        measure.save("control-result", dict(report, ordinary_marker=True, enrolled_optical_denial=True, passed=True))


def main(mode):
    require(__debug__ and Path("/.dockerenv").is_file() and Path.cwd() == Path("/src")
            and os.geteuid() != 0, "non-root QA container required")
    os.umask(0o077)
    if mode == "packages":
        return packages()
    require(set(os.listdir("/sys/class/net")) == {"lo"} and Path("/dev/kvm").is_char_device(),
            "offline KVM only")
    if mode == "negative":
        return negative()
    require(mode in ("live", "install"), "unknown test")
    report, iso, profile, proof, _, files = pin()
    with tempfile.TemporaryDirectory() as temp:
        archive(Path(temp), iso, profile, proof, files, report)
    if mode == "live":
        optical(report, iso)
    else:
        install(report, iso, proof)


if __name__ == "__main__":
    main(sys.argv[1])
