"""Synthetic evidence shapes only. The CI job must still run real GUI transactions."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/qa/publisher27"))
import verify_pilot as audit


class PilotEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.source = "1"*40

        def add(event, **fields):
            self.rows.append(dict(event=event, **fields))

        ch = audit.channel
        add("prepare", commit=self.source, hosted=True, physical=False, upgrade=False)
        add("begin", stage="online")
        for index, app in enumerate(audit.APPS):
            runtime = ch._entry(app)["runtime"]
            add("cancel", app_id=app)
            evidence = {"url": ch.URL, "remote": ch.REMOTE, "fingerprint": ch.FINGERPRINT, "app_id": app}
            if index == 0:
                add("review", action="source", **evidence)
                add("applied", type="source", ok=True, remote=ch.REMOTE)
                target = {"ref": "runtime/" + runtime, "commit": "a"*64, "size": 2, "download": 1,
                          "metadata": [["Runtime", "name", runtime.split("/")[0]]]}
                add("review", action="runtime", target=target, **evidence)
                add("applied", type="runtime", ok=True, ref=target["ref"], commit=target["commit"])
            target = {"ref": f"app/{app}/x86_64/stable", "commit": str(index)*64, "size": 2, "download": 1,
                      "metadata": [["Application", "name", app], ["Application", "command", "fixture"],
                                   ["Application", "runtime", runtime]]}
            add("review", action="install", target=target, runtime_commit="a"*64, **evidence)
            add("applied", type="flatpak", ok=True, app_id=app, ref=target["ref"],
                commit=target["commit"], origin=ch.REMOTE)
            add("no_update", app_id=app, current_commit=target["commit"], actual_update=False)
        add("begin", stage="offline")
        for app in reversed(audit.APPS):
            for counter in (1, 2):
                add("visible", app_id=app, iteration=counter, width=300, height=200, offline=True)
            add("uninstalled", app_id=app, data_preserved="b"*64)

    def test_current_is_not_an_upgrade(self):
        result = audit.verify(self.rows, self.source)
        self.assertEqual(set(result["pilot_current"]), set(audit.APPS))
        self.assertFalse(result["actual_update"])

    def test_missing_or_reordered_steps_do_not_pass(self):
        for n in range(len(self.rows)):
            with self.subTest(missing=n), self.assertRaises((ValueError, KeyError)):
                audit.verify(self.rows[:n] + self.rows[n+1:], self.source)

    def test_wrong_generation_and_wrong_runtime(self):
        with self.assertRaises(ValueError):
            audit.verify(self.rows, "b"*40)
        next(row for row in self.rows if row.get("action") == "install")["runtime_commit"] = "0"*64
        with self.assertRaises(ValueError):
            audit.verify(self.rows, self.source)
