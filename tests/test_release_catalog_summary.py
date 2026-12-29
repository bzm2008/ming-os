"""Synthetic contract assertions for evidence aggregation; no real app tests here."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/qa/catalog-release27/summary.py'
spec = importlib.util.spec_from_file_location('release_catalog_summary', SCRIPT)
summary = importlib.util.module_from_spec(spec)
spec.loader.exec_module(summary)


class CatalogSummaryTests(unittest.TestCase):
    def report(self, package, *, actual_update=False):
        launch = dict(passed=True, visible_primary_window=True, normal_window_close=True,
                      normal_application_exit=True, screenshot_sha256='0' * 64)
        desktop = dict(passed=True, offline=True, ordinary_user=True,
                       launches=[copy.deepcopy(launch), copy.deepcopy(launch)])
        stages = {
            'install': dict(passed=True, dpkg_audit_clean=True, download={'matches_signed_index': True},
                            preflight_preserved_dpkg=True, paused_download_preserved_dpkg=True,
                            delta={'new_to_current_signed_dep11': True}),
            'initial': desktop,
            'update': dict(passed=True, dpkg_audit_clean=True,
                           update_status='updated' if actual_update else 'no-new-version',
                           same_version_rejection={'state': 'candidate_not_newer'},
                           rejected_requests_preserved_dpkg=True,
                           download={'matches_signed_index': actual_update}),
            'post-update': copy.deepcopy(desktop) if actual_update else {},
            'remove': dict(passed=True, dpkg_audit_clean=True, desktop_removed=True, user_data_preserved=True),
        }
        return stages

    def check(self, package, stages):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / package
            directory.mkdir()
            for stage, value in stages.items():
                (directory / (stage + '.json')).write_text(json.dumps(value))
            return summary.summarize(root, {'packages': [package], 'mode': 'current'})

    def test_same_version_is_lifecycle_evidence_only(self):
        result = self.check('cherrytree', self.report('cherrytree'))
        self.assertEqual(1, result['channel_lifecycle_passed_count'])
        self.assertEqual(1, result['new_software_identity_passed_count'])
        self.assertEqual(0, result['actual_update_passed_count'])

    def test_hidden_tray_or_missing_exit_does_not_count(self):
        stages = self.report('cherrytree', actual_update=True)
        stages['initial']['launches'][0]['normal_application_exit'] = False
        result = self.check('cherrytree', stages)
        self.assertEqual(0, result['channel_lifecycle_passed_count'])
        self.assertEqual(0, result['actual_update_passed_count'])
        self.assertEqual(1, result['backend_update_verified_count'])
        self.assertFalse(result['passed'])

    def test_existing_spark_brand_is_only_new_debian_channel(self):
        result = self.check('cpu-x', self.report('cpu-x', actual_update=True))
        self.assertEqual(1, result['channel_lifecycle_passed_count'])
        self.assertEqual(1, result['actual_update_passed_count'])
        self.assertEqual(0, result['new_software_identity_passed_count'])

    def test_missing_pause_or_data_readback_never_passes(self):
        stages = self.report('cherrytree')
        stages['install'].pop('paused_download_preserved_dpkg')
        stages['remove']['user_data_preserved'] = False
        result = self.check('cherrytree', stages)
        self.assertFalse(result['passed'])


if __name__ == '__main__':
    unittest.main()
