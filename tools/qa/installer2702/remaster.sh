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
probe=""
wmhash=""
if grep -Exq 'manual-wm-[0-9]{2}' tools/qa/installer2702/accept-request; then
    wm="$tmp/wm/ming-wm"
    [[ -f "$wm" && ! -L "$wm" && "$(realpath "$wm")" == "$wm" ]]
    [[ -f "$tree/usr/bin/ming-wm" && ! -L "$tree/usr/bin/ming-wm" ]]
    install -m755 "$wm" "$tree/usr/bin/ming-wm"
    wmhash=$(sha256sum "$wm"|cut -d' ' -f1)
fi
if [[ ${MING_DIAG_WM:-} == 1 && -n $wmhash ]] || grep -Exq 'manual-input-[0-9]{2}' tools/qa/installer2702/accept-request; then
    # Only the non-installing diagnostic media. Preserve all release safety
    # gates in the original launcher and pin the exact input before patching.
    launcher="$tree/usr/local/sbin/ming-live-install"
    [[ -f $launcher && ! -L $launcher && $(realpath -e "$launcher") == "$launcher" ]]
    printf '%s  %s\n' c7d79b619e359f554cb381390f6906a463d2d56b8290c6984e1f6822b0f79176 "$launcher" | sha256sum -c -
    install -m644 tools/qa/installer2702/probe_guest.py "$disk/.disk/qa-focus.py"
    probe=$(sha256sum "$disk/.disk/qa-focus.py" | cut -d' ' -f1)
    /usr/bin/python3 -IB - "$launcher" <<'PYTHON'
from pathlib import Path
import sys
path = Path(sys.argv[1])
text = path.read_text()
needle = "exec /usr/bin/calamares >"
assert text.count(needle) == 1
probe = "/usr/bin/python3 -IB /run/live/medium/.disk/qa-focus.py 9>&- </dev/null >/dev/null 2>&1 &"
path.write_text(text.replace(needle, probe+chr(10)+needle))
PYTHON
    grep -Fxq '/usr/bin/python3 -IB /run/live/medium/.disk/qa-focus.py 9>&- </dev/null >/dev/null 2>&1 &' "$launcher"
    bash -n "$launcher"
fi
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
if [[ -n $probe ]]; then
    xorriso -osirrox on -indev "$lab" -extract /.disk/qa-focus.py "$work/probe-readback.py"
    cmp "$work/probe-readback.py" tools/qa/installer2702/probe_guest.py
fi
for path in live/vmlinuz live/initrd.img efi.img; do
    xorriso -osirrox on -indev "$lab" -extract "/$path" "$work/readback"
    cmp "$work/readback" "$disk/$path"
    rm -- "$work/readback"
done
jq -n --arg wm_sha256 "$wmhash" --arg input_probe_sha256 "$probe" --arg base "$ISO_HASH" --arg commit "$GITHUB_SHA" --arg digest "$(sha256sum "$lab" | cut -d' ' -f1)" \
    --argjson original_bytes "$(cat "$work/original.filesystem.size")" --argjson expanded_bytes "$(cat "$disk/live/filesystem.size")" \
    --arg module "$(sha256sum "$tmp/module/partition/libcalamares_viewmodule_partition.so" | cut -d' ' -f1)" \
    '{qa_only:true, release_authorized:false, base_iso_sha256:$base, qa_source:$commit, input_probe_sha256:$input_probe_sha256, wm_sha256:$wm_sha256,
      remastered_sha256:$digest, module_sha256:$module, original_expanded_bytes:$original_bytes,
      remastered_expanded_bytes:$expanded_bytes, original_efi_kernel_initrd_readback:true}' > "$work/receipt.json"
