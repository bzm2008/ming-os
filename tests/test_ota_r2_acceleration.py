"""Real loopback TLS range routes with deterministic failures; no public transfer."""
import hashlib
import json
import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import ssl
import subprocess
import threading
import time

import pytest
from assets import ming_ota_mirrors as ota

PAYLOAD = bytes(range(251)) * 5000
HASH = hashlib.sha256(PAYLOAD).hexdigest()
URL = f'https://downloads.sca-hub.cn/ota/{HASH}.iso'
IPS = ['8.8.8.8', '1.1.1.1']  # virtual fixture addresses, mapped on connect to loopback only
CHUNK = 262144


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    cert, key, config = [tmp_path / name for name in ('cert', 'key', 'openssl.cnf')]
    config.write_text('[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ext\n'
                      '[dn]\nCN=downloads.sca-hub.cn\n[ext]\n'
                      'subjectAltName=DNS:downloads.sca-hub.cn\nbasicConstraints=critical,CA:TRUE\n')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-keyout', str(key), '-out', str(cert), '-config', str(config)],
                   check=True, stdout=subprocess.PIPE,stderr=subprocess.PIPE, timeout=15)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    sni, entries, servers, workers = [], [], [], []
    server_context.set_servername_callback(lambda sock, name, ctx: sni.append(name))
    controls = {'status': {}, 'corrupt': False, 'bad_tag': False}
    for idx in range(2):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                line = self.headers.get('Range')
                assert isinstance(line,str) and line.startswith('bytes=')
                start, end = map(int, line[len('bytes='):].split('-'))
                node = self.server.node
                entries.append((node, start, end, self.headers.get('Host'), self.headers.get('If-Match')))
                assert self.path == f'/ota/{HASH}.iso'
                probe = start == ota.PROBE_START
                if not probe and (node, start) in controls['status']:
                    self.send_error(controls['status'][node, start])
                    return
                if node == 0:
                    time.sleep(.04)
                body = PAYLOAD[start:end+1]
                if controls['corrupt'] and not probe:
                    body = b'X' * len(body)
                tag = '"wrong"' if controls['bad_tag'] and node == 1 else '"fixture"'
                self.send_response(206)
                reported = start + int(bool(controls.get('bad_range') and not probe))
                self.send_header('Content-Range', f'bytes {reported}-{end}/{len(PAYLOAD)}')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('ETag', tag)
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.node = idx
        server.socket = server_context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        servers.append(server)
        workers.append(worker)
    connect = socket.create_connection
    def local_only(address, *args, **kwargs):
        assert address[0] in IPS and address[1] == 443
        return connect(('127.0.0.1', servers[IPS.index(address[0])].server_port), *args, **kwargs)
    monkeypatch.setattr(socket, 'create_connection', local_only)
    monkeypatch.setattr(ota, 'getproxies', lambda: {})
    ctx = ssl.create_default_context(cafile=str(cert))
    def run(path, context=ctx):
        return ota.accelerate_r2(ota.public_target(URL, len(PAYLOAD), HASH), path,
                                 resolve=lambda: IPS, ctx=context, chunk=CHUNK, min_size=1)
    run.ports = [server.server_port for server in servers]
    run.cert = cert
    try:
        yield run, entries, sni, controls
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for worker in workers:
            worker.join(timeout=5)


def test_exact_tls_resume_and_faster_route(fixture, tmp_path):
    run, entries, sni, controls = fixture
    target = tmp_path / 'partial'
    original = 12345
    target.write_bytes(PAYLOAD[:original])
    run(target)
    assert target.read_bytes() == PAYLOAD
    assert set(sni) == {ota.HOST}
    assert all(item[3] == ota.HOST for item in entries)
    assert {e[0] for e in entries if e[1] == ota.PROBE_START} == {0, 1}
    data = [e for e in entries if e[1] != ota.PROBE_START]
    assert data[0][0] == 1
    assert sorted(e[1] for e in data) == list(range(original, len(PAYLOAD), CHUNK))
    assert all(e[4] == '"fixture"' for e in data)


def test_route_fails_then_standby(fixture, tmp_path):
    run, entries, _, controls = fixture
    controls['status'][1, 0] = 503
    target = tmp_path / 'partial'
    run(target)
    assert target.read_bytes() == PAYLOAD
    assert (1, 0) in [(e[0], e[1]) for e in entries]
    assert (0, 0) in [(e[0], e[1]) for e in entries]


