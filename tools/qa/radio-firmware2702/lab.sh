#!/bin/bash
# Dedicated small disposable Debian package-compression lab, never a full ISO.
set -Eeuo pipefail
[[ -f /.dockerenv && $PWD == /src && -d /out && ! -e /tmp/radio-before && ! -e /tmp/radio-after ]]
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq
apt-get install -yqq --no-install-recommends ca-certificates python3 squashfs-tools
cat >/tmp/ming-radio-debian.list <<'SOURCES'
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://deb.debian.org/debian trixie main contrib non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://deb.debian.org/debian trixie-updates main contrib non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://security.debian.org/debian-security trixie-security main contrib non-free-firmware
SOURCES
test -s /usr/share/keyrings/debian-archive-keyring.gpg
options=(-o Dir::Etc::sourcelist=/tmp/ming-radio-debian.list -o Dir::Etc::sourceparts=-)
apt-get "${options[@]}" -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update
old=(wireless-regdb firmware-misc-nonfree firmware-iwlwifi firmware-realtek firmware-atheros firmware-brcm80211 bluez)
new=(firmware-mediatek firmware-libertas bluez-firmware)
apt-cache "${options[@]}" policy "${new[@]}" > /out/apt-policy.txt
apt-cache "${options[@]}" show "${new[@]}" | grep -E '^(Package|Version|Architecture|Installed-Size|Size|Filename|SHA256|Depends|Recommends|Suggests|Section):' >/out/apt-metadata.txt
apt-get "${options[@]}" -yqq --no-remove --no-install-recommends install "${old[@]}"

stage() {
    local dest=$1
    shift
    local pkg info
    mkdir -p "$dest/usr/lib" "$dest/usr/share/doc" "$dest/var/lib/dpkg/info" "$dest/usr/bin"
    cp -a /usr/lib/firmware "$dest/usr/lib/"
    while IFS= read -r file; do
        case "$file" in
            /usr/bin/*|/usr/libexec/bluetooth/bluetoothd)
                cp -a --parents "$file" "$dest/"
                ;;
        esac
    done < <(dpkg-query -L bluez)
    cp -a /var/lib/dpkg/status "$dest/var/lib/dpkg/"
    for pkg in "$@"; do
        cp -a "/usr/share/doc/$pkg" "$dest/usr/share/doc/"
        for info in /var/lib/dpkg/info/"$pkg"{,:*}.{list,md5sums}; do
            if [[ -f $info ]]; then
                cp -a "$info" "$dest/var/lib/dpkg/info/"
            fi
        done
    done
}
stage /tmp/radio-before "${old[@]}"
mksquashfs /tmp/radio-before /tmp/radio-before.squashfs -noappend -no-progress -comp zstd -b 131072 -Xcompression-level 15 -processors 3
apt-get "${options[@]}" -s --no-remove --no-install-recommends install "${new[@]}" >/out/apt-plan.txt
apt-get "${options[@]}" -yqq --no-remove --no-install-recommends install "${new[@]}"
stage /tmp/radio-after "${old[@]}" "${new[@]}"
mksquashfs /tmp/radio-after /tmp/radio-after.squashfs -noappend -no-progress -comp zstd -b 131072 -Xcompression-level 15 -processors 3
unsquashfs -no-progress -processors 3 -d /tmp/radio-after-extracted /tmp/radio-after.squashfs
python3 -IB tools/iso27/radio_firmware_check.py /tmp/radio-after-extracted > /out/radio-firmware-readback.json
python3 -IB - > /out/size.json <<'PY'
import json
from pathlib import Path
before, after = (Path('/tmp/radio-'+name+'.squashfs').stat().st_size for name in ('before','after'))
print(json.dumps({'scope':'Debian firmware+BlueZ tool+package metadata/notices only, not ISO',
                  'compression':'zstd -b 131072 -Xcompression-level 15',
                  'before_bytes':before,'after_bytes':after,'delta_bytes':after-before}))
PY
# Verify fail-closed behavior against actual decompressed package files.
notice=/tmp/radio-after-extracted/usr/share/doc/bluez-firmware/BCM-LEGAL.txt
mv "$notice" /tmp/notice-hold
if python3 -IB tools/iso27/radio_firmware_check.py /tmp/radio-after-extracted >/tmp/reject.out 2>/tmp/reject.err; then
    echo 'missing redistribution notice was accepted' >&2; exit 1
fi
grep -Fq 'BCM-LEGAL.txt' /tmp/reject.err
mv /tmp/notice-hold "$notice"
mkdir -p /tmp/radio-after-extracted/usr/lib/firmware/b43
printf 'synthetic prohibited test marker\n' >/tmp/radio-after-extracted/usr/lib/firmware/b43/test.fw
if python3 -IB tools/iso27/radio_firmware_check.py /tmp/radio-after-extracted >/tmp/reject.out 2>/tmp/reject.err; then
    echo 'prohibited b43 marker was accepted' >&2; exit 1
fi
grep -Fq 'b43 firmware must not be bundled' /tmp/reject.err
rm /tmp/radio-after-extracted/usr/lib/firmware/b43/test.fw
rmdir /tmp/radio-after-extracted/usr/lib/firmware/b43
python3 -IB tools/iso27/radio_firmware_check.py /tmp/radio-after-extracted >/tmp/restored.json
cmp /tmp/restored.json /out/radio-firmware-readback.json
printf '%s\n' 'signed APT, real squashfs extraction, notices and firmware hashes, negative readbacks: passed' >/out/passed.txt
PYTHONPATH=assets:tests PYTHONDONTWRITEBYTECODE=1 python3 -m unittest \
    test_device_control test_settings_radio_audio test_radio_contracts test_iso27_radio_firmware \
    >/out/unit.txt 2>&1
cat /out/unit.txt
