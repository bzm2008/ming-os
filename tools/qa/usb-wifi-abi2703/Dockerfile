FROM debian:trixie-slim
# Only signed Debian archive packages. No optional third-party repository.
RUN set -eux; \
    if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i 's/^Components: main$/Components: main non-free-firmware/' /etc/apt/sources.list.d/debian.sources; \
    fi; \
    apt-get -o Acquire::Retries=2 -o APT::Update::Error-Mode=any update; \
    apt-get -yq --no-install-recommends install build-essential kmod python3 libelf-dev \
      linux-headers-6.12.124+deb13-amd64=6.12.124-1 \
      firmware-realtek=20250410-2 firmware-mediatek=20250410-2 \
      firmware-atheros=20250410-2 firmware-brcm80211=20250410-2 firmware-libertas=20250410-2; \
    mkdir -p /inventory; cd /inventory; \
    apt-get download linux-image-6.12.124+deb13-amd64=6.12.124-1; \
    sha256sum *.deb > /inventory/kernel-deb.sha256; \
    dpkg-query -W linux-headers-6.12.124+deb13-amd64 firmware-realtek firmware-mediatek firmware-atheros firmware-brcm80211 firmware-libertas > /inventory/versions.tsv; \
    apt-get clean; rm -rf /var/lib/apt/lists/*; \
    mkdir /work /proof; chmod 1777 /work /proof
COPY audit.py /audit.py
USER 65534:65534
WORKDIR /work
ENTRYPOINT ["python3","-IB","/audit.py"]
