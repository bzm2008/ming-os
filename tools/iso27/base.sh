#!/bin/bash
# Executed only by the dedicated disposable CI container. No block devices needed.
set -Eeuo pipefail
[[ -f /.dockerenv && $PWD == /src && ! -e /target && -d /export ]]
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq
apt-get install -yqq --no-install-recommends debootstrap ca-certificates zstd
debootstrap --force-check-gpg --variant=minbase --include=ca-certificates trixie /target https://deb.debian.org/debian
test -s /target/usr/share/keyrings/debian-archive-keyring.gpg
cat > /target/etc/apt/sources.list <<'SOURCES'
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://deb.debian.org/debian trixie main contrib non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://deb.debian.org/debian trixie-updates main contrib non-free-firmware
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://security.debian.org/debian-security trixie-security main contrib non-free-firmware
SOURCES
printf '#!/bin/sh\nexit 101\n' > /target/usr/sbin/policy-rc.d
chmod 755 /target/usr/sbin/policy-rc.d
mount -t proc proc /target/proc
mount -t sysfs -o ro sysfs /target/sys
mount --bind /dev /target/dev
cp /etc/resolv.conf /target/etc/resolv.conf
chroot /target apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq
# Keep mode-switch utilities/data available offline, but never enable the
# package's broad printer/modem/phone rules before the Wi-Fi target guard and
# actual hardware acceptance are finished. No automatic eject of storage.
mkdir -p /target/etc/udev/rules.d
ln -s /dev/null /target/etc/udev/rules.d/40-usb_modeswitch.rules
mapfile -t packages < <(tr ' ' '\n' < tools/iso27/packages | sed '/^$/d')
chroot /target apt-get install -yqq --no-install-recommends "${packages[@]}"
chroot /target apt-get clean
chroot /target dpkg --audit
umount /target/dev /target/sys /target/proc
# Keep this cache private to the build job; never include it as ISO content.
tar -C /target --numeric-owner --sort=name -cf - . | zstd -T2 -2 -o /export/base.tar.zst
sha256sum /export/base.tar.zst | sed 's@/export/@/cache/@' > /export/base.sha256
