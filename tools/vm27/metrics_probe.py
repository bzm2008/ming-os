"""Attach an external idle sampler only after an unmodified first login and restart."""
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

from candidate_identity import BETA
from update_fixture import appliance, identity, require

PAYLOAD = '/usr/local/lib/ming-qa-rc3-idle'
ENTRY = '/etc/xdg/autostart/ming-qa-rc3-idle.desktop'
# Do not execute the original vm-test entrypoint. Reuse just the counters.
LAUNCH = '''
if __name__ == '__main__':
    dmi = Path('/sys/class/dmi/id')
    if (os.geteuid() >= 1000 and os.getenv('HOME') == str(HOME)
            and os.getenv('XDG_CURRENT_DESKTOP') == 'Ming'
            and (dmi / 'product_name').read_text().strip() == 'MingLabBeta'
            and (dmi / 'sys_vendor').read_text().strip() == 'QEMU'
            and not Path('/run/live/medium').exists()
            and Path('/etc/ming-ota-slot').read_text().strip() == 'A'
            and json.loads(Path('/etc/ming-os-build.json').read_bytes()) == EXPECTED):
        record(HOME, sample)
'''


def installed_certificate(g):
    # The key is never read. Verify metadata and a public key from the
    # public certificate, whose per-machine uniqueness is checked separately.
    key = '/etc/ssl/private/ssl-cert-snakeoil.key'
    cert = '/etc/ssl/certs/ssl-cert-snakeoil.pem'
    for filename in (key, cert):
        require(g.is_file(filename) and g.realpath(filename) == filename,
                'missing bootstrap certificate or unsafe path')
        info = g.lstatns(filename)
        require(stat.S_ISREG(info['st_mode']) and info['st_uid'] == 0 and info['st_nlink'] == 1
                and 0 < info['st_size'] < 65536, 'unexpected certificate metadata')
        if filename == key:
            require(stat.S_IMODE(info['st_mode']) in (0o600, 0o640),
                    'local key readable by unauthorized users')
    public = subprocess.check_output(['openssl', 'x509', '-noout', '-pubkey'],
                                     input=g.read_file(cert), timeout=10)
    require(public.startswith(b'-----BEGIN PUBLIC KEY-----'), 'missing certificate public key')
    return dict(public_key_sha256=hashlib.sha256(public).hexdigest(), private_key_read=False,
                locked_permissions=True)


def prepare(vm):
    build = identity(vm)
    if build['version'] != BETA:
        return
    require(os.environ.get('CI') == 'true' and vm.metrics and (vm.extended or vm.lightweight_check)
            and vm.proc.poll() == 0 and vm.memory in (2048, 4096), 'expected stopped CI disk')
    base = Path(__file__).resolve().parents[1] / 'iso27/metrics27'
    source, sep, _ = base.read_text().partition('if __name__ == "__main__":')
    require(bool(sep), 'sampler layout changed')
    with appliance(vm, False) as (g, receipt):
        require(build == receipt and not any(g.exists(path) for path in
                (ENTRY, PAYLOAD, '/usr/lib/ming-os/metrics27', '/etc/xdg/autostart/ming-qa-metrics.desktop')),
                'test sampler unexpectedly shipped')
        expected = {k:v for k,v in build.items() if k not in ('iso_sha256', 'iso_size')}
        require(json.loads(g.read_file('/etc/ming-os-build.json')) == expected, 'different installed root')
        observed = installed_certificate(g)
        (vm.out/'installed-tls.json').write_text(json.dumps(observed))
        script = source + 'EXPECTED = ' + repr(expected) + '\n' + LAUNCH
        compile(script, PAYLOAD, 'exec')
        g.write(PAYLOAD, script.encode())
        g.chmod(0o755, PAYLOAD)
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=VM idle observation\n'
                        'Exec=' + PAYLOAD + '\nNoDisplay=true\n').encode())
        g.chmod(0o644, ENTRY)
    (vm.out/'external-sampler.json').write_text(json.dumps({
        'phase':'after-initial-reboot', 'included_in_iso':False,
        'build_id':build['build_id'], 'first_install_instrumented':False}))
