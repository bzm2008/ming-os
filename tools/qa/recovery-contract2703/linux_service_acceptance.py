"""Disposable Debian container acceptance. No real accounts or production network."""
import ctypes
import fcntl
import http.server
import json
import os
from pathlib import Path
import runpy
import secrets
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.request

ROOT=Path("/run/ming-recovery-ci")
OWNER=Path("/src/tools/iso27/owner")
CODE=b"1234"*10
BEFORE="Synthetic local old password"
AFTER="Synthetic local new password"


def guard():
    assert os.getuid()==0 and Path("/.dockerenv").is_file()
    assert socket.gethostname()=="ming-recovery-ci"
    assert os.environ.get("MING_RECOVERY_CI")=="1"


def run(*args,input=None,check=True):
    return subprocess.run(args,input=input,check=check,stdout=subprocess.PIPE,stderr=subprocess.PIPE)


def access():
    return runpy.run_path("/usr/libexec/ming-owner-access")


def protocol():
    return runpy.run_path("/usr/libexec/ming-scallion-recovery-client")


def root():
    return runpy.run_path("/usr/libexec/ming-scallion-recovery-root")


def setup():
    guard()
    assert run("ip","-brief","addr").stdout.decode().split()[0]=="lo"
    assert not run("ip","route").stdout.strip()
    ROOT.mkdir(mode=0o700)
    for target,source in {
        "ming-owner-access":"access.py","ming-owner-init":"owner.py","ming-owner-view":"view.py",
        "ming-scallion-recovery-root":"scallion_root.py",
        "ming-scallion-recovery-client":"scallion_client.py",
        "ming-scallion-recovery-transport":"scallion_transport.py",
        "ming-scallion-recovery-settings":"scallion_settings.py",
    }.items():
        run("install","-Dm755",str(OWNER/source),"/usr/libexec/"+target)
    run("install","-Dm644","/src/desktop/greeter/lightdm27/touch27.py","/usr/lib/ming-os/lightdm27/touch27.py")
    run("install","-Dm755","/src/assets/ming-account-control.py","/usr/local/sbin/ming-account-control")
    run("install","-Dm644","/src/assets/ming_argparse.py","/usr/local/sbin/ming_argparse.py")
    for unit in ("ming-scallion-recovery.socket","ming-scallion-recovery@.service"):
        run("install","-Dm644",str(OWNER/unit),"/usr/lib/systemd/system/"+unit)
    run("systemctl","daemon-reload")
    run("systemctl","start","ming-scallion-recovery.socket")
    assert run("systemctl","is-active","ming-scallion-recovery.socket",check=False).returncode!=0
    assert not Path("/run/ming-scallion-recovery.sock").exists()
    print("default-disabled socket condition verified",flush=True)

    run("mount","-t","tmpfs","-o","mode=0755","tmpfs","/home")
    run("useradd","-m","-u","1000","-s","/bin/bash","ming")
    run("chpasswd",input=("ming:"+BEFORE+"\n").encode())
    first=Path("/home/.ming-first-run");first.mkdir(mode=0o755)
    profile=Path("/home/ming")
    owner={"schema":1,"id":secrets.token_hex(16),"uid":1000,"gid":profile.stat().st_gid,
           "home_inode":Path("/home").stat().st_ino,"profile_inode":profile.stat().st_ino}
    (first/"installation.json").write_text(json.dumps(owner))
    (first/"installation.json").chmod(0o644)
    (profile/"keep.txt").write_text("synthetic user file")
    os.chown(profile/"keep.txt",1000,profile.stat().st_gid)
    Path("/etc/ming-update").mkdir(mode=0o755,exist_ok=True)
    # This simulated console device is never opened. The actual production
    # trusted_boot validates char type, cgroup name, PID1 parent, isolated net.
    if not Path("/dev/tty7").exists():
        os.mknod("/dev/tty7",stat.S_IFCHR|0o600,os.makedev(4,7))
    (ROOT/"request").touch(mode=0o600)
    (ROOT/"request").unlink();os.mkfifo(ROOT/"request",0o600);os.mkfifo(ROOT/"answer",0o600)
    run("systemctl","start","dbus","systemd-logind","polkit")
    for service in ("dbus","systemd-logind","polkit"):
        assert run("systemctl","is-active",service).returncode==0
    assert run("runuser","-u","ming","--","/usr/libexec/ming-scallion-recovery-root","status",check=False).returncode!=0
    assert run("runuser","-u","ming","--","pkexec","--disable-internal-agent",
               "/usr/libexec/ming-scallion-recovery-root","status",check=False).returncode!=0
    print("real inactive-seat/unprivileged and Polkit denial verified",flush=True)

    # Container network is only lo. Fixture hostname cannot reach the real
    # service. CA/key are generated only inside this disposable container.
    with open("/etc/hosts","a") as f:f.write("\n127.0.0.1 sca-hub.cn\n")
    # getent ahostsv4 uses AI_ADDRCONFIG and intentionally fails with only lo;
    # Python HTTPS uses getaddrinfo without that flag. Check its exact path.
    ips={x[4][0] for x in socket.getaddrinfo("sca-hub.cn",443,family=socket.AF_INET,type=socket.SOCK_STREAM)}
    assert ips=={"127.0.0.1"}
    cert=ROOT/"fixture.crt";tlskey=ROOT/"fixture.key"
    run("openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
        "-subj","/CN=sca-hub.cn","-addext","subjectAltName=DNS:sca-hub.cn",
        "-keyout",str(tlskey),"-out",str(cert))
    run("install","-m644",str(cert),"/usr/local/share/ca-certificates/ming-recovery-fixture.crt")
    run("update-ca-certificates")


