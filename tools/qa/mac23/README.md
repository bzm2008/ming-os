# Candidate 23 independent Mac inputs witness (QA only)

Scope: source `f2867defc3b9254ee3a77a707dc377f313aec105` replayed on the
canonical candidate-22 QA-only descendant. The only product changes are the
Debian `firmware-intel-graphics` dependency and guarded initramfs hook/script
plus the product build's own `mac-compat-check.py` listing/package gate. This
folder and its tests do not run in the product image, modify an existing ISO,
write real disks, authorize shipment, or trigger a job.

## Exact-media and independent package proof (planned, not yet run)

1. After the one approved candidate image build, bind the exact source commit,
   image job/run, ISO SHA256 and size to the actual artifact. Require the
   original image audit, `mac-compat-proof.json`, `live.sha256`,
   `sources/boot-payloads.json`, `live-efi.json` and `profile.json` to be from
   that exact build; require `production_signed=false`, `ship_authorized=false`.
   These are distinct from future publisher signature authorization. Do not
   use a historical candidate's image or unchecked mirror.
2. In a disposable Debian 13 runner, verify the entire ISO identity, extract
   its `/live/vmlinuz`, `/live/initrd.img`, and `/live/filesystem.squashfs` with
   xorriso, verify against `live.sha256`, and use read-only squashfs or trusted
   `unsquashfs` extraction on temporary paths. No physical devices. Require
   the `/initrd.img` symlink to the exact root `/boot/initrd.img-<kernel>` and
   kernel similarly; compare both as full bytes with the actual optical image.
   Inventory all shipped versioned `/boot/initrd.img-*` and their paired kernel;
   no missing/picked-wrong/latest A/B path. For additional versions use their
   actual extracted root versioned kernel/initrd as comparator inputs, not the
   selected optical image. Record selected and all-version evidence separately.
3. Independently use the existing Debian archive keyring and signed Release/
   Packages indexes (`APT::Get::AllowUnauthenticated=false`, exact package name,
   version, architecture, SHA256, and no arbitrary app/private mirrors). Fetch
   matching `linux-image-<kernel>` and `firmware-intel-graphics` from signed
   indexes, compare each `.deb` SHA to that authenticated index and extract with
   `dpkg-deb -x` into a fresh dedicated package directory; no package scripts.
   Abort if the exact version is no longer available in an authenticated index.
   Do not treat hash or signer metadata alone as a fresh signature verdict.
   Preserve package version + deb SHA + trusted index provenance in the receipt.
4. Use actual `unmkinitramfs` in that disposable runner, no network during
   extraction/checks, with a separate output per initrd. Debian creates `main/`
   if early microcode is present. Compare actual installed and real initramfs
   Apple script bytes + mode + source, module normalized bytes (compression
   may differ, content may not) with the authenticated Debian package, require
   signature trailer presence and KBL DMC exact bytes. If i915 is in initrd,
   require its matching official bytes and KBL DMC in the actual archive; else
   real-root firmware remains available. Do not mistake a listing for content.
   Run the QA-only `archive-proof.py` after the independent provenance step:

   ```sh
   python3 -IB tools/qa/mac23/archive-proof.py \
     --root /tmp/qa23/root --main /tmp/qa23/unpacked/main \
     --official /tmp/qa23/debs --kernel '<verified kernel release>' \
     --live /tmp/qa23/live/vmlinuz --initrd /tmp/qa23/live/initrd.img \
     --expected-microcode intel --expected-microcode amd
   ```

   The expected vendor values here are **illustrative**, not an observed
   exact22 fact. Derive the allowed vendor set from the previous verified image
   early cpio evidence or authenticated existing microcode hook/config and
   eligible architecture; explicitly verify that no previously required early
   vendor disappears. If no previous actual early evidence is available, report
   that gate pending rather than infer vendor presence from package names.
   Compare the early archive's microcode entry names, digests, bytes, and zstd
   frame offset; check the versions against authenticated microcode packages
   (generated microcode concatenation can differ, so do not invent a whole-file
   package checksum). The parser follows cpio records and rejects malformed or
   duplicate early entries and a missing zstd frame. Do not silently drop the
   early archive or accept gzip as a replacement.
5. Preserve existing `signed_live.py` verification/readback. In the isolated
   runner, repeat exact Microsoft UEFI shim / Debian UEFI CA verification of
   actual kernel/GRUB/EFI with `sbverify`; match the verified CA provenance and
   actual ISO kernel/root bytes with the independently downloaded official
   package. Record `modinfo -F signer`/signature algorithm on the actual Debian
   modules and the matching archive module. A signature trailer/name is only
   metadata; byte equality to authenticated Debian packages is a stronger
   provenance fact but does not itself cryptographically verify the module.
   If feasible within an authorized disposable Secure Boot guest, show actual
   kernel-enforced module acceptance or rejection without weakening Secure
   Boot/keyring policy. No production signing key, no unsigned external module,
   no DKMS, no Secure Boot disabling, no claim of a Ming OS publisher signature.

## Runtime and regression gates (after exact candidate identity)

- One standard job from the existing candidate image workflow, four actual
  PC configurations: BIOS/UEFI x 2048/4096 MiB, install/start/login/normal
  input/display, verify no Apple SPI explicit-loading branch on non-Apple
  DMI/ACPI. Intel i915 normal official firmware use may improve Intel PCs;
  do not claim absolutely identical hardware behavior. Do not use fabricated
  DMI/ACPI output as a genuine Apple hardware proof.
- Reuse existing Secure Boot test design on the exact new image: signed optical
  kernel and installed boot, normal Secure Boot state and no permissive change.
- Reuse exact22 verified C04→candidate A/B same-disk preservation including
  old A kernel/initrd, four roles/layout, user files/settings/credential
  preservation, real interrupted staging, health rejection/rollback, B success,
  return A and B again. The previously verified bootsplash semantic gate is
  strict: old A entry exact; only B flags/diagnostic clone with same UUID/kernel/
  initrd; reverse to exact original bytes and exact root-owned 0600 backup;
  verify B template likewise. Do not use older strict-all-GRUB-hash fixture
  alone to misclassify the known expected migration. If testing preview1/26.4.5,
  use its independently pinned, genuine authorized image (no inference from C04).
  Verify the actual new slot kernel/initrd SHA against candidate's selected
  versioned image and old slot SHA unchanged. No live production OTA or release.
- Existing Mac DMI shell fixtures are suitable for proof of exact six currently
  gated MBP13/14 values, absent ACPI/non-Mac/T2 skip, failure returns success and
  no polling. MacBook Air models are not in the explicit SPI gate; older models
  may use different in-tree input interfaces. Physical Intel Mac boot, internal
  keyboard/trackpad, Wi-Fi/graphics, wake and T2/Apple Silicon remain unverified.

Synthetic local QA tests exercise comparator mechanics and failure cases only.
No synthetic ELF or signature fixture is a signed-kernel proof. The independent
actual-image or runtime gates have not been executed for candidate 23 yet.
