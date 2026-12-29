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