def test_interrupted_batch_keeps_contiguous_prefix(fixture, tmp_path):
    run, entries, _, controls = fixture
    target = tmp_path / 'partial'
    for node in range(2):
        controls['status'][node, CHUNK*2] = 503
    with pytest.raises(ota.RangeError):
        run(target)
    assert target.read_bytes() == PAYLOAD[:CHUNK*2]
    controls['status'].clear()
    entries.clear()
    run(target)
    assert target.read_bytes() == PAYLOAD
    assert all(e[1] >= CHUNK*2 for e in entries if e[1] != ota.PROBE_START)


def test_corruption_never_replaces_original_prefix(fixture, tmp_path):
    run, _, _, controls = fixture
    controls['corrupt'] = True
    target = tmp_path / 'partial'
    target.write_bytes(PAYLOAD[:110])
    with pytest.raises(ota.RangeError, match='SHA256'):
        run(target)
    assert target.read_bytes() == PAYLOAD[:110]


def test_untrusted_tls_and_inconsistent_tags_rejected(fixture, tmp_path):
    run, entries, _, controls = fixture
    target = tmp_path / 'partial'
    with pytest.raises(ota.PolicyError, match='TLS'):
        run(target, ssl.create_default_context())
    assert not entries
    controls['bad_tag'] = True
    with pytest.raises(ota.PolicyError, match='ETag'):
        run(target)
    assert target.stat().st_size == 0


def test_denial_no_retry_alternate_for_denied_range(fixture, tmp_path):
    run, entries, _, controls = fixture
    controls['status'][1, 0] = 403
    target = tmp_path / 'partial'
    with pytest.raises(ota.PolicyError, match='403'):
        run(target)
    assert (0, 0) not in [(e[0], e[1]) for e in entries]
    assert target.stat().st_size == 0


def test_proxy_skip_before_network_and_strict_origin(monkeypatch, tmp_path):
    monkeypatch.setattr(ota, 'getproxies', lambda: {'https': 'http://proxy.invalid'})
    with pytest.raises(ota.RangeError, match='proxy'):
        ota.accelerate_r2(ota.public_target(URL, len(PAYLOAD), HASH), tmp_path/'partial',
                          resolve=lambda: pytest.fail('must not resolve'), min_size=1)
    assert not (tmp_path/'partial').exists()
    for url in (URL.replace('downloads.sca-hub.cn', 'evil.invalid'), URL+'?redirect=x',
                URL.replace(HASH, '0'*64)):
        with pytest.raises(ota.PolicyError):
            ota.public_target(url, len(PAYLOAD), HASH)


def test_bad_range_never_committed(fixture, tmp_path):
    run, _, _, controls = fixture
    controls['bad_range'] = True
    with pytest.raises(ota.RangeError):
        run(tmp_path/'partial')
    assert (tmp_path/'partial').stat().st_size == 0


def test_redirect_not_followed(fixture, tmp_path):
    run, entries, _, controls = fixture
    controls['status'][1, 0] = 302
    with pytest.raises(ota.PolicyError, match='302'):
        run(tmp_path/'partial')
    assert (0, 0) not in [(e[0], e[1]) for e in entries]


