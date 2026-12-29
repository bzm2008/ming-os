FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
RUN apt-get -o Acquire::Retries=2 -o APT::Update::Error-Mode=any update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends \
    python3 python3-gi gir1.2-atspi-2.0 at-spi2-core python3-pyatspi dbus-x11 \
    xvfb xauth firefox-esr fonts-noto-cjk ca-certificates python3-xlib passwd && \
    useradd -u 1000 -m -s /usr/sbin/nologin qa && \
    mkdir -p /usr/lib/firefox-esr/distribution
COPY policies.json /usr/lib/firefox-esr/distribution/policies.json
COPY gate.py site.py ming_wps_handoff.py /qa/
ENV HOME=/home/qa GNOME_ACCESSIBILITY=1 GDK_BACKEND=x11 XDG_SESSION_TYPE=x11 LANG=C.UTF-8
USER 1000:1000
WORKDIR /home/qa
ENTRYPOINT ["xvfb-run","-a","-s","-screen 0 1680x1050x24 -nolisten tcp","dbus-run-session","--","python3","-IB","/qa/site.py"]
