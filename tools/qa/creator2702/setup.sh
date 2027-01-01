#!/bin/bash
set -euo pipefail
[[ -f /.dockerenv && $(id -u) == 0 &&
    "$(dpkg --print-architecture)" == amd64 && ! -e /home/creator-lab ]]
. /etc/os-release
[[ "$ID" == debian && "$VERSION_CODENAME" == trixie ]]
export DEBIAN_FRONTEND=noninteractive
# Match the currently shipped ISO's archive components (not non-free, no i386).
cat > /etc/apt/sources.list.d/debian.sources <<'EOF'
Types: deb
URIs: https://deb.debian.org/debian
Suites: trixie trixie-updates
Components: main contrib non-free-firmware
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg

Types: deb
URIs: https://security.debian.org/debian-security
Suites: trixie-security
Components: main contrib non-free-firmware
Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg
EOF
# Bootstrap the minimal container with its maintained signed Debian index.
# Debian Docker's immutable slim base may not yet have HTTPS root certificates.
if [[ ! -s /etc/ssl/certs/ca-certificates.crt ]]; then
    sed -i 's@URIs: https://@URIs: http://@' /etc/apt/sources.list.d/debian.sources
    apt-get -o Acquire::Retries=2 -o APT::Update::Error-Mode=any update -qq
    apt-get -yqq --no-install-recommends install ca-certificates
    sed -i 's@URIs: http://@URIs: https://@' /etc/apt/sources.list.d/debian.sources
fi
apt-get -o Acquire::Retries=2 -o APT::Update::Error-Mode=any update -qq
# The immutable container image is older than trixie-security. Apply routine
# OS updates before the Store test as the ISO builder does, never within or
# on behalf of the app's transaction. Do not loosen protected-package rules.
apt-get -yqq --no-remove --no-install-recommends upgrade
apt-get -yqq --no-install-recommends install \
  python3 python3-apt passwd sudo desktop-file-utils gtk-update-icon-cache \
  libglib2.0-bin dbus-x11 xvfb xauth xdotool openbox x11-utils fonts-dejavu-core \
  libgl1-mesa-dri libglx-mesa0
# The released 27.0.1 base already ships these multimedia packages.
# Use the same baseline in the small lab; the deliberately lean container's
# Kdenlive dependency plan hit the product's size safety gate.
# Do not alter the gate or preinstall Kdenlive or other apps under test.
multimedia=(ffmpeg python3-mlt libmlt-data gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-libav)
for package in "${multimedia[@]}"; do
    tr ' ' '\n' < /code/tools/iso27/packages | grep -Fx "$package" >/dev/null
done
apt-get -yqq --no-install-recommends install "${multimedia[@]}"
dpkg-query -W "${multimedia[@]}" > /proof/multimedia-baseline.txt
# The real Store stages downloads before a no-network installation.
# Docker's image-layer cleanup hook would otherwise remove the staged DEBs.
rm -f /etc/apt/apt.conf.d/docker-clean
rm -f /etc/apt/apt.conf.d/docker-autoremove-suggests
test -z "$(dpkg --print-foreign-architectures)"

useradd -u 1100 -U -m -G sudo -s /usr/sbin/nologin creator-lab
printf 'creator-lab:%s\n' "$(head -c32 /dev/urandom | base64)" | chpasswd
install -o 1100 -g 1100 -m 0700 -d /run/user/1100
runuser -u creator-lab -- mkdir -p /home/creator-lab/.config/ming-os
runuser -u creator-lab -- sh -c 'printf "configured\n" > /home/creator-lab/.config/ming-os/oobe-account-done'
install -m 0755 -d /usr/share/ming-os/store/catalog /usr/share/applications /usr/share/icons/hicolor
install -m 0644 /code/assets/ming-store-catalog/*.json /usr/share/ming-os/store/catalog/
# Real launcher state policy checks for the presence of this installed file.
# Product Shell is not run in this minimal lab; apps use their real desktop files.
install -m 0755 /code/desktop/shell/ming-shell /usr/bin/ming-shell
chown root:1100 /proof
chmod 0775 /proof
