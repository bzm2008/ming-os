"""Host-side rejection checks for the narrowly scoped VM benchmark."""
import importlib.util
import json
import sys
import stat
from pathlib import Path

import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "tools/qa/memory2701"
spec = importlib.util.spec_from_file_location("memory2701_contract", SCRIPTS / "contract.py")
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)
sys.path.insert(0, str(SCRIPTS))
import sampler


def fixture():
    intervals = (30_100, 30_100, 4000, 60_200, 30_100, 4000, 30_100)
    stamps = [80_000]
    for elapsed in intervals:
        stamps.append(stamps[-1] + elapsed)
    user = {
        "passed": True, "stage": "done", "events_ms": dict(zip(contract.EVENTS, stamps)),
        "launches": [{"app": name, "mode": mode, "map_ms": 100, "paint_ms": 200, "focus_ms": 300}
                     for mode in ("first", "reopen") for name in contract.APPS],
        "switches_ms": [30] * 30,
    }
    rows = []
    for phase, start, end in zip(contract.EVENTS, stamps, stamps[1:]):
        for elapsed in range(start, end, 2000):
            memory = dict.fromkeys(contract.MEM_KEYS, 0)
            memory.update(MemTotal=1_950_000, MemAvailable=1_420_000)
            shell = dict.fromkeys(contract.GROUP_KEYS, 0)
            shell.update(processes=2, readable=1, pss_kib=80_000, uss_kib=70_000, rss_kib=96_000,
                         private_dirty_kib=70_000, split_readable=1, pss_anon_kib=75_000, pss_file_kib=5_000)
            vma = dict.fromkeys(contract.SHELL_VMA_KEYS, 0)
            vma.update(readable=1, unreadable=1, anonymous_vma_private_kib=65_000, inode_vma_private_kib=5_000)
            row = dict(t_ms=elapsed, sample_ms=100, phase=phase, mem_kib=memory,
                       groups={"ming-shell": shell}, browser_roles={}, shell_vma=vma,
                       unreadable=1, no_address_space=20, raced=0,
                       psi_total_us={"some": 0, "full": 0}, vmstat=dict.fromkeys(contract.VMSTAT, 0),
                       cpu={"busy_ticks": elapsed // 10, "total_ticks": elapsed // 2})
            rows.append(row)
    return rows, user


class MemoryContractTest(unittest.TestCase):
    def test_pins(self):
        assert contract.request("baseline\n")["baseline"] == contract.BASE
        assert contract.request("prelaunch-01\n") == {"baseline": contract.BASE, "prelaunch-01": contract.BASE}
        assert contract.request("prelaunch-02\n") == {"baseline": contract.BASE, "prelaunch-02": contract.BASE}
        with self.assertRaises(ValueError):
            contract.request("prelaunch-01 --extra-option\n")
        candidate = contract.request("compare 12345678900 " + "a" * 40 + " " + "b" * 64 + " 1900000000\n")
        assert candidate["candidate"][1] == "a" * 40
        with self.assertRaises(ValueError):
            contract.request("baseline\ncompare 123456")
        with self.assertRaises(ValueError):
            contract.request("compare " + " ".join(map(str, contract.BASE)) + "\n")


    def test_sampler_phase_and_coverage(self):
        rows, user = fixture()
        result = contract.summarize(rows, user, 2048)
        assert result["idle"]["count"] >= 15
        assert result["idle"]["used_kib"]["p50"] == 530_000
        assert result["idle"]["unreadable_processes_max"] == 1
        assert result["switch"]["totals_without_qa"]["pss_kib"]["max"] == 80_000
        assert result["focus_switch_ms"]["p95"] == 30
        bad = [row.copy() for row in rows]
        bad[0]["groups"] = {"unexpected executable": bad[0]["groups"]["ming-shell"]}
        with self.assertRaises(ValueError):
            contract.validate_rows(bad, 2048)
        bad[0] = dict(rows[0], unreadable=0)
        with self.assertRaises(ValueError):
            contract.validate_rows(bad, 2048)
        with self.assertRaises(ValueError):
            contract.summarize([row for row in rows if row["phase"] != "switch"], user, 2048)


    def test_distribution_alias_and_rejection_diagnostics(self):
        policy = b'{"policies":{}}'
        distribution = contract.POLICY_PATHS[1]
        alias = contract.DEBIAN_POLICY_ALIAS

        class Guest:
            target = alias
            file_owner = 0
            directory_mode = stat.S_IFDIR | 0o755

            def exists(self, path):
                return True

            def realpath(self, path):
                if path == distribution:
                    return self.target
                if path == str(Path(distribution).parent):
                    return str(Path(self.target).parent)
                return path

            def is_symlink(self, path):
                return False

            def lstatns(self, path):
                if path == str(Path(distribution).parent):
                    return {"st_mode": stat.S_IFLNK | 0o777, "st_uid": 0}
                if path == self.target:
                    return {"st_mode": stat.S_IFREG | 0o644, "st_uid": self.file_owner}
                return {"st_mode": self.directory_mode, "st_uid": 0}

            def filesize(self, path):
                return len(policy)

            def read_file(self, path):
                return policy

        guest, diagnostic = Guest(), {}
        self.assertEqual(contract.inspect_policy(guest, distribution, diagnostic), (alias, policy))
        self.assertEqual(diagnostic["resolution"], "debian-share")
        self.assertEqual(diagnostic["state"], "verified")
        guest.target = "/some/untrusted/private/path"
        diagnostic = {}
        with self.assertRaises(ValueError):
            contract.inspect_policy(guest, distribution, diagnostic)
        self.assertEqual(diagnostic["resolution"], "unexpected")
        self.assertNotIn(guest.target, json.dumps(diagnostic))
        guest.target, guest.file_owner = alias, 1000
        with self.assertRaises(ValueError):
            contract.inspect_policy(guest, distribution, diagnostic)
        self.assertFalse(diagnostic["root_owned"])
        guest.file_owner, guest.directory_mode = 0, stat.S_IFDIR | 0o777
        with self.assertRaises(ValueError):
            contract.inspect_policy(guest, distribution, diagnostic)
        self.assertEqual(diagnostic["state"], "checking-canonical-parents")


    def test_policy_changes_one_unlocked_default(self):
        original = {"policies": {"Preferences": {
            "dom.ipc.processPrelaunch.fission.number": {"Value": 1, "Status": "default"},
            "xpinstall.signatures.required": {"Value": True, "Status": "locked"},
        }, "ExtensionSettings": {"*": {"installation_mode": "allowed"}}}}
        edited = json.loads(contract.trial_policy(json.dumps(original).encode()))
        assert edited["policies"]["Preferences"].pop(contract.PRELAUNCH) == {"Value": False, "Status": "default"}
        assert edited == original
        original["policies"]["Preferences"][contract.PRELAUNCH] = {"Value": True, "Status": "locked"}
        with self.assertRaises(ValueError):
            contract.trial_policy(json.dumps(original).encode())


    def test_browser_roles_shell_mapping_and_privacy(self):
        self.assertEqual(sampler.browser_role("Prealloc Proces", True), "preallocated")
        self.assertEqual(sampler.browser_role("unknown raw tag", True), "other-child")
        self.assertEqual(sampler.category(["/usr/libexec/gvfsd-gphoto2"], 1000), "other-user")
        self.assertEqual(sampler.category(["/usr/libexec/gvfsd-fuse"], 1000), "gvfs")
        self.assertEqual(sampler.category(["/usr/bin/unknown-private-program"], 1000), "other-user")
        maps = sampler.shell_private_vmas(
            "1000-2000 rw-p 00000000 00:00 0 [heap]\nPrivate_Clean: 4 kB\nPrivate_Dirty: 8 kB\n"
            "2000-3000 r--p 00000000 08:01 123 /private/example\nPrivate_Clean: 5 kB\nPrivate_Dirty: 3 kB\n"
            "3000-4000 r-xp 00000000 00:00 0 [vdso]\nPrivate_Clean: 2 kB\nPrivate_Dirty: 0 kB\n")
        assert maps == {"anonymous_vma_private_kib": 12, "inode_vma_private_kib": 8, "special_vma_private_kib": 2}
        rows, _ = fixture()
        fake = dict.fromkeys(contract.GROUP_KEYS, 0)
        fake["processes"] = 1
        rows[0]["browser_roles"]["preallocated"] = fake
        with self.assertRaises(ValueError):
            contract.validate_rows(rows, 2048)


    def test_same_runner_pair_requires_actual_workload(self):
        rows, user = fixture()
        summary = contract.summarize(rows, user, 2048)
        base = dict(passed=True, pair="example", firmware="bios", memory_mib=2048, summary=summary)
        candidate = dict(base)
        assert contract.compare(base, candidate)["idle"]["partial_pss"]
        candidate["pair"] = "different"
        with self.assertRaises(ValueError):
            contract.compare(base, candidate)
        user["switches_ms"] = [5]
        with self.assertRaises(ValueError):
            contract.validate_user(user)


if __name__ == '__main__':
    unittest.main()
