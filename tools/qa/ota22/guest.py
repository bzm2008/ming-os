"""One disposable installed guest, real TLS/downloads, synthetic signed offers only."""
import concurrent.futures
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import traceback

ROOT=Path('/var/lib/ming-qa-ota22')
CLI=Path('/usr/local/bin/ming-update')
MIRROR=Path('/usr/lib/ming-os/ming_ota_mirrors.py')
KEY=Path('/etc/ming-update/ota-release.minisign.pub')
CA=Path('/etc/ssl/certs/ca-certificates.crt')
HOSTS=Path('/etc/hosts')
BASE='downloads.sca-hub.cn'
API='ming.sca-hub.cn'
ADDRESSES=('8.8.8.8','1.1.1.1')
PAYLOAD=bytes(range(256))*163840   # 40 MiB, >32 MiB production threshold
SIZE=len(PAYLOAD)
DIGEST=hashlib.sha256(PAYLOAD).hexdigest()
WRONG='0'*64
CHUNK=16*1024*1024
SOURCE='e3501aef77d875a821be303857087dfcc8965f16'
ORIGINAL_PUB='a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a'
mode='initial'; manifest=b''; requests=[]; lock=threading.Lock()

def need(ok,message):
    if not ok: raise RuntimeError(message)

def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def command(*args,input=None,timeout=60,check=True):
    return subprocess.run([str(a) for a in args],input=input,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,check=check,timeout=timeout)

def report(value):
    tmp=ROOT/'report.tmp';tmp.write_text(json.dumps(value,indent=2,ensure_ascii=False)+'\n');tmp.replace(ROOT/'report.json')

def event(**x):
    with lock:requests.append(x)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        m=mode
        host=self.headers.get('Host'); range_=self.headers.get('Range'); ua=self.headers.get('User-Agent','')
        if host==API and self.path.startswith('/api/onion-update/check?'):
            event(mode=m,kind='manifest',host=host)
            self.send_response(200);self.send_header('Content-Length',str(len(manifest)));self.end_headers();self.wfile.write(manifest);return
        if host!=BASE or not re.fullmatch('/ota/[a-f0-9]{64}\\.iso',self.path):
            event(mode=m,kind='unknown',host=host);self.send_error(404);return
        match=re.fullmatch(r'bytes=(\d+)-(\d*)',range_ or '')
        a,b=(int(match[1]),int(match[2]) if match[2] else SIZE-1) if match else (0,SIZE-1)
        status=206 if match else 200
        if m=='interrupt' and a>=2*CHUNK:status=503
        if m=='fallback' and match and match[2]:status=200;a,b=0,SIZE-1
        if m=='denied':status=403
        if m=='redirect':status=302
        event(mode=m,kind='data',host=host,range=range_,a=a,b=b,status=status,ua=ua,
              address=self.server.server_address[0])
        self.send_response(status)
        if status in (302,403,503):
            if status==302:self.send_header('Location','https://forbidden.invalid/never')
            self.send_header('Content-Length','0');self.end_headers();return
        self.send_header('Content-Length',str(b-a+1))
        self.send_header('ETag','"qa-only-r2"')
        if status==206:self.send_header('Content-Range',f'bytes {a}-{b}/{SIZE}')
        self.end_headers()
        try:self.wfile.write(PAYLOAD[a:b+1])
        except (BrokenPipeError,ConnectionResetError,ssl.SSLError):pass
    def log_message(self,*args):pass

def certificates(folder):
    config=folder/'tls.cnf'
    config.write_text('[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=v3\n[dn]\nCN=Ming disposable OTA QA\n[v3]\nsubjectAltName=DNS:'+BASE+',DNS:'+API+'\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature,keyEncipherment,keyCertSign\n')
    command('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-sha256','-config',config,
            '-keyout',folder/'key.pem','-out',folder/'cert.pem')
    config.write_text('[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=v3\n[dn]\nCN=wrong.invalid\n[v3]\nsubjectAltName=DNS:wrong.invalid\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,digitalSignature,keyEncipherment,keyCertSign\n')
    command('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-sha256','-config',config,
            '-keyout',folder/'wrong.key','-out',folder/'wrong.pem')
    proper=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);proper.minimum_version=ssl.TLSVersion.TLSv1_2
    proper.load_cert_chain(folder/'cert.pem',folder/'key.pem')
    wrong=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);wrong.minimum_version=ssl.TLSVersion.TLSv1_2
    wrong.load_cert_chain(folder/'wrong.pem',folder/'wrong.key')
    def select(sock,name,context):
        event(mode=mode,kind='sni',host=name)
        if mode=='bad-tls' and name==BASE:sock.context=wrong
    proper.set_servername_callback(select)
    return proper

