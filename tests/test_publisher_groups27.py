import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/qa/publisher27"))
import groups


class PublisherGroupTests(unittest.TestCase):
    def test_five_groups_cover_distinct_ids_once(self):
        ids = [app for group in groups.RUNTIMES for app in groups.select(group, [])]
        self.assertEqual(len(ids), 29)
        self.assertEqual(len(set(ids)), 29)
        self.assertEqual(set(ids), {item["app_id"] for item in groups.APPLICATIONS})

    def test_only_reviewed_group_names_and_subsets(self):
        valid = {"cohorts": {"gnome51": ["com.github.huluti.Curtail", "se.sjoerd.Graphs"]}, "attempt": 1}
        self.assertEqual(groups.request(json.loads(json.dumps(valid))), valid["cohorts"])
        for invalid in ({"unknown": []}, {"gnome51": ["com.github.flxzt.rnote"]}, {"gnome50": "x"},
                        {"gnome51": ["se.sjoerd.Graphs", "se.sjoerd.Graphs"]}, {}, {"$command": []}):
            with self.subTest(invalid=invalid), self.assertRaises((ValueError, KeyError)):
                groups.request(dict(valid, cohorts=invalid))

    def test_application_record_excludes_only_outer_event_label(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("publisher_summary", Path(groups.__file__).with_name("summary.py"))
        summary = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(summary)
        app = "com.github.huluti.Curtail"
        ch = summary.channel
        record = dict(type="flatpak", ok=True, app_id=app, origin=ch.REMOTE, version="example",
                      ref=f"app/{app}/x86_64/stable", commit="a"*64)
        fields = [("Application", "name", app), ("Application", "command", "fixture"),
                  ("Application", "runtime", ch._entry(app)["runtime"])]
        plan = dict(event="review", app_id=app, action="install", fingerprint=ch.FINGERPRINT,
                    url=ch.URL, remote=ch.REMOTE, runtime_commit="b"*64,
                    target=dict(ref=record["ref"], commit=record["commit"], metadata=fields, download=1, size=2))
        log = [plan, dict(record, event="applied")]
        self.assertEqual(summary.approval(log, app, "install", "b"*64), record)
        with self.assertRaises(ValueError):
            summary.approval(log, app, "install", "c"*64)

    def test_no_unbound_global_names_in_conditional_workloads(self):
        import builtins
        import symtable
        source = Path(groups.__file__).with_name("local_tasks.py")
        tree = symtable.symtable(source.read_text(), str(source), "exec")
        known = set(tree.get_identifiers()) | set(dir(builtins)) | {"__file__", "__name__"}

        def validate(table):
            for symbol in table.get_symbols():
                if symbol.is_global() and symbol.is_referenced():
                    self.assertIn(symbol.get_name(), known, table.get_name())
            for child in table.get_children():
                validate(child)
        validate(tree)
