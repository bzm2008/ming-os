FROM debian:13
ARG QA_UID
RUN apt-get -qq update && DEBIAN_FRONTEND=noninteractive apt-get -yqq \
    -o Acquire::Retries=3 --no-install-recommends install \
    passwd python3 python3-gi python3-gi-cairo python3-xlib python3-pyqt6 qt6-qpa-plugins \
    gir1.2-gtk-3.0 gir1.2-gtk-4.0 gir1.2-adw-1 librsvg2-common adwaita-icon-theme \
    fcitx5 fcitx5-chinese-addons fcitx5-pinyin fcitx5-table fcitx5-module-chttrans fcitx5-frontend-gtk3 \
    fcitx5-frontend-gtk4 fcitx5-frontend-qt6 fonts-noto-cjk fonts-dejavu-core \
    firefox-esr xvfb xauth dbus-x11 xdotool scrot && \
    useradd -u "$QA_UID" -m -s /bin/bash mingwriting
USER mingwriting
CMD ["/bin/bash", "/qa/run"]
