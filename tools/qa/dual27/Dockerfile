FROM debian:13
RUN apt-get -o Acquire::Retries=3 update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends \
      xserver-xorg-core xserver-xorg-video-dummy xkb-data x11-xserver-utils xauth \
      python3 python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-gdkpixbuf-2.0 \
      librsvg2-common gsettings-desktop-schemas libglib2.0-bin adwaita-icon-theme \
      fonts-noto-cjk dbus-x11 xdotool scrot && \
    useradd --create-home --shell /bin/bash mingdual && \
    install -d -m 700 -o mingdual -g mingdual /home/mingdual/proof /home/mingdual/runtime
COPY tools/qa/dual27/xorg.conf /etc/X11/xorg.conf
WORKDIR /opt/ming-lab
COPY tools/qa/dual27/probe_dual.py tools/qa/dual27/
COPY tools/qa/scaling27/probe.py tools/qa/scaling27/
COPY desktop/shell/ming_shell desktop/shell/ming_shell
COPY desktop/design/wallpapers/terrace.png desktop/design/wallpapers/
USER mingdual
ENV HOME=/home/mingdual XDG_RUNTIME_DIR=/home/mingdual/runtime \
    XDG_DATA_HOME=/home/mingdual/.local/share XDG_CONFIG_HOME=/home/mingdual/.config \
    XDG_CACHE_HOME=/home/mingdual/.cache XDG_STATE_HOME=/home/mingdual/.local/state \
    LANG=C.UTF-8 GDK_BACKEND=x11 GSK_RENDERER=cairo GDK_SCALE=1 GTK_A11Y=none \
    GSETTINGS_BACKEND=keyfile MING_SESSION_DISABLE_POWER_SYSCALL=1 MING_DUMMY_ONLY=1
CMD ["/usr/bin/python3", "-IB", "tools/qa/dual27/probe_dual.py"]