class Site:
    """Independent synthetic sign/approve/consume fixture only."""
    def __init__(self):
        self.p=protocol()
        self.key=self.p["Ed25519PrivateKey"].generate()
        self.pending={};self.bindings={};self.lock=threading.Lock();self.events=[]
        outer=self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,*_):pass
            def do_POST(self):
                try:
                    data=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    with outer.lock:reply=outer.handle(self.path,data)
                    body=json.dumps(reply).encode()
                    self.send_response(200);self.send_header("Content-Type","application/json")
                except Exception:
                    body=b'{"error":"denied"}';self.send_response(403);self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
        self.server=http.server.ThreadingHTTPServer(("127.0.0.1",443),Handler)
        ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(ROOT/"fixture.crt",ROOT/"fixture.key")
        self.server.socket=ctx.wrap_socket(self.server.socket,server_side=True)
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def handle(self,path,data):
        p=self.p;now=int(time.time());phase=path.rsplit("/",1)[-1]
        if phase=="issue":
            req=data["request"]
            assert p["verify"](req["public_key"],"issue",req,data["signature"])
            dev=req["device"]
            if req["purpose"]=="bind":
                assert req["binding"]==p["binding_hint"](dev,"synthetic-owner") and dev not in self.bindings
            else:assert self.bindings[dev]==req["binding"]
            c={"request":req,"nonce":secrets.token_hex(32),"issued_at":now,"expires_at":now+90}
            self.pending[dev]=[c,False];self.events.append("issue:"+req["purpose"])
            return {"challenge":c,"signature":p["sign"](self.key,"challenge",c)}
        if phase=="approve":
            dev=data["device"];c,ok=self.pending[dev]
            assert c["nonce"]==data["nonce"] and not ok and now<c["expires_at"]
            assert data["username"]=="synthetic-owner" and data["password"]=="Synthetic site password" and data["confirm"] is True
            self.pending[dev]=[c,True];self.events.append("approve:"+c["request"]["purpose"])
            return {"ok":True}
        assert phase=="consume"
        c=data["challenge"];dev=c["request"]["device"];prior,ok=self.pending[dev]
        assert c==prior and ok and now<c["expires_at"] and p["verify"](c["request"]["public_key"],"prove",c,data["proof"])
        if c["request"]["purpose"]=="bind":self.bindings[dev]=secrets.token_hex(32)
        binding=self.bindings[dev]
        del self.pending[dev]
        if c["request"]["purpose"]=="reset":del self.bindings[dev]
        self.events.append("consume:"+c["request"]["purpose"])
        receipt={"challenge":c,"binding":binding,"consumed_at":now}
        return {"receipt":receipt,"signature":p["sign"](self.key,"consumed",receipt)}

    def approve(self,detail):
        body={"device":detail["device"],"nonce":detail["nonce"],"username":"synthetic-owner",
              "password":"Synthetic site password","confirm":True}
        req=urllib.request.Request("https://sca-hub.cn/api/ming-os/recovery/v1/approve",
                 data=json.dumps(body).encode(),headers={"Content-Type":"application/json"})
        assert json.load(urllib.request.urlopen(req,timeout=5))["ok"]


def bind_fixture(site,local_password):
    a=access();r=root()
    r["verify_password"](a,local_password)
    client,p=r["client"](a)
    detail=r["begin"](client,p,client.begin_binding(True,"synthetic-owner"))
    site.approve(detail)
    client,p=r["client"](a)
    assert r["finish"](client,p,"bind")=="bound"


def boot_service():
    guard();a=access();r=root();module=runpy.run_path("/usr/libexec/ming-owner-init")
    # Only the physical human click/password input is synthetic. Every root
    # trusted_boot check, current(), socket, TLS relay, signature, state and
    # password write remains the original production implementation.
    def console(_m,mode,data=None):
        if mode=="scallion-password":return AFTER.encode(),b""
        assert mode=="scallion-confirm"
        if data["purpose"]=="reset" and (ROOT/"cancel").exists():return None
        with open(ROOT/"request","w") as f:json.dump(data,f)
        with open(ROOT/"answer") as f:assert f.read()=="ok"
        return True
    a["console"]=console
    # a is the dictionary explicitly passed into the recovered module;
    # owner access globals for current/trusted_boot remain unmodified.
    with open("/run/ming-enroll-2702.lock","ab") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        r["recover_at_boot"](a,module)
    (ROOT/"boot-ok").write_text("verified")


