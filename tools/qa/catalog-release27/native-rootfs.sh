#!/bin/bash
# Only a temporary GitHub-hosted builder container. No host disks are mounted.
set -Eeuo pipefail
[[ -f /.dockerenv && $PWD == / && ! -e /target && -d /out && -f /src/tools/qa/catalog-release27/native-rootfs.sh ]]
stamp="${1:?}"
release_sha="${2:?}"
[[ $stamp =~ ^[0-9]{8}T[0-9]{6}Z$ && $release_sha =~ ^[a-f0-9]{64}$ ]]
origin="https://snapshot.debian.org/archive/debian/$stamp/"
export DEBIAN_FRONTEND=noninteractive
apt-get -q update --error-on=any -o Acquire::Retries=2
apt-get install -yq --no-install-recommends debootstrap ca-certificates curl gpgv debian-archive-keyring
curl --fail --location --max-time 60 "${origin}dists/trixie/InRelease" -o /tmp/ming-native-InRelease
printf '%s  /tmp/ming-native-InRelease\n' "$release_sha" | sha256sum -c -
gpgv --keyring /usr/share/keyrings/debian-archive-keyring.gpg /tmp/ming-native-InRelease
mkdir /target
# Those two authenticated early trixie snapshots carry init-system-helpers
# with usrmerge | usr-is-merged, and 2024-03 dbus explicitly requires >=38.
# Minbase's modern bootstrap package list omitted this old archive marker.
# Install the actual archive package only on the standard merged-/usr layout.
include=ca-certificates
merged_options=()
case "$stamp" in
  20230701T000000Z) expected_merged=35 ;;
  20240301T000000Z) expected_merged=39 ;;
  *) expected_merged= ;;
esac
if [[ -n $expected_merged ]]; then
  include+=,usr-is-merged
  merged_options+=(--merged-usr)
fi
debootstrap --force-check-gpg --keyring=/usr/share/keyrings/debian-archive-keyring.gpg \
  --variant=minbase --include="$include" "${merged_options[@]}" trixie /target "$origin"
if [[ -n $expected_merged ]]; then
  for directory in bin sbin lib; do
    [[ -L /target/$directory && $(readlink /target/$directory) == "usr/$directory" ]]
  done
  [[ $(chroot /target dpkg-query -W -f='${Version}:${db:Status-Abbrev}' usr-is-merged) == "$expected_merged:ii " ]]
fi
# The isolated target retains its own package-managed archive keyring. A
# separate current official builder keyring covers the later signed update.
install -d /target/usr/local/share /target/etc/apt/sources.list.d /target/etc/apt/apt.conf.d
install -m644 /usr/share/keyrings/debian-archive-keyring.gpg /target/usr/local/share/ming-qa-debian-keyring.gpg
: > /target/etc/apt/sources.list
cat > /target/etc/apt/sources.list.d/qa.sources <<SOURCES
Types: deb
URIs: $origin
Suites: trixie
Components: main
Signed-By: /usr/local/share/ming-qa-debian-keyring.gpg
Check-Valid-Until: no
SOURCES
printf '%s\n' 'Acquire::AllowInsecureRepositories "false";' 'APT::Get::AllowUnauthenticated "false";' \
  'Acquire::Retries "2";' 'APT::Update::Error-Mode "any";' > /target/etc/apt/apt.conf.d/99-qa-signature
printf '#!/bin/sh\nexit 101\n' > /target/usr/sbin/policy-rc.d
chmod 755 /target/usr/sbin/policy-rc.d
cleanup() {
  umount /target/dev 2>/dev/null || true
  umount /target/sys 2>/dev/null || true
  umount /target/proc 2>/dev/null || true
}
trap cleanup EXIT
mount -t proc proc /target/proc
mount -t sysfs sysfs /target/sys
mount --bind /dev /target/dev
cp /etc/resolv.conf /target/etc/resolv.conf
chroot /target apt-get update -q --error-on=any
chroot /target apt-get check
chroot /target apt-get install -yq --no-install-recommends \
  ca-certificates sudo dbus dbus-x11 dbus-user-session xvfb xauth openbox wmctrl xdotool x11-utils \
  procps python3 python3-apt python3-yaml python3-pil python3-xlib python3-psutil python3-gi scrot ffmpeg \
  libgl1-mesa-dri mesa-utils libxcb-randr0 libxcb-composite0 libxcb-damage0 libxcb-render0 \
  adwaita-icon-theme shared-mime-info desktop-file-utils appstream xdg-utils xdg-user-dirs at-spi2-core \
  gir1.2-atspi-2.0 libatk-adaptor libnotify-bin libglib2.0-bin libgtk-3-bin fontconfig fonts-dejavu-core fonts-noto-cjk fonts-noto-color-emoji \
  hicolor-icon-theme xfonts-base locales dconf-gsettings-backend gsettings-desktop-schemas \
  libxcb-cursor0 libxcb-xinerama0 libxkbcommon-x11-0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-libav
printf '%s\n' 'en_US.UTF-8 UTF-8' 'zh_CN.UTF-8 UTF-8' > /target/etc/locale.gen
chroot /target locale-gen
chroot /target useradd --create-home --uid 10001 --groups sudo --shell /bin/sh catalogfixture
chroot /target python3 -c 'import secrets; print("catalogfixture:" + secrets.token_hex(32))' | chroot /target chpasswd
chroot /target install -d -m700 -o catalogfixture -g catalogfixture /home/catalogfixture/.config
chroot /target install -d -m755 /evidence /run/user
chroot /target install -d -m700 -o catalogfixture -g catalogfixture /home/catalogfixture/.config/ming-os /run/user/10001 /tmp/catalog-runtime /evidence/session
chroot /target install -d -m700 /evidence/backend
printf 'configured\n' > /target/home/catalogfixture/.config/ming-os/oobe-account-done
chown 10001:10001 /target/home/catalogfixture/.config/ming-os/oobe-account-done
touch /target/etc/ming-catalog-release27-disposable
chroot /target apt-get clean
chroot /target dpkg --audit
# Fresh rootfs retains only the verified snapshot and fixture, no mounted kernel paths.
cleanup
trap - EXIT
tar -C /target --numeric-owner --sort=name -czf /out/native-rootfs.tar.gz .
sha256sum /out/native-rootfs.tar.gz > /out/native-rootfs.sha256
