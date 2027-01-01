#!/bin/bash
set -Eeuo pipefail
[[ -f /.dockerenv && -d /src && -d /proof && $(id -u) == 0 && $(ls /sys/class/net | paste -sd' ' -) == lo ]]
[[ $(stat -c %u /proof) =~ ^[0-9]+$ ]]
cp /qa-inventory/{before.tsv,after.tsv,added-apt.txt} /proof/
python3 -B - <<'PY'
from pathlib import Path
import json,re
before={line.split('\t')[0]:line.split('\t')[1:] for line in Path('/qa-inventory/before.tsv').read_text().splitlines()}
after={line.split('\t')[0]:line.split('\t')[1:] for line in Path('/qa-inventory/after.tsv').read_text().splitlines()}
added={n:dict(version=x[0],installed_kib=int(x[1]),source=x[2]) for n,x in after.items() if n not in before}
metadata={}
for paragraph in Path('/qa-inventory/added-apt.txt').read_text().split('\n\n'):
 fields=dict(line.split(': ',1) for line in paragraph.splitlines() if ': ' in line)
 if 'SHA256' in fields and 'Filename' in fields and 'Size'in fields:
  metadata[(fields['Package'],fields['Version'])]=fields
for n,info in added.items():
 row=metadata[(n.split(':')[0],info['version'])]; assert re.fullmatch('[0-9a-f]{64}',row['SHA256']) and row['Filename'].startswith('pool/main/'),(n,row)
 info.update(deb_bytes=int(row['Size']),sha256=row['SHA256'],source_path=row['Filename'])
assert not set(before)-set(after) and 'cups-browsed' not in after
result=dict(added=added,added_count=len(added),deb_bytes=sum(x['deb_bytes'] for x in added.values()),installed_kib=sum(x['installed_kib'] for x in added.values()),source='Debian signed APT indexes; fresh test subset, not ISO size')
Path('/proof/packages.json').write_text(json.dumps(result,indent=2))
PY
mkdir -p /tmp/ming-build/iso27 /run/dbus /run/cups /tmp/qa-print-spool
: >/tmp/ming-build/iso27/.building
python3 -IB /src/tools/iso27/printer-profile --apply
python3 -IB /src/tools/iso27/printer-profile --check /
cp /etc/ipp-usb/ipp-usb.conf /etc/avahi/avahi-daemon.conf /etc/cups/cupsd.conf /proof/
install -Dm755 /src/assets/ming-printer-status.py /usr/local/bin/ming-printer-status
# No host network or host USB mounts. A real local CUPS daemon and D-Bus.
dbus-daemon --system --fork --nopidfile
avahi-daemon --daemonize --no-chroot
# Test the actual local DNS-SD API, not a LAN broadcast. If Debian cannot
# register/resolve loopback services, continue explicit IPP checks but fail
# the overall loopback-discovery gate honestly.
avahi-publish-service 'Ming QA Loopback' _ipp._tcp 8631 'rp=ipp/print' >/tmp/qa-avahi-publish.log 2>&1 &
AVAHI_PUB=$!
DNS_SD=false
for i in {1..8}; do
    timeout 5 avahi-browse -rtp _ipp._tcp > /tmp/qa-avahi-browse.txt 2>/dev/null || true
    if python3 -B /src/tools/qa/usb-printer27/loopback.py /tmp/qa-avahi-browse.txt; then DNS_SD=true; break;fi
    sleep .2
