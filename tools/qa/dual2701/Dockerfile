FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
RUN apt-get -o Acquire::Retries=3 update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends \
      build-essential meson ninja-build pkg-config libcmocka-dev \
      libxcb1-dev libxcb-res0-dev libxcb-randr0-dev libxcb-render0-dev libxcb-composite0-dev \
      libxcb-damage0-dev libfreetype-dev libfontconfig-dev libsystemd-dev \
      libx11-dev libxkbcommon-dev libpam0g-dev libaudit-dev libcap-ng-dev libselinux1-dev \
      libcairo2-dev libpango1.0-dev libgtk-4-dev libadwaita-1-dev \
      xserver-xorg-core xserver-xorg-video-dummy xkb-data x11-xserver-utils xauth \
      python3 python3-gi python3-gi-cairo python3-xlib python3-pil gir1.2-gtk-4.0 \
      gir1.2-gdkpixbuf-2.0 librsvg2-common gsettings-desktop-schemas libglib2.0-bin \
      adwaita-icon-theme fonts-noto-cjk dbus-x11 xdotool scrot && \
    useradd --create-home --shell /bin/bash mingdual && \
    install -d -m 700 -o mingdual -g mingdual /home/mingdual/proof /home/mingdual/runtime
COPY tools/qa/dual27/xorg.conf /etc/X11/xorg.conf
WORKDIR /opt/ming-lab
COPY desktop desktop
COPY tools/qa/dual27/probe_dual.py tools/qa/dual27/
COPY tools/qa/scaling27/probe.py tools/qa/scaling27/
COPY tools/qa/motion2701/motion.py tools/qa/motion2701/
COPY tools/qa/windowvm2701/guest.py tools/qa/windowvm2701/contract.py tools/qa/windowvm2701/
COPY tools/qa/dual2701/probe.py tools/qa/dual2701/pixels.py tools/qa/dual2701/
RUN meson setup /opt/ming-build desktop -Dtests=true && \
    ninja -C /opt/ming-build wm/ming-wm && \
    install -m755 /opt/ming-build/wm/ming-wm /usr/local/bin/ming-wm
USER mingdual
ENV HOME=/home/mingdual XDG_RUNTIME_DIR=/home/mingdual/runtime \
    XDG_DATA_HOME=/home/mingdual/.local/share XDG_CONFIG_HOME=/home/mingdual/.config \
    XDG_CACHE_HOME=/home/mingdual/.cache XDG_STATE_HOME=/home/mingdual/.local/state \
    LANG=C.UTF-8 GDK_BACKEND=x11 GSK_RENDERER=cairo GDK_SCALE=1 GTK_A11Y=none \
    GSETTINGS_BACKEND=keyfile MING_SESSION_DISABLE_POWER_SYSCALL=1 MING_DUMMY_ONLY=1
CMD ["/usr/bin/python3", "-IB", "tools/qa/dual2701/probe.py"]
