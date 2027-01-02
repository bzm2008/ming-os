FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
ARG TEST_USER
RUN apt-get -o Acquire::Retries=3 -o APT::Update::Error-Mode=any update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get -yqq install --no-install-recommends \
    python3-gi python3-gi-cairo python3-pil python3-xlib python3-dbus python3-pytest \
    gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gdkpixbuf-2.0 libx11-6 libxcb1 \
    xauth xvfb x11-utils dbus-x11 libnotify-bin fonts-noto-cjk fonts-dejavu-core \
    fonts-noto-color-emoji tesseract-ocr-eng tesseract-ocr procps librsvg2-common \
    gcc pkg-config libpango1.0-dev tesseract-ocr-chi-sim xdotool gsettings-desktop-schemas at-spi2-core python3-pyatspi locales adwaita-icon-theme && \
    localedef -i zh_CN -f UTF-8 zh_CN.UTF-8 && useradd -M -d /tmp/home -u "$TEST_USER" mingci && \
    touch /usr/bin/ming-shell && chmod 0444 /usr/bin/ming-shell
WORKDIR /code
COPY desktop/shell desktop/shell
COPY desktop/greeter/lightdm27 desktop/greeter/lightdm27
COPY desktop/lock/src desktop/lock/src
COPY tools/vm27 tools/vm27
COPY assets assets
COPY tools/qa/enroll2702 tools/qa/enroll2702
COPY tools/iso27/owner tools/iso27/owner

# Compile the synthetic renderer while building. Runtime tmpfs stays noexec.
RUN --network=none python3 -IB -c 'import runpy,sys; sys.stdout.write(runpy.run_path("tools/qa/enroll2702/ui/replay.py")["MAIN"])' \
    | cc -I desktop/lock/src desktop/lock/src/lock-visual.c -x c - -o /opt/lock-render-fixture $(pkg-config --cflags --libs pangocairo)
