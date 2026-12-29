# Optical media Secure Boot measurement

On the release branch change `request` to the successful ISO run, source commit,
SHA-256 and byte count, or change `checkpoint` to repeat a failed measurement.
The workflow downloads that one release artifact, verifies its identity and
runs without networking, guest data disks, host disks or writable ISO access.
It uses independent, disposable copies of Debian OVMF variable templates.
Only the enrolled run uses the Secure Boot firmware, protected flash and
Microsoft key databases. The separate stock UEFI control has its own template.

Read `result.json` and both per-machine JSON, PNG and serial files. A green
**measurement** for the pinned unsigned negative control means that the
firmware explicitly denied the optical loader and ordinary UEFI reached Live.
It leaves `secure_boot_live_verified` false. Timeouts, missing enrollment,
ambiguous serial messages and absent control observations fail the job.
New builds require the Live UI, signed inventory and direct kernel evidence.
Normal positive serial messages remain accepted. If quiet boot suppresses
them, the reader requires the profile-bound optical inventory, unchanged
OVMF policy, exact terminal glyph, a new Ming terminal window and a verified
minglive prompt. On amd64, od displays each complete EFI flag record as
one little-endian unsigned decimal. A separate cksum read must match the
observed number decoded as exactly five bytes, including all four attribute
bytes. An unreadable number cannot be inferred from its checksum. The guest
must also show the active kernel lockdown mode via cat and a matching POSIX
cksum and byte length for that same kernel file. Checksums only cross-check
OCR. The expected state is never typed into the guest. The filtered
state-progress.json distinguishes missing output rows, OCR failures and
mismatches between independent reads.
Incomplete or contradictory observations do not pass. No terminal content
or unrecognized output is exported. The structured values go in result.json
and enrolled.json. The existing unsigned control and ordinary UEFI lane do
not receive any terminal input. Change checkpoint to retry a pinned request.
The PE signature list alone does not authenticate a signer.

This probe does not install an OS, verify an installed ESP, attest the
initramfs or filesystem, exercise rollback or represent physical hardware.
Keep the independent package/source audit and installed-system tests separate.

## Independent positive control

Changing `control-request` invokes a separate job with **no Ming artifact**.
It uses Debian APT authenticated trixie binaries, extracts EFI and kernel
packages without running their maintainer scripts, and verifies the PE files
with the public Microsoft UEFI CA from OVMF and Debian's packaged public CA.
It assembles a temporary optical disc with a minimal, external unsigned
initramfs witness. The stock kernel must report Secure Boot and lockdown,
and the guest must read SecureBoot=1 and SetupMode=0 from read-only efivarfs
and enforced lockdown from securityfs. Only evidence is exported. The
synthetic control does not verify an installed OS, a Ming ISO, an initramfs
signature, physical firmware or any real disk.

The optical recipe follows [Debian live-build](https://packages.debian.org/trixie/live-build)
`1:20250505+deb13u1`, scripts/build/binary_grub-efi, and
[Debian Secure Boot](https://wiki.debian.org/SecureBoot).
The firmware loads [shim-signed](https://packages.debian.org/trixie/shim-signed),
then the optical gcdx64 image in [grub-efi-amd64-signed](https://packages.debian.org/trixie/grub-efi-amd64-signed).
The signed disk grubx64 image has different prefix requirements.

Do not promote this diagnostic recipe directly. A product change must also
verify the installed ESP, fallback paths and GRUB configuration on blank
and existing layouts, preserving other loaders and A/B one-shot rollback.
Record authenticated package, signed wrapper and underlying shim, grub2
and linux source versions. Include matching notices and corresponding
source objects, and compare the EFI files and kernel from the actual ISO
and installed ESP to the signed packages. Do not claim verified boot of
the initramfs or filesystem based only on this chain.

## Corresponding source receipt (release builds)

The original installed-package manifest and notice archive keep their old
shape. New release builds add `sources/boot-payloads.json`, bound separately
in `profile.json`. Resolve the **exact** unsigned build input from Debian's
authenticated Build-Depends or Build-Depends-Arch and check that the source
produces that binary. This covers the signed kernel, shim, shim helpers
and signed GRUB when installed. A build-time EFI file copied without an
installed package needs additional explicit provenance before shipping.
Keep the wrapper notices and underlying copyright files with the sources.

Run `python3 tools/qa/secure-boot27/source_receipt.py MEDIA` on the verified
inventory to list all relevant objects. Merge the separate `extra_sources`
into the private source pool, retaining the original Debian paths. Then run
`python3 tools/qa/secure-boot27/source_receipt.py MEDIA --verify MAIN.tar EXTRA.tar`
(or one combined uncompressed tar). It streams the matching regular members
without extraction, rejects missing, altered or repeated objects, and never
authorizes a public release. This only verifies the boot subset. Existing
checks of the remaining source packages and notices are still required.

## Release optical media

Release builds using `tools/iso27/signed_live.py` keep Debian's i386-pc
BIOS generation and provide a separate amd64 FAT image. The pinned Debian
builder retrieves the same signed wrapper versions recorded for the target
from authenticated APT indexes. It also retrieves the exact shim-unsigned
build input for its public Debian CA. No local signing, enrollment, attached
disk or installation is part of this optical step. Package versions and DEB
hashes, signature verification authorities, optical member paths, FAT digest
and configuration digest are recorded in `live-efi.json`, bound by
`profile.json` alongside `sources/boot-payloads.json`. This is a build
inventory. Complete readback requires a successful image job and the final
`build.json` tied to the ISO digest.

The FAT is built twice in regular temporary/staging files using Debian
[mtools](https://manpages.debian.org/trixie/mtools/mformat.1.en.html), UTC,
SOURCE_DATE_EPOCH and a fixed volume serial. The builder compares both
copies, verifies the actual El Torito byte range, and reads back the boot
files from the final ISO and the extracted compressed root. That test makes
no claim that all ISO bytes can be reproduced independently. A networkless
reader in `tools/qa/beta-audit27/audit.py` independently compares the FAT,
installed file bytes, configuration and boot inventory. It never executes
candidate code or claims to independently verify certificates. Older
artifacts predate this inventory and remain distinguishable.

The Debian signed EFI packages in the target can change GRUB installation
behavior. Gate the installed boot chain separately, including the NVRAM
entry, shared ESP preservation, authorized fallback, and A/B boot entries.
A test with the original ISO must show actual firmware acceptance and guest
lockdown. A quiet serial console alone cannot demonstrate either. Keep the
ordinary UEFI and BIOS regressions and verify both default and compatibility
graphics entries. Neither a successful build nor static verification counts
as a runtime test, complete filesystem authentication or a release grant.
