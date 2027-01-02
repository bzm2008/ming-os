FROM debian:trixie-slim
RUN apt-get -o Acquire::Retries=2 update && apt-get -yq --no-install-recommends install python3 python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 libglib2.0-bin gsettings-desktop-schemas xvfb xauth dbus-x11 fonts-noto-cjk adwaita-icon-theme firmware-ath9k-htc firmware-carl9170 && apt-get clean && rm -rf /var/lib/apt/lists/* && useradd --create-home --shell /bin/bash wifilab && mkdir -p /lab
WORKDIR /lab
COPY assets/ming-device-control.py assets/ming-settings.py assets/ming_argparse.py /lab/assets/
COPY tools/qa/usb-wifi-settings2703/probe.py /lab/probe.py
USER wifilab
ENV HOME=/home/wifilab GDK_BACKEND=x11 GSK_RENDERER=cairo GTK_A11Y=none GTK_IM_MODULE=simple GSETTINGS_BACKEND=memory LANG=C.UTF-8
CMD ["sh","-ec","dpkg-query -W firmware-ath9k-htc firmware-carl9170; for i in ath9k_htc/htc_9271-1.4.0.fw ath9k_htc/htc_7010-1.4.0.fw carl9170-1.fw; do test -s /usr/lib/firmware/\"$i\" || test -s /usr/lib/firmware/\"$i\".xz || test -s /usr/lib/firmware/\"$i\".zst; done; test -s /usr/share/doc/firmware-ath9k-htc/copyright && test -s /usr/share/doc/firmware-carl9170/copyright; dbus-run-session -- xvfb-run -a /usr/bin/python3 -IB /lab/probe.py"]
