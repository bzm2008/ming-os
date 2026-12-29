FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
ARG QA_UID
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends \
    dbus-x11 xauth xvfb gir1.2-gtk-3.0 gir1.2-gtk-4.0 gir1.2-adw-1 python3-gi python3-gi-cairo \
    adwaita-icon-theme fonts-noto-cjk librsvg2-common && useradd -m -u "$QA_UID" lists
USER lists
ENV MING_LIST_LAB=disposable GDK_BACKEND=x11 GSK_RENDERER=cairo LANG=C.UTF-8 PAPYRUS_LOCAL_MODEL_PORT=1
