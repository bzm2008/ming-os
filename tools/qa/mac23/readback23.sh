#!/bin/bash
# No network, read-only media and authenticated Debian extraction mounted by caller.
set -Eeuo pipefail
[[ -f /.dockerenv && $PWD == /src && -d /work && -d /report && ! -e /work/live && ! -e /work/root ]]
iso=/media/ming-os-27.0.0-amd64.iso
kernel=6.12.122+deb13-amd64
[[ -f $iso && ! -L $iso && $(stat -c%s "$iso") == 1860247552 ]]
echo "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4  $iso" | sha256sum -c -
jq -e '.source_commit=="aea70b2b6331f1e987dbbbea2c61446636e960e2" and (.all_initrds|length)==1 and .initramfs.kernel=="6.12.122+deb13-amd64"' /media/mac-compat-proof.json >/dev/null
mkdir /work/live
for part in filesystem.squashfs filesystem.size vmlinuz initrd.img; do
 xorriso -osirrox on -indev "$iso" -extract "/live/$part" "/work/live/$part" >/dev/null 2>&1
done
(cd /work/live; sha256sum -c /media/live.sha256)
echo 'f26df0ce83e6fdfcd661d39776c1f1fc1fa8256cc987bec2d1745ea885651c0d  /work/live/initrd.img' | sha256sum -c -
echo '13ded5fca1b02fa7d147024193ada49840330bbd75383be2559ad0d68a49a04b  /work/live/vmlinuz' | sha256sum -c -
# Extract only the read-only selected proof paths, not user files or a live system.
unsquashfs -no-xattrs -no-progress -d /work/root /work/live/filesystem.squashfs \
 boot initrd.img vmlinuz etc/initramfs-tools/hooks/ming-apple-spi \
 etc/initramfs-tools/scripts/init-top/ming-apple-spi "usr/lib/modules/$kernel" \
 usr/lib/firmware/i915/kbl_dmc_ver1_04.bin
[[ -L /work/root/initrd.img && -L /work/root/vmlinuz ]]
case "$(readlink /work/root/initrd.img)" in "boot/initrd.img-$kernel"|"/boot/initrd.img-$kernel") ;; *) exit 3;; esac
case "$(readlink /work/root/vmlinuz)" in "boot/vmlinuz-$kernel"|"/boot/vmlinuz-$kernel") ;; *) exit 3;; esac
mkdir /work/unpacked
unmkinitramfs /work/live/initrd.img /work/unpacked
[[ -d /work/unpacked/main ]]
# Preserve actual vendor facts even if the expectation fails. Both generic
# microcode packages and kernel versions are unchanged from exact22 inventory;
# we do not claim that exact22's early archive bytes were observed separately.
python3 -IB - <<'PY' > /report/early-observed.json
import importlib.util,json
from pathlib import Path
spec=importlib.util.spec_from_file_location('proof','tools/qa/mac23/archive-proof.py');p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
print(json.dumps(p.early_microcode(Path('/work/live/initrd.img')),sort_keys=True,indent=2))
PY
python3 -IB tools/qa/mac23/archive-proof.py --root /work/root --main /work/unpacked/main \
 --official /verified/root --kernel "$kernel" --live /work/live/vmlinuz --initrd /work/live/initrd.img \
 --expected-microcode intel --expected-microcode amd > /report/archive-proof.json
jq -e '.kernel=="6.12.122+deb13-amd64" and .kbl_dmc_sha256=="2cde41c3e5ad181423bcc3e98ff9c49f743c88f18646af4d0b3c3a9664b831a1" and .i915_early and .kbl_dmc_early and (.modules|length==3 and all(.[];.package_root_initramfs_match and .signature_trailer_present))' /report/archive-proof.json >/dev/null
openssl x509 -inform DER -in /verified/root/usr/share/shim/debian-uefi-ca.der -out /work/debian-ca.pem
[[ $(sha256sum /verified/root/usr/share/shim/debian-uefi-ca.der|cut -d' ' -f1) == 079646974bce09b1f04da67bd722d1fb0947ae4c4010bccdbba52d5b23cbf1a2 ]]
sbverify --cert /work/debian-ca.pem /work/live/vmlinuz > /report/kernel-pe.txt 2>&1
grep -Fq 'Signature verification OK' /report/kernel-pe.txt
# The signer string is metadata, never a standalone cryptographic verdict.
python3 -IB - <<'PY' > /report/module-signers.json
import importlib.util,json,subprocess
from pathlib import Path
spec=importlib.util.spec_from_file_location('proof','tools/qa/mac23/archive-proof.py');p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
result={}
for rel in (*p.NAMES,p.I915):
 paths=[p.find_payload(Path(root),'modules/6.12.122+deb13-amd64/'+rel) for root in ('/work/unpacked/main','/verified/root')]
 values=[subprocess.check_output(['modinfo','-F','signer',str(v)],universal_newlines=True).strip() for v in paths]
 assert values[0] and values[0]==values[1]
 result[rel]={'matching_signer_metadata':values[0],'cryptographic_module_signature_verified':False}
print(json.dumps(result,sort_keys=True,indent=2))
PY
cp /verified/package-proof.json /report/debian-package-proof.json
cp /verified/index-sha256.txt /report/debian-index-sha256.txt
