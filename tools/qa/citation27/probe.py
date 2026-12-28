"""Independent CI entry point. Reuse the unmodified, bounded two-slot KVM coordinator."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]/'vm27')]
import workspace_probe as lab
from fixture import SEED
from proof import PINNED, PICTURES, check, digest, document, painted, validate

ORIGINAL_PREPARE = lab.prepare
SENTINEL = '/usr/local/lib/ming-os/ming-sentinel'


def seed(path):
    def run(*args):
        subprocess.run(args, check=True, cwd=path, timeout=20, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run('openssl', 'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
        '-subj', '/CN=Ming Disposable Citation QA', '-keyout', 'ca.key', '-out', 'ca.crt',
        '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
        '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
        '-addext', 'nameConstraints=critical,permitted;DNS:example.com')
    run('openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=example.com',
        '-keyout', 'leaf.key', '-out', 'leaf.csr')
    (path/'extensions').write_text('basicConstraints=critical,CA:FALSE\nsubjectAltName=DNS:example.com\n'
                                  'extendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\n')
    run('openssl', 'x509', '-req', '-days', '1', '-CA', 'ca.crt', '-CAkey', 'ca.key', '-CAcreateserial',
        '-in', 'leaf.csr', '-extfile', 'extensions', '-out', 'leaf.crt')
    run('openssl', 'verify', '-CAfile', 'ca.crt', '-verify_hostname', 'example.com', 'leaf.crt')
    run('certutil', '-N', '--empty-password', '-d', 'sql:.')
    run('certutil', '-A', '-d', 'sql:.', '-n', 'Offline Fixture', '-t', 'C,,', '-i', 'ca.crt')


def prepare(vm):
    ORIGINAL_PREPARE(vm)
    with tempfile.TemporaryDirectory(dir=vm.work) as tmp, lab.appliance(vm, False) as (g, _):
        path = Path(tmp)
        seed(path)
        uid = g.statns('/home/mingtester')['st_uid']
        check(1000 <= uid < 60000 and g.realpath('/var/lib') == '/var/lib'
              and not g.exists(str(SEED)) and not g.is_symlink(str(SEED)))
        g.mkdir(str(SEED))
        g.chmod(0o700, str(SEED))
        for name in ('cert9.db', 'key4.db', 'ca.crt', 'leaf.crt', 'leaf.key'):
            target = str(SEED/name)
            g.write(target, (path/name).read_bytes())
            g.chmod(0o600, target)
            g.chown(uid, -1, target)
        g.chown(uid, -1, str(SEED))


def inspect(vm):
    events = vm.report['events']
    vm.report['suite'] = 'citation27'
    vm.report['slot_mapping'] = {'papyrus': 'TLS fixture preflight', 'workflow': 'installed desktop citation'}
    vm.report['not_tested'] = ['external website', 'Scallion or model', 'physical hardware', '2 GiB']
    check(vm.report.get('guest_shutdown') and events[-1:] == ['done'])
    prefix = str(lab.guest.CACHE/'ming-workflow-vm') + '/'
    with lab.appliance(vm, True) as (g, build):
        lab.verify_oobe(g)
        data = json.loads(lab.read(g, prefix+'report.json', 16384))
        validate(data, build['source_commit'])
        vm.report['results']['citation'] = data
        for key, installed in [('extension', lab.EXTENSION), ('sentinel', SENTINEL)]:
            if key in data:
                check(g.realpath(installed) == installed and g.checksum('sha256', installed) == data[key])
        if 'installed_pins' in data.get('events', []):
            for target, expected in PINNED.items():
                check(g.realpath(target) == target and g.is_file(target)
                      and g.checksum('sha256', target) == expected)
            vm.report['installed_files_verified'] = len(PINNED)
        outputs = vm.report['sanitized_png_sha256'] = {}
        for key in PICTURES:
            if key not in data:
                continue
            raw = lab.read(g, prefix+key+'.png', 6*1024**2)
            check(digest(raw) == data[key])
            with Image.open(io.BytesIO(raw)) as im:
                check(im.format == 'PNG' and 300 <= im.width <= 1280 and 180 <= im.height <= 1000)
                image = Image.new('RGB', im.size)
                image.paste(im.convert('RGB'))
                check(painted(image))
                target = vm.report_path.parent/(key+'.png')
                image.save(target)
                outputs[key] = digest(target.read_bytes())
        for name, key in [('Cedar.docx', 'document'), ('Edited.docx', 'edited')]:
            if key in data:
                raw = lab.read(g, prefix+name, 350000)
                check(digest(raw) == data[key])
                document(raw, edited=key == 'edited')
        vm.report['passed'] = data['passed'] and events == [
            'session', 'papyrus-start', 'papyrus-pass', 'workflow-start', 'workflow-pass', 'done']


def main(folder):
    trial, batch, reviewed = (HERE / 'checkpoint').read_text().split()
    check(trial and batch and lab.ci_only() and os.environ['CANDIDATE_SHA'] == reviewed
          and reviewed == (HERE.parents[1] / 'vm27/workspace-candidate').read_text().split()[1])
    # These hooks exist only inside this harness process. Product files, the
    # installation path, event sequence, identity and deadlines are unchanged.
    lab.SOURCES.update({'papyrus.py': HERE/'preflight.py', 'workflow.py': HERE/'guest.py',
                        'base.py': lab.ROOT/'tools/qa/workflow27/guest.py',
                        'fixture.py': HERE/'fixture.py', 'proof.py': HERE/'proof.py'})
    lab.prepare = prepare
    lab.inspect = inspect
    lab.main(folder, 4096)


if __name__ == '__main__':
    try:
        check(len(sys.argv) == 2)
        main(Path(sys.argv[1]).resolve())
    except Exception as error:
        print('Citation probe stopped', type(error).__name__, flush=True)
        raise SystemExit(1) from None
