FROM debian:13@sha256:44d3090379a2b9c3035efbb6c4176fcd8f10c4ee8cb929b545126f6dc320b02f
RUN apt-get -o Acquire::Retries=3 update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends \
      cups cups-client cups-ipp-utils python3-cups python3-cupshelpers \
      printer-driver-gutenprint dbus-daemon avahi-daemon && \
    rm -rf /var/lib/apt/lists/* && \
    useradd -m -s /bin/sh qa-print && \
    install -d -m 700 /proof
WORKDIR /opt/ming-print
COPY assets/ming-printer-status.py assets/
COPY tools/qa/print2702 tools/qa/print2702
RUN chmod 755 assets tools tools/qa tools/qa/print2702 && chmod 644 assets/ming-printer-status.py tools/qa/print2702/probe.py
ENV LC_ALL=C.UTF-8 CUPS_SERVER=/run/cups/cups.sock
CMD ["/usr/bin/python3", "-IB", "tools/qa/print2702/probe.py"]
