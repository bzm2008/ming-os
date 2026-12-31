"""Host-side rejection checks for the narrowly scoped VM benchmark."""
import importlib.util
from pathlib import Path

import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "tools/qa/memory2701"
spec = importlib.util.spec_from_file_location("memory2701_contract", SCRIPTS / "contract.py")
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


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
            row = dict(t_ms=elapsed, sample_ms=100, phase=phase, mem_kib=memory,
                       groups={"ming-shell": dict(zip(contract.GROUP_KEYS, (2, 1, 80_000, 70_000, 96_000, 0)))},
                       unreadable=1, no_address_space=20, raced=0,
                       psi_total_us={"some": 0, "full": 0}, vmstat=dict.fromkeys(contract.VMSTAT, 0),
                       cpu={"busy_ticks": elapsed // 10, "total_ticks": elapsed // 2})
            rows.append(row)
    return rows, user


class MemoryContractTest(unittest.TestCase):
    def test_pins(self):
        assert contract.request("baseline\n")["baseline"] == contract.BASE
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
