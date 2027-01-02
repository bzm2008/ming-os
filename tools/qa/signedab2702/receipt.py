"""Compressed-root smoke: real offline-status CLI, synthetic staged bytes only."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

CLI = Path('/usr/local/bin/ming-update')
BASE = Path('/var/lib/ming-update')
DIR = BASE/'offline'
STAGE = BASE/'ab-staging'


def run(*args, success=True):
    p = subprocess.run([str(a) for a in args], input=b'', stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=15)
    assert p.returncode == (0 if success else 1)
    return json.loads(p.stdout)


def main():
    assert sys.flags.isolated and __debug__ and os.getuid() == 0
    assert sys.argv == ['-', '--extracted-root-only']
    assert any(v.split()[4] == str(BASE) and ' - tmpfs ' in v
               for v in Path('/proc/self/mountinfo').read_text().splitlines())
    assert not list(BASE.iterdir())
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    assert build['version'] in ('27.0.2','27.0.3') and CLI.is_file() and not CLI.is_symlink()
    # The signed stage and boot tests run separately with a complete old client.
    # Here only the exact writer fragment and the installed status command run.
    text = CLI.read_text()
    start = '    local record_tmp="${OFFLINE_BUNDLE_CACHE}'
    end = '\n}\n\noffline_bundle_status()'
    assert text.count(start) == text.count(end) == 1
    body = text[text.index(start):text.index(end)]
    assert '/usr/local/sbin' not in body
    assert run(CLI, 'offline-status') == {'status':'none', 'ok':True}
    DIR.mkdir(mode=0o700)
    STAGE.mkdir(mode=0o700)
    iso = STAGE/'display-only.iso'
    payload = b'Ming lab receipt fixture. Deliberately not a bootable image.\n'
    iso.write_bytes(payload)
    iso.chmod(0o600)
    details = json.dumps(dict(version=build['version'], build_id=build['build_id'],
                              payload_sha256=hashlib.sha256(payload).hexdigest()))
    cmd = '''set -euo pipefail
umask 077
OFFLINE_BUNDLE_CACHE=/var/lib/ming-update/offline
bundle=synthetic; bundle_sha=$1; payload=display-only; result=$2; target_iso=$3
receipt(){
''' + body + '\n}\nreceipt\n'
    result = run('/bin/bash','-c',cmd,'_',hashlib.sha256(b'synthetic').hexdigest(),details,iso)
    file = DIR/'staging.json'
    assert result["status"] == 'staged' and result["state_path"] == str(file)
    assert stat.S_IMODE(file.stat().st_mode)==0o600 and file.stat().st_uid==0 and not file.is_symlink()
    assert json.loads(file.read_bytes())['scan'] == json.loads(details)
    row = run(CLI,'offline-status')
    assert row['ok'] and row['status']=='staged' and row['iso_path']==str(iso)
    assert row['build_id']==build['build_id'] and row['version']==build['version']
    iso.write_bytes(b'damaged')
    bad = run(CLI,'offline-status',success=False)
    assert bad['ok'] is False and bad['status']=='failed'
    iso.write_bytes(payload)
    assert run(CLI,'offline-status')==row and list(DIR.iterdir())==[file]
    transaction_receipt = False
    if build['version'] == '27.0.3':
        # New writers release staging space immediately. Exercise the exact
        # pending-transaction reader against a synthetic file on this tmpfs.
        start = 'offline_transaction_status() {'
        assert text.count(start) == 1
        function = text[text.index(start):text.index('\n}\n', text.index(start))+2]
        assert '/home/' not in function and '/usr/local/sbin/' not in function
        read = ['bash', '-euc', function+'\noffline_transaction_status "$1" "$2"', '_', file, BASE/'tx']
        run('/bin/bash','-c',cmd,'_',hashlib.sha256(b'synthetic').hexdigest(),details,'')
        assert json.loads(file.read_bytes())['iso_path'] == ''
        tx = dict(version=build['version'],build_id=build['build_id'],status='pending',
                  checksum=hashlib.sha256(payload).hexdigest())
        (BASE/'tx').write_text(json.dumps(tx))
        assert run(*read)['status'] == 'staged'
        for bad in (dict(checksum='0'*64),dict(build_id='wrong'),dict(version='wrong')):
            (BASE/'tx').write_text(json.dumps({**tx, **bad}))
            assert run(*read, success=False)['ok'] is False
        (BASE/'tx').write_text(json.dumps(dict(tx, status='confirmed')))
        assert run(*read) == {'status':'none','ok':True}
        transaction_receipt = True
    print(json.dumps(dict(passed=True,empty_stdin=True,real_status_entry=True,writer_fragment=True,
        transaction_receipt=transaction_receipt,
        cli_sha256=hashlib.sha256(CLI.read_bytes()).hexdigest(),source=build["source_commit"],
        receipt_mode="0600",damaged_rejected=True,restored=True,synthetic_payload=True,
        full_offline_stage=False,slot_change=False)))


if __name__ == '__main__':
    main()
