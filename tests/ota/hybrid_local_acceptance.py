"""Real aria2 + libtorrent + TLS, only in a private Linux loopback namespace."""
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit, parse_qs

import libtorrent as lt

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from assets import ming_ota_torrent as ota

assert sys.platform=="linux" and os.geteuid()!=0 and socket.if_nameindex()==[(1,"lo")]
assert socket.gethostbyname("downloads.sca-hub.cn")=="127.0.0.1"
assert socket.gethostbyname("ming.sca-hub.cn")=="127.0.0.2"

DATA=hashlib.shake_256(b"Ming isolated hybrid fixture").digest(4*1024*1024)
DIGEST=hashlib.sha256(DATA).hexdigest()
NAME="ming-os-27.0.1-amd64.iso"
URL=ota.BASE+DIGEST+".iso"
TURL=ota.BASE+DIGEST+".torrent"
PIECE=65536
INFO={b"name":NAME.encode(),b"length":len(DATA),b"piece length":PIECE,
      b"pieces":b"".join(hashlib.sha1(DATA[i:i+PIECE]).digest() for i in range(0,len(DATA),PIECE))}
HASH=hashlib.sha1(ota.bencode(INFO)).hexdigest()
RAW=ota.bencode({b"announce":ota.NATIVE_TRACKER.encode(),b"announce-list":[[ota.NATIVE_TRACKER.encode()],
                       [ota.WEB_TRACKER.encode()]],b"url-list":[URL.encode()],b"info":INFO})
MANIFEST={"schema":"ming.update.discovery.v1","channel":"stable","available":True,"has_update":True,
          "ready":True,"delivery":"iso","capability":"transactional-slot-v1","version":"27.0.1",
          "build_id":"2701-release-5669ed59e2f3-20261231T110035Z","update_type":"major",
          "filename":NAME,"size":len(DATA),"checksum":DIGEST,"download_url":URL,"trusted_comment":"Ming OS OTA fixture"}
DESC={"schema_version":1,"iso_sha256":DIGEST,"size":len(DATA),"filename":NAME,
      "torrent_sha256":hashlib.sha256(RAW).hexdigest(),"infohash":HASH,"torrent_url":TURL,
      "trusted_comment":ota.COMMENT}