done
cp /tmp/qa-avahi-{publish.log,browse.txt} /proof/
kill "$AVAHI_PUB" 2>/dev/null || true
printf '%s\n' "$DNS_SD" > /proof/loopback-dnssd.txt
/usr/sbin/cupsd -t
/usr/sbin/cupsd -f >/tmp/cupsd.log 2>&1 &
CUPSD=$!
trap 'kill "$CUPSD" ${IPP_PID:-} 2>/dev/null || true; wait "$CUPSD" 2>/dev/null || true' EXIT
for i in {1..25}; do lpstat -r 2>/dev/null | grep -q 'scheduler is running' && break; sleep .2; done
lpstat -r | grep 'scheduler is running'
useradd -m -s /bin/bash printerqa
# Explicit no sudo/lpadmin grants. Test official read-only UI status as normal account.
! id -nG printerqa | grep -Eq '^(.* )?(sudo|lpadmin)( |$)'
runuser -u printerqa -- /usr/local/bin/ming-printer-status --json > /proof/no-usb.json
python3 -B - <<'PY'
import json
x=json.load(open('/proof/no-usb.json'));assert x['usb']==[] and x['cups']=={'state':'ready','queues':0},x
PY
# Test actual installed model databases with canonical legacy model identifiers
# from package metadata. No external/device driver installed at runtime.
runuser -u printerqa -- /usr/bin/python3 -B /src/tools/qa/usb-printer27/models.py > /proof/model-matches.json
# Real driverless IPP client and job delivery, on the sole isolated loopback.
ippeveprinter -r off -n localhost -p 8631 -f application/pdf,image/pwg-raster,image/urf -k -d /tmp/qa-print-spool -M 'Ming QA' -m 'Synthetic IPP' 'Ming QA IPP Printer' >/tmp/ippeve.log 2>&1 &
IPP_PID=$!
for i in {1..25}; do ipptool -q -T 2 ipp://localhost:8631/ipp/print /usr/share/cups/ipptool/get-printer-attributes.test 2>/dev/null && break; sleep .5; done
ipptool -T 5 ipp://localhost:8631/ipp/print /usr/share/cups/ipptool/get-printer-attributes.test > /proof/ipp-attributes.txt
# Non-admin cannot change local queues. No password prompt or group added.
if timeout 8 runuser -u printerqa -- lpadmin -p forbidden_qa -v ipp://localhost:8631/ipp/print -m everywhere -E </dev/null >/tmp/denied.log 2>&1; then echo 'normal user unexpectedly configured printer' >&2;exit 1;fi
! lpstat -p forbidden_qa 2>/dev/null
lpadmin -p mingqa_ipp -v ipp://localhost:8631/ipp/print -m everywhere -E -o printer-is-shared=false
runuser -u printerqa -- /usr/local/bin/ming-printer-status --json > /proof/with-queue.json
python3 -B - <<'PY'
import json
x=json.load(open('/proof/with-queue.json'));assert x['usb']==[] and x['cups']=={'state':'ready','queues':1},x
PY
printf 'Ming OS synthetic printer fixture only\n' >/tmp/qa-document.txt
chmod 644 /tmp/qa-document.txt
runuser -u printerqa -- lp -d mingqa_ipp /tmp/qa-document.txt > /proof/print-request.txt
for i in {1..45}; do test -n "$(find /tmp/qa-print-spool -type f -size +0c -print -quit)" && break;sleep .5;done
find /tmp/qa-print-spool -type f -size +0c -printf '%s\n' > /proof/ipp-spool-bytes.txt
test -s /proof/ipp-spool-bytes.txt
# Neither CUPS nor production ipp-usb advertises/opens a LAN printer listener.
ss -ltnp > /proof/listeners.txt
python3 -B - <<'PY'
from pathlib import Path
import re
lines=Path('/proof/listeners.txt').read_text().splitlines()
rows=[v for v in lines if 'cupsd' in v]
assert rows and all(re.search(r'\b127\.0\.0\.1:631\b|\[::1\]:631\b',v) for v in rows),rows
assert not any('ipp-usb' in v for v in lines),'no USB device: ipp-usb unexpectedly active'
PY
# The actual Ming Tools print page button launches the diagnostic under the
# normal account and existing CUPS client. Xvfb is private to this lab.
chown printerqa /tmp/qa-document.txt
runuser -u printerqa -- xvfb-run -a -s '-screen 0 1280x800x24' dbus-run-session -- \
 /usr/bin/python3 -B /src/tools/qa/usb-printer27/ui.py /tmp/ming-printer-ui.png
cp /tmp/ming-printer-ui.png /proof/
tesseract /proof/ming-printer-ui.png stdout -l chi_sim+eng --psm 11 2>/dev/null | tr -d '[:space:]' > /proof/ui-ocr.txt
grep -E 'USB.{0,6}打印机|打印机.{0,6}USB' /proof/ui-ocr.txt
grep -E '未发现|未找到' /proof/ui-ocr.txt
printf '{"passed":%s,"loopback_dns_sd":%s,"usb_real":false,"usb_fault_simulation":true,"real_cups_ipp_job":true,"ordinary_user_ui":true,"ordinary_admin_denied":true,"local_listener_only":true,"physical_model_tested":false,"security_release_hold":true}\n' "$DNS_SD" "$DNS_SD" > /proof/report.json
test "$DNS_SD" = true
