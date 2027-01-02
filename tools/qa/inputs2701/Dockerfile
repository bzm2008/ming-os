FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
ARG QA_UID
RUN apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 -yqq install --no-install-recommends \
    passwd build-essential meson ninja-build pkg-config libcmocka-dev \
    libxcb1-dev libxcb-res0-dev libxcb-randr0-dev libxcb-render0-dev libxcb-composite0-dev \
    libxcb-damage0-dev libfreetype-dev libfontconfig-dev libsystemd-dev \
    libx11-dev libxkbcommon-dev libpam0g-dev libaudit-dev libcap-ng-dev libselinux1-dev \
    libcairo2-dev libpango1.0-dev libgtk-4-dev libadwaita-1-dev \
    python3 python3-xlib python3-pil python3-gi python3-gi-cairo python3-pyqt6 python3-pytest \
    gir1.2-gtk-3.0 qt6-qpa-plugins librsvg2-common adwaita-icon-theme dbus-x11 \
    fcitx5 fcitx5-chinese-addons fcitx5-pinyin fcitx5-table fcitx5-module-chttrans \
    fcitx5-frontend-gtk3 fcitx5-frontend-gtk4 fcitx5-frontend-qt6 \
    xvfb xauth x11-utils xdotool fonts-noto-cjk fonts-dejavu-core && \
    useradd -m -u "$QA_UID" -s /bin/bash inputqa
USER inputqa
WORKDIR /tmp
CMD ["/bin/bash", "/source/tools/qa/inputs2701/run"]
