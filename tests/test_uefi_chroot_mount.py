"""The GRUB registration path must see but not own the live efivarfs mount."""
import os
import pathlib
import subprocess
import tempfile
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1] / "modules" / "01_base.sh"
SNIPPET = r"""
findmnt() {
    local candidate="${@: -1}"
    if [[ "$candidate" == '/sys/firmware/efi/efivars' && "$mode" != missing ]]; then
        echo efivarfs
    elif [[ "$candidate" == "$root/sys" && "$mode" != wrong-sysfs ]]; then
        echo sysfs
    elif [[ "$candidate" == "$root/sys/firmware/efi/efivars" && "$mode" == mounted ]]; then
        echo efivarfs
    else
        return 1
    fi
}
mountpoint() { [[ "$mode" == occupied ]]; }
mount() {
    printf 'mount <%s> <%s> <%s>\n' "$@"
    [[ "$mode" != mount-failed ]]
}
umount() { printf 'umount <%s>\n' "$@"; }
chroot() {
    printf 'chroot <%s> <%s> <%s> <%s> <%s> <%s>\n' "$@"
    [[ "$mode" != grub-failed ]]
}
install_uefi_nvram_entry
"""


class UefiChrootMountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = BASE.read_text()
        start = text.index("install_uefi_nvram_entry() (")
        cls.script = text[start:text.index("\ninstall_uefi_grub()", start)]

    def exercise(self, mode):
        with tempfile.TemporaryDirectory() as root:
            pathlib.Path(root, "sys/firmware/efi/efivars").mkdir(parents=True)
            out = subprocess.run(
                ["bash", "-c", self.script + SNIPPET],
                env={**os.environ, "root": root, "mode": mode},
                text=True, capture_output=True, check=False,
            )
            target = str(pathlib.Path(root, "sys/firmware/efi/efivars"))
            return out.returncode, out.stdout.replace(target, "target").replace(root, "root")

    def test_mount_registration_and_cleanup(self):
        code, calls = self.exercise("fresh")
        self.assertEqual(code, 0)
        self.assertEqual(calls.splitlines(), [
            "mount <--bind> </sys/firmware/efi/efivars> <target>",
            "chroot <root> </usr/sbin/grub-install> <--target=x86_64-efi> "
            "<--efi-directory=/boot/efi> <--bootloader-id=Ming OS> <--recheck>",
            "umount <target>",
        ])

    def test_cleanup_even_on_grub_failure(self):
        code, calls = self.exercise("grub-failed")
        self.assertEqual(code, 1)
        self.assertTrue(calls.endswith("umount <target>\n"))

    def test_does_not_touch_existing_efivarfs(self):
        code, calls = self.exercise("mounted")
        self.assertEqual(code, 0)
        self.assertEqual(len(calls.splitlines()), 1)
        self.assertTrue(calls.startswith("chroot"))

    def test_does_not_overlay_other_mounts_or_register_without_firmware_access(self):
        for mode in ("missing", "wrong-sysfs", "occupied", "mount-failed"):
            with self.subTest(mode=mode):
                code, calls = self.exercise(mode)
                self.assertEqual(code, 1)
                self.assertNotIn("chroot", calls)

    def test_removable_fallback_still_ran_after_registration_call(self):
        body = BASE.read_text().split("\ninstall_uefi_grub() {", 1)[1].split("\ninstall_bios_grub()", 1)[0]
        self.assertIn('install_uefi_nvram_entry || echo "WARN:', body)
        self.assertLess(body.index("install_uefi_nvram_entry"), body.index("--removable"))
        self.assertIn("--no-nvram", body)
