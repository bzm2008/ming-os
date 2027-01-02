"""In-memory floor receipts. No VM, network, disk image or privileged command."""
from pathlib import Path
import os
import runpy
import sys
import types
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
with patch.dict(sys.modules, guestfs=types.ModuleType("guestfs")), patch.object(sys, "path", sys.path[:]):
    sys.path.insert(0, str(HERE))
    import floor


def probe(**counters):
    vm = Mock(disk=Path("/synthetic/disk"), report={})
    stats = dict(wr_operations=0, wr_bytes=0, unmap_operations=0, invalid_wr_operations=0, failed_wr_operations=0)
    stats.update(counters)
    replies = {
        "stop": None, "query-status": {"status": "paused"},
        "query-block": [{"device": "virtio0", "inserted": {"file": str(vm.disk)}}],
        "query-blockstats": [{"device": "pflash", "stats": {"wr_operations": 12}},
                             {"device": "virtio0", "stats": stats}],
    }
    vm.call.side_effect = replies.__getitem__
    return vm


class CapacityTests(unittest.TestCase):
    def test_independent_exact_capacities(self):
        self.assertEqual(floor.CASES_2703, {
            "25.99": (27_906_549_760, "25"),
            "26": (27_917_287_424, "26"),
            "retail28": (28_000_000_000, "26"),
        })
        self.assertFalse(floor.CASES_2703.keys() & floor.CASES.keys())
        self.assertEqual(floor.CASES["28"][0], 30_064_771_072)
        for size, label in floor.CASES_2703.values():
            self.assertEqual(size % 512, 0)
            self.assertEqual(str(size // (1024**3)), label)

    def test_rejected_disk_stays_idle(self):
        vm = probe()
        floor.check_no_writes(vm)
        self.assertEqual(vm.call.call_args_list[0].args, ("stop",))
        self.assertEqual(vm.report["write_counters"]["wr_bytes"], 0)
        for key in vm.report["write_counters"]:
            with self.subTest(counter=key), self.assertRaises(RuntimeError):
                floor.check_no_writes(probe(**{key: 1}))
        with self.assertRaises(RuntimeError):
            floor.check_no_writes(probe(wr_operations=False))

    def test_bound_scope_rejects_remaster_before_opening_media(self):
        with patch.dict(sys.modules, guestfs=types.ModuleType("guestfs")), patch.object(sys, "path", sys.path[:]), \
             patch.dict(os.environ, TEST_BUILT_2703="1"):
            sys.path.insert(0, str(HERE.parents[1] / "vm27"))
            scope = runpy.run_path(str(HERE / "media.py"))
            self.assertEqual(scope["BRANCH"], "refs/heads/codex/ming-os-27-0-3")
            with patch.dict(scope["media"].__globals__, host_boundary=Mock()), \
                 self.assertRaisesRegex(RuntimeError, "exact same-run ISO"):
                scope["media"](None, "remaster")


if __name__ == "__main__":
    unittest.main()
