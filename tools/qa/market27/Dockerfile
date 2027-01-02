FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
ARG LAB_UID=1001
RUN apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any -qq update && \
    DEBIAN_FRONTEND=noninteractive apt-get -yqq --no-install-recommends install \
    python3-gi python3-gi-cairo python3-pil gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gdkpixbuf-2.0 \
    librsvg2-common gsettings-desktop-schemas libglib2.0-bin adwaita-icon-theme dbus-x11 xvfb xauth \
    locales fontconfig fonts-noto-cjk fonts-noto-color-emoji fonts-dejavu-core scrot xdotool ca-certificates && \
    localedef -i zh_CN -f UTF-8 zh_CN.UTF-8 && useradd -M -u "$LAB_UID" mingmarket
ENV LANG=zh_CN.UTF-8 LANGUAGE=zh_CN:zh USER=mingmarket HOME=/tmp
USER mingmarket
