"""Isolated actual cupsd and IPP Everywhere simulation, with synthetic USB metadata."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import cups

BASE = Path('/tmp/ming-print')
USB = BASE / 'usb'
SPOOL = BASE / 'device-spool'
SOCKET = '/run/cups/cups.sock'
URI = 'ipp://localhost:8631/ipp/print'
RESULT = Path('/proof/ipp.json')
stages = {}
processes = []


def command(*args, timeout=20):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                          stdin=subprocess.DEVNULL, timeout=timeout).stdout


def start(*args):
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    processes.append(process)
    return process


def wait_until(check, seconds=50):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.5)
    raise TimeoutError("Timed out waiting for local service or print completion")


def snapshot(name):
    result = json.loads(command('runuser', '-u', 'qa-print', '--',
                                 sys.executable, '-IB', __file__, '--read', timeout=45))
    assert result['uid'] != 0
    value = result['status']
    assert 'SYNTHETIC-SERIAL' not in json.dumps(value)
    stages[name] = value
    return value


def make_usb():
    for path, fields in [
        ('1-2', {'idVendor': '04a9', 'idProduct': 'abcd', 'manufacturer': 'Canon',
                 'product': 'PIXMA iP4000', 'serial': 'SYNTHETIC-SERIAL'}),
        ('1-2:1.0', {'bInterfaceClass': '07', 'bInterfaceSubClass': '01',
                     'bInterfaceProtocol': '04'}),
    ]:
        directory = USB / path
        directory.mkdir()
        for key, value in fields.items():
            (directory / key).write_text(value + '\n')


def synthetic_page():
    # A tiny valid one-page PDF bearing only a geometric mark.
    page = b'0 0 0 rg 40 40 20 20 re f\n'
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << >> /Contents 4 0 R >>',
        b'<< /Length ' + str(len(page)).encode() + b' >>\nstream\n' + page + b'endstream',
    ]
    data = b'%PDF-1.4\n'
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data += f'{index} 0 obj\n'.encode() + obj + b'\nendobj\n'
    xref = len(data)
    data += b'xref\n0 5\n0000000000 65535 f \n'
    data += b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    data += f'trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    path = BASE / 'page.pdf'
    path.write_bytes(data)
    return path


def readable_cups():
    try:
        return cups.Connection(host=SOCKET).getPrinters() == {}
    except (cups.IPPError, cups.HTTPError, RuntimeError, OSError):
        return False


def ipp_request(operation, expectation, extra=''):
    query = BASE / 'query.test'
    query.write_text(f'''{{
  NAME "Local virtual printer"
  OPERATION {operation}
  GROUP operation-attributes-tag
  ATTR charset attributes-charset utf-8
  ATTR language attributes-natural-language en
  ATTR uri printer-uri $uri
  {extra}
  STATUS successful-ok
  EXPECT {expectation}
}}
''')
    try:
        command('ipptool', '-q', '-T', '3', URI, str(query), timeout=5)
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def run():
    assert {p.name for p in Path('/sys/class/net').iterdir()} == {'lo'}
    stages['phase'] = 'service-setup'
    stages['network'] = 'loopback-only'
    stages['usb_simulated'] = True
    stages['physical_printer'] = False
    stages['versions'] = {pkg: command('dpkg-query', '-W', '-f=${Version}', pkg)
                          for pkg in ('cups', 'cups-ipp-utils', 'printer-driver-gutenprint',
                                      'python3-cups', 'python3-cupshelpers')}
    stages['diagnostic_sha256'] = hashlib.sha256(Path('assets/ming-printer-status.py').read_bytes()).hexdigest()
    os.umask(0o022)
    BASE.mkdir(mode=0o755)
    USB.mkdir()
    SPOOL.mkdir()

    # Private D-Bus and Avahi, without DNS-SD advertisements or network peers.
    Path('/run/dbus').mkdir(exist_ok=True)
    start('dbus-daemon', '--system', '--nofork', '--nopidfile')
    wait_until(lambda: Path('/run/dbus/system_bus_socket').exists(), 10)
    config = BASE / 'avahi.conf'
    config.write_text('[server]\nuse-ipv4=yes\nuse-ipv6=no\nallow-interfaces=lo\n'
                      '[publish]\ndisable-publishing=yes\n')
    start('avahi-daemon', '--no-chroot', '--no-drop-root', '-f', str(config))

    config = Path('/etc/cups/cupsd.conf')
    old = config.read_text().splitlines()
    config.write_text('\n'.join(line for line in old if not line.split() or
                      line.split()[0].lower() not in ('listen', 'port', 'browsing', 'webinterface'))
                      + f'\nListen {SOCKET}\nBrowsing Off\nWebInterface No\n')
    Path('/run/cups').mkdir(exist_ok=True)
    start('cupsd', '-f')
    wait_until(readable_cups, 15)
    stages['local_socket_only'] = True
    first = snapshot('empty')
    assert first['cups'] == {'state': 'ready', 'queues': 0} and first['usb'] == []

    stages['phase'] = 'usb-fixture-and-installed-model'
    make_usb()
    plugged = snapshot('synthetic_plug')
    assert len(plugged['usb']) == 1 and plugged['usb'][0]['ipp_usb']
    models = command('lpinfo', '-m', timeout=30)
    assert any('gutenprint' in line.lower() and 'ip4000' in line.lower()
               for line in models.splitlines())
    stages['gutenprint_model_available'] = True
    stages['canon_match'] = plugged['usb'][0]['driver_match']

    USB.chmod(0)
    denied = snapshot('fixture_denied')
    assert not denied['usb_readable'] and not denied['usb']
    assert denied['cups'] == {'state': 'ready', 'queues': 0}
    USB.chmod(0o755)

    stages['phase'] = 'virtual-device-and-cups-queue'
    start('ippeveprinter', '-r', 'off', '-n', 'localhost', '-p', '8631', '-k',
          '-d', str(SPOOL), '-f', 'application/pdf,image/pwg-raster', 'Synthetic printer')
    wait_until(lambda: ipp_request('Get-Printer-Attributes', 'printer-state'), 18)
    command('lpadmin', '-p', 'local-ipp', '-E', '-v', URI, '-m', 'everywhere', timeout=30)
    installed = snapshot('one_queue')
    assert installed['cups'] == {'state': 'ready', 'queues': 1}
    assert installed['usb'][0]['ipp_usb']

    stages['phase'] = 'real-print-job'
    page = synthetic_page()
    response = command('runuser', '-u', 'qa-print', '--', 'lp', '-d', 'local-ipp',
                       '-t', 'Synthetic page', str(page))
    job_id = int(response.split('local-ipp-', 1)[1].split()[0])
    connection = cups.Connection(host=SOCKET)
    wait_until(lambda: connection.getJobAttributes(job_id)['job-state'] ==
               cups.IPP_JOB_COMPLETED, 75)
    # Get-Jobs need not return job-state unless the client explicitly asks for it.
    stages['phase'] = 'completed-at-cups-check-virtual-device'
    wait_until(lambda: ipp_request('Get-Jobs', 'job-state OF-TYPE enum WITH-VALUE 9',
                                   'ATTR keyword which-jobs completed\n'
                                   '  ATTR keyword requested-attributes job-id,job-state'), 30)

    receipts = [p for p in SPOOL.iterdir() if p.is_file() and p.stat().st_size > 0]
    actual = []
    for receipt in receipts:
        if receipt.stat().st_size > 16 * 1024 * 1024:
            raise ValueError('unexpectedly large synthetic print receipt')
        data = receipt.read_bytes()
        if data.startswith(b'%PDF-') or data.startswith((b'RaS2', b'RaS3')):
            actual.append({'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
    assert actual, 'printer did not retain a real document'
    stages['print'] = {'cups_completed': True, 'device_completed': True,
                       'input_sha256': hashlib.sha256(page.read_bytes()).hexdigest(),
                       'received': actual}

    stages['phase'] = 'remove-queue-and-unplug'
    command('lpadmin', '-x', 'local-ipp')
    shutil.rmtree(USB / '1-2:1.0')
    shutil.rmtree(USB / '1-2')
    last = snapshot('unplug_and_removed')
    assert last['cups'] == {'state': 'ready', 'queues': 0} and not last['usb']


if __name__ == '__main__':
    if sys.argv[1:] == ['--read']:
        spec = importlib.util.spec_from_file_location('status', 'assets/ming-printer-status.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        print(json.dumps({'uid': os.getuid(), 'status': module.collect(USB)}))
    else:
        verified = False
        try:
            run()
            stages['phase'] = 'complete'
            verified = True
        except Exception as error:
            stages['failure_type'] = type(error).__name__
            import traceback
            stages['lines'] = [frame.lineno for frame in traceback.extract_tb(error.__traceback__)
                               if frame.filename == __file__]
            stages['process_status'] = [p.poll() for p in processes]
            raise SystemExit(1) from None
        finally:
            RESULT.write_text(json.dumps({'verified': verified, 'stages': stages}, indent=2))
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
