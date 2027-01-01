#!/bin/bash
# Closed CI test image. No release build, signing or test ISO export.
set -euo pipefail
[[ $EUID == 0 && $GITHUB_ACTIONS == true && $RUNNER_ENVIRONMENT == github-hosted &&
   $GITHUB_REPOSITORY == bzm2008/ming-os &&
       $GITHUB_REF == refs/heads/codex/ming-os-27-0-2 &&
   $# == 1 && $1 == /home/runner/work/_temp && $GITHUB_SHA =~ ^[a-f0-9]{40}$ &&
   $ISO_HASH == 74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a ]]
tmp=$1
work="$tmp/floor-remaster"
base="$tmp/media/ming-os-27.0.1-amd64.iso"
disk="$work/disc"
tree="$work/extracted"
[[ $(realpath -e "$base") == "$base" && -f "$base" && ! -L "$base" &&
   $(stat -c %s "$base") == 1860415488 && ! -e "$work" && ! -L "$work" ]]
jq -e '.version=="27.0.1" and .source_commit=="5669ed59e2f33d0004cc076e3dfb1892e824be9c"
       and .architecture=="amd64" and .iso_size==1860415488 and .iso_sha256==env.ISO_HASH' "$tmp/media/build.json"
jq -e '.run==52952548523 and .production_signed==false and .ship_authorized==false' "$tmp/media/profile.json"
printf '%s  %s\n' "$ISO_HASH" "$base" | sha256sum -c -
mkdir "$work"
mkdir -p "$disk/live" "$disk/boot/grub" "$disk/.disk"
xorriso -osirrox on -indev "$base" -extract /live/filesystem.squashfs "$work/original.squashfs"
unsquashfs -no-progress -d "$tree" "$work/original.squashfs" > /dev/null
for path in live/vmlinuz live/initrd.img live/filesystem.size boot/grub/grub.cfg efi.img; do
    xorriso -osirrox on -indev "$base" -extract "/$path" "$disk/$path"
    test -s "$disk/$path"
done
cp "$disk/live/filesystem.size" "$work/original.filesystem.size"
(
    cd "$tmp/module/partition"
    sha256sum -c --strict SHA256SUMS
)
cmp tools/iso27/partition-policy.py "$tmp/module/partition/partition-policy.py"
install -m644 "$tmp/module/partition/libcalamares_viewmodule_partition.so" "$tree/usr/local/lib/ming-os/calamares/partition/"
install -m644 tools/iso27/drive-policy.py "$tree/usr/lib/ming-os/drive-policy.py"
install -m644 tools/iso27/login-preflight.py "$tree/usr/lib/x86_64-linux-gnu/calamares/modules/ming-login-preflight/main.py"
install -m644 assets/ming_install27.py "$tree/usr/local/lib/ming-os/ming_install27.py"
install -m755 assets/ming-install-mode.py "$tree/usr/local/sbin/ming-install-mode"
install -m755 assets/ming-installer-verify.py "$tree/usr/local/sbin/ming-installer-verify"
printf '%s\n' 'OFFLINE QA REMASTER ONLY. NOT A RELEASE OR AN OTA IMAGE.' > "$disk/.disk/ming-installer-lab"
du -s --apparent-size --block-size=1 --count-links "$tree" | cut -f1 >"$disk/live/filesystem.size"
mksquashfs "$tree" "$disk/live/filesystem.squashfs" -noappend -no-progress -comp zstd -b 131072 -Xcompression-level 3 -processors 3
lab="$work/ming-os-27.0.1-amd64.iso"
# Keep the released EFI bootstrap, kernel and initrd, but generate new optical
# offsets since the compressed partition has changed size.
grub-mkrescue -d /usr/lib/grub/i386-pc -o "$lab" "$disk" --efi-boot efi.img \
    -efi-boot-part --efi-boot-image -- -volid MING_QA_2702
xorriso -indev "$lab" -report_el_torito plain >"$work/boot.txt"
grep -q BIOS "$work/boot.txt"
grep -q UEFI "$work/boot.txt"
for path in live/vmlinuz live/initrd.img efi.img; do
    xorriso -osirrox on -indev "$lab" -extract "/$path" "$work/readback"
    cmp "$work/readback" "$disk/$path"
    rm -- "$work/readback"
done
jq -n --arg base "$ISO_HASH" --arg commit "$GITHUB_SHA" --arg digest "$(sha256sum "$lab" | cut -d' ' -f1)" \
    --argjson original_bytes "$(cat "$work/original.filesystem.size")" --argjson expanded_bytes "$(cat "$disk/live/filesystem.size")" \
    --arg module "$(sha256sum "$tmp/module/partition/libcalamares_viewmodule_partition.so" | cut -d' ' -f1)" \
    '{qa_only:true, release_authorized:false, base_iso_sha256:$base, qa_source:$commit,
      remastered_sha256:$digest, module_sha256:$module, original_expanded_bytes:$original_bytes,
      remastered_expanded_bytes:$expanded_bytes, original_efi_kernel_initrd_readback:true}' > "$work/receipt.json"