def test_actual_shell_signed_dispatch_with_local_https(fixture, tmp_path):
    run, entries, sni, controls = fixture
    if not all(shutil.which(t) for t in ('bash','minisign','jq','sha256sum')):
        pytest.skip('actual shell/minisign/jq/sha256sum required')
    work = Path(__file__).resolve().parents[1]
    src = (work/'modules/06_ota_update.sh').read_text()
    def extract(name):
        begin = '\n' + name + '() {\n'
        return name + '() {\n' + src.split(begin,1)[1].split('\n}\n',1)[0] + '\n}\n'
    script = tmp_path/'shell.sh'
    key,pub = tmp_path/'sign.sec',tmp_path/'sign.pub'
    subprocess.run(['minisign','-G','-W','-p',str(pub),'-s',str(key)],check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    body = {'schema':'ming.update.discovery.v1','available':True,'has_update':True,'ready':True,
            'delivery':'iso','capability':'transactional-slot-v1','version':'27.0.0',
            'update_type':'major','filename':'ming-os-27.0.0.iso','download_url':URL,
            'size':len(PAYLOAD),'checksum':HASH,'trusted_comment':'Ming OS OTA test'}
    canonical,sig,doc = [tmp_path/name for name in ('body','body.minisig','manifest.json')]
    canonical.write_bytes(subprocess.check_output(['jq','.'],input=json.dumps(body).encode()))
    subprocess.run(['minisign','-S','-s',str(key),'-m',str(canonical),'-x',str(sig),'-t',body['trusted_comment']],check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    body['signature']=sig.read_text(); doc.write_text(json.dumps(body)); key.unlink()
    wrapper=tmp_path/'helper.py'
    wrapper.write_text(f"""import sys, socket, ssl, importlib.util
spec=importlib.util.spec_from_file_location('mirror', {str(work/'assets/ming_ota_mirrors.py')!r})
ota=importlib.util.module_from_spec(spec); spec.loader.exec_module(ota)
ips={IPS!r}; ports={run.ports!r}
real=socket.create_connection
def local_only(address,*args,**kw):
    assert address[0] in ips and address[1]==443
    return real(('127.0.0.1',ports[ips.index(address[0])]),*args,**kw)
socket.create_connection=local_only
ota.getproxies=lambda: {{}}
real_accel=ota.accelerate_r2
ota.accelerate_r2=lambda t,p: real_accel(t,p,resolve=lambda:ips,ctx=ssl.create_default_context(cafile={str(run.cert)!r}),chunk={CHUNK},min_size=1)
try: ota.main(sys.argv[1:])
except ota.PolicyError: sys.exit(2)
except (ota.RangeError,ValueError,OSError): sys.exit(1)
""")
    payload=tmp_path/'payload'; payload.write_bytes(PAYLOAD)
    target=tmp_path/'target'; marker=tmp_path/'ordinary'
    funcs=''.join(extract(n) for n in ['validate_ota_manifest_schema','validate_ota_discovery_schema',
         'verify_signed_ota_manifest','ota_download_candidates','download_ota_iso','ota_iso_is_complete','download_manifest_iso'])
    funcs=funcs.replace('/usr/lib/ming-os/ming_ota_mirrors.py',str(wrapper))
    # Small synthetic payload and lowercase signed digest, portable to macOS Bash 3.2.
    funcs=funcs.replace('33554432','1').replace('${digest,,}','${digest}').replace('${checksum,,}','${checksum}')
    script.write_text(f"""set -euo pipefail
readonly OTA_RELEASE_PUBLIC_KEY="$1"
readonly DOWNLOAD_SERVER="https://downloads.sca-hub.cn"
readonly UPDATE_SERVER="https://ming.sca-hub.cn"
log_info() {{ echo "$*" >&2; }}
log_error() {{ echo "$*" >&2; }}
log_warn() {{ echo "$*" >&2; }}
stat() {{ wc -c < "${{!#}}" | tr -d ' '; }}
wget() {{ while [[ "$1" != -O ]]; do shift; done; printf 'ordinary\\n' >> '{marker}'; tail -c "+$(( $(stat -c %s "$2") + 1 ))" '{payload}' >> "$2"; }}
{funcs}
if ! validate_ota_discovery_schema "$2" || ! verify_signed_ota_manifest "$2"; then exit 31; fi
download_manifest_iso "$2" "$3" {len(PAYLOAD)} {HASH} 1
printf '%s\\n' "$downloaded_source"
""")
    def call(document=doc,keyfile=pub):
        return subprocess.run(['bash',str(script),str(keyfile),str(document),str(target)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,universal_newlines=True,timeout=30)
    ok=call()
    assert ok.returncode==0,ok.stderr
    assert target.read_bytes()==PAYLOAD and ok.stdout.strip()=='r2'
    assert not marker.exists()
    assert set(sni)=={ota.HOST}
    for bad in ({**body,'checksum':'0'*64},{k:v for k,v in body.items() if k!='signature'}):
        target.unlink(missing_ok=True); entries.clear()
        invalid=tmp_path/'invalid'; invalid.write_text(json.dumps(bad))
        assert call(invalid).returncode==31
        assert not entries and not target.exists()
    wrong_pub,wrong_key=tmp_path/'wrong.pub',tmp_path/'wrong.sec'
    subprocess.run(['minisign','-G','-W','-p',str(wrong_pub),'-s',str(wrong_key)],check=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    wrong_key.unlink()
    assert call(keyfile=wrong_pub).returncode==31
    assert not entries and not target.exists()
    for node in range(2): controls['status'][node,CHUNK*2]=503
    fallback=call()
    assert fallback.returncode==0,fallback.stderr
    assert marker.read_text()=='ordinary\n'
    assert target.read_bytes()==PAYLOAD


def test_only_current_global_unicast_dns_answers(monkeypatch):
    addresses=['127.0.0.1','10.0.0.1','224.0.0.1','240.0.0.1',
               '8.8.8.8','8.8.8.8','1.1.1.1','9.9.9.9']
    def dns(host,port,family,kind):
        assert (host,port,family,kind)==(ota.HOST,443,socket.AF_INET,socket.SOCK_STREAM)
        return [(family,kind,0,'',(ip,port)) for ip in addresses]
    monkeypatch.setattr(socket,'getaddrinfo',dns)
    assert ota.current_public_ipv4()==['8.8.8.8','1.1.1.1']
