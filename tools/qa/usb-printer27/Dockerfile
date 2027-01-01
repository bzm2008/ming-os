FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
# Only Debian's signed standard repositories. No new vendor repository.
RUN apt-get -o Acquire::AllowInsecureRepositories=false -o Acquire::Retries=3 update && \
    apt-get -o APT::Get::AllowUnauthenticated=false -yq --no-install-recommends install \
      cups cups-client cups-filters printer-driver-gutenprint system-config-printer \
      dbus dbus-user-session dbus-x11 systemd systemd-sysv udev usbutils iproute2 procps sudo \
      python3 python3-gi python3-pil gir1.2-gtk-4.0 gir1.2-adw-1 xvfb xauth xdotool scrot fonts-noto-cjk \
      tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim && \
    mkdir /qa-inventory && dpkg-query -W -f='${binary:Package}\t${Version}\t${Installed-Size}\t${source:Package}\n' > /qa-inventory/before.tsv && \
    apt-get -o APT::Get::AllowUnauthenticated=false -yq --no-install-recommends install \
      ipp-usb system-config-printer-udev avahi-daemon avahi-utils cups-pk-helper \
      printer-driver-hpcups printer-driver-brlaser printer-driver-escpr && \
    dpkg-query -W -f='${binary:Package}\t${Version}\t${Installed-Size}\t${source:Package}\n' > /qa-inventory/after.tsv && \
    python3 -B -c 'import pathlib,subprocess; lines=lambda path:{r.split("\t")[0]:r.split("\t")[1] for r in pathlib.Path(path).read_text().splitlines()}; a=lines("/qa-inventory/after.tsv"); b=lines("/qa-inventory/before.tsv"); print("\n\n".join(subprocess.check_output(["apt-cache","show",p+"="+a[p]],text=True).strip() for p in sorted(a.keys()-b.keys())))' > /qa-inventory/added-apt.txt
