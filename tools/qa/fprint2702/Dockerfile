FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
# Install Debian's binaries and retrieve precisely their matching source tests
# using signed Debian source indices. No services are started during the build.
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod 755 /usr/sbin/policy-rc.d \
    && sed 's/^Types: deb$/Types: deb-src/' /etc/apt/sources.list.d/debian.sources > /etc/apt/sources.list.d/source.sources \
    && apt-get -qq update \
    && apt-get -o Acquire::Retries=3 -yqq install --no-install-recommends \
       fprintd libpam-fprintd libpam-modules gir1.2-fprint-2.0 python3-gi python3-cairo \
       python3-dbus python3-dbusmock python3-pypamtest libpam-wrapper dbus \
       gcc libc6-dev libpam0g-dev lbzip2 \
    && mkdir /opt/fprintd-fixture /proof \
    && install -d -o _apt -m 0755 /tmp/source \
    && cd /tmp/source \
    && version=$(dpkg-query -W -f='${source:Version}' fprintd) \
    && apt-get -o Acquire::Retries=3 source --download-only "fprintd=$version" \
    && sha256sum fprintd* > /proof/source-archives.txt \
    && tar -xf fprintd_*.orig.tar.* -C /opt/fprintd-fixture --strip-components=1 --wildcards \
       '*/tests/fprintd.py' '*/tests/output_checker.py' '*/tests/dbusmock/*.py' '*/tests/pam/test_pam_fprintd.py' \
    && dpkg-query -W fprintd libpam-fprintd libfprint-2-2 libpam0g libpam-modules python3-dbusmock > /proof/package-versions.txt \
    && useradd -M -s /usr/sbin/nologin ming-fprint-fixture \
    && printf 'ming-fprint-fixture:fixture-only-2702\n' | chpasswd \
    && apt-get clean
COPY pam-probe.c /opt/lab/pam-probe.c
RUN gcc -Wall -Wextra -Werror -O2 /opt/lab/pam-probe.c -lpam -o /opt/lab/pam-probe
COPY probe.py /opt/lab/probe.py
ENTRYPOINT ["/usr/bin/python3", "/opt/lab/probe.py"]
