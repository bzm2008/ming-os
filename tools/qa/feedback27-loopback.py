"""Exercise a checked-out Scallion public diagnostics router on loopback only."""
import argparse
import http.client
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile

SERVER = """
import express from 'express'
import {createMingDiagnosticsRouter} from './routes/mingDiagnostics.js'
const app = express()
app.use(express.json())
app.use('/api/ming-diagnostics',createMingDiagnosticsRouter({storageDir:process.argv[1]}))
const s = app.listen(0,'127.0.0.1',()=>console.log(s.address().port))
process.stdin.on('end',()=>s.close())
process.stdin.resume()
"""


def exercise(checkout):
    client = runpy.run_path('assets/ming-feedback27.py')
    with tempfile.TemporaryDirectory(prefix='ming-reports-') as storage:
        with subprocess.Popen(['node', '--input-type=module', '-e', SERVER, storage],
                              cwd=checkout, env={'PATH': os.environ['PATH']},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, universal_newlines=True) as server:
            try:
                port = int(server.stdout.readline())

                def send(body):
                    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                    try:
                        conn.request('POST', client['ROUTE'], body,
                                     {'Content-Type': 'application/json; charset=utf-8', 'X-Ming-Consent':'reviewed-v1'})
                        response = conn.getresponse()
                        return response.status, response.read(4097)
                    finally:
                        conn.close()

                draft = client['new_draft']('E_POWER_SLOW')._replace(
                    version='27.0.0-alpha.4', note='local-only-synthetic-note')
                def refused(record):
                    try:
                        client['submit'](record, confirmed=bool(record.receipt), transport=send)
                    except PermissionError:
                        return
                    raise AssertionError('unexpected transmission')

                refused(draft)
                assert not list(Path(storage).iterdir())
                result = client['submit'](draft, confirmed=True, transport=send)
                refused(result)
                saved = json.loads((Path(storage)/(result.receipt+'.json')).read_text())
                assert saved['report_id'] == result.receipt
                assert saved['error_code'] == draft.issue and saved['version'] == draft.version
                assert draft.note not in str(saved)
                assert len(list(Path(storage).glob('*.json'))) == 1
                for issue in ('E_RECORDER_CAPTURE','E_PAPYRUS_EXPORT','E_WIFI_INLINE','E_PACKAGE_BUSY'):
                    assert send(client['wire_bytes'](client['new_draft'](issue)))[0] == 201
                assert send(client['wire_bytes'](draft))[0] == 429
                print(json.dumps(dict(transport='loopback', synthetic=True, received=5,
                                      cancel_requests=0, repeat_requests=0,
                                      private_note_included=False, limit_status=429)))
            finally:
                server.terminate()
                server.wait(timeout=10)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('scallion', type=Path)
    exercise(parser.parse_args().scallion)
