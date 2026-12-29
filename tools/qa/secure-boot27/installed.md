# Enrolled, installed boot check

After the new signed release image job succeeds, add or replace the single line
in `tools/qa/secure-boot27/installed-request`. Use its image run ID, 40-digit
source commit, ISO SHA-256 and byte count separated by single spaces, with a
trailing newline. This branch deliberately supplies no guessed or historical
pin. A change to that path or to installed-checkpoint on the release branch
triggers the installed test. A retry keeps the two historical 05 runs
52537807181 and 52537807267 separate from any fresh evidence. The earlier unsigned control is documented by run 52526523614 for ISO
96aee2c10d8a42c7779b904e57022da3fc73706f25af91c2962a14091077f061.
It failed at the optical loader before reaching Linux.

The non-root, networkless Debian test container needs KVM and at least 30 GiB
free scratch on a sparse-file-capable runner volume. The 48 GiB QCOW, stopped
disk copy, partition copies, temporary pflash, raw terminal observations and
installer password never form part of the upload. The ISO is read-only.
Both QEMU launches check the device list before allowing the guest to run.
The second launch reuses only this installation's virtual disk and firmware,
with no optical drive. The normal installation and first-login screens come
from the existing VM runner.

After the first GUI login the ordinary synthetic user opens the pinned
terminal and reads the real efivarfs records, kernel lockdown, root command
line, kernel version and user ID. Only the seven observation files in that
user's home are created by these commands. The guest then shuts down via the
regular power menu. Read-only debugfs and mcopy inspect sparse copies of its
stopped volumes. No mount, test service, guest script, key enrollment,
alternate kernel, privileged guest operation or firmware-policy change is used.

The affirmative receipt requires a successful job and
`installed-result.json` with `passed` and `secure_boot_installed_verified`.
If those are absent, partial screenshots or login alone are insufficient.
Inspect `installed-chain.json` for whether BootCurrent was the registered
vendor entry. A generic firmware disk selection cannot prove which matching
file was used. The fallback is checked byte-for-byte, without a separate
forced boot. The installer and signed disk payload checks do not attest
the initramfs, the complete root filesystem, hardware or upgrades.
