# Test-only Debian 13 fixture. Never include this image or static coordinate in a release.
FROM debian@sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d
RUN apt-get -o APT::Update::Error-Mode=any update && apt-get install -y --no-install-recommends \
    dbus libglib2.0-bin geoclue-2.0 xdg-desktop-portal xdg-desktop-portal-gtk xvfb xauth \
    python3-gi gir1.2-gtk-3.0 && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/sh ming-weather-qa
COPY probe-native-location.py run-native-location.sh /opt/ming-weather-qa/
ENTRYPOINT ["/bin/sh", "/opt/ming-weather-qa/run-native-location.sh"]