def offer(folder, signing, *, ready=True, channel='preview', digest=DIGEST, altered=False, unsigned=False):
    body={'schema':'ming.update.discovery.v1','available':True,'has_update':True,'ready':ready,
          'delivery':'iso','capability':'transactional-slot-v1','channel':channel,'version':'27.0.1',
          'build_id':'qa22-synthetic-never-install','update_type':'major','prerelease':False,
          'architecture':'amd64','filename':'ming-os-27.0.1.iso','size':SIZE,'checksum':digest,
          'download_url':'https://'+BASE+'/ota/'+digest+'.iso',
          'mirrors':[],'trusted_comment':'Ming OS OTA QA DISPOSABLE synthetic bytes only'}
    msg=folder/'offer';sig=folder/'offer.minisig'
    msg.write_bytes(command('jq','del(.signature, .minisign_signature)',input=json.dumps(body).encode()).stdout)
    if sig.exists():sig.unlink()
    command('minisign','-S','-s',signing,'-m',msg,'-x',sig,'-t',body['trusted_comment'])
    if not unsigned: body['signature']=sig.read_text()
    if altered:body['release_notes']='changed after signature'
    return json.dumps(body).encode()

def main():
    global mode,manifest
    need(os.geteuid()==0 and socket.if_nameindex()==[(1,'lo')] and not Path('/proc/net/route').read_text().splitlines()[1:],'no NIC and no routes')
    need(Path('/sys/class/dmi/id/product_name').read_text().strip()=='MingQAOTA22','new private QA guest only')
    need(json.loads(Path('/etc/ming-os-build.json').read_text())['source_commit']==SOURCE and Path('/etc/ming-version').read_text().strip()=='27.0.0','installed identity')
    need(sha(KEY)==ORIGINAL_PUB and CLI.is_file() and MIRROR.is_file(),'original trust and product')
    os.umask(0o077)
    user=pwd.getpwnam('mingtester')
    need(user.pw_dir=='/home/mingtester' and Path(user.pw_dir).is_dir(),'disposable owner home')
    original={'hosts':HOSTS.read_bytes(),'ca':CA.read_bytes(),'pub':KEY.read_bytes()}
    result={'passed':False,'source_commit':SOURCE,'installed_cli_sha256':sha(CLI),'installed_mirror_sha256':sha(MIRROR),
            'production_ota':False,'synthetic_only':True,'no_nic':True,'real_installed_client':True,
            'real_wget':True,'cases':{},'private_key_uploaded':False,'install_synthetic_bytes':False}
    report(result);servers=[]
    # No production credentials or external hosts. The CA is temporary in this
    # discarded guest only so real wget uses its own TLS backend. Host unchanged.
    with tempfile.TemporaryDirectory(prefix='.ming-qa-ota22-',dir=user.pw_dir) as temp:
        folder=Path(temp);folder.chmod(0o711)
        try:
            proper=certificates(folder)
            for addr in ADDRESSES:command('ip','addr','add',addr+'/32','dev','lo')
            HOSTS.write_bytes(original['hosts']+b'\n127.0.0.1 ming.sca-hub.cn\n8.8.8.8 downloads.sca-hub.cn\n1.1.1.1 downloads.sca-hub.cn\n')
            CA.write_bytes(original['ca']+b'\n'+(folder/'cert.pem').read_bytes()+b'\n'+(folder/'wrong.pem').read_bytes())
            key,pub=folder/'sign.key',folder/'sign.pub'
            badkey,badpub=folder/'bad.key',folder/'bad.pub'
            command('minisign','-G','-W','-s',key,'-p',pub);command('minisign','-G','-W','-s',badkey,'-p',badpub)
            KEY.write_bytes(pub.read_bytes());need(sha(KEY)!=ORIGINAL_PUB,'test key distinct')
            need(set(a[4][0] for a in socket.getaddrinfo(BASE,443,socket.AF_INET,socket.SOCK_STREAM))==set(ADDRESSES),'two local public-shaped DNS aliases')
            for addr in ('127.0.0.1',*ADDRESSES):
                s=ThreadingHTTPServer((addr,443),Handler);s.socket=proper.wrap_socket(s.socket,server_side=True)
                threading.Thread(target=s.serve_forever,daemon=True).start();servers.append(s)
            def case(name,doc=None,**env):
                global mode,manifest
                mode=name;manifest=doc if doc is not None else offer(folder,key)
                home=folder/name;home.mkdir();os.chown(home,user.pw_uid,user.pw_gid);home.chmod(0o700)
                conf=home/'.config/ming-update';conf.mkdir(parents=True)
                config=conf/'config.json'
                config.write_text(json.dumps({'channel':'preview','download_retries':'1','update_server':'https://'+API,'api_endpoint':'/api/onion-update','auto_check':False,'auto_download':False,'verify_checksum':True,'notify_enabled':False}))
                for path in (home/'.config',conf,config):os.chown(path,user.pw_uid,user.pw_gid)
                cache=home/'.cache/ming-update';state=conf/'state.json';target=cache/'ming-os-27.0.1.iso'
                def cli(action,ok=True):
                    args=['runuser','-u','mingtester','--','env','-i','PATH=/usr/local/bin:/usr/bin:/bin','HOME='+str(home),'LANG=C.UTF-8','MING_UPDATE_INBOX=1',
                          'SSL_CERT_FILE='+str(CA),'CURL_CA_BUNDLE='+str(CA),*[k+'='+v for k,v in env.items()],str(CLI),action]
                    r=command(*args,check=False,timeout=90)
                    need((r.returncode==0)==ok,'unexpected CLI '+name+' '+action+' '+str(r.returncode)+' '+(r.stdout+r.stderr).decode(errors='replace')[-800:])
                    return (r.stdout+r.stderr).decode(errors='replace')
                return cli,cache,state,target
            def traffic(name):return [r for r in requests if r.get('kind')=='data' and r.get('mode')==name]
            def complete(t,s):
                need(t.is_file() and sha(t)==DIGEST and s.is_file(),'final digest/receipt')
                doc=json.loads(s.read_text());need(doc['checksum']==DIGEST and doc['status']=='downloaded' and doc['download_source']=='r2','receipt')
            cli,cache,state,target=case('interrupt')
            cli('check');cli('download',False)
            part=Path(str(target)+'.'+DIGEST+'.tmp')
            need(part.is_file() and part.stat().st_size==2*CHUNK and not state.exists() and not target.exists(),'contiguous checkpoint/no receipt')
            with part.open('rb') as f:need(hashlib.sha256(f.read()).hexdigest()==hashlib.sha256(PAYLOAD[:2*CHUNK]).hexdigest(),'checkpoint bytes')
            need({r['address'] for r in traffic('interrupt') if r['a']==65536}==set(ADDRESSES),'dual exact probes')
            need(any(r['status']==503 and r['a']==2*CHUNK for r in traffic('interrupt')),'503 reached')
            mode='resumed';log=cli('download');complete(target,state)
            need('R2 accelerated' in log and not part.exists(),'accelerated final')
            need(not any(r['a'] in (0,CHUNK) for r in traffic('resumed')),'no committed data redownload')
            result['cases']['interrupted_process_then_resume']=True
            for name,env in [('fallback',{}),('proxy',{'https_proxy':'http://127.0.0.1:9','no_proxy':BASE+','+API})]:
                cli,cache,state,target=case(name,**env);cli('check');cli('download');complete(target,state)
                need(any('Wget/' in r['ua'] for r in traffic(name)),'actual GNU wget fallback')
                if name=='proxy':need(not any(r['a']==65536 for r in traffic(name)),'proxy bypass avoided')
                result['cases'][name+'_real_wget']=True
            for name in ('denied','redirect','bad-tls'):
                cli,cache,state,target=case(name);cli('check');cli('download',False)
                need(not state.exists() and not target.exists(),'unsafe material never promoted')
                need(not any('Wget/' in r['ua'] for r in traffic(name)),'no ordinary route around policy')
                if name=='bad-tls':
                    need(any(r.get('mode')==name and r.get('kind')=='sni' and r.get('host')==BASE for r in requests),'TLS handshake attempted')
                else:need(any(r['status']==(403 if name=='denied' else 302) for r in traffic(name)),'policy response observed')
                result['cases'][name+'_rejected']=True
            cli,cache,state,target=case('wrong-sha',doc=offer(folder,key,digest=WRONG));cli('check');cli('download',False)
            need(not state.exists() and not target.exists() and any(r['status']==206 for r in traffic('wrong-sha')),'bad whole digest rejected after actual transfer')
            result['cases']['wrong_sha_rejected']=True
            for name,doc in [('wrong-key',offer(folder,badkey)),('unsigned',offer(folder,key,unsigned=True)),
                             ('changed',offer(folder,key,altered=True)),('not-ready',offer(folder,key,ready=False)),
                             ('wrong-channel',offer(folder,key,channel='stable'))]:
                cli,cache,state,target=case(name,doc=doc);cli('check',False)
                need(not traffic(name) and not state.exists() and not target.exists(),'manifest rejected before payload')
                result['cases'][name+'_rejected']=True
            result['passed']=len(result['cases'])==12
            need(result['passed'],'case count')
        except BaseException as exc:
            result['failure']=str(exc);result['traceback']=traceback.format_exc();raise
        finally:
            for s in servers:s.shutdown();s.server_close()
            KEY.write_bytes(original['pub']);CA.write_bytes(original['ca']);HOSTS.write_bytes(original['hosts'])
            for addr in ADDRESSES:command('ip','addr','del',addr+'/32','dev','lo',check=False)
            result['trust_restored']=sha(KEY)==ORIGINAL_PUB and CA.read_bytes()==original['ca'] and HOSTS.read_bytes()==original['hosts']
            result['requests']=requests;report(result)
    need(result['passed'] and result['trust_restored'],'guest report')
    print('MING_QA_OTA22_COMPLETE',flush=True)

if __name__=='__main__':
    try: main()
    except BaseException:
        print('MING_QA_OTA22_FAILED',flush=True)
        raise
