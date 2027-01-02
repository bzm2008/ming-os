"""Real client state and one-use protocol, never changes real accounts."""
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

if not importlib.util.find_spec("cryptography"):
    raise unittest.SkipTest("python3-cryptography required")
P=Path(__file__).resolve().parents[1]/"tools/iso27/owner/scallion_client.py"
spec=importlib.util.spec_from_file_location("local_recovery",P)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path=Path(self.directory.name).resolve()/"binding.json"
        self.clock=SimpleNamespace(wall=1800000000,tick=12,boot="boot")
        self.signer=m.Ed25519PrivateKey.generate()
        self.pin=m.public_hex(self.signer)
        self.context="a"*64
        self.client=self.reopen()

    def reopen(self):
        return m.LocalBinding(self.path,self.pin,self.clock,lambda:self.context,owner_uid=None)

    def challenge(self,signed):
        r=signed["request"]
        c=dict(request=r,nonce="3"*64,issued_at=self.clock.wall,expires_at=self.clock.wall+90)
        return c,m.sign(self.signer,"challenge",c)

    def receipt(self,c,binding="b"*64):
        row=dict(challenge=c,binding=binding,consumed_at=self.clock.wall)
        return dict(receipt=row,signature=m.sign(self.signer,"consumed",row))

    def bind(self):
        s=self.client.begin_binding(True,"synthetic-owner")
        c,sig=self.challenge(s)
        p=self.reopen().prove(c,sig)
        self.assertTrue(m.verify(s["request"]["public_key"],"prove",c,p["proof"]))
        self.assertEqual(self.reopen().accept(self.receipt(c)),"bound")
        self.assertEqual(self.reopen().status()["state"],"bound")
        self.assertNotIn("private_key",str(self.reopen().status()))

    def test_bind_persist_prove_replay(self):
        self.assertRaises(m.Denied,self.client.begin_binding,False,"synthetic-owner")
        self.bind()
        self.assertEqual(self.path.stat().st_mode&0o777,0o600)
        self.assertRaises(m.Denied,self.client.begin_binding,True,"synthetic-owner")

    def test_show_receipt_not_reset_and_final_reset_consumes_local_binding(self):
        self.bind()
        s=self.reopen().begin_recovery("show")
        c,sig=self.challenge(s)
        self.reopen().prove(c,sig)
        rec=self.receipt(c)
        self.assertEqual(self.reopen().accept(rec),"show")
        self.assertRaises(m.Denied,self.reopen().accept,rec)
        self.assertEqual(self.reopen().status()["state"],"bound")
        s=self.reopen().begin_recovery("reset")
        c,sig=self.challenge(s)
        self.reopen().prove(c,sig)
        rec=self.receipt(c)
        self.assertEqual(self.reopen().accept(rec),"reset")
        self.assertEqual(self.reopen().status()["state"],"unbound")
        self.assertRaises(m.Denied,self.reopen().accept,rec)

    def test_local_credential_context_and_reboot_cancel(self):
        self.bind()
        s=self.reopen().begin_recovery("show")
        c,sig=self.challenge(s)
        self.reopen().prove(c,sig)
        self.clock.boot="later"
        self.assertRaises(m.Denied,self.reopen().accept,self.receipt(c))
        self.context="c"*64
        self.assertEqual(self.reopen().status()["state"],"unbound")
        self.assertRaises(m.Denied,self.reopen().begin_recovery,"show")

    def test_untrusted_signature_and_expiry(self):
        self.bind()
        s=self.reopen().begin_recovery("show")
        c,sig=self.challenge(s)
        self.assertRaises(m.Denied,self.reopen().prove,c,"f"*128)
        # Start again and use authentic but expired challenge.
        s=self.reopen().begin_recovery("show")
        c,sig=self.challenge(s)
        self.reopen().prove(c,sig)
        self.clock.wall+=90
        self.clock.tick+=90
        self.assertRaises(m.Denied,self.reopen().accept,self.receipt(c))

    def test_wrong_binding_and_wrong_request_fields(self):
        self.bind()
        s=self.reopen().begin_recovery("show")
        c,sig=self.challenge(s)
        c["request"]["purpose"]="reset"
        self.assertRaises(m.Denied,self.reopen().prove,c,m.sign(self.signer,"challenge",c))
        s=self.reopen().begin_recovery("show")
        c,sig=self.challenge(s)
        self.reopen().prove(c,sig)
        self.assertRaises(m.Denied,self.reopen().accept,self.receipt(c,"c"*64))

    def test_file_permissions_and_symlink_rejected(self):
        self.bind();self.path.chmod(0o644)
        self.assertRaises(m.Denied,self.reopen().status)
        self.path.unlink()
        target=self.path.with_name("target");target.write_text("{}")
        self.path.symlink_to(target)
        self.assertRaises(m.Denied,self.reopen().status)
        self.assertEqual(target.read_text(),"{}")


if __name__=="__main__":
    unittest.main()
