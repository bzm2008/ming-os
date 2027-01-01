"""No HTTP, real login, accounts, filesystem state or privileged entry points."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import importlib.util
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest


FIXTURE = Path(__file__).resolve().parents[1] / "tools/qa/recovery-contract2702/recovery_fixture.py"
if not importlib.util.find_spec("cryptography"):
    raise unittest.SkipTest("Requires python3-cryptography for offline Ed25519 contract checks")
spec = importlib.util.spec_from_file_location("ming_fake_owner", FIXTURE)
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)

ACCOUNT = "synthetic-a"
OTHER = "synthetic-b"


def race(action):
    barrier = threading.Barrier(8, timeout=5)

    def worker(_):
        barrier.wait()
        try:
            return action()
        except lab.Denied:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(worker, range(8)))


class RecoveryContract(unittest.TestCase):
    def setUp(self):
        self.utc = SimpleNamespace(wall=1_800_000_000, elapsed=0)
        self.local = SimpleNamespace(wall=self.utc.wall, elapsed=77)
        self.site = lab.FakeScallion(self.utc)
        self.site.session_changed(ACCOUNT)
        self.console = lab.FakeConsole(self.site.pin, self.local)

    def start(self, purpose=lab.SHOW):
        req = self.console.begin(purpose, ACCOUNT, consent=True, local_password_verified=purpose == lab.BIND)
        challenge, signature = self.site.issue(req)
        proof = self.console.prove(challenge, signature)
        return challenge, proof

    def approved(self, purpose=lab.SHOW):
        challenge, proof = self.start(purpose)
        self.site.browser_step_up(challenge, verified=True)
        return challenge, proof

    def bind(self):
        challenge, proof = self.approved(lab.BIND)
        receipt = self.site.consume(challenge, proof)
        self.assertFalse(self.console.may_show_form(challenge, receipt))
        return challenge

    def test_bind_then_show_once_only(self):
        initial = self.bind()
        challenge, proof = self.approved()
        self.assertNotEqual(initial.nonce, challenge.nonce)
        self.assertNotEqual(initial.request.client_nonce, challenge.request.client_nonce)
        self.assertEqual(set(asdict(challenge.request)),
                         {"public_key", "account", "device", "client_nonce", "purpose"})
        self.assertEqual(set(asdict(challenge)), {"request", "nonce", "issued_at", "expires_at"})
        receipt = self.site.consume(challenge, proof)
        self.assertTrue(self.console.may_show_form(challenge, receipt))
        self.assertFalse(self.console.may_show_form(challenge, receipt))
        self.assertRaises(lab.Denied, self.site.consume, challenge, proof)
        self.assertRaises(lab.Denied, self.site.browser_step_up, challenge, verified=True)

    def test_binding_requires_existing_local_verification_and_consent(self):
        for consent, verified in ((True, False), (False, True), (True, "yes")):
            self.assertRaises(lab.Denied, self.console.begin, lab.BIND, ACCOUNT,
                              consent=consent, local_password_verified=verified)
        self.assertRaises(lab.Denied, self.console.begin, lab.SHOW, ACCOUNT, consent=True)
        challenge, proof = self.start(lab.BIND)
        self.assertRaises(lab.Denied, self.site.consume, challenge, proof)
        self.assertRaises(lab.Denied, self.site.issue, replace(challenge.request, purpose=lab.SHOW))

    def test_login_does_not_replace_new_approval(self):
        self.bind()
        challenge, proof = self.start()
        self.assertRaises(lab.Denied, self.site.consume, challenge, proof)
        self.assertRaises(lab.Denied, self.site.browser_step_up, challenge, verified=False)
        self.assertRaises(lab.Denied, self.site.browser_step_up, challenge, verified=True)
        self.assertRaises(lab.Denied, self.site.consume, challenge, proof)
        self.assertFalse(self.console.may_show_form(challenge, b"ordinary-login"))

    def test_other_account_and_unbound_device(self):
        initial = self.bind()
        req = initial.request
        self.assertRaises(lab.Denied, self.site.issue, req)
        self.assertRaises(lab.Denied, self.console.begin, lab.SHOW, OTHER, consent=True)
        self.assertRaises(lab.Denied, self.site.issue, replace(req, purpose=lab.SHOW, device=lab.fresh_id()))
        self.assertRaises(lab.Denied, self.site.issue, replace(req, purpose=lab.SHOW, public_key=lab.fresh_id()))
        self.site.session_changed(OTHER)
        for account in (ACCOUNT, OTHER):
            self.assertRaises(lab.Denied, self.site.issue, replace(req, purpose=lab.SHOW, account=account))

    def test_revoke_after_approval(self):
        self.bind()
        challenge, proof = self.approved()
        self.site.revoke(challenge.request.device)
        self.assertRaises(lab.Denied, self.site.consume, challenge, proof)
        self.assertRaises(lab.Denied, self.site.issue, challenge.request)

    def test_session_changes_cancel_even_for_same_account(self):
        self.bind()
        for account in (None, OTHER, ACCOUNT):
            challenge, proof = self.approved()
            self.site.session_changed(account)
            self.site.session_changed(ACCOUNT)
            self.assertRaises(lab.Denied, self.site.consume, challenge, proof)
            challenge, proof = self.approved()
            receipt = self.site.consume(challenge, proof)
            self.console.context_changed()
            self.assertFalse(self.console.may_show_form(challenge, receipt))

    def test_owner_or_password_changed(self):
        self.bind()
        challenge, proof = self.approved()
        self.console.context_changed(owner_or_password_changed=True)
        self.assertFalse(self.console.may_show_form(challenge, self.site.consume(challenge, proof)))
        self.assertRaises(lab.Denied, self.console.begin, lab.SHOW, ACCOUNT, consent=True)

    def test_wrong_signer_or_phase(self):
        self.bind()
        req = self.console.begin(lab.SHOW, ACCOUNT, consent=True)
        challenge, signature = self.site.issue(req)
        other = lab.FakeScallion(self.utc)
        fake = other._signer.sign(lab.message("challenge", challenge))
        self.assertRaises(lab.Denied, self.console.prove, challenge, fake)
        self.assertRaises(lab.Denied, self.console.prove, challenge, signature)
        challenge, _ = self.approved()
        wrong_key = lab.Ed25519PrivateKey.generate().sign(lab.message("device-proof", challenge))
        self.assertRaises(lab.Denied, self.site.consume, challenge, wrong_key)
        self.assertFalse(self.console.may_show_form(challenge, self.site._signer.sign(
            lab.message("challenge", challenge))))
        challenge, proof = self.approved()
        self.site.consume(challenge, proof)
        self.assertFalse(self.console.may_show_form(challenge, other._signer.sign(
            lab.message("consumed", challenge))))

    def test_signed_wrong_context_and_server_nonce_substitution(self):
        self.bind()
        for key, value in (("client_nonce", lab.fresh_id()), ("account", OTHER), ("purpose", lab.BIND),
                           ("public_key", lab.fresh_id()), ("device", lab.fresh_id())):
            req = self.console.begin(lab.SHOW, ACCOUNT, consent=True)
            challenge, _ = self.site.issue(req)
            different = replace(challenge, request=replace(req, **{key: value}))
            signed = self.site._signer.sign(lab.message("challenge", different))
            self.assertRaises(lab.Denied, self.console.prove, different, signed)
        challenge, proof = self.approved()
        changed = replace(challenge, nonce=lab.fresh_id())
        self.assertRaises(lab.Denied, self.site.consume, changed, proof)
        self.assertFalse(self.console.may_show_form(changed, self.site.consume(challenge, proof)))

    def test_new_challenge_supersedes_old_one(self):
        self.bind()
        first, stale_proof = self.approved()
        new, new_proof = self.start()
        self.assertRaises(lab.Denied, self.site.consume, first, stale_proof)
        self.assertRaises(lab.Denied, self.site.consume, new, new_proof)
        self.site.browser_step_up(new, verified=True)
        self.assertRaises(lab.Denied, self.site.consume, new, stale_proof)
        self.assertTrue(self.console.may_show_form(new, self.site.consume(new, new_proof)))

    def test_expiry_on_server_and_local_return(self):
        self.bind()
        first, proof = self.approved()
        self.utc.wall += lab.TTL
        self.utc.elapsed += lab.TTL
        self.assertRaises(lab.Denied, self.site.consume, first, proof)
        self.local.wall += lab.TTL
        self.local.elapsed += lab.TTL
        new, proof = self.approved()
        receipt = self.site.consume(new, proof)
        self.local.wall += lab.TTL
        self.local.elapsed += lab.TTL
        self.assertFalse(self.console.may_show_form(new, receipt))

    def test_clock_anomalies_and_stale_response(self):
        self.bind()
        for wall_jump, elapsed_jump in ((0, lab.TTL), (-6, 1), (0, -1), (5, 40), (40, 0)):
            challenge, proof = self.approved()
            receipt = self.site.consume(challenge, proof)
            self.local.wall += wall_jump
            self.local.elapsed += elapsed_jump
            self.assertFalse(self.console.may_show_form(challenge, receipt))
            self.local.wall -= wall_jump
            self.local.elapsed -= elapsed_jump
            self.assertFalse(self.console.may_show_form(challenge, receipt))
        challenge, proof = self.approved()
        self.utc.elapsed += lab.TTL
        self.assertRaises(lab.Denied, self.site.consume, challenge, proof)

    def test_malformed_or_unexpected_messages(self):
        self.bind()
        challenge, proof = self.approved()
        for key, value in (("public_key", "not-a-key"), ("device", None), ("client_nonce", "short"),
                           ("purpose", "change-password")):
            self.assertRaises(lab.Denied, self.site.issue, replace(challenge.request, **{key: value}))
        self.assertRaises(lab.Denied, self.site.consume, challenge, None)
        self.assertFalse(self.console.may_show_form(challenge, None))
        self.assertFalse(self.console.may_show_form(challenge, self.site.consume(challenge, proof)))
        for key, value in (("nonce", ""), ("issued_at", True), ("expires_at", self.utc.wall + 91)):
            challenge, _ = self.site.issue(self.console.begin(lab.SHOW, ACCOUNT, consent=True))
            bad = replace(challenge, **{key: value})
            signed = self.site._signer.sign(lab.message("challenge", bad))
            self.assertRaises(lab.Denied, self.console.prove, bad, signed)

    def test_lost_reply_cannot_redeem_again(self):
        self.bind()
        challenge, proof = self.approved()
        self.site.consume(challenge, proof)
        self.console.context_changed()
        self.assertRaises(lab.Denied, self.site.consume, challenge, proof)
        retry, new_proof = self.start()
        self.assertRaises(lab.Denied, self.site.consume, retry, new_proof)

    def test_concurrent_delivery_both_sides(self):
        self.bind()
        challenge, proof = self.approved()
        winners = [r for r in race(lambda: self.site.consume(challenge, proof)) if r]
        self.assertEqual(len(winners), 1)
        self.assertEqual(race(lambda: self.console.may_show_form(challenge, winners[0])).count(True), 1)


if __name__ == "__main__":
    unittest.main()
