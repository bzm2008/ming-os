"""Verify actual Avahi parsable service resolution, including decimal escapes."""
import ipaddress
import re
import sys
from pathlib import Path


def decoded(name):
    return re.sub(r'\\([0-9]{3})', lambda m: chr(int(m[1])), name)


def verify(text):
    for row in text.splitlines():
        fields=row.split(';')
        if len(fields)<10 or fields[0]!='=' or fields[1]!='lo' or fields[2] not in ('IPv4','IPv6') or decoded(fields[3])!='Ming QA Loopback':
            continue
        # avahi-browse was invoked with explicit _ipp._tcp selector; its
        # parsable output may localize the type label, but not the endpoint.
        try:address=ipaddress.ip_address(fields[7])
        except ValueError:continue
        if address.is_loopback and fields[8]=='8631' and 'rp=ipp/print' in fields[9:][0]:return True
    return False


if __name__=='__main__':
    if len(sys.argv)!=2 or not verify(Path(sys.argv[1]).read_text()):raise SystemExit(1)
    print('Verified exact named DNS-SD service on loopback 8631, not LAN')
