FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
RUN apt-get -o Acquire::Retries=3 update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends \
      network-manager iproute2 dbus-daemon dbus-x11 curl python3 python3-gi python3-gi-cairo \
      gir1.2-gtk-4.0 gir1.2-adw-1 gsettings-desktop-schemas adwaita-icon-theme librsvg2-common \
      xvfb xauth scrot fonts-noto-cjk pciutils usbutils rfkill && \
    rm -rf /var/lib/apt/lists/* && \
    install -d -m 700 /proof /run/ming-ethernet /run/ming-ethernet/home /run/ming-ethernet/session
WORKDIR /opt/ming-ethernet
COPY assets/ming-settings.py assets/ming-device-control.py assets/ming-ui-tokens.py assets/ming_time27.py assets/
COPY assets/ming-device-control.py /usr/local/bin/ming-device-control
COPY assets/ming_argparse.py /usr/local/bin/ming_argparse.py
RUN chmod 755 /usr/local/bin/ming-device-control && /usr/local/bin/ming-device-control ethernet-status --help > /dev/null
COPY tools/qa/ethernet2702 tools/qa/ethernet2702
ENV HOME=/run/ming-ethernet/home XDG_RUNTIME_DIR=/run/ming-ethernet/session \
    DBUS_SYSTEM_BUS_ADDRESS=unix:path=/run/ming-ethernet/bus \
    LANG=C.UTF-8 GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none GTK_IM_MODULE=simple \
    GSETTINGS_BACKEND=memory GIO_USE_VFS=local MING_SESSION_DISABLE_POWER_SYSCALL=1
CMD ["/usr/bin/python3", "-IB", "tools/qa/ethernet2702/probe.py"]
