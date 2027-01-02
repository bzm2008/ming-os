#!/bin/bash
set -Eeuo pipefail
[[ -f /.dockerenv && $PWD == /src && -d /wm && ! -e /wm/ming-wm ]]
apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq
DEBIAN_FRONTEND=noninteractive apt-get install --no-install-recommends -yqq \
    ca-certificates gir1.2-gtk-4.0 python3-gi python3-gi-cairo python3-pil \
    meson ninja-build build-essential pkg-config libcmocka-dev libxcb1-dev libxcb-res0-dev \
    libxcb-randr0-dev libxcb-render0-dev libxcb-composite0-dev libxcb-damage0-dev libxcb-xfixes0-dev \
    libfreetype-dev libfontconfig-dev libsystemd-dev libx11-dev libxkbcommon-dev libpam0g-dev \
    libaudit-dev libcap-ng-dev libselinux1-dev libcairo2-dev libpango1.0-dev libgtk-4-dev \
    libadwaita-1-dev desktop-file-utils
export CFLAGS="-ffile-prefix-map=/src=. -fstack-protector-strong -Wformat -Werror=format-security"
export LDFLAGS="-Wl,-z,relro,-z,now"
meson setup /tmp/de desktop --prefix=/usr --libdir=lib -Doptimization=2 -Ddebug=false \
    -Db_ndebug=false -Dstrip=true -Dtests=true
ninja -C /tmp/de -j3 wm/ming-wm
install -m755 /tmp/de/wm/ming-wm /wm/ming-wm
strip --strip-unneeded /wm/ming-wm
sha256sum /wm/ming-wm
