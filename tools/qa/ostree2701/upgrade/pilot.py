"""Host-side upgrade-specific observations for the existing installed VM runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "installed"))
import observe
from contract import FILES, HASH, require
from identity import BUILD, CONFIG, OLD, PATCH, REF, menu
from session import STEPS

import continuity_checks
import preservation_checks
import preservation_pin

SECURE = None
if os.environ.get("MING_TREE_UEFI_SECURE") == "1":
    import secure as SECURE

ADDON = "/grub/custom.cfg"
LAB = "/mingtester/.tree-upgrade"
ENTRY = "/mingtester/.config/autostart/ming-tree-upgrade.desktop"


def sha(path):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1, "unsafe media")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(vm):
    vm.report.update(scope="C23 installed A to 27.0.1 C04 OSTree on private B, original " +
                           ("UEFI enrolled GRUB + full ESP" if SECURE else "BIOS GRUB") + " + removable addon",
                     optical_bootstrap=False, session={}, disk_only=[], native_checks={},
                     previous_ostree_boot=False, production_ota=False)
    observe.save(vm, "verify-new")
    image, info = preservation_pin.media(observe.BASE / "native-patch", " ".join(map(str, PATCH)), patch_target=True)
    require(info["build_id"] == BUILD, "wrong pinned build")
    vm.report["patch"] = info
    vm.squash = vm.work / "filesystem.squashfs"
    expected = {name: value for value, name in (line.split() for line in
                (image.parent / "live.sha256").read_text(encoding="ascii").splitlines())}
    require(set(expected) == {"vmlinuz", "initrd.img", "filesystem.squashfs", "filesystem.size"},
            "incorrect payload receipt")
    # Extract data files from the SHA-verified ISO without any host mount.
    for name in ("vmlinuz", "filesystem.squashfs"):
        dest = vm.work / name
        require(not os.path.lexists(dest), "not a fresh lab")
        subprocess.run(["xorriso", "-no_rc", "-osirrox", "on", "-indev", image, "-extract", "/live/" + name,
                        dest], check=True, timeout=180, stdin=subprocess.DEVNULL)
        require(sha(dest) == expected[name], "payload mismatch")
    vm.inputs = dict(kernel=expected["vmlinuz"], squash=expected["filesystem.squashfs"],
                     size=str(vm.squash.stat().st_size), packages=sha(image.parent / "packages.txt"),
                     build=info["build_id"])
    require(int(vm.inputs["size"]) % 512 == 0, "not raw-aligned")
    vm.report["verified_payload"] = vm.inputs


def controller_args(vm, phase, cmd):
    require(cmd[-2] == "-append" and phase in ("seed", "trial", "return"), "bad controller")
    if phase == "seed":
        require(vm.squash == vm.work / "filesystem.squashfs" and vm.squash.resolve() == vm.squash
                and vm.squash.is_file() and vm.squash.stat().st_nlink == 1, "unexpected read-only source")
        cmd[-2:-2] = ["-drive", f"if=none,id=patch,file={vm.squash},format=raw,readonly=on",
                      "-device", "virtio-blk-pci,drive=patch,serial=MINGQA-PATCH"]
        args = vm.inputs
    else:
        args = dict(commit=vm.commit, addon=vm.cfg_digest)
    require(all(re.fullmatch("[a-zA-Z0-9-]+", value) for value in args.values()), "unsafe argument")
    cmd[-1] += "".join(" ming." + key + "=" + value for key, value in args.items())


def deployed(vm, entries):
    tree, old, payload = entries["deployed"], entries["parent"], entries["payload"]
    require(tree["ref"] == REF and old["ref"] == OLD and old["commit"] != vm.commit
            and re.fullmatch(HASH, vm.commit) and tree["shared_usr_objects"] > 10000
            and tree["repository_bytes"] > old["repository_bytes"] > 0, "unproven parent or reuse")
    vm.report["repo_growth_bytes"] = tree["repository_bytes"] - old["repository_bytes"]
    vm.addon = menu(vm.ids, tree["bls"]).encode("ascii")
    vm.cfg_digest = hashlib.sha256(vm.addon).hexdigest()
    vm.patch_files = payload["files"]
    vm.payload = payload
    require(vm.cfg_digest == tree["cfg_sha256"] and set(vm.patch_files) == set((*FILES, *CONFIG))
            and all(re.fullmatch(HASH, value) for value in vm.patch_files.values())
            and all(vm.patch_files[p] != vm.report["files"][p] for p in FILES)
            and payload["source"] == PATCH[1] and payload["build_id"] == vm.inputs["build"]
            and payload["packages"] == vm.inputs["packages"] and payload["kernel"] == entries["boot-assets"]["release"],
            "wrong upgrade source")
    return vm.inputs["kernel"]


def addon(vm, *, remove):
    # guestfs writes only this NEW file on the verified test boot volume,
    # never a boot sector, grub.cfg, grubenv, kernel or pre-existing file.
    observe.save(vm, "remove-addon" if remove else "attach-addon")
    with observe.appliance(vm, write=True) as (g, parts):
        require(preservation_checks.boot_guard(g, parts) == vm.original[0], "old boot changed")
        g.mount(parts["boot"], "/")
        require(g.realpath("/grub") == "/grub" and g.lstatns("/grub")["st_uid"] == 0
                and b"custom.cfg" in g.read_file("/grub/grub.cfg"), "no reviewed custom config loader")
        exists = g.exists(ADDON) or g.is_symlink(ADDON)
        require(exists == remove, "never overwrite any existing GRUB addon")
        if remove:
            preservation_checks.entry(g, ADDON, 0, 0, 0o600)
            require(g.read_file(ADDON) == vm.addon, "addon was changed")
            g.rm(ADDON)
            g.sync()
            require(not g.exists(ADDON), "addon still present")
        else:
            temp = ADDON + ".ming-qa"
            require(not g.exists(temp) and not g.is_symlink(temp), "stale addon")
            g.write(temp, vm.addon)
            g.chmod(0o600, temp)
            g.sync()
            g.mv(temp, ADDON)
            g.sync()
            require(g.read_file(ADDON) == vm.addon, "failed addon readback")
        g.umount_all()
    vm.report["addon_removed" if remove else "addon_armed"] = True


class LocalEtc:
    """Reuse the original account checks under the deployed subtree only."""
    def __init__(self, guest, root):
        self.guest, self.root = guest, root

    def read_file(self, path):
        require(path in ("/etc/passwd", "/etc/group", "/etc/shadow")
                and self.guest.realpath(self.root + path) == self.root + path, "unsafe account path")
        return self.guest.read_file(self.root + path)


def verify_tree(vm, g, root):
    require(g.realpath(root) == root and preservation_checks.account_guard(LocalEtc(g, root)) == vm.original[2],
            "changed owner or authentication")
    require(g.checksum("sha256", "/ostree/deploy/ming/var/lib/dpkg/status") == vm.payload["status"]
            and g.checksum("sha256", "/boot/grub/ming-tree-qa.cfg") == vm.cfg_digest
            and not g.exists(root + "/etc/ming-update/owner-pending.json"), "state drift")


def live(vm, stage, records, text):
    item = vm.payload
    expected = (vm.inputs["packages"], item["status"], item["kernel"])
    require(records == {p: vm.patch_files[p] for p in FILES} and "QA_VAR_OK" in text
            and re.findall(r"QA_PATCH_INVENTORY (\S+) (\S+) (\S+)", text) == [expected],
            "live B kernel, package state or programs differ")
    vm.report["native_checks"][stage] = dict(dpkg_audit=True, package_inventory=expected[0],
                                             status=expected[1], uname=expected[2], files=records)
    vm.report["disk_only"].append(stage)


def plain_boot(vm, stage):
    disks = [d["inserted"] for d in vm.call("query-block") if "inserted" in d]
    if SECURE:
        disks = [d for d in disks if not d["file"].endswith(".fd")]
    require(len(disks) == 1 and disks[0]["file"] == str(vm.disk) and not disks[0]["ro"], "unexpected medium")
    vm.report["disk_only"].append(stage)


def seed(g, uid, gid):
    for folder in (LAB, "/mingtester/.config/autostart"):
        if folder == LAB or not g.exists(folder):
            require(g.realpath(str(Path(folder).parent)) == str(Path(folder).parent)
                    and not g.exists(folder) and not g.is_symlink(folder), "unexpected QA location")
            g.mkdir_mode(folder, 0o700)
            g.chown(uid, gid, folder)
        require(g.realpath(folder) == folder and g.is_dir(folder) and g.lstatns(folder)["st_uid"] == uid,
                "invalid user fixture directory")
    files = {LAB + "/continuity.py": (observe.HERE.parents[2] / "vm27/continuity_guest.py").read_bytes(),
             LAB + "/session.py": (HERE / "session.py").read_bytes(),
             ENTRY: (b"[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Native upgrade QA\n"
                     b"Exec=/usr/bin/python3 -IB /home/mingtester/.tree-upgrade/session.py\n")}
    for name, body in files.items():
        require(not g.exists(name) and not g.is_symlink(name), "occupied QA entry")
        g.write(name, body)
        g.chmod(0o600, name)
        g.chown(uid, gid, name)


def profile(vm, g, stage, uid, gid):
    if stage == "installed":
        seed(g, uid, gid)
        return
    _, slot, action = next(step for step in STEPS if step[0] == stage)
    path = LAB + "/" + stage + ".ok"
    if not g.exists(path):
        vm.report["session_failure"] = dict(stage=stage, started=g.exists(LAB + "/" + stage + ".started"))
        raise ValueError("missing authenticated user readback")
    preservation_checks.entry(g, path, uid, gid, 0o600)
    receipt = json.loads(g.read_file(path))
    firmware = receipt.pop("secure", None)
    if SECURE:
        require(SECURE.session(firmware), "non-enrolled Secure Boot user session")
    else:
        require(firmware is None, "BIOS pilot unexpectedly reported EFI")
    require(receipt == dict(stage=stage, slot=slot, action=action, uid=uid,
                            version="27.0.1" if slot == "B" else "27.0.0"), "actual login differs")
    item = continuity_checks.verify_home(g, stage not in ("baseline", "fallback"))
    vm.report["session"][stage] = dict(**receipt, profile=item)
    if SECURE:
        vm.report["session"][stage]["secure"] = firmware
    if stage == "trial":
        continuity_checks.compare_edits(vm.report["session"]["baseline"]["profile"], item)
    if stage in ("rollback", "return", "restored"):
        reference = vm.report["session"]["trial"]["profile"]["entries"]
        for name in ("previous.txt", "Ming QA/个人资料/升级后.txt", ".local/share/ming-tools/journal.sqlite3"):
            require(item["entries"][name] == reference[name], "post-upgrade data changed")


def finish(vm):
    require(set(vm.report["session"]) == set(vm.report["disk_only"]) == {step[0] for step in STEPS}
            and len(vm.report["native_checks"]) == 3 and vm.report["addon_removed"]
            and vm.report["same_process_fallback"], "incomplete native trial")
    with observe.appliance(vm) as (g, parts):
        require(preservation_checks.boot_guard(g, parts) == vm.original[0], "original GRUB changed")
        g.mount_ro(parts["boot"], "/")
        require(not g.exists(ADDON) and not g.is_symlink(ADDON), "selector retained")
    vm.report["original_boot_restored"] = True


if __name__ == "__main__":
    try:
        observe.main(sys.modules[__name__])
    except Exception as exc:
        import traceback
        print("Stopped:", type(exc).__name__, [(Path(f.filename).name, f.lineno) for f in
                                             traceback.extract_tb(exc.__traceback__)[-10:]], flush=True)
        raise SystemExit(1) from None