def sign(raw, key, folder):
    manifest,sig=folder/"sign-body",folder/"sign-body.sig"
    sig.unlink(missing_ok=True)
    manifest.write_bytes(subprocess.check_output(["jq","del(.signature,.minisign_signature)"],input=json.dumps(raw).encode()))
    subprocess.run(["minisign","-S","-s",key,"-m",manifest,"-x",sig,"-t",raw["trusted_comment"]],
                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return json.dumps({**raw,"signature":sig.read_text()}).encode()


class Fixture:
    def __init__(self, directory, cert, cert_key, tracker_cert, tracker_key):
        self.directory=directory
        self.key=directory/"test.sec"
        self.pub=directory/"test.pub"
        subprocess.run(["minisign","-G","-W","-s",self.key,"-p",self.pub],
                       check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.manifest=sign(MANIFEST,self.key,directory)
        self.descriptor=sign(DESC,self.key,directory)
        self.raw=RAW
        self.infohash=HASH
        self.data=DATA
        self.peer=True
        self.http=True
        self.validators=[]
        self.slow=False
        self.only_direct=False
        self.ignore_ranges=False
        self.tracker_redirect=False
        self.bad_tracker_cert=False
        self.bad_download_cert=False
        self.requests=[]
        self.origin_requests=[]
        self.sni=[]

        self.requests_lock=threading.Lock()
        session=lt.session({"listen_interfaces":"127.0.0.1:0","enable_dht":False,
                            "enable_lsd":False,"enable_upnp":False,"enable_natpmp":False})
        seed_dir=directory/"seed"
        seed_dir.mkdir()
        (seed_dir/NAME).write_bytes(DATA)
        # The seeder only needs the authorized v1 info. Do not give it the
        # private web seed or announce URLs; the fixture tracker advertises it.
        ti=lt.torrent_info(lt.bdecode(ota.bencode({b"info":INFO})))
        self.handle=session.add_torrent({"ti":ti,"save_path":str(seed_dir)})
        self.handle.set_upload_limit(512*1024)
        deadline=time.monotonic()+15
        while time.monotonic()<deadline and not self.handle.status().is_seeding:
            time.sleep(.1)
        assert self.handle.status().is_seeding
        self.session=session
        self.port=session.listen_port()
        assert self.port>0
        fixture=self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version="HTTP/1.1"

            def log_message(self,*_):
                pass

            def reply(self,code,body=b"",headers={}):
                self.send_response(code)
                self.send_header("Content-Length",str(len(body)))
                self.send_header("Connection","close")
                for k,v in headers.items():
                    self.send_header(k,v)
                self.end_headers()
                self.close_connection=True
                try:
                    if self.command!="HEAD":
                        if fixture.slow and self.path.startswith("/ota/"+DIGEST+".iso"):
                            for offset in range(0,len(body),16384):
                                self.wfile.write(body[offset:offset+16384])
                                self.wfile.flush()
                                time.sleep(.06)
                        else:
                            self.wfile.write(body)
                except (OSError,ssl.SSLError):
                    pass

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                path=urlsplit(self.path).path
                range_header=self.headers.get("Range")
                role=self.server.role
                host=self.headers.get("Host")
                with fixture.requests_lock:
                    fixture.requests.append((path,range_header))
                    fixture.origin_requests.append((role,path,host))
                # Separate hosts/IPs/TLS contexts; an accidental cross-route
                # request is an actual HTTP error, not a successful fixture.
                expected_host="ming.sca-hub.cn" if role=="tracker" else "downloads.sca-hub.cn"
                if host!=expected_host:
                    return self.reply(421)
                # Unchanged legacy manifest-source fallback may reach the
                # website discovery API. Never let this listener return
                # payloads or torrent metadata.
                if role=="tracker" and path=="/api/onion-update/check":
                    return self.reply(404)
                if (path=="/ota/tracker/announce")!=(role=="tracker"):
                    return self.reply(421)
                if path=="/ota/"+DIGEST+".torrent.json":
                    return self.reply(200,fixture.descriptor)
                if path=="/ota/"+DIGEST+".torrent":
                    return self.reply(200,fixture.raw)
                if path=="/ota/tracker/announce":
                    if fixture.tracker_redirect:
                        return self.reply(302,b"",{"Location":"https://downloads.sca-hub.cn/forbidden"})
                    q=parse_qs(urlsplit(self.path).query,encoding="latin-1")
                    assert q.get("info_hash")==[bytes.fromhex(fixture.infohash).decode("latin-1")]
                    peers=(socket.inet_aton("127.0.0.1")+struct.pack("!H",fixture.port)) if fixture.peer else b""
                    return self.reply(200,ota.bencode({b"interval":1,b"peers":peers}))
                if path!="/ota/"+DIGEST+".iso" or (not fixture.http and not (fixture.only_direct and range_header is None)):
                    return self.reply(503)
                if fixture.ignore_ranges:
                    return self.reply(200,fixture.data,{"ETag":'"fixture-v1"'})
                if range_header:
                    match=re.fullmatch(r"bytes=(\d+)-(\d*)",range_header)
                    assert match
                    start=int(match[1]); end=int(match[2]) if match[2] else len(fixture.data)-1
                    if not 0<=start<=end<len(fixture.data):
                        return self.reply(416)
                    fixture.validators.append(self.headers.get("If-Range"))
                    return self.reply(206,fixture.data[start:end+1],{"Content-Range":f"bytes {start}-{end}/{len(fixture.data)}","ETag":'"fixture-v1"'})
                return self.reply(200,fixture.data)

        contexts={}
        for role,crt,key in (("downloads",cert,cert_key),("tracker",tracker_cert,tracker_key)):
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(crt,key)
            contexts[role]=ctx

        def selector(role):
            def choose(sock,servername,_context):
                with fixture.requests_lock:
                    fixture.sni.append((role,servername))
                if (role=="tracker" and fixture.bad_tracker_cert) or (role=="downloads" and fixture.bad_download_cert):
                    sock.context=contexts["downloads" if role=="tracker" else "tracker"]
            return choose

        self.servers=[]
        for role,ip in (("downloads","127.0.0.1"),("tracker","127.0.0.2")):
            ctx=contexts[role]
            ctx.set_servername_callback(selector(role))
            server=http.server.ThreadingHTTPServer((ip,443),Handler)
            server.role=role
            server.socket=ctx.wrap_socket(server.socket,server_side=True)
            worker=threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            self.servers.append((server,worker))

    def close(self):
        for server,worker in self.servers:
            server.shutdown()
            server.server_close()
            worker.join(3)
        self.session.pause()

    def fresh(self, label):
        work=self.directory/label
        work.mkdir(mode=0o700)
        user=work/"user"
        user.mkdir(mode=0o700)
        cfg,cache=user/"config",user/"cache"
        cfg.mkdir(mode=0o700)
        cache.mkdir(mode=0o700)
        (cache/"update_info.json").write_bytes(self.manifest)
        script=work/"ming-update"
        text=(ROOT/"modules/06_ota_update.sh").read_text().split(
            "cat > /usr/local/bin/ming-update << 'OTACLI'\n",1)[1].split("\nOTACLI\n",1)[0]
        # Only sandbox directory paths and installed version are substituted.
        # Discovery snapshot, Minisign, helper, download/lock/state are real.
        text=text.replace("/usr/lib/ming-os/ming_ota_mirrors.py",str(ROOT/"assets/ming_ota_mirrors.py"))
        text=text.replace("/usr/lib/ming-os/ming_ota_torrent.py",str(ROOT/"assets/ming_ota_torrent.py"))
        text=text.replace("/etc/ming-update",str(work/"absent-system-config"))
        text=text.replace("/var/cache/ming-update",str(work/"absent-system-cache"))
        text=text.replace("${HOME}/.config/ming-update",str(cfg)).replace("${HOME}/.cache/ming-update",str(cache))
        text=re.sub(r'^readonly OTA_RELEASE_PUBLIC_KEY=.*$',"readonly OTA_RELEASE_PUBLIC_KEY="+repr(str(self.pub)),text,flags=re.M)
        text=text.replace('case "${1:-help}" in','current_version() { echo 27.0.0; }\ncurrent_build_id() { echo old; }\ncase "${1:-help}" in',1)
        script.write_text(text)
        return script,cfg,cache

    def invoke(self, paths, *, hybrid=True, timeout=50):
        argv=["bash",str(paths[0]),"download"]
        if hybrid:
            argv+=["--p2p-upload-kib","128","--sha256",hashlib.sha256(self.manifest).hexdigest()]
        return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, timeout=timeout)

    def state(self,paths,source=None):
        _,cfg,cache=paths
        doc=json.loads((cfg/"state.json").read_text())
        assert doc["status"]=="downloaded" and doc["checksum"]==DIGEST
        assert hashlib.sha256((cache/NAME).read_bytes()).hexdigest()==DIGEST
        if source:
            assert doc["download_source"]==source,doc
        return doc


def main():
    folder=Path(sys.argv[1])
    f=Fixture(folder,Path(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]),Path(sys.argv[5]))
    result={}
    try:
        f.http=False
        case=f.fresh("native")
        begin=f.handle.status().total_payload_upload
        r=f.invoke(case)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"torrent")
        uploaded=f.handle.status().total_payload_upload-begin
        assert uploaded>0 and any(p.endswith("/tracker/announce") for p,_ in f.requests)
        result["native_peer_bytes"]=uploaded
        print("Verified actual native BitTorrent peer payload",uploaded,flush=True)

        f.peer=False; f.http=True; f.requests.clear()
        case=f.fresh("webseed")
        r=f.invoke(case)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"r2")
        assert any(p.endswith(".iso") and x for p,x in f.requests)
        assert f.validators[0] is None and len(f.validators)>1 and all(v=='"fixture-v1"' for v in f.validators[1:])
        result["strong_if_range"] = True
        result["webseed_ranges"]=sum(p.endswith(".iso") and x is not None for p,x in f.requests)
        print("Verified independent R2 ranges after peer sampling",result["webseed_ranges"],flush=True)

        f.peer=True; f.http=True; f.slow=True; f.requests.clear()
        case=f.fresh("combined")
        begin=f.handle.status().total_payload_upload
        r=f.invoke(case)
        f.slow=False
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case)
        time.sleep(.3)
        mixed=f.handle.status().total_payload_upload-begin
        result["combined_peer_bytes"]=mixed
        result["combined_webseed_ranges"]=sum(p.endswith(".iso") and x is not None for p,x in f.requests)
        assert mixed>0 and result["combined_webseed_ranges"]>0,(mixed,f.requests)
        assert "智能下载 · R2" in r.stderr and "智能下载 · 种子" in r.stderr,(r.stderr,r.stdout)
        result["r2_then_peer"]=True
        print("Same transfer used both native peer and webseed",mixed,result["combined_webseed_ranges"],flush=True)

        # Force a peer-to-R2 handoff after the small signed prefix. Only R2
        # supplies the remaining holes and never repeats the first range.
        f.requests.clear()
        case=f.fresh("faster-r2")
        begin=f.handle.status().total_payload_upload
        r=f.invoke(case,timeout=70)
        assert r.returncode==0,(r.stderr,r.stdout)
        f.state(case,"r2")
        delta=f.handle.status().total_payload_upload-begin
        direct=[v for p,v in f.requests if p.endswith(".iso") and v]
        assert delta>0 and len(direct)>=2 and direct[0]==f"bytes=0-{PIECE-1}" and not any(v.startswith("bytes=0-") for v in direct[1:]),(r.stderr,delta,direct)
        result["peer_then_r2"]=True
        result["r2_faster_peer_bytes"]=delta
        result["r2_faster_ranges"]=direct
        f.peer=False; f.http=True; f.tracker_redirect=True; f.requests.clear()
        case=f.fresh("tracker-redirect")
        r=f.invoke(case)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"r2") # independent trusted webseed can still supply data.
        assert not any(p=="/forbidden" for p,_ in f.requests)
        assert any(p.endswith("/tracker/announce") for p,_ in f.requests)
        result["tracker_redirect_refused"]=True
        f.tracker_redirect=False

        # Each listener trusts a different host identity even though both
        # disposable CAs are authorized. A correct chain for the wrong host
        # must fail before HTTP on that origin.
        f.peer=False; f.http=True; f.bad_tracker_cert=True
        f.requests.clear(); f.sni.clear()
        case=f.fresh("tracker-wrong-cert")
        r=f.invoke(case)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"r2") # HTTPS webseed still works independently.
        assert ("tracker","ming.sca-hub.cn") in f.sni
        assert not any(p.endswith("/tracker/announce") for p,_ in f.requests)
        result["tracker_wrong_certificate_refused"]=True
        f.bad_tracker_cert=False

        f.bad_download_cert=True; f.requests.clear(); f.sni.clear()
        begin=len(f.origin_requests)
        case=f.fresh("downloads-wrong-cert")
        r=f.invoke(case)
        assert r.returncode!=0,(r.stdout,r.stderr)
        assert ("downloads","downloads.sca-hub.cn") in f.sni
        seen=f.origin_requests[begin:]
        assert not any(role=="downloads" for role,_,_ in seen),seen
        assert all(role=="tracker" and path in ("/api/onion-update/check","/ota/tracker/announce")
                   for role,path,_ in seen),seen
        assert not (case[1]/"state.json").exists() and not (case[2]/NAME).exists()
        result["payload_wrong_certificate_refused"]=True
        result["payload_wrong_certificate_discovery_requests"]=sum(path=="/api/onion-update/check" for _,path,_ in seen)
        print("Wrong R2 cert produced no downloads HTTP; existing discovery-only requests:",seen,flush=True)
        f.bad_download_cert=False

        f.peer=False; f.http=False; f.only_direct=True; f.requests.clear()
        case=f.fresh("timeout")
        start=time.monotonic()
        r=f.invoke(case,timeout=70)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"r2")
        assert time.monotonic()-start>=25
        assert any(p.endswith(".iso") and x is not None for p,x in f.requests)
        assert any(p.endswith(".iso") and x is None for p,x in f.requests)
        result["stall_to_https"]=True
        f.http=True; f.only_direct=False

        f.requests.clear()
        case=f.fresh("default")
        r=f.invoke(case,hybrid=False)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"r2")
        assert not any(".torrent" in p or "tracker" in p for p,_ in f.requests)
        result["default_https_only"]=True

        signed=f.descriptor
        f.descriptor=json.dumps({**json.loads(signed),"size":1}).encode()
        f.requests.clear()
        case=f.fresh("invalid-descriptor")
        r=f.invoke(case)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"r2")
        assert any(p.endswith(".torrent.json") for p,_ in f.requests)
        assert not any(p.endswith(".torrent") or "tracker" in p for p,_ in f.requests)
        result["bad_descriptor_fallback"]=True
        f.descriptor=signed

        original=f.raw
        f.raw=b"x"+original[1:]
        f.requests.clear()
        case=f.fresh("bad-torrent")
        r=f.invoke(case)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"r2")
        assert not any("tracker" in p for p,_ in f.requests)
        result["metadata_hash_fallback"]=True
        f.raw=original

        f.requests.clear()
        case=f.fresh("invalid-release")
        bad={**json.loads(f.manifest),"checksum":"0"*64}
        (case[2]/"update_info.json").write_text(json.dumps(bad))
        r=f.invoke(case)
        assert r.returncode!=0 and not f.requests and not (case[1]/"state.json").exists()
        result["bad_release_no_transport"]=True

        # A valid descriptor whose pieces match a different ISO, but whose
        # signed SHA256 still binds the original release: neither torrent nor
        # fallback can make the substituted data installable.
        f.data=b"X"*len(DATA)
        wrong_info={**INFO,b"pieces":b"".join(hashlib.sha1(f.data[i:i+PIECE]).digest()
                                               for i in range(0,len(f.data),PIECE))}
        wrong_meta=ota.bdecode(RAW)
        wrong_meta[b"info"]=wrong_info
        f.raw=ota.bencode(wrong_meta)
        f.infohash=hashlib.sha1(ota.bencode(wrong_info)).hexdigest()
        f.descriptor=sign({**DESC,"infohash":f.infohash,"torrent_sha256":hashlib.sha256(f.raw).hexdigest()},
                          f.key,folder)
        f.requests.clear()
        case=f.fresh("bad-data")
        r=f.invoke(case)
        assert r.returncode!=0,(r.stdout,r.stderr)
        assert not (case[1]/"state.json").exists() and not (case[2]/NAME).exists()
        assert any(p.endswith(".torrent") for p,_ in f.requests)
        assert any(p.endswith(".iso") and x is not None for p,x in f.requests)
        assert "混合下载不可用" in r.stderr
        result["wrong_payload_rejected"]=True
        result["piece_valid_wrong_whole_sha"]=True
        f.data=DATA;f.descriptor=signed;f.raw=RAW;f.infohash=HASH

        # Explicit cancellation of the actual foreground CLI process group,
        # then the same infohash is resumed through that same entry point.
        f.slow=True;f.requests.clear()
        case=f.fresh("cancel")
        target=case[2]/(NAME+"."+DIGEST+".tmp")
        direct=["bash",str(case[0]),"download","--p2p-upload-kib","128",
                "--sha256",hashlib.sha256(f.manifest).hexdigest()]
        log=folder/"cancel.log"
        with log.open("wb") as out:
            proc=subprocess.Popen(direct,stdout=out,stderr=out,start_new_session=True)
            deadline=time.monotonic()+12
            while time.monotonic()<deadline and not any(p.endswith(".iso") for p,_ in f.requests):
                assert proc.poll() is None
                time.sleep(.1)
            assert any(p.endswith(".iso") for p,_ in f.requests)
            time.sleep(.8)
            os.killpg(proc.pid,signal.SIGINT)
            assert proc.wait(timeout=12) in (130,-signal.SIGINT)
        assert "使用原有已签名 HTTPS" not in log.read_text(errors="replace")
        workdirs=list(case[2].glob("*.bt"))
        assert len(workdirs)==1 and (workdirs[0]/NAME).exists()
        assert not (case[1]/"state.json").exists() and not target.exists()
        deadline=time.monotonic()+7
        while time.monotonic()<deadline:
            processes=subprocess.check_output(["ps","-eo","args"],universal_newlines=True)
            if not any("aria2c" in line and str(workdirs[0]) in line for line in processes.splitlines()):
                break
            time.sleep(.1)
        else:
            raise AssertionError("cancel left an aria2 child running")
        # Stop after a signed HTTPS sample. The next request gets no ISO
        # body from HTTPS, and the real peer has to supply only the holes.
        f.slow=False
        f.http=False
        f.peer=True
        def verified_indexes(paths):
            payload, = paths[2].glob("*.bt/"+NAME)
            partial = payload.read_bytes()
            return {i for i in range(len(DATA)//PIECE)
                    if partial[i*PIECE:(i+1)*PIECE] == DATA[i*PIECE:(i+1)*PIECE]}
        saved=verified_indexes(case)
        assert 0 in saved and 0<len(saved)*PIECE<len(DATA)
        begin=f.handle.status().total_payload_upload
        r=f.invoke(case)
        assert r.returncode==0,(r.stdout,r.stderr)
        f.state(case,"torrent")
        peer=f.handle.status().total_payload_upload-begin
        assert 0<peer<len(DATA) and "智能下载 · 继续" in r.stderr, (peer, r.stderr)
        result["https_cancel_reused_bytes"]=len(saved)*PIECE
        result["https_cancel_peer_bytes"]=peer
        assert not list(case[2].glob("*.bt"))
        result["cancel_resume_no_background"]=True

        # Now interrupt a real peer on a fresh cache. Deliberately damage
        # one complete piece and require exact coverage of only the gaps.
        case=f.fresh("peer-cancel")
        direct[1]=str(case[0])
        with (folder/"peer-cancel.log").open("wb") as out:
            proc=subprocess.Popen(direct,stdout=out,stderr=out,start_new_session=True)
            try:
                deadline=time.monotonic()+25
                while time.monotonic()<deadline:
                    assert proc.poll() is None
                    if list(case[2].glob("*.bt/"+NAME)) and len(verified_indexes(case))>=6:
                        break
                    time.sleep(.12)
                else:
                    raise AssertionError("no verified native peer data")
                os.killpg(proc.pid,signal.SIGINT)
                assert proc.wait(timeout=12) in (130,-signal.SIGINT)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid,signal.SIGTERM)
                    proc.wait(timeout=12)
        assert not (case[1]/"state.json").exists() and not (case[2]/NAME).exists()
        saved=verified_indexes(case)
        assert 1<len(saved)<len(DATA)//PIECE
        damaged=saved.pop()
        cached,=case[2].glob("*.bt/"+NAME)
        with cached.open("r+b") as fp:
            fp.seek(damaged*PIECE)
            fp.write(b"!"*PIECE)
        f.peer=False; f.http=True; f.requests.clear()
        r=f.invoke(case)
        assert r.returncode==0,(r.stderr,r.stdout)
        f.state(case,"r2")
        covered=[]
        for path,span in f.requests:
            if path.endswith(".iso"):
                first,last=map(int, re.fullmatch(r"bytes=(\d+)-(\d+)",span).groups())
                assert first%PIECE==0 and (last+1)%PIECE==0
                covered.extend(range(first//PIECE,(last+1)//PIECE))
        assert sorted(covered)==sorted(set(range(len(DATA)//PIECE))-saved)
        assert damaged in covered and not list(case[2].glob("*.bt"))
        result.update(peer_cancel_reused_bytes=len(saved)*PIECE,
                      peer_cancel_r2_bytes=len(covered)*PIECE, corrupt_repaired=True)
        print("Verified cancellation, stopped child, clean resumed ISO",flush=True)

        f.requests.clear()
        f.ignore_ranges=True
        case=f.fresh("no-ranges")
        r=f.invoke(case)
        assert r.returncode==0,(r.stderr,r.stdout)
        f.state(case,"r2")
        spans=[span for p,span in f.requests if p.endswith(".iso")]
        assert spans[0] and len([x for x in spans if x is None])==2
        assert "官网暂不支持分段" in r.stderr
        result["no_range_clean_restart"]=True
        f.ignore_ranges=False
        expected={"downloads":"downloads.sca-hub.cn","tracker":"ming.sca-hub.cn"}
        assert {"downloads","tracker"}=={role for role,_,_ in f.origin_requests}
        assert all(host==expected[role] and
                   (path in ("/ota/tracker/announce","/api/onion-update/check") if role=="tracker"
                    else path in ("/ota/"+DIGEST+".iso","/ota/"+DIGEST+".torrent","/ota/"+DIGEST+".torrent.json"))
                   for role,path,host in f.origin_requests)
        result.update(passed=True,infohash=HASH,fixture_bytes=len(DATA),fixture_sha256=DIGEST,
                      production=False,tracker_network="loopback",native_and_webseed_separate_checks=True,
                      separate_tls_origins=True,tracker_origin=ota.NATIVE_TRACKER,payload_origin="downloads.sca-hub.cn")
        (folder/"report.json").write_text(json.dumps(result,indent=2)+"\n")
        print(json.dumps(result),flush=True)
    except Exception:
        result.update(passed=False, infohash=HASH, fixture_bytes=len(DATA),fixture_sha256=DIGEST,
                      production=False)
        (folder/"report.json").write_text(json.dumps(result,indent=2)+"\n")
        raise
    finally:
        f.close()

if __name__=="__main__":
    main()
