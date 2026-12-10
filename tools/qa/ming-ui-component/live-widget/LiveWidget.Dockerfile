# Isolated graphics and location test fixture, never shipped in Ming OS.
FROM debian@sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d
RUN apt-get -o APT::Update::Error-Mode=any update && apt-get install -y --no-install-recommends \
    ca-certificates dbus libglib2.0-bin geoclue-2.0 xdg-desktop-portal xdg-desktop-portal-gtk \
    xvfb xauth openbox x11-utils xdotool imagemagick tesseract-ocr tesseract-ocr-chi-sim fonts-noto-cjk adwaita-icon-theme \
    python3-gi python3-cairo python3-gi-cairo python3-pyatspi at-spi2-core gir1.2-gtk-3.0 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/sh ming-weather-qa
COPY probe-live-widget.py run-live-widget.sh /opt/ming-glance-live/
ENTRYPOINT ["/bin/sh", "/opt/ming-glance-live/run-live-widget.sh"]
