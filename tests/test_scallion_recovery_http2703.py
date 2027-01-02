"""Cross-language HTTP acceptance of the actual protected client state/flow.

Root functions are explicitly injected with synthetic owner/console/password
state; there are no real account mutations. Point MING_RECOVERY_SITE_FIXTURE
at the isolated site candidate's tests/recovery2703/http-fixture.mjs.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
import urllib.request
import urllib.error

if not importlib.util.find_spec("cryptography"):
    raise unittest.SkipTest("python3-cryptography required")
SITE=os.environ.get("MING_RECOVERY_SITE_FIXTURE")
if not SITE:
    raise unittest.SkipTest("isolated site fixture not configured")
DIR=Path(__file__).resolve().parents[1]/"tools/iso27/owner"


def module(file):
    spec=importlib.util.spec_from_file_location(file,DIR/(file+".py"))
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m


protocol=module("scallion_client")
root=module("scallion_root")


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir=Path(self.temp.name).resolve()
        self.state=self.dir/"scallion.json"
        self.offline=self.dir/"offline-code"
        self.offline.write_text("synthetic offline verifier")
        self.server=subprocess.Popen(["node",SITE],stdout=subprocess.PIPE,stderr=subprocess.PIPE,universal_newlines=True)
        self.addCleanup(self.stop)
        desc=json.loads(self.server.stdout.readline())
        self.url=f"http://127.0.0.1:{desc['port']}/api/ming-os/recovery/v1/"
        self.pin=desc["pin"]
        self.clock=SimpleNamespace(wall=int(__import__("time").time()),tick=77,boot="synthetic")
        self.owner={"installation":"synthetic","uid":1000}
        self.shadow=["ming","$6$"+"a"*70]
        self.calls=[]
        self.allow_final=True
        self.access={"current":lambda:(self.owner.copy(),self.shadow.copy()),
          "protected":lambda s:s[1].startswith("$6$") and len(s[1])>40,
          "DEFERRED":self.dir/"deferred",
          "encode":protocol.canonical,"trusted_boot":lambda:None,
          "console":self.console,"sync":lambda p:None}
        self.site_module={"command":self.command}
        root.client=lambda _access:(self.local(),vars(protocol))
        root.broker=lambda action,body:self.post(action,body)

    def stop(self):
        self.server.terminate()
        try:self.server.wait(timeout=5)
        except subprocess.TimeoutExpired:self.server.kill();self.server.wait(timeout=3)
        self.server.stdout.close();self.server.stderr.close()

    def local(self):
        self.clock.wall=int(__import__("time").time())
        return protocol.LocalBinding(self.state,self.pin,self.clock,lambda:root.context(self.access),owner_uid=None)

    def post(self,route,body):
        req=urllib.request.Request(self.url+route,data=json.dumps(body).encode(),
                headers={"Content-Type":"application/json","Origin":"https://sca-hub.cn"},method="POST")
        with urllib.request.urlopen(req,timeout=5) as response:
            return json.load(response)

    def approve(self,url):
        device,nonce=url.split("#")[1].split(".")
        return self.post("approve",dict(device=device,nonce=nonce,username="synthetic-owner",
                                        password="Test only password",confirm=True))

    def console(self,_module,mode,data=None):
        if mode=="scallion-password":
            return (b"new synthetic password",b"")
        if mode=="scallion-confirm":
            if data["purpose"]=="reset" and not self.allow_final:
                return None
            return self.approve(protocol.approval_url(data["device"],data["nonce"]))["ok"]
        self.fail("unexpected console mode")

    def command(self,args,data=None):
        if args[0]=="/usr/bin/loginctl":
            return b""
        self.assertEqual(args,["/usr/sbin/chpasswd"])
        self.assertEqual(data,b"ming:new synthetic password\n")
        self.calls.append(args)
        self.shadow[1]="$6$"+"b"*70
        return b""

    def bind(self):
        local,proto=self.local(),vars(protocol)
        detail=root.begin(local,proto,local.begin_binding(True,"synthetic-owner"))
        self.assertEqual(detail["purpose"],"bind")
        self.assertTrue(self.approve(protocol.approval_url(detail["device"],detail["nonce"]))["ok"])
        self.assertEqual(root.finish(self.local(),proto,"bind"),"bound")

    def test_full_binding_show_and_final_authorized_reset(self):
        self.bind()
        root.recover_at_boot(self.access,self.site_module)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.local().status()["state"],"unbound")
        self.assertEqual(self.offline.read_text(),"synthetic offline verifier")
        with self.assertRaises(Exception):
            root.recover_at_boot(self.access,self.site_module)
        self.assertEqual(len(self.calls),1)

    def test_show_approval_is_not_final_authorization(self):
        self.bind()
        self.allow_final=False
        root.recover_at_boot(self.access,self.site_module)
        self.assertEqual(self.calls,[])
        self.assertEqual(self.local().status()["state"],"bound")
        self.assertEqual(self.offline.read_text(),"synthetic offline verifier")


if __name__=="__main__":
    unittest.main()
