FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
ARG QA_UID
RUN apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 -yqq install --no-install-recommends \
    passwd systemd dbus-x11 xvfb xauth libx11-6 python3 python3-gi python3-gi-cairo \
    gir1.2-adw-1 fonts-noto-cjk adwaita-icon-theme librsvg2-common && \
    test -x /usr/bin/busctl && useradd -u "$QA_UID" -s /bin/bash lightqa
USER lightqa
WORKDIR /tmp
CMD ["/bin/bash", "/qa/session"]
