FROM debian:13 AS base
RUN rm -f /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources \
 && printf '%s\n' 'Types: deb' 'URIs: http://deb.debian.org/debian' 'Suites: trixie trixie-updates' 'Components: main' 'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' > /etc/apt/sources.list.d/qa.sources \
 && printf '%s\n' '' 'Types: deb' 'URIs: http://security.debian.org/debian-security' 'Suites: trixie-security' 'Components: main' 'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' >> /etc/apt/sources.list.d/qa.sources \
 && printf '%s\n' 'Acquire::AllowInsecureRepositories "false";' 'APT::Get::AllowUnauthenticated "false";' 'Acquire::Retries "2";' 'APT::Update::Error-Mode "any";' > /etc/apt/apt.conf.d/99-qa-signature \
 && apt-get update -q \
 && DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends \
    ca-certificates dbus dbus-x11 dbus-user-session xvfb xauth openbox wmctrl xdotool x11-utils \
    procps python3 python3-pil python3-xlib scrot ffmpeg \
    libgl1-mesa-dri mesa-utils libxcb-randr0 libxcb-composite0 libxcb-damage0 \
    libxcb-render0 adwaita-icon-theme shared-mime-info desktop-file-utils \
    xdg-utils xdg-user-dirs at-spi2-core libnotify-bin tesseract-ocr tesseract-ocr-eng \
    fontconfig fonts-dejavu-core fonts-dejavu-mono fonts-noto-cjk fonts-noto-color-emoji \
    hicolor-icon-theme xfonts-base locales dconf-gsettings-backend gsettings-desktop-schemas \
    libxcb-cursor0 libxcb-xinerama0 libxkbcommon-x11-0 \
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-libav \
 && printf '%s\n' 'en_US.UTF-8 UTF-8' 'zh_CN.UTF-8 UTF-8' > /etc/locale.gen \
 && locale-gen \
 && useradd --create-home --uid 10001 --shell /bin/sh catalogfixture
COPY guest.sh session.py /opt/catalog/
RUN chmod 755 /opt/catalog/guest.sh

FROM base AS app
ARG PACKAGE
RUN case "$PACKAGE" in deepin-movie|deepin-calculator|deepin-album|deepin-screen-recorder) ;; *) exit 2;; esac \
 && DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends "$PACKAGE"
ENV PACKAGE=$PACKAGE
ENTRYPOINT ["/opt/catalog/guest.sh"]
