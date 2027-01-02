FROM debian:13
RUN rm -f /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources /etc/apt/apt.conf.d/docker-clean \
 && printf '%s\n' 'Types: deb' 'URIs: http://deb.debian.org/debian' 'Suites: trixie' 'Components: main' 'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' > /etc/apt/sources.list.d/qa.sources \
 && printf '%s\n' 'Types: deb' 'URIs: http://deb.debian.org/debian' 'Suites: trixie-updates' 'Components: main' 'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' '' 'Types: deb' 'URIs: http://security.debian.org/debian-security' 'Suites: trixie-security' 'Components: main' 'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' > /etc/apt/sources.list.d/qa-update.sources \
 && printf '%s\n' 'Acquire::AllowInsecureRepositories "false";' 'APT::Get::AllowUnauthenticated "false";' 'Acquire::Retries "2";' 'APT::Update::Error-Mode "any";' > /etc/apt/apt.conf.d/99-qa-signature \
 && printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod 755 /usr/sbin/policy-rc.d \
 && apt-get update -q \
 && DEBIAN_FRONTEND=noninteractive apt-get install -yq --no-install-recommends \
    ca-certificates sudo dbus dbus-x11 dbus-user-session xvfb xauth openbox wmctrl xdotool x11-utils \
    procps python3 python3-apt python3-yaml python3-pil python3-xlib python3-psutil python3-gi scrot ffmpeg \
    libgl1-mesa-dri mesa-utils libxcb-randr0 libxcb-composite0 libxcb-damage0 \
    libxcb-render0 adwaita-icon-theme shared-mime-info desktop-file-utils appstream \
    xdg-utils xdg-user-dirs at-spi2-core gir1.2-atspi-2.0 libatk-adaptor libnotify-bin libglib2.0-bin libgtk-3-bin \
    tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim \
    fontconfig fonts-dejavu-core fonts-noto-cjk fonts-noto-color-emoji \
    hicolor-icon-theme xfonts-base locales dconf-gsettings-backend gsettings-desktop-schemas \
    libxcb-cursor0 libxcb-xinerama0 libxkbcommon-x11-0 \
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-libav \
 && printf '%s\n' 'en_US.UTF-8 UTF-8' 'zh_CN.UTF-8 UTF-8' > /etc/locale.gen \
 && locale-gen \
 && useradd --create-home --uid 10001 --groups sudo --shell /bin/sh catalogfixture \
 && python3 -c 'import secrets; print("catalogfixture:" + secrets.token_hex(32))' | chpasswd \
 && install -d -m700 -o catalogfixture -g catalogfixture /home/catalogfixture/.config \
 && install -d -m755 /evidence /run/user \
 && install -d -m700 -o catalogfixture -g catalogfixture /home/catalogfixture/.config/ming-os /run/user/10001 /tmp/catalog-runtime /evidence/session \
 && install -d -m700 /evidence/backend \
 && printf 'configured\n' > /home/catalogfixture/.config/ming-os/oobe-account-done \
 && chown catalogfixture:catalogfixture /home/catalogfixture/.config/ming-os/oobe-account-done \
 && touch /etc/ming-catalog-release27-disposable \
 && sed -i 's@URIs: http://@URIs: https://@' /etc/apt/sources.list.d/qa.sources /etc/apt/sources.list.d/qa-update.sources \
 && apt-get clean && apt-get update -q
COPY assets/ming-store-core.py assets/ming-store-control.py assets/ming_install_review.py assets/ming_apt_plan.py /opt/catalog/
COPY assets/ming-store-catalog/ /usr/share/ming-os/store/catalog/
COPY tools/qa/catalog-release27/backend.py tools/qa/catalog-release27/dynamic.py tools/qa/catalog-release27/session.py tools/qa/catalog-release27/process_identity.py tools/qa/catalog-release27/dialog_actions.py tools/qa/catalog-release27/dialog_rules.py tools/qa/catalog-release27/snapshot-versions.json tools/qa/catalog-release27/native-history-targets.json /opt/catalog/
# The runner stages the Docker context with umask 077. Allow only reading the
# root-owned application code/catalog by the ordinary fixture UID.
RUN chmod 755 /opt/catalog /usr/share/ming-os/store /usr/share/ming-os/store/catalog \
 && chmod 644 /opt/catalog/*.py \
 && find /usr/share/ming-os/store/catalog -type d -exec chmod 755 {} + \
 && find /usr/share/ming-os/store/catalog -type f -exec chmod 644 {} + \
 && python3 /opt/catalog/dynamic.py
CMD ["sleep", "infinity"]
