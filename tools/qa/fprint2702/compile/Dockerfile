FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 \
    GTK_A11Y=none GSK_RENDERER=cairo GDK_BACKEND=x11 GSETTINGS_BACKEND=memory
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod 755 /usr/sbin/policy-rc.d \
 && apt-get -o Acquire::Retries=3 update -qq \
 && apt-get -o Acquire::Retries=3 install -yqq --no-install-recommends \
    gcc libc6-dev pkg-config libpam0g-dev libsystemd-dev libx11-dev libxkbcommon-dev libcairo2-dev libpango1.0-dev \
    lightdm libpam-gnome-keyring libpam-systemd dbus-daemon xauth xvfb python3-gi gir1.2-adw-1 \
    gir1.2-gtk-4.0 gir1.2-gdkpixbuf-2.0 librsvg2-common adwaita-icon-theme fonts-noto-cjk \
 && mkdir /proof && cp /etc/pam.d/common-auth /proof/common-auth.before \
 && apt-get -o Acquire::Retries=3 install -yqq --no-install-recommends fprintd libfprint-2-2 libpam-fprintd \
 && dpkg-query -W lightdm libpam0g libpam-gnome-keyring libpam-systemd libsystemd0 gcc fprintd libfprint-2-2 libpam-fprintd > /proof/packages.txt \
 && apt-get clean
RUN --network=none useradd --create-home -s /bin/bash fpfixture && umask 077 \
 && python3 -c 'import secrets; print(secrets.token_hex(20))' > /opt/fixture-only \
 && printf 'fpfixture:%s\n' "$(cat /opt/fixture-only)" | chpasswd
WORKDIR /src
COPY . .
CMD ["/usr/bin/python3","-IB","tools/qa/fprint2702/compile/check.py"]
