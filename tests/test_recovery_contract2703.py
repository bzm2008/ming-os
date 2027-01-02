"""Durable, multi-site-instance recovery contract checks. No real accounts."""
import concurrent.futures
import dataclasses
import importlib.util
import multiprocessing
from cryptography.hazmat.primitives.serialization import Encoding,PrivateFormat,NoEncryption
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

QA = Path(__file__).resolve().parents[1] / "tools/qa"
if not importlib.util.find_spec("cryptography"):
    raise unittest.SkipTest("Requires python3-cryptography")
sys.path.insert(0, str(QA / "recovery-contract2703"))
sys.path.insert(0, str(QA / "recovery-contract2702"))
import recovery_fixture as v2
import durable_recovery as v3


def process_consume(args):
    # Synthetic signer only; independent process and independent connection.
    db,key,clock,c,p=args
    site=v3.DurableScallion(db,v2.Ed25519PrivateKey.from_private_bytes(key),clock,v3.SyntheticAccounts(db))
    try:
        return site.consume(c,p)
    except v2.Denied:
        return False


class DurableContract(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.clock = SimpleNamespace(wall=1_800_000_000, elapsed=100, boot="synthetic-boot")
        self.db = Path(self.temp.name) / "database.sqlite"
        self.signer = v2.Ed25519PrivateKey.generate()
        self.client = v3.LocalConsole(self.signer.public_key(), self.clock)
        self.credentials = v3.SyntheticAccounts(self.db)
        self.account = self.credentials.create("synthetic account passphrase")
        self.other = self.credentials.create("other passphrase")
        self.session = self.credentials.session(self.account)
        self.site = self.service()

    def service(self):
        return v3.DurableScallion(self.db, self.signer, self.clock, self.credentials)

    def start(self, purpose=v2.SHOW):
        req, proof = self.client.begin(purpose, self.account, local_verified=purpose == v2.BIND)
        challenge, signature = self.site.issue(req,proof)
        return req,challenge,self.client.prove(challenge,signature)

    def approve(self,challenge):
        self.site.browser_step_up(challenge,self.session,"synthetic account passphrase",confirm=True)

    def bind(self):
        req,challenge,proof=self.start(v2.BIND)
        self.approve(challenge)
        self.assertFalse(self.client.may_show_form(challenge,self.site.consume(challenge,proof)))
        return req

    def test_persisted_binding_and_once_only_consumption(self):
        req=self.bind()
        self.site=self.service()
        _,c,p=self.start()
        self.approve(c)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            def consume(_):
                try:
                    return self.service().consume(c,p)
                except v2.Denied:
                    return False
            replies=list(pool.map(consume,range(8)))
        winners=[r for r in replies if r]
        self.assertEqual(len(winners),1)
        self.assertTrue(self.client.may_show_form(c,winners[0]))
        self.assertFalse(self.client.may_show_form(c,winners[0]))

    def test_independent_processes_can_consumed_only_once(self):
        self.bind()
        _,c,p=self.start()
        self.approve(c)
        raw=self.signer.private_bytes(Encoding.Raw,PrivateFormat.Raw,NoEncryption())
        args=(self.db,raw,self.clock,c,p)
        ctx=multiprocessing.get_context("spawn")
        with ctx.Pool(4) as pool:
            result=pool.map(process_consume,[args]*8)
        winners=[r for r in result if r]
        self.assertEqual(len(winners),1)
        self.assertTrue(self.client.may_show_form(c,winners[0]))

    def test_unbound_request_ownership_cannot_be_replaced_by_new_key(self):
        req,c,p=self.start(v2.BIND)
        attacker=v2.Ed25519PrivateKey.generate()
        forged=dataclasses.replace(req,public_key=v2.public_hex(attacker),client_nonce=v2.fresh_id())
        sig=attacker.sign(v3.request_message(forged))
        self.assertRaises(v2.Denied,self.site.issue,forged,sig)
        self.approve(c)
        self.assertFalse(self.client.may_show_form(c,self.site.consume(c,p)))

    def test_replayed_issue_cannot_supersede_or_reinstate(self):
        self.bind()
        req,sig=self.client.begin(v2.SHOW,self.account,local_verified=False)
        c,s=self.site.issue(req,sig)
        proof=self.client.prove(c,s)
        self.approve(c)
        self.assertRaises(v2.Denied,self.site.issue,req,sig)
        self.site.consume(c,proof)
        self.assertRaises(v2.Denied,self.service().issue,req,sig)

    def test_request_needs_device_signature_before_superseding(self):
        self.bind()
        req,c,p=self.start()
        self.approve(c)
        forged=dataclasses.replace(req,client_nonce=v2.fresh_id())
        self.assertRaises(v2.Denied,self.site.issue,forged,b"x"*64)
        self.assertTrue(self.client.may_show_form(c,self.site.consume(c,p)))

    def test_new_challenge_cancels_previous_with_approval(self):
        self.bind()
        _,c,p=self.start()
        self.approve(c)
        _,c2,p2=self.start()
        self.assertRaises(v2.Denied,self.site.consume,c,p)
        self.assertRaises(v2.Denied,self.site.consume,c2,p2)

    def test_binding_requires_local_authentication(self):
        self.assertRaises(v2.Denied,self.client.begin,v2.BIND,self.account,local_verified=False)
        self.assertRaises(v2.Denied,self.client.begin,v2.SHOW,self.account,local_verified=True)

    def test_ordinary_session_wrong_password_or_no_consent_rejected(self):
        self.bind()
        _,c,p=self.start()
        self.assertRaises(v2.Denied,self.site.consume,c,p)
        self.assertRaises(v2.Denied,self.site.browser_step_up,c,self.session,"wrong",confirm=True)
        self.assertRaises(v2.Denied,self.site.browser_step_up,c,self.session,"synthetic account passphrase",confirm=True)
        self.assertRaises(v2.Denied,self.site.consume,c,p)
        _,c,p=self.start()
        self.assertRaises(v2.Denied,self.site.browser_step_up,c,self.session,"synthetic account passphrase",confirm=False)
        self.assertRaises(v2.Denied,self.site.consume,c,p)

    def test_wrong_account_cancels_approval(self):
        self.bind()
        _,c,p=self.start()
        self.assertRaises(v2.Denied,self.site.browser_step_up,c,self.credentials.session(self.other),
                          "other passphrase",confirm=True)
        self.assertRaises(v2.Denied,self.site.consume,c,p)

    def test_session_revocation_invalidates_pending_approval(self):
        self.bind()
        _,c,p=self.start()
        self.approve(c)
        self.credentials.logout(self.session)
        self.assertRaises(v2.Denied,self.service().consume,c,p)

    def test_account_credential_change_revokes_every_pending_binding(self):
        req=self.bind()
        _,c,p=self.start()
        self.approve(c)
        self.credentials.change_password(self.session,"synthetic account passphrase","new synthetic password")
        self.assertRaises(v2.Denied,self.service().consume,c,p)
        req3,sign3=self.client.begin(v2.SHOW,self.account,local_verified=False)
        self.assertRaises(v2.Denied,self.service().issue,req3,sign3)

    def test_revoke_requires_reauthentication_and_blocks_consumption(self):
        req=self.bind()
        _,c,p=self.start()
        self.approve(c)
        self.assertRaises(v2.Denied,self.site.revoke,req.device,self.session,"wrong",confirm=True)
        self.site.revoke(req.device,self.session,"synthetic account passphrase",confirm=True)
        self.assertRaises(v2.Denied,self.service().consume,c,p)
        req3,sign3=self.client.begin(v2.SHOW,self.account,local_verified=False)
        self.assertRaises(v2.Denied,self.service().issue,req3,sign3)

    def test_expiration_clock_shift_or_site_boot_invalidates(self):
        self.bind()
        for wall,elapsed,boot in [(90,90,"synthetic-boot"),(-30,1,"synthetic-boot"),(0,0,"new-boot")]:
            snapshot=(self.clock.wall,self.clock.elapsed,self.clock.boot)
            _,c,p=self.start()
            self.approve(c)
            self.clock.wall+=wall
            self.clock.elapsed+=elapsed
            self.clock.boot=boot
            self.assertRaises(v2.Denied,self.service().consume,c,p)
            self.clock.wall,self.clock.elapsed,self.clock.boot=snapshot

    def test_local_owner_context_change_revokes_local_form(self):
        self.bind()
        _,c,p=self.start()
        self.approve(c)
        receipt=self.site.consume(c,p)
        self.client.context_changed(owner_or_password_changed=True)
        self.assertFalse(self.client.may_show_form(c,receipt))
        self.assertRaises(v2.Denied,self.client.begin,v2.SHOW,self.account,local_verified=False)


if __name__=="__main__":
    unittest.main()
