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

Manifest discovery and ISO transport are separate. The stable updater reads
the first applicable, ready, Minisign-verified
`ming.update.discovery.v1` manifest in this order:

1. [Gitee stable.json](https://gitee.com/bai-sca/ming-os-updates/raw/main/stable.json)
2. [GitHub stable.json](https://github.com/bzm2008/ming-os/releases/download/ming-os-ota-stable/stable.json)
3. [Production system OTA API](https://ming.sca-hub.cn/api/onion-update/check)

The signed `gitee_parts` array lists sequential ISO segments on the Gitee
releases of `bai-sca/ming-os-updates`, `bai-sca/ming-os-updates-2` and
`bai-sca/ming-os-updates-3`. One tag and one global `.part001` numbering
sequence span the repositories. Only the originating repository's attachment
redirect and the matching `foruda.gitee.com` HTTPS attachment are followed.
The publisher balances consecutive 96,000,000-byte parts across these repos,
up to ten per repo (2.88 GB combined). Check the [Gitee attachment limits](https://help.gitee.com/account/usage-quota)
and any non-release attachments before staging. The publisher counts visible
release attachments and refuses to overwrite existing files. Keep enough free
space for the next build or explicitly use a shorter prefix before signing.
Never remove files referenced by an active release.

For **ISO bytes**, the client uses the following fixed priority, regardless
of which host supplied the signed manifest or how its URL fields are ordered:

1. **Cloudflare R2**: signed URLs under `https://downloads.sca-hub.cn/` from
   `download_url` and `download_mirrors`.
2. **Gitee**: the signed `gitee_parts` list spanning the three repositories.
3. **GitHub**: signed `github_parts`, then signed complete release URLs.

Absent candidates are skipped; the client never invents a URL from a version
number or rewrites a signed manifest. `ming.sca-hub.cn` direct image URLs are
accepted only as compatibility candidates when that manifest has none of the
three preferred source types. The production API remains a discovery and
same-release metadata recovery source, not a new fourth mirror in this order.

A signed Gitee prefix may cover less than the ISO. On a missing part or a
mid-part interruption, the next source resumes the same checksum-bound image.
Gitee does not support byte ranges: the client reuses verified complete parts
and restarts an incomplete Gitee part at its beginning. Cached corrupt parts
are re-fetched and verified. A Gitee prefix never discards unverified cached
tail bytes needed by the next source. Extra local tail bytes are removed only
after verified parts cover the entire signed image; this does not relax
network response length checks. R2 may ignore a Range request; wget then safely
restarts the transfer from zero instead of appending the full response to the
partial image. The complete ISO must still match its signed size and SHA-256.
A partial file cannot become an installation receipt. Failed downloads keep
the checksum-bound partial image for a later attempt. The receipt's `source`
continues to mean the manifest origin; `download_source` records the actual
winning image source (`r2`, `gitee`, `github`, or legacy `production`).
When a complete verified temporary image is reused without a transfer, the
receipt instead records `download_source=cache` and an empty `download_url`;
it does not pretend that the first configured mirror supplied cached bytes.

GitHub files belong to `bzm2008/ming-os` under a build-specific release tag.
Only one HTTPS redirect to `release-assets.githubusercontent.com` is accepted.
One file up to 1 GiB uses the ISO basename. Larger images use numbered 1 GiB
parts (`.part001`, `.part002`, up to 32), with a final short part as needed.
The client verifies each part and the assembled image. A partial transfer can
resume from another source for the same release. R2 and legacy production downloads
stay on `downloads.sca-hub.cn` or `ming.sca-hub.cn` without redirects.

### Preparing a release

Run from the repository root on the release host. Use the final validated ISO
and its actual build ID. Generate the unsigned release fields before signing.
The command below now supplies `filename`, `size`, `checksum`, and a default
R2 `download_url` at `https://downloads.sca-hub.cn/ota/<sha256>.iso`, together
with the part lists. Upload the exact ISO to that R2 object key using the
existing trusted cloud administration workflow, without overwriting a key with
different bytes. R2 provisioning is separate: this CLI does not upload to R2
or access cloud credentials. Ensure anonymous GET returns the correct
`Content-Length` and bytes; Range support is preferred but a verified complete
200 response is also accepted for R2.

Merge **all** generated fields into the final discovery
object. Set `filename`, `size`, `checksum`, `build_id`, `version` and the
R2 `download_url`, plus `channel=stable`, `update_type=major`,
`delivery=iso`, the client `capability`, `available=true`, `has_update=true`,
`ready=true`, `schema=ming.update.discovery.v1` and `trusted_comment`.

```sh
python3 -m scripts.publish_system_ota "$ISO" --describe "$BUILD_ID" > mirror-parts.json
```

By default the command lists up to 30 Gitee parts. `--gitee-parts N` lists
only the first N parts, redistributed over the repositories. Use `0` for a
release without Gitee bytes. The stable manifest is still mirrored to Gitee.
Each part contains its HTTPS `url`, byte `size` and hexadecimal `sha256`.

Verify the embedded build ID, complete ISO size and SHA-256. Sign the manifest
offline with the dedicated Ming OS release key. Canonicalize the
exact JSON object with `jq 'del(.signature, .minisign_signature)'` before
signing. Add the resulting Minisign signature as `signature` and preserve the
signed fields and their order. Verify the resulting manifest with the installed
Ming OS public key. The test fixture keys serve isolated tests.

The release CLI needs Python 3, jq, Minisign, gh, gitee and curl. Verify that
`assets/trusted-keys/ota-release.minisign.pub` matches the installed system key.
The default mode checks the signature, local image and every part without
network writes. After acceptance, use the second invocation to upload the
versioned assets, re-download and hash all Gitee/GitHub parts and every declared
complete ISO URL (R2, GitHub or legacy production), then
publish and read back GitHub stable followed by Gitee main. The publisher needs
space for one temporary copy of the ISO. An interrupted publication can be
retried with the same immutable build and signed manifest. Never reuse a build
ID for different bytes. The CLI does not change production configuration.

```sh
python3 -m scripts.publish_system_ota "$ISO" --manifest stable.json
python3 -m scripts.publish_system_ota "$ISO" --manifest stable.json --publish
```

Scallion can host the complete production copy in a dedicated, read-only
`MING_OS_OTA_IMAGE_DIR`. Stage only public, verified images there under
`<lowercase-sha256>.iso`. Use the URL
`https://ming.sca-hub.cn/api/onion-update/raw-download/ota/<lowercase-sha256>.iso`
while keeping the signed `filename` as the actual `ming-os-*.iso` name.
This old production-only image URL is for compatibility, not the default for
new releases. Prefer the generated R2 URL for new signed manifests. The
publisher checks full-body integrity and a real HTTP range request. R2 may
instead return a full 200 response to that request, but its entire body is
rehashed before publication is allowed. Other malformed ranges, redirects,
length mismatches and checksum mismatches block publication.

Serialize stable releases. The two hosting services cannot commit atomically.
The publisher reads both previous revisions before replacing stable assets.
If Gitee did not advance, it attempts to restore GitHub. After an interruption,
check both public URLs and retry the same signed release. A retry skips matching
content. If another writer changed a channel, reconcile it before retrying.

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

- deliver the updated client in a signed release; changing repository code
  does not change the mirror policy on previously installed systems;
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
