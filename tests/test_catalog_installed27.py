"""Read-only request and installed managed identity validation."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('installed_catalog_selection', ROOT / 'tools/qa/catalog-installed27/selection.py')
select = importlib.util.module_from_spec(spec)
spec.loader.exec_module(select)


class InstalledCatalogTests(unittest.TestCase):
    def test_exact_request_and_reject_unapproved_app(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / 'request.json'
            data = {'image': '123456 ' + 'a' * 40 + ' ' + 'b' * 64 + ' 1234567890',
                    'apps': ['ukui-notebook', 'dde-calendar'], 'attempt': 1}
            request.write_text(json.dumps(data))
            self.assertEqual(select.selection(request), data)
            for bad in (['curl'], ['ukui-notebook', 'ukui-notebook'], ['../../etc']):
                changed = dict(data, apps=bad)
                request.write_text(json.dumps(changed))
                with self.assertRaises(RuntimeError):
                    select.selection(request)

    def test_source_identity_requires_curated_enabled_package(self):
        catalog = json.loads((ROOT / 'assets/ming-store-catalog/debian-apt.json').read_text())
        for package in select.APPS:
            item = next(row for row in catalog['applications'] if row['app_id'] == package)
            self.assertEqual(select.catalog_entry({'applications': [item]}, package)['app'], package)
            for modification in ({'origin': 'spark-public'}, {'enabled': False}, {'protected': True},
                                 {'identity': {'type': 'unverified', 'required': False}}):
                with self.assertRaises(RuntimeError):
                    select.catalog_entry({'applications': [dict(item, **modification)]}, package)


if __name__ == '__main__':
    unittest.main()
