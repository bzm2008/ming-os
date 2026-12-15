"""Verify guest-disk QA is independent of GUI text and frontend journals."""

import importlib.util
import json
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parents[1] / "tools/qa/ming-store-installed-proof.py"
SPEC = importlib.util.spec_from_file_location("installed_store_proof", PATH)
PROOF = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROOF)


def cases():
    transactions = []
    blocks = []
    for index, (provider, app, package) in enumerate(PROOF.SAMPLES):
        states = ["resolving"]
        if provider == "spark-public":
            states += ["downloading", "verifying"]
        states += ["awaiting_authorization", "installing", "readback", "refreshing", "succeeded"]
        transactions.extend({
            "schema": "ming.store.transaction.event.v1", "uid": 1000,
            "action": "install", "provider": provider, "app_id": app,
            "state": state, "request_id": str(index + 1) * 32,
        } for state in states)
        blocks.append(f"Package: {package}\nStatus: install ok installed\nVersion: 1:2.5~rc1-1")
    return "\n\n".join(blocks), transactions


class InstalledStoreProofTest(unittest.TestCase):
    @staticmethod
    def proof(status, events):
        return PROOF.verify_root(status, "\n".join(map(json.dumps, events)))

    def test_requires_both_actual_providers_with_dpkg(self):
        status, events = cases()
        self.assertEqual([
            ("spark-public", "wechat", "1:2.5~rc1-1", "succeeded"),
            ("debian-apt", "geany", "1:2.5~rc1-1", "succeeded"),
        ], self.proof(status, events))

    def test_refresh_warning_stays_explicit(self):
        status, events = cases()
        events[-1]["state"] = "refresh_warning"
        self.assertEqual("refresh_warning", self.proof(status, events)[-1][-1])

    def test_rejects_missing_package_or_readback(self):
        status, events = cases()
        with self.assertRaisesRegex(ValueError, "dpkg"):
            self.proof(status.replace("install ok installed", "install ok unpacked", 1), events)
        events.pop(next(i for i, event in enumerate(events) if event["state"] == "readback"))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.proof(status, events)

    def test_rejects_cross_request_and_wrong_source(self):
        status, events = cases()
        events[-1]["request_id"] = "f" * 32
        with self.assertRaisesRegex(ValueError, "unique"):
            self.proof(status, events)
        status, events = cases()
        for event in events:
            if event["provider"] == "debian-apt":
                event["provider"] = "wrong"
        with self.assertRaisesRegex(ValueError, "unique"):
            self.proof(status, events)


if __name__ == "__main__":
    unittest.main()
