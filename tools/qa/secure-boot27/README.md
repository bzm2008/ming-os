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
New builds require a signed file inventory, Linux Secure Boot and lockdown
messages and the Live UI. Quiet boots may lack positive serial evidence and
must then remain unverified pending a dedicated runtime measurement.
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
