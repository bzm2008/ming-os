"""Capacity evidence must name the failure, intact boot state and real pressure."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools/qa/ostree2701"), str(ROOT / "desktop/updated")]
from ostree_deploy import Refused
from capacity import validate_capacity

A = "1" * 64
RECEIPTS = [
    dict(kind="capacity-pressure", mode="blocks", outcome="reserve", exit_code=1,
         free={"bytes": 1_900_000, "inodes": 3897}, kernel_enospc=False,
         original=A, preserved=["2"*64]*3),
    dict(kind="capacity-pressure", mode="inodes", outcome="enospc", exit_code=1,
         free={"bytes": 150_900_000, "inodes": 0}, kernel_enospc=True,
         original=A, preserved=["2"*64]*3),
]
AUDIT = dict(kind="capacity-audit", original=A, repo_fsck=True, reserve_unchanged=True,
             free={"bytes": 151_000_000, "inodes": 3898},
             files={"before.txt": "3"*64, "state.json": "4"*64})


class CapacityReport(unittest.TestCase):
    def test_distinguishes_reserve_from_true_enospc(self):
        pressure, audit = validate_capacity(RECEIPTS + [AUDIT], A)
        self.assertEqual([r["outcome"] for r in pressure], ["reserve", "enospc"])
        self.assertEqual(audit["files"]["before.txt"], "3"*64)

    def test_never_calls_other_pull_failures_enospc(self):
        for field, wrong in (("outcome", "bad signature"), ("exit_code", 0),
                             ("kernel_enospc", False), ("free", {"bytes": 1024, "inodes": 0}),
                             ("free", {"bytes": 150_900_000, "inodes": 1})):
            with self.subTest(field=field, wrong=wrong):
                got = deepcopy(RECEIPTS)
                got[1][field] = wrong
                with self.assertRaises(Refused):
                    validate_capacity(got + [AUDIT], A)

    def test_denies_default_or_personal_state_drift_during_or_after_failure(self):
        for receipts, audit in [
            ([RECEIPTS[0], {**RECEIPTS[1], "preserved": ["2"*64, "5"*64, "2"*64]}], AUDIT),
            ([RECEIPTS[0], {**RECEIPTS[1], "original": "0"*64}], AUDIT),
            (RECEIPTS, {**AUDIT, "files": {"before.txt": "3"*64}}),
            (RECEIPTS, {**AUDIT, "repo_fsck": False}),
            (RECEIPTS, {**AUDIT, "reserve_unchanged": False}),
            (RECEIPTS, {**AUDIT, "free": {"bytes": 151_000_000, "inodes": 0}}),
            (list(reversed(RECEIPTS)), AUDIT),
        ]:
            with self.subTest(receipts=receipts, audit=audit):
                with self.assertRaises(Refused):
                    validate_capacity(receipts + [audit], A)


if __name__ == "__main__":
    unittest.main()
