FROM debian:13
RUN apt-get -o Acquire::Retries=3 update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends \
      xserver-xorg-core xserver-xorg-video-dummy xkb-data x11-xserver-utils xauth xinput \
      python3 python3-gi python3-gi-cairo python3-xlib python3-cairo gir1.2-gtk-4.0 \
      gir1.2-poppler-0.18 gir1.2-adw-1 gir1.2-gdkpixbuf-2.0 librsvg2-common \
      gsettings-desktop-schemas libglib2.0-bin adwaita-icon-theme fonts-noto-cjk dbus-x11 scrot && \
    test -s /usr/lib/xorg/modules/input/inputtest_drv.so && \
    useradd --create-home --shell /bin/bash touchlab && \
    install -d -m 700 -o touchlab -g touchlab /home/touchlab/proof /home/touchlab/runtime
COPY tools/qa/dual27/xorg.conf /etc/X11/xorg.conf
RUN sed -i -e '/AutoEnableDevices/d' -e 's/2304 800/1280 800/' \
      -e '/Identifier "MingDummyOnly"/a\    InputDevice "Ming touch fixture" "CorePointer"' /etc/X11/xorg.conf && \
    printf '\nSection "InputDevice"\n    Identifier "Ming touch fixture"\n    Driver "inputtest"\n    Option "DeviceType" "Touch"\n    Option "TouchCount" "5"\n    Option "SocketPath" "/home/touchlab/runtime/touch.sock"\nEndSection\n' >> /etc/X11/xorg.conf
WORKDIR /opt/ming-lab
COPY desktop/greeter/lightdm27 /usr/lib/ming-os/lightdm27
COPY tools/iso27/owner/view.py /usr/libexec/ming-owner-view
COPY apps/ming-reader apps/ming-reader
COPY assets assets
COPY tools/qa/touch2702 tools/qa/touch2702
USER touchlab
ENV HOME=/home/touchlab XDG_RUNTIME_DIR=/home/touchlab/runtime LANG=C.UTF-8 \
    GDK_BACKEND=x11 GSK_RENDERER=cairo GDK_SCALE=1 GTK_A11Y=none GTK_IM_MODULE=simple \
    GSETTINGS_BACKEND=memory MING_SESSION_DISABLE_POWER_SYSCALL=1
CMD ["/usr/bin/python3", "-IB", "tools/qa/touch2702/probe.py"]
