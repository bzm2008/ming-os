"""Real Debian libcrypt + inherited socket stdio relay using synthetic TLS.

No real user records, no real Scallion DNS/HTTP, no local password write.
Systemd and active-seat Polkit still require the dedicated VM/systemd test.
"""
import ctypes
import http.server
import importlib.util
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

if platform.system()!="Linux":
    raise unittest.SkipTest("Debian/Linux acceptance only")
DIR=Path(__file__).resolve().parents[1]/"tools/iso27/owner"
spec=importlib.util.spec_from_file_location("root_local",DIR/"scallion_root.py")
root=importlib.util.module_from_spec(spec);spec.loader.exec_module(root)


class LinuxTests(unittest.TestCase):
    def test_actual_yescrypt_and_credential_change_race(self):
        libc=ctypes.CDLL("libcrypt.so.1")
        salt=libc.crypt_gensalt
        salt.argtypes=(ctypes.c_char_p,ctypes.c_ulong,ctypes.c_char_p,ctypes.c_int)
        salt.restype=ctypes.c_char_p
        crypt=libc.crypt
        crypt.argtypes=(ctypes.c_char_p,ctypes.c_char_p);crypt.restype=ctypes.c_char_p
        def hashpw(password):
            val=salt(b"$y$",0,secrets.token_bytes(16),16)
            self.assertTrue(val)
            return crypt(password.encode(),val).decode()
        old=hashpw("synthetic old password")
        new=hashpw("synthetic new password")
        self.assertTrue(old.startswith("$y$"))
        owner={"uid":1000,"installation":"synthetic"}
        before=(owner,["ming",old])
        after=(owner,["ming",new])
        access={"current":lambda:before,"protected":lambda row:row[1].startswith("$y$")}
        root.verify_password(access,"synthetic old password")
        with self.assertRaises(ValueError):root.verify_password(access,"not the password")
        changes=iter((before,after))
        access["current"]=lambda:next(changes)
        with self.assertRaises(ValueError):root.verify_password(access,"synthetic old password")
        access["current"]=lambda:after
        with self.assertRaises(ValueError):root.verify_password(access,"synthetic old password")
        root.verify_password(access,"synthetic new password")

    @unittest.skipIf(os.geteuid()==0,"relay must run unprivileged")
    def test_real_tls_socketpair_relay_limits_and_no_redirect(self):
        with tempfile.TemporaryDirectory() as p:
            cert=Path(p)/"fixture.crt";key=Path(p)/"fixture.key"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-subj","/CN=synthetic-loopback","-addext","subjectAltName=IP:127.0.0.1",
                "-keyout",str(key),"-out",str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            calls=[]
            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self,*_):pass
                def do_POST(self):
                    calls.append(self.path)
                    self.rfile.read(int(self.headers["Content-Length"]))
                    if self.path=="/redirect/issue":
                        self.send_response(302);self.send_header("Location","/unsafe");self.end_headers();return
                    data=b'{"challenge":{"fixture":true},"signature":"synthetic"}'
                    self.send_response(200);self.send_header("Content-Type","application/json")
                    self.send_header("Content-Length",str(len(data)));self.end_headers();self.wfile.write(data)
            srv=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain(cert,key)
            srv.socket=ctx.wrap_socket(srv.socket,server_side=True)
            thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
            try:
                def invoke(payload,prefix="",trust=True):
                    a,b=socket.socketpair()
                    env=os.environ.copy()
                    if trust:env["SSL_CERT_FILE"]=str(cert)
                    else:env.pop("SSL_CERT_FILE",None)
                    env["HTTPS_PROXY"]="http://127.0.0.1:1"
                    # Only the fixture process replaces the compiled URL;
                    # production executable remains fixed to HTTPS Scallion.
                    base=f"https://127.0.0.1:{srv.server_port}/"+prefix
                    code=("import runpy,sys; m=runpy.run_path(sys.argv[1]);"
                          "m['relay'].__globals__['BASE']=sys.argv[2];"
                          "raise SystemExit(m['main']())")
                    child=subprocess.Popen([sys.executable,"-ISB","-c",code,str(DIR/"scallion_transport.py"),base],
                                           stdin=b,stdout=b,stderr=subprocess.DEVNULL,env=env)
                    b.close()
                    try:
                        a.settimeout(12);a.sendall(json.dumps(payload).encode());a.shutdown(socket.SHUT_WR)
                        output=b""
                        while True:
                            q=a.recv(4096)
                            if not q:break
                            output+=q
                        return child.wait(timeout=12),output
                    finally:
                        a.close()
                        if child.poll() is None:child.kill();child.wait()
                valid={"action":"issue","body":{"request":{"fixture":True},"signature":"synthetic"}}
                rc,out=invoke(valid)
                self.assertEqual(rc,0);self.assertEqual(json.loads(out)["signature"],"synthetic")
                self.assertEqual(calls,["/issue"])
                self.assertEqual(invoke(valid,"redirect/")[0],1)
                self.assertEqual(calls,["/issue","/redirect/issue"])
                self.assertEqual(invoke(valid,trust=False)[0],1)
                self.assertEqual(invoke({"action":"arbitrary","body":{}})[0],1)
                self.assertNotIn("/unsafe",calls)
            finally:srv.shutdown();srv.server_close();thread.join(timeout=2)


if __name__=="__main__":
    unittest.main()