def run_boot(site,cancel=False):
    if cancel:(ROOT/"cancel").touch()
    else:(ROOT/"cancel").unlink(missing_ok=True)
    (ROOT/"boot-ok").unlink(missing_ok=True)
    errors=[]
    def coordinator():
        try:
            for _ in range(1 if cancel else 2):
                with open(ROOT/"request") as f:detail=json.load(f)
                site.approve(detail)
                with open(ROOT/"answer","w") as f:f.write("ok")
        except Exception as exc:errors.append(type(exc).__name__)
    t=threading.Thread(target=coordinator,daemon=True);t.start()
    run("systemctl","restart","ming-local-enrollment.service")
    t.join(timeout=5);assert not t.is_alive() and not errors
    assert (ROOT/"boot-ok").read_text()=="verified"


def main():
    setup()
    site=Site()
    pin={"schema":1,"site_public_key":site.p["public_hex"](site.key)}
    path=Path("/etc/ming-update/scallion-recovery-pin.json")
    path.write_text(json.dumps(pin));path.chmod(0o644)
    run("systemctl","start","ming-scallion-recovery.socket")
    s=Path("/run/ming-scallion-recovery.sock").lstat()
    assert stat.S_ISSOCK(s.st_mode) and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o600
    assert run("runuser","-u","ming","--","python3","-c",
        'import socket;s=socket.socket(socket.AF_UNIX);s.connect("/run/ming-scallion-recovery.sock")',check=False).returncode!=0
    # Actual root-owned shared state and local offline verifier.
    a=access();a["bind"](CODE)
    offline=(Path("/home/.ming-first-run/recovery-v1.json")).read_bytes()
    bind_fixture(site,BEFORE)
    assert run("systemctl","cat","ming-scallion-recovery@.service").stdout.find(b"DynamicUser=yes")>=0
    service=Path("/etc/systemd/system/ming-local-enrollment.service")
    service.write_text("""[Unit]
After=systemd-logind.service
[Service]
Type=oneshot
Environment=MING_RECOVERY_CI=1
ExecStart=/usr/bin/python3 -ISB /src/tools/qa/recovery-contract2703/linux_service_acceptance.py --boot
PrivateNetwork=yes
PrivateTmp=yes
NoNewPrivileges=yes
ProtectHome=read-only
ReadWritePaths=/home/.ming-first-run
RestrictAddressFamilies=AF_UNIX AF_NETLINK
TimeoutStartSec=120
""")
    run("systemctl","daemon-reload")
    run_boot(site,cancel=True)
    root()["verify_password"](access(),BEFORE)
    assert (Path("/home/.ming-first-run/recovery-v1.json")).read_bytes()==offline
    run_boot(site)
    root()["verify_password"](access(),AFTER)
    try:root()["verify_password"](access(),BEFORE)
    except ValueError:pass
    else:raise AssertionError("old password unexpectedly accepted")
    assert not access()["consume"](CODE) # prior offline code is invalidated by real credential change
    assert (Path("/home/.ming-first-run/recovery-v1.json")).read_bytes()==offline
    assert not Path("/home/.ming-first-run/scallion-recovery-v1.json").exists()
    assert Path("/home/ming/keep.txt").read_text()=="synthetic user file"
    print("real trusted boot/private network, socket-activated DynamicUser HTTPS, two stage confirmation, cancel, actual chpasswd and old recovery code verified",flush=True)
    print("synthetic fixture events:",",".join(site.events),flush=True)
    # Real authenticated account-control implementation must serialize with
    # the owner lock and retire online bindings before a local password change.
    # PKEXEC_UID is set only by this trusted root fixture, not by production UI.
    bind_fixture(site,AFTER)
    rotated="Synthetic local rotated password"
    with open("/run/ming-enroll-2702.lock","ab") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        env=dict(os.environ,PKEXEC_UID="1000")
        process=subprocess.Popen(["/usr/local/sbin/ming-account-control","set-password","--user","ming"],
             stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env)
        process.stdin.write((rotated+"\n").encode());process.stdin.close()
        time.sleep(.4)
        assert process.poll() is None
        root()["verify_password"](access(),AFTER)
        local,_=root()["client"](access());assert local.status()["state"]=="bound"
    assert process.wait(timeout=20)==0
    assert json.loads(process.stdout.read())["ok"] is True
    root()["verify_password"](access(),rotated)
    assert not Path("/home/.ming-first-run/scallion-recovery-v1.json").exists()
    print("real account-control credential change waited on owner lock and retired shared binding",flush=True)
    site.server.shutdown()
    run("systemctl","stop","ming-scallion-recovery.socket")


if __name__=="__main__":
    if sys.argv[1:]==["--boot"]:boot_service()
    else:main()
