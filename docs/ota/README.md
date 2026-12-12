# Ming OS A/B OTA contract

RC2 uses Calamares' native `partitionLayout` for an explicitly selected whole-disk
installation. It creates root A, root B, a shared `/boot` and a separate `/home`,
then writes the root-owned `/etc/ming-update/slots.json` from actual label and UUID
readback. The recipe requires a 32 GiB disk and never becomes the preselected choice.
The shared `/boot` is required so BIOS and UEFI boots read and update the same
GRUB environment regardless of which root slot is mounted.

Traditional BIOS/MBR installs use the same `ming-ab-v1` slot and rollback
contract on an `msdos` disk with four primary ext4 partitions (`/boot`, root A,
root B, and `/home`). They do not create an ESP or BIOS Boot partition and must
be installed by booting the ISO in Legacy/CSM mode.
Each GRUB entry must load its own `/boot/ming-slots/A|B/vmlinuz` and
`initrd.img`; updating one slot never replaces the rollback slot's kernel.
Live ISO uses `/live/initrd` without the `.img` suffix; installed A/B slots use
`initrd.img` and are a separate artifact naming contract.

The updater derives the active slot from the mounted root UUID and writes only the
other declared slot. It refuses missing, ambiguous, mounted or UUID-mismatched
targets. It never invokes `parted` or `mkfs`. A one-shot GRUB entry boots the new
slot while the old slot stays the default. The boot health service promotes the
new slot only after version, `/home`, system state and GRUB saved-entry readback
checks pass. Failure requests the previous slot and records rollback state.

Machines without this exact layout retain the existing external-backup major OTA
path. The client does not repartition existing single-root installations.

## Stable distribution

The stable updater reads the first applicable, ready, Minisign-verified
`ming.update.discovery.v1` manifest in this order:

1. [Gitee stable.json](https://gitee.com/bai-sca/ming-os-updates/raw/main/stable.json)
2. [GitHub stable.json](https://github.com/bzm2008/ming-os/releases/download/ming-os-ota-stable/stable.json)
3. [Production system OTA API](https://ming.sca-hub.cn/api/onion-update/check)

All three are publication channels for signed system metadata. Publish only
release metadata to the Gitee update repository. Keep the build source mirror
private. Publish the ISO under a versioned, anonymous, resumable URL on
`downloads.sca-hub.cn` or `ming.sca-hub.cn`. Each source may use a different URL
on those hosts with the same version, build ID, byte size and SHA-256. A signed
stable manifest uses a numeric `version` and `channel: "stable"`. Preview
releases have separate GitHub release tags.

The release operation verifies the OTA build ID, complete ISO size and SHA-256,
and signs the manifest with the dedicated Ming OS release key. Canonicalize the
exact JSON object with `jq 'del(.signature, .minisign_signature)'` before
signing. Add the resulting Minisign signature as `signature` and preserve the
signed fields and their order. Verify the resulting manifest with the installed
Ming OS public key. The test fixture keys serve isolated tests.

Scallion serves signed bytes to supported installed clients from the absolute
`MING_OS_OTA_STABLE_MANIFEST` path using `MING_OS_OTA_PUBLIC_KEY` and requires
`jq` and `minisign` in its runtime PATH. Install the verified manifest file
atomically. The website's ISO metadata stays on `/iso-release`. Installed
clients with the old single-source updater first receive the approved release
through production. The release payload must contain the new updater.
Verify the candidate version against the updater shipped on each installed
release. Older 26.4 clients restrict 26.4-family targets to the 26.4.1 transition.
An applicable, forward version and a compatible payload are required before
advertising the release to those installations.

Manual and scheduled checks share source selection. A trustworthy response
confirming the installed release is current ends discovery. Download fallback
requires the same validated release identity and resumes the corresponding ISO.
Install rechecks the authority and the complete payload before staging any
system changes. Enable stable delivery after the formal signature, installed
upgrade, boot confirmation, `/home` preservation and rollback checks pass.

Release acceptance still required:

- verify the Calamares recipe on empty 32 GiB and larger BIOS and UEFI disks;
- verify both `Ming OS slot A/B` GRUB entries can boot and share one GRUB environment;
- verify the layout manifest remains available through updates and rollback;
- run power-loss, corrupt-image, no-space and failed-health VM tests.

## Patch-level package delivery (`apt_packages`)

A patch-level manifest may name Debian packages that the updater installs with APT
while applying the patch:

```json
{
  "version": "26.4.1",
  "update_type": "patch",
  "apt_packages": ["xfwm4"]
}
```

- The client reads `.apt_packages[]` (strings only, sorted) and installs each entry
  through APT — see `modules/06_ota_update.sh::patch_update()`.
- **`is_safe_apt_package()` validates the *format* only** (a Debian package name
  with an optional `=version`, rejecting a trailing `-` or `+`).  It is **not** a
  security allowlist: any well-formed name in the manifest is installed, so the
  signature on the manifest is the trust boundary.
- Delivering a **new** dependency to already-installed systems is supported and is
  the intended remedy for the missing window manager: images built before
  2026-10-05 shipped without `xfwm4`, so those desktops have no decorations, focus
  handling or EWMH (the taskbar may also fail to appear).  Their users need one
  update run to receive it.  The installed-system gate now also measures the
  window manager binary and the `xfwm4` package, so a new image cannot ship
  without one again.
